"""Declaration-scoped installation from a requirements file."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import PurePath, PurePosixPath
from typing import TYPE_CHECKING

from ritebook.features.skill_installation.application.dtos import (
    InstallationStatus,
    InstallationWorkflow,
    InstallFromRequirementsResult,
    OwnedInstallation,
    ReconciliationIssue,
    SkillReference,
    require_portable_sync_target,
    sync_target_id,
    target_comparison_parts,
)
from ritebook.features.skill_installation.application.dtos.target_path import LEGACY_PROJECT_STATE_DIRECTORY
from ritebook.features.skill_installation.application.errors import (
    CommittedSkillMetadataMismatchError,
    DuplicateInstallTargetError,
    DuplicateSkillRequirementError,
    InstallationPersistenceError,
    InvalidSkillReferenceError,
    SkillInstallationError,
    SkillSourceResolutionError,
    UndefinedInstallTargetError,
    UnknownInstallIndexError,
    UnknownInstallSkillError,
)
from ritebook.features.skill_installation.application.ports import (
    InstallFromRequirementsPort,
)
from ritebook.shared_kernel.catalog_paths import (
    CatalogPathKind,
    validate_catalog_path,
)

from ._provenance import repository_relative_source_path

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ritebook.features.skill_installation.application.dtos import (
        InstallableSkill,
        InstallFromRequirementsCommand,
        PlannedInstallTarget,
        RegisteredSkillIndex,
        ResolvedSkillSource,
        SkillRequirement,
        SkillRequirements,
        StagedSkillTree,
        SyncCatalog,
        SyncPaths,
    )
    from ritebook.features.skill_installation.application.ports import (
        CommittedSkillValidatorPort,
        InstallationStatePort,
        RequirementsReaderPort,
        SkillInstallerPort,
        SkillSourcePort,
        SyncCatalogPort,
        SyncWriterPort,
    )


@dataclass(frozen=True)
class _ResolvedRequirement:
    reference: SkillReference
    target_base: str
    target_ref: str | None
    uses_target_path: bool


@dataclass(frozen=True)
class _SelectedInstall:
    reference: SkillReference
    portable_target: str
    target_ref: str | None
    index: RegisteredSkillIndex
    skill: InstallableSkill
    source: ResolvedSkillSource


@dataclass(frozen=True)
class _DesiredInstall:
    reference: SkillReference
    portable_target: str
    target_ref: str | None
    index: RegisteredSkillIndex
    skill: InstallableSkill
    source: ResolvedSkillSource
    planned_target: PlannedInstallTarget


@dataclass(frozen=True)
class _ReconciliationOutcome:
    entries: tuple[OwnedInstallation, ...] = ()
    issues: tuple[ReconciliationIssue, ...] = ()
    installed_count: int = 0
    updated_count: int = 0
    unchanged_count: int = 0


class InstallFromRequirements(InstallFromRequirementsPort):
    """Refresh and install only declared skill targets."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        requirements_reader: RequirementsReaderPort,
        catalog: SyncCatalogPort,
        source_resolver: SkillSourcePort,
        committed_skill_validator: CommittedSkillValidatorPort,
        installer: SkillInstallerPort,
        state: InstallationStatePort,
        writer: SyncWriterPort,
    ) -> None:
        """Initialize reconciliation orchestration dependencies."""
        self._requirements_reader = requirements_reader
        self._catalog = catalog
        self._source_resolver = source_resolver
        self._committed_skill_validator = committed_skill_validator
        self._installer = installer
        self._state = state
        self._writer = writer

    def execute(
        self,
        command: InstallFromRequirementsCommand,
    ) -> InstallFromRequirementsResult:
        """Refresh indexes and process targets declared by the requirements file."""
        paths = self._state.sync_paths(
            requirements_file=command.requirements_file,
            lockfile_path=command.lockfile_path,
        )
        requirements = self._requirements_reader.read_requirements(paths.requirements_file)
        resolved = _preflight_requirements(requirements, paths)

        staged_trees: list[StagedSkillTree] = []
        failure: BaseException | None = None

        try:
            lockfile_snapshot = self._state.read_lockfile_ownership(
                paths.lockfile_path,
                requirements_file=paths.requirements_file,
            )
            ownership = lockfile_snapshot.entries
            aliases = tuple(sorted({item.reference.index_name for item in resolved}))
            declared_aliases = frozenset(index.alias for index in requirements.indexes)
            with ExitStack() as source_stack:
                with self._catalog.prepare(command, requirements, aliases) as selection:
                    desired = self._desired_installations(
                        resolved,
                        selection.catalogs,
                        source_stack,
                        paths.target_root,
                        reuse_project=declared_aliases if command.skip_refresh else frozenset(),
                    )
                    targets = tuple(item.planned_target.canonical_target for item in desired)
                    _reject_conflicting_targets(targets)
                    _reject_state_overlap(paths, targets, ())
                    selection.activate()
                ownership_by_target = {entry.canonical_target: entry for entry in ownership}
                desired_outcome = self._reconcile_desired(
                    desired,
                    ownership_by_target,
                    force=command.force,
                    staged_trees=staged_trees,
                )
                final_entries = tuple(
                    sorted(
                        desired_outcome.entries,
                        key=lambda entry: entry.target_id,
                    ),
                )
                final_issues = tuple(
                    sorted(
                        desired_outcome.issues,
                        key=lambda issue: (
                            issue.target,
                            issue.code,
                            issue.requirement or "",
                        ),
                    ),
                )
                lockfile = self._state.lockfile(
                    final_entries,
                    final_issues,
                    paths.lockfile_path,
                    requirements_file=paths.requirements_reference,
                )
                self._writer.write_lockfile(lockfile)
        except BaseException as err:
            failure = err
            raise
        finally:
            cleanup_errors: list[str] = []
            for staged in staged_trees:
                try:
                    self._installer.cleanup_staged(staged)
                except SkillInstallationError as err:
                    cleanup_errors.append(str(err))
            if cleanup_errors:
                detail = "; ".join(cleanup_errors)
                if failure is None:
                    raise InstallationPersistenceError(detail)
                if isinstance(failure, SkillInstallationError):
                    msg = f"{failure}; {detail}"
                    raise InstallationPersistenceError(msg) from failure
                failure.add_note(detail)

        return InstallFromRequirementsResult(
            requirements_file=command.requirements_file,
            installed_count=desired_outcome.installed_count,
            updated_count=desired_outcome.updated_count,
            unchanged_count=desired_outcome.unchanged_count,
            ownership_entries=final_entries,
            issues=final_issues,
        )

    def _reconcile_desired(
        self,
        desired: tuple[_DesiredInstall, ...],
        ownership_by_target: dict[str, OwnedInstallation],
        *,
        force: bool,
        staged_trees: list[StagedSkillTree],
    ) -> _ReconciliationOutcome:
        entries: list[OwnedInstallation] = []
        issues: list[ReconciliationIssue] = []
        installed_count = 0
        updated_count = 0
        unchanged_count = 0

        for item in desired:
            owner = ownership_by_target.get(item.planned_target.canonical_target)
            inspection = self._installer.inspect_target(
                item.planned_target, recorded_digest=owner.installed_tree_digest if owner and not force else None
            )
            if inspection.exists and owner is None and not force:
                issues.append(
                    _issue(
                        "unmanaged-target",
                        item,
                        "target exists but is not owned by Ritebook",
                    ),
                )
                continue
            if inspection.exists and owner is not None and not inspection.matches_recorded_baseline and not force:
                entries.append(
                    replace(
                        owner,
                        desired=True,
                        status=InstallationStatus.LOCAL_CHANGES,
                    ),
                )
                issues.append(
                    ReconciliationIssue(
                        code="local-changes",
                        target=item.portable_target,
                        detail="target has local changes and was preserved",
                        requirement=owner.requirement,
                    ),
                )
                continue

            staged = self._installer.stage(
                source=item.source,
                skill=item.skill,
                target=item.planned_target,
            )
            staged_trees.append(staged)
            candidate = _owned_entry(item, staged)
            if (
                inspection.exists
                and owner is not None
                and staged.installed_tree_digest == inspection.installed_tree_digest
                and not force
            ):
                entries.append(candidate)
                unchanged_count += 1
                continue

            self._writer.replace_tree(
                staged_tree=staged,
                inspection=inspection,
            )
            entries.append(candidate)
            if inspection.exists:
                updated_count += 1
            else:
                installed_count += 1

        return _ReconciliationOutcome(
            entries=tuple(entries),
            issues=tuple(issues),
            installed_count=installed_count,
            updated_count=updated_count,
            unchanged_count=unchanged_count,
        )

    def _desired_installations(
        self,
        requirements: tuple[_ResolvedRequirement, ...],
        catalogs: tuple[SyncCatalog, ...],
        source_stack: ExitStack,
        target_root: str,
        *,
        reuse_project: frozenset[str],
    ) -> tuple[_DesiredInstall, ...]:
        root = PurePath(target_root)
        catalog_by_alias = {catalog.index.name: catalog for catalog in catalogs}
        sources: dict[str, ResolvedSkillSource] = {}
        selected: list[_SelectedInstall] = []

        for resolved in requirements:
            reference = resolved.reference
            catalog = catalog_by_alias.get(reference.index_name)
            if catalog is None:
                raise UnknownInstallIndexError(reference.index_name)
            index = catalog.index
            source = sources.get(index.name)
            if source is None:
                try:
                    source = source_stack.enter_context(self._source_resolver.open_source(index))
                except SkillSourceResolutionError as err:
                    if index.name in reuse_project:
                        msg = f"unable to verify project source for {index.name}; run normal skills sync"
                        raise SkillSourceResolutionError(msg) from err
                    raise
                sources[index.name] = source
            skills, expands_collection = _find_skills(reference, catalog.skills)
            if resolved.uses_target_path and expands_collection:
                msg = "A collection selector must use target, not target_path."
                raise InvalidSkillReferenceError(msg)
            for skill in skills:
                exact_reference = _reference_for_skill(resolved, skill)
                portable_target = _portable_target(resolved, exact_reference)
                self._source_resolver.materialize_skill(index, source, skill)
                committed_header = self._committed_skill_validator.validate(
                    source,
                    skill,
                )
                if committed_header.name != skill.name or committed_header.description != skill.description:
                    raise CommittedSkillMetadataMismatchError(skill.path)
                selected.append(
                    _SelectedInstall(
                        reference=exact_reference,
                        portable_target=portable_target,
                        target_ref=resolved.target_ref,
                        index=index,
                        skill=skill,
                        source=source,
                    ),
                )
        return tuple(
            _DesiredInstall(
                reference=item.reference,
                portable_target=item.portable_target,
                target_ref=item.target_ref,
                index=item.index,
                skill=item.skill,
                source=item.source,
                planned_target=self._installer.plan_target(
                    str(root / item.portable_target),
                ),
            )
            for item in selected
        )


