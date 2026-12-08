"""Safe, bounded repository filesystem scanner with binary, ignore, and traversal guards."""

from dataclasses import dataclass
import os
from pathlib import Path

from fastapi import status

from app.core.exceptions import AppError
from app.ingestion.language_detector import detect_language
from app.schemas.ingestion import FileClassification, FileMetadata, ParsingStatus

IGNORED_DIRECTORIES: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "dist",
        "build",
        "out",
        "target",
        ".next",
        ".nuxt",
        ".svelte-kit",
        "coverage",
        "htmlcov",
        ".idea",
        ".vscode",
        "vendor",
        ".gradle",
        ".terraform",
    }
)

GENERATED_FILENAMES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "pipfile.lock",
        "uv.lock",
        "cargo.lock",
        "composer.lock",
        "gemfile.lock",
    }
)

GENERATED_SUFFIXES: tuple[str, ...] = (
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".chunk.js",
    ".map",
)

BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".tiff",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".obj",
        ".o",
        ".a",
        ".lib",
        ".pyc",
        ".pyo",
        ".pyd",
        ".class",
        ".jar",
        ".war",
        ".ear",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".mp3",
        ".mp4",
        ".wav",
        ".avi",
        ".mov",
        ".mkv",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".wasm",
    }
)


@dataclass(slots=True)
class ScannedSourceFile:
    """In-memory representation of a bounded, supported UTF-8 source file."""

    relative_path: str
    size_bytes: int
    language: str
    grammar_key: str
    content_bytes: bytes
    line_count: int


@dataclass(slots=True)
class ScanResult:
    """Structured outcome of scanning a cloned repository directory."""

    files: list[FileMetadata]
    source_files: list[ScannedSourceFile]
    total_scanned_files: int
    supported_source_files: int
    unsupported_files: int
    skipped_files: int
    language_distribution: dict[str, int]


def _is_generated_file(filename: str) -> bool:
    lowered = filename.lower()
    if lowered in GENERATED_FILENAMES:
        return True
    return lowered.endswith(GENERATED_SUFFIXES)


def _is_binary_bytes(sample: bytes) -> bool:
    if b"\x00" in sample:
        return True
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _count_lines(text: str) -> int:
    if not text:
        return 0
    return len(text.splitlines())


def _is_within_root(candidate: Path, resolved_root: Path) -> bool:
    try:
        resolved = candidate.resolve()
    except OSError:
        return False
    return resolved.is_relative_to(resolved_root)


def scan_repository(
    repo_root: Path,
    *,
    max_file_count: int = 5000,
    max_file_size_kb: int = 512,
    max_repo_size_mb: int = 100,
) -> ScanResult:
    """Walk a repository directory safely and classify all encountered files."""
    resolved_root = repo_root.resolve()
    max_file_bytes = max_file_size_kb * 1024
    max_total_bytes = max_repo_size_mb * 1024 * 1024

    files: list[FileMetadata] = []
    source_files: list[ScannedSourceFile] = []
    language_distribution: dict[str, int] = {}

    supported_count = 0
    unsupported_count = 0
    skipped_count = 0
    cumulative_bytes = 0

    for current_dir, dirnames, filenames in os.walk(
        resolved_root, topdown=True, followlinks=False
    ):
        current_path = Path(current_dir)
        safe_dirs: list[str] = []

        for dirname in sorted(dirnames):
            dir_path = current_path / dirname
            if dirname in IGNORED_DIRECTORIES or dirname.startswith("."):
                continue
            if dir_path.is_symlink() or not _is_within_root(dir_path, resolved_root):
                continue
            safe_dirs.append(dirname)

        dirnames[:] = safe_dirs

        for filename in sorted(filenames):
            file_path = current_path / filename
            try:
                rel_path = file_path.relative_to(resolved_root).as_posix()
            except ValueError:
                continue

            if len(files) >= max_file_count:
                raise AppError(
                    message=f"Repository exceeds maximum scanned file limit of {max_file_count} files.",
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    error_code="max_file_count_exceeded",
                )

            # Guard against symlinks and path traversal escapes before reading
            if file_path.is_symlink() or not _is_within_root(file_path, resolved_root):
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=0,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="symlink_or_path_traversal",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            try:
                file_stat = file_path.lstat()
            except OSError:
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=0,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="unreadable_file",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            size_bytes = file_stat.st_size
            cumulative_bytes += size_bytes
            if cumulative_bytes > max_total_bytes:
                raise AppError(
                    message=f"Repository exceeds maximum scanned size of {max_repo_size_mb} MB.",
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    error_code="repository_too_large",
                )

            if filename.startswith("."):
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=size_bytes,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="hidden_file",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            if _is_generated_file(filename):
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=size_bytes,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="generated_file",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            if file_path.suffix.lower() in BINARY_EXTENSIONS:
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=size_bytes,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="binary_file",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            if size_bytes > max_file_bytes:
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=size_bytes,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="file_too_large",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            try:
                with file_path.open("rb") as handle:
                    content_bytes = handle.read(max_file_bytes + 1)
            except OSError:
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=size_bytes,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="unreadable_file",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            if len(content_bytes) > max_file_bytes:
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=size_bytes,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="file_too_large",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            if _is_binary_bytes(content_bytes):
                skipped_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=size_bytes,
                        language=None,
                        classification=FileClassification.SKIPPED,
                        skip_reason="binary_file",
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                    )
                )
                continue

            decoded_text = content_bytes.decode("utf-8")
            line_count = _count_lines(decoded_text)
            lang_spec = detect_language(rel_path)

            if lang_spec is None:
                unsupported_count += 1
                files.append(
                    FileMetadata(
                        relative_path=rel_path,
                        size_bytes=size_bytes,
                        language=None,
                        classification=FileClassification.UNSUPPORTED,
                        skip_reason=None,
                        parsing_status=ParsingStatus.NOT_APPLICABLE,
                        line_count=line_count,
                    )
                )
                continue

            supported_count += 1
            language_distribution[lang_spec.language] = (
                language_distribution.get(lang_spec.language, 0) + 1
            )
            files.append(
                FileMetadata(
                    relative_path=rel_path,
                    size_bytes=size_bytes,
                    language=lang_spec.language,
                    classification=FileClassification.SUPPORTED,
                    skip_reason=None,
                    parsing_status=ParsingStatus.PARSED,
                    line_count=line_count,
                )
            )
            source_files.append(
                ScannedSourceFile(
                    relative_path=rel_path,
                    size_bytes=size_bytes,
                    language=lang_spec.language,
                    grammar_key=lang_spec.grammar_key,
                    content_bytes=content_bytes,
                    line_count=line_count,
                )
            )

    return ScanResult(
        files=files,
        source_files=source_files,
        total_scanned_files=len(files),
        supported_source_files=supported_count,
        unsupported_files=unsupported_count,
        skipped_files=skipped_count,
        language_distribution=dict(sorted(language_distribution.items())),
    )
