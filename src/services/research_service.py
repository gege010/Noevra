"""Research orchestration service with real-time event streaming."""

from __future__ import annotations
import asyncio
from datetime import datetime, timezone
from functools import lru_cache
import time
from typing import Any
import structlog
from sqlalchemy.ext.asyncio import AsyncSession
from src.agents.calls import ResearchError, notifier
from src.agents.capacity import time_limit
from src.agents.state import default_state
from src.repositories.job_repository import JobRepository
from src.services import document_service
from src.config import get_settings

logger = structlog.get_logger()
settings = get_settings()

# What each saved status means to someone watching the run.
STEPS = {
    "queued": "Waiting for a free slot",
    "planning": "Planning the search",
    "researching": "Searching and reading sources",
    "verifying": "Checking claims against passages",
    "writing": "Writing the report",
    "reviewing": "Reviewing the draft",
}

# Never saved: keys and addresses of a connection, and the clock of one run.
UNSAVED = {"api_key", "base_url", "auth_type", "provider", "model", "started_at", "time_limit"}


def saved_progress(state: dict) -> dict:
    """What the finished steps produced, without anything that belongs to the connection."""
    return {key: value for key, value in state.items() if key not in UNSAVED}


# In-memory pub/sub queues for live SSE streaming to web clients
_job_event_queues: dict[str, list[asyncio.Queue]] = {}


def register_listener(job_id: str) -> asyncio.Queue:
    """Register an SSE listener queue for a specific job."""
    q: asyncio.Queue = asyncio.Queue(maxsize=128)
    if job_id not in _job_event_queues:
        _job_event_queues[job_id] = []
    _job_event_queues[job_id].append(q)
    return q


def unregister_listener(job_id: str, q: asyncio.Queue) -> None:
    """Clean up a listener queue."""
    if job_id in _job_event_queues:
        if q in _job_event_queues[job_id]:
            _job_event_queues[job_id].remove(q)
        if not _job_event_queues[job_id]:
            del _job_event_queues[job_id]


async def broadcast_event(job_id: str, event: dict[str, Any]) -> None:
    """Broadcast an execution event to all connected web clients."""
    queues = _job_event_queues.get(job_id, [])
    for q in queues:
        try:
            if q.full():
                q.get_nowait()
            q.put_nowait(event)
        except Exception:
            pass


@lru_cache
def trace_client():
    """One client for the process, authenticated with the key from this workspace's .env."""
    from langsmith import Client

    return Client(api_key=get_settings().langsmith_api_key)


def tracing(allowed: bool):
    """Trace only when it was switched on and has a key; never with a tab-supplied secret."""
    from langsmith import tracing_context

    settings = get_settings()
    if not (allowed and settings.langsmith_tracing and settings.langsmith_api_key):
        return tracing_context(enabled=False)
    return tracing_context(
        enabled=True, client=trace_client(), project_name=settings.langsmith_project
    )


def stopped_at_limit(state: dict) -> dict:
    """A finished draft outlives the time limit; only its last revision or review is missing."""
    detail = "Time ran out during the last revision or review. This is the last complete draft."
    entry = {"node": "reviewer", "title": "Stopped at the time limit", "detail": detail}
    critique = state.get("review_critique") or {}
    entry["critique"] = {
        **critique,
        "verdict": critique.get("verdict") or "UNAVAILABLE",
        "weaknesses": [detail, *(critique.get("weaknesses") or [])],
    }
    return {**state, "step_logs": [*state.get("step_logs", []), entry]}


