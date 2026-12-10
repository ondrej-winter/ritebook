"""Pure validation for canonical Git branch references."""

from __future__ import annotations

from ritebook.shared_kernel.text_safety import require_portable_text

_CANONICAL_BRANCH_PREFIX = "refs/heads/"


def require_canonical_git_branch(value: str, *, field_name: str) -> str:
    """Return a canonical full branch ref or raise ``ValueError``."""
    if not value.startswith(_CANONICAL_BRANCH_PREFIX):
        msg = f"{field_name} must be a canonical Git branch under refs/heads/."
        raise ValueError(msg)
    branch = value.removeprefix(_CANONICAL_BRANCH_PREFIX)
    require_portable_text(branch, field_name=field_name)
    invalid_characters = frozenset(" ~^:?*[\\")
    if (
        not branch
        or branch.startswith("/")
        or branch.endswith(("/", "."))
        or "//" in branch
        or ".." in branch
        or "@{" in branch
        or any(character in invalid_characters for character in branch)
        or any(part.startswith(".") or part.endswith(".lock") for part in branch.split("/"))
    ):
        msg = f"{field_name} must be a canonical Git branch under refs/heads/."
        raise ValueError(msg)
    return value