def _preflight_requirements(
    requirements: SkillRequirements,
    paths: SyncPaths,
) -> tuple[_ResolvedRequirement, ...]:
    seen: set[tuple[str, tuple[str, ...], bool]] = set()
    resolved: list[_ResolvedRequirement] = []
    predictable: list[str] = []
    bases: list[str] = []
    try:
        for requirement in requirements.skills:
            reference = SkillReference.parse(requirement.name)
            item = _resolve_requirement(reference, requirement, requirements.targets, paths.requirements_file)
            identity = (
                requirement.name,
                target_comparison_parts(item.target_base) if paths.user_scope else (),
                paths.user_scope and item.uses_target_path,
            )
            if identity in seen:
                raise DuplicateSkillRequirementError(requirement.name)
            seen.add(identity)
            resolved.append(item)
            if item.uses_target_path or "/" in reference.skill_path:
                predictable.append(_portable_target(item, reference))
            else:
                # Whether the selector is exact or a collection, every resulting
                # target is a child of the target base.
                bases.append(item.target_base)
    except ValueError as err:
        raise InvalidSkillReferenceError(str(err)) from err
    _reject_state_overlap(paths, predictable, bases)
    _reject_conflicting_targets(tuple(predictable))
    for path in predictable:
        if any(_is_prefix(target_comparison_parts(path), target_comparison_parts(base)) for base in bases):
            raise DuplicateInstallTargetError(path)
    return tuple(resolved)


