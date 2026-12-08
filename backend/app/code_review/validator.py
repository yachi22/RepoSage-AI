"""Finding validation, secret redaction defense-in-depth, deduplication, and prioritization."""

from app.code_review.rule_registry import ParsedReviewFile, RuleRegistry
from app.code_review.secret_redactor import redact_line_secrets
from app.schemas.code_review import (
    FindingConfidence,
    FindingSeverity,
    FindingSourceType,
    FindingStatus,
    ReviewFinding,
)

RESERVED_STATIC_AND_AI_RULES = frozenset(
    {
        "QUAL-STATIC-001",
        "ARCH-STATIC-001",
        "LLM-REVIEW-001",
    }
)

_SEVERITY_WEIGHTS: dict[FindingSeverity, float] = {
    FindingSeverity.CRITICAL: 50.0,
    FindingSeverity.HIGH: 38.0,
    FindingSeverity.MEDIUM: 24.0,
    FindingSeverity.LOW: 12.0,
    FindingSeverity.INFO: 4.0,
}

_CONFIDENCE_WEIGHTS: dict[FindingConfidence, float] = {
    FindingConfidence.HIGH: 30.0,
    FindingConfidence.MEDIUM: 18.0,
    FindingConfidence.LOW: 6.0,
}

_SOURCE_WEIGHTS: dict[FindingSourceType, float] = {
    FindingSourceType.RULE_BASED: 10.0,
    FindingSourceType.STATIC_ANALYSIS: 8.0,
    FindingSourceType.LLM_ASSISTED: 3.0,
}


def compute_priority(finding: ReviewFinding) -> tuple[float, str]:
    """Compute a bounded priority score keeping Severity and Confidence strictly orthogonal."""
    sev_w = _SEVERITY_WEIGHTS[finding.severity]
    conf_w = _CONFIDENCE_WEIGHTS[finding.confidence]
    src_w = _SOURCE_WEIGHTS[finding.source_type]
    reach_w = 10.0 if (finding.reachability_notes and "entry/handler-like" in finding.reachability_notes) else 0.0

    score = min(100.0, round(sev_w + conf_w + src_w + reach_w, 1))
    rationale = (
        f"Priority {score}/100 = Severity({finding.severity.value}:{int(sev_w)}) + "
        f"Confidence({finding.confidence.value}:{int(conf_w)}) + "
        f"Origin({finding.source_type.value}:{int(src_w)})"
    )
    if reach_w > 0:
        rationale += " + EntryCallerReachability(10)"
    return score, rationale


def validate_and_prioritize_findings(
    *,
    repository_id: str,
    raw_findings: list[ReviewFinding],
    parsed_files: dict[str, ParsedReviewFile],
    rule_registry: RuleRegistry,
) -> tuple[list[ReviewFinding], int]:
    """Validate ownership, file paths, line ranges, deduplicate overlaps, and score priority.

    Returns (validated_sorted_findings, rejected_count).
    """
    valid: list[ReviewFinding] = []
    rejected = 0

    for item in raw_findings:
        if item.repository_id != repository_id:
            rejected += 1
            continue

        pf = parsed_files.get(item.file_path)
        if pf is None:
            rejected += 1
            continue

        max_line = max(1, len(pf.lines))
        if item.start_line < 1 or item.end_line < item.start_line or item.end_line > max_line:
            rejected += 1
            continue

        if not (rule_registry.has_rule(item.rule_id) or item.rule_id in RESERVED_STATIC_AND_AI_RULES):
            rejected += 1
            continue

        # Never confuse low confidence with confirmed severity
        normalized_status = item.status
        if item.confidence == FindingConfidence.LOW and normalized_status == FindingStatus.CONFIRMED_PATTERN:
            normalized_status = (
                FindingStatus.HYPOTHESIS
                if item.source_type == FindingSourceType.LLM_ASSISTED
                else FindingStatus.NEEDS_MANUAL_REVIEW
            )

        # Redact any accidental credential tokens in prose or evidence
        safe_evidence = "\n".join(redact_line_secrets(ln) for ln in item.evidence.splitlines())
        safe_desc = redact_line_secrets(item.description)
        safe_title = redact_line_secrets(item.title)

        cleaned = item.model_copy(
            update={
                "status": normalized_status,
                "evidence": safe_evidence or f"{item.start_line}: {redact_line_secrets(pf.lines[item.start_line - 1])}",
                "description": safe_desc,
                "title": safe_title,
            }
        )
        score, rationale = compute_priority(cleaned)
        cleaned = cleaned.model_copy(
            update={
                "priority_score": score,
                "priority_rationale": rationale,
            }
        )
        valid.append(cleaned)

    # Deduplicate: deterministic rules first, then static analysis, then LLM findings
    source_rank = {
        FindingSourceType.RULE_BASED: 0,
        FindingSourceType.STATIC_ANALYSIS: 1,
        FindingSourceType.LLM_ASSISTED: 2,
    }
    valid.sort(key=lambda f: (source_rank[f.source_type], -f.priority_score, f.file_path, f.start_line))

    deduped: list[ReviewFinding] = []
    seen_ids: set[str] = set()

    for candidate in valid:
        if candidate.finding_id in seen_ids:
            continue

        # Suppress overlapping LLM-assisted findings already covered on identical/overlapping lines & category
        overlaps_existing = False
        for existing in deduped:
            if existing.file_path != candidate.file_path:
                continue
            lines_overlap = not (
                candidate.end_line < existing.start_line or candidate.start_line > existing.end_line
            )
            if not lines_overlap:
                continue
            if candidate.rule_id == existing.rule_id:
                overlaps_existing = True
                break
            if (
                candidate.source_type == FindingSourceType.LLM_ASSISTED
                and existing.category == candidate.category
            ):
                overlaps_existing = True
                break

        if overlaps_existing:
            continue

        seen_ids.add(candidate.finding_id)
        deduped.append(candidate)

    deduped.sort(key=lambda f: (-f.priority_score, f.file_path, f.start_line, f.finding_id))
    return deduped, rejected
