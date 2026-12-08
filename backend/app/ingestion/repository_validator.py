"""Strict validation and normalization for public GitHub repository URLs."""

from dataclasses import dataclass
import re
from urllib.parse import urlparse

from fastapi import status

from app.core.exceptions import AppError

_FORBIDDEN_CHARS_RE = re.compile(r"[\s;&|$`\\<>(){}\[\]'\"\x00-\x1f\x7f]")
_GITHUB_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


@dataclass(frozen=True, slots=True)
class ValidatedRepository:
    """Validated and canonicalized GitHub repository coordinates."""

    owner: str
    name: str
    normalized_url: str
    clone_url: str


def _raise_invalid_url(reason: str) -> None:
    raise AppError(
        message=reason,
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        error_code="invalid_repository_url",
    )


def validate_github_repository_url(raw_url: str) -> ValidatedRepository:
    """Validate that a URL points strictly to a public HTTPS GitHub repository.

    Rejects arbitrary domains, local paths, non-HTTPS schemes, query/fragment
    components, embedded credentials, traversal segments, and shell metacharacters.
    """
    if not isinstance(raw_url, str):
        _raise_invalid_url("Repository URL must be a string.")

    candidate = raw_url.strip()
    if not candidate:
        _raise_invalid_url("Repository URL must not be empty.")

    if len(candidate) > 512:
        _raise_invalid_url("Repository URL exceeds maximum allowed length.")

    if _FORBIDDEN_CHARS_RE.search(candidate):
        _raise_invalid_url("Repository URL contains disallowed whitespace or control/shell characters.")

    parsed = urlparse(candidate)

    if parsed.scheme.lower() != "https":
        _raise_invalid_url("Only public HTTPS GitHub repository URLs are supported.")

    if parsed.username or parsed.password or parsed.port is not None:
        _raise_invalid_url("Repository URL must not include credentials or custom ports.")

    if parsed.hostname is None or parsed.hostname.lower() != "github.com":
        _raise_invalid_url("Only github.com repository URLs are supported.")

    if parsed.params or parsed.query or parsed.fragment:
        _raise_invalid_url("Repository URL must not contain query parameters or fragments.")

    raw_path = parsed.path.strip("/")
    if not raw_path:
        _raise_invalid_url("Repository URL must include both owner and repository name.")

    segments = raw_path.split("/")
    if len(segments) != 2:
        _raise_invalid_url(
            "Repository URL must point directly to a repository (https://github.com/<owner>/<repo>)."
        )

    owner, repo = segments
    if repo.endswith(".git"):
        repo = repo[:-4]

    if not owner or not repo:
        _raise_invalid_url("Repository owner and name must be non-empty.")

    if repo in {".", ".."} or ".." in repo:
        _raise_invalid_url("Repository name contains invalid path traversal sequences.")

    if not _GITHUB_OWNER_RE.match(owner):
        _raise_invalid_url("Repository owner format is invalid for GitHub.")

    if not _GITHUB_REPO_RE.match(repo):
        _raise_invalid_url("Repository name contains unsupported characters.")

    normalized_url = f"https://github.com/{owner}/{repo}"
    clone_url = f"{normalized_url}.git"
    return ValidatedRepository(
        owner=owner,
        name=repo,
        normalized_url=normalized_url,
        clone_url=clone_url,
    )
