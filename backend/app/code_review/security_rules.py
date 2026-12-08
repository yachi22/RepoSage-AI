"""Deterministic AST-assisted security analysis rules with CWE and OWASP Top 10:2021 mappings."""

import re

from tree_sitter import Node

from app.code_review.ast_utils import (
    enclosing_symbol_name,
    is_string_literal_only,
    iter_ast_nodes,
    node_text,
    snippet_for_lines,
)
from app.code_review.quality_rules import register_quality_rules
from app.code_review.rule_registry import (
    OWASP_TOP10_2021_REF,
    RuleDefinition,
    RuleDetectionContext,
    RuleRegistry,
    make_finding_id,
)
from app.code_review.secret_redactor import detect_secrets_in_line, redact_line_secrets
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

_SQL_KEYWORDS_RE = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE)\b", re.IGNORECASE)


def _first_call_arg(call_node: Node) -> Node | None:
    args_node = call_node.child_by_field_name("arguments")
    if args_node is None:
        return None
    for child in args_node.named_children:
        if child.type not in {"comment"}:
            return child
    return None


def _all_call_args_text(call_node: Node, content_bytes: bytes) -> str:
    args_node = call_node.child_by_field_name("arguments")
    return node_text(args_node, content_bytes) if args_node is not None else ""


def _is_dynamic_string_expr(arg: Node | None, content_bytes: bytes) -> bool:
    """Return True if arg constructs a string dynamically (f-string, +, %, .format, template)."""
    if arg is None or is_string_literal_only(arg):
        return False
    txt = node_text(arg, content_bytes)
    if arg.type in {"string", "template_string"}:
        return True
    if arg.type == "binary_expression" or arg.type == "binary_operator":
        return "+" in txt or "%" in txt
    if arg.type == "call" and ".format" in txt:
        return True
    return False


