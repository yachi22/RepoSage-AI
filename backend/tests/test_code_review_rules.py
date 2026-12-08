"""Unit tests for Milestone 7 AST quality rules, security rules, secret redaction, and validator."""

from app.code_review.rule_registry import (
    ParsedReviewFile,
    RuleDetectionContext,
)
from app.code_review.security_rules import build_default_rule_registry
from app.code_review.validator import validate_and_prioritize_findings
from app.ingestion.code_parser import parse_source_bytes
from app.schemas.code_review import (
    FindingCategory,
    FindingConfidence,
    FindingSeverity,
    FindingSourceType,
    FindingStatus,
    ReviewFinding,
)


def _ctx(
    *,
    file_path: str,
    language: str,
    grammar_key: str,
    code: str,
    repo_id: str = "repo-rules-test",
    review_id: str = "rev-1",
) -> RuleDetectionContext:
    raw = code.encode("utf-8")
    tree = parse_source_bytes(
        raw, relative_path=file_path, language=language, grammar_key=grammar_key
    )
    pf = ParsedReviewFile(
        file_path=file_path,
        language=language,
        grammar_key=grammar_key,
        content_bytes=raw,
        source_text=code,
        lines=code.splitlines(),
        parsed_tree=tree,
    )
    return RuleDetectionContext(
        repository_id=repo_id,
        review_id=review_id,
        parsed_file=pf,
    )


def _run_rule(rule_id: str, ctx: RuleDetectionContext) -> list[ReviewFinding]:
    registry = build_default_rule_registry()
    rule = registry.get(rule_id)
    assert rule is not None
    return rule.detector(ctx)


def test_python_quality_rules_positive_and_negative() -> None:
    """Verify mutable defaults, empty/bare except, unused imports, unclosed open, unreachable, self-cmp."""
    bad_code = """import os
import json

def append_item(item, bucket=[]):
    if item == item:
        f = open("tmp.txt", "w")
        f.write(json.dumps(bucket))
    try:
        return bucket
        unreachable = 1
    except:
        pass
"""
    good_code = """import json

def append_item(item, other, bucket=None):
    target = [] if bucket is None else bucket
    if item == other:
        with open("tmp.txt", "w") as f:
            f.write(json.dumps(target))
    try:
        return target
    except OSError as exc:
        raise RuntimeError("io failed") from exc
"""
    bad_ctx = _ctx(file_path="app/bad.py", language="python", grammar_key="python", code=bad_code)
    good_ctx = _ctx(file_path="app/good.py", language="python", grammar_key="python", code=good_code)

    assert len(_run_rule("QUAL-PY-001", bad_ctx)) == 1
    assert len(_run_rule("QUAL-PY-001", good_ctx)) == 0

    assert len(_run_rule("QUAL-PY-002", bad_ctx)) == 1
    assert len(_run_rule("QUAL-PY-002", good_ctx)) == 0

    unused = _run_rule("QUAL-PY-003", bad_ctx)
    assert any("os" in f.title for f in unused)
    assert len(_run_rule("QUAL-PY-003", good_ctx)) == 0

    assert len(_run_rule("QUAL-PY-004", bad_ctx)) == 1
    assert len(_run_rule("QUAL-PY-004", good_ctx)) == 0

    assert len(_run_rule("QUAL-ALL-001", bad_ctx)) == 1
    assert len(_run_rule("QUAL-ALL-001", good_ctx)) == 0

    assert len(_run_rule("QUAL-ALL-003", bad_ctx)) == 1
    assert len(_run_rule("QUAL-ALL-003", good_ctx)) == 0


def test_language_specific_rules_js_c_and_malformed_source() -> None:
    """Verify JS empty catch, C unsafe strcpy vs safe snprintf, high complexity, and syntax error resilience."""
    js_bad = "function handle(x) { try { return x; } catch (err) {} }\n"
    js_good = "function handle(x) { try { return x; } catch (err) { console.error(err); } }\n"
    assert len(_run_rule("QUAL-JS-001", _ctx(file_path="a.js", language="javascript", grammar_key="javascript", code=js_bad))) == 1
    assert len(_run_rule("QUAL-JS-001", _ctx(file_path="b.js", language="javascript", grammar_key="javascript", code=js_good))) == 0

    c_bad = "void copy_name(char *dst, const char *src) { strcpy(dst, src); }\n"
    c_good = "void copy_name(char *dst, size_t n, const char *src) { snprintf(dst, n, \"%s\", src); }\n"
    assert len(_run_rule("SEC-C-001", _ctx(file_path="a.c", language="c", grammar_key="c", code=c_bad))) == 1
    assert len(_run_rule("SEC-C-001", _ctx(file_path="b.c", language="c", grammar_key="c", code=c_good))) == 0

    # High cyclomatic complexity
    branches = "\n".join(f"    if x == {i}:\n        res += {i}" for i in range(13))
    complex_py = f"def many_branches(x):\n    res = 0\n{branches}\n    return res\n"
    assert len(_run_rule("QUAL-ALL-002", _ctx(file_path="c.py", language="python", grammar_key="python", code=complex_py))) == 1

    # Malformed syntax must not crash rule registry execution
    broken_py = "def broken(:\n    eval(user_input)\n"
    broken_ctx = _ctx(file_path="broken.py", language="python", grammar_key="python", code=broken_py)
    registry = build_default_rule_registry()
    findings = registry.run_on_file(broken_ctx, registry.select_rules())
    assert isinstance(findings, list)


