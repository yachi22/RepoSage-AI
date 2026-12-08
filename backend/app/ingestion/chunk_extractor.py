"""AST-aware code chunk extraction from Tree-sitter syntax trees."""

import hashlib

from tree_sitter import Node

from app.ingestion.code_parser import ParsedSourceTree
from app.schemas.ingestion import CodeChunk


def _node_text(node: Node | None, content_bytes: bytes) -> str:
    if node is None:
        return ""
    return content_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _line_span(node: Node) -> tuple[int, int]:
    """Convert Tree-sitter 0-based Points to 1-based inclusive line numbers."""
    start_line = node.start_point.row + 1
    end_row = node.end_point.row
    end_col = node.end_point.column
    if end_col == 0 and end_row > node.start_point.row:
        end_line = end_row
    else:
        end_line = end_row + 1
    return start_line, max(start_line, end_line)


def _make_chunk_id(
    *,
    repository_id: str,
    relative_path: str,
    symbol_type: str,
    symbol_name: str,
    start_line: int,
    end_line: int,
    ordinal: int,
) -> str:
    raw = f"{repository_id}:{relative_path}:{symbol_type}:{symbol_name}:{start_line}:{end_line}:{ordinal}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _extract_c_declarator_name(node: Node | None, content_bytes: bytes) -> str:
    """Recursively unwrap C/C++ declarators to find the declared identifier."""
    current = node
    depth = 0
    while current is not None and depth < 16:
        depth += 1
        if current.type in {
            "identifier",
            "field_identifier",
            "type_identifier",
            "qualified_identifier",
            "destructor_name",
            "operator_name",
        }:
            return _node_text(current, content_bytes).strip()
        next_node = current.child_by_field_name("declarator")
        if next_node is not None:
            current = next_node
            continue
        found_child = None
        for child in current.children:
            if child.type in {
                "identifier",
                "field_identifier",
                "qualified_identifier",
                "destructor_name",
                "operator_name",
                "function_declarator",
                "pointer_declarator",
                "reference_declarator",
                "parenthesized_declarator",
            }:
                found_child = child
                break
        current = found_child
    return ""


def _build_chunk(
    *,
    repository_id: str,
    relative_path: str,
    language: str,
    symbol_name: str,
    symbol_type: str,
    span_node: Node,
    content_bytes: bytes,
    parent_symbol: str | None,
    ordinal: int,
) -> CodeChunk:
    start_line, end_line = _line_span(span_node)
    return CodeChunk(
        chunk_id=_make_chunk_id(
            repository_id=repository_id,
            relative_path=relative_path,
            symbol_type=symbol_type,
            symbol_name=symbol_name,
            start_line=start_line,
            end_line=end_line,
            ordinal=ordinal,
        ),
        repository_id=repository_id,
        relative_path=relative_path,
        language=language,
        symbol_name=symbol_name,
        symbol_type=symbol_type,
        start_line=start_line,
        end_line=end_line,
        source_code=_node_text(span_node, content_bytes),
        parent_symbol=parent_symbol,
    )


def _extract_python(
    root: Node,
    content_bytes: bytes,
    *,
    repository_id: str,
    relative_path: str,
    language: str,
) -> list[CodeChunk]:
    chunks: list[CodeChunk] = []

    def walk(node: Node, scope_stack: list[str], container_kind: str | None) -> None:
        for child in node.children:
            span_node = child
            target = child
            if child.type == "decorated_definition":
                definition = child.child_by_field_name("definition")
                if definition is None:
                    for sub in child.children:
                        if sub.type in {"function_definition", "class_definition"}:
                            definition = sub
                            break
                if definition is None:
                    continue
                target = definition

            if target.type == "class_definition":
                name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = ".".join(scope_stack) if scope_stack else None
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type="class",
                        span_node=span_node,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )
                body = target.child_by_field_name("body")
                if body is not None:
                    walk(body, [*scope_stack, name], "class")
            elif target.type == "function_definition":
                name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = ".".join(scope_stack) if scope_stack else None
                symbol_type = "method" if container_kind == "class" else "function"
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=symbol_type,
                        span_node=span_node,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )
                body = target.child_by_field_name("body")
                if body is not None:
                    walk(body, [*scope_stack, name], "function")

    walk(root, [], None)
    return chunks


