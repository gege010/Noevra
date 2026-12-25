"""Research job endpoints with real-time SSE streaming and multi-provider selection."""

from __future__ import annotations
import asyncio
import json
import uuid
from collections import Counter
from datetime import datetime
from typing import AsyncGenerator
from fastapi import APIRouter, Depends, HTTPException, status, Query
from fastapi.responses import Response, PlainTextResponse
from pydantic import Field
from urllib.parse import quote
from sse_starlette.sse import EventSourceResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_db
from src.schemas.requests import ModelConnection, ResearchRequest
from src.schemas.responses import ResearchResponse, ResearchStatus, ReportResponse
from src.agents.calls import ResearchError
from src.agents.planner import planner_node
from src.agents.state import default_state
from src.services.bibliography import to_bibtex
from src.services.research_service import (
    STEPS,
    ResearchService,
    register_listener,
    unregister_listener,
)
from src.repositories.job_repository import JobRepository
from src.agents import subscription
from src.services import document_service
from src.services.provider_service import provider_metadata, configured_key, validate_endpoint
from src.config import get_settings

# Settings of an investigation that hold when it is resumed.
RESUMED = (
    "depth",
    "domain_focus",
    "citation_style",
    "language",
    "max_iterations",
    "include_academic",
    "include_web",
    "sources_limit",
    "guidance",
    "documents",
)

router = APIRouter(prefix="/research", tags=["research"])


@router.get("/providers", summary="Get all available LLM providers and models")
async def list_providers() -> dict:
    """Return list of supported providers, models, context sizes, and configuration status."""
    return provider_metadata()


class Question(ModelConnection):
    question: str = Field(min_length=3, max_length=1000)


def require_documents(request: ResearchRequest) -> None:
    if document_service.missing(request.documents):
        raise HTTPException(
            422, "One of your documents is no longer on this computer. Remove it and add it again."
        )


def require_connection(request: ModelConnection) -> None:
    """Refuse work that could only fail later for lack of a usable model connection."""
    if request.provider in subscription.ACCOUNTS:
        if not subscription.available(request.provider):
            raise HTTPException(
                422, "Set up this program in Settings > Connections before starting research."
            )
        return
    if request.auth_type == "oauth" and not request.api_key:
        raise HTTPException(422, "Reconnect this provider account before starting research.")
    if request.provider not in ("ollama", "custom") and not (
        request.api_key or configured_key(request.provider)
    ):
        raise HTTPException(
            422, "Connect a model provider in Settings > Connections before starting research."
        )
    if request.provider in ("ollama", "custom"):
        validate_endpoint(
            request.base_url
            or (
                get_settings().ollama_base_url
                if request.provider == "ollama"
                else "http://localhost:1234/v1"
            )
        )


@router.post("/plan", summary="Draft a research plan to review before starting")
async def draft_plan(request: ResearchRequest) -> dict:
    require_connection(request)
    state = default_state(
        query=request.query,
        job_id="plan",
        provider=request.provider,
        model=request.model,
        api_key=request.api_key,
        auth_type=request.auth_type,
        base_url=request.base_url,
        depth=request.depth,
        domain_focus=request.domain_focus,
        language=request.language,
        guidance=request.guidance,
    )
    try:
        result = await asyncio.wait_for(planner_node(state), timeout=90)
    except ResearchError as exc:
        raise HTTPException(502, str(exc)) from None
    except asyncio.TimeoutError:
        raise HTTPException(504, "The model took too long to draft a plan. Try again.") from None
    except Exception:
        raise HTTPException(
            502, "The plan could not be drafted. Check the model connection and try again."
        ) from None
    return {"contract": result["contract"], "vectors": result["plan"]}


@router.post("", response_model=ResearchResponse, summary="Start research job")
async def start_research(
    request: ResearchRequest,
    db: AsyncSession = Depends(get_db),
) -> ResearchResponse:
    from src.services.job_runtime import runtime

    require_connection(request)
    require_documents(request)
    job_id = str(uuid.uuid4())
    service = ResearchService(db)
    async with runtime.admission:
        if runtime.full:
            raise HTTPException(
                429, "The research queue is full. Wait for a running job to finish."
            )
        await service.create_job(
            job_id=job_id,
            query=request.query,
            provider=request.provider,
            model=request.model,
            depth=request.depth,
            sources_limit=request.sources_limit,
            include_academic=request.include_academic,
            include_web=request.include_web,
            output_format=request.output_format,
            language=request.language,
            research_settings=request.model_dump(exclude={"api_key", "base_url"}, mode="json"),
        )
        runtime.start(
            job_id,
            provider=request.provider,
            model=request.model,
            api_key=request.api_key,
            auth_type=request.auth_type,
            base_url=request.base_url,
            depth=request.depth,
            domain_focus=request.domain_focus,
            citation_style=request.citation_style,
            language=request.language,
            max_iterations=request.max_iterations,
            include_academic=request.include_academic,
            include_web=request.include_web,
            sources_limit=request.sources_limit,
            guidance=request.guidance,
            documents=request.documents,
            plan=request.plan.model_dump(mode="json") if request.plan else None,
        )
    return ResearchResponse(
        job_id=job_id,
        status="queued",
        stream_url=f"/api/v1/research/{job_id}/stream",
        estimated_duration={
            "quick": "1-3 minutes",
            "standard": "2-6 minutes",
            "deep": "5-15 minutes",
        }[request.depth],
    )


