"""Programming language detection registry for Tree-sitter parsing."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class LanguageSpec:
    """Mapping between a canonical language label and its Tree-sitter grammar key."""

    language: str
    grammar_key: str


_EXTENSION_REGISTRY: dict[str, LanguageSpec] = {
    ".py": LanguageSpec(language="python", grammar_key="python"),
    ".pyi": LanguageSpec(language="python", grammar_key="python"),
    ".js": LanguageSpec(language="javascript", grammar_key="javascript"),
    ".jsx": LanguageSpec(language="javascript", grammar_key="javascript"),
    ".mjs": LanguageSpec(language="javascript", grammar_key="javascript"),
    ".cjs": LanguageSpec(language="javascript", grammar_key="javascript"),
    ".ts": LanguageSpec(language="typescript", grammar_key="typescript"),
    ".tsx": LanguageSpec(language="typescript", grammar_key="tsx"),
    ".java": LanguageSpec(language="java", grammar_key="java"),
    ".c": LanguageSpec(language="c", grammar_key="c"),
    ".h": LanguageSpec(language="c", grammar_key="c"),
    ".cpp": LanguageSpec(language="cpp", grammar_key="cpp"),
    ".cc": LanguageSpec(language="cpp", grammar_key="cpp"),
    ".cxx": LanguageSpec(language="cpp", grammar_key="cpp"),
    ".hpp": LanguageSpec(language="cpp", grammar_key="cpp"),
    ".hxx": LanguageSpec(language="cpp", grammar_key="cpp"),
    ".hh": LanguageSpec(language="cpp", grammar_key="cpp"),
}


def detect_language(file_path: str | Path) -> LanguageSpec | None:
    """Detect supported programming language from a file path extension."""
    suffix = Path(file_path).suffix.lower()
    if not suffix:
        return None
    return _EXTENSION_REGISTRY.get(suffix)


def supported_languages() -> tuple[str, ...]:
    """Return canonical names of all languages supported by Tree-sitter parsing."""
    return ("python", "javascript", "typescript", "java", "c", "cpp")
