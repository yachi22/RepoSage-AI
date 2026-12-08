"""Tree-sitter static symbol extractor across Python, JS, TS/TSX, Java, C, and C++."""

import hashlib
from pathlib import Path

from tree_sitter import Node

from app.ingestion.chunk_extractor import (
    _extract_c_declarator_name,
    _line_span,
    _node_text,
)
from app.ingestion.code_parser import ParsedSourceTree
from app.schemas.code_intelligence import CodeSymbol


def make_symbol_id(
    *,
    repository_id: str,
    file_path: str,
    qualified_name: str,
    symbol_type: str,
    start_line: int,
    end_line: int,
) -> str:
    """Generate a deterministic, repository-scoped symbol identifier."""
    raw = f"{repository_id}:{file_path}:{qualified_name}:{symbol_type}:{start_line}:{end_line}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def file_path_to_module_name(file_path: str) -> str:
    """Convert a repository-relative POSIX file path into a readable module identifier."""
    path = Path(file_path)
    parts = list(path.with_suffix("").parts)
    if parts and parts[-1] in {"__init__", "index"} and len(parts) > 1:
        parts = parts[:-1]
    return ".".join(parts) if parts else file_path


def _clean_docstring(raw_text: str) -> str | None:
    stripped = raw_text.strip()
    if not stripped:
        return None
    for quote in ('"""', "'''", '"', "'"):
        if stripped.startswith(quote) and stripped.endswith(quote) and len(stripped) >= 2 * len(quote):
            return stripped[len(quote) : -len(quote)].strip() or None
    if stripped.startswith("/**") and stripped.endswith("*/"):
        lines = [line.strip().lstrip("*").strip() for line in stripped[3:-2].splitlines()]
        joined = "\n".join(line for line in lines if line)
        return joined or None
    return stripped


def _extract_python_docstring(body_node: Node | None, content_bytes: bytes) -> str | None:
    if body_node is None or not body_node.children:
        return None
    first = body_node.children[0]
    if first.type == "expression_statement" and first.children:
        expr = first.children[0]
        if expr.type == "string":
            return _clean_docstring(_node_text(expr, content_bytes))
    return None


def _extract_leading_comment_doc(node: Node, content_bytes: bytes) -> str | None:
    prev = node.prev_named_sibling
    if prev is not None and prev.type == "comment":
        text = _node_text(prev, content_bytes)
        if text.strip().startswith("/**"):
            return _clean_docstring(text)
    return None


def _extract_signature(span_node: Node, body_node: Node | None, content_bytes: bytes) -> str:
    if body_node is not None and body_node.start_byte > span_node.start_byte:
        header = content_bytes[span_node.start_byte : body_node.start_byte].decode(
            "utf-8", errors="replace"
        )
        return " ".join(header.strip().rstrip(":").split())
    text = _node_text(span_node, content_bytes).splitlines()[0]
    return " ".join(text.strip().split())[:240]


def _extract_parameters(param_node: Node | None, content_bytes: bytes) -> list[str]:
    if param_node is None:
        return []
    params: list[str] = []
    for child in param_node.children:
        if child.type in {"(", ")", ",", "[", "]"}:
            continue
        text = " ".join(_node_text(child, content_bytes).split())
        if text:
            params.append(text)
    return params


def _extract_python_bases(class_node: Node, content_bytes: bytes) -> list[str]:
    superclasses = class_node.child_by_field_name("superclasses")
    if superclasses is None:
        return []
    bases: list[str] = []
    for child in superclasses.children:
        if child.type in {"(", ")", ","}:
            continue
        text = _node_text(child, content_bytes).strip()
        if text:
            bases.append(text)
    return bases


def _extract_js_ts_bases(class_node: Node, content_bytes: bytes) -> list[str]:
    bases: list[str] = []
    for child in class_node.children:
        if child.type == "class_heritage":
            for sub in child.children:
                if sub.type in {"extends_clause", "implements_clause"}:
                    for item in sub.children:
                        if item.type in {"extends", "implements", ","}:
                            continue
                        text = _node_text(item, content_bytes).strip()
                        if text:
                            bases.append(text)
                elif sub.type not in {"extends", "implements", ","}:
                    text = _node_text(sub, content_bytes).strip()
                    if text:
                        bases.append(text)
    return bases


