"""Pydantic data models shared across the scraper.

`JobPosting` is the unified, normalized representation that every scraper
(Greenhouse, Lever, Indeed, LinkedIn) must produce. `JobAnalysis` is the
structured data extracted by the local LLM (see Part 3 / analyzer.py).
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class JobSource(str, Enum):
    """Where a job posting came from."""

    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    INDEED = "indeed"
    LINKEDIN = "linkedin"


class JobPosting(BaseModel):
    """Unified, normalized job posting.

    `id` is deterministic (derived from the canonical URL) so the same posting
    scraped twice produces the same id. Deduplication in the DB is by URL, and
    this id gives us a stable primary key.
    """

    id: str = Field(..., description="Stable id derived from the URL.")
    title: str
    company: str
    location: Optional[str] = None
    url: str
    description: Optional[str] = None
    posted_date: Optional[str] = None  # ISO-8601 string when known, else None
    source: JobSource
    raw_json: dict[str, Any] = Field(
        default_factory=dict,
        description="Original payload from the source for debugging/auditing.",
    )

    @field_validator("title", "company", "url")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if v is None or not str(v).strip():
            raise ValueError("must not be blank")
        return str(v).strip()

    @classmethod
    def make_id(cls, url: str) -> str:
        """Deterministic id from the canonical job URL."""
        return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:24]

    @classmethod
    def build(
        cls,
        *,
        title: str,
        company: str,
        url: str,
        source: JobSource,
        location: Optional[str] = None,
        description: Optional[str] = None,
        posted_date: Optional[str] = None,
        raw_json: Optional[dict[str, Any]] = None,
    ) -> "JobPosting":
        """Convenience constructor that fills in the deterministic id."""
        return cls(
            id=cls.make_id(url),
            title=title,
            company=company,
            location=location,
            url=url,
            description=description,
            posted_date=posted_date,
            source=source,
            raw_json=raw_json or {},
        )


class SeniorityLevel(str, Enum):
    INTERN = "intern"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    STAFF = "staff"
    LEAD = "lead"
    PRINCIPAL = "principal"
    EXECUTIVE = "executive"
    UNKNOWN = "unknown"


class JobAnalysis(BaseModel):
    """Structured data extracted from a job description by the local LLM."""

    job_id: str
    required_skills: list[str] = Field(default_factory=list)
    nice_to_have_skills: list[str] = Field(default_factory=list)
    seniority_level: SeniorityLevel = SeniorityLevel.UNKNOWN
    is_remote: Optional[bool] = None
    estimated_salary_range: Optional[str] = None
    analyzed_at: str = Field(
        default_factory=lambda: datetime.utcnow().isoformat(timespec="seconds")
    )

    @field_validator("seniority_level", mode="before")
    @classmethod
    def _coerce_seniority(cls, v: Any) -> Any:
        """Be forgiving about whatever string the LLM returns."""
        if v is None:
            return SeniorityLevel.UNKNOWN
        if isinstance(v, SeniorityLevel):
            return v
        text = str(v).strip().lower()
        for level in SeniorityLevel:
            if level.value == text:
                return level
        # Map a few common synonyms.
        synonyms = {
            "entry": SeniorityLevel.JUNIOR,
            "entry-level": SeniorityLevel.JUNIOR,
            "associate": SeniorityLevel.JUNIOR,
            "mid-level": SeniorityLevel.MID,
            "midlevel": SeniorityLevel.MID,
            "sr": SeniorityLevel.SENIOR,
            "sr.": SeniorityLevel.SENIOR,
        }
        return synonyms.get(text, SeniorityLevel.UNKNOWN)