def _detect_sql_injection(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect dynamic string construction inside SQL execution calls."""
    pf = ctx.parsed_file
    sql_callees = {"execute", "executemany", "executescript", "raw", "rawquery", "query", "createStatement"}
    findings: list[ReviewFinding] = []

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in {"call", "call_expression", "method_invocation"}:
            continue
        fn_node = node.child_by_field_name("function") or node.child_by_field_name("name")
        callee_full = node_text(fn_node, pf.content_bytes).strip()
        callee_leaf = callee_full.split(".")[-1]
        if callee_leaf.lower() not in sql_callees:
            continue

        first_arg = _first_call_arg(node)
        if first_arg is None:
            continue

        arg_text = node_text(first_arg, pf.content_bytes)
        if not _SQL_KEYWORDS_RE.search(arg_text):
            continue
        if is_string_literal_only(first_arg):
            # Parameterized constant SQL query is safe
            continue
        if not _is_dynamic_string_expr(first_arg, pf.content_bytes):
            continue

        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-INJ-001",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=callee_leaf,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title="Potential SQL injection via dynamic SQL string construction",
                description=(
                    f"Call `{callee_full}(...)` constructs a SQL statement using interpolation or string concatenation. "
                    "If user-controlled values reach this expression without binding, SQL injection may occur."
                ),
                category=FindingCategory.INJECTION,
                severity=FindingSeverity.HIGH,
                confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.LIKELY_ISSUE,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation=(
                    "Use parameterized queries / prepared statements (e.g. `cursor.execute(sql, params)`) instead of interpolating values."
                ),
                rule_id="SEC-INJ-001",
                language=pf.language,
                cwe_id="CWE-89",
                owasp_category="A03:2021 - Injection",
                owasp_reference=OWASP_TOP10_2021_REF,
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_command_injection(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect OS command/shell execution patterns (shell=True, os.system, exec)."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []
    lang = pf.language.lower()

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in {"call", "call_expression", "method_invocation"}:
            continue
        fn_node = node.child_by_field_name("function") or node.child_by_field_name("name")
        callee = node_text(fn_node, pf.content_bytes).strip()
        args_text = _all_call_args_text(node, pf.content_bytes)
        first_arg = _first_call_arg(node)

        flagged = False
        reason = ""
        confidence = FindingConfidence.MEDIUM

        if lang == "python":
            if callee in {"os.system", "os.popen"}:
                if not is_string_literal_only(first_arg):
                    flagged = True
                    reason = f"`{callee}` invokes a subshell with non-constant command input."
                    confidence = FindingConfidence.HIGH
                else:
                    flagged = True
                    reason = f"`{callee}` spawns a system shell; prefer `subprocess.run([...], shell=False)`."
                    confidence = FindingConfidence.MEDIUM
            elif callee.startswith("subprocess.") and re.search(r"\bshell\s*=\s*True\b", args_text):
                flagged = True
                reason = f"`{callee}` is invoked with `shell=True`, enabling shell metacharacter interpretation."
                confidence = FindingConfidence.HIGH if not is_string_literal_only(first_arg) else FindingConfidence.MEDIUM
        elif lang in {"javascript", "typescript"}:
            if callee in {"exec", "execSync", "child_process.exec", "child_process.execSync"}:
                if not is_string_literal_only(first_arg):
                    flagged = True
                    reason = f"`{callee}` executes a shell command with dynamic input; prefer `execFile`/`spawn` with argument arrays."
                    confidence = FindingConfidence.HIGH
        elif lang == "java":
            if "getRuntime().exec" in node_text(node, pf.content_bytes) or callee == "exec":
                if not is_string_literal_only(first_arg):
                    flagged = True
                    reason = "`Runtime.exec` called with non-literal command input; use `ProcessBuilder` with explicit argument list."
        elif lang in {"c", "cpp"} and callee in {"system", "popen"}:
            flagged = True
            reason = f"Direct call to `{callee}` invokes the OS shell interpreter."

        if not flagged:
            continue

        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-INJ-002",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=callee,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title="Unsafe shell / command execution pattern",
                description=reason,
                category=FindingCategory.INJECTION,
                severity=FindingSeverity.HIGH,
                confidence=confidence,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.LIKELY_ISSUE,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation=(
                    "Pass command arguments as an explicit array with `shell=False` / `execFile` and strictly validate inputs."
                ),
                rule_id="SEC-INJ-002",
                language=pf.language,
                cwe_id="CWE-78",
                owasp_category="A03:2021 - Injection",
                owasp_reference=OWASP_TOP10_2021_REF,
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_eval_and_deserialization(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect dynamic code evaluation (eval/exec/new Function) and unsafe pickle/yaml deserialization."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []
    lang = pf.language.lower()

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in {"call", "call_expression", "new_expression"}:
            continue
        fn_node = node.child_by_field_name("function") or node.child_by_field_name("constructor")
        callee = node_text(fn_node, pf.content_bytes).strip()
        args_text = _all_call_args_text(node, pf.content_bytes)
        first_arg = _first_call_arg(node)

        title = ""
        desc = ""
        cwe = "CWE-95"
        owasp = "A03:2021 - Injection"
        rec = ""

        if lang == "python":
            if callee in {"eval", "exec"} and not is_string_literal_only(first_arg):
                title = f"Dynamic code execution via `{callee}(...)`"
                desc = f"`{callee}` executes arbitrary Python strings at runtime; untrusted inputs lead to remote code execution."
                rec = "Avoid `eval`/`exec`; use `ast.literal_eval` for data literals or explicit dispatch tables."
            elif callee in {"pickle.load", "pickle.loads", "marshal.load", "marshal.loads"}:
                title = f"Unsafe deserialization via `{callee}`"
                desc = f"`{callee}` deserializes arbitrary Python opcodes that can execute arbitrary code on load."
                cwe = "CWE-502"
                owasp = "A08:2021 - Software and Data Integrity Failures"
                rec = "Deserialize untrusted data with JSON or schema-validated formats instead of `pickle`/`marshal`."
            elif callee in {"yaml.load", "yaml.unsafe_load"} and "SafeLoader" not in args_text and "CSafeLoader" not in args_text:
                title = f"Unsafe YAML deserialization via `{callee}`"
                desc = "`yaml.load` without `SafeLoader` allows instantiating arbitrary Python objects."
                cwe = "CWE-502"
                owasp = "A08:2021 - Software and Data Integrity Failures"
                rec = "Use `yaml.safe_load(...)` or pass `Loader=yaml.SafeLoader`."
        elif lang in {"javascript", "typescript"}:
            if (callee == "eval" or (node.type == "new_expression" and callee == "Function")) and not is_string_literal_only(first_arg):
                title = f"Dynamic JavaScript evaluation via `{callee}`"
                desc = f"`{callee}` evaluates runtime strings as executable JavaScript."
                rec = "Replace dynamic code evaluation with static functions or `JSON.parse`."

        if not title:
            continue

        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-INJ-003",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=callee,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title=title,
                description=desc,
                category=FindingCategory.INJECTION,
                severity=FindingSeverity.HIGH,
                confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.CONFIRMED_PATTERN,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation=rec,
                rule_id="SEC-INJ-003",
                language=pf.language,
                cwe_id=cwe,
                owasp_category=owasp,
                owasp_reference=OWASP_TOP10_2021_REF,
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_path_traversal(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect dynamic file-path access lacking local path canonicalization guards."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []
    file_callees = {"open", "send_file", "FileResponse", "readFile", "readFileSync", "createReadStream"}
    guard_tokens = ("realpath", "abspath", "commonpath", "resolve(", "secure_filename", "is_relative_to")

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in {"call", "call_expression"}:
            continue
        fn_node = node.child_by_field_name("function")
        callee = node_text(fn_node, pf.content_bytes).strip().split(".")[-1]
        if callee not in file_callees:
            continue
        first_arg = _first_call_arg(node)
        if not _is_dynamic_string_expr(first_arg, pf.content_bytes):
            continue

        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        # Check surrounding window (+/- 12 lines) for path traversal safeguards
        win_start = max(0, start_line - 12)
        win_end = min(len(pf.lines), end_line + 4)
        surrounding = "\n".join(pf.lines[win_start:win_end]).lower()
        if any(guard in surrounding for guard in guard_tokens):
            continue

        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-INJ-004",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=callee,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title="Potential path traversal in dynamic file operation",
                description=(
                    f"`{callee}(...)` constructs a file path dynamically without nearby canonicalization checks "
                    "(`realpath`/`commonpath`/`resolve`/`secure_filename`). Verify whether input is user-supplied."
                ),
                category=FindingCategory.INJECTION,
                severity=FindingSeverity.MEDIUM,
                confidence=FindingConfidence.LOW,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.NEEDS_MANUAL_REVIEW,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation=(
                    "Resolve canonical paths with `Path.resolve()` and verify `is_relative_to(base_dir)` or `os.path.commonpath`."
                ),
                rule_id="SEC-INJ-004",
                language=pf.language,
                cwe_id="CWE-22",
                owasp_category="A01:2021 - Broken Access Control",
                owasp_reference=OWASP_TOP10_2021_REF,
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_hardcoded_secrets(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect exposed API keys, private keys, and hardcoded credentials with strict redaction."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []

    for line_idx, line in enumerate(pf.lines, start=1):
        detected = detect_secrets_in_line(line)
        if not detected:
            continue
        kind, redacted_preview = detected[0]
        sym = enclosing_symbol_name(ctx.file_symbols, line_idx)
        redacted_line = redact_line_secrets(line).strip()
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-SEC-001",
                    file_path=pf.file_path,
                    start_line=line_idx,
                    end_line=line_idx,
                    discriminator=kind,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title=f"Potential hardcoded secret ({kind})",
                description=(
                    f"Detected a non-placeholder credential pattern matching `{kind}` (masked preview: `{redacted_preview}`). "
                    "Raw secret material is redacted from storage and API output."
                ),
                category=FindingCategory.SECRETS,
                severity=FindingSeverity.CRITICAL if "Private Key" in kind or "Token" in kind or "API Key" in kind else FindingSeverity.HIGH,
                confidence=FindingConfidence.HIGH if "Private Key" in kind or "***" in redacted_preview else FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.LIKELY_ISSUE,
                file_path=pf.file_path,
                start_line=line_idx,
                end_line=line_idx,
                evidence=f"{line_idx}: {redacted_line}",
                recommendation=(
                    "Rotate any exposed credential immediately and load secrets from environment variables or a secret manager."
                ),
                rule_id="SEC-SEC-001",
                language=pf.language,
                cwe_id="CWE-798",
                owasp_category="A07:2021 - Identification and Authentication Failures",
                owasp_reference=OWASP_TOP10_2021_REF,
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_weak_cryptography(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect weak hash functions (MD5/SHA1) and weak ciphers (DES/ARC4/ECB)."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []
    weak_calls = (
        "hashlib.md5",
        "hashlib.sha1",
        "createHash('md5')",
        'createHash("md5")',
        "createHash('sha1')",
        'createHash("sha1")',
        "DES",
        "ARC4",
        "MODE_ECB",
        'getInstance("MD5")',
        'getInstance("SHA-1")',
    )
    seen_lines: set[int] = set()

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type not in {"call", "call_expression", "method_invocation"}:
            continue
        start_line = node.start_point.row + 1
        if start_line in seen_lines:
            continue
        fn_node = node.child_by_field_name("function") or node.child_by_field_name("name")
        target_txt = (
            f"{node_text(fn_node, pf.content_bytes)}({_all_call_args_text(node, pf.content_bytes)})"
            if fn_node is not None
            else node_text(node, pf.content_bytes)
        )
        matched = next((tok for tok in weak_calls if tok in target_txt), None)
        if not matched:
            continue
        seen_lines.add(start_line)
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-CRY-001",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=matched,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title=f"Weak cryptographic primitive `{matched}`",
                description=(
                    f"`{matched}` uses an algorithm considered cryptographically weak for security use cases. "
                    "Verify whether this usage is strictly non-security (e.g., cache key) vs. password/signature hashing."
                ),
                category=FindingCategory.CRYPTOGRAPHY,
                severity=FindingSeverity.MEDIUM,
                confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.NEEDS_MANUAL_REVIEW,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation="Use SHA-256/SHA-3 for digests, Argon2/bcrypt for passwords, and AES-GCM for symmetric encryption.",
                rule_id="SEC-CRY-001",
                language=pf.language,
                cwe_id="CWE-327",
                owasp_category="A02:2021 - Cryptographic Failures",
                owasp_reference=OWASP_TOP10_2021_REF,
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_disabled_tls(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect disabled TLS certificate verification flags."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []

    tls_patterns = [
        (re.compile(r"\bverify\s*=\s*False\b"), "TLS certificate verification disabled (`verify=False`)", FindingSeverity.HIGH, "CWE-295", "A02:2021 - Cryptographic Failures"),
        (re.compile(r"rejectUnauthorized\s*:\s*false"), "Node TLS certificate verification disabled (`rejectUnauthorized: false`)", FindingSeverity.HIGH, "CWE-295", "A02:2021 - Cryptographic Failures"),
        (re.compile(r"_create_unverified_context"), "Unverified SSL context enabled", FindingSeverity.HIGH, "CWE-295", "A02:2021 - Cryptographic Failures"),
    ]
    for idx, line in enumerate(pf.lines, start=1):
        for pat, title, sev, cwe, owasp in tls_patterns:
            if pat.search(line):
                sym = enclosing_symbol_name(ctx.file_symbols, idx)
                findings.append(
                    ReviewFinding(
                        finding_id=make_finding_id(
                            repository_id=ctx.repository_id,
                            rule_id="SEC-CFG-001",
                            file_path=pf.file_path,
                            start_line=idx,
                            end_line=idx,
                            discriminator=cwe,
                        ),
                        review_id=ctx.review_id,
                        repository_id=ctx.repository_id,
                        title=title,
                        description="Disabling TLS validation exposes connections to man-in-the-middle attacks.",
                        category=FindingCategory.INSECURE_CONFIG,
                        severity=sev,
                        confidence=FindingConfidence.HIGH,
                        source_type=FindingSourceType.RULE_BASED,
                        status=FindingStatus.CONFIRMED_PATTERN,
                        file_path=pf.file_path,
                        start_line=idx,
                        end_line=idx,
                        evidence=snippet_for_lines(pf.lines, idx, idx),
                        recommendation="Remove TLS bypass flags and configure trusted CA certificates.",
                        rule_id="SEC-CFG-001",
                        language=pf.language,
                        cwe_id=cwe,
                        owasp_category=owasp,
                        owasp_reference=OWASP_TOP10_2021_REF,
                        related_symbols=[sym] if sym else [],
                    )
                )
    return findings


def _detect_cors_or_debug_config(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect wildcard CORS with credentials or hardcoded debug/bind defaults."""
    pf = ctx.parsed_file
    findings: list[ReviewFinding] = []
    source = pf.source_text

    if ("allow_origins=[\"*\"]" in source or "allow_origins=['*']" in source or "origin: '*'" in source) and (
        "allow_credentials=True" in source or "credentials: true" in source
    ):
        line_no = next(
            (i for i, ln in enumerate(pf.lines, start=1) if "allow_origins" in ln or "origin:" in ln),
            1,
        )
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-CFG-002",
                    file_path=pf.file_path,
                    start_line=line_no,
                    end_line=line_no,
                    discriminator="cors_wildcard_creds",
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title="Overly permissive CORS wildcard combined with credentials",
                description=(
                    "Configuring wildcard origins alongside credentialed requests weakens cross-origin isolation "
                    "(verify whether this applies only to local development settings)."
                ),
                category=FindingCategory.INSECURE_CONFIG,
                severity=FindingSeverity.MEDIUM,
                confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.NEEDS_MANUAL_REVIEW,
                file_path=pf.file_path,
                start_line=line_no,
                end_line=line_no,
                evidence=snippet_for_lines(pf.lines, line_no, line_no + 3),
                recommendation="Restrict `allow_origins` to explicit trusted origin URLs.",
                rule_id="SEC-CFG-002",
                language=pf.language,
                cwe_id="CWE-942",
                owasp_category="A05:2021 - Security Misconfiguration",
                owasp_reference=OWASP_TOP10_2021_REF,
            )
        )

    for idx, line in enumerate(pf.lines, start=1):
        if re.search(r"\bDEBUG\s*=\s*True\b|app\.run\([^)]*debug\s*=\s*True", line):
            findings.append(
                ReviewFinding(
                    finding_id=make_finding_id(
                        repository_id=ctx.repository_id,
                        rule_id="SEC-CFG-002",
                        file_path=pf.file_path,
                        start_line=idx,
                        end_line=idx,
                        discriminator="debug_true",
                    ),
                    review_id=ctx.review_id,
                    repository_id=ctx.repository_id,
                    title="Hardcoded `debug=True` configuration flag",
                    description=(
                        "Debug mode exposes detailed tracebacks and reloaders if reached in a production deployment. "
                        "Confirm whether environment gating prevents production exposure."
                    ),
                    category=FindingCategory.INSECURE_CONFIG,
                    severity=FindingSeverity.MEDIUM,
                    confidence=FindingConfidence.LOW,
                    source_type=FindingSourceType.RULE_BASED,
                    status=FindingStatus.NEEDS_MANUAL_REVIEW,
                    file_path=pf.file_path,
                    start_line=idx,
                    end_line=idx,
                    evidence=snippet_for_lines(pf.lines, idx, idx),
                    recommendation="Read debug flags from environment configuration defaulting to `False`.",
                    rule_id="SEC-CFG-002",
                    language=pf.language,
                    cwe_id="CWE-489",
                    owasp_category="A05:2021 - Security Misconfiguration",
                    owasp_reference=OWASP_TOP10_2021_REF,
                )
            )
    return findings


