"""Read strict ownership state and render deterministic schema-v3 state files."""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from ritebook.adapters.outbound.filesystem.user_requirements import requirements_target_root
from ritebook.features.skill_installation.adapters.outbound.installation_transaction.state_files import (
    read_regular_file,
)
from ritebook.features.skill_installation.adapters.outbound.json_installation_state.sync_paths import (
    manifest_reference_for,
    resolve_sync_paths,
)
from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import absolute_path
from ritebook.features.skill_installation.application.dtos import (
    GeneratedStateFile,
    InstallationOperationPaths,
    InstallationStateSnapshot,
    InstallationStatus,
    InstallationWorkflow,
    LandedLockfileSnapshot,
    OwnedInstallation,
    ReconciliationIssue,
    SyncPaths,
    direct_target_id,
    require_lock_status,
    require_portable_manifest_reference,
    require_portable_sync_target,
    sync_target_id,
)
from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
    LockfileManifestMismatchError,
    UnsafeInstallPathError,
)
from ritebook.shared_kernel import require_safe_persisted_source
from ritebook.shared_kernel.git_sources import require_portable_git_url
from ritebook.shared_kernel.strict_json import decode_strict_json
from ritebook.shared_kernel.text_safety import require_portable_text

if TYPE_CHECKING:
    from collections.abc import Mapping

