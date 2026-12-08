"""Extensible Tree-sitter language registry and source parser."""

from collections.abc import Callable
from dataclasses import dataclass

from tree_sitter import Language, Node, Parser, Tree
import tree_sitter_c
import tree_sitter_cpp
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript

from app.schemas.ingestion import ParsingErrorDetail


@dataclass(slots=True)
class ParsedSourceTree:
    """Result of parsing a source file with Tree-sitter."""

    tree: Tree
    language: str
    grammar_key: str
    has_syntax_error: bool
    syntax_errors: list[ParsingErrorDetail]


class LanguageParserRegistry:
    """Registry mapping grammar keys to compiled Tree-sitter Language objects."""

    def __init__(self) -> None:
        self._loaders: dict[str, Callable[[], object]] = {}
        self._languages: dict[str, Language] = {}

    def register(self, grammar_key: str, loader: Callable[[], object]) -> None:
        """Register a grammar loader under a canonical grammar key."""
        self._loaders[grammar_key] = loader
        self._languages.pop(grammar_key, None)

    def supports(self, grammar_key: str) -> bool:
        """Return True when a grammar key is registered."""
        return grammar_key in self._loaders

    def get_language(self, grammar_key: str) -> Language:
        """Lazily load and cache the Tree-sitter Language for a grammar key."""
        if grammar_key not in self._languages:
            loader = self._loaders.get(grammar_key)
            if loader is None:
                raise KeyError(f"Unsupported Tree-sitter grammar key: {grammar_key}")
            self._languages[grammar_key] = Language(loader())
        return self._languages[grammar_key]

    def create_parser(self, grammar_key: str) -> Parser:
        """Create a fresh Tree-sitter Parser bound to the requested grammar."""
        return Parser(self.get_language(grammar_key))


def build_default_registry() -> LanguageParserRegistry:
    """Build the default Milestone 2 Tree-sitter language registry."""
    registry = LanguageParserRegistry()
    registry.register("python", tree_sitter_python.language)
    registry.register("javascript", tree_sitter_javascript.language)
    registry.register("typescript", tree_sitter_typescript.language_typescript)
    registry.register("tsx", tree_sitter_typescript.language_tsx)
    registry.register("java", tree_sitter_java.language)
    registry.register("c", tree_sitter_c.language)
    registry.register("cpp", tree_sitter_cpp.language)
    return registry


DEFAULT_PARSER_REGISTRY = build_default_registry()


def _collect_syntax_errors(
    root: Node,
    *,
    relative_path: str,
    language: str,
    max_errors: int = 25,
) -> list[ParsingErrorDetail]:
    """Iteratively collect ERROR and MISSING AST nodes with 1-based line numbers."""
    errors: list[ParsingErrorDetail] = []
    stack: list[Node] = [root]

    while stack and len(errors) < max_errors:
        node = stack.pop()
        if node.type == "ERROR":
            errors.append(
                ParsingErrorDetail(
                    relative_path=relative_path,
                    language=language,
                    error_type="syntax_error",
                    message="Tree-sitter detected a syntax error in source code.",
                    line=node.start_point.row + 1,
                )
            )
            continue
        if node.is_missing:
            errors.append(
                ParsingErrorDetail(
                    relative_path=relative_path,
                    language=language,
                    error_type="missing_token",
                    message=f"Tree-sitter expected missing token '{node.type}'.",
                    line=node.start_point.row + 1,
                )
            )
            continue

        if node.has_error:
            for child in reversed(node.children):
                if child.has_error or child.is_missing or child.type == "ERROR":
                    stack.append(child)

    return errors


def parse_source_bytes(
    content_bytes: bytes,
    *,
    relative_path: str,
    language: str,
    grammar_key: str,
    registry: LanguageParserRegistry = DEFAULT_PARSER_REGISTRY,
) -> ParsedSourceTree:
    """Parse source code bytes using Tree-sitter and capture syntax errors gracefully."""
    parser = registry.create_parser(grammar_key)
    tree = parser.parse(content_bytes)
    has_error = bool(tree.root_node.has_error)
    syntax_errors = (
        _collect_syntax_errors(
            tree.root_node,
            relative_path=relative_path,
            language=language,
        )
        if has_error
        else []
    )

    return ParsedSourceTree(
        tree=tree,
        language=language,
        grammar_key=grammar_key,
        has_syntax_error=has_error,
        syntax_errors=syntax_errors,
    )
