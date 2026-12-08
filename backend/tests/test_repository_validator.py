"""Tests for GitHub repository URL validation and sanitization."""

import pytest

from app.core.exceptions import AppError
from app.ingestion.repository_validator import validate_github_repository_url


@pytest.mark.parametrize(
    ("raw_url", "expected_owner", "expected_name", "expected_url"),
    [
        ("https://github.com/psf/requests", "psf", "requests", "https://github.com/psf/requests"),
        ("https://github.com/psf/requests/", "psf", "requests", "https://github.com/psf/requests"),
        ("https://github.com/psf/requests.git", "psf", "requests", "https://github.com/psf/requests"),
        ("  https://GITHUB.COM/tiangolo/fastapi  ", "tiangolo", "fastapi", "https://github.com/tiangolo/fastapi"),
        ("https://github.com/org-1/repo_2.py", "org-1", "repo_2.py", "https://github.com/org-1/repo_2.py"),
    ],
)
def test_valid_github_urls_are_accepted_and_normalized(
    raw_url: str,
    expected_owner: str,
    expected_name: str,
    expected_url: str,
) -> None:
    """Valid public HTTPS GitHub URLs should parse and normalize cleanly."""
    result = validate_github_repository_url(raw_url)
    assert result.owner == expected_owner
    assert result.name == expected_name
    assert result.normalized_url == expected_url
    assert result.clone_url == f"{expected_url}.git"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "not-a-url",
        "/local/path/to/repo",
        "C:\\Users\\dev\\repo",
        "file:///etc/passwd",
        "http://github.com/psf/requests",
        "git://github.com/psf/requests.git",
        "ssh://git@github.com/psf/requests.git",
        "git@github.com:psf/requests.git",
        "https://gitlab.com/psf/requests",
        "https://evil-github.com/psf/requests",
        "https://github.com.evil.example/psf/requests",
        "https://user:pass@github.com/psf/requests",
        "https://github.com:8443/psf/requests",
        "https://github.com/psf",
        "https://github.com/psf/requests/tree/main",
        "https://github.com/psf/requests?tab=readme",
        "https://github.com/psf/requests#readme",
        "https://github.com/psf/..hidden",
        "https://github.com/psf/.git",
        "https://github.com/psf/requests;rm -rf /",
        "https://github.com/psf/requests&&whoami",
        "https://github.com/psf/$(whoami)",
        "https://github.com/psf/`id`",
        "https://github.com/psf/requests|cat",
        "https://github.com/-badowner/repo",
    ],
)
def test_invalid_or_malicious_urls_are_rejected(bad_url: str) -> None:
    """Invalid domains, protocols, paths, and shell metacharacters must be rejected."""
    with pytest.raises(AppError) as exc_info:
        validate_github_repository_url(bad_url)

    assert exc_info.value.error_code == "invalid_repository_url"
    assert exc_info.value.status_code == 422
