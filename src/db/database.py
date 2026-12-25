"""SQLAlchemy async database setup."""

from __future__ import annotations
from pathlib import Path
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from src.config import get_settings

settings = get_settings()

engine = create_async_engine(
    settings.database_url,
    echo=False,
    pool_pre_ping=True,
    # Investigations running side by side save their steps at the same moments.
    connect_args={"timeout": 30} if settings.database_url.startswith("sqlite") else {},
)

if engine.url.drivername.startswith("sqlite"):

    @event.listens_for(engine.sync_engine, "connect")
    def let_readers_and_writers_overlap(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()


async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    """Dependency for FastAPI route handlers."""
    async with async_session_maker() as session:
        yield session


async def init_db() -> None:
    """Create all tables and migrate columns if needed."""
    if engine.url.drivername.startswith("sqlite") and engine.url.database not in (
        None,
        "",
        ":memory:",
    ):
        Path(engine.url.database).parent.mkdir(parents=True, exist_ok=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        from sqlalchemy import inspect

        columns = await conn.run_sync(
            lambda sync: {col["name"] for col in inspect(sync).get_columns("research_jobs")}
        )
        # Migrate columns if existing database has older schema
        for col, col_type in [
            ("provider", "VARCHAR(50) DEFAULT 'groq'"),
            ("model", "VARCHAR(100) DEFAULT 'llama-3.3-70b-versatile'"),
            ("depth", "VARCHAR(20) DEFAULT 'standard'"),
            ("evidence_json", "JSON"),
            ("step_logs_json", "JSON"),
            ("settings_json", "JSON"),
            ("asked_json", "JSON"),
            ("checkpoint_json", "JSON"),
            ("resumed_at", "DATETIME"),
        ]:
            if col not in columns:
                await conn.exec_driver_sql(
                    f"ALTER TABLE research_jobs ADD COLUMN {col} {col_type};"
                )
