"""Safe secret detection and redaction helpers ensuring raw secrets are never exposed."""

import re

_PLACEHOLDER_MARKERS = frozenset(
    {
        "example",
        "sample",
        "placeholder",
        "changeme",
        "change_me",
        "your_api_key",
        "your-api-key",
        "your_token",
        "your-token",
        "your_password",
        "your-password",
        "your_secret",
        "dummy",
        "fake",
        "mock",
        "test",
        "testing",
        "localhost",
        "127.0.0.1",
        "none",
        "null",
        "undefined",
        "empty",
        "redacted",
        "<redacted>",
        "secret_here",
        "insert_key_here",
    }
)

_HIGH_CONFIDENCE_TOKEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "Private Key Material",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ),
    ("AWS Access Key ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub Personal Access Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GitHub Fine-Grained Token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("Groq API Key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b")),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("Generic Bearer/API Key Prefix", re.compile(r"\bsk-[A-Za-z0-9\-_]{20,}\b")),
]

_ASSIGNMENT_SECRET_RE = re.compile(
    r"""(?i)\b(?P<name>[a-z0-9_]*(?:api_key|apikey|secret_key|client_secret|access_token|auth_token|private_key|password|passwd|pwd|db_pass|jwt_secret)[a-z0-9_]*)\b\s*[:=]\s*(?P<quote>['"])(?P<val>[^'"]{6,})(?P=quote)"""
)

_DB_URI_CRED_RE = re.compile(
    r"""(?i)\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://(?P<user>[^:\s/'"]+):(?P<pass>[^@\s/'"]+)@(?P<host>[^\s/'"]+)"""
)


def is_placeholder_value(value: str) -> bool:
    """Return True when a candidate secret string is clearly a placeholder or template."""
    cleaned = value.strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if lowered in _PLACEHOLDER_MARKERS:
        return True
    if any(marker in lowered for marker in ("your_", "your-", "example", "changeme", "placeholder", "xxxx", "<", ">", "${", "{{")):
        return True
    if lowered.startswith(("test-", "test_", "fake-", "fake_", "dummy-", "mock-")):
        return True
    # Repeated single char like "aaaaaaaa" or "********"
    if len(set(cleaned)) <= 2:
        return True
    return False


def redact_secret(value: str) -> str:
    """Mask a secret value so full sensitive material is never stored or logged."""
    cleaned = value.strip()
    if len(cleaned) <= 6:
        return "[REDACTED_SECRET]"
    return f"{cleaned[:3]}***[REDACTED]***{cleaned[-2:]}"


def redact_line_secrets(line: str) -> str:
    """Redact any detected tokens, credential assignments, or DB URI passwords in a line."""
    redacted = line
    for _label, pattern in _HIGH_CONFIDENCE_TOKEN_PATTERNS:
        redacted = pattern.sub(lambda m: redact_secret(m.group(0)), redacted)

    def _mask_assign(match: re.Match[str]) -> str:
        val = match.group("val")
        if is_placeholder_value(val):
            return match.group(0)
        return f"{match.group('name')}={match.group('quote')}[REDACTED_SECRET]{match.group('quote')}"

    redacted = _ASSIGNMENT_SECRET_RE.sub(_mask_assign, redacted)
    redacted = _DB_URI_CRED_RE.sub(
        lambda m: f"://{m.group('user')}:[REDACTED_SECRET]@{m.group('host')}",
        redacted,
    )
    return redacted


def detect_secrets_in_line(line: str) -> list[tuple[str, str]]:
    """Return list of (kind_label, redacted_preview) for potential secrets on a line."""
    findings: list[tuple[str, str]] = []
    stripped = line.strip()
    if not stripped or stripped.startswith(("#", "//", "*", "/*")):
        return findings

    for label, pattern in _HIGH_CONFIDENCE_TOKEN_PATTERNS:
        match = pattern.search(line)
        if match and not is_placeholder_value(match.group(0)):
            findings.append((label, redact_secret(match.group(0))))
            return findings

    assign_match = _ASSIGNMENT_SECRET_RE.search(line)
    if assign_match:
        val = assign_match.group("val")
        if not is_placeholder_value(val):
            findings.append(
                (f"Hardcoded {assign_match.group('name')}", redact_secret(val))
            )
            return findings

    db_match = _DB_URI_CRED_RE.search(line)
    if db_match and not is_placeholder_value(db_match.group("pass")):
        findings.append(
            ("Database Connection URI Password", redact_secret(db_match.group("pass")))
        )

    return findings
