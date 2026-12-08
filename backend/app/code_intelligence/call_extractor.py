"""Static function and method call extraction with conservative resolution confidence."""

from dataclasses import dataclass

from tree_sitter import Node

from app.code_intelligence.symbol_extractor import file_path_to_module_name
from app.ingestion.chunk_extractor import _node_text
from app.ingestion.code_parser import ParsedSourceTree
from app.schemas.code_intelligence import CodeDependency, CodeSymbol, ResolutionStatus


@dataclass(frozen=True, slots=True)
class ExtractedCallSite:
    """Raw call site extracted from Tree-sitter AST before cross-file resolution."""

    caller_symbol_id: str
    file_path: str
    language: str
    callee_name: str
    receiver_name: str | None
    line_number: int
    raw_expression: str


@dataclass(frozen=True, slots=True)
class ResolvedCallEdge:
    """Resolved or uncertain static call relationship between two symbols."""

    caller_symbol_id: str
    callee_symbol_id: str
    file_path: str
    line_number: int
    confidence: ResolutionStatus
    raw_expression: str


def _find_enclosing_symbol(
    file_symbols: list[CodeSymbol],
    line_number: int,
) -> CodeSymbol | None:
    """Return the innermost callable or module symbol spanning line_number."""
    best: CodeSymbol | None = None
    best_span = 10**9
    for sym in file_symbols:
        if sym.symbol_type not in {"function", "method", "constructor", "module"}:
            continue
        if sym.start_line <= line_number <= sym.end_line:
            span = sym.end_line - sym.start_line
            # Prefer specific function/method over enclosing module when spans tie
            if span < best_span or (
                span == best_span and sym.symbol_type != "module"
            ):
                best = sym
                best_span = span
    return best


def _split_callee_expression(
    expr_node: Node | None,
    content_bytes: bytes,
    grammar: str,
) -> tuple[str | None, str, str]:
    """Extract (receiver_name, callee_name, raw_expression) from a call target AST node."""
    if expr_node is None:
        return None, "", ""

    raw_expr = " ".join(_node_text(expr_node, content_bytes).split())
    if expr_node.type == "identifier":
        return None, raw_expr, raw_expr

    if grammar == "python" and expr_node.type == "attribute":
        obj = _node_text(expr_node.child_by_field_name("object"), content_bytes).strip()
        attr = _node_text(expr_node.child_by_field_name("attribute"), content_bytes).strip()
        return obj or None, attr, raw_expr

    if grammar in {"javascript", "typescript", "tsx"} and expr_node.type == "member_expression":
        obj = _node_text(expr_node.child_by_field_name("object"), content_bytes).strip()
        prop = _node_text(expr_node.child_by_field_name("property"), content_bytes).strip()
        return obj or None, prop, raw_expr

    if grammar == "java" and expr_node.type == "method_invocation":
        name = _node_text(expr_node.child_by_field_name("name"), content_bytes).strip()
        obj = _node_text(expr_node.child_by_field_name("object"), content_bytes).strip()
        return obj or None, name, raw_expr

    if grammar in {"c", "cpp"}:
        if expr_node.type == "field_expression":
            arg = _node_text(expr_node.child_by_field_name("argument"), content_bytes).strip()
            field = _node_text(expr_node.child_by_field_name("field"), content_bytes).strip()
            return arg or None, field, raw_expr
        if expr_node.type in {"qualified_identifier", "scoped_identifier"}:
            parts = raw_expr.split("::")
            if len(parts) >= 2:
                return "::".join(parts[:-1]), parts[-1], raw_expr
            return None, raw_expr, raw_expr

    return None, "", raw_expr