def _detect_missing_auth_indicator(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Conservatively flag state-mutating route handlers lacking visible auth checks."""
    pf = ctx.parsed_file
    if pf.language.lower() != "python":
        return []

    findings: list[ReviewFinding] = []
    auth_markers = ("depends(", "auth", "permission", "role", "verify", "jwt", "session", "token", "current_user")
    sensitive_ops = (".delete(", "drop table", "delete from", "update ", "admin", "grant_role")

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type != "decorated_definition":
            continue
        full_text = node_text(node, pf.content_bytes)
        lowered = full_text.lower()
        is_mutating_route = any(
            dec in lowered for dec in (".post(", ".put(", ".patch(", ".delete(")
        )
        if not is_mutating_route:
            continue
        if not any(op in lowered for op in sensitive_ops):
            continue
        if any(marker in lowered for marker in auth_markers):
            continue

        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line + 1)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-AUTH-001",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title="State-mutating route handler lacks visible authorization guard",
                description=(
                    "A mutating HTTP endpoint performing sensitive state changes has no visible authentication or authorization "
                    "dependency inside the handler scope. Middleware or router-level dependencies may still protect it externally."
                ),
                category=FindingCategory.AUTH_AND_ACCESS,
                severity=FindingSeverity.HIGH,
                confidence=FindingConfidence.LOW,
                source_type=FindingSourceType.STATIC_ANALYSIS,
                status=FindingStatus.NEEDS_MANUAL_REVIEW,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation=(
                    "Verify that router-level middleware or an explicit dependency enforces authentication and object-level authorization."
                ),
                rule_id="SEC-AUTH-001",
                language=pf.language,
                cwe_id="CWE-862",
                owasp_category="A01:2021 - Broken Access Control",
                owasp_reference=OWASP_TOP10_2021_REF,
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def _detect_unsafe_c_cpp_functions(ctx: RuleDetectionContext) -> list[ReviewFinding]:
    """Detect unbounded C/C++ string/buffer functions (gets, strcpy, strcat, sprintf)."""
    pf = ctx.parsed_file
    if pf.language.lower() not in {"c", "cpp"}:
        return []
    unsafe_fns = {"gets", "strcpy", "strcat", "sprintf", "vsprintf"}
    findings: list[ReviewFinding] = []

    for node in iter_ast_nodes(pf.parsed_tree.tree.root_node):
        if node.type != "call_expression":
            continue
        callee = node_text(node.child_by_field_name("function"), pf.content_bytes).strip().split("::")[-1]
        if callee not in unsafe_fns:
            continue
        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        sym = enclosing_symbol_name(ctx.file_symbols, start_line)
        findings.append(
            ReviewFinding(
                finding_id=make_finding_id(
                    repository_id=ctx.repository_id,
                    rule_id="SEC-C-001",
                    file_path=pf.file_path,
                    start_line=start_line,
                    end_line=end_line,
                    discriminator=callee,
                ),
                review_id=ctx.review_id,
                repository_id=ctx.repository_id,
                title=f"Unbounded buffer function `{callee}` in C/C++",
                description=(
                    f"`{callee}` does not check destination buffer capacity, risking buffer overflow if input exceeds allocation."
                ),
                category=FindingCategory.INJECTION,
                severity=FindingSeverity.HIGH,
                confidence=FindingConfidence.HIGH if callee == "gets" else FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                status=FindingStatus.CONFIRMED_PATTERN if callee == "gets" else FindingStatus.LIKELY_ISSUE,
                file_path=pf.file_path,
                start_line=start_line,
                end_line=end_line,
                evidence=snippet_for_lines(pf.lines, start_line, end_line),
                recommendation="Replace with bounded alternatives (`fgets`, `snprintf`, `strncpy`, or `std::string`).",
                rule_id="SEC-C-001",
                language=pf.language,
                cwe_id="CWE-120",
                related_symbols=[sym] if sym else [],
            )
        )
    return findings


def register_security_rules(registry: RuleRegistry) -> None:
    """Register all Milestone 7 deterministic security analysis rules."""
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-INJ-001",
                name="Dynamic SQL Construction",
                description="Detects SQL execution calls passed interpolated, formatted, or concatenated SQL strings.",
                category=FindingCategory.INJECTION,
                supported_languages=["python", "javascript", "typescript", "java"],
                default_severity=FindingSeverity.HIGH,
                default_confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-89",
                owasp_category="A03:2021 - Injection",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Use parameterized SQL queries or ORM bind parameters.",
            ),
            detector=_detect_sql_injection,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-INJ-002",
                name="Unsafe OS Command / Shell Execution",
                description="Flags `shell=True`, `os.system`, `child_process.exec`, `Runtime.exec`, and `system`/`popen`.",
                category=FindingCategory.INJECTION,
                supported_languages=ALL_CODE_LANGUAGES,
                default_severity=FindingSeverity.HIGH,
                default_confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-78",
                owasp_category="A03:2021 - Injection",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Pass argv arrays without shell invocation and validate arguments.",
            ),
            detector=_detect_command_injection,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-INJ-003",
                name="Dynamic Code Evaluation & Unsafe Deserialization",
                description="Detects `eval`/`exec`/`new Function`, `pickle`, `marshal`, and non-SafeLoader `yaml.load`.",
                category=FindingCategory.INJECTION,
                supported_languages=["python", "javascript", "typescript"],
                default_severity=FindingSeverity.HIGH,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-95",
                owasp_category="A03:2021 - Injection",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Avoid `eval`/`exec` and unsafe deserializers; use JSON or `yaml.safe_load`.",
            ),
            detector=_detect_eval_and_deserialization,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-INJ-004",
                name="Dynamic File Path Access (Path Traversal Risk)",
                description="Flags dynamic path expressions in file/download APIs without nearby canonicalization checks.",
                category=FindingCategory.INJECTION,
                supported_languages=["python", "javascript", "typescript"],
                default_severity=FindingSeverity.MEDIUM,
                default_confidence=FindingConfidence.LOW,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-22",
                owasp_category="A01:2021 - Broken Access Control",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Canonicalize resolved paths and verify containment within an allowed root directory.",
            ),
            detector=_detect_path_traversal,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-SEC-001",
                name="Hardcoded Credentials & Exposed Secrets",
                description="Detects non-placeholder API tokens, private keys, DB credentials, and passwords with redaction.",
                category=FindingCategory.SECRETS,
                supported_languages=ALL_CODE_LANGUAGES,
                default_severity=FindingSeverity.CRITICAL,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-798",
                owasp_category="A07:2021 - Identification and Authentication Failures",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Rotate exposed secrets and load credentials from environment or vault storage.",
            ),
            detector=_detect_hardcoded_secrets,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-CRY-001",
                name="Weak Cryptographic Primitive",
                description="Detects MD5, SHA-1, DES, ARC4, or ECB mode usage where stronger algorithms are recommended.",
                category=FindingCategory.CRYPTOGRAPHY,
                supported_languages=["python", "javascript", "typescript", "java"],
                default_severity=FindingSeverity.MEDIUM,
                default_confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-327",
                owasp_category="A02:2021 - Cryptographic Failures",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Use SHA-256+, Argon2/bcrypt for secrets, and authenticated AEAD ciphers like AES-GCM.",
            ),
            detector=_detect_weak_cryptography,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-CFG-001",
                name="Disabled TLS Certificate Verification",
                description="Detects disabled SSL/TLS verification flags (`verify=False`, `rejectUnauthorized: false`).",
                category=FindingCategory.INSECURE_CONFIG,
                supported_languages=["python", "javascript", "typescript"],
                default_severity=FindingSeverity.HIGH,
                default_confidence=FindingConfidence.HIGH,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-295",
                owasp_category="A02:2021 - Cryptographic Failures",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Keep TLS verification enabled and supply valid CA bundles.",
            ),
            detector=_detect_disabled_tls,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-CFG-002",
                name="Permissive CORS or Hardcoded Debug Mode",
                description="Detects wildcard CORS with credentials or hardcoded `debug=True` requiring environment review.",
                category=FindingCategory.INSECURE_CONFIG,
                supported_languages=["python", "javascript", "typescript"],
                default_severity=FindingSeverity.MEDIUM,
                default_confidence=FindingConfidence.LOW,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-942",
                owasp_category="A05:2021 - Security Misconfiguration",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Restrict CORS allowlists and default debug flags to False.",
            ),
            detector=_detect_cors_or_debug_config,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-AUTH-001",
                name="Missing Authorization Guard Indicator",
                description="Conservatively flags mutating Python handlers touching sensitive state without visible auth dependencies.",
                category=FindingCategory.AUTH_AND_ACCESS,
                supported_languages=["python"],
                default_severity=FindingSeverity.HIGH,
                default_confidence=FindingConfidence.LOW,
                source_type=FindingSourceType.STATIC_ANALYSIS,
                cwe_id="CWE-862",
                owasp_category="A01:2021 - Broken Access Control",
                owasp_reference=OWASP_TOP10_2021_REF,
                remediation_guidance="Confirm router middleware or per-handler dependency authentication and authorization checks.",
            ),
            detector=_detect_missing_auth_indicator,
        )
    )
    registry.register(
        RuleDefinition(
            metadata=RuleDefinitionMetadata(
                rule_id="SEC-C-001",
                name="Unsafe Bounded-Buffer Function",
                description="Detects `gets`, `strcpy`, `strcat`, `sprintf`, and `vsprintf` in C/C++ source files.",
                category=FindingCategory.INJECTION,
                supported_languages=["c", "cpp"],
                default_severity=FindingSeverity.HIGH,
                default_confidence=FindingConfidence.MEDIUM,
                source_type=FindingSourceType.RULE_BASED,
                cwe_id="CWE-120",
                remediation_guidance="Replace with length-bounded `fgets`, `snprintf`, or `std::string`.",
            ),
            detector=_detect_unsafe_c_cpp_functions,
        )
    )


def build_default_rule_registry() -> RuleRegistry:
    """Create the default Milestone 7 RuleRegistry populated with quality & security rules."""
    registry = RuleRegistry()
    register_quality_rules(registry)
    register_security_rules(registry)
    return registry
