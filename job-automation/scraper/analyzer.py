"""JobAnalyzer — uses the local LLM to extract structured data from postings.

For each job it asks the model (via Ollama) to return strict JSON with:
    required_skills[], nice_to_have_skills[], seniority_level,
    is_remote, estimated_salary_range

Results are validated into a `JobAnalysis` model and stored in SQLite alongside
the raw job. If Ollama is unavailable or returns garbage, the job is left
unprocessed (so a later run can retry) and we move on — no silent crash.
"""

from __future__ import annotations

import structlog

from db import DatabaseManager
from models import JobAnalysis, JobPosting
from ollama_client import OllamaClient, OllamaUnavailable

log = structlog.get_logger(__name__)

_SYSTEM = (
    "You are a precise information-extraction engine for job postings. "
    "You always reply with a single valid JSON object and nothing else."
)

_PROMPT_TEMPLATE = """\
Extract structured data from the following job posting.

Return a JSON object with EXACTLY these keys:
- "required_skills": array of strings (hard requirements)
- "nice_to_have_skills": array of strings (preferred but optional)
- "seniority_level": one of "intern","junior","mid","senior","staff","lead","principal","executive","unknown"
- "is_remote": boolean or null if unclear
- "estimated_salary_range": string like "$120k-$150k" or null if not stated/derivable

Job title: {title}
Company: {company}
Location: {location}

Job description:
\"\"\"
{description}
\"\"\"
"""


class JobAnalyzer:
    def __init__(self, client: OllamaClient, db: DatabaseManager) -> None:
        self._client = client
        self._db = db

    async def analyze_job(self, job: JobPosting) -> JobAnalysis | None:
        """Analyze a single job. Returns None if the LLM was unavailable."""
        prompt = _PROMPT_TEMPLATE.format(
            title=job.title,
            company=job.company,
            location=job.location or "Not specified",
            description=(job.description or "No description provided.")[:8000],
        )
        try:
            data = await self._client.generate_json(prompt, system=_SYSTEM)
        except OllamaUnavailable as exc:
            log.warning("analyzer.unavailable", job_id=job.id, error=str(exc))
            return None

        try:
            analysis = JobAnalysis(
                job_id=job.id,
                required_skills=_as_str_list(data.get("required_skills")),
                nice_to_have_skills=_as_str_list(data.get("nice_to_have_skills")),
                seniority_level=data.get("seniority_level", "unknown"),
                is_remote=_as_opt_bool(data.get("is_remote")),
                estimated_salary_range=_as_opt_str(data.get("estimated_salary_range")),
            )
        except Exception as exc:  # noqa: BLE001 - validation issues -> skip, don't crash
            log.warning("analyzer.validation_failed", job_id=job.id, error=str(exc))
            return None

        await self._db.save_analysis(analysis)
        log.info(
            "analyzer.done",
            job_id=job.id,
            seniority=analysis.seniority_level.value,
            required=len(analysis.required_skills),
        )
        return analysis

    async def analyze_unprocessed(self) -> int:
        """Analyze every job lacking an analysis row. Returns count analyzed.

        Performs a single health check up front; if Ollama is down we skip the
        whole pass (the jobs remain unprocessed for a future run).
        """
        if not await self._client.health():
            log.warning("analyzer.skipped_ollama_down", model=self._client.model)
            return 0

        jobs = await self._db.get_unprocessed_jobs()
        log.info("analyzer.start", pending=len(jobs))
        analyzed = 0
        for job in jobs:
            result = await self.analyze_job(job)
            if result is not None:
                analyzed += 1
        log.info("analyzer.finished", analyzed=analyzed, pending=len(jobs))
        return analyzed


def _as_str_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _as_opt_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"true", "yes", "remote"}:
            return True
        if low in {"false", "no", "onsite", "on-site"}:
            return False
    return None


def _as_opt_str(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None
