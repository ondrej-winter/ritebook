"""Read strict schema-v3 repo-local lockfiles for skill contribution."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from ritebook.adapters.outbound.filesystem.regular_file import read_regular_file
from ritebook.adapters.outbound.filesystem.user_requirements import (
    is_hardlink_alias,
    requirements_target_root,
    user_requirements_path,
)
from ritebook.features.skill_contribution.application.dtos import (
    ContributionLockfileEntry,
    ContributionSelection,
    ContributionSkillReference,
)
from ritebook.features.skill_contribution.application.errors import (
    ContributionLockfileEntryNotFoundError,
    ContributionLockfileReadError,
)
from ritebook.features.skill_contribution.application.ports import (
    ContributionSelectionPort,
)
from ritebook.features.skill_installation.application.dtos import (
    ReconciliationIssue,
    require_lock_status,
    require_portable_manifest_reference,
    require_portable_sync_target,
    require_target_nickname,
    sync_target_id,
    target_comparison_parts,
)
from ritebook.shared_kernel import require_safe_persisted_source
from ritebook.shared_kernel.git_sources import require_portable_git_url
from ritebook.shared_kernel.portable_paths import validate_portable_relative_posix_path
from ritebook.shared_kernel.strict_json import decode_strict_json

if TYPE_CHECKING:
    from collections.abc import Mapping

SCHEMA_VERSION = 3
DEFAULT_LOCKFILE_PATH = Path("ritebook.lock")
LOCAL_GIT_REPO_SOURCE_TYPE = "local_git_repo"
DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}\Z")
ROOT_FIELDS = frozenset(
    {"schema_version", "requirements_file", "state", "skills", "issues"},
)
ENTRY_FIELDS = frozenset(
    {
        "requirement",
        "index_name",
        "skill_name",
        "target",
        "target_id",
        "source",
        "source_type",
        "source_revision",
        "source_branch",
        "index_digest",
        "index_schema_version",
        "skill_path",
        "skill_file",
        "installed_tree_digest",
        "desired",
        "status",
    },
)
OPTIONAL_ENTRY_FIELDS = frozenset({"target_ref"})
ISSUE_FIELDS = frozenset({"code", "target", "detail"})
OPTIONAL_ISSUE_FIELDS = frozenset({"requirement"})


@dataclass(frozen=True)
class _ParsedEntry:
    entry: ContributionLockfileEntry
    desired: bool


class JsonContributionLockfileReader(ContributionSelectionPort):
    """Read and resolve publishable entries from a schema-v3 `ritebook.lock`."""

    def select(
        self,
        references: tuple[ContributionSkillReference, ...],
        lockfile_path: str | None,
        requirements_file: str | None,
    ) -> ContributionSelection:
        """Resolve exact entries against one verified manifest and lock snapshot."""
        lockfile = _resolved_lockfile_path(lockfile_path).absolute()
        payload, digest = _read_payload(lockfile)
        entries, unmanaged_targets = _parse_lock_records(payload)
        manifest = _manifest_path(lockfile, payload["requirements_file"], requirements_file)
        _validate_personal_scope(manifest, lockfile)
        selected_reference = Path(os.path.relpath(manifest, lockfile.parent)).as_posix()
        if selected_reference != payload["requirements_file"]:
            msg = "selected requirements file does not match ritebook.lock; supply --file <manifest>"
            raise ContributionLockfileReadError(msg)
        target_root = requirements_target_root(manifest)
        selected: list[ContributionLockfileEntry] = []
        target_ids: set[str] = set()
        protected_targets = [str(target_root / target) for target in unmanaged_targets]
        catalog_paths: list[PurePosixPath] = []
        eligible_by_name: dict[str, list[ContributionLockfileEntry]] = {}
        for parsed in entries:
            entry = parsed.entry
            target = str(target_root / _portable_target(entry))
            if entry.target_id in target_ids:
                msg = "ritebook.lock contains duplicate target identities"
                raise ContributionLockfileReadError(msg)
            target_ids.add(entry.target_id)
            if parsed.desired:
                protected_targets.append(target)
                eligible_by_name.setdefault(entry.requirement, []).append(replace(entry, target=target))
        for reference in references:
            eligible = eligible_by_name.get(reference.requirement, [])
            if len(eligible) != 1:
                msg = (
                    f"no lockfile entry found for {reference.requirement}"
                    if not eligible
                    else f"multiple lockfile entries found for {reference.requirement}"
                )
                raise ContributionLockfileEntryNotFoundError(msg)
            entry = eligible[0]
            path = PurePosixPath(entry.skill_path)
            if any(path.is_relative_to(prior) or prior.is_relative_to(path) for prior in catalog_paths):
                msg = f"overlapping source skill directories for {reference.requirement}"
                raise ContributionLockfileReadError(msg)
            catalog_paths.append(path)
            selected.append(entry)
        return ContributionSelection(tuple(selected), str(lockfile), str(manifest), digest, tuple(protected_targets))


def _resolved_lockfile_path(lockfile_path: str | None) -> Path:
    if lockfile_path is None:
        return DEFAULT_LOCKFILE_PATH
    return _expand_path(lockfile_path, option="--lockfile")


def _expand_path(value: str, *, option: str) -> Path:
    try:
        return Path(value).expanduser()
    except RuntimeError as err:
        msg = f"cannot resolve the home directory in {option}; supply an explicit path"
        raise ContributionLockfileReadError(msg) from err


def _parse_lock_records(payload: dict[str, object]) -> tuple[tuple[_ParsedEntry, ...], tuple[str, ...]]:
    schema_version = payload.get("schema_version")
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        detail = f": {schema_version}" if type(schema_version) is int and schema_version in (1, 2) else ""
        msg = f"unsupported lockfile schema_version{detail}; regenerate ritebook.lock with skills sync"
        raise ContributionLockfileReadError(msg)
    if set(payload) != ROOT_FIELDS:
        msg = "ritebook.lock schema-v3 root is malformed"
        raise ContributionLockfileReadError(msg)
    manifest_reference = payload.get("requirements_file")
    if not isinstance(manifest_reference, str) or not manifest_reference:
        msg = "ritebook.lock must contain a non-empty requirements_file"
        raise ContributionLockfileReadError(msg)
    try:
        require_portable_manifest_reference(manifest_reference)
    except ValueError as err:
        msg = "ritebook.lock requires a portable manifest reference; regenerate it with skills sync"
        raise ContributionLockfileReadError(msg) from err
    if payload.get("state") not in ("complete", "partial"):
        msg = "ritebook.lock schema-v3 root is malformed"
        raise ContributionLockfileReadError(msg)
    unmanaged_targets = _unmanaged_issue_targets(payload.get("issues"))

    skills = payload.get("skills")
    if not isinstance(skills, list):
        msg = "ritebook.lock must contain a skills array"
        raise ContributionLockfileReadError(msg)
    return tuple(_entry_from_json(entry, position=position) for position, entry in enumerate(skills)), unmanaged_targets


def _read_payload(path: Path) -> tuple[dict[str, object], str]:
    try:
        if any(parent.is_symlink() for parent in reversed(path.parents)) or path.is_symlink():
            msg = "lockfile path must not use symbolic links; select a safe --lockfile <path>"
            raise ContributionLockfileReadError(msg)
        content = read_regular_file(path)
    except OSError as err:
        msg = "lockfile cannot be read; select a readable regular file with --lockfile <path>"
        raise ContributionLockfileReadError(msg) from err

    try:
        payload = decode_strict_json(content.decode("utf-8"))
    except ValueError as err:
        msg = f"lockfile is not valid JSON: {path}"
        raise ContributionLockfileReadError(msg) from err
    if not isinstance(payload, dict):
        msg = "ritebook.lock must contain a JSON object"
        raise ContributionLockfileReadError(msg)
    return cast("dict[str, object]", payload), f"sha256:{hashlib.sha256(content).hexdigest()}"


def _manifest_path(lockfile: Path, stored: object, provided: str | None) -> Path:
    if provided is not None:
        manifest = _expand_path(provided, option="--file").absolute()
    elif lockfile.name == "ritebook.lock" and stored == "ritebook.toml":
        manifest = lockfile.with_name("ritebook.toml")
    elif isinstance(stored, str) and "/" in stored:
        try:
            relative = validate_portable_relative_posix_path(stored, field_name="Requirements file")
        except ValueError as err:
            raise _ambiguous_manifest_error() from err
        manifest = lockfile.parent / relative
    else:
        raise _ambiguous_manifest_error()
    try:
        if (
            any(parent.is_symlink() for parent in reversed(manifest.parents))
            or manifest.is_symlink()
            or not manifest.is_file()
        ):
            raise _unavailable_manifest_error()
        return manifest.resolve(strict=True)
    except OSError as err:
        raise _unavailable_manifest_error() from err


def _unavailable_manifest_error() -> ContributionLockfileReadError:
    return ContributionLockfileReadError("requirements file is unavailable or unsafe; supply --file <manifest>")


def _ambiguous_manifest_error() -> ContributionLockfileReadError:
    return ContributionLockfileReadError(
        "lockfile does not identify an unambiguous requirements file; supply --file <manifest>"
    )


def _validate_personal_scope(manifest: Path, lockfile: Path) -> None:
    user_manifest = user_requirements_path()
    user_lockfile = user_manifest.with_name("ritebook.lock")
    if (manifest, lockfile) == (user_manifest, user_lockfile):
        return
    reserved = (user_manifest, user_lockfile)
    spellings = {target_comparison_parts(str(path)) for path in reserved}
    try:
        aliases_personal = any(
            target_comparison_parts(str(path.resolve(strict=True))) in spellings
            or any(is_hardlink_alias(path, user_path) for user_path in reserved)
            for path in (manifest, lockfile)
        )
    except OSError as err:
        msg = "could not verify whether the selected files refer to personal Ritebook state"
        raise ContributionLockfileReadError(msg) from err
    if aliases_personal:
        msg = "user requirements and ~/.config/ritebook.lock must be selected together using those paths"
        raise ContributionLockfileReadError(msg)


def _portable_target(entry: ContributionLockfileEntry) -> str:
    try:
        target = require_portable_sync_target(entry.target)
        expected = sync_target_id(target)
    except ValueError as err:
        raise ContributionLockfileReadError(str(err)) from err
    if expected != entry.target_id:
        msg = f"lockfile target_id does not match the portable target for {entry.requirement}"
        raise ContributionLockfileReadError(msg)
    return target


def _unmanaged_issue_targets(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        msg = "ritebook.lock schema-v3 root is malformed"
        raise ContributionLockfileReadError(msg)
    targets: list[str] = []
    for issue in value:
        if not isinstance(issue, dict):
            msg = "ritebook.lock issues entries must be JSON objects"
            raise ContributionLockfileReadError(msg)
        fields = set(issue)
        if not ISSUE_FIELDS.issubset(fields) or not fields.issubset(
            ISSUE_FIELDS | OPTIONAL_ISSUE_FIELDS,
        ):
            msg = "ritebook.lock issue entry is malformed"
            raise ContributionLockfileReadError(msg)
        for field_name in ISSUE_FIELDS:
            field_value = issue.get(field_name)
            if not isinstance(field_value, str) or not field_value:
                msg = "ritebook.lock issue entry is malformed"
                raise ContributionLockfileReadError(msg)
        requirement = issue.get("requirement")
        if "requirement" in issue and (not isinstance(requirement, str) or not requirement):
            msg = "ritebook.lock issue entry is malformed"
            raise ContributionLockfileReadError(msg)
        try:
            record = ReconciliationIssue(
                code=issue["code"], target=issue["target"], detail=issue["detail"], requirement=requirement
            )
            record.validate_lockfile_text()
            if record.code == "unmanaged-target":
                targets.append(require_portable_sync_target(record.target))
        except ValueError as err:
            msg = "ritebook.lock issue entry is malformed"
            raise ContributionLockfileReadError(msg) from err
    return tuple(targets)


def _entry_from_json(entry: object, *, position: int) -> _ParsedEntry:
    if not isinstance(entry, dict):
        msg = "ritebook.lock skills entries must be JSON objects"
        raise ContributionLockfileReadError(msg)
    typed_entry = cast("Mapping[object, object]", entry)
    fields = set(typed_entry)
    missing_fields = sorted(ENTRY_FIELDS - fields)
    if missing_fields:
        field_name = missing_fields[0]
        if field_name in {
            "source_revision",
            "source_branch",
            "index_digest",
            "installed_tree_digest",
        }:
            msg = (
                f"lockfile skill entry at position {position} is missing verified "
                f"{field_name}; regenerate ritebook.lock by running "
                "ritebook skills sync"
            )
        else:
            msg = f"lockfile skill entry at position {position} must include {field_name}"
        raise ContributionLockfileReadError(msg)
    if not fields.issubset(ENTRY_FIELDS | OPTIONAL_ENTRY_FIELDS):
        msg = f"lockfile skill entry at position {position} is malformed"
        raise ContributionLockfileReadError(msg)

    try:
        if "target_ref" in typed_entry:
            require_target_nickname(_required_str(typed_entry, "target_ref", position=position))
        source = _required_str(typed_entry, "source", position=position)
        source_type = _required_str(typed_entry, "source_type", position=position)
        if source_type == LOCAL_GIT_REPO_SOURCE_TYPE:
            msg = (
                "local repository sources are not supported in shared ritebook.lock; "
                "register the index from a Git URL, back up installed edits, and set aside the invalid lockfile. "
                "Reinstall with ritebook skills sync to regenerate ritebook.lock"
            )
            raise ContributionLockfileReadError(msg)
        if source_type != "git_url":
            msg = "ritebook.lock contains an unsupported source type"
            raise ContributionLockfileReadError(msg)
        require_safe_persisted_source(source, source_type)
        require_portable_git_url(source)
        target_id = _required_str(typed_entry, "target_id", position=position)
        installed_tree_digest = _required_str(
            typed_entry,
            "installed_tree_digest",
            position=position,
        )
        _require_digest(target_id, field_name="target_id")
        _require_digest(
            installed_tree_digest,
            field_name="installed_tree_digest",
        )
        desired = _required_bool(typed_entry, "desired", position=position)
        try:
            require_lock_status(_required_str(typed_entry, "status", position=position), desired=desired)
        except ValueError as err:
            msg = f"invalid lockfile skill entry at position {position}: invalid status"
            raise ContributionLockfileReadError(msg) from err
        return _ParsedEntry(
            entry=ContributionLockfileEntry(
                requirement=_required_str(
                    typed_entry,
                    "requirement",
                    position=position,
                ),
                index_name=_required_str(
                    typed_entry,
                    "index_name",
                    position=position,
                ),
                skill_name=_required_str(
                    typed_entry,
                    "skill_name",
                    position=position,
                ),
                target=_required_str(typed_entry, "target", position=position),
                source=source,
                source_type=source_type,
                source_revision=_required_str(
                    typed_entry,
                    "source_revision",
                    position=position,
                ),
                source_branch=_required_str(
                    typed_entry,
                    "source_branch",
                    position=position,
                ),
                index_digest=_required_str(
                    typed_entry,
                    "index_digest",
                    position=position,
                ),
                skill_path=_required_str(
                    typed_entry,
                    "skill_path",
                    position=position,
                ),
                skill_file=_required_str(
                    typed_entry,
                    "skill_file",
                    position=position,
                ),
                index_schema_version=_required_int(
                    typed_entry,
                    "index_schema_version",
                    position=position,
                ),
                installed_tree_digest=installed_tree_digest,
                target_id=target_id,
            ),
            desired=desired,
        )
    except ValueError as err:
        msg = f"invalid lockfile skill entry at position {position}: {err}"
        raise ContributionLockfileReadError(msg) from err


def _required_str(
    entry: Mapping[object, object],
    field_name: str,
    *,
    position: int,
) -> str:
    value = entry.get(field_name)
    if not isinstance(value, str) or not value:
        if field_name in {
            "source_revision",
            "source_branch",
            "index_digest",
            "installed_tree_digest",
        }:
            msg = (
                f"lockfile skill entry at position {position} is missing verified "
                f"{field_name}; regenerate ritebook.lock by running "
                "ritebook skills sync"
            )
            raise ContributionLockfileReadError(msg)
        msg = f"lockfile skill entry at position {position} must include {field_name}"
        raise ContributionLockfileReadError(msg)
    return value


def _required_int(
    entry: Mapping[object, object],
    field_name: str,
    *,
    position: int,
) -> int:
    value = entry.get(field_name)
    if not isinstance(value, int) or isinstance(value, bool):
        msg = f"lockfile skill entry at position {position} must include {field_name}"
        raise ContributionLockfileReadError(msg)
    return value


def _required_bool(
    entry: Mapping[object, object],
    field_name: str,
    *,
    position: int,
) -> bool:
    value = entry.get(field_name)
    if not isinstance(value, bool):
        msg = f"lockfile skill entry at position {position} must include {field_name}"
        raise ContributionLockfileReadError(msg)
    return value


def _require_digest(value: str, *, field_name: str) -> None:
    if not DIGEST_PATTERN.fullmatch(value):
        msg = f"{field_name} must use sha256:<64 lowercase hex>"
        raise ValueError(msg)