def _reject_state_overlap(paths: SyncPaths, predictable: Sequence[str], bases: Sequence[str]) -> None:
    scope = "user configuration" if paths.user_scope else "project manifest or lockfile"
    reserved = [(paths.requirements_file, scope), (paths.lockfile_path, scope)]
    if not paths.user_scope:
        legacy = PurePath(paths.target_root, LEGACY_PROJECT_STATE_DIRECTORY)
        reserved.append((str(legacy), "the legacy .ritebook directory"))
    for path, label in reserved:
        state_parts = target_comparison_parts(path)
        for target in predictable:
            target_parts = target_comparison_parts(str(PurePath(paths.target_root, target)))
            if _is_prefix(target_parts, state_parts) or _is_prefix(state_parts, target_parts):
                msg = f"target {target} overlaps {label}"
                raise InvalidSkillReferenceError(msg)
        for base in bases:
            if _is_prefix(state_parts, target_comparison_parts(str(PurePath(paths.target_root, base)))):
                msg = f"target base {base} overlaps {label}"
                raise InvalidSkillReferenceError(msg)


def _resolve_requirement(
    reference: SkillReference,
    requirement: SkillRequirement,
    target_bases: dict[str, str],
    requirements_file: str,
) -> _ResolvedRequirement:
    if requirement.target_path is not None:
        target_base = requirement.target_path
        target_ref = None
        uses_target_path = True
    else:
        if requirement.target is None:
            msg = "Skill entries must define exactly one of target or target_path."
            raise InvalidSkillReferenceError(msg)
        target_base = target_bases.get(requirement.target)
        if target_base is None:
            raise UndefinedInstallTargetError(requirement.target, requirements_file)
        target_ref = requirement.target
        uses_target_path = False
    return _ResolvedRequirement(
        reference=reference,
        target_base=require_portable_sync_target(target_base),
        target_ref=target_ref,
        uses_target_path=uses_target_path,
    )