def test_security_rules_positive_negative_and_secret_redaction() -> None:
    """Verify SQLi, CMDi, eval/deserialization, path traversal, TLS, weak crypto, auth, and redacted secrets."""
    fake_aws = "AKIA" + "1234567890ABCDEF"
    fake_ghp = "ghp_" + "AbCdEf1234567890GhIjKlMnOpQr"
    secret_pw = "S3cur3Pr0dPassw0rd!9"

    vuln_py = f'''
import hashlib
import pickle
import requests
import subprocess
import yaml

AWS_KEY = "{fake_aws}"
GH_TOKEN = "{fake_ghp}"
DB_PASSWORD = "{secret_pw}"
PLACEHOLDER_KEY = "your_api_key_here"
TEST_TOKEN = "test-key"

def run_query(cursor, user_id):
    cursor.execute(f"SELECT * FROM users WHERE id = {{user_id}}")
    subprocess.run(f"echo {{user_id}}", shell=True)
    eval(user_id)
    pickle.loads(user_id)
    yaml.load(user_id)
    with open(f"/var/data/{{user_id}}") as fh:
        pass
    digest = hashlib.md5(user_id.encode()).hexdigest()
    requests.get("https://example.com", verify=False)
    return digest

@router.delete("/admin/users/{{uid}}")
def remove_user(uid: str, db=None):
    return db.delete(uid)

DEBUG = True
'''
    safe_py = '''
import hashlib
import os
import requests
import subprocess
import yaml

API_KEY = os.environ.get("API_KEY", "")

def run_safe(cursor, user_id):
    cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    subprocess.run(["echo", user_id], shell=False, check=True)
    yaml.safe_load(user_id)
    safe_path = os.path.realpath(user_id)
    if os.path.commonpath(["/var/data", safe_path]) == "/var/data":
        with open(safe_path) as fh:
            _ = fh
    digest = hashlib.sha256(user_id.encode()).hexdigest()
    requests.get("https://example.com", verify=True)
    return digest

@router.delete("/admin/users/{uid}")
def remove_user_safe(uid: str, current_user=Depends(require_admin)):
    return db.delete(uid)
'''
    vuln_ctx = _ctx(file_path="app/vuln.py", language="python", grammar_key="python", code=vuln_py)
    safe_ctx = _ctx(file_path="app/safe.py", language="python", grammar_key="python", code=safe_py)

    assert len(_run_rule("SEC-INJ-001", vuln_ctx)) == 1
    assert len(_run_rule("SEC-INJ-001", safe_ctx)) == 0

    assert len(_run_rule("SEC-INJ-002", vuln_ctx)) == 1
    assert len(_run_rule("SEC-INJ-002", safe_ctx)) == 0

    assert len(_run_rule("SEC-INJ-003", vuln_ctx)) == 3  # eval, pickle.loads, yaml.load
    assert len(_run_rule("SEC-INJ-003", safe_ctx)) == 0

    assert len(_run_rule("SEC-INJ-004", vuln_ctx)) == 1
    assert len(_run_rule("SEC-INJ-004", safe_ctx)) == 0

    secrets = _run_rule("SEC-SEC-001", vuln_ctx)
    assert len(secrets) == 3  # AWS, GitHub, DB_PASSWORD (placeholders ignored!)
    for s in secrets:
        combined = f"{s.title} {s.description} {s.evidence}"
        assert fake_aws not in combined
        assert fake_ghp not in combined
        assert secret_pw not in combined
        assert "REDACTED" in combined
    assert len(_run_rule("SEC-SEC-001", safe_ctx)) == 0

    assert len(_run_rule("SEC-CRY-001", vuln_ctx)) == 1
    assert len(_run_rule("SEC-CRY-001", safe_ctx)) == 0

    assert len(_run_rule("SEC-CFG-001", vuln_ctx)) == 1
    assert len(_run_rule("SEC-CFG-001", safe_ctx)) == 0

    assert len(_run_rule("SEC-CFG-002", vuln_ctx)) == 1
    assert len(_run_rule("SEC-CFG-002", safe_ctx)) == 0

    auth_findings = _run_rule("SEC-AUTH-001", vuln_ctx)
    assert len(auth_findings) == 1
    assert auth_findings[0].confidence == FindingConfidence.LOW
    assert auth_findings[0].status == FindingStatus.NEEDS_MANUAL_REVIEW
    assert len(_run_rule("SEC-AUTH-001", safe_ctx)) == 0


