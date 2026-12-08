"""Deterministic AST-based code quality rules across Python, JS/TS, Java, C, and C++."""

from app.code_review.ast_utils import (
    enclosing_symbol_name,
    iter_ast_nodes,
    node_text,
    snippet_for_lines,
)
from app.code_review.rule_registry import (
    RuleDefinition,
    RuleDetectionContext,
    RuleRegistry,
    make_finding_id,
)
from app.schemas.code_review import (
    FindingCategory,
    FindingConfidence,
    FindingSeverity,
    FindingSourceType,
    FindingStatus,
    ReviewFinding,
    RuleDefinitionMetadata,
)

ALL_CODE_LANGUAGES = ["python", "javascript", "typescript", "java", "c", "cpp"]


def _detect_py_mutable_defaults(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect mutable default parameter values (list, dict, set literals) in Python functions."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []
    mutable_types = {"list", "dictionary", "set"}

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in {"default_parameter", "typed_default_parameter"}:
            continue
        value_node = node.child_by_field_name("value")
        if value_node is None or value_node.type not in mutable_types:
            continue

        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="QUAL-PY-001",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=node_text(node, pf.content_bytes)[:40],
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title="Mutable default argument in Python function signature",
                description=(
                    f"Parameter `{node_text(node, pf.content_bytes)}` uses a mutable literal default. "
                    "Python evaluates default values once at function definition time, so mutations "
                    "persist across calls."
                ),
                category=FindingCategory.BUG_RISK,
                severity=FindingSeverity.MEDIUM,
                confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.CONFIRMED_PATTERN,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation=(
                    "Default the parameter to `None` and allocate the new list, dict, or set inside the function body."
                ),
                rule_id="QUAL-PY-001",
                language=pf.language,
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_py_exception_handling(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect bare/empty except clauses and broad exception swallowing in Python."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type != "except_clause":
            continue
        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1

        # Determine caught exception types and body block
        block_node = next((c for c in node.children if c.type == "block"), None)
        body_stmts = [
            c
            for c in (block_node.named_children if block_node else [])
            if c.type != "comment"
        ]
        clause_header = node_text(node, pf.content_bytes).splitlines()[0].strip()
        is_bare_except = clause_header.startswith("except:")
        is_empty_pass = (
            len(body_stmts) == 1
            and body_stmts[0].type in {"pass_statement", "expression_statement"}
            and node_text(body_stmts[0], pf.content_bytes).strip() in {"pass", "..."}
        )

        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        if is_bare_except or is_empty_pass:
            findings.append(
                ReviewFinding(
                    finding_id=make_finding_id(
                        repository_id=ctx.repository_id,
                        rule_id="QUAL-PY-002",
                        file_path=pf.file_path,
                        start_line=start_line,
                        end_line=end_line,
                    ),
                    review_id=ctx.review_id,
                    repository_id=ctx.repository_id,
                    title="Bare or empty exception handler",
                    description=(
                        "This `except` block either catches all exceptions (including SystemExit/KeyboardInterrupt) "
                        "or silently discards the error using `pass`/`...`, hiding failures."
                    ),
                    category=FindingCategory.BUG_RISK,
                    severity=FindingSeverity.MEDIUM if is_empty_pass else FindingSeverity.HIGH,
                    confidence=FindingConfidence.HIGH,
                    source_type=FindingSourceType.RULE_BASED,
                    status=FindingStatus.CONFIRMED_PATTERN,
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    evidence=snippet_for_lines(pf.lines, start_line, end_line),
                    recommendation=(
                        "Catch specific exception subclasses and either log context, recover explicitly, or re-raise."
                    ),
                    rule_id="QUAL-PY-002",
                    language=pf.language,
                    cwe_id="CWE-390",
                    related_symbols=[sym] if sym else [],
                )
            )
            continue

        is_broad_exception = any(
            token in clause_header for token in ("except Exception", "except BaseException")
        )
        if is_broad_exception and block_node is not None:
            body_text = node_text(block_node, pf.content_bytes).lower()
            has_handling = any(
                kw in body_text
                for kw in ("raise", "logger.", "logging.", "log.", "warn", "error", "print(", "return")
            )
            if not has_handling:
                findings.append(
                    ReviewFinding(
                        finding_id=make_finding_id(
                            repository_id=ctx.repository_id,
                            rule_id="QUAL-PY-002",
                            file_path=pf.file_path,
                            start_line=start_line,
                            end_line=end_line,
                            discriminator="broad_swallow",
                        ),
                        review_id=ctx.review_id,
                        repository_id=ctx.repository_id,
                        title="Broad exception caught without logging or re-raising",
                        description=(
                            f"`{clause_header}` catches broad `Exception`/`BaseException` without logging or re-raising."
                        ),
                        category=FindingCategory.CODE_QUALITY,
                        severity=FindingSeverity.LOW,
                        confidence=FindingConfidence.MEDIUM,
                        source_type=FindingSourceType.RULE_BASED,
                        status=FindingStatus.LIKELY_ISSUE,
                        file_path=pf.file_path,
                        start_line=start_line,
                        end_line=end_line,
                        evidence=snippet_for_lines(pf.lines, start_line, end_line),
                        recommendation="Narrow the exception type or record diagnostic logging before fallback.",
                        rule_id="QUAL-PY-002",
                        language=pf.language,
                        cwe_id="CWE-391",
                        related_symbols=[sym] if sym else [],
                    )
                )
    return findings


def _detect_py_unused_imports(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect reliably unused top-level Python imports (skipping __init__.py & noqa)."""
    pf = ctx.parsed_file
    if pf.file_path.endswith("__init__.py") or pf.parsed_tree.has_syntax_error:
        return []

    root = pf.parsed_tree.tree.root_node
    imported_entries: list[tuple[str, int, int, str]] = []

    for child in root.children:
        if child.type not in {"import_statement", "import_from_statement"}:
            continue
        raw = node_text(child, pf.content_bytes)
        if "noqa" in raw.lower() or "__future__" in raw or "*" in raw:
            continue
        start_line = child.start_point.row + 1
        end_line = child.end_point.row + 1

        if child.type == "import_statement":
            for sub in child.children:
                if sub.type == "dotted_name":
                    name = node_text(sub, pf.content_bytes).split(".")[0].strip()
                    if name:
                        imported_entries.append((name, start_line, end_line, raw))
                elif sub.type == "aliased_import":
                    alias = sub.child_by_field_name("alias")
                    if alias is not None:
                        imported_entries.append((node_text(alias, pf.content_bytes).strip(), start_line, end_line, raw))
        elif child.type == "import_from_statement":
            seen_kw = False
            for sub in child.children:
                if sub.type == "import":
                    seen_kw = True
                    continue
                if not seen_kw:
                    continue
                if sub.type == "dotted_name":
                    name = node_text(sub, pf.content_bytes).split(".")[0].strip()
                    if name:
                        imported_entries.append((name, start_line, end_line, raw))
                elif sub.type == "aliased_import":
                    alias = sub.child_by_field_name("alias")
                    if alias is not None:
                        imported_entries.append((node_text(alias, pf.content_bytes).strip(), start_line, end_line, raw))

    if not imported_entries:
        return []

    # Collect all non-import identifier occurrences in the file AST
    used_identifiers: set[str] = set()
    for node in iter_ast_nodes(root):
        if node.type == "identifier":
            # Exclude identifiers inside top-level import declarations themselves
            parent = node.parent
            inside_import = False
            while parent is not None:
                if parent.type in {"import_statement", "import_from_statement"}:
                    inside_import = True
                    break
                parent = parent.parent
            if not inside_import:
                used_identifiers.add(node_text(node, pf.content_bytes).strip())

    findings: list[ReviewFinding] = []
    for sym_name, start_line, end_line, _raw in imported_entries:
        if sym_name in used_identifiers:
            continue
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="QUAL-PY-003",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=sym_name,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title=f"Potentially unused import `{sym_name}`",
                description=(
                    f"`{sym_name}` is imported at line {start_line} with no direct AST identifier reference "
                    "elsewhere in the module (excluding `__init__.py` re-exports)."
                ),
                category=FindingCategory.CODE_QUALITY,
                severity=FindingSeverity.LOW,
                confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.LIKELY_ISSUE,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation=(
                    f"Remove unused import `{sym_name}` if it is not required for runtime registration side effects."
                ),
                rule_id="QUAL-PY-003",
                language=pf.language,
            )
        )
    return findings


def _detect_py_unclosed_open(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect Python open() calls not wrapped in a `with` context manager."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type != "call":
            continue
        fn_node = node.child_by_field_name("function")
        if node_text(fn_node, pf.content_bytes).strip() != "open":
            continue

        # Walk up to see if inside a with_item / with_statement or returned directly
        parent = node.parent
        safe = False
        while parent is not None:
            if parent.type in {"with_item", "with_statement", "return_statement"}:
                safe = True
                break
            if parent.type in {"function_definition", "module"}:
                break
            parent = parent.parent
        if safe:
            continue

        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="QUAL-PY-004",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title="File opened without `with` context manager",
                description=(
                    "`open(...)` is called outside a `with` statement, increasing the risk of leaked file descriptors on exceptions."
                ),
                category=FindingCategory.RESOURCE_MANAGEMENT,
                severity=FindingSeverity.LOW,
                confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.LIKELY_ISSUE,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation="Wrap `open(...)` inside `with open(...) as f:` so closure is guaranteed.",
                rule_id="QUAL-PY-004",
                language=pf.language,
                cwe_id="CWE-775",
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_js_empty_catch_and_loose_eq(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect empty catch clauses in JS/TS/TSX."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type != "catch_clause":
            continue
        body = node.child_by_field_name("body")
        if body is None:
            continue
        stmts = [c for c in body.named_children if c.type != "comment"]
        if not stmts:
            start_line = node.start_point.row + 1
            end_line = node.end_point.row + 1
            sym = enclosing_symbol_name(ctx.file_symbols, start_line)
            findings.append(
                ReviewFinding(
                    finding_id=make_finding_id(
                        repository_id=ctx.repository_id,
                        rule_id="QUAL-JS-001",
                        file_path=pf.file_path,
                        start_line=start_line,
                        end_line=end_line,
                    ),
                    review_id=ctx.review_id,
                    repository_id=ctx.repository_id,
                    title="Empty catch block silently swallows errors",
                    description="Catch clause has an empty body, hiding runtime exceptions and async failures.",
                    category=FindingCategory.BUG_RISK,
                    severity=FindingSeverity.MEDIUM,
                    confidence=FindingConfidence.HIGH,
                    source_type=FindingSourceType.RULE_BASED,
                    status=FindingStatus.CONFIRMED_PATTERN,
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    evidence=snippet_for_lines(pf.lines, start_line, end_line),
                    recommendation="Log, handle explicitly, or re-throw the caught error inside the catch block.",
                    rule_id="QUAL-JS-001",
                    language=pf.language,
                    cwe_id="CWE-390",
                    related_symbols=[sym] if sym else [],
                )
            )
    return findings


def _detect_unreachable_code(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect statements immediately following return/raise/throw/break/continue in a block."""
    pf = ctx.parsed_file
    if pf.parsed_tree.has_syntax_error:
        return []

    block_types = {"block", "statement_block", "compound_statement"}
    terminal_types = {
        "return_statement",
        "raise_statement",
        "throw_statement",
        "break_statement",
        "continue_statement",
    }
    findings: list[ReviewFinding] = []

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in block_types:
            continue
        children = [
            c
            for c in node.named_children
            if c.type
            not in {
                "comment",
                "function_definition",
                "class_definition",
                "function_declaration",
                "class_declaration",
            }
        ]
        for idx, stmt in enumerate(children[:-1]):
            if stmt.type in terminal_types:
                next_stmt = children[idx + 1]
                start_line = next_stmt.start_point.row + 1
                end_line = next_stmt.end_point.row + 1
                sym = enclosing_symbol_name(ctx.file_symbols, start_line)
                findings.append(
                    ReviewFinding(
                        finding_id=make_finding_id(
                            repository_id=ctx.repository_id,
                            rule_id="QUAL-ALL-001",
                            file_path=pf.file_path,
                            start_line=start_line,
                            end_line=end_line,
                        ),
                        review_id=ctx.review_id,
                        repository_id=ctx.repository_id,
                        title="Unreachable code after control-flow exit statement",
                        description=(
                            f"Statement after `{stmt.type.replace('_', ' ')}` in the same block will never execute."
                        ),
                        category=FindingCategory.BUG_RISK,
                        severity=FindingSeverity.MEDIUM,
                        confidence=FindingConfidence.HIGH,
                        source_type=FindingSourceType.RULE_BASED,
                        status=FindingStatus.CONFIRMED_PATTERN,
                        file_path=pf.file_path,
                        start_line=start_line,
                        end_line=end_line,
                        evidence=snippet_for_lines(pf.lines, stmt.start_point.row + 1, end_line),
                        recommendation="Remove the dead statement or fix the intended control-flow branch.",
                        rule_id="QUAL-ALL-001",
                        language=pf.language,
                        cwe_id="CWE-561",
                        related_symbols=[sym] if sym else [],
                    )
                )
                break
    return findings


def _detect_high_complexity(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Flag functions/methods exceeding branch complexity threshold (>= 12 branches)."""
    pf = ctx.parsed_file
    fn_types = {
        "function_definition",
        "function_declaration",
        "method_definition",
        "method_declaration",
        "arrow_function",
    }
    branch_types = {
        "if_statement",
        "elif_clause",
        "else_if_clause",
        "for_statement",
        "for_in_statement",
        "while_statement",
        "do_statement",
        "except_clause",
        "catch_clause",
        "case_statement",
        "match_case",
        "conditional_expression",
        "ternary_expression",
    }
    findings: list[ReviewFinding] = []

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in fn_types:
            continue
        # Only inspect top/method-sized functions spanning >= 15 lines
        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        if (end_line - start_line) < 15:
            continue

        branches = 1
        for sub in iter_ast_nodes(node):
            if sub is not node and sub.type in fn_types:
                continue
            if sub.type in branch_types:
                branches += 1

        if branches >= 12:
            sym = enclosing_symbol_name(ctx.file_symbols, start_line) or "anonymous function"
            findings.append(
                ReviewFinding(
                    finding_id=make_finding_id(
                        repository_id=ctx.repository_id,
                        rule_id="QUAL-ALL-002",
                        file_path=pf.file_path,
                        start_line=start_line,
                        end_line=min(end_line, start_line + 3),
                        discriminator=sym,
                    ),
                    review_id=ctx.review_id,
                    repository_id=ctx.repository_id,
                    title=f"High cyclomatic complexity in `{sym}` ({branches} branches)",
                    description=(
                        f"Function `{sym}` has estimated branch complexity {branches} across {end_line - start_line + 1} lines, "
                        "making edge cases harder to reason about and test."
                    ),
                    category=FindingCategory.CODE_QUALITY,
                    severity=FindingSeverity.LOW if branches < 18 else FindingSeverity.MEDIUM,
                    confidence=FindingConfidence.HIGH,
                    source_type=FindingSourceType.STATIC_ANALYSIS,
                    status=FindingStatus.CONFIRMED_PATTERN,
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    evidence=snippet_for_lines(pf.lines, start_line, min(end_line, start_line + 6)),
                    recommendation="Decompose independent validation or branching steps into smaller, focused helper functions.",
                    rule_id="QUAL-ALL-002",
                    language=pf.language,
                    related_symbols=[sym] if sym != "anonymous function" else [],
                )
            )
    return findings


def _detect_suspicious_conditionals(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect tautological comparisons like `x == x` or `a != a` in AST comparison nodes."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []
    cmp_ops = {"==", "!=", "===", "!==", "<", ">", "<=", ">="}

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in {"comparison_operator", "binary_expression"}:
            continue
        if node.type == "binary_expression":
            op_node = node.child_by_field_name("operator")
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            op_txt = node_text(op_node, pf.content_bytes).strip()
            if op_txt not in cmp_ops or left is None or right is None:
                continue
        else:
            named = node.named_children
            if len(named) != 2:
                continue
            left, right = named[0], named[1]
            op_txt = next(
                (node_text(c, pf.content_bytes).strip() for c in node.children if node_text(c, pf.content_bytes).strip() in cmp_ops),
                "",
            )
            if not op_txt:
                continue

        left_txt = " ".join(node_text(left, pf.content_bytes).split())
        right_txt = " ".join(node_text(right, pf.content_bytes).split())
        if not left_txt or left_txt != right_txt:
            continue
        # Ignore NaN check idiomatic `x != x` only in C/JS? Wait: Python/all flag cautiously with MEDIUM confidence
        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="QUAL-ALL-003",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=left_txt,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title=f"Suspicious self-comparison `{left_txt} {op_txt} {right_txt}`",
                description=(
                    f"Expression `{left_txt} {op_txt} {right_txt}` compares an identical left and right operand."
                ),
                category=FindingCategory.BUG_RISK,
                severity=FindingSeverity.MEDIUM,
                confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.CONFIRMED_PATTERN,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation="Verify whether one side of the comparison was meant to reference a different variable or attribute.",
                rule_id="QUAL-ALL-003",
                language=pf.language,
                cwe_id="CWE-571",
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def register_quality_rules(registry: RuleRegistry) -> None:
    """Register all Milestone 7 deterministic code quality rules."""
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="QUAL-PY-001",
                name="Mutable Default Argument",
                description="Flags Python function parameters defaulting to mutable list, dict, or set literals.",
                category=FindingCategory.BUG_RISK,
                supported_languages=["python"],
                default_severity=FindingSeverity.MEDIUM,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                remediation_guidance="Use `None` as the default and instantiate a fresh container inside the function body.",
            ),
            detector=_detect_py_mutable_defaults,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="QUAL-PY-002",
                name="Bare or Empty Exception Handler",
                description="Detects Python bare `except:`, silent `pass`/`...`, and unlogged broad `except Exception` handlers.",
                category=FindingCategory.BUG_RISK,
                supported_languages=["python"],
                default_severity=FindingSeverity.MEDIUM,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-390",
                remediation_guidance="Catch specific exceptions and log, handle, or re-raise errors.",
            ),
            detector=_detect_py_exception_handling,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="QUAL-PY-003",
                name="Unused Python Import",
                description="Identifies top-level Python imports lacking any identifier usage in the module AST.",
                category=FindingCategory.CODE_QUALITY,
                supported_languages=["python"],
                default_severity=FindingSeverity.LOW,
                default_confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                remediation_guidance="Remove unused imports unless kept intentionally for side effects.",
            ),
            detector=_detect_py_unused_imports,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="QUAL-PY-004",
                name="Unclosed File Resource",
                description="Flags Python `open()` calls outside `with` context managers.",
                category=FindingCategory.RESOURCE_MANAGEMENT,
                supported_languages=["python"],
                default_severity=FindingSeverity.LOW,
                default_confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-775",
                remediation_guidance="Prefer `with open(...) as handle:` for deterministic resource cleanup.",
            ),
            detector=_detect_py_unclosed_open,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="QUAL-JS-001",
                name="Empty Catch Block",
                description="Flags JavaScript/TypeScript catch blocks that silently swallow errors.",
                category=FindingCategory.BUG_RISK,
                supported_languages=["javascript", "typescript"],
                default_severity=FindingSeverity.MEDIUM,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-390",
                remediation_guidance="Log, handle, or re-throw caught exceptions.",
            ),
            detector=_detect_js_empty_catch_and_loose_eq,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="QUAL-ALL-001",
                name="Unreachable Code",
                description="Flags statements immediately following return, raise/throw, break, or continue in the same block.",
                category=FindingCategory.BUG_RISK,
                supported_languages=ALL_CODE_LANGUAGES,
                default_severity=FindingSeverity.MEDIUM,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-561",
                remediation_guidance="Remove unreachable statements or correct the preceding control flow.",
            ),
            detector=_detect_unreachable_code,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="QUAL-ALL-002",
                name="High Cyclomatic Complexity",
                description="Identifies large functions/methods with >= 12 control-flow branches.",
                category=FindingCategory.CODE_QUALITY,
                supported_languages=ALL_CODE_LANGUAGES,
                default_severity=FindingSeverity.LOW,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.STATIC_ANALYSIS,
                remediation_guidance="Refactor deeply nested logic into cohesive single-purpose helpers.",
            ),
            detector=_detect_high_complexity,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="QUAL-ALL-003",
                name="Suspicious Self-Comparison",
                description="Detects binary comparison expressions comparing identical left and right operands.",
                category=FindingCategory.BUG_RISK,
                supported_languages=ALL_CODE_LANGUAGES,
                default_severity=FindingSeverity.MEDIUM,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-571",
                remediation_guidance="Check both sides of the comparison expression for typo or logic error.",
            ),
            detector=_detect_suspicious_conditionals,
        )
    )
