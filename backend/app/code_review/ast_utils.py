"""Shared Tree-sitter AST utilities for Milestone 7 deterministic rules."""

from collections.abc import Iterable

from tree_sitter import Node

from app.code_review.secret_redactor import redact_line_secrets
from app.ingestion.chunk_extractor import _node_text
from app.schemas.code_intelligence import CodeSymbol


def snippet_for_lines(
    lines: list[str],
    start_line: int,
    end_line: int,
    *,
    max_lines: int = 8,
    redact_secrets: bool = True,
) -> str:
    """Extract a bounded, line-numbered snippet with secret redaction."""
    if not lines:
        return ""
    safe_start = max(1, start_line)
    safe_end = min(len(lines), max(safe_start, end_line), safe_start + max_lines - 1)
    rendered: list[str] = []
    for idx in range(safe_start, safe_end + 1):
        line_text = lines[idx - 1]
        if redact_secrets:
            line_text = redact_line_secrets(line_text)
        rendered.append(f"{idx}: {line_text}")
    return "\n".join(rendered)


def iter_ast_nodes(root: Node) -> Iterable[Node]:
    """Iterative pre-order traversal of all Tree-sitter AST nodes."""
    stack: list[Node] = [root]
    while stack:
        node = stack.pop()
        yield node
        for child in reversed(node.children):
            stack.append(child)


def node_text(node: Node | None, content_bytes: bytes) -> str:
    """Decode Tree-sitter node text safely."""
    if node is None:
        return ""
    return _node_text(node, content_bytes)


def enclosing_symbol_name(file_symbols: list[CodeSymbol], line_number: int) -> str | None:
    """Return the innermost function/method/class name spanning line_number."""
    best: CodeSymbol | None = None
    best_span = 10**9
    for sym in file_symbols:
        if sym.symbol_type not in {"function", "method", "constructor", "class"}:
            continue
        if sym.start_line <= line_number <= sym.end_line:
            span = sym.end_line - sym.start_line
            if span < best_span:
                best = sym
                best_span = span
    return best.qualified_name if best is not None else None


def is_string_literal_only(node: Node | None) -> bool:
    """Return True when a Tree-sitter node is purely a constant string literal (no interpolation)."""
    if node is None:
        return False
    if node.type == "string":
        # Python f-string or JS template string contains interpolation children
        return not any(
            child.type in {"interpolation", "template_substitution"}
            for child in node.children
        )
    if node.type in {"string_literal", "char_literal"}:
        return True
    if node.type == "template_string":
        return not any(child.type == "template_substitution" for child in node.children)
    if node.type == "parenthesized_expression" and len(node.named_children) == 1:
        return is_string_literal_only(node.named_children[0])
    return False
