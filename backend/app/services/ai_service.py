# ============================================
# GitMind — Multi-Provider LLM Client
# Gemini → Groq → OpenRouter fallback chain
# Provider-level + model-level cooldown
# Think-block stripping for verbose models
# Batched commit analysis (major perf/quota fix)
# ============================================
from google import genai
from google.genai import types
from groq import Groq
from typing import Generator, List, Dict, Any, Optional
import httpx
import json
import logging
import re
import time
import threading

from app.config import settings

logger = logging.getLogger(__name__)

# ─── System Instruction ───────────────────────────────────────────────────────
SYSTEM_INSTRUCTION = """You are a Git commit analyzer. Analyze code diffs and explain them clearly.
- Be concise, technical, and conservative
- Prefer underclaiming over hallucinating
- Never infer intent beyond visible diff
- For refactors assume runtime behavior unchanged unless logic changed
- State what changed and why it matters
- Flag bugs, security issues, or breaking changes
- Use markdown formatting
- ONLY state what is directly visible in the diff. Do not infer intent beyond what the code shows.
- If the patch is truncated or unclear, say 'patch truncated — limited analysis' rather than guessing
- Do not output reasoning or thinking. Respond directly with the analysis only.
- Never hallucinate — only analyze what is provided"""

BATCH_SYSTEM_INSTRUCTION = """You are a Git commit analyzer. You will be given multiple commits at once.
Analyze EACH one independently using ONLY the diff/message/stats provided for that commit.
- Be concise, technical, and conservative. Prefer underclaiming over hallucinating.
- Never infer intent beyond the visible diff.
- For refactors assume runtime behavior unchanged unless logic changed.
- Output ONLY valid JSON — no markdown fences, no prose, no explanation before or after.
- Never hallucinate — only analyze what is provided for that specific commit."""

# ─── Model Lists ──────────────────────────────────────────────────────────────
GEMINI_MODELS = [
    "gemini-2.0-flash",
    "gemini-2.5-flash",
    "gemini-2.0-flash-lite",
]

GROQ_MODELS = [
    "openai/gpt-oss-120b",
    "llama-3.1-8b-instant",
    "llama-3.3-70b-versatile",
    "qwen/qwen3-32b",
]

OPENROUTER_MODELS = [
    "openai/gpt-oss-120b:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "qwen/qwen3-coder:free",
]

# ─── Cooldown — model-level and provider-level ────────────────────────────────
_model_skip_until: Dict[str, float] = {}
_provider_skip_until: Dict[str, float] = {}
_cooldown_lock = threading.Lock()

MODEL_COOLDOWN = 120
PROVIDER_COOLDOWN = 30


def _model_cooling(model: str) -> bool:
    with _cooldown_lock:
        return _model_skip_until.get(model, 0) > time.time()


def _cool_model(model: str) -> None:
    with _cooldown_lock:
        if _model_skip_until.get(model, 0) <= time.time():
            _model_skip_until[model] = time.time() + MODEL_COOLDOWN
            logger.warning(f"⏳ Model {model} cooling for {MODEL_COOLDOWN}s")


def _provider_cooling(provider: str) -> bool:
    with _cooldown_lock:
        return _provider_skip_until.get(provider, 0) > time.time()


def _cool_provider(provider: str) -> None:
    with _cooldown_lock:
        if _provider_skip_until.get(provider, 0) <= time.time():
            _provider_skip_until[provider] = time.time() + PROVIDER_COOLDOWN
            logger.warning(f"⏳ Provider {provider} cooling for {PROVIDER_COOLDOWN}s")