def _extract_java_bases(class_node: Node, content_bytes: bytes) -> list[str]:
    bases: list[str] = []
    for child in class_node.children:
        if child.type == "superclass":
            for sub in child.children:
                if sub.type != "extends":
                    text = _node_text(sub, content_bytes).strip()
                    if text:
                        bases.append(text)
        elif child.type in {"super_interfaces", "extends_interfaces"}:
            for sub in child.children:
                if sub.type == "type_list":
                    for item in sub.children:
                        if item.type != ",":
                            text = _node_text(item, content_bytes).strip()
                            if text:
                                bases.append(text)
    return bases


def _extract_cpp_bases(class_node: Node, content_bytes: bytes) -> list[str]:
    bases: list[str] = []
    for child in class_node.children:
        if child.type == "base_class_clause":
            for sub in child.children:
                if sub.type in {"type_identifier", "qualified_identifier", "template_type"}:
                    text = _node_text(sub, content_bytes).strip()
                    if text:
                        bases.append(text)
    return bases


def extract_file_symbols(
    parsed_tree: ParsedSourceTree,
    content_bytes: bytes,
    *,
    repository_id: str,
    file_path: str,
) -> list[CodeSymbol]:
    """Extract module, class, function, method, and metadata symbols from a parsed AST."""
    total_lines = max(1, len(content_bytes.decode("utf-8", errors="replace").splitlines()))
    module_name = file_path_to_module_name(file_path)
    module_symbol_id = make_symbol_id(
        repository_id=repository_id,
        file_path=file_path,
        qualified_name=module_name,
        symbol_type="module",
        start_line=1,
        end_line=total_lines,
    )

    symbols: list[CodeSymbol] = [
        CodeSymbol(
            symbol_id=module_symbol_id,
            repository_id=repository_id,
            file_path=file_path,
            name=module_name,
            qualified_name=module_name,
            symbol_type="module",
            start_line=1,
            end_line=total_lines,
            language=parsed_tree.language,
            parent_symbol_id=None,
            signature=f"module {module_name}",
            docstring=_extract_python_docstring(parsed_tree.tree.root_node, content_bytes)
            if parsed_tree.grammar_key == "python"
            else None,
            metadata={"has_syntax_error": parsed_tree.has_syntax_error},
        )
    ]

    root = parsed_tree.tree.root_node
    grammar = parsed_tree.grammar_key

    if grammar == "python":
        _walk_python_symbols(
            root,
            content_bytes,
            repository_id=repository_id,
            file_path=file_path,
            language=parsed_tree.language,
            module_name=module_name,
            parent_id=module_symbol_id,
            scope=[],
            in_class=False,
            out=symbols,
        )
    elif grammar in {"javascript", "typescript", "tsx"}:
        _walk_js_ts_symbols(
            root,
            content_bytes,
            repository_id=repository_id,
            file_path=file_path,
            language=parsed_tree.language,
            module_name=module_name,
            parent_id=module_symbol_id,
            scope=[],
            in_class=False,
            out=symbols,
        )
    elif grammar == "java":
        _walk_java_symbols(
            root,
            content_bytes,
            repository_id=repository_id,
            file_path=file_path,
            language=parsed_tree.language,
            module_name=module_name,
            parent_id=module_symbol_id,
            scope=[],
            out=symbols,
        )
    elif grammar in {"c", "cpp"}:
        _walk_c_cpp_symbols(
            root,
            content_bytes,
            repository_id=repository_id,
            file_path=file_path,
            language=parsed_tree.language,
            module_name=module_name,
            parent_id=module_symbol_id,
            scope=[],
            in_type=False,
            out=symbols,
        )

    return symbols