@router.post("/{job_id}/resume", summary="Go on with a stopped investigation")
async def resume_research(
    job_id: str, connection: ModelConnection, db: AsyncSession = Depends(get_db)
) -> dict:
    """Starts after the last finished step. Keys are never saved, so the request brings its own."""
    from src.services.job_runtime import runtime

    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    require_connection(connection)
    kept = job.settings_json or {}
    if document_service.missing(kept.get("documents") or []):
        raise HTTPException(422, "A document of this investigation is no longer on this computer.")
    async with runtime.admission:
        if runtime.full:
            raise HTTPException(
                429, "The research queue is full. Wait for a running job to finish."
            )
        # A task that was just cancelled may still be closing.
        if job_id in runtime.tasks or not await service.reopen(
            job_id, connection.provider, connection.model
        ):
            raise HTTPException(409, "This investigation has no saved steps to go on from.")
        runtime.start(
            job_id,
            **{key: kept[key] for key in RESUMED if key in kept},
            **connection.model_dump(),
            resume=True,
        )
    return {"job_id": job_id, "status": "queued"}


@router.get("/{job_id}/stream", summary="Real-time Server-Sent Events stream of agent execution")
async def stream_job_telemetry(job_id: str, db: AsyncSession = Depends(get_db)):
    """Stream live agent thoughts, vector formulation, citations, and status via SSE."""
    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    async def event_generator() -> AsyncGenerator[dict, None]:
        q = register_listener(job_id)
        try:
            # Subscribe before refreshing the snapshot to close the completion race.
            job = await service.get_job(job_id)
            # If job already completed, yield completed state immediately
            if job.status == "done":
                yield {
                    "event": "done",
                    "data": json.dumps(
                        {
                            "type": "done",
                            "job_id": job.id,
                            "status": "done",
                            "pct": 100,
                            "step": "Report ready",
                        }
                    ),
                }
                return

            if job.status == "failed":
                yield {
                    "event": "error",
                    "data": json.dumps({"type": "error", "error": job.error or "Unknown failure"}),
                }
                return

            # A step may have finished before this reader subscribed, so ask it to look once.
            yield {"event": "status", "data": json.dumps({"type": "status"})}

            # Otherwise, stream live events from queue
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=10.0)
                    yield {
                        "event": event.get("type", "update"),
                        "data": json.dumps(event),
                    }
                    if event.get("type") in ("done", "error"):
                        break
                except asyncio.TimeoutError:
                    latest = await service.get_job(job_id)
                    if latest and latest.status in ("done", "failed"):
                        yield {
                            "event": "done" if latest.status == "done" else "error",
                            "data": json.dumps(
                                {
                                    "type": "done" if latest.status == "done" else "error",
                                    "job_id": job_id,
                                    "error": latest.error,
                                }
                            ),
                        }
                        break
                    # Keep-alive heartbeat
                    yield {"event": "ping", "data": json.dumps({"type": "ping"})}
        finally:
            unregister_listener(job_id, q)

    return EventSourceResponse(event_generator())


@router.get("/{job_id}", response_model=ResearchStatus, summary="Get job status")
async def get_job_status(job_id: str, db: AsyncSession = Depends(get_db)) -> ResearchStatus:
    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    order = [*STEPS, "done"]
    finished = job.status in ("done", "failed")
    progress = 100 if finished else round(100 * order.index(job.status) / len(STEPS))
    step = {"done": "Report ready", "failed": job.error or "The investigation stopped"}.get(
        job.status
    ) or STEPS[job.status]
    return ResearchStatus(
        job_id=job.id,
        status=job.status,
        query=job.query,
        settings=job.settings_json or {},
        progress_pct=progress,
        current_step=step,
        provider=job.provider,
        model=job.model,
        depth=job.depth,
        trace_url=job.trace_url,
        error=job.error,
        created_at=job.created_at,
        resumed_at=job.resumed_at,
        can_resume=job.status == "failed" and await service.can_resume(job_id),
        step_logs=job.step_logs_json or [],
    )


@router.get("/{job_id}/report", response_model=ReportResponse, summary="Get full report")
async def get_report(job_id: str, db: AsyncSession = Depends(get_db)) -> ReportResponse:
    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if job.status != "done":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Report not ready yet")

    return ReportResponse(
        job_id=job.id,
        query=job.query,
        settings=job.settings_json or {},
        provider=job.provider,
        model=job.model,
        depth=job.depth,
        report_markdown=job.report_markdown or "",
        sources=job.sources_json or [],
        evidence_matrix=job.evidence_json or [],
        step_logs=job.step_logs_json or [],
        trace_url=job.trace_url,
        asked=job.asked_json or [],
        generated_at=job.completed_at or datetime.utcnow(),
    )


