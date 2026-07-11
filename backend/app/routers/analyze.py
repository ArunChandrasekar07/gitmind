from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from app.services.github_service import (
    parse_repo_url, get_repo_info, get_commits,
    get_commit_detail,
)
from app.services.ai_service import (
    analyze_commit, analyze_commits_batch, generate_repo_summary, stream_commit_analysis
)
from app.schemas.repo import BatchAnalysisRequest, CommitAnalysisRequest
import asyncio
import logging
import json
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger(__name__)
router = APIRouter()

# How many commits go into a single LLM call. ~10-12 keeps prompt size and
# output size safely inside context/token limits while still cutting an
# N-commit batch down to N/CHUNK_SIZE actual provider calls.
CHUNK_SIZE = 12


@router.post("/commit")
async def analyze_single_commit(request: CommitAnalysisRequest):
    """Analyze a single commit with AI."""
    try:
        detail = await get_commit_detail(request.owner, request.repo, request.sha)
        analysis = analyze_commit(detail)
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

    Perf/quota fix vs the old version:
    - Commit details are fetched concurrently instead of sequentially.
    - Commits are analyzed in CHUNK_SIZE-sized batches, ONE LLM call per
      batch, instead of one LLM call per commit. For 20 commits this is
      ~2 calls instead of 20+ — this is what actually fixes both the
      slowness and the "quota exceeded" errors.
    - No artificial time.sleep() throttling — the batching itself keeps
      request volume low enough that free-tier limits aren't an issue.
    """
    try:
        if await req.is_disconnected():
            raise HTTPException(status_code=499, detail="Client disconnected")

        owner, repo = parse_repo_url(request.url)
        repo_info = await get_repo_info(owner, repo)
        commits = await get_commits(owner, repo, request.limit)

        # ── Phase 1: fetch all commit details concurrently ────────────────────
        results = await asyncio.gather(
            *[get_commit_detail(owner, repo, c["sha"]) for c in commits],
            return_exceptions=True,
        )
        commit_details = [
            r if not isinstance(r, Exception) else commits[i]
            for i, r in enumerate(results)
        ]
        for i, r in enumerate(results):
            if isinstance(r, Exception):
                logger.error(f"Failed fetching commit {commits[i]['sha']}: {r}")

        if await req.is_disconnected():
            raise HTTPException(status_code=499, detail="Client disconnected")

        # ── Phase 2: batched AI analysis ───────────────────────────────────────
        chunks = [
            commit_details[i:i + CHUNK_SIZE]
            for i in range(0, len(commit_details), CHUNK_SIZE)
        ]

        def _analyze_chunk(chunk):
            try:
                return list(zip(chunk, analyze_commits_batch(chunk)))
            except Exception as e:
                logger.error(f"Chunk analysis failed: {e}")
                return [(c, "Analysis unavailable for this commit.") for c in chunk]

        # A couple of chunks can safely run in parallel — each chunk is
        # already just 1 provider call, so 2-3 concurrent chunks is nowhere
        # near a quota burst the way 20 concurrent single-commit calls was.
        with ThreadPoolExecutor(max_workers=min(3, max(len(chunks), 1))) as executor:
            chunk_results = list(executor.map(_analyze_chunk, chunks))

        analyzed = [
            {"commit": commit, "analysis": analysis}
            for chunk in chunk_results
            for commit, analysis in chunk
        ]

        # ── Phase 3: summary ────────────────────────────────────────────────
        summary = generate_repo_summary(
            repo_info,
            commits,
            [a["analysis"] for a in analyzed],
        )

        return {
            "repo": repo_info,
            "summary": summary,
            "analyzed_commits": analyzed,
            "total": len(analyzed),
        }

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Batch analysis error: {e}")
        raise HTTPException(status_code=500, detail="Batch analysis failed.")