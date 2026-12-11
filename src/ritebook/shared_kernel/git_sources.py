"""Pure validation and display rules for persisted Git source locators."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from ritebook.shared_kernel.text_safety import require_portable_text

if TYPE_CHECKING:
    from urllib.parse import SplitResult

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
                and _has_valid_url_authority(parsed)
                and not (parsed.query or parsed.fragment)
            ):
                return
        elif (
            not source.lower().startswith("file:/") and source[1:3] not in {":/", ":\\"} and is_scp_like_git_url(source)
        ):
            return
    msg = "Declared index source must be a Git URL, not a local path or executable Git transport."
    raise ValueError(msg)


def is_scp_like_git_url(source: str) -> bool:
    """Check the supported scp-like SSH locator syntax without portable path rules."""
    return bool(_REMOTE_GIT_LOCATOR.fullmatch(source))


def _has_valid_url_authority(parsed: SplitResult) -> bool:
    hostname = parsed.hostname
    if not hostname or any(character.isspace() for character in hostname):
        return False
    try:
        # urlsplit validates port syntax and range only when the property is read.
        _ = parsed.port
    except ValueError:
        return False
    return True


def require_safe_persisted_source(source: str, source_type: str) -> None:
    """Reject secret-bearing source forms before persistence or use."""
    if source_type != GIT_URL_SOURCE_TYPE or "://" not in source:
        return
    try:
        parsed = urlsplit(source)
    except ValueError:
        msg = "Git URL has invalid syntax."
        raise ValueError(msg) from None
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(UNSAFE_GIT_SOURCE_MESSAGE)


def safe_source_display(source: str, source_type: str) -> str:
    """Return a credential-free source identifier for terminal output."""
    if source_type != GIT_URL_SOURCE_TYPE or "://" not in source:
        return source
    try:
        parsed = urlsplit(source)
    except ValueError:
        return "redacted-source"
    if "@" not in parsed.netloc and not parsed.query and not parsed.fragment:
        return source
    authority = parsed.netloc.rsplit("@", maxsplit=1)[-1]
    return urlunsplit((parsed.scheme, authority or "redacted-source", parsed.path, "", ""))
