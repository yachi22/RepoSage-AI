"""Language-aware import extraction and internal dependency resolution."""

import hashlib
from pathlib import PurePosixPath

from tree_sitter import Node

from app.code_intelligence.symbol_extractor import file_path_to_module_name
from app.ingestion.chunk_extractor import _node_text
from app.ingestion.code_parser import ParsedSourceTree
from app.schemas.code_intelligence import CodeDependency, ResolutionStatus


def _make_dependency_id(
    *,
    repository_id: str,
    source_file: str,
    target_module: str,
    line_number: int,
    ordinal: int,
) -> str:
    raw = f"{repository_id}:{source_file}:{target_module}:{line_number}:{ordinal}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _resolve_python_import(
    *,
    source_file: str,
    target_module: str,
    is_relative: bool,
    dot_level: int,
    repo_files: set[str],
) -> tuple[str | None, bool, ResolutionStatus]:
    source_dir = PurePosixPath(source_file).parent

    if is_relative:
        base_dir = source_dir
        for _ in range(max(0, dot_level - 1)):
            base_dir = base_dir.parent
        rel_parts = [p for p in target_module.lstrip(".").split(".") if p]
        candidate_base = base_dir.joinpath(*rel_parts) if rel_parts else base_dir
        for candidate in (
            f"{candidate_base.as_posix()}.py",
            f"{candidate_base.as_posix()}/__init__.py",
        ):
            normalized = candidate.lstrip("./")
            if normalized in repo_files:
                return normalized, True, ResolutionStatus.RESOLVED
        return None, True, ResolutionStatus.UNRESOLVED

    mod_parts = [p for p in target_module.split(".") if p]
    if not mod_parts:
        return None, False, ResolutionStatus.UNRESOLVED

    mod_path = "/".join(mod_parts)
    direct_candidates = [f"{mod_path}.py", f"{mod_path}/__init__.py"]
    for cand in direct_candidates:
        if cand in repo_files:
            return cand, True, ResolutionStatus.RESOLVED

    # Support common source roots (e.g., backend/, src/)
    matches: list[str] = []
    for root_prefix in ("src/", "backend/", "app/"):
        for cand in direct_candidates:
            prefixed = f"{root_prefix}{cand}"
            if prefixed in repo_files:
                matches.append(prefixed)

    if not matches:
        # Suffix match for nested package layouts
        suffix_py = f"/{mod_path}.py"
        suffix_init = f"/{mod_path}/__init__.py"
        matches = [f for f in repo_files if f.endswith(suffix_py) or f.endswith(suffix_init)]

    if len(matches) == 1:
        return matches[0], True, ResolutionStatus.RESOLVED
    if len(matches) > 1:
        return None, True, ResolutionStatus.AMBIGUOUS

    # Check if top-level package matches a repository package while submodule may be missing
    pkg_init = f"{mod_parts[0]}/__init__.py"
    if pkg_init in repo_files:
        return pkg_init, True, ResolutionStatus.PARTIALLY_RESOLVED

    return None, False, ResolutionStatus.UNRESOLVED


def _resolve_js_ts_import(
    *,
    source_file: str,
    specifier: str,
    repo_files: set[str],
) -> tuple[str | None, bool, bool, ResolutionStatus]:
    is_relative = specifier.startswith("./") or specifier.startswith("../")
    if not is_relative and not specifier.startswith("@/"):
        return None, False, False, ResolutionStatus.UNRESOLVED

    source_dir = PurePosixPath(source_file).parent
    if specifier.startswith("@/"):
        joined = PurePosixPath("src") / specifier[2:]
    else:
        # Normalize .. and . manually on POSIX paths
        parts = list(source_dir.parts)
        for seg in specifier.split("/"):
            if seg in {"", "."}:
                continue
            if seg == "..":
                if not parts:
                    return None, True, True, ResolutionStatus.UNRESOLVED
                parts.pop()
            else:
                parts.append(seg)
        joined = PurePosixPath(*parts) if parts else PurePosixPath("")

    base = joined.as_posix()
    exts = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
    candidates = [base] if any(base.endswith(ext) for ext in exts) else [
        *(f"{base}{ext}" for ext in exts),
        *(f"{base}/index{ext}" for ext in exts),
    ]

    for cand in candidates:
        if cand in repo_files:
            return cand, is_relative, True, ResolutionStatus.RESOLVED

    return None, is_relative, True, ResolutionStatus.UNRESOLVED


def _resolve_java_import(
    *,
    target_module: str,
    repo_files: set[str],
) -> tuple[str | None, bool, ResolutionStatus]:
    rel_java = target_module.replace(".", "/") + ".java"
    matches = [f for f in repo_files if f == rel_java or f.endswith(f"/{rel_java}")]
    if len(matches) == 1:
        return matches[0], True, ResolutionStatus.RESOLVED
    if len(matches) > 1:
        return None, True, ResolutionStatus.AMBIGUOUS
    return None, False, ResolutionStatus.UNRESOLVED


