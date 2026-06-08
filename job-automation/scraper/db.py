"""Async SQLite persistence via aiosqlite.

Two tables:
  - jobs:     one row per posting, deduplicated by URL (UNIQUE).
  - analyses: one row per job_id, the LLM-extracted structured data.

`get_unprocessed_jobs()` returns jobs that do not yet have an analysis row,
which is what the JobAnalyzer (Part 3) consumes.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

import aiosqlite
import structlog

from models import JobAnalysis, JobPosting, JobSource

log = structlog.get_logger(__name__)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    company      TEXT NOT NULL,
    location     TEXT,
    url          TEXT NOT NULL UNIQUE,
    description  TEXT,
    posted_date  TEXT,
    source       TEXT NOT NULL,
    raw_json     TEXT NOT NULL,
    scraped_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS analyses (
    job_id                TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    required_skills       TEXT NOT NULL,
    nice_to_have_skills   TEXT NOT NULL,
    seniority_level       TEXT NOT NULL,
    is_remote             INTEGER,
    estimated_salary_range TEXT,
    analyzed_at           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source);
"""


class DatabaseManager:
    """Owns the aiosqlite connection and all read/write operations."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._db: Optional[aiosqlite.Connection] = None

    async def init(self) -> None:
        """Open the connection and create tables if needed. Call once at start."""
        self._db = await aiosqlite.connect(self._path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA foreign_keys = ON;")
        await self._db.executescript(_SCHEMA)
        await self._db.commit()
        log.info("db.ready", path=self._path)

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    def _require_db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("DatabaseManager.init() must be called before use")
        return self._db

    # ----- writes ----------------------------------------------------------

    async def save_job(self, job: JobPosting) -> bool:
        """Insert a job, deduplicating by URL.

        Returns True if a new row was inserted, False if it already existed.
        """
        db = self._require_db()
        try:
            cursor = await db.execute(
                """
                INSERT INTO jobs
                    (id, title, company, location, url, description,
                     posted_date, source, raw_json, scraped_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO NOTHING
                """,
                (
                    job.id,
                    job.title,
                    job.company,
                    job.location,
                    job.url,
                    job.description,
                    job.posted_date,
                    job.source.value,
                    json.dumps(job.raw_json, ensure_ascii=False),
                    datetime.utcnow().isoformat(timespec="seconds"),
                ),
            )
            await db.commit()
            inserted = cursor.rowcount > 0
            log.debug(
                "db.save_job",
                id=job.id,
                company=job.company,
                inserted=inserted,
                source=job.source.value,
            )
            return inserted
        except aiosqlite.Error as exc:
            # Explicit failure — never swallow DB errors silently.
            log.error("db.save_job_failed", id=job.id, url=job.url, error=str(exc))
            raise

    async def save_analysis(self, analysis: JobAnalysis) -> None:
        """Upsert the LLM analysis for a job."""
        db = self._require_db()
        try:
            await db.execute(
                """
                INSERT INTO analyses
                    (job_id, required_skills, nice_to_have_skills,
                     seniority_level, is_remote, estimated_salary_range, analyzed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    required_skills        = excluded.required_skills,
                    nice_to_have_skills    = excluded.nice_to_have_skills,
                    seniority_level        = excluded.seniority_level,
                    is_remote              = excluded.is_remote,
                    estimated_salary_range = excluded.estimated_salary_range,
                    analyzed_at            = excluded.analyzed_at
                """,
                (
                    analysis.job_id,
                    json.dumps(analysis.required_skills, ensure_ascii=False),
                    json.dumps(analysis.nice_to_have_skills, ensure_ascii=False),
                    analysis.seniority_level.value,
                    None if analysis.is_remote is None else int(analysis.is_remote),
                    analysis.estimated_salary_range,
                    analysis.analyzed_at,
                ),
            )
            await db.commit()
            log.debug("db.save_analysis", job_id=analysis.job_id)
        except aiosqlite.Error as exc:
            log.error("db.save_analysis_failed", job_id=analysis.job_id, error=str(exc))
            raise

    # ----- reads -----------------------------------------------------------

    async def get_all_jobs(self) -> list[JobPosting]:
        """Return every stored job as JobPosting models."""
        db = self._require_db()
        async with db.execute(
            "SELECT * FROM jobs ORDER BY scraped_at DESC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_job(row) for row in rows]

    async def get_unprocessed_jobs(self) -> list[JobPosting]:
        """Return jobs that have no analysis row yet (for the LLM pass)."""
        db = self._require_db()
        async with db.execute(
            """
            SELECT j.* FROM jobs j
            LEFT JOIN analyses a ON a.job_id = j.id
            WHERE a.job_id IS NULL
            ORDER BY j.scraped_at DESC
            """
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_job(row) for row in rows]

    @staticmethod
    def _row_to_job(row: aiosqlite.Row) -> JobPosting:
        return JobPosting(
            id=row["id"],
            title=row["title"],
            company=row["company"],
            location=row["location"],
            url=row["url"],
            description=row["description"],
            posted_date=row["posted_date"],
            source=JobSource(row["source"]),
            raw_json=json.loads(row["raw_json"]) if row["raw_json"] else {},
        )
