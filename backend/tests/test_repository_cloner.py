"""Tests for safe shallow Git cloning, argument hardening, size limits, and cleanup."""

from pathlib import Path
import shutil
import subprocess

import pytest

from app.core.exceptions import AppError
from app.ingestion.repository_cloner import clone_repository


def _create_local_git_repo(repo_path: Path) -> None:
    repo_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_path, check=True, capture_output=True)
    (repo_path / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo_path, check=True, capture_output=True)


async def test_clone_rejects_non_github_urls_by_default() -> None:
    """clone_repository must reject non-GitHub URLs when local override is off."""
    with pytest.raises(AppError) as exc_info:
        await clone_repository("file:///tmp/repo")

    assert exc_info.value.error_code == "invalid_repository_url"


async def test_clone_hardens_git_arguments_extracts_metadata_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cloner should pass hardened git flags, extract branch/SHA, and clean up temp dir."""
    upstream = tmp_path / "upstream"
    _create_local_git_repo(upstream)

    captured_calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run_git(
        args: list[str], *, timeout_seconds: int, env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        captured_calls.append((args, env))
        if "clone" in args:
            target_dir = Path(args[-1])
            shutil.copytree(upstream, target_dir)
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")
        return subprocess.run(
            args,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
            env=env,
        )

    monkeypatch.setattr("app.ingestion.repository_cloner._run_git_command", fake_run_git)

    temp_base = tmp_path / "work"
    cloned = await clone_repository(
        "https://github.com/psf/requests.git",
        timeout_seconds=30,
        max_repo_size_mb=10,
        temp_dir=str(temp_base),
    )

    try:
        clone_args, clone_env = captured_calls[0]
        assert clone_args[0] == "git"
        assert "--depth" in clone_args and "1" in clone_args
        assert "--no-recurse-submodules" in clone_args
        assert "--single-branch" in clone_args
        assert "submodule.recurse=false" in clone_args
        assert "core.symlinks=false" in clone_args
        assert any(arg.startswith("core.hooksPath=") for arg in clone_args)
        assert "--" in clone_args
        assert clone_env["GIT_TERMINAL_PROMPT"] == "0"
        assert clone_env["GIT_ASKPASS"] == ""

        assert (cloned.repo_dir / "app.py").exists()
        assert cloned.default_branch == "main"
        assert cloned.commit_sha is not None
        assert len(cloned.commit_sha) == 40
        temp_root = cloned.temp_root
        assert temp_root.exists()
    finally:
        cloned.cleanup()

    assert not temp_root.exists()


async def test_clone_enforces_max_repo_size_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cloned repositories exceeding max_repo_size_mb should fail and clean up temp dir."""
    temp_base = tmp_path / "work"

    def fake_run_git(
        args: list[str], *, timeout_seconds: int, env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        target_dir = Path(args[-1])
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "large.bin").write_bytes(b"a" * (2 * 1024 * 1024))
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("app.ingestion.repository_cloner._run_git_command", fake_run_git)

    with pytest.raises(AppError) as exc_info:
        await clone_repository(
            "https://github.com/psf/requests.git",
            max_repo_size_mb=1,
            temp_dir=str(temp_base),
        )

    assert exc_info.value.error_code == "repository_too_large"
    assert exc_info.value.status_code == 413
    assert list(temp_base.iterdir()) == []


async def test_clone_timeout_does_not_leak_server_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clone timeout should return a clean AppError without exposing temporary directories."""
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="git", timeout=5)

    monkeypatch.setattr("app.ingestion.repository_cloner._run_git_command", fake_run)

    with pytest.raises(AppError) as exc_info:
        await clone_repository(
            "https://github.com/psf/requests.git",
            timeout_seconds=5,
            temp_dir=str(tmp_path),
        )

    assert exc_info.value.error_code == "clone_timeout"
    assert exc_info.value.status_code == 504
    assert str(tmp_path) not in exc_info.value.message
