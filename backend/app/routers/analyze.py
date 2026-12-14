from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from app.services.github_service import (
    parse_repo_url, get_repo_info, get_commits,
    get_commit_detail, get_commit_details_many, GitHubRateLimited,
)
from app.services.ai_service import (
    analyze_commit, analyze_commits_batch, generate_repo_summary,
    stream_commit_analysis, is_unavailable, UNAVAILABLE_TEXT,
)
from app.schemas.repo import BatchAnalysisRequest, CommitAnalysisRequest
import asyncio
import httpx
import logging
import json

logger = logging.getLogger(__name__)
router = APIRouter()

# At most this many AI calls run at the same time. Higher is faster but hits
# free-tier rate limits sooner (the provider fallback chain absorbs 429s).
AI_CONCURRENCY = 2   # batched calls in flight at once
BATCH_SIZE = 5       # commits analysed per AI call (10 commits = 2 calls, not 10)

# Seconds to wait before the single retry pass, so per-minute provider limits can reset.
RETRY_WAIT = 8


def _local_summary(analyses) -> str:
    """Used only when the AI summary still fails after a retry."""
    ok = [x for x in analyses if not is_unavailable(x)]
    safe = sum(1 for x in ok if "🟢" in x)
    warn = sum(1 for x in ok if "🟡" in x)
    risk = sum(1 for x in ok if "🔴" in x)
    return (
        f"AI summary was unavailable, so this is a count only: {len(ok)} of {len(analyses)} "
        f"commits analyzed ({safe} safe, {warn} minor risk, {risk} risk). "
        "Re-run the analysis in a minute for the full summary."
    )


@router.post("/commit")
async def analyze_single_commit(request: CommitAnalysisRequest):
    """Analyze a single commit with AI."""
    try:
        detail = await get_commit_detail(request.owner, request.repo, request.sha)
        analysis = await asyncio.to_thread(analyze_commit, detail)
        return {"sha": request.sha, "analysis": analysis, "commit": detail}
    except Exception as e:
        logger.error(f"Commit analysis error: {e}")
        raise HTTPException(status_code=500, detail="Analysis failed.")


@router.post("/commit/stream")
async def stream_single_commit(request: CommitAnalysisRequest):
    """Stream analysis of a single commit."""
    try:
        detail = await get_commit_detail(request.owner, request.repo, request.sha)

        def generate():
            yield f"data: {json.dumps({'type': 'commit', 'data': detail})}\n\n"
            for chunk in stream_commit_analysis(detail):
                yield f"data: {json.dumps({'type': 'token', 'text': chunk})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    except Exception as e:
        logger.error(f"Stream error: {e}")
        raise HTTPException(status_code=500, detail="Stream failed.")


@router.post("/batch")
async def analyze_batch(request: BatchAnalysisRequest, req: Request):
    """
    Fetch + analyze multiple commits at once.
    Returns repo info + analyzed commits.
    """
    try:
        owner, repo = parse_repo_url(request.url)

        # Repo info and the commit list do not depend on each other.
        repo_info, commits = await asyncio.gather(
            get_repo_info(owner, repo),
            get_commits(owner, repo, request.limit),
            return_exceptions=True,
        )
        # Repo info carries the friendly "not found or is private" error,
        # so it takes priority over whatever the commits call raised.
        if isinstance(repo_info, BaseException):
            raise repo_info
        if isinstance(commits, httpx.HTTPStatusError):
            code = commits.response.status_code
            if code == 409:
                raise ValueError("This repository has no commits to analyze.")
            if code in (403, 404):
                raise ValueError(f"Repository {owner}/{repo} not found or is private.")
            raise commits
        if isinstance(commits, BaseException):
            raise commits
        if not commits:
            raise ValueError("This repository has no commits to analyze.")

        # ── Phase 1: commit details, fetched in parallel over one connection pool ──
        commit_details = await get_commit_details_many(owner, repo, commits)

        if await req.is_disconnected():
            raise HTTPException(status_code=499, detail="Client disconnected")

        # ── Phase 2: AI analysis, BATCH_SIZE commits per call, off the event loop ──
        # One call per 5 commits keeps us well inside free-tier per-minute limits.
        # analyze_commits_batch is blocking, so each call runs in a worker thread.
        sem = asyncio.Semaphore(AI_CONCURRENCY)
        analyses = [None] * len(commit_details)

        async def run_batch(indexes):
            async with sem:
                try:
                    results = await asyncio.to_thread(
                        analyze_commits_batch, [commit_details[i] for i in indexes]
                    )
                except Exception as e:
                    logger.error(f"Batch analysis failed: {e}")
                    results = [None] * len(indexes)
                for i, r in zip(indexes, results):
                    analyses[i] = r

        def chunks(items):
            return [items[k:k + BATCH_SIZE] for k in range(0, len(items), BATCH_SIZE)]

        await asyncio.gather(*(run_batch(c) for c in chunks(list(range(len(commit_details))))))

        # One retry pass for any commit the model skipped or that hit a rate limit.
        missing = [i for i, r in enumerate(analyses) if not r or is_unavailable(r)]
        if missing:
            logger.warning(f"{len(missing)} commits missing, retrying once in {RETRY_WAIT}s")
            await asyncio.sleep(RETRY_WAIT)
            await asyncio.gather(*(run_batch(c) for c in chunks(missing)))

        analyzed = [
            {
                "commit": commit_details[i],
                "analysis": analyses[i] if analyses[i] and not is_unavailable(analyses[i])
                else "Analysis unavailable for this commit.",
            }
            for i in range(len(commit_details))
        ]

        # ── Phase 3: summary ──────────────────────────────────────────────────
        analyses = [a["analysis"] for a in analyzed]
        summary = await asyncio.to_thread(generate_repo_summary, repo_info, commits, analyses)
        if is_unavailable(summary):
            await asyncio.sleep(RETRY_WAIT)
            summary = await asyncio.to_thread(generate_repo_summary, repo_info, commits, analyses)
        if is_unavailable(summary):
            summary = _local_summary(analyses)

        return {
            "repo": repo_info,
            "summary": summary,
            "analyzed_commits": analyzed,
            "total": len(analyzed),
        }

    except HTTPException:
        # Let deliberate HTTP errors (e.g. 499) through instead of turning them into a 500.
        raise
    except GitHubRateLimited as e:
        raise HTTPException(status_code=429, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Batch analysis error: {e}")
        raise HTTPException(status_code=500, detail="Batch analysis failed.")