def extract_file_call_sites(
    parsed_tree: ParsedSourceTree,
    content_bytes: bytes,
    *,
    file_path: str,
    file_symbols: list[CodeSymbol],
    max_calls_per_file: int = 500,
) -> list[ExtractedCallSite]:
    """Extract call expressions from a parsed file and map each to its enclosing symbol."""
    if not file_symbols:
        return []

    grammar = parsed_tree.grammar_key
    call_sites: list[ExtractedCallSite] = []
    stack: list[Node] = [parsed_tree.tree.root_node]

    while stack and len(call_sites) < max_calls_per_file:
        node = stack.pop()
        line_no = node.start_point.row + 1
        receiver: str | None = None
        callee = ""
        raw_expr = ""

        if grammar == "python" and node.type == "call":
            receiver, callee, raw_expr = _split_callee_expression(
                node.child_by_field_name("function"), content_bytes, grammar
            )
        elif grammar in {"javascript", "typescript", "tsx"} and node.type in {
            "call_expression",
            "new_expression",
        }:
            target_field = "constructor" if node.type == "new_expression" else "function"
            receiver, callee, raw_expr = _split_callee_expression(
                node.child_by_field_name(target_field), content_bytes, grammar
            )
        elif grammar == "java" and node.type in {"method_invocation", "object_creation_expression"}:
            if node.type == "method_invocation":
                receiver, callee, raw_expr = _split_callee_expression(node, content_bytes, grammar)
            else:
                type_node = node.child_by_field_name("type")
                callee = _node_text(type_node, content_bytes).strip()
                raw_expr = f"new {callee}" if callee else ""
        elif grammar in {"c", "cpp"} and node.type == "call_expression":
            receiver, callee, raw_expr = _split_callee_expression(
                node.child_by_field_name("function"), content_bytes, grammar
            )

        if callee:
            caller = _find_enclosing_symbol(file_symbols, line_no)
            if caller is not None:
                call_sites.append(
                    ExtractedCallSite(
                        caller_symbol_id=caller.symbol_id,
                        file_path=file_path,
                        language=parsed_tree.language,
                        callee_name=callee,
                        receiver_name=receiver,
                        line_number=line_no,
                        raw_expression=raw_expr[:200],
                    )
                )

        for child in reversed(node.children):
            stack.append(child)

    return call_sites