# ─── Think-block stripping ────────────────────────────────────────────────────
def _strip_think_blocks(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<think>.*", "", text, flags=re.DOTALL | re.IGNORECASE)
    return text.strip()


def _strip_json_fences(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _normalize_commit_output(text: str) -> str:
    text = re.sub(r"\r\n", "\n", text).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"(?m)^What changed\s+(?!—)", "What changed — ", text)
    text = re.sub(r"(?m)^Impact\s+(?!—)", "Impact — ", text)
    text = re.sub(r"(?m)^Risk\s+(?!—)", "Risk — ", text)
    text = re.sub(r"(?m)^Category\s+(?!—)", "Category — ", text)
    return text


# ─── Health score computation — single source of truth ───────────────────────
def _compute_health(analyses: List[str]) -> tuple[int, str, str]:
    safe = sum(1 for a in analyses if "🟢" in a)
    warn = sum(1 for a in analyses if "🟡" in a)
    risk = sum(1 for a in analyses if "🔴" in a)
    total = max(safe + warn + risk, 1)

    score = int((safe * 100 + warn * 50 + risk * 0) / total)

    if score >= 85:
        label, emoji = "Healthy", "🟢"
    elif score >= 65:
        label, emoji = "Moderate", "🟡"
    else:
        label, emoji = "Needs Attention", "🔴"

    return score, label, emoji


# ─── Clients ──────────────────────────────────────────────────────────────────
_gemini_client: Optional[genai.Client] = None
_groq_client: Optional[Groq] = None


def get_gemini_client() -> genai.Client:
    global _gemini_client
    if _gemini_client is None:
        _gemini_client = genai.Client(api_key=settings.gemini_api_key)
    return _gemini_client


def get_groq_client() -> Groq:
    global _groq_client
    if _groq_client is None:
        _groq_client = Groq(api_key=settings.groq_api_key, max_retries=0)
    return _groq_client


def is_quota_error(e: Exception) -> bool:
    msg = str(e).lower()
    return any(x in msg for x in [
        "quota", "rate limit", "429", "503", "unavailable",
        "high demand", "exhausted", "too many requests", "resource_exhausted",
    ])


# ─── Gemini ───────────────────────────────────────────────────────────────────
def _try_gemini_stream(prompt: str, max_tokens: int, system: str) -> Generator[str, None, None]:
    client = get_gemini_client()
    available = [m for m in GEMINI_MODELS if not _model_cooling(m)]

    if not available:
        _cool_provider("gemini")
        raise Exception("Gemini exhausted")

    for model in available:
        try:
            logger.info(f"🔄 Gemini: {model}")
            stream = client.models.generate_content_stream(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    temperature=0.15,
                    max_output_tokens=max_tokens,
                ),
            )
            chunks = 0
            for chunk in stream:
                if chunk.text:
                    yield chunk.text
                    chunks += 1
            if chunks > 0:
                logger.info(f"✅ Gemini {model}: {chunks} chunks")
                return
        except Exception as e:
            if is_quota_error(e):
                _cool_model(model)
                continue
            logger.error(f"❌ Gemini {model}: {e}")
            continue

    _cool_provider("gemini")
    raise Exception("Gemini exhausted")


# ─── Groq ─────────────────────────────────────────────────────────────────────
def _try_groq_stream(prompt: str, max_tokens: int, system: str) -> Generator[str, None, None]:
    if not settings.groq_api_key:
        raise Exception("No Groq key")

    client = get_groq_client()
    available = [m for m in GROQ_MODELS if not _model_cooling(m)]

    if not available:
        _cool_provider("groq")
        raise Exception("Groq exhausted")

    for model in available:
        try:
            logger.info(f"🔄 Groq: {model}")
            stream = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                stream=True,
                max_tokens=max_tokens,
                temperature=0.1,
            )
            chunks = 0
            for chunk in stream:
                text = chunk.choices[0].delta.content
                if text:
                    yield text
                    chunks += 1
            if chunks > 0:
                logger.info(f"✅ Groq {model}: {chunks} chunks")
                return
        except Exception as e:
            if is_quota_error(e):
                _cool_model(model)
                continue
            logger.error(f"❌ Groq {model}: {e}")
            continue

    _cool_provider("groq")
    raise Exception("Groq exhausted")


