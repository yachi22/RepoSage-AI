"""Maintainable rule registry with AST context, CWE, and OWASP Top 10:2021 mappings."""

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib

from app.ingestion.code_parser import ParsedSourceTree
from app.schemas.code_intelligence import CodeSymbol
from app.schemas.code_review import (
    FindingCategory,
    ReviewFinding,
    ReviewScope,
    RuleDefinitionMetadata,
)

OWASP_TOP10_2021_REF = "OWASP Top 10:2021"

SECURITY_CATEGORIES: frozenset[FindingCategory] = frozenset(
    {
        FindingCategory.INJECTION,
        FindingCategory.AUTH_AND_ACCESS,
        FindingCategory.SECRETS,
        FindingCategory.INSECURE_CONFIG,
        FindingCategory.CRYPTOGRAPHY,
        FindingCategory.VALIDATION,
    }
)


def make_finding_id(
    *,
    repository_id: str,
    rule_id: str,
    file_path: str,
    start_line: int,
    end_line: int,
    discriminator: str = "",
) -> str:
    """Create a deterministic, repository-scoped finding identifier."""
    raw = f"{repository_id}:{rule_id}:{file_path}:{start_line}:{end_line}:{discriminator}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


@dataclass(slots=True)
class ParsedReviewFile:
    """Normalized source buffer and Tree-sitter AST parsed once per reviewed file."""

    file_path: str
    language: str
    grammar_key: str
    content_bytes: bytes
    source_text: str
    lines: list[str]
    parsed_tree: ParsedSourceTree


@dataclass(slots=True)
class RuleDetectionContext:
    """Inputs supplied to each deterministic rule detector."""

    repository_id: str
    review_id: str
    parsed_file: ParsedReviewFile
    file_symbols: list[CodeSymbol] = field(default_factory=list)


RuleDetector = Callable[[RuleDetectionContext], list[ReviewFinding]]


@dataclass(slots=True)
class RuleDefinition:
    """Rule metadata paired with its deterministic AST/static detector callable."""

    metadata: RuleDefinitionMetadata
    detector: RuleDetector


class RuleRegistry:
    """Extensible registry holding code review and security analysis rules."""

    def __init__(self) -> None:
        self._rules: dict[str, RuleDefinition] = {}

    def register(self, rule: RuleDefinition) -> None:
        """Register or replace a rule by unique rule_id."""
        self._rules[rule.metadata.rule_id] = rule

    def get(self, rule_id: str) -> RuleDefinition | None:
        """Look up a rule definition by rule_id."""
        return self._rules.get(rule_id)

    def has_rule(self, rule_id: str) -> bool:
        """Return True when rule_id exists in the registry."""
        return rule_id in self._rules

    def set_enabled(self, rule_id: str, enabled: bool) -> None:
        """Enable or disable a rule dynamically."""
        rule = self._rules.get(rule_id)
        if rule is not None:
            rule.metadata.enabled = enabled

    def list_metadata(self) -> list[RuleDefinitionMetadata]:
        """Return public metadata for all registered rules."""
        return [rule.metadata for rule in self._rules.values()]

    def select_rules(
        self,
        *,
        scope: ReviewScope = ReviewScope.FULL,
        languages: list[str] | None = None,
        categories: list[FindingCategory] | None = None,
    ) -> list[RuleDefinition]:
        """Select enabled rules matching review scope, optional language, and category filters."""
        lang_set = {lang.lower() for lang in languages} if languages else None
        cat_set = set(categories) if categories else None
        selected: list[RuleDefinition] = []

        for rule in self._rules.values():
            meta = rule.metadata
            if not meta.enabled:
                continue
            if scope == ReviewScope.SECURITY_ONLY and meta.category not in SECURITY_CATEGORIES:
                continue
            if scope == ReviewScope.QUALITY_ONLY and meta.category in SECURITY_CATEGORIES:
                continue
            if cat_set is not None and meta.category not in cat_set:
                continue
            if lang_set is not None and not (
                lang_set & {lang.lower() for lang in meta.supported_languages}
            ):
                continue
            selected.append(rule)
        return selected

    def run_on_file(
        self,
        context: RuleDetectionContext,
        rules: list[RuleDefinition],
    ) -> list[ReviewFinding]:
        """Execute applicable rules against a single parsed file safely."""
        lang = context.parsed_file.language.lower()
        results: list[ReviewFinding] = []
        for rule in rules:
            supported = {item.lower() for item in rule.metadata.supported_languages}
            if lang not in supported:
                continue
            results.extend(rule.detector(context))
        return results