def resolve_call_sites(
    call_sites: list[ExtractedCallSite],
    *,
    symbols: list[CodeSymbol],
    dependencies: list[CodeDependency],
) -> tuple[list[ResolvedCallEdge], int]:
    """Conservatively resolve extracted call sites against known symbols and imports.

    Returns (resolved_or_uncertain_edges, unresolved_call_count).
    Never marks a bare name match across unimported files as RESOLVED.
    """
    symbols_by_id = {s.symbol_id: s for s in symbols}
    callable_types = {"function", "method", "constructor", "class"}

    symbols_by_file: dict[str, list[CodeSymbol]] = {}
    symbols_by_name: dict[str, list[CodeSymbol]] = {}
    methods_by_parent: dict[str, dict[str, list[CodeSymbol]]] = {}

    for sym in symbols:
        if sym.symbol_type not in callable_types:
            continue
        symbols_by_file.setdefault(sym.file_path, []).append(sym)
        symbols_by_name.setdefault(sym.name, []).append(sym)
        if sym.parent_symbol_id and sym.symbol_type in {"method", "constructor"}:
            methods_by_parent.setdefault(sym.parent_symbol_id, {}).setdefault(sym.name, []).append(sym)

    deps_by_source_file: dict[str, list[CodeDependency]] = {}
    for dep in dependencies:
        deps_by_source_file.setdefault(dep.source_file, []).append(dep)

    edges: list[ResolvedCallEdge] = []
    unresolved_count = 0

    for site in call_sites:
        caller = symbols_by_id.get(site.caller_symbol_id)
        if caller is None:
            continue

        # 1. Explicit self / this method invocation inside a class
        if site.receiver_name in {"self", "this"} and caller.parent_symbol_id:
            class_methods = methods_by_parent.get(caller.parent_symbol_id, {}).get(
                site.callee_name, []
            )
            if len(class_methods) == 1:
                edges.append(
                    ResolvedCallEdge(
                        caller_symbol_id=site.caller_symbol_id,
                        callee_symbol_id=class_methods[0].symbol_id,
                        file_path=site.file_path,
                        line_number=site.line_number,
                        confidence=ResolutionStatus.RESOLVED,
                        raw_expression=site.raw_expression,
                    )
                )
                continue

        # 2. Direct unqualified call inside the same file
        if site.receiver_name is None:
            same_file_matches = [
                s
                for s in symbols_by_file.get(site.file_path, [])
                if s.name == site.callee_name and s.symbol_type in {"function", "class"}
            ]
            if len(same_file_matches) == 1:
                edges.append(
                    ResolvedCallEdge(
                        caller_symbol_id=site.caller_symbol_id,
                        callee_symbol_id=same_file_matches[0].symbol_id,
                        file_path=site.file_path,
                        line_number=site.line_number,
                        confidence=ResolutionStatus.RESOLVED,
                        raw_expression=site.raw_expression,
                    )
                )
                continue

        # 3. Imported module or imported symbol resolution
        file_deps = deps_by_source_file.get(site.file_path, [])
        imported_targets: list[CodeSymbol] = []
        for dep in file_deps:
            if not dep.is_internal or not dep.target_file:
                continue
            target_syms = symbols_by_file.get(dep.target_file, [])
            if site.receiver_name is None:
                if not dep.imported_symbols or "*" in dep.imported_symbols or site.callee_name in dep.imported_symbols:
                    imported_targets.extend(
                        s for s in target_syms if s.name == site.callee_name
                    )
            else:
                target_mod_leaf = file_path_to_module_name(dep.target_file).split(".")[-1]
                if site.receiver_name == target_mod_leaf or site.receiver_name in dep.imported_symbols:
                    imported_targets.extend(
                        s for s in target_syms if s.name == site.callee_name
                    )

        if len(imported_targets) == 1:
            edges.append(
                ResolvedCallEdge(
                    caller_symbol_id=site.caller_symbol_id,
                    callee_symbol_id=imported_targets[0].symbol_id,
                    file_path=site.file_path,
                    line_number=site.line_number,
                    confidence=ResolutionStatus.RESOLVED,
                    raw_expression=site.raw_expression,
                )
            )
            continue
        if len(imported_targets) > 1:
            for target_sym in imported_targets[:3]:
                edges.append(
                    ResolvedCallEdge(
                        caller_symbol_id=site.caller_symbol_id,
                        callee_symbol_id=target_sym.symbol_id,
                        file_path=site.file_path,
                        line_number=site.line_number,
                        confidence=ResolutionStatus.AMBIGUOUS,
                        raw_expression=site.raw_expression,
                    )
                )
            continue

        # 4. Conservative cross-file lookup: never mark a name-only match as RESOLVED
        repo_matches = [
            s
            for s in symbols_by_name.get(site.callee_name, [])
            if s.symbol_id != site.caller_symbol_id
        ]
        if len(repo_matches) == 1:
            edges.append(
                ResolvedCallEdge(
                    caller_symbol_id=site.caller_symbol_id,
                    callee_symbol_id=repo_matches[0].symbol_id,
                    file_path=site.file_path,
                    line_number=site.line_number,
                    confidence=ResolutionStatus.PARTIALLY_RESOLVED,
                    raw_expression=site.raw_expression,
                )
            )
        elif 1 < len(repo_matches) <= 3:
            for target_sym in repo_matches:
                edges.append(
                    ResolvedCallEdge(
                        caller_symbol_id=site.caller_symbol_id,
                        callee_symbol_id=target_sym.symbol_id,
                        file_path=site.file_path,
                        line_number=site.line_number,
                        confidence=ResolutionStatus.AMBIGUOUS,
                        raw_expression=site.raw_expression,
                    )
                )
        else:
            unresolved_count += 1

    return edges, unresolved_count