# ─── OpenRouter ───────────────────────────────────────────────────────────────
def _try_openrouter_stream(prompt: str, max_tokens: int, system: str) -> Generator[str, None, None]:
    if not settings.openrouter_api_key:
        raise Exception("No OpenRouter key")

    available = [m for m in OPENROUTER_MODELS if not _model_cooling(m)]

    if not available:
        _cool_provider("openrouter")
        raise Exception("OpenRouter exhausted")

    for model in available:
        try:
            logger.info(f"🔄 OpenRouter: {model}")
            with httpx.stream(
                "POST",
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.openrouter_api_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://gitmind.vercel.app",
                    "X-Title": "GitMind",
                },
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    "stream": True,
                    "max_tokens": max_tokens,
                    "temperature": 0.1,
                },
                timeout=45,
            ) as response:
                if response.status_code == 429:
                    _cool_model(model)
                    continue
                if response.status_code != 200:
                    logger.warning(f"⚠️ OpenRouter {model}: {response.status_code}")
                    continue
                chunks = 0
                for line in response.iter_lines():
                    if line.startswith("data: "):
                        data = line[6:]
                        if data == "[DONE]":
                            break
                        try:
                            obj = json.loads(data)
                            text = obj["choices"][0]["delta"].get("content", "")
                            if text:
                                yield text
                                chunks += 1
                        except Exception:
                            continue
                if chunks > 0:
                    logger.info(f"✅ OpenRouter {model}: {chunks} chunks")
                    return
        except Exception as e:
            logger.warning(f"⚠️ OpenRouter {model}: {e}")
            continue

    _cool_provider("openrouter")
    raise Exception("OpenRouter exhausted")


# ─── Main fallback chain ──────────────────────────────────────────────────────
def generate_streaming_response(
    prompt: str,
    max_tokens: int = 300,
    system: str = SYSTEM_INSTRUCTION,
) -> Generator[str, None, None]:
    providers = [
        ("Gemini", "gemini", _try_gemini_stream),
        ("Groq", "groq", _try_groq_stream),
        ("OpenRouter", "openrouter", _try_openrouter_stream),
    ]

    for name, key, fn in providers:
        if _provider_cooling(key):
            logger.info(f"⏭️  Skip provider {name} (cooling)")
            continue
        try:
            yielded = False
            full_response = ""
            for text in fn(prompt, max_tokens, system):
                full_response += text
                yielded = True
            if yielded:
                clean = _strip_think_blocks(full_response)
                if clean:
                    yield clean
                return
        except Exception as e:
            logger.warning(f"⚠️ {name} failed: {e}")
            continue

    yield "Analysis unavailable — all providers at capacity. Please try again shortly."


def generate_response(prompt: str, max_tokens: int = 300, system: str = SYSTEM_INSTRUCTION) -> str:
    raw = "".join(generate_streaming_response(prompt, max_tokens, system))
    clean = _strip_think_blocks(raw)
    return _normalize_commit_output(clean)


# ─── Shared file trimmer ──────────────────────────────────────────────────────
def _build_slim_files(commit: Dict[str, Any], patch_limit: int = 900, file_limit: int = 8) -> list:
    files = commit.get("files", [])
    return [
        {
            "filename": f.get("filename", ""),
            "status": f.get("status", ""),
            "additions": f.get("additions", 0),
            "deletions": f.get("deletions", 0),
            "patch": (f.get("patch") or "")[:patch_limit],
        }
        for f in files[:file_limit]
    ]


def _format_commit_md(entry: Dict[str, Any]) -> str:
    """Turn one parsed JSON entry from the batched call into the same markdown
    format the rest of the app (frontend, health scoring) already expects."""
    what = (entry.get("what_changed") or "").strip()
    impact = (entry.get("impact") or "").strip()
    risk = (entry.get("risk") or "🟢 Safe").strip()
    category = (entry.get("category") or "chore").strip().lower()

    return (
        f"**What changed** — {what}\n\n"
        f"**Impact** — {impact}\n\n"
        f"**Risk** — {risk}\n\n"
        f"**Category** — {category}"
    )


# ─── Simple in-process cache (sha -> analysis) ────────────────────────────────
_analysis_cache: Dict[str, str] = {}
_cache_lock = threading.Lock()
_CACHE_MAX = 2000  # crude cap so this doesn't grow forever


def _cache_get(sha: str) -> Optional[str]:
    if not sha:
        return None
    with _cache_lock:
        return _analysis_cache.get(sha)


def _cache_set(sha: str, value: str) -> None:
    if not sha:
        return
    with _cache_lock:
        if len(_analysis_cache) >= _CACHE_MAX:
            _analysis_cache.clear()  # simplest possible eviction
        _analysis_cache[sha] = value