@router.post("/{job_id}/questions", summary="Ask a finished report a question")
async def ask_report(job_id: str, body: Question, db: AsyncSession = Depends(get_db)) -> dict:
    """Answered from the report's own sources, each sentence compared with them."""
    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if job.status != "done":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Report not ready yet")
    require_connection(body)
    try:
        asked = await asyncio.wait_for(service.answer(job, body.question.strip(), body), 300)
    except ResearchError as exc:
        raise HTTPException(502, str(exc)) from None
    except asyncio.TimeoutError:
        raise HTTPException(504, "The model took too long to answer. Try again.") from None
    except Exception:
        raise HTTPException(
            502, "The question could not be answered. Check the model connection and try again."
        ) from None
    return {"asked": asked}


@router.get("/{job_id}/report/bibtex", summary="Export citations as BibTeX")
async def export_bibtex(job_id: str, db: AsyncSession = Depends(get_db)) -> PlainTextResponse:
    """Generate BibTeX citation records for all gathered academic sources."""
    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")

    return PlainTextResponse(
        content=to_bibtex(job.sources_json or []),
        media_type="application/x-bibtex",
        headers={"Content-Disposition": f'attachment; filename="references_{job_id[:8]}.bib"'},
    )


@router.get("/{job_id}/report/download", summary="Download report as Markdown file")
async def download_markdown(job_id: str, db: AsyncSession = Depends(get_db)) -> Response:
    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if job.status != "done":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Report not ready yet")

    markdown = job.report_markdown or ""
    safe_title = "".join(c if c.isalnum() or c in " -_" else "_" for c in job.query)[:50]
    filename = f"{job_id[:8]}_{safe_title}.md"
    return Response(
        content=markdown.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/{job_id}/report/pdf", summary="Download report as PDF file")
async def download_pdf(job_id: str, db: AsyncSession = Depends(get_db)) -> Response:
    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if job.status != "done":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Report not ready yet")

    markdown = job.report_markdown or ""
    safe_title = "".join(c if c.isalnum() or c in " -_" else "_" for c in job.query)[:50]
    filename = f"{job_id[:8]}_{safe_title}.pdf"
    try:
        from src.services.report_service import ReportService

        report_service = ReportService()
        pdf_bytes = await asyncio.to_thread(report_service.markdown_to_pdf, markdown)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="PDF could not be generated. Download Markdown and try again.",
        )

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.delete("/{job_id}", summary="Cancel job")
async def cancel_job(job_id: str, db: AsyncSession = Depends(get_db)) -> dict:
    service = ResearchService(db)
    job = await service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if job.is_terminal:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Job already finished")
    if not await service.cancel_job(job_id):
        raise HTTPException(status_code=409, detail="Job already finished")
    return {"message": "Job cancelled"}


@router.delete("/{job_id}/record", summary="Delete a finished investigation")
async def delete_job(job_id: str, db: AsyncSession = Depends(get_db)) -> dict:
    service = ResearchService(db)
    if not await service.get_job(job_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    if not await service.delete_job(job_id):
        raise HTTPException(409, "Cancel this investigation before deleting it.")
    return {"message": "Investigation deleted"}


def _small_map(sources: list[dict], claims: list[dict]) -> dict | None:
    """Lanes and sightings only, so the library can draw each report's own map."""
    if not sources or not claims:
        return None
    index = {s.get("source_id"): i for i, s in enumerate(sources) if s.get("source_id")}

    def seen(claim: dict, stance: str) -> list[int]:
        entries = claim.get("evidence") or []
        return sorted(
            {
                index[e["source_id"]]
                for e in entries
                if e.get("stance") == stance and e.get("source_id") in index
            }
        )

    return {
        "lanes": [s.get("lane") for s in sources],
        "claims": [
            [c.get("status", "unverified"), seen(c, "supports"), seen(c, "weakens")] for c in claims
        ],
    }


@router.get("", summary="List all jobs")
async def list_jobs(
    limit: int = Query(default=25, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    repo = JobRepository(db)
    jobs = await repo.list_recent(limit=limit)
    return [
        {
            "job_id": j.id,
            "query": j.query,
            "provider": j.provider,
            "model": j.model,
            "depth": j.depth,
            "status": j.status,
            "created_at": j.created_at.isoformat() if j.created_at else None,
            "completed_at": j.completed_at.isoformat() if j.completed_at else None,
            "sources_count": len(j.sources_json or []),
            "claims": dict(Counter(c.get("status", "unverified") for c in j.evidence_json or [])),
            "map": _small_map(j.sources_json or [], j.evidence_json or []),
            "settings": j.settings_json or {},
            "has_report": bool(j.report_markdown),
            "trace_url": j.trace_url,
            "error": j.error,
        }
        for j in jobs
    ]