def _walk_python_symbols(
    node: Node,
    content_bytes: bytes,
    *,
    repository_id: str,
    file_path: str,
    language: str,
    module_name: str,
    parent_id: str,
    scope: list[str],
    in_class: bool,
    out: list[CodeSymbol],
) -> None:
    for child in node.children:
        span_node = child
        target = child
        decorators: list[str] = []

        if child.type == "decorated_definition":
            for sub in child.children:
                if sub.type == "decorator":
                    decorators.append(_node_text(sub, content_bytes).strip())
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
            start_line, end_line = _line_span(span_node)
            qualified = f"{module_name}." + ".".join([*scope, name])
            body = target.child_by_field_name("body")
            bases = _extract_python_bases(target, content_bytes)
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type="class",
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type="class",
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(target, body, content_bytes),
                    docstring=_extract_python_docstring(body, content_bytes),
                    bases=bases,
                    decorators=decorators,
                )
            )
            if body is not None:
                _walk_python_symbols(
                    body,
                    content_bytes,
                    repository_id=repository_id,
                    file_path=file_path,
                    language=language,
                    module_name=module_name,
                    parent_id=sym_id,
                    scope=[*scope, name],
                    in_class=True,
                    out=out,
                )

        elif target.type == "function_definition":
            name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
            symbol_type = "method" if in_class else "function"
            start_line, end_line = _line_span(span_node)
            qualified = f"{module_name}." + ".".join([*scope, name])
            body = target.child_by_field_name("body")
            params = _extract_parameters(target.child_by_field_name("parameters"), content_bytes)
            ret = _node_text(target.child_by_field_name("return_type"), content_bytes).strip() or None
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type=symbol_type,
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type=symbol_type,
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(target, body, content_bytes),
                    docstring=_extract_python_docstring(body, content_bytes),
                    parameters=params,
                    return_annotation=ret,
                    decorators=decorators,
                )
            )
            if body is not None:
                _walk_python_symbols(
                    body,
                    content_bytes,
                    repository_id=repository_id,
                    file_path=file_path,
                    language=language,
                    module_name=module_name,
                    parent_id=sym_id,
                    scope=[*scope, name],
                    in_class=False,
                    out=out,
                )


def _walk_js_ts_symbols(
    node: Node,
    content_bytes: bytes,
    *,
    repository_id: str,
    file_path: str,
    language: str,
    module_name: str,
    parent_id: str,
    scope: list[str],
    in_class: bool,
    out: list[CodeSymbol],
) -> None:
    for child in node.children:
        span_node = child
        target = child
        decorators: list[str] = []
        if child.type == "export_statement":
            for sub in child.children:
                if sub.type == "decorator":
                    decorators.append(_node_text(sub, content_bytes).strip())
            decl = child.child_by_field_name("declaration")
            if decl is None:
                continue
            target = decl

        if target.type == "class_declaration":
            name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
            start_line, end_line = _line_span(span_node)
            qualified = f"{module_name}." + ".".join([*scope, name])
            body = target.child_by_field_name("body")
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type="class",
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type="class",
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(target, body, content_bytes),
                    docstring=_extract_leading_comment_doc(span_node, content_bytes),
                    bases=_extract_js_ts_bases(target, content_bytes),
                    decorators=decorators,
                )
            )
            if body is not None:
                _walk_js_ts_symbols(
                    body,
                    content_bytes,
                    repository_id=repository_id,
                    file_path=file_path,
                    language=language,
                    module_name=module_name,
                    parent_id=sym_id,
                    scope=[*scope, name],
                    in_class=True,
                    out=out,
                )

        elif target.type in {"method_definition", "function_declaration", "generator_function_declaration"}:
            name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
            is_method = target.type == "method_definition" or in_class
            symbol_type = "constructor" if (is_method and name == "constructor") else ("method" if is_method else "function")
            start_line, end_line = _line_span(span_node)
            qualified = f"{module_name}." + ".".join([*scope, name])
            body = target.child_by_field_name("body")
            params = _extract_parameters(target.child_by_field_name("parameters"), content_bytes)
            ret = _node_text(target.child_by_field_name("return_type"), content_bytes).lstrip(":").strip() or None
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type=symbol_type,
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type=symbol_type,
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(target, body, content_bytes),
                    docstring=_extract_leading_comment_doc(span_node, content_bytes),
                    parameters=params,
                    return_annotation=ret,
                    decorators=decorators,
                )
            )
            if body is not None:
                _walk_js_ts_symbols(
                    body,
                    content_bytes,
                    repository_id=repository_id,
                    file_path=file_path,
                    language=language,
                    module_name=module_name,
                    parent_id=sym_id,
                    scope=[*scope, name],
                    in_class=False,
                    out=out,
                )

        elif target.type in {"lexical_declaration", "variable_declaration"}:
            for declarator in target.children:
                if declarator.type != "variable_declarator":
                    continue
                value = declarator.child_by_field_name("value")
                if value is not None and value.type in {"arrow_function", "function_expression", "function"}:
                    name = _node_text(declarator.child_by_field_name("name"), content_bytes).strip()
                    if not name:
                        continue
                    start_line, end_line = _line_span(span_node)
                    qualified = f"{module_name}." + ".".join([*scope, name])
                    params = _extract_parameters(value.child_by_field_name("parameters"), content_bytes)
                    ret = _node_text(value.child_by_field_name("return_type"), content_bytes).lstrip(":").strip() or None
                    body = value.child_by_field_name("body")
                    sym_id = make_symbol_id(
                        repository_id=repository_id,
                        file_path=file_path,
                        qualified_name=qualified,
                        symbol_type="function",
                        start_line=start_line,
                        end_line=end_line,
                    )
                    out.append(
                        CodeSymbol(
                            symbol_id=sym_id,
                            repository_id=repository_id,
                            file_path=file_path,
                            name=name,
                            qualified_name=qualified,
                            symbol_type="function",
                            start_line=start_line,
                            end_line=end_line,
                            language=language,
                            parent_symbol_id=parent_id,
                            signature=_extract_signature(span_node, body, content_bytes),
                            docstring=_extract_leading_comment_doc(span_node, content_bytes),
                            parameters=params,
                            return_annotation=ret,
                        )
                    )

        elif target.type in {"interface_declaration", "type_alias_declaration", "enum_declaration"}:
            type_map = {
                "interface_declaration": "interface",
                "type_alias_declaration": "type_alias",
                "enum_declaration": "enum",
            }
            sym_type = type_map[target.type]
            name = _node_text(target.child_by_field_name("name"), content_bytes) or "<anonymous>"
            start_line, end_line = _line_span(span_node)
            qualified = f"{module_name}." + ".".join([*scope, name])
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type=sym_type,
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type=sym_type,
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(target, target.child_by_field_name("body"), content_bytes),
                    docstring=_extract_leading_comment_doc(span_node, content_bytes),
                )
            )