# ─── Batched Commit Analysis (THE fix for speed + quota) ──────────────────────
def analyze_commits_batch(commits: List[Dict[str, Any]]) -> List[str]:
    """
    Analyze many commits in a SINGLE LLM call instead of one call per commit.
    This is what actually solves both the slowness and the quota exhaustion —
    N commits used to mean N (or more, with fallback retries) provider calls;
    now it means 1 call per batch of up to ~12 commits.
    Falls back to per-commit analysis only for entries that fail to parse.
    """
    if not commits:
        return []

    items = []
    for i, c in enumerate(commits):
        slim = _build_slim_files(c, patch_limit=500, file_limit=5)
        items.append({
            "id": i,
            "message": (c.get("message") or "")[:150],
            "author": c.get("author", ""),
            "stats": f"+{c.get('additions', 0)} -{c.get('deletions', 0)} across {c.get('files_changed', '?')} files",
            "files": slim,
        })

    prompt = f"""Analyze these {len(items)} Git commits. Each has an "id" — use it to match your output.

Commits:
{json.dumps(items, indent=None)[:7000]}

Return ONLY a JSON array (no markdown fences, no prose before/after), one object per commit,
covering EVERY id from 0 to {len(items) - 1}:

[
  {{
    "id": 0,
    "what_changed": "one concise technical sentence describing the exact code change",
    "impact": "1-2 concise technical sentences: subsystem affected, why it matters, likely runtime/build/dev impact",
    "risk": "🟢 Safe" | "🟡 Minor risk" | "🔴 Risk",
    "category": "feat" | "fix" | "refactor" | "docs" | "chore" | "perf" | "security"
  }},
  ...
]

RULES:
- Analyze each commit independently using ONLY that commit's own message/stats/files.
- Avoid generic phrases ("improves performance", "bug fix"). Mention concrete subsystem/mechanism/effect.
- CATEGORY: feat = new user-facing/system capability. fix = resolves incorrect behavior.
  perf = explicit optimization (CPU/memory/IO/bundle/build time). refactor = internal restructuring, no behavior change.
  chore = CI/config/Docker/dependency updates. docs = documentation only. security = explicit vuln/security fix.
  NOT feat: CSS/theme changes, README edits, dependency swaps without new capability.
  Default to chore/refactor if uncertain. Never choose feat for config/CI/Docker/renames/dep bumps.
- RISK — mark 🟡 ONLY if: public API changed, auth/security changed, DB schema changed,
  cache/routing semantics changed, runtime logic changed significantly, downstream compatibility may break.
  Mark 🔴 ONLY if: explicit vulnerability, credential leak, auth bypass, data loss, severe breaking production issue.
  NEVER warn for: renames, formatting, README, .gitignore, CI workflow changes, dependency bump alone,
  eslint/prettier config, type annotations/suppressions, dependency removal alone.
- Version numbers: copy exact strings from diff, never rewrite semver, omit if uncertain.
- If a patch is truncated/unclear, say so in what_changed rather than guessing.
- Output MUST be valid JSON parseable by json.loads with no trailing commas."""

    raw = generate_response(prompt, max_tokens=1800, system=BATCH_SYSTEM_INSTRUCTION)
    cleaned = _strip_json_fences(raw)

    try:
        start = cleaned.index("[")
        end = cleaned.rindex("]") + 1
        parsed = json.loads(cleaned[start:end])

        by_id = {int(entry.get("id", -1)): entry for entry in parsed if isinstance(entry, dict)}

        results: List[str] = []
        missing_indices: List[int] = []
        for i in range(len(commits)):
            entry = by_id.get(i)
            if entry:
                results.append(_format_commit_md(entry))
            else:
                results.append(None)  # placeholder, filled below
                missing_indices.append(i)

        # Only re-run per-commit analysis for entries the model actually dropped —
        # keeps this a rare fallback rather than the common path.
        for i in missing_indices:
            logger.warning(f"⚠️ Batch missing id {i}, falling back to single-commit analysis")
            results[i] = analyze_commit(commits[i])

        return results

    except Exception as e:
        logger.error(f"❌ Batch parse failed, falling back to per-commit analysis: {e}")
        return [analyze_commit(c) for c in commits]


