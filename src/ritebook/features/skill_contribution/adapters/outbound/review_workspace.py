"""Protect and allocate isolated contribution checkouts and branches."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ritebook.features.skill_contribution.adapters.outbound.review_git_commands import git_output, run_git
from ritebook.features.skill_contribution.application.errors import ContributionGitError, UnsafeContributionPathError
from ritebook.features.skill_installation.application.dtos import target_comparison_parts

if TYPE_CHECKING:
    from ritebook.features.skill_contribution.application.dtos import ContributionLockfileEntry

try:
    import fcntl
except ImportError:  # pragma: no cover - mutating Git-backed workflows require POSIX locks.
    fcntl = None  # type: ignore[assignment]

REVIEW_MARKER_NAME = "ritebook-contribution-workspace"


def prepare_review_root(
    provided: str | None, entry: ContributionLockfileEntry, installed_targets: tuple[str, ...], repository: Path
) -> Path:
    """Create the source namespace only after excluding installed and source trees."""
    try:
        root = Path(provided or "~/.cache/ritebook/contributions").expanduser().absolute()
    except RuntimeError as err:
        msg = "cannot resolve the review home directory; supply an explicit --contribution-root path"
        raise UnsafeContributionPathError(msg) from err
    root /= hashlib.sha256(entry.source.encode()).hexdigest()[:16]
    for candidate in (*root.parents, root):
        if candidate.is_symlink() or (candidate.exists() and not candidate.is_dir()):
            msg = "contribution workspace path contains a symlink or non-directory"
            raise UnsafeContributionPathError(msg)
    root = root.resolve(strict=False)
    destination = target_comparison_parts(str(root))
    for target in installed_targets:
        protected = target_comparison_parts(target)
        if destination[: len(protected)] == protected or protected[: len(destination)] == destination:
            raise _protected_workspace()
    effective_source = git_output(
        repository, "remote", "get-url", "origin", failure="could not verify the review source"
    ).removesuffix(b"\n")
    local_source = _local_source(effective_source)
    for parent in (root, *root.parents):
        if (
            parent.name.casefold() == ".git"
            or parent == local_source
            or (parent / "SKILL.md").is_file()
            or _is_managed_clone_namespace(parent)
            or _is_source_repository(parent, entry.source_revision, effective_source)
        ):
            raise _protected_workspace()
    root.mkdir(parents=True, exist_ok=True)
    return root


def create_review_branch(checkout: Path, slug: str, timestamp: str) -> str:
    """Reserve a branch name across checkouts while Git creates the actual ref."""
    if fcntl is None:
        msg = "review branch allocation needs filesystem locking; use a supported POSIX platform"
        raise ContributionGitError(msg)

    root = checkout.parent
    try:
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # One namespace lock protects the read-then-create sequence. Locking
            # the directory needs no durable reservation or stale lock cleanup.
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            occupied = _review_branches(root)
            name_max = os.fpathconf(descriptor, "PC_NAME_MAX")
            branch = _branch_name(slug, f"-{timestamp}", name_max)
            if branch in occupied:
                suffix = f"-{timestamp}-{checkout.name.removeprefix('review-')}"
                branch = _branch_name(slug, suffix, name_max)
                attempt = 1
                while branch in occupied:
                    attempt += 1
                    branch = _branch_name(slug, f"{suffix}-{attempt}", name_max)
            git_output(checkout, "switch", "-c", branch, failure="could not create the local review branch")
        finally:
            os.close(descriptor)
    except OSError as err:
        msg = "could not allocate a local review branch; inspect the contribution root before retrying"
        raise ContributionGitError(msg) from err
    return branch


def _branch_name(slug: str, suffix: str, name_max: int) -> str:
    # Git's files ref backend appends .lock in the same directory. The slug
    # and suffix are ASCII, so their character counts equal filename bytes.
    if name_max > 0:
        slug_limit = name_max - len(suffix) - len(".lock")
        if slug_limit < 1:
            msg = "contribution storage cannot represent a review branch name; choose a different contribution root"
            raise ContributionGitError(msg)
        slug = slug[:slug_limit]
    return f"ritebook/{slug}{suffix}"


def _review_branches(root: Path) -> set[str]:
    branches: set[str] = set()
    for review in root.iterdir():
        git_directory = review / ".git"
        marker = git_directory / REVIEW_MARKER_NAME
        if (
            not review.name.startswith("review-")
            or review.is_symlink()
            or git_directory.is_symlink()
            or marker.is_symlink()
            or not marker.is_file()
        ):
            continue
        refs = git_output(
            review,
            "for-each-ref",
            "--format=%(refname:strip=2)",
            "refs/heads/ritebook/",
            failure="could not inspect an earlier review's branches; inspect the contribution root before retrying",
        )
        branches.update(refs.decode(errors="replace").splitlines())
    return branches


def _is_managed_clone_namespace(path: Path) -> bool:
    return (
        path.name == "git"
        and path.parent.parent.name == "registries"
        and re.fullmatch("[0-9a-f]{64}", path.parent.name) is not None
    )


def _local_source(locator: bytes) -> Path | None:
    # Git's auth/transport configuration can route the portable source to a
    # repository on this machine. Protect that repository even when its own
    # remotes point elsewhere.
    value = os.fsdecode(locator)
    if value.startswith(("file:///", "file://localhost/")):
        return Path.from_uri(value).resolve(strict=False)
    path = Path(value)
    return path.resolve(strict=False) if path.is_absolute() else None


def _is_source_repository(path: Path, revision: str, effective_source: bytes) -> bool:
    if (path / "HEAD").is_file() and (path / "objects").is_dir():
        return True  # A bare Git repository is entirely repository metadata.
    if not (path / ".git").exists():
        return False
    if (path / ".git" / REVIEW_MARKER_NAME).is_file():
        return True
    remotes = git_output(
        path, "remote", "-v", failure="could not verify the repository containing the requested review root"
    )
    if any(line.partition(b"\t")[2].removesuffix(b" (fetch)") == effective_source for line in remotes.splitlines()):
        return True
    # A directly served source repository may have no remote. Read its Git
    # object database without examining or refreshing the worktree index.
    return not remotes and run_git(path, "cat-file", "-e", revision).returncode == 0


def _protected_workspace() -> UnsafeContributionPathError:
    return UnsafeContributionPathError(
        "choose a contribution root outside installed skill trees, source repositories, and managed Git state"
    )