def _walk_java_symbols(
    node: Node,
    content_bytes: bytes,
    *,
    repository_id: str,
    file_path: str,
    language: str,
    module_name: str,
    parent_id: str,
    scope: list[str],
    out: list[CodeSymbol],
) -> None:
    container_types = {
        "class_declaration": "class",
        "interface_declaration": "interface",
        "enum_declaration": "enum",
        "record_declaration": "record",
    }
    for child in node.children:
        if child.type in container_types:
            sym_type = container_types[child.type]
            name = _node_text(child.child_by_field_name("name"), content_bytes) or "<anonymous>"
            start_line, end_line = _line_span(child)
            qualified = f"{module_name}." + ".".join([*scope, name])
            body = child.child_by_field_name("body")
            annotations = [
                _node_text(sub, content_bytes).strip()
                for mod in child.children
                if mod.type == "modifiers"
                for sub in mod.children
                if sub.type in {"annotation", "marker_annotation"}
            ]
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type=sym_type,
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type=sym_type,
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(child, body, content_bytes),
                    docstring=_extract_leading_comment_doc(child, content_bytes),
                    bases=_extract_java_bases(child, content_bytes),
                    decorators=annotations,
                )
            )
            if body is not None:
                _walk_java_symbols(
                    body,
                    content_bytes,
                    repository_id=repository_id,
                    file_path=file_path,
                    language=language,
                    module_name=module_name,
                    parent_id=sym_id,
                    scope=[*scope, name],
                    out=out,
                )
        elif child.type in {"method_declaration", "constructor_declaration"}:
            sym_type = "constructor" if child.type == "constructor_declaration" else "method"
            name = _node_text(child.child_by_field_name("name"), content_bytes) or "<anonymous>"
            start_line, end_line = _line_span(child)
            qualified = f"{module_name}." + ".".join([*scope, name])
            body = child.child_by_field_name("body")
            params = _extract_parameters(child.child_by_field_name("parameters"), content_bytes)
            ret = _node_text(child.child_by_field_name("type"), content_bytes).strip() or None
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type=sym_type,
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type=sym_type,
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(child, body, content_bytes),
                    docstring=_extract_leading_comment_doc(child, content_bytes),
                    parameters=params,
                    return_annotation=ret,
                )
            )