def test_finding_validation_deduplication_and_confidence_separation() -> None:
    """Verify invalid location rejection, LLM-vs-rule deduplication, and severity/confidence separation."""
    registry = build_default_rule_registry()
    pf_ctx = _ctx(
        file_path="app/auth.py",
        language="python",
        grammar_key="python",
        code="def check(x):\n    eval(x)\n    return x\n",
    )
    det_finding = _run_rule("SEC-INJ-003", pf_ctx)[0]

    # Duplicate overlapping LLM finding + hallucinated path + out-of-range lines + wrong repo + low-conf critical
    candidates = [
        det_finding,
        ReviewFinding(
            finding_id="llm-dup",
            review_id="rev-1",
            repository_id="repo-rules-test",
            title="LLM duplicate eval warning",
            description="Dynamic eval execution",
            category=FindingCategory.INJECTION,
            severity=FindingSeverity.HIGH,
            confidence=FindingConfidence.MEDIUM,
            source_type=FindingSourceType.LLM_ASSISTED,
            status=FindingStatus.NEEDS_MANUAL_REVIEW,
            file_path="app/auth.py",
            start_line=2,
            end_line=2,
            evidence="2: eval(x)",
            recommendation="Remove eval",
            rule_id="LLM-REVIEW-001",
            language="python",
        ),
        ReviewFinding(
            finding_id="llm-low-crit",
            review_id="rev-1",
            repository_id="repo-rules-test",
            title="Uncertain potential bug",
            description="Possible issue",
            category=FindingCategory.VALIDATION,
            severity=FindingSeverity.CRITICAL,
            confidence=FindingConfidence.LOW,
            source_type=FindingSourceType.LLM_ASSISTED,
            status=FindingStatus.CONFIRMED_PATTERN,  # Must be downgraded!
            file_path="app/auth.py",
            start_line=1,
            end_line=1,
            evidence="1: def check(x):",
            recommendation="Validate x",
            rule_id="LLM-REVIEW-001",
            language="python",
        ),
        ReviewFinding(
            finding_id="bad-file",
            review_id="rev-1",
            repository_id="repo-rules-test",
            title="Fake path",
            description="Bad",
            category=FindingCategory.INJECTION,
            severity=FindingSeverity.HIGH,
            confidence=FindingConfidence.HIGH,
            source_type=FindingSourceType.LLM_ASSISTED,
            file_path="/etc/passwd",
            start_line=1,
            end_line=1,
            evidence="fake",
            recommendation="none",
            rule_id="LLM-REVIEW-001",
            language="python",
        ),
        ReviewFinding(
            finding_id="bad-lines",
            review_id="rev-1",
            repository_id="repo-rules-test",
            title="Out of range lines",
            description="Bad",
            category=FindingCategory.INJECTION,
            severity=FindingSeverity.HIGH,
            confidence=FindingConfidence.HIGH,
            source_type=FindingSourceType.LLM_ASSISTED,
            file_path="app/auth.py",
            start_line=1,
            end_line=999,
            evidence="bad",
            recommendation="none",
            rule_id="LLM-REVIEW-001",
            language="python",
        ),
        ReviewFinding(
            finding_id="other-repo",
            review_id="rev-1",
            repository_id="other-repo",
            title="Cross repo",
            description="Bad",
            category=FindingCategory.INJECTION,
            severity=FindingSeverity.HIGH,
            confidence=FindingConfidence.HIGH,
            source_type=FindingSourceType.RULE_BASED,
            file_path="app/auth.py",
            start_line=2,
            end_line=2,
            evidence="eval(x)",
            recommendation="none",
            rule_id="SEC-INJ-003",
            language="python",
        ),
    ]

    validated, rejected = validate_and_prioritize_findings(
        repository_id="repo-rules-test",
        raw_findings=candidates,
        parsed_files={"app/auth.py": pf_ctx.parsed_file},
        rule_registry=registry,
    )
    assert rejected == 3
    ids = {f.finding_id for f in validated}
    assert det_finding.finding_id in ids
    assert "llm-dup" not in ids  # deterministic finding won over overlapping LLM finding!
    low_crit = next(f for f in validated if f.finding_id == "llm-low-crit")
    assert low_crit.status == FindingStatus.HYPOTHESIS
    # Rule-based HIGH/HIGH (38+30+10=78) ranks ahead of LOW-conf CRITICAL LLM (50+6+3=59)
    assert validated[0].finding_id == det_finding.finding_id
