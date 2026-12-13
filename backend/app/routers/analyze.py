from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from app.services.github_service import (
    parse_repo_url, get_repo_info, get_commits,
    get_commit_detail, get_commit_details_many,
)
from app.services.ai_service import (
    analyze_commit, generate_repo_summary, stream_commit_analysis, is_unavailable,
)
from app.schemas.repo import BatchAnalysisRequest, CommitAnalysisRequest
import asyncio
import logging
import json

logger = logging.getLogger(__name__)
router = APIRouter()

# At most this many AI calls run at the same time. Higher is faster but hits
# free-tier rate limits sooner (the provider fallback chain absorbs 429s).
AI_CONCURRENCY = 2

# Seconds to wait before the single retry pass, so per-minute provider limits can reset.
RETRY_WAIT = 20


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
        )
        if not commits:
            raise ValueError("This repository has no commits to analyze.")

        # ── Phase 1: commit details, fetched in parallel over one connection pool ──
        commit_details = await get_commit_details_many(owner, repo, commits)

        if await req.is_disconnected():
            raise HTTPException(status_code=499, detail="Client disconnected")

        # ── Phase 2: AI analysis, AI_CONCURRENCY at a time, off the event loop ──
        # analyze_commit is blocking, so each call runs in a worker thread.
        sem = asyncio.Semaphore(AI_CONCURRENCY)

        async def analyze_one(detail):
            async with sem:
                try:
                    analysis = await asyncio.to_thread(analyze_commit, detail)
                except Exception as e:
                    logger.error(f"Analysis failed: {e}")
                    analysis = "Analysis unavailable for this commit."
                return {"commit": detail, "analysis": analysis}

        analyzed = list(await asyncio.gather(*(analyze_one(d) for d in commit_details)))

        # One retry pass for commits that hit a rate limit, after the limits have had time to reset.
        failed = [i for i, a in enumerate(analyzed) if is_unavailable(a["analysis"])]
        if failed:
            logger.warning(f"{len(failed)} commits failed, retrying once in {RETRY_WAIT}s")
            await asyncio.sleep(RETRY_WAIT)
            retry_sem = asyncio.Semaphore(1)

            async def retry_one(i):
                async with retry_sem:
                    try:
                        analyzed[i]["analysis"] = await asyncio.to_thread(analyze_commit, analyzed[i]["commit"])
                    except Exception as e:
                        logger.error(f"Retry failed: {e}")

            await asyncio.gather(*(retry_one(i) for i in failed))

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
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Batch analysis error: {e}")
        raise HTTPException(status_code=500, detail="Batch analysis failed.")