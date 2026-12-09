"""Inspect verified Git content and create independent local review artifacts."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import TYPE_CHECKING

from ritebook.adapters.outbound.git.tracked_tree import GitTrackedTreeError, export_tracked_tree
from ritebook.features.skill_contribution.application.dtos import (
    ContributionSkillReference,
    ContributionWorkspace,
    LandedSkill,
    PreparedContribution,
    ReviewedSelection,
    ReviewSkill,
)
from ritebook.features.skill_contribution.application.errors import (
    ContributionGitError,
    MissingInstalledSkillTargetError,
    UnsafeContributionPathError,
)
from ritebook.features.skill_installation.application.errors import SkillInstallationError
from ritebook.features.skill_linter.application.dtos import ValidateSkillFileCommand
from ritebook.shared_kernel import SchemaV1CatalogError, parse_schema_v1_catalog_bytes

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from ritebook.features.skill_contribution.application.dtos import ContributionLockfileEntry
    from ritebook.features.skill_linter.application.ports import ValidateSkillFilePort
    from ritebook.shared_kernel import SchemaV1Catalog, SchemaV1Skill

_REVIEW_REF = "refs/remotes/origin/ritebook-review-target"
_INDEX_NAME = "ritebook-index.json"
_MARKER_NAME = "ritebook-contribution-workspace"
_SHA256_OBJECT_ID_LENGTH = 64


@dataclass(frozen=True)
class _UpstreamTip:
    revision: str
    catalog: SchemaV1Catalog
    index_digest: str


class GitReviewAdapter:
    """Prepare proposals from the locked commit and compare exact tracked content."""

    def __init__(
        self,
        *,
        digest_tree: Callable[[Path], str],
        snapshot_tree: Callable[[Path, Path], str],
        validator: ValidateSkillFilePort,
        clock: Callable[[], datetime],
    ) -> None:
        """Bind installation tree identity, the single-file API, and a UTC clock."""
        self._digest_tree = digest_tree
        self._snapshot_tree = snapshot_tree
        self._validator = validator
        self._clock = clock

    @contextmanager
    def inspect(self, entries: tuple[ContributionLockfileEntry, ...]) -> Generator[ReviewedSelection]:
        """Verify and classify all selected trees using one fetched branch snapshot."""
        first = entries[0]
        try:
            with TemporaryDirectory(prefix="ritebook-contribution-source-") as directory:
                root = Path(directory).resolve(strict=True)
                repository = root / "repository"
                repository.mkdir()
                tip = _fetch_source(repository, first)
                locked_catalog, _ = _catalog_at(repository, first.source_revision, expected_digest=first.index_digest)
                try:
                    upstream_catalog, upstream_digest = _catalog_at(repository, tip)
                    upstream = _UpstreamTip(tip, upstream_catalog, upstream_digest)
                except ContributionGitError:
                    # The verified baseline still permits a proposal. An unusable
                    # current catalog is never evidence that an edit already landed.
                    upstream = None
                unchanged, landed, needs_review = [], [], []
                for position, entry in enumerate(entries):
                    try:
                        local_path = root / f"installed-{position}"
                        local_path.mkdir()
                        local_digest = self._inspect_entry(repository, root, local_path, entry, locked_catalog)
                    except (GitTrackedTreeError, SkillInstallationError, OSError) as err:
                        msg = f"could not safely verify the installed tree and locked baseline for {entry.requirement}"
                        raise UnsafeContributionPathError(msg) from err
                    if local_digest == entry.installed_tree_digest:
                        unchanged.append(entry.requirement)
                        continue
                    match = self._landed_match(repository, entry, local_digest, upstream)
                    if match is None:
                        needs_review.append(ReviewSkill(entry, str(local_path)))
                    else:
                        landed.append(match)
                yield ReviewedSelection(tuple(unchanged), tuple(landed), tuple(needs_review), str(repository))
        except OSError as err:
            msg = "could not prepare isolated contribution inspection"
            raise ContributionGitError(msg) from err

    def _inspect_entry(
        self,
        repository: Path,
        scratch: Path,
        local_path: Path,
        entry: ContributionLockfileEntry,
        locked_catalog: SchemaV1Catalog,
    ) -> str:
        skill = _catalog_skill(locked_catalog, entry)
        if skill is None or _repository_paths(locked_catalog, skill) != (entry.skill_path, entry.skill_file):
            msg = f"locked catalog entry does not match the recorded paths for {entry.requirement}; reinstall the skill"
            raise ContributionGitError(msg)
        with TemporaryDirectory(dir=scratch) as locked_directory:
            tree = Path(locked_directory)
            export_tracked_tree(repository, entry.source_revision, tree, tree_path=entry.skill_path)
            if self._digest_tree(tree) != entry.installed_tree_digest:
                msg = (
                    f"locked skill tree does not match the recorded baseline for {entry.requirement}; "
                    "reinstall the skill"
                )
                raise ContributionGitError(msg)
        installed = Path(entry.target)
        if not (installed / "SKILL.md").is_file():
            msg = f"installed skill target for {entry.requirement} is missing SKILL.md"
            raise MissingInstalledSkillTargetError(msg)
        digest = self._snapshot_tree(installed, local_path)
        if any(local_path.rglob(".git")):
            msg = f"installed skill tree for {entry.requirement} contains Git metadata"
            raise UnsafeContributionPathError(msg)
        return digest

    def _landed_match(
        self,
        repository: Path,
        entry: ContributionLockfileEntry,
        local_digest: str,
        upstream: _UpstreamTip | None,
    ) -> LandedSkill | None:
        if upstream is None:
            return None
        skill = _catalog_skill(upstream.catalog, entry)
        if skill is None:
            return None
        skill_path, skill_file = _repository_paths(upstream.catalog, skill)
        try:
            with TemporaryDirectory(dir=repository.parent) as directory:
                tree = Path(directory)
                export_tracked_tree(repository, upstream.revision, tree, tree_path=skill_path)
                if self._digest_tree(tree) != local_digest:
                    return None
                result = self._validator.execute(
                    ValidateSkillFileCommand(skill_file=str(tree / "SKILL.md"), expected_name=skill.name)
                )
                if result.validated_skill is None or result.validated_skill.description != skill.description:
                    return None
        except (GitTrackedTreeError, SkillInstallationError, OSError):
            return None
        return LandedSkill(entry, upstream.revision, upstream.index_digest, skill_path, skill_file, local_digest)

    def prepare(
        self,
        repository: str,
        skills: tuple[ReviewSkill, ...],
        contribution_root: str | None,
    ) -> ContributionWorkspace:
        """Create a fresh checkout from the locked commit and apply only review edits."""
        entry = skills[0].entry
        source = Path(repository)
        try:
            _git(
                source,
                "merge-base",
                "--is-ancestor",
                entry.source_revision,
                _REVIEW_REF,
                failure="locked revision is not an ancestor of the recorded branch; restore history or reinstall",
            )
            root = _review_root(contribution_root, entry.source)
            checkout = Path(mkdtemp(prefix="review-", dir=root))
            shutil.copytree(source / ".git", checkout / ".git")
            (checkout / ".git" / _MARKER_NAME).write_text("managed by Ritebook\n", encoding="utf-8")
            _git(
                checkout,
                "checkout",
                "--detach",
                entry.source_revision,
                failure="could not check out the locked revision",
            )
            for skill in skills:
                _apply_snapshot(checkout, skill)
            tip = _git_text(checkout, "rev-parse", _REVIEW_REF, failure="could not read recorded review target")
        except OSError as err:
            msg = "could not prepare review checkout; inspect the contribution root before retrying"
            raise ContributionGitError(msg) from err
        return ContributionWorkspace(
            str(checkout), entry.skill_path, tip, entry.source_revision, has_usable_origin=True
        )

    def commit(self, workspace: ContributionWorkspace, skills: tuple[ReviewSkill, ...]) -> PreparedContribution:
        """Create a normal scoped review commit and return manual push guidance."""
        checkout = Path(workspace.checkout_path)
        for key in ("user.name", "user.email"):
            _git_text(checkout, "config", "--get", key, failure="set Git user.name and user.email before retrying")
        entry = skills[0].entry
        timestamp = self._clock().astimezone(UTC).strftime("%Y%m%d%H%M%S")
        slug = re.sub(r"[^A-Za-z0-9-]+", "-", entry.skill_path).strip("-")[:80] if len(skills) == 1 else "skills"
        branch = f"ritebook/{slug}-{timestamp}"
        if any(
            (review / ".git" / "refs" / "heads" / branch).is_file()
            for review in checkout.parent.iterdir()
            if review != checkout and not review.is_symlink()
        ):
            branch = f"{branch}-{checkout.name.removeprefix('review-')}"
        _git(checkout, "switch", "-c", branch, failure="could not create the local review branch")
        _git(
            checkout,
            "--literal-pathspecs",
            "add",
            "-A",
            "-f",
            "--",
            *(skill.entry.skill_path for skill in skills),
            _INDEX_NAME,
            failure="could not stage the review files",
        )
        message = (
            f"Update {entry.skill_name} skill from Ritebook contribution"
            if len(skills) == 1
            else "Update skills from Ritebook contribution"
        )
        _git(
            checkout,
            "commit",
            "--no-gpg-sign",
            "-m",
            message,
            "--",
            failure="could not commit the review; its checkout remains available for inspection",
        )
        commit = _git_text(checkout, "rev-parse", "HEAD", failure="could not read review commit metadata")
        return PreparedContribution(
            skill_reference=entry.requirement,
            checkout_path=str(checkout),
            branch_name=branch,
            commit_hash=commit,
            push_command=shlex.join(["git", "push", "origin", branch]),
            additional_skill_references=tuple(skill.entry.requirement for skill in skills[1:]),
            review_target=entry.source_branch.removeprefix("refs/heads/"),
        )


def _review_root(provided: str | None, source: str) -> Path:
    root = Path(provided or "~/.cache/ritebook/contributions").expanduser().absolute()
    root /= hashlib.sha256(source.encode()).hexdigest()[:16]
    for candidate in (*reversed(root.parents), root):
        if candidate.is_symlink() or (candidate.exists() and not candidate.is_dir()):
            msg = "contribution workspace path contains a symlink or non-directory"
            raise UnsafeContributionPathError(msg)
        if not candidate.exists():
            candidate.mkdir(exist_ok=True)
    return root


def _apply_snapshot(checkout: Path, skill: ReviewSkill) -> None:
    destination = checkout / skill.entry.skill_path
    for candidate in (destination, *destination.parents):
        if candidate == checkout:
            break
        if candidate.is_symlink():
            msg = f"review path for {skill.entry.requirement} contains a symlink"
            raise UnsafeContributionPathError(msg)
    shutil.rmtree(destination)
    shutil.copytree(skill.snapshot_path, destination, symlinks=True)


def _catalog_skill(catalog: SchemaV1Catalog, entry: ContributionLockfileEntry) -> SchemaV1Skill | None:
    selector = ContributionSkillReference.parse(entry.requirement).skill_selector
    return next((skill for skill in catalog.skills if skill.path == selector), None)


def _repository_paths(catalog: SchemaV1Catalog, skill: SchemaV1Skill) -> tuple[str, str]:
    root = Path(catalog.skills_root)
    return (root / skill.path).as_posix(), (root / skill.skill_file).as_posix()


def _fetch_source(repository: Path, entry: ContributionLockfileEntry) -> str:
    object_format = "sha256" if len(entry.source_revision) == _SHA256_OBJECT_ID_LENGTH else "sha1"
    _git(
        repository,
        "init",
        "--quiet",
        "--template=",
        f"--object-format={object_format}",
        failure="could not initialize a private Git workspace",
    )
    _git(repository, "remote", "add", "--", "origin", entry.source, failure="could not configure the verified source")
    target = entry.source_branch.removeprefix("refs/heads/")
    _git(
        repository,
        "fetch",
        "--no-tags",
        "--no-recurse-submodules",
        "origin",
        f"+{entry.source_branch}:{_REVIEW_REF}",
        failure=f"could not fetch recorded branch {target}; restore it or reinstall from a verified branch",
    )
    tip = _git_text(
        repository, "rev-parse", f"{_REVIEW_REF}^{{commit}}", failure="recorded branch does not identify a commit"
    )
    available = _run_git(repository, "cat-file", "-t", entry.source_revision)
    if available.returncode != 0:
        _git(
            repository,
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            "origin",
            entry.source_revision,
            failure="locked source revision is unavailable; restore source history or reinstall the skill",
        )
    kind = _git_text(
        repository,
        "cat-file",
        "-t",
        entry.source_revision,
        failure="locked source revision is unavailable; restore source history or reinstall the skill",
    )
    if kind != "commit":
        msg = "locked source revision is not a commit object; reinstall the skill to regenerate verified provenance"
        raise ContributionGitError(msg)
    return tip


def _catalog_at(repository: Path, revision: str, *, expected_digest: str | None = None) -> tuple[SchemaV1Catalog, str]:
    tree = _git(
        repository, "ls-tree", "-z", revision, "--", _INDEX_NAME, failure="could not inspect the committed root index"
    )
    if not tree.startswith((b"100644 blob ", b"100755 blob ")):
        msg = "committed root index is not a regular file; republish the source index and reinstall"
        raise ContributionGitError(msg)
    content = _git(repository, "show", f"{revision}:{_INDEX_NAME}", failure="could not read the committed root index")
    digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
    if expected_digest is not None and digest != expected_digest:
        msg = "locked source index does not match ritebook.lock; reinstall to regenerate verified provenance"
        raise ContributionGitError(msg)
    try:
        catalog = parse_schema_v1_catalog_bytes(content)
    except SchemaV1CatalogError as err:
        msg = "committed root index is invalid; republish the source index and reinstall"
        raise ContributionGitError(msg) from err
    return catalog, digest


def _git_text(repository: Path, *args: str, failure: str) -> str:
    value = _git(repository, *args, failure=failure).decode("utf-8", errors="replace").strip()
    if not value:
        raise ContributionGitError(failure)
    return value


def _git(repository: Path, *args: str, failure: str) -> bytes:
    result = _run_git(repository, *args)
    if result.returncode != 0:
        raise ContributionGitError(failure)
    return result.stdout


def _run_git(repository: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_NO_REPLACE_OBJECTS"] = "1"
    for key in (
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_WORK_TREE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    ):
        environment.pop(key, None)
    environment.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    return subprocess.run(  # noqa: S603 - fixed Git program and isolated arguments.
        ("git", "--no-pager", "-c", "core.hooksPath=/dev/null", "-C", str(repository), *args),  # noqa: S607
        check=False,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        env=environment,
    )
