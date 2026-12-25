"""Unit tests for JobRepository."""

import pytest
from unittest.mock import AsyncMock, MagicMock
from src.repositories.job_repository import JobRepository


@pytest.fixture
def mock_db():
    db = AsyncMock()
    db.add = MagicMock()
    return db


@pytest.mark.asyncio
async def test_create_job(mock_db):
    repo = JobRepository(mock_db)
    job = await repo.create(job_id="test-123", query="Test query", depth="quick", sources_limit=10)
    assert job.id == "test-123"
    mock_db.add.assert_called_once()
    mock_db.commit.assert_called_once()
    mock_db.refresh.assert_called_once()


@pytest.mark.asyncio
async def test_update_status(mock_db):
    repo = JobRepository(mock_db)
    await repo.update_status("test-123", "researching")
    mock_db.execute.assert_called_once()
    mock_db.commit.assert_called_once()


@pytest.mark.asyncio
async def test_update_error(mock_db):
    repo = JobRepository(mock_db)
    await repo.update_error("test-123", "API timeout")
    mock_db.execute.assert_called_once()
    mock_db.commit.assert_called_once()


@pytest.mark.asyncio
async def test_progress_is_saved_and_only_finished_jobs_can_be_deleted():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from src.db.database import Base

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        repo = JobRepository(db)
        await repo.create("job", "A scientific question")
        await repo.update_progress("job", "verifying", [{"node": "researcher"}])
        job = await repo.get("job")
        assert job.status == "verifying" and job.step_logs_json == [{"node": "researcher"}]
        assert not await repo.delete("job")
        await repo.update_error("job", "First reason")
        await repo.update_error("job", "Later reason")
        assert not await repo.can_resume("job") and not await repo.reopen("job", "p", "m")
        job = await repo.get("job")
        assert job.error == "First reason" and job.completed_at
        assert await repo.delete("job") and await repo.get("job") is None
    await engine.dispose()
