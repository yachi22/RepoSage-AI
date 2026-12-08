"""Integration tests for repository ingestion, job polling, and inventory API endpoints."""

import asyncio
from pathlib import Path
import shutil
import subprocess

from fastapi import status
from httpx import AsyncClient
import pytest

from app.core.exceptions import AppError


def _create_sample_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=repo_dir, check=True, capture_output=True)

    (repo_dir / "src").mkdir()
    (repo_dir / "src" / "app.py").write_text(
        "class Engine:\n"
        "    def start(self) -> int:\n"
        "        return 1\n",
        encoding="utf-8",
    )
    (repo_dir / "src" / "broken.py").write_text(
        "def bad(:\n    pass\n",
        encoding="utf-8",
    )
    (repo_dir / "README.md").write_text("# Sample Repo\n", encoding="utf-8")
    (repo_dir / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Add sample files"], cwd=repo_dir, check=True, capture_output=True)


async def _poll_until_finished(
    client: AsyncClient,
    job_id: str,
    *,
    timeout_seconds: float = 5.0,
) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        response = await client.get(f"/api/v1/repositories/jobs/{job_id}")
        assert response.status_code == status.HTTP_200_OK
        payload = response.json()
        if payload["status"] in {"completed", "failed"}:
            return payload
        await asyncio.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout_seconds}s")


async def test_full_ingestion_pipeline_and_inventory_retrieval(
    async_client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST ingest -> poll job -> GET inventory should return full structured metadata and chunks."""
    upstream = tmp_path / "sample_repo"
    _create_sample_git_repo(upstream)

    def fake_run_git(
        args: list[str], *, timeout_seconds: int, env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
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

    ingest_resp = await async_client.post(
        "/api/v1/repositories/ingest",
        json={"repository_url": "https://github.com/psf/requests.git"},
    )
    assert ingest_resp.status_code == status.HTTP_202_ACCEPTED
    ingest_data = ingest_resp.json()
    assert ingest_data["status"] == "pending"
    assert ingest_data["repository_url"] == "https://github.com/psf/requests"
    job_id = ingest_data["job_id"]

    job_payload = await _poll_until_finished(async_client, job_id)
    assert job_payload["status"] == "completed"
    assert job_payload["error_details"] is None
    assert job_payload["summary"]["owner"] == "psf"
    assert job_payload["summary"]["repository_name"] == "requests"
    assert job_payload["summary"]["supported_source_files"] == 2
    assert job_payload["summary"]["unsupported_files"] == 1
    assert job_payload["summary"]["skipped_files"] == 1
    assert job_payload["summary"]["parsing_errors_count"] >= 1

    repository_id = job_payload["repository_id"]
    assert repository_id is not None

    inv_resp = await async_client.get(f"/api/v1/repositories/{repository_id}")
    assert inv_resp.status_code == status.HTTP_200_OK
    inv = inv_resp.json()

    assert inv["metadata"]["repository_id"] == repository_id
    assert inv["metadata"]["owner"] == "psf"
    assert inv["metadata"]["repository_name"] == "requests"
    assert inv["metadata"]["default_branch"] == "main"
    assert inv["metadata"]["commit_sha"] is not None
    assert inv["metadata"]["ingestion_status"] == "completed"
    assert inv["metadata"]["language_distribution"] == {"python": 2}

    files_by_path = {f["relative_path"]: f for f in inv["files"]}
    assert files_by_path["src/app.py"]["parsing_status"] == "parsed"
    assert files_by_path["src/broken.py"]["parsing_status"] == "syntax_error"
    assert files_by_path["README.md"]["classification"] == "unsupported"
    assert files_by_path["icon.png"]["skip_reason"] == "binary_file"

    chunks_by_name = {c["symbol_name"]: c for c in inv["chunks"]}
    assert chunks_by_name["Engine"]["symbol_type"] == "class"
    assert chunks_by_name["Engine"]["start_line"] == 1
    assert chunks_by_name["Engine"]["end_line"] == 3
    assert chunks_by_name["start"]["symbol_type"] == "method"
    assert chunks_by_name["start"]["parent_symbol"] == "Engine"
    assert len(inv["parsing_errors"]) >= 1


async def test_ingest_rejects_invalid_repository_url(async_client: AsyncClient) -> None:
    """POST ingest should reject non-HTTPS or non-GitHub URLs with HTTP 422."""
    response = await async_client.post(
        "/api/v1/repositories/ingest",
        json={"repository_url": "http://evil.example.com/owner/repo;rm -rf /"},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    payload = response.json()
    assert payload["error_code"] == "invalid_repository_url"


async def test_unknown_job_and_unknown_repository_return_404(
    async_client: AsyncClient,
) -> None:
    """Unknown job_id and repository_id lookups should return structured 404 responses."""
    job_resp = await async_client.get("/api/v1/repositories/jobs/missing-job-id")
    assert job_resp.status_code == status.HTTP_404_NOT_FOUND
    assert job_resp.json()["error_code"] == "job_not_found"

    repo_resp = await async_client.get("/api/v1/repositories/missing-repo-id")
    assert repo_resp.status_code == status.HTTP_404_NOT_FOUND
    assert repo_resp.json()["error_code"] == "repository_not_found"


async def test_failed_ingestion_sets_failed_status_and_error_details(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clone failures should transition job to failed with safe error_details."""
    async def failing_clone(*args, **kwargs):
        raise AppError(
            message="Failed to clone repository. Verify that the repository exists and is public.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="clone_failed",
        )

    monkeypatch.setattr("app.ingestion.ingestion_service.clone_repository", failing_clone)

    ingest_resp = await async_client.post(
        "/api/v1/repositories/ingest",
        json={"repository_url": "https://github.com/psf/nonexistent-repo-12345"},
    )
    assert ingest_resp.status_code == status.HTTP_202_ACCEPTED
    job_id = ingest_resp.json()["job_id"]

    job_payload = await _poll_until_finished(async_client, job_id)
    assert job_payload["status"] == "failed"
    assert "Failed to clone repository" in job_payload["error_details"]
    assert job_payload["summary"] is None