# ─── Single Commit Analysis (used for /commit endpoint + batch fallback) ──────
def analyze_commit(commit: Dict[str, Any]) -> str:
    sha = commit.get("sha", "")
    cached = _cache_get(sha)
    if cached:
        return cached

    slim_files = _build_slim_files(commit)

    prompt = f"""Analyze this Git commit. Be concise but technically insightful — max 130 words.

Message: {commit['message'][:200]}
Author: {commit['author']}
+{commit.get('additions', 0)} -{commit.get('deletions', 0)} across {commit.get('files_changed', '?')} files

Files: {json.dumps(slim_files, indent=None)[:1500]}

Output EXACTLY in this format (STRICT, NO EXCEPTIONS):

**What changed** — 1 concise technical sentence describing the exact code change.

**Impact** — 1-2 concise technical sentences explaining:
- which subsystem is affected
- why it matters
- likely runtime/build/developer impact

**Risk** — 🟢 Safe OR 🟡 Minor risk OR 🔴 Risk

**Category** — choose EXACTLY ONE:
feat OR fix OR refactor OR docs OR chore OR perf OR security

RULES:
1. Insert EXACTLY one blank line between sections
2. NEVER put two sections on same line
3. Output plain markdown only
4. Do NOT write paragraphs like:
   "Impact ... Risk ... Category ..."
5. Category must be ONE word only
6. Avoid generic phrases like:
   - improves performance
   - affects behavior
   - bug fix
   Prefer technical specificity:
   mention subsystem, mechanism, or concrete effect
RISK RULES:
Mark 🟡 ONLY if:
- public API changed
- auth/security changed
- DB schema changed
- cache/routing semantics changed
- runtime logic changed significantly
- downstream compatibility may break

Mark 🔴 ONLY if:
- explicit vulnerability
- credential leak
- auth bypass
- data loss
- severe breaking production issue

Never warn for:
- renames
- formatting
- README
- .gitignore
- CI workflow changes
- dependency bump alone
- eslint/prettier config
- Flow annotations / type suppressions
- dependency removal alone

VERSION RULE:
When mentioning version numbers:
- Copy exact version strings from diff
- Never rewrite semantic versions
- If uncertain, omit version number"""

    result = generate_response(prompt, max_tokens=300)
    _cache_set(sha, result)
    return result


# ─── Repository Summary ───────────────────────────────────────────────────────
_PROVIDERS_DOWN_MSG = "Analysis unavailable — all providers at capacity. Please try again shortly."


def _build_fallback_summary(
    repo_info: Dict[str, Any],
    commits: List[Dict[str, Any]],
    analyses: List[str],
) -> str:
    """
    Deterministic, non-LLM summary used only when every provider is exhausted.
    Built entirely from data we already have (health score, category counts,
    risk flags) so the user still gets a real, accurate summary instead of
    a dead-end error message.
    """
    score, health_label, health_emoji = _compute_health(analyses)

    categories: Dict[str, int] = {}
    for a in analyses:
        m = re.search(r"\*\*Category\*\*\s*—\s*(\w+)", a)
        if m:
            cat = m.group(1).lower()
            categories[cat] = categories.get(cat, 0) + 1

    top_categories = sorted(categories.items(), key=lambda kv: -kv[1])[:3]
    pattern_line = (
        ", ".join(f"{count} {cat}" for cat, count in top_categories)
        if top_categories else "mixed changes"
    )

    warn_count = sum(1 for a in analyses if "🟡" in a)
    risk_count = sum(1 for a in analyses if "🔴" in a)

    if risk_count > 0:
        risk_line = f"{risk_count} commit(s) flagged 🔴 Risk — review individual commit analyses below."
    elif warn_count > 0:
        risk_line = f"{warn_count} commit(s) flagged 🟡 Minor risk — review individual commit analyses below."
    else:
        risk_line = "No major risks identified."

    return (
        f"**Activity** — {len(commits)} recent commits analyzed for {repo_info.get('full_name', 'this repo')}.\n\n"
        f"**Pattern** — Recent work is dominated by {pattern_line} changes.\n\n"
        f"**Risk** — {risk_line}\n\n"
        f"**Health**: {health_emoji} {health_label} — score derived from {len(analyses)} analyzed commits "
        f"({sum(1 for a in analyses if '🟢' in a)} safe, {warn_count} warning, {risk_count} risk).\n\n"
        f"_Note: AI providers were at capacity when this summary was generated, so this is a data-derived "
        f"summary rather than an AI-written one. Commit-level analyses above are unaffected._"
    )


