"""Tests for repository filesystem scanning, classification, and safety guards."""

from pathlib import Path

import pytest

from app.core.exceptions import AppError
from app.ingestion.file_scanner import scan_repository
from app.schemas.ingestion import FileClassification, ParsingStatus


def test_scanner_classifies_supported_unsupported_ignored_binary_and_oversized(
    tmp_path: Path,
) -> None:
    """Scanner should classify source files, unsupported text, binaries, hidden, and oversized files."""
    # Supported sources
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
    (tmp_path / "src" / "app.js").write_text("function run() {}\n", encoding="utf-8")
    (tmp_path / "src" / "index.ts").write_text("export function add(a: number, b: number) { return a + b; }\n", encoding="utf-8")
    (tmp_path / "src" / "Component.tsx").write_text("export const View = () => <div />;\n", encoding="utf-8")

    # Unsupported text file
    (tmp_path / "README.md").write_text("# Demo\nLine 2\n", encoding="utf-8")

    # Binary files (by extension and by NUL content)
    (tmp_path / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "raw.dat").write_bytes(b"hello\x00world")

    # Generated file
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")

    # Hidden file
    (tmp_path / ".secret.py").write_text("SECRET = 'x'\n", encoding="utf-8")

    # Oversized file (> 1 KB)
    (tmp_path / "huge.py").write_text("x = 1\n" * 400, encoding="utf-8")

    # Ignored directories
    for ignored in ("node_modules", ".git", "__pycache__", ".venv", "dist"):
        ignored_dir = tmp_path / ignored
        ignored_dir.mkdir()
        (ignored_dir / "ignored.py").write_text("def skip(): pass\n", encoding="utf-8")

    result = scan_repository(tmp_path, max_file_size_kb=1)

    by_path = {item.relative_path: item for item in result.files}

    assert by_path["src/main.py"].classification == FileClassification.SUPPORTED
    assert by_path["src/main.py"].language == "python"
    assert by_path["src/app.js"].language == "javascript"
    assert by_path["src/index.ts"].language == "typescript"
    assert by_path["src/Component.tsx"].language == "typescript"

    assert by_path["README.md"].classification == FileClassification.UNSUPPORTED
    assert by_path["README.md"].parsing_status == ParsingStatus.NOT_APPLICABLE
    assert by_path["README.md"].line_count == 2

    assert by_path["logo.png"].classification == FileClassification.SKIPPED
    assert by_path["logo.png"].skip_reason == "binary_file"

    assert by_path["raw.dat"].classification == FileClassification.SKIPPED
    assert by_path["raw.dat"].skip_reason == "binary_file"

    assert by_path["package-lock.json"].classification == FileClassification.SKIPPED
    assert by_path["package-lock.json"].skip_reason == "generated_file"

    assert by_path[".secret.py"].classification == FileClassification.SKIPPED
    assert by_path[".secret.py"].skip_reason == "hidden_file"

    assert by_path["huge.py"].classification == FileClassification.SKIPPED
    assert by_path["huge.py"].skip_reason == "file_too_large"

    # Ignored directories must not be descended into
    assert all("node_modules" not in path for path in by_path)
    assert all("__pycache__" not in path for path in by_path)
    assert all(".git" not in path for path in by_path)

    assert result.supported_source_files == 4
    assert result.unsupported_files == 1
    assert result.skipped_files == 5
    assert result.language_distribution == {
        "javascript": 1,
        "python": 1,
        "typescript": 2,
    }


def test_scanner_skips_symlinks_and_path_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scanner must skip symlinks or paths resolving outside repository root."""
    outside_file = tmp_path / "outside.py"
    outside_file.write_text("print('outside')\n", encoding="utf-8")

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    safe_file = repo_dir / "safe.py"
    safe_file.write_text("def safe(): return 1\n", encoding="utf-8")
    escaped_file = repo_dir / "escape.py"
    escaped_file.write_text("def bad(): return 2\n", encoding="utf-8")

    original_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self.name == "escape.py":
            return True
        return original_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    result = scan_repository(repo_dir)
    by_path = {item.relative_path: item for item in result.files}

    assert by_path["safe.py"].classification == FileClassification.SUPPORTED
    assert by_path["escape.py"].classification == FileClassification.SKIPPED
    assert by_path["escape.py"].skip_reason == "symlink_or_path_traversal"
    assert len(result.source_files) == 1


def test_scanner_enforces_max_file_count(tmp_path: Path) -> None:
    """Scanner should fail cleanly when repository exceeds max_file_count."""
    for idx in range(4):
        (tmp_path / f"f{idx}.py").write_text("x = 1\n", encoding="utf-8")

    with pytest.raises(AppError) as exc_info:
        scan_repository(tmp_path, max_file_count=2)

    assert exc_info.value.error_code == "max_file_count_exceeded"
    assert exc_info.value.status_code == 413