def _portable_target(
    resolved: _ResolvedRequirement,
    reference: SkillReference,
) -> str:
    if resolved.uses_target_path and reference == resolved.reference:
        value = resolved.target_base
    else:
        value = PurePosixPath(resolved.target_base, reference.skill_name).as_posix()
    return require_portable_sync_target(value)


def _find_skills(
    reference: SkillReference,
    skills: tuple[InstallableSkill, ...],
) -> tuple[tuple[InstallableSkill, ...], bool]:
    for skill in skills:
        if skill.path == reference.skill_path:
            return (skill,), False
    selector = validate_catalog_path(reference.skill_path)
    if selector.kind is not CatalogPathKind.ROOT_SKILL:
        raise UnknownInstallSkillError(reference.requirement)
    children = tuple(
        sorted(
            (skill for skill in skills if _is_immediate_collection_child(skill.path, selector.value)),
            key=lambda skill: skill.path,
        ),
    )
    if children:
        return children, True
    raise UnknownInstallSkillError(reference.requirement)


def _reference_for_skill(
    resolved: _ResolvedRequirement,
    skill: InstallableSkill,
) -> SkillReference:
    if skill.path == resolved.reference.skill_path:
        return resolved.reference
    return SkillReference.parse(f"{resolved.reference.index_name}/{skill.path}")


def _is_immediate_collection_child(path: str, collection: str) -> bool:
    catalog_path = validate_catalog_path(path)
    return catalog_path.kind is CatalogPathKind.COLLECTION_CHILD and catalog_path.collection == collection


def _reject_conflicting_targets(paths: tuple[str, ...]) -> None:
    ordered = sorted((target_comparison_parts(path), path) for path in paths)
    for (parts, _), (next_parts, next_path) in pairwise(ordered):
        if _is_prefix(parts, next_parts):
            raise DuplicateInstallTargetError(next_path)


def _is_prefix(parts: tuple[str, ...], descendant: tuple[str, ...]) -> bool:
    return parts == descendant[: len(parts)]


def _owned_entry(
    item: _DesiredInstall,
    staged: StagedSkillTree,
) -> OwnedInstallation:
    return OwnedInstallation(
        workflow=InstallationWorkflow.SYNC,
        requirement=item.reference.requirement,
        index_name=item.reference.index_name,
        skill_name=item.reference.skill_name,
        target=item.portable_target,
        target_id=sync_target_id(item.portable_target),
        canonical_target=item.planned_target.canonical_target,
        source=item.source.source,
        source_type=item.source.source_type,
        source_revision=item.source.source_revision,
        source_branch=item.source.source_branch,
        index_digest=item.source.index_digest,
        index_schema_version=item.index.index_schema_version,
        skill_path=repository_relative_source_path(
            item.skill.source_root,
            item.skill.path,
        ),
        skill_file=repository_relative_source_path(
            item.skill.source_root,
            item.skill.skill_file,
        ),
        installed_tree_digest=staged.installed_tree_digest,
        target_ref=item.target_ref,
    )


def _issue(code: str, item: _DesiredInstall, detail: str) -> ReconciliationIssue:
    return ReconciliationIssue(
        code=code,
        target=item.portable_target,
        requirement=item.reference.requirement,
        detail=detail,
    )