def _walk_c_cpp_symbols(
    node: Node,
    content_bytes: bytes,
    *,
    repository_id: str,
    file_path: str,
    language: str,
    module_name: str,
    parent_id: str,
    scope: list[str],
    in_type: bool,
    out: list[CodeSymbol],
) -> None:
    for child in node.children:
        if child.type == "namespace_definition":
            name = _node_text(child.child_by_field_name("name"), content_bytes) or "<anonymous>"
            start_line, end_line = _line_span(child)
            qualified = f"{module_name}." + ".".join([*scope, name])
            body = child.child_by_field_name("body")
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type="namespace",
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type="namespace",
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=f"namespace {name}",
                )
            )
            if body is not None:
                _walk_c_cpp_symbols(
                    body,
                    content_bytes,
                    repository_id=repository_id,
                    file_path=file_path,
                    language=language,
                    module_name=module_name,
                    parent_id=sym_id,
                    scope=[*scope, name],
                    in_type=False,
                    out=out,
                )

        elif child.type in {"class_specifier", "struct_specifier", "enum_specifier"}:
            body = child.child_by_field_name("body")
            if body is None:
                continue
            type_map = {
                "class_specifier": "class",
                "struct_specifier": "struct",
                "enum_specifier": "enum",
            }
            sym_type = type_map[child.type]
            name = _node_text(child.child_by_field_name("name"), content_bytes) or "<anonymous>"
            start_line, end_line = _line_span(child)
            qualified = f"{module_name}." + ".".join([*scope, name])
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type=sym_type,
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type=sym_type,
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(child, body, content_bytes),
                    docstring=_extract_leading_comment_doc(child, content_bytes),
                    bases=_extract_cpp_bases(child, content_bytes),
                )
            )
            if child.type in {"class_specifier", "struct_specifier"}:
                _walk_c_cpp_symbols(
                    body,
                    content_bytes,
                    repository_id=repository_id,
                    file_path=file_path,
                    language=language,
                    module_name=module_name,
                    parent_id=sym_id,
                    scope=[*scope, name],
                    in_type=True,
                    out=out,
                )

        elif child.type == "function_definition":
            declarator = child.child_by_field_name("declarator")
            name = _extract_c_declarator_name(declarator, content_bytes) or "<anonymous>"
            sym_type = "method" if in_type else "function"
            start_line, end_line = _line_span(child)
            qualified = f"{module_name}." + ".".join([*scope, name])
            body = child.child_by_field_name("body")
            param_node = declarator.child_by_field_name("parameters") if declarator is not None else None
            params = _extract_parameters(param_node, content_bytes)
            ret = _node_text(child.child_by_field_name("type"), content_bytes).strip() or None
            sym_id = make_symbol_id(
                repository_id=repository_id,
                file_path=file_path,
                qualified_name=qualified,
                symbol_type=sym_type,
                start_line=start_line,
                end_line=end_line,
            )
            out.append(
                CodeSymbol(
                    symbol_id=sym_id,
                    repository_id=repository_id,
                    file_path=file_path,
                    name=name,
                    qualified_name=qualified,
                    symbol_type=sym_type,
                    start_line=start_line,
                    end_line=end_line,
                    language=language,
                    parent_symbol_id=parent_id,
                    signature=_extract_signature(child, body, content_bytes),
                    docstring=_extract_leading_comment_doc(child, content_bytes),
                    parameters=params,
                    return_annotation=ret,
                )
            )

        elif child.type == "declaration_list":
            _walk_c_cpp_symbols(
                child,
                content_bytes,
                repository_id=repository_id,
                file_path=file_path,
                language=language,
                module_name=module_name,
                parent_id=parent_id,
                scope=scope,
                in_type=in_type,
                out=out,
            )
