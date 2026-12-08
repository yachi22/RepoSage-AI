"""Safe, bounded shallow Git repository cloning with automatic cleanup."""

import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from typing import Callable

from fastapi import status

from app.core.exceptions import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(slots=True)
class ClonedRepository:
    """Handle to a temporary shallow-cloned Git repository."""

    repo_dir: Path
    temp_root: Path
    default_branch: str | None
    commit_sha: str | None
    _cleanup_fn: Callable[[], None]

    def cleanup(self) -> None:
        """Delete the temporary workspace safely."""
        self._cleanup_fn()


def _handle_remove_readonly(func: Callable[[str], None], path: str, exc: BaseException) -> None:
    """Clear read-only bits on Windows .git pack files during rmtree cleanup."""
    if isinstance(exc, PermissionError):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
            return
        except OSError:
            pass
    raise exc


def safe_rmtree(path: Path) -> None:
    """Remove a directory tree cleanly across Windows and POSIX."""
    if path.exists():
        shutil.rmtree(path, onexc=_handle_remove_readonly)


def _directory_size_bytes(directory: Path) -> int:
    """Compute total disk size of files under a directory without following symlinks."""
    total = 0
    for root, dirs, files in os.walk(directory, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
        for filename in files:
            file_path = Path(root) / filename
            if file_path.is_symlink():
                continue
            try:
                total += file_path.lstat().st_size
            except OSError:
                continue
    return total


def _build_hardened_git_env() -> dict[str, str]:
    """Build subprocess environment preventing interactive Git prompts or user configs."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = ""
    env["GCM_INTERACTIVE"] = "never"
    return env


def _run_git_command(
    args: list[str],
    *,
    timeout_seconds: int,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Execute a git subprocess safely without a shell."""
    return subprocess.run(
        args,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        shell=False,
        env=env,
    )


def _clone_sync(
    clone_url: str,
    *,
    timeout_seconds: int,
    max_repo_size_mb: int,
    temp_dir: str | None,
    allow_local_source: bool,
) -> ClonedRepository:
    """Perform bounded shallow Git clone synchronously (executed in a worker thread)."""
    if not allow_local_source and not clone_url.startswith("https://github.com/"):
        raise AppError(
            message="Only public HTTPS GitHub clone URLs are allowed.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="invalid_repository_url",
        )

    base_temp = Path(temp_dir).resolve() if temp_dir else None
    if base_temp is not None:
        base_temp.mkdir(parents=True, exist_ok=True)

    temp_root = Path(
        tempfile.mkdtemp(
            prefix="reposage_",
            dir=str(base_temp) if base_temp is not None else None,
        )
    )
    empty_hooks_dir = temp_root / "empty_hooks"
    repo_dir = temp_root / "repo"

    def _cleanup() -> None:
        safe_rmtree(temp_root)

    try:
        empty_hooks_dir.mkdir(parents=True, exist_ok=True)
        env = _build_hardened_git_env()

        clone_args = [
            "git",
            "-c",
            f"core.hooksPath={empty_hooks_dir}",
            "-c",
            "submodule.recurse=false",
            "-c",
            "core.symlinks=false",
            "clone",
            "--depth",
            "1",
            "--no-recurse-submodules",
            "--single-branch",
            "--",
            clone_url,
            str(repo_dir),
        ]

        try:
            result = _run_git_command(
                clone_args,
                timeout_seconds=timeout_seconds,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            logger.warning("Git clone timed out after %ss", timeout_seconds)
            raise AppError(
                message=f"Repository clone timed out after {timeout_seconds} seconds.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                error_code="clone_timeout",
            ) from exc
        except FileNotFoundError as exc:
            logger.error("Git executable was not found on PATH")
            raise AppError(
                message="Git binary is not available on the server.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="git_unavailable",
            ) from exc

        if result.returncode != 0:
            logger.warning("Git clone failed with exit code %s", result.returncode)
            raise AppError(
                message="Failed to clone repository. Verify that the repository exists and is public.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="clone_failed",
            )

        max_bytes = max_repo_size_mb * 1024 * 1024
        cloned_size = _directory_size_bytes(repo_dir)
        if cloned_size > max_bytes:
            logger.warning(
                "Cloned repository size (%d bytes) exceeded limit (%d bytes)",
                cloned_size,
                max_bytes,
            )
            raise AppError(
                message=f"Repository exceeds maximum allowed size of {max_repo_size_mb} MB.",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                error_code="repository_too_large",
            )

        branch_res = _run_git_command(
            ["git", "-C", str(repo_dir), "rev-parse", "--abbrev-ref", "HEAD"],
            timeout_seconds=10,
            env=env,
        )
        default_branch = (
            branch_res.stdout.strip()
            if branch_res.returncode == 0 and branch_res.stdout.strip() not in {"", "HEAD"}
            else None
        )

        sha_res = _run_git_command(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            timeout_seconds=10,
            env=env,
        )
        commit_sha = sha_res.stdout.strip() if sha_res.returncode == 0 and sha_res.stdout.strip() else None

        return ClonedRepository(
            repo_dir=repo_dir,
            temp_root=temp_root,
            default_branch=default_branch,
            commit_sha=commit_sha,
            _cleanup_fn=_cleanup,
        )
    except Exception:
        _cleanup()
        raise


async def clone_repository(
    clone_url: str,
    *,
    timeout_seconds: int = 60,
    max_repo_size_mb: int = 100,
    temp_dir: str | None = None,
    allow_local_source: bool = False,
) -> ClonedRepository:
    """Asynchronously shallow-clone a repository in a worker thread."""
    return await asyncio.to_thread(
        _clone_sync,
        clone_url,
        timeout_seconds=timeout_seconds,
        max_repo_size_mb=max_repo_size_mb,
        temp_dir=temp_dir,
        allow_local_source=allow_local_source,
    )
