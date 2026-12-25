"""Job repository for database operations."""

from __future__ import annotations
from datetime import datetime
from typing import Sequence, Any
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from src.db.models import ResearchJob


class JobRepository:
    def __init__(self, db: AsyncSession):
        self._db = db

    async def create(
        self,
        job_id: str,
        query: str,
        provider: str = "groq",
        model: str = "llama-3.3-70b-versatile",
        depth: str = "standard",
        sources_limit: int = 20,
        include_academic: bool = True,
        include_web: bool = True,
        output_format: str = "both",
        language: str = "en",
        research_settings: dict | None = None,
    ) -> ResearchJob:
        job = ResearchJob(
            id=job_id,
            query=query,
            provider=provider,
            model=model,
            depth=depth,
            status="queued",
            settings_json=research_settings,
        )
        self._db.add(job)
        await self._db.commit()
        await self._db.refresh(job)
        return job

    async def get(self, job_id: str) -> ResearchJob | None:
        result = await self._db.execute(
            select(ResearchJob)
            .where(ResearchJob.id == job_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def update_status(self, job_id: str, status: str) -> None:
        await self._db.execute(
            update(ResearchJob)
            .where(ResearchJob.id == job_id, ResearchJob.status.not_in(["done", "failed"]))
            .values(status=status)
        )
        await self._db.commit()

    async def update_progress(
        self,
        job_id: str,
        status: str | None,
        step_logs: list[dict] | None,
        checkpoint: dict | None = None,
    ) -> None:
        """Save finished steps, so a reopened page shows the run and a stopped one can go on."""
        values: dict[str, Any] = {}
        if status:
            values["status"] = status
        if step_logs:
            values["step_logs_json"] = step_logs
        if checkpoint:
            values["checkpoint_json"] = checkpoint
        if not values:
            return
        await self._db.execute(
            update(ResearchJob)
            .where(ResearchJob.id == job_id, ResearchJob.status.not_in(["done", "failed"]))
            .values(**values)
        )
        await self._db.commit()

    async def delete(self, job_id: str) -> bool:
        """Remove a finished investigation. A running one must be cancelled first."""
        result = await self._db.execute(
            delete(ResearchJob).where(
                ResearchJob.id == job_id, ResearchJob.status.in_(["done", "failed"])
            )
        )
        await self._db.commit()
        return bool(result.rowcount)

    async def update_result(
        self,
        job_id: str,
        report_markdown: str,
        sources_json: list[dict],
        evidence_json: list[dict] | None = None,
        step_logs_json: list[dict] | None = None,
        trace_url: str | None = None,
    ) -> bool:
        values: dict[str, Any] = {
            "status": "done",
            "report_markdown": report_markdown,
            "sources_json": sources_json,
            "checkpoint_json": None,
            "completed_at": datetime.utcnow(),
        }
        if evidence_json is not None:
            values["evidence_json"] = evidence_json
        if step_logs_json is not None:
            values["step_logs_json"] = step_logs_json
        if trace_url is not None:
            values["trace_url"] = trace_url

        result = await self._db.execute(
            update(ResearchJob)
            .where(ResearchJob.id == job_id, ResearchJob.status.not_in(["done", "failed"]))
            .values(**values)
        )
        await self._db.commit()
        return bool(result.rowcount)

    async def cancel(self, job_id: str) -> bool:
        result = await self._db.execute(
            update(ResearchJob)
            .where(ResearchJob.id == job_id, ResearchJob.status.not_in(["done", "failed"]))
            .values(status="failed", error="Cancelled by user", completed_at=datetime.utcnow())
        )
        await self._db.commit()
        return bool(result.rowcount)

    async def update_error(self, job_id: str, error_message: str) -> None:
        await self._db.execute(
            update(ResearchJob)
            .where(ResearchJob.id == job_id, ResearchJob.status.not_in(["done", "failed"]))
            .values(status="failed", error=error_message, completed_at=datetime.utcnow())
        )
        await self._db.commit()

    async def checkpoint(self, job_id: str) -> dict | None:
        """What a stopped investigation had finished, when anything was."""
        found = await self._db.execute(
            select(ResearchJob.checkpoint_json).where(ResearchJob.id == job_id)
        )
        return found.scalar_one_or_none()

    async def can_resume(self, job_id: str) -> bool:
        found = await self._db.execute(
            select(ResearchJob.id).where(
                ResearchJob.id == job_id,
                ResearchJob.status == "failed",
                ResearchJob.checkpoint_json.is_not(None),
            )
        )
        return found.scalar_one_or_none() is not None

    async def reopen(self, job_id: str, provider: str, model: str) -> bool:
        """Put a stopped investigation back in the queue. Only one request can succeed."""
        result = await self._db.execute(
            update(ResearchJob)
            .where(
                ResearchJob.id == job_id,
                ResearchJob.status == "failed",
                ResearchJob.checkpoint_json.is_not(None),
            )
            .values(
                status="queued",
                error=None,
                completed_at=None,
                resumed_at=datetime.utcnow(),
                provider=provider,
                model=model,
            )
        )
        await self._db.commit()
        return bool(result.rowcount)

    async def list_recent(self, limit: int = 25) -> Sequence[ResearchJob]:
        result = await self._db.execute(
            select(ResearchJob).order_by(ResearchJob.created_at.desc()).limit(limit)
        )
        return result.scalars().all()

    async def documents_in_use(self) -> set[str]:
        """The person's own files that some investigation still refers to."""
        rows = await self._db.execute(select(ResearchJob.settings_json))
        return {name for row in rows.scalars() for name in (row or {}).get("documents") or []}

    async def save_answer(self, job_id: str, entry: dict) -> list[dict]:
        """Add a question asked about a finished report, with its answer."""
        job = await self.get(job_id)
        if not job:
            return []
        job.asked_json = [*(job.asked_json or []), entry]
        await self._db.commit()
        return job.asked_json

    async def recover_interrupted(self):
        await self._db.execute(
            update(ResearchJob)
            .where(ResearchJob.status.not_in(["done", "failed"]))
            .values(
                status="failed",
                error="Noevra was closed before this investigation finished.",
                completed_at=datetime.utcnow(),
            )
        )
        await self._db.commit()