class ResearchService:
    def __init__(self, db: AsyncSession):
        self._db = db
        self._repo = JobRepository(db)

    async def create_job(self, **kwargs) -> None:
        await self._repo.create(**kwargs)

    async def get_job(self, job_id: str):
        return await self._repo.get(job_id)

    async def list_recent(self, limit: int = 25):
        return await self._repo.list_recent(limit=limit)

    async def delete_job(self, job_id: str) -> bool:
        """Remove an investigation, and the person's files that only it used."""
        job = await self._repo.get(job_id)
        own = set((job.settings_json or {}).get("documents") or []) if job else set()
        if not await self._repo.delete(job_id):
            return False
        for document_id in own - await self._repo.documents_in_use():
            document_service.forget(document_id)
        return True

    async def answer(self, job, question: str, request) -> list[dict]:
        """Ask a finished report something, and keep the exchange with it."""
        settings = job.settings_json or {}
        state = default_state(
            query=job.query,
            job_id=job.id,
            provider=request.provider,
            model=request.model,
            api_key=request.api_key,
            auth_type=request.auth_type,
            base_url=request.base_url,
            depth="quick",
            language=settings.get("language", "en"),
        )
        with tracing(allowed=not request.api_key):
            from src.agents.followup import answer_question

            result = await answer_question(
                state,
                question,
                job.report_markdown or "",
                job.sources_json or [],
                job.evidence_json or [],
                job.asked_json or [],
            )
        entry = {
            "question": question,
            **result,
            "model": request.model,
            "asked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        return await self._repo.save_answer(job.id, entry)

    async def can_resume(self, job_id: str) -> bool:
        return await self._repo.can_resume(job_id)

    async def reopen(self, job_id: str, provider: str, model: str) -> bool:
        return await self._repo.reopen(job_id, provider, model)

    async def cancel_job(self, job_id: str) -> bool:
        from src.services.job_runtime import runtime

        if not await self._repo.cancel(job_id):
            return False
        runtime.cancel(job_id)
        await broadcast_event(job_id, {"type": "error", "error": "Cancelled by user"})
        return True

    async def run_research(
        self,
        job_id: str,
        provider: str = "groq",
        model: str = "llama-3.3-70b-versatile",
        api_key: str | None = None,
        base_url: str | None = None,
        depth: str = "standard",
        domain_focus: str = "general",
        citation_style: str = "ieee",
        language: str = "en",
        max_iterations: int = 10,
        include_academic: bool = True,
        include_web: bool = True,
        sources_limit: int = 20,
        auth_type: str = "api_key",
        guidance: str = "",
        plan: dict | None = None,
        documents: list[str] | None = None,
        resume: bool = False,
    ) -> None:
        """Run the research graph, saving and broadcasting each step as it finishes."""
        job = await self._repo.get(job_id)
        if not job:
            logger.error("job_not_found", job_id=job_id)
            return

        logger.info(
            "research_started", job_id=job_id, query=job.query, provider=provider, model=model
        )
        await broadcast_event(
            job_id,
            {
                "type": "start",
                "job_id": job_id,
                "query": job.query,
                "provider": provider,
                "model": model,
                "depth": depth,
            },
        )

        try:
            state = default_state(
                query=job.query,
                job_id=job_id,
                provider=provider,
                model=model,
                api_key=api_key,
                base_url=base_url,
                depth=depth,
                domain_focus=domain_focus,
                citation_style=citation_style,
                language=language,
                include_academic=include_academic,
                include_web=include_web,
                max_iterations=max_iterations,
                sources_limit=sources_limit,
                auth_type=auth_type,
                guidance=guidance,
                plan=plan,
                documents=documents,
            )
            if resume:
                state |= saved_progress(await self._repo.checkpoint(job_id) or {})
            at = state["status"] if state["status"] in STEPS else "reviewing"
            await self._repo.update_status(job_id, at)
            await broadcast_event(job_id, {"type": "status", "status": at, "step": STEPS[at]})
            limit = time_limit(depth, settings.research_timeout_seconds)
            state |= {"started_at": time.monotonic(), "time_limit": limit}

            from src.agents.supervisor import get_supervisor_graph

            graph = get_supervisor_graph()

            async def run_graph():
                current_state = state
                if state["status"] == "done":
                    # Only saving the finished report was interrupted.
                    return current_state
                async for output in graph.astream(
                    current_state, config={"recursion_limit": max_iterations * 4 + 10}
                ):
                    for node_name, node_output in output.items():
                        logger.info("node_executed", node=node_name, job_id=job_id)
                        current_state.update(node_output)
                        next_status = node_output.get("status", "")
                        logs = node_output.get("step_logs") or []
                        await self._repo.update_progress(
                            job_id,
                            next_status if next_status in STEPS else None,
                            logs or None,
                            saved_progress(current_state),
                        )
                        await broadcast_event(
                            job_id,
                            {
                                "type": "node_complete",
                                "node": node_name,
                                "status": next_status,
                                "step": STEPS.get(next_status, "Saving the report"),
                                "log": logs[-1] if logs else {},
                            },
                        )
                return current_state

            async def relay(event: dict) -> None:
                await broadcast_event(job_id, event)

            notifier.set(relay)
            with tracing(allowed=not api_key):
                try:
                    final_state = await asyncio.wait_for(run_graph(), timeout=limit)
                except asyncio.TimeoutError:
                    if not state.get("draft"):
                        raise
                    final_state = stopped_at_limit(state)

            draft = final_state.get("draft", "")
            raw_sources = final_state.get("sources", [])
            evidence_matrix = final_state.get("evidence_matrix", [])
            step_logs = final_state.get("step_logs", [])

            # The papers' text served its purpose; the passages that count are in the ledger.
            sources_json = [
                {key: value for key, value in source.items() if key not in ("excerpts", "cites")}
                for source in raw_sources
                if isinstance(source, dict)
            ]

            trace_url = final_state.get("trace_url")

            stored = await self._repo.update_result(
                job_id=job_id,
                report_markdown=draft,
                sources_json=sources_json,
                evidence_json=evidence_matrix,
                step_logs_json=step_logs,
                trace_url=trace_url,
            )

            if not stored:
                return

            await broadcast_event(
                job_id,
                {
                    "type": "done",
                    "job_id": job_id,
                    "status": "done",
                    "pct": 100,
                    "step": "Report ready",
                },
            )

            logger.info(
                "research_completed_successfully",
                job_id=job_id,
                words=len(draft.split()),
                sources=len(sources_json),
            )
        except Exception as exc:
            logger.error("research_pipeline_failed", job_id=job_id, error_type=type(exc).__name__)
            message = (
                "This investigation ran out of time. Try the quick depth or a narrower question."
                if isinstance(exc, asyncio.TimeoutError)
                else str(exc)
                if isinstance(exc, ResearchError)
                else "Research could not complete. Check the provider connection, model permissions, and source availability before retrying."
            )
            await self._repo.update_error(job_id, message)
            await broadcast_event(
                job_id,
                {
                    "type": "error",
                    "job_id": job_id,
                    "status": "failed",
                    "error": message,
                },
            )
