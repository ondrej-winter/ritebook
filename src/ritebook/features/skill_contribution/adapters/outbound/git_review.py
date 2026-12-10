"""Inspect verified Git content and create independent local review artifacts."""

from __future__ import annotations

import hashlib
import re
import shlex
import shutil
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import TYPE_CHECKING

from ritebook.adapters.outbound.git.committed_index import GitCommittedIndexError, read_committed_index
from ritebook.adapters.outbound.git.tracked_tree import GitTrackedTreeError, export_tracked_tree
from ritebook.features.skill_contribution.adapters.outbound.review_git_commands import git_output as _git
from ritebook.features.skill_contribution.adapters.outbound.review_git_commands import run_git as _run_git
from ritebook.features.skill_contribution.adapters.outbound.review_staging import stage_review_files
from ritebook.features.skill_contribution.adapters.outbound.review_workspace import (
    REVIEW_MARKER_NAME,
    create_review_branch,
    prepare_review_root,
)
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
        inspect_baseline: Callable[[Path, str | None], tuple[str, bool]],
        snapshot_tree: Callable[[Path, Path], str],
        validator: ValidateSkillFilePort,
        clock: Callable[[], datetime],
    ) -> None:
        """Bind installation tree identity, the single-file API, and a UTC clock."""
        self._digest_tree = digest_tree
        self._inspect_baseline = inspect_baseline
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
                try:
                    tip = _fetch_source(repository, first)
                    locked_catalog, _ = _catalog_at(
                        repository, first.source_revision, expected_digest=first.index_digest
                    )
                except ContributionGitError as err:
                    msg = f"could not verify the locked source for {first.requirement}: {err}"
                    raise ContributionGitError(msg) from err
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
                        baseline_digest, local_digest = self._inspect_entry(
                            repository, root, local_path, entry, locked_catalog
                        )
                    except (GitTrackedTreeError, SkillInstallationError, OSError) as err:
                        msg = f"could not safely verify the installed tree and locked baseline for {entry.requirement}"
                        raise UnsafeContributionPathError(msg) from err
                    if local_digest == baseline_digest:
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
    ) -> tuple[str, str]:
        skill = _catalog_skill(locked_catalog, entry)
        if skill is None or _repository_paths(locked_catalog, skill) != (entry.skill_path, entry.skill_file):
            msg = f"locked catalog entry does not match the recorded paths for {entry.requirement}; reinstall the skill"
            raise ContributionGitError(msg)
        with TemporaryDirectory(dir=scratch) as locked_directory:
            tree = Path(locked_directory)
            export_tracked_tree(repository, entry.source_revision, tree, tree_path=entry.skill_path)
            baseline_digest, verified = self._inspect_baseline(tree, entry.installed_tree_digest)
            if not verified:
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
        return baseline_digest, digest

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
        installed_targets: tuple[str, ...],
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
            root = prepare_review_root(contribution_root, entry, installed_targets, source)
            checkout = Path(mkdtemp(prefix="review-", dir=root))
            shutil.copytree(source / ".git", checkout / ".git")
            (checkout / ".git" / REVIEW_MARKER_NAME).write_text("managed by Ritebook\n", encoding="utf-8")
            _checkout_catalog_inputs(checkout, entry.source_revision)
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
        slug = re.sub(r"[^A-Za-z0-9-]+", "-", entry.skill_path).strip("-") if len(skills) == 1 else "skills"
        branch = create_review_branch(checkout, slug, timestamp)
        try:
            stage_review_files(checkout, skills, index_name=_INDEX_NAME, revision=workspace.locked_revision)
        except OSError as err:
            msg = "could not stage the review files; the checkout remains available for inspection"
            raise ContributionGitError(msg) from err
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


def _checkout_catalog_inputs(checkout: Path, revision: str) -> None:
    # For this initial checkout only, keep Git's smudge, encoding, EOL and
    # ident transformations off the files the publisher reads. Other files use
    # their ordinary attributes. The review retains its normal configuration.
    attributes = checkout / ".git" / "info" / "attributes"
    attributes.parent.mkdir(exist_ok=True)
    stream = attributes.open("x", encoding="ascii")
    try:
        with stream:
            rules = "-text !eol -ident !filter !working-tree-encoding"
            stream.write(f"SKILL.md {rules}\n/{_INDEX_NAME} {rules}\n")
        _git(
            checkout,
            "-c",
            "core.symlinks=true",
            "checkout",
            "--detach",
            revision,
            failure="could not check out the locked revision",
        )
    finally:
        attributes.unlink()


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
    try:
        content = read_committed_index(repository, revision)
    except GitCommittedIndexError as err:
        msg = f"{err}; republish the source index and reinstall"
        raise ContributionGitError(msg) from err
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
