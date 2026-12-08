"""Repository-isolated persistent storage for Milestone 7 review runs and findings."""

import asyncio
from datetime import datetime, timezone
import json
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models.code_review import ReviewFindingRecord, ReviewRunRecord
from app.schemas.code_review import (
    FindingCategory,
    FindingConfidence,
    FindingSeverity,
    FindingSourceType,
    FindingStatus,
    ReviewFinding,
    ReviewRunResponse,
    ReviewScope,
    ReviewStatus,
    ReviewSummaryCounts,
)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class ReviewStoreProtocol(Protocol):
    """Replaceable persistence interface for code review runs and findings."""

    async def save_review_run(
        self, run: ReviewRunResponse, findings: list[ReviewFinding]
    ) -> None: ...

    async def get_review_run(
        self, repository_id: str, review_id: str
    ) -> ReviewRunResponse | None: ...

    async def list_review_runs(
        self, repository_id: str, *, limit: int = 25
    ) -> list[ReviewRunResponse]: ...

    async def query_review_findings(
        self,
        repository_id: str,
        review_id: str,
        *,
        severity: FindingSeverity | None = None,
        category: FindingCategory | None = None,
        source_type: FindingSourceType | None = None,
        language: str | None = None,
        file_path: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[ReviewFinding], int]: ...

    async def get_finding(
        self, repository_id: str, finding_id: str
    ) -> ReviewFinding | None: ...


def _run_record_to_schema(row: ReviewRunRecord) -> ReviewRunResponse:
    counts_raw = json.loads(row.counts_json or "{}")
    return ReviewRunResponse(
        review_id=row.review_id,
        repository_id=row.repository_id,
        status=ReviewStatus(row.status),
        scope=ReviewScope(row.scope),
        ai_requested=row.ai_requested,
        ai_used=row.ai_used,
        ai_unavailable_reason=row.ai_unavailable_reason,
        model=row.model,
        files_scanned=row.files_scanned,
        rules_executed=row.rules_executed,
        counts=ReviewSummaryCounts(**counts_raw),
        prioritization_explanation=row.prioritization_explanation,
        limitations=json.loads(row.limitations_json or "[]"),
        usage=json.loads(row.usage_json or "{}"),
        started_at=_ensure_utc(row.started_at) or datetime.now(timezone.utc),
        completed_at=_ensure_utc(row.completed_at),
        error_message=row.error_message,
    )


def _finding_record_to_schema(row: ReviewFindingRecord) -> ReviewFinding:
    return ReviewFinding(
        finding_id=row.finding_id,
        review_id=row.review_id,
        repository_id=row.repository_id,
        title=row.title,
        description=row.description,
        category=FindingCategory(row.category),
        severity=FindingSeverity(row.severity),
        confidence=FindingConfidence(row.confidence),
        source_type=FindingSourceType(row.source_type),
        status=FindingStatus(row.status),
        file_path=row.file_path,
        start_line=row.start_line,
        end_line=row.end_line,
        evidence=row.evidence,
        recommendation=row.recommendation,
        rule_id=row.rule_id,
        language=row.language,
        cwe_id=row.cwe_id,
        owasp_category=row.owasp_category,
        owasp_reference=row.owasp_reference,
        priority_score=row.priority_score,
        priority_rationale=row.priority_rationale,
        related_symbols=json.loads(row.related_symbols_json or "[]"),
        reachability_notes=row.reachability_notes,
        metadata=json.loads(row.metadata_json or "{}"),
    )