def _extract_js_ts(
    root: Node,
    content_bytes: bytes,
    *,
    repository_id: str,
    relative_path: str,
    language: str,
) -> list[CodeChunk]:
    chunks: list[CodeChunk] = []

    def walk(node: Node, scope_stack: list[str], inside_class: bool) -> None:
        for child in node.children:
            span_node = child
            target = child
            if child.type == "export_statement":
                decl = child.child_by_field_name("declaration")
                if decl is not None:
                    target = decl
                else:
                    continue

            if target.type == "class_declaration":
                name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = ".".join(scope_stack) if scope_stack else None
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type="class",
                        span_node=span_node,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )
                body = target.child_by_field_name("body")
                if body is not None:
                    walk(body, [*scope_stack, name], True)

            elif target.type == "method_definition":
                name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = ".".join(scope_stack) if scope_stack else None
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type="method",
                        span_node=span_node,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )
                body = target.child_by_field_name("body")
                if body is not None:
                    walk(body, [*scope_stack, name], False)

            elif target.type in {"function_declaration", "generator_function_declaration"}:
                name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = ".".join(scope_stack) if scope_stack else None
                symbol_type = "method" if inside_class else "function"
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=symbol_type,
                        span_node=span_node,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )
                body = target.child_by_field_name("body")
                if body is not None:
                    walk(body, [*scope_stack, name], False)

            elif target.type in {"lexical_declaration", "variable_declaration"}:
                for declarator in target.children:
                    if declarator.type != "variable_declarator":
                        continue
                    value = declarator.child_by_field_name("value")
                    if value is not None and value.type in {
                        "arrow_function",
                        "function_expression",
                        "function",
                    }:
                        name = _node_text(declarator.child_by_field_name("name"), content_bytes)
                        if name:
                            parent = ".".join(scope_stack) if scope_stack else None
                            chunks.append(
                                _build_chunk(
                                    repository_id=repository_id,
                                    relative_path=relative_path,
                                    language=language,
                                    symbol_name=name,
                                    symbol_type="function",
                                    span_node=span_node,
                                    content_bytes=content_bytes,
                                    parent_symbol=parent,
                                    ordinal=len(chunks),
                                )
                            )

            elif target.type in {
                "interface_declaration",
                "type_alias_declaration",
                "enum_declaration",
            }:
                type_map = {
                    "interface_declaration": "interface",
                    "type_alias_declaration": "type_alias",
                    "enum_declaration": "enum",
                }
                name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = ".".join(scope_stack) if scope_stack else None
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=type_map[target.type],
                        span_node=span_node,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )

    walk(root, [], False)
    return chunks


def _extract_java(
    root: Node,
    content_bytes: bytes,
    *,
    repository_id: str,
    relative_path: str,
    language: str,
) -> list[CodeChunk]:
    chunks: list[CodeChunk] = []
    container_types = {
        "class_declaration": "class",
        "interface_declaration": "interface",
        "enum_declaration": "enum",
        "record_declaration": "record",
    }

    def walk(node: Node, scope_stack: list[str]) -> None:
        for child in node.children:
            if child.type in container_types:
                name = _node_text(child.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = ".".join(scope_stack) if scope_stack else None
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=container_types[child.type],
                        span_node=child,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )
                body = child.child_by_field_name("body")
                if body is not None:
                    walk(body, [*scope_stack, name])

            elif child.type in {"method_declaration", "constructor_declaration"}:
                name = _node_text(child.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = ".".join(scope_stack) if scope_stack else None
                symbol_type = "constructor" if child.type == "constructor_declaration" else "method"
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=symbol_type,
                        span_node=child,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )

    walk(root, [])
    return chunks


def _extract_c_cpp(
    root: Node,
    content_bytes: bytes,
    *,
    repository_id: str,
    relative_path: str,
    language: str,
) -> list[CodeChunk]:
    chunks: list[CodeChunk] = []

    def walk(node: Node, scope_stack: list[str], inside_type: bool) -> None:
        for child in node.children:
            if child.type == "namespace_definition":
                name = _node_text(child.child_by_field_name("name"), content_bytes) or "<anonymous>"
                parent = "::".join(scope_stack) if scope_stack else None
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type="namespace",
                        span_node=child,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )
                body = child.child_by_field_name("body")
                if body is not None:
                    walk(body, [*scope_stack, name], False)

            elif child.type in {"class_specifier", "struct_specifier", "enum_specifier"}:
                body = child.child_by_field_name("body")
                if body is None:
                    continue
                name = _node_text(child.child_by_field_name("name"), content_bytes) or "<anonymous>"
                type_map = {
                    "class_specifier": "class",
                    "struct_specifier": "struct",
                    "enum_specifier": "enum",
                }
                parent = "::".join(scope_stack) if scope_stack else None
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=type_map[child.type],
                        span_node=child,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )
                if child.type in {"class_specifier", "struct_specifier"}:
                    walk(body, [*scope_stack, name], True)

            elif child.type == "function_definition":
                declarator = child.child_by_field_name("declarator")
                name = _extract_c_declarator_name(declarator, content_bytes) or "<anonymous>"
                parent = "::".join(scope_stack) if scope_stack else None
                symbol_type = "method" if inside_type else "function"
                chunks.append(
                    _build_chunk(
                        repository_id=repository_id,
                        relative_path=relative_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=symbol_type,
                        span_node=child,
                        content_bytes=content_bytes,
                        parent_symbol=parent,
                        ordinal=len(chunks),
                    )
                )

            elif child.type == "declaration_list":
                walk(child, scope_stack, inside_type)

    walk(root, [], False)
    return chunks


_EXTRACTOR_BY_GRAMMAR = {
    "python": _extract_python,
    "javascript": _extract_js_ts,
    "typescript": _extract_js_ts,
    "tsx": _extract_js_ts,
    "java": _extract_java,
    "c": _extract_c_cpp,
    "cpp": _extract_c_cpp,
}


def extract_code_chunks(
    parsed_tree: ParsedSourceTree,
    content_bytes: bytes,
    *,
    repository_id: str,
    relative_path: str,
) -> list[CodeChunk]:
    """Extract structured CodeChunk items with 1-based line numbers from a parsed AST."""
    extractor = _EXTRACTOR_BY_GRAMMAR.get(parsed_tree.grammar_key)
    if extractor is None:
        return []
    return extractor(
        parsed_tree.tree.root_node,
        content_bytes,
        repository_id=repository_id,
        relative_path=relative_path,
        language=parsed_tree.language,
    )
