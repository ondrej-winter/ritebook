"""Pure validation and display rules for persisted Git source locators."""

from __future__ import annotations

import re
from urllib.parse import SplitResult, urlsplit, urlunsplit

from ritebook.shared_kernel.text_safety import require_portable_text

GIT_URL_SOURCE_TYPE = "git_url"
UNSAFE_GIT_SOURCE_MESSAGE = "Git URL must not include credentials; use SSH configuration or a credential helper"
_REMOTE_GIT_LOCATOR = re.compile(r"(?:[\w.-]+@)?(?:[\w.-]+|\[[0-9a-fA-F:]+\]):[^:\s].*\Z", re.ASCII)


def require_portable_git_url(source: str) -> None:
    """Reject paths and executable Git transports from project declarations."""
    require_portable_text(source, field_name="Declared index source")
    require_safe_persisted_source(source, GIT_URL_SOURCE_TYPE)
    if source and source == source.strip() and not source.startswith("-"):
        if "://" in source:
            parsed = urlsplit(source)
            if (
                parsed.scheme in {"https", "http", "ssh", "git"}
                and parsed.hostname
                and not (parsed.query or parsed.fragment)
            ):
                return
            if (
                parsed.scheme == "file"
                and parsed.path.startswith("/")
                and parsed.netloc in {"", "localhost"}
                and not (parsed.query or parsed.fragment)
            ):
                return
        elif source[1:3] not in {":/", ":\\"} and _REMOTE_GIT_LOCATOR.fullmatch(source):
            return
    msg = "Declared index source must be a Git URL, not a local path or executable Git transport."
    raise ValueError(msg)


def require_safe_persisted_source(source: str, source_type: str) -> None:
    """Reject secret-bearing source forms before persistence or use."""
    if source_type != GIT_URL_SOURCE_TYPE or "://" not in source:
        return
    parsed = urlsplit(source)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(UNSAFE_GIT_SOURCE_MESSAGE)


def safe_source_display(source: str, source_type: str) -> str:
    """Return a credential-free source identifier for terminal output."""
    if source_type != GIT_URL_SOURCE_TYPE or "://" not in source:
        return source
    parsed = urlsplit(source)
    if parsed.username is None and parsed.password is None:
        return source
    hostname = parsed.hostname or "redacted-source"
    if parsed.port is not None:
        hostname = f"{hostname}:{parsed.port}"
    return urlunsplit(
        SplitResult(
            parsed.scheme,
            hostname,
            parsed.path,
            parsed.query,
            parsed.fragment,
        ),
    )