SCHEMA_VERSION = 3
DEFAULT_DIRECT_STATE_PATH = Path.home() / ".config" / "ritebook" / "installations.json"
OWNERSHIP_ROOT_FIELDS = frozenset({"schema_version", "installations"})
OWNERSHIP_ENTRY_FIELDS = frozenset(
    {
        "workflow",
        "requirement",
        "index_name",
        "skill_name",
        "target",
        "target_id",
        "canonical_target",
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
OPTIONAL_OWNERSHIP_ENTRY_FIELDS = frozenset({"target_ref"})
LOCK_ROOT_FIELDS = frozenset(
    {"schema_version", "requirements_file", "state", "skills", "issues"},
)
LOCK_ENTRY_FIELDS = frozenset(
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
OPTIONAL_LOCK_ENTRY_FIELDS = frozenset({"target_ref"})
LOCK_ISSUE_FIELDS = frozenset({"code", "target", "detail"})
OPTIONAL_LOCK_ISSUE_FIELDS = frozenset({"requirement"})


class JsonInstallationStateAdapter:
    """Strict generated-state reader and deterministic candidate renderer."""

    def direct_paths(self, registry_path: str | None) -> InstallationOperationPaths:
        """Resolve direct-install ownership, lock, and journal paths."""
        ownership = _resolved_path(registry_path, default=DEFAULT_DIRECT_STATE_PATH)
        return InstallationOperationPaths(
            lock_path=str(ownership.parent / "installation.lock"),
            journal_path=str(ownership.parent / "installation-transaction.json"),
            ownership_path=str(ownership),
        )

    def sync_paths(
        self,
        *,
        requirements_file: str,
        lockfile_path: str | None,
    ) -> SyncPaths:
        """Resolve the selected lockfile without project bookkeeping paths."""
        return resolve_sync_paths(requirements_file, lockfile_path)

    def read_ownership(self, ownership_path: str) -> InstallationStateSnapshot:
        """Read and strictly validate schema-v3 ownership state."""
        path = Path(ownership_path)
        content = _read_state_content(path, label="installation ownership state")
        if content is None:
            return InstallationStateSnapshot(entries=(), digest=None)
        payload, digest = _read_json_object(path, content=content)
        schema_version = payload.get("schema_version")
        if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
            msg = (
                "installation ownership state requires schema version 3; inspect "
                "and remove or relocate legacy targets before reinstalling"
            )
            raise InstallationPersistenceError(msg)
        if set(payload) != OWNERSHIP_ROOT_FIELDS:
            msg = f"installation ownership state is malformed: {path}"
            raise InstallationPersistenceError(msg)
        installations = payload.get("installations")
        if not isinstance(installations, list):
            msg = f"installation ownership state is malformed: {path}"
            raise InstallationPersistenceError(msg)
        parsed_entries = tuple(
            _owned_from_json(entry, position=position, path=path) for position, entry in enumerate(installations)
        )
        _require_unique_ownership_targets(parsed_entries)
        entries = tuple(entry for entry in parsed_entries if entry.desired)
        return InstallationStateSnapshot(
            entries=tuple(sorted(entries, key=lambda entry: entry.target_id)),
            digest=digest,
        )

    def read_lockfile_ownership(
        self,
        lockfile_path: str,
        *,
        requirements_file: str,
    ) -> InstallationStateSnapshot:
        """Read strict portable schema-v3 lock state as local sync ownership."""
        path = Path(lockfile_path)
        content = _read_state_content(path, label="sync lockfile")
        if content is None:
            return InstallationStateSnapshot(entries=(), digest=None)
        snapshot = _parse_lockfile(path, content, requirements_file=requirements_file)
        return InstallationStateSnapshot(
            entries=tuple(entry for entry in snapshot.entries if entry.desired),
            digest=snapshot.digest,
        )

    def read_landed_lockfile(self, lockfile_path: str, *, requirements_file: str) -> LandedLockfileSnapshot:
        """Read all strict schema-v3 entries and issues for a targeted update."""
        path = Path(lockfile_path).expanduser()
        content = _read_state_content(path, label="sync lockfile")
        if content is None:
            msg = f"sync lockfile cannot be read: {path}"
            raise InstallationPersistenceError(msg)
        return _parse_lockfile(path, content, requirements_file=requirements_file)

    def ownership_file(
        self,
        entries: tuple[OwnedInstallation, ...],
        ownership_path: str,
        *,
        expected_digest: str | None = None,
    ) -> GeneratedStateFile:
        """Render deterministic private schema-v3 ownership state."""
        _require_unique_ownership_targets(entries)
        document: dict[str, object] = {
            "schema_version": SCHEMA_VERSION,
            "installations": [
                _ownership_entry_to_json(entry) for entry in sorted(entries, key=lambda item: item.target_id)
            ],
        }
        return GeneratedStateFile(
            path=str(Path(ownership_path).expanduser()),
            content=_json_bytes(document),
            private=True,
            expected_digest=expected_digest,
        )

    def lockfile(
        self,
        entries: tuple[OwnedInstallation, ...],
        issues: tuple[ReconciliationIssue, ...],
        lockfile_path: str,
        *,
        requirements_file: str,
    ) -> GeneratedStateFile:
        """Render portable deterministic schema-v3 mixed reconciliation state."""
        for entry in entries:
            _require_portable_lock_source(entry.source, entry.source_type)
        sorted_issues = sorted(
            issues,
            key=lambda issue: (issue.target, issue.code, issue.requirement or ""),
        )
        complete = not sorted_issues and all(
            entry.status is InstallationStatus.MATERIALIZED for entry in entries if entry.desired
        )
        document: dict[str, object] = {
            "schema_version": SCHEMA_VERSION,
            "requirements_file": require_portable_manifest_reference(requirements_file),
            "state": "complete" if complete else "partial",
            "skills": [_lock_entry_to_json(entry) for entry in sorted(entries, key=lambda item: item.target_id)],
            "issues": [_issue_to_json(issue) for issue in sorted_issues],
        }
        return GeneratedStateFile(
            path=str(Path(lockfile_path).expanduser()),
            content=_json_bytes(document),
            private=False,
        )


def _resolved_path(value: str | None, *, default: Path) -> Path:
    try:
        return absolute_path(default if value is None else Path(value))
    except RuntimeError as err:
        msg = "installation registry path refers to an unavailable home directory"
        raise InstallationPersistenceError(msg) from err


def _read_state_content(path: Path, *, label: str) -> bytes | None:
    try:
        return read_regular_file(path.absolute())
    except UnsafeInstallPathError as err:
        msg = f"{label} must be a regular file at a safe path: {path}"
        raise InstallationPersistenceError(msg) from err
    except OSError as err:
        msg = f"{label} cannot be read: {path}"
        raise InstallationPersistenceError(msg) from err


def _read_json_object(path: Path, *, content: bytes) -> tuple[dict[str, object], str]:
    try:
        payload = decode_strict_json(content.decode("utf-8"))
    except ValueError as err:
        msg = f"installation ownership state cannot be read: {path}"
        raise InstallationPersistenceError(msg) from err
    if not isinstance(payload, dict):
        msg = f"installation ownership state is malformed: {path}"
        raise InstallationPersistenceError(msg)
    return cast("dict[str, object]", payload), _bytes_digest(content)


def _parse_lockfile(path: Path, content: bytes, *, requirements_file: str) -> LandedLockfileSnapshot:
    payload, digest = _read_json_object(path, content=content)
    schema_version = payload.get("schema_version")
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        msg = "ritebook.lock requires schema version 3 before it can bootstrap local installation ownership"
        raise InstallationPersistenceError(msg)
    if set(payload) != LOCK_ROOT_FIELDS or payload.get("state") not in ("complete", "partial"):
        msg = f"ritebook.lock schema-v3 root is malformed: {path}"
        raise InstallationPersistenceError(msg)
    manifest_field = payload.get("requirements_file")
    if not isinstance(manifest_field, str):
        msg = "ritebook.lock requires a portable requirements_file reference"
        raise InstallationPersistenceError(msg)
    try:
        recorded_manifest = require_portable_manifest_reference(manifest_field)
    except ValueError as err:
        msg = "ritebook.lock requires a portable requirements_file reference"
        raise InstallationPersistenceError(msg) from err
    manifest = Path(requirements_file).expanduser().resolve(strict=False)
    if recorded_manifest != manifest_reference_for(manifest, path):
        msg = "lockfile was recorded for a different requirements file; select the matching manifest or lockfile"
        raise LockfileManifestMismatchError(msg)
    issues = _parse_lock_issues(payload.get("issues"), path=path)
    skills = payload.get("skills")
    if not isinstance(skills, list):
        msg = f"ritebook.lock schema-v3 root is malformed: {path}"
        raise InstallationPersistenceError(msg)
    root = requirements_target_root(manifest)
    parsed_entries = tuple(
        _lock_owned_from_json(entry, position=position, path=path, root=root) for position, entry in enumerate(skills)
    )
    if len({entry.target_id for entry in parsed_entries}) != len(parsed_entries):
        msg = f"ritebook.lock contains duplicate target identities: {path}"
        raise InstallationPersistenceError(msg)
    return LandedLockfileSnapshot(
        requirements_file=recorded_manifest,
        digest=digest,
        entries=tuple(sorted(parsed_entries, key=lambda entry: entry.target_id)),
        issues=issues,
    )


def _owned_from_json(
    value: object,
    *,
    position: int,
    path: Path,
) -> OwnedInstallation:
    if not isinstance(value, dict):
        msg = f"installation ownership state is malformed: {path}"
        raise InstallationPersistenceError(msg)
    entry = cast("Mapping[object, object]", value)
    fields = set(entry)
    required = OWNERSHIP_ENTRY_FIELDS
    if not required.issubset(fields) or not fields.issubset(
        required | OPTIONAL_OWNERSHIP_ENTRY_FIELDS,
    ):
        msg = f"installation ownership state is malformed: {path}"
        raise InstallationPersistenceError(msg)
    try:
        source = _required_str(entry, "source")
        source_type = _required_str(entry, "source_type")
        _require_safe_source(source, source_type)
        owned = OwnedInstallation(
            workflow=_required_enum(entry, "workflow", InstallationWorkflow),
            requirement=_required_str(entry, "requirement"),
            index_name=_required_str(entry, "index_name"),
            skill_name=_required_str(entry, "skill_name"),
            target=_required_str(entry, "target"),
            target_id=_required_str(entry, "target_id"),
            canonical_target=_required_str(entry, "canonical_target"),
            source=source,
            source_type=source_type,
            source_revision=_required_str(entry, "source_revision"),
            source_branch=_required_str(entry, "source_branch"),
            index_digest=_required_str(entry, "index_digest"),
            index_schema_version=_required_int(entry, "index_schema_version"),
            skill_path=_required_str(entry, "skill_path"),
            skill_file=_required_str(entry, "skill_file"),
            installed_tree_digest=_required_str(entry, "installed_tree_digest"),
            desired=_required_bool(entry, "desired"),
            status=_required_enum(entry, "status", InstallationStatus),
            target_ref=_optional_str(entry, "target_ref"),
        )
    except (TypeError, ValueError) as err:
        msg = f"invalid ownership entry at position {position}: {err}"
        raise InstallationPersistenceError(msg) from err
    _require_owned_target_identity(owned)
    return owned


def _lock_owned_from_json(
    value: object,
    *,
    position: int,
    path: Path,
    root: Path,
) -> OwnedInstallation:
    if not isinstance(value, dict):
        msg = f"ritebook.lock skill entry at position {position} is malformed: {path}"
        raise InstallationPersistenceError(msg)
    entry = cast("Mapping[object, object]", value)
    fields = set(entry)
    if not LOCK_ENTRY_FIELDS.issubset(fields) or not fields.issubset(
        LOCK_ENTRY_FIELDS | OPTIONAL_LOCK_ENTRY_FIELDS,
    ):
        msg = f"ritebook.lock skill entry at position {position} is malformed: {path}"
        raise InstallationPersistenceError(msg)
    try:
        target = _required_str(entry, "target")
        normalized_target = require_portable_sync_target(target)
        target_id = _required_str(entry, "target_id")
        _require_matching_target_id(target_id, normalized_target)
        source = _required_str(entry, "source")
        source_type = _required_str(entry, "source_type")
        _require_portable_lock_source(source, source_type)
        desired = _required_bool(entry, "desired")
        return OwnedInstallation(
            workflow=InstallationWorkflow.SYNC,
            requirement=_required_str(entry, "requirement"),
            index_name=_required_str(entry, "index_name"),
            skill_name=_required_str(entry, "skill_name"),
            target=normalized_target,
            target_id=target_id,
            canonical_target=str(root / Path(*PurePosixPath(normalized_target).parts)),
            source=source,
            source_type=source_type,
            source_revision=_required_str(entry, "source_revision"),
            source_branch=_required_str(entry, "source_branch"),
            index_digest=_required_str(entry, "index_digest"),
            index_schema_version=_required_int(entry, "index_schema_version"),
            skill_path=_required_str(entry, "skill_path"),
            skill_file=_required_str(entry, "skill_file"),
            installed_tree_digest=_required_str(
                entry,
                "installed_tree_digest",
            ),
            desired=desired,
            status=require_lock_status(_required_str(entry, "status"), desired=desired),
            target_ref=_required_str(entry, "target_ref") if "target_ref" in entry else None,
        )
    except (InstallationPersistenceError, TypeError, ValueError) as err:
        msg = f"invalid ritebook.lock skill entry at position {position}: {err}"
        raise InstallationPersistenceError(msg) from err


def _parse_lock_issues(value: object, *, path: Path) -> tuple[ReconciliationIssue, ...]:
    if not isinstance(value, list):
        msg = f"ritebook.lock schema-v3 root is malformed: {path}"
        raise InstallationPersistenceError(msg)
    parsed: list[ReconciliationIssue] = []
    for issue in value:
        if not isinstance(issue, dict):
            msg = f"ritebook.lock issue entry is malformed: {path}"
            raise InstallationPersistenceError(msg)
        fields = set(issue)
        if not LOCK_ISSUE_FIELDS.issubset(fields) or not fields.issubset(
            LOCK_ISSUE_FIELDS | OPTIONAL_LOCK_ISSUE_FIELDS,
        ):
            msg = f"ritebook.lock issue entry is malformed: {path}"
            raise InstallationPersistenceError(msg)
        try:
            record = ReconciliationIssue(
                code=_required_str(issue, "code"),
                target=_required_str(issue, "target"),
                detail=_required_str(issue, "detail"),
                requirement=_required_str(issue, "requirement") if "requirement" in issue else None,
            )
            record.validate_lockfile_text()
            parsed.append(record)
        except ValueError as err:
            msg = f"ritebook.lock issue entry is malformed: {path}"
            raise InstallationPersistenceError(msg) from err
    return tuple(parsed)


def _require_matching_target_id(target_id: str, target: str) -> None:
    if target_id != sync_target_id(target):
        msg = "lockfile target_id does not match its portable target"
        raise ValueError(msg)


def _require_portable_lock_source(source: str, source_type: str) -> None:
    if source_type != "git_url":
        msg = (
            "ritebook.lock requires a portable Git URL source; register the index from a Git URL and rerun skills sync"
        )
        raise InstallationPersistenceError(msg)
    try:
        require_portable_git_url(source)
    except ValueError as err:
        msg = "ritebook.lock contains an unsafe Git source; register a portable Git URL and rerun skills sync"
        raise InstallationPersistenceError(msg) from err


def _ownership_entry_to_json(entry: OwnedInstallation) -> dict[str, object]:
    _require_safe_source(entry.source, entry.source_type)
    _require_owned_target_identity(entry)
    data = _common_entry_to_json(entry)
    data.update(
        {
            "workflow": entry.workflow.value,
            "canonical_target": entry.canonical_target,
        },
    )
    return data


def _lock_entry_to_json(entry: OwnedInstallation) -> dict[str, object]:
    try:
        require_lock_status(entry.status.value, desired=entry.desired)
    except ValueError as err:
        raise InstallationPersistenceError(str(err)) from err
    return _common_entry_to_json(entry)


def _common_entry_to_json(entry: OwnedInstallation) -> dict[str, object]:
    data: dict[str, object] = {
        "requirement": entry.requirement,
        "index_name": entry.index_name,
        "skill_name": entry.skill_name,
        "target": entry.target,
        "target_id": entry.target_id,
        "source": entry.source,
        "source_type": entry.source_type,
        "source_revision": entry.source_revision,
        "source_branch": entry.source_branch,
        "index_digest": entry.index_digest,
        "index_schema_version": entry.index_schema_version,
        "skill_path": entry.skill_path,
        "skill_file": entry.skill_file,
        "installed_tree_digest": entry.installed_tree_digest,
        "desired": entry.desired,
        "status": entry.status.value,
    }
    if entry.target_ref is not None:
        data["target_ref"] = entry.target_ref
    return data


def _issue_to_json(issue: ReconciliationIssue) -> dict[str, object]:
    try:
        issue.validate_lockfile_text()
    except ValueError as err:
        msg = "ritebook.lock issue contains unsafe text"
        raise InstallationPersistenceError(msg) from err
    data: dict[str, object] = {
        "code": issue.code,
        "target": issue.target,
        "detail": issue.detail,
    }
    if issue.requirement is not None:
        data["requirement"] = issue.requirement
    return data


def _required_str(entry: Mapping[object, object], field_name: str) -> str:
    value = entry.get(field_name)
    if not isinstance(value, str) or not value:
        msg = f"{field_name} must be a non-empty string"
        raise ValueError(msg)
    return value


def _required_enum[E: StrEnum](entry: Mapping[object, object], field_name: str, enum_type: type[E]) -> E:
    value = _required_str(entry, field_name)
    if value not in enum_type:
        msg = f"{field_name} has an unsupported value"
        raise ValueError(msg)
    return enum_type(value)


def _optional_str(entry: Mapping[object, object], field_name: str) -> str | None:
    value = entry.get(field_name)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        msg = f"{field_name} must be a non-empty string when present"
        raise ValueError(msg)
    return value


def _required_int(entry: Mapping[object, object], field_name: str) -> int:
    value = entry.get(field_name)
    if not isinstance(value, int) or isinstance(value, bool):
        msg = f"{field_name} must be an integer"
        raise TypeError(msg)
    return value


def _required_bool(entry: Mapping[object, object], field_name: str) -> bool:
    value = entry.get(field_name)
    if not isinstance(value, bool):
        msg = f"{field_name} must be a boolean"
        raise TypeError(msg)
    return value


def _require_safe_source(source: str, source_type: str) -> None:
    if source_type not in {"git_url", "local_git_repo"}:
        msg = "installation ownership state contains an unsupported source type"
        raise InstallationPersistenceError(msg)
    try:
        require_portable_text(source, field_name="Installation source")
        require_safe_persisted_source(source, source_type)
    except ValueError as err:
        msg = "installation state contains an unsafe Git source; reinstall it"
        raise InstallationPersistenceError(msg) from err


def _require_owned_target_identity(entry: OwnedInstallation) -> None:
    try:
        require_portable_text(entry.target, field_name="Installation target")
        require_portable_text(entry.canonical_target, field_name="Canonical install target path")
        expected = (
            direct_target_id(entry.canonical_target)
            if entry.workflow is InstallationWorkflow.DIRECT
            else sync_target_id(entry.target)
        )
    except ValueError as err:
        raise InstallationPersistenceError(str(err)) from err
    if expected != entry.target_id:
        msg = "installation ownership target_id does not match the recorded destination"
        raise InstallationPersistenceError(msg)


def _require_unique_ownership_targets(entries: tuple[OwnedInstallation, ...]) -> None:
    desired_targets = [entry.canonical_target for entry in entries if entry.desired]
    if len({entry.target_id for entry in entries}) != len(entries) or len(set(desired_targets)) != len(desired_targets):
        msg = "installation ownership state contains duplicate targets"
        raise InstallationPersistenceError(msg)


def _json_bytes(document: dict[str, object]) -> bytes:
    return f"{json.dumps(document, indent=2)}\n".encode()


def _bytes_digest(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"
