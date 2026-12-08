"""Structured JSON/text logging configuration with contextvars correlation and secret redaction."""

from contextvars import ContextVar, Token
from datetime import datetime, timezone
import json
import logging
import re
import sys

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
_job_id_var: ContextVar[str | None] = ContextVar("job_id", default=None)
_repository_id_var: ContextVar[str | None] = ContextVar("repository_id", default=None)

_SECRET_LOG_RE = re.compile(
    r"(?i)(?:bearer\s+[A-Za-z0-9._\-]{12,}|(?:gsk_|ghp_|github_pat_|AKIA|AIza|sk-)[A-Za-z0-9_\-]{10,})"
)


def scrub_log_secrets(message: str) -> str:
    """Mask accidental secret tokens or Bearer credentials before writing log lines."""
    return _SECRET_LOG_RE.sub("[REDACTED_TOKEN]", message)


def set_log_context(
    *,
    request_id: str | None = None,
    job_id: str | None = None,
    repository_id: str | None = None,
) -> tuple[Token, Token, Token]:
    """Bind request/job/repository correlation IDs to current async task context."""
    return (
        _request_id_var.set(request_id if request_id is not None else _request_id_var.get()),
        _job_id_var.set(job_id if job_id is not None else _job_id_var.get()),
        _repository_id_var.set(
            repository_id if repository_id is not None else _repository_id_var.get()
        ),
    )


def reset_log_context(tokens: tuple[Token, Token, Token]) -> None:
    """Restore previous correlation IDs cleanly."""
    t_req, t_job, t_repo = tokens
    _request_id_var.reset(t_req)
    _job_id_var.reset(t_job)
    _repository_id_var.reset(t_repo)


class ContextScrubFilter(logging.Filter):
    """Inject correlation IDs and scrub secret-like tokens from LogRecord messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id_var.get()
        record.job_id = _job_id_var.get()
        record.repository_id = _repository_id_var.get()
        if isinstance(record.msg, str) and not record.args:
            record.msg = scrub_log_secrets(record.msg)
        return True


class JSONLogFormatter(logging.Formatter):
    """Emit structured single-line JSON log events for production log aggregators."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_log_secrets(record.getMessage()),
        }
        req_id = getattr(record, "request_id", None)
        job_id = getattr(record, "job_id", None)
        repo_id = getattr(record, "repository_id", None)
        if req_id:
            payload["request_id"] = req_id
        if job_id:
            payload["job_id"] = job_id
        if repo_id:
            payload["repository_id"] = repo_id
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=True)


def configure_logging(log_level: str = "INFO", log_format: str = "text") -> None:
    """Configure root logging with either readable text or structured JSON formatting."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(ContextScrubFilter())

    if log_format.lower() == "json":
        handler.setFormatter(JSONLogFormatter())
    else:
        handler.setFormatter(logging.Formatter(fmt=LOG_FORMAT, datefmt=DATE_FORMAT))

    logging.basicConfig(
        level=level,
        handlers=[handler],
        force=True,
    )


def get_logger(name: str) -> logging.Logger:
    """Return a named logger instance."""
    return logging.getLogger(name)
