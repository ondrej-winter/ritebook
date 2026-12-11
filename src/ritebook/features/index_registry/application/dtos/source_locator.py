"""Validate Git URL locators that can be stored in a registry binding."""

from urllib.parse import urlsplit

from ritebook.shared_kernel.git_sources import is_scp_like_git_url, require_safe_persisted_source
from ritebook.shared_kernel.text_safety import require_portable_text


def require_registered_git_url(source: str) -> None:
    """Accept standard Git URLs, file URLs, and scp-like SSH locators.

    Standalone registration can use an absolute file URL and need not be
    portable across checkouts. Local clone paths use their own source type.
    """
    require_portable_text(source, field_name="Index source")
    require_safe_persisted_source(source, "git_url")
    if source and source == source.strip() and not source.startswith("-"):
        if source.partition(":")[2].startswith("//"):
            if _valid_standard_url(source):
                return
        elif not source.lower().startswith("file:/") and is_scp_like_git_url(source):
            return
    msg = "index source must be a Git URL or an existing local clone path"
    raise ValueError(msg)


def _valid_standard_url(source: str) -> bool:
    try:
        url = urlsplit(source)
        _ = url.port
    except ValueError:
        return False
    valid_authority = bool(url.hostname) and not any(character.isspace() for character in url.netloc)
    if url.scheme == "file":
        return (not url.netloc or valid_authority) and url.path.startswith("/")
    return bool(url.scheme) and url.scheme != "ext" and valid_authority