class SQLAlchemyReviewStore:
    """SQLAlchemy-backed repository-isolated persistence for code review runs & findings."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def _save_review_run_sync(
        self, run: ReviewRunResponse, findings: list[ReviewFinding]
    ) -> None:
        with self._session_factory() as session:
            run_row = ReviewRunRecord(
                review_id=run.review_id,
                repository_id=run.repository_id,
                status=run.status.value,
                scope=run.scope.value,
                ai_requested=run.ai_requested,
                ai_used=run.ai_used,
                ai_unavailable_reason=run.ai_unavailable_reason,
                model=run.model,
                files_scanned=run.files_scanned,
                rules_executed=run.rules_executed,
                counts_json=json.dumps(run.counts.model_dump()),
                prioritization_explanation=run.prioritization_explanation,
                limitations_json=json.dumps(run.limitations),
                usage_json=json.dumps(run.usage),
                started_at=run.started_at,
                completed_at=run.completed_at,
                error_message=run.error_message,
            )
            session.add(run_row)
            session.flush()

            if findings:
                seen_ids: set[str] = set()
                rows: list[ReviewFindingRecord] = []
                for f in findings:
                    if f.finding_id in seen_ids:
                        continue
                    seen_ids.add(f.finding_id)
                    rows.append(
                        ReviewFindingRecord(
                            finding_id=f.finding_id,
                            review_id=run.review_id,
                            repository_id=run.repository_id,
                            title=f.title,
                            description=f.description,
                            category=f.category.value,
                            severity=f.severity.value,
                            confidence=f.confidence.value,
                            source_type=f.source_type.value,
                            status=f.status.value,
                            file_path=f.file_path,
                            start_line=f.start_line,
                            end_line=f.end_line,
                            evidence=f.evidence,
                            recommendation=f.recommendation,
                            rule_id=f.rule_id,
                            language=f.language,
                            cwe_id=f.cwe_id,
                            owasp_category=f.owasp_category,
                            owasp_reference=f.owasp_reference,
                            priority_score=f.priority_score,
                            priority_rationale=f.priority_rationale,
                            related_symbols_json=json.dumps(f.related_symbols),
                            reachability_notes=f.reachability_notes,
                            metadata_json=json.dumps(f.metadata),
                        )
                    )
                session.add_all(rows)
            session.commit()

    async def save_review_run(
        self, run: ReviewRunResponse, findings: list[ReviewFinding]
    ) -> None:
        """Persist a completed or fallback review run and its validated findings."""
        await asyncio.to_thread(self._save_review_run_sync, run, findings)

    def _get_review_run_sync(
        self, repository_id: str, review_id: str
    ) -> ReviewRunResponse | None:
        with self._session_factory() as session:
            stmt = select(ReviewRunRecord).where(
                ReviewRunRecord.repository_id == repository_id,
                ReviewRunRecord.review_id == review_id,
            )
            row = session.execute(stmt).scalar_one_or_none()
            return _run_record_to_schema(row) if row is not None else None

    async def get_review_run(
        self, repository_id: str, review_id: str
    ) -> ReviewRunResponse | None:
        """Load a single review run enforcing repository ownership."""
        return await asyncio.to_thread(self._get_review_run_sync, repository_id, review_id)

    def _list_review_runs_sync(
        self, repository_id: str, limit: int
    ) -> list[ReviewRunResponse]:
        with self._session_factory() as session:
            stmt = (
                select(ReviewRunRecord)
                .where(ReviewRunRecord.repository_id == repository_id)
                .order_by(ReviewRunRecord.started_at.desc())
                .limit(limit)
            )
            rows = session.execute(stmt).scalars().all()
            return [_run_record_to_schema(r) for r in rows]

    async def list_review_runs(
        self, repository_id: str, *, limit: int = 25
    ) -> list[ReviewRunResponse]:
        """List historical review runs for a repository newest-first."""
        return await asyncio.to_thread(self._list_review_runs_sync, repository_id, limit)

    def _query_review_findings_sync(
        self,
        repository_id: str,
        review_id: str,
        *,
        severity: FindingSeverity | None,
        category: FindingCategory | None,
        source_type: FindingSourceType | None,
        language: str | None,
        file_path: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[ReviewFinding], int]:
        with self._session_factory() as session:
            filters = [
                ReviewFindingRecord.repository_id == repository_id,
                ReviewFindingRecord.review_id == review_id,
            ]
            if severity is not None:
                filters.append(ReviewFindingRecord.severity == severity.value)
            if category is not None:
                filters.append(ReviewFindingRecord.category == category.value)
            if source_type is not None:
                filters.append(ReviewFindingRecord.source_type == source_type.value)
            if language is not None:
                filters.append(ReviewFindingRecord.language == language.lower())
            if file_path is not None:
                filters.append(ReviewFindingRecord.file_path.ilike(f"%{file_path}%"))

            count_stmt = select(func.count(ReviewFindingRecord.id)).where(*filters)
            total = int(session.execute(count_stmt).scalar_one() or 0)

            rows_stmt = (
                select(ReviewFindingRecord)
                .where(*filters)
                .order_by(
                    ReviewFindingRecord.priority_score.desc(),
                    ReviewFindingRecord.file_path.asc(),
                    ReviewFindingRecord.start_line.asc(),
                )
                .offset(offset)
                .limit(limit)
            )
            rows = session.execute(rows_stmt).scalars().all()
            return [_finding_record_to_schema(r) for r in rows], total

    async def query_review_findings(
        self,
        repository_id: str,
        review_id: str,
        *,
        severity: FindingSeverity | None = None,
        category: FindingCategory | None = None,
        source_type: FindingSourceType | None = None,
        language: str | None = None,
        file_path: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[ReviewFinding], int]:
        """Filter and paginate findings belonging strictly to repository_id and review_id."""
        return await asyncio.to_thread(
            self._query_review_findings_sync,
            repository_id,
            review_id,
            severity=severity,
            category=category,
            source_type=source_type,
            language=language,
            file_path=file_path,
            limit=limit,
            offset=offset,
        )

    def _get_finding_sync(
        self, repository_id: str, finding_id: str
    ) -> ReviewFinding | None:
        with self._session_factory() as session:
            stmt = (
                select(ReviewFindingRecord)
                .where(
                    ReviewFindingRecord.repository_id == repository_id,
                    ReviewFindingRecord.finding_id == finding_id,
                )
                .order_by(ReviewFindingRecord.created_at.desc())
            )
            row = session.execute(stmt).scalars().first()
            return _finding_record_to_schema(row) if row is not None else None

    async def get_finding(
        self, repository_id: str, finding_id: str
    ) -> ReviewFinding | None:
        """Fetch latest finding by repository_id and finding_id."""
        return await asyncio.to_thread(self._get_finding_sync, repository_id, finding_id)