def _resolve_c_cpp_include(
    *,
    source_file: str,
    header: str,
    is_quoted: bool,
    repo_files: set[str],
) -> tuple[str | None, bool, ResolutionStatus]:
    if not is_quoted:
        return None, False, ResolutionStatus.UNRESOLVED

    source_dir = PurePosixPath(source_file).parent
    parts = list(source_dir.parts)
    for seg in header.split("/"):
        if seg in {"", "."}:
            continue
        if seg == "..":
            if parts:
                parts.pop()
        else:
            parts.append(seg)
    rel_cand = PurePosixPath(*parts).as_posix()
    if rel_cand in repo_files:
        return rel_cand, True, ResolutionStatus.RESOLVED

    matches = [f for f in repo_files if f == header or f.endswith(f"/{header}")]
    if len(matches) == 1:
        return matches[0], True, ResolutionStatus.RESOLVED
    if len(matches) > 1:
        return None, True, ResolutionStatus.AMBIGUOUS
    return None, True, ResolutionStatus.UNRESOLVED


def extract_file_dependencies(
    parsed_tree: ParsedSourceTree,
    content_bytes: bytes,
    *,
    repository_id: str,
    file_path: str,
    repo_files: set[str],
) -> list[CodeDependency]:
    """Extract static import/include statements and resolve internal repo dependencies."""
    deps: list[CodeDependency] = []
    source_module = file_path_to_module_name(file_path)
    grammar = parsed_tree.grammar_key
    root = parsed_tree.tree.root_node

    def _add(
        *,
        target_module: str,
        target_file: str | None,
        imported_symbols: list[str],
        is_relative: bool,
        is_internal: bool,
        resolution_status: ResolutionStatus,
        line_number: int,
        raw_statement: str,
    ) -> None:
        deps.append(
            CodeDependency(
                dependency_id=_make_dependency_id(
                    repository_id=repository_id,
                    source_file=file_path,
                    target_module=target_module,
                    line_number=line_number,
                    ordinal=len(deps),
                ),
                repository_id=repository_id,
                source_file=file_path,
                source_module=source_module,
                target_module=target_module,
                target_file=target_file,
                imported_symbols=imported_symbols,
                language=parsed_tree.language,
                is_relative=is_relative,
                is_internal=is_internal,
                resolution_status=resolution_status,
                line_number=line_number,
                raw_statement=raw_statement.strip(),
            )
        )

    if grammar == "python":
        stack: list[Node] = [root]
        while stack:
            node = stack.pop()
            if node.type == "import_statement":
                line_no = node.start_point.row + 1
                raw_stmt = _node_text(node, content_bytes)
                for child in node.children:
                    mod_name = ""
                    if child.type == "dotted_name":
                        mod_name = _node_text(child, content_bytes).strip()
                    elif child.type == "aliased_import":
                        name_node = child.child_by_field_name("name")
                        mod_name = _node_text(name_node, content_bytes).strip()
                    if mod_name:
                        target_file, is_internal, res = _resolve_python_import(
                            source_file=file_path,
                            target_module=mod_name,
                            is_relative=False,
                            dot_level=0,
                            repo_files=repo_files,
                        )
                        _add(
                            target_module=mod_name,
                            target_file=target_file,
                            imported_symbols=[],
                            is_relative=False,
                            is_internal=is_internal,
                            resolution_status=res,
                            line_number=line_no,
                            raw_statement=raw_stmt,
                        )
            elif node.type == "import_from_statement":
                line_no = node.start_point.row + 1
                raw_stmt = _node_text(node, content_bytes)
                mod_name = ""
                is_rel = False
                dot_level = 0
                imported: list[str] = []

                module_node = node.child_by_field_name("module_name")
                if module_node is not None:
                    mod_text = _node_text(module_node, content_bytes).strip()
                    if module_node.type == "relative_import" or mod_text.startswith("."):
                        is_rel = True
                        dot_level = len(mod_text) - len(mod_text.lstrip("."))
                    mod_name = mod_text

                seen_import_kw = False
                for child in node.children:
                    if child.type == "import":
                        seen_import_kw = True
                        continue
                    if not seen_import_kw:
                        if child.type == "relative_import" and not mod_name:
                            mod_text = _node_text(child, content_bytes).strip()
                            is_rel = True
                            dot_level = len(mod_text) - len(mod_text.lstrip("."))
                            mod_name = mod_text
                        continue
                    if child.type == "dotted_name":
                        imported.append(_node_text(child, content_bytes).strip())
                    elif child.type == "aliased_import":
                        name_node = child.child_by_field_name("name")
                        if name_node is not None:
                            imported.append(_node_text(name_node, content_bytes).strip())
                    elif child.type == "wildcard_import":
                        imported.append("*")

                if mod_name:
                    target_file, is_internal, res = _resolve_python_import(
                        source_file=file_path,
                        target_module=mod_name,
                        is_relative=is_rel,
                        dot_level=dot_level,
                        repo_files=repo_files,
                    )
                    _add(
                        target_module=mod_name,
                        target_file=target_file,
                        imported_symbols=imported,
                        is_relative=is_rel,
                        is_internal=is_internal,
                        resolution_status=res,
                        line_number=line_no,
                        raw_statement=raw_stmt,
                    )
            else:
                for child in reversed(node.children):
                    stack.append(child)

    elif grammar in {"javascript", "typescript", "tsx"}:
        stack = [root]
        while stack:
            node = stack.pop()
            if node.type == "import_statement":
                source_node = node.child_by_field_name("source")
                if source_node is not None:
                    specifier = _node_text(source_node, content_bytes).strip().strip("\"'`")
                    imported: list[str] = []
                    for child in node.children:
                        if child.type == "import_clause":
                            for sub in child.children:
                                if sub.type == "identifier":
                                    imported.append(_node_text(sub, content_bytes).strip())
                                elif sub.type == "named_imports":
                                    for spec in sub.children:
                                        if spec.type == "import_specifier":
                                            nm = spec.child_by_field_name("name")
                                            if nm is not None:
                                                imported.append(_node_text(nm, content_bytes).strip())
                                elif sub.type == "namespace_import":
                                    imported.append(_node_text(sub, content_bytes).strip())
                    target_file, is_rel, is_internal, res = _resolve_js_ts_import(
                        source_file=file_path,
                        specifier=specifier,
                        repo_files=repo_files,
                    )
                    _add(
                        target_module=specifier,
                        target_file=target_file,
                        imported_symbols=imported,
                        is_relative=is_rel,
                        is_internal=is_internal,
                        resolution_status=res,
                        line_number=node.start_point.row + 1,
                        raw_statement=_node_text(node, content_bytes),
                    )
            elif node.type == "call_expression":
                fn_node = node.child_by_field_name("function")
                args_node = node.child_by_field_name("arguments")
                if fn_node is not None and _node_text(fn_node, content_bytes).strip() == "require" and args_node is not None:
                    for arg in args_node.children:
                        if arg.type == "string":
                            specifier = _node_text(arg, content_bytes).strip().strip("\"'`")
                            target_file, is_rel, is_internal, res = _resolve_js_ts_import(
                                source_file=file_path,
                                specifier=specifier,
                                repo_files=repo_files,
                            )
                            _add(
                                target_module=specifier,
                                target_file=target_file,
                                imported_symbols=[],
                                is_relative=is_rel,
                                is_internal=is_internal,
                                resolution_status=res,
                                line_number=node.start_point.row + 1,
                                raw_statement=_node_text(node, content_bytes),
                            )
                            break
                for child in reversed(node.children):
                    stack.append(child)
            else:
                for child in reversed(node.children):
                    stack.append(child)

    elif grammar == "java":
        for child in root.children:
            if child.type == "import_declaration":
                raw_stmt = _node_text(child, content_bytes)
                target = ""
                for sub in child.children:
                    if sub.type in {"scoped_identifier", "identifier"}:
                        target = _node_text(sub, content_bytes).strip()
                        break
                if target:
                    target_file, is_internal, res = _resolve_java_import(
                        target_module=target, repo_files=repo_files
                    )
                    _add(
                        target_module=target,
                        target_file=target_file,
                        imported_symbols=[target.split(".")[-1]],
                        is_relative=False,
                        is_internal=is_internal,
                        resolution_status=res,
                        line_number=child.start_point.row + 1,
                        raw_statement=raw_stmt,
                    )

    elif grammar in {"c", "cpp"}:
        stack = [root]
        while stack:
            node = stack.pop()
            if node.type == "preproc_include":
                raw_stmt = _node_text(node, content_bytes)
                path_node = node.child_by_field_name("path")
                if path_node is None:
                    for sub in node.children:
                        if sub.type in {"string_literal", "system_lib_string"}:
                            path_node = sub
                            break
                if path_node is not None:
                    raw_path = _node_text(path_node, content_bytes).strip()
                    is_quoted = raw_path.startswith('"')
                    header = raw_path.strip('"<>')
                    target_file, is_internal, res = _resolve_c_cpp_include(
                        source_file=file_path,
                        header=header,
                        is_quoted=is_quoted,
                        repo_files=repo_files,
                    )
                    _add(
                        target_module=header,
                        target_file=target_file,
                        imported_symbols=[],
                        is_relative=is_quoted,
                        is_internal=is_internal,
                        resolution_status=res,
                        line_number=node.start_point.row + 1,
                        raw_statement=raw_stmt,
                    )
            else:
                for child in reversed(node.children):
                    stack.append(child)

    return deps