def generate_repo_summary(
    repo_info: Dict[str, Any],
    commits: List[Dict[str, Any]],
    analyses: List[str],
) -> str:
    messages = [c["message"][:80] for c in commits[:15]]

    clean_analyses = [_strip_think_blocks(a) for a in analyses[:15]]
    risk_snippets = [a[:200] for a in clean_analyses]

    score, health_label, health_emoji = _compute_health(analyses)

    prompt = f"""Repository health report. Max 180 words.

Repo: {repo_info['full_name']} | Lang: {repo_info.get('language', '?')} | Stars: {repo_info.get('stars', 0)}
Description: {(repo_info.get('description') or 'None')[:100]}

Last {len(commits)} commit messages:
{json.dumps(messages, indent=None)}

Individual commit analyses (risk signals):
{json.dumps(risk_snippets, indent=None)}

The computed health score is {score}/100 and the label is "{health_label}".
Your Health line MUST use exactly "{health_label}" — do not invent a different label.

Output:
1. **Activity** — how active and what velocity?
2. **Pattern** — what kind of engineering work dominates?
Mention concrete subsystems (examples: compiler, runtime, cache, auth, UI, infra)
3. **Risk** — mention ONLY risks explicitly marked 🟡 or 🔴 in commit analyses.

STRICT SUMMARY RULES:
- Repository summary MUST NOT assign higher risk than commit analyses
- If commits contain 0 🔴 risks, summary cannot mention 🔴 risks
- If commits contain 0 breaking changes, summary cannot say "breaking change"
- Ignore all 🟢 Safe commits for risk section
- Never invent security risks
- Never treat refactors, renames, tests, CI, or config changes as breaking changes
- If no meaningful risks exist, write exactly:
  "No major risks identified."
4. **Health**: {health_emoji} {health_label} — brief reasoning why."""

    result = generate_response(prompt, max_tokens=450)

    # If every provider was cooling/exhausted, don't show the dead-end
    # message — build a real summary from data we already have.
    if _PROVIDERS_DOWN_MSG in result:
        logger.warning("⚠️ All providers exhausted for summary — using fallback")
        return _build_fallback_summary(repo_info, commits, analyses)

    return result


# ─── Streaming Single Commit Analysis (for /commit/stream) ────────────────────
def stream_commit_analysis(commit: Dict[str, Any]) -> Generator[str, None, None]:
    sha = commit.get("sha", "")
    cached = _cache_get(sha)
    if cached:
        yield cached
        return

    slim_files = _build_slim_files(commit)

    prompt = f"""Analyze this Git commit. Be concise but technically insightful — max 130 words.

Message: {commit['message'][:200]}
+{commit.get('additions', 0)} -{commit.get('deletions', 0)}

Files: {json.dumps(slim_files, indent=None)[:1500]}

Output EXACTLY in this format (STRICT, NO EXCEPTIONS):

**What changed** — <one sentence>

**Impact** — <one sentence>

**Risk** — 🟢 Safe OR 🟡 Minor risk OR 🔴 Risk

**Category** — choose EXACTLY ONE:
feat OR fix OR refactor OR docs OR chore OR perf OR security
CATEGORY RULES:
- feat = new user-facing/system capability
- fix = bug or incorrect behavior resolved
- perf = any explicit optimization reducing CPU, memory, IO, bundle size, binary size, task reruns, or build time
- refactor = internal restructuring without behavior change
- chore = CI, config, Docker, dependency/version updates
- docs = documentation only
- security = explicit vulnerability/security fix
NOT feat:
- CSS import changes
- styling/theme updates
- README edits
- dependency replacements without new capability

IMPORTANT:
Do NOT choose feat for config changes, dependency bumps, renames, CI, Docker, or setup.
Default to chore/refactor if uncertain.

RULES:
1. Insert EXACTLY one blank line between sections
2. NEVER put two sections on same line
3. Output plain markdown only
4. Do NOT write paragraphs like:
   "Impact ...

    Risk ...

    Category ..."
5. Category must be ONE word only
6. Avoid generic phrases like:
   - improves performance
   - affects behavior
   - bug fix
   Prefer technical specificity:
   mention subsystem, mechanism, or concrete effect"""

    full_response = "".join(generate_streaming_response(prompt, max_tokens=300))
    clean = _strip_think_blocks(full_response)
    clean = _normalize_commit_output(clean)

    if clean:
        _cache_set(sha, clean)
        yield clean