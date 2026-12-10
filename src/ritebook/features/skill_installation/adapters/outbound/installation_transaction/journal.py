"""Validate schema-v1 recovery locations before any filesystem mutation."""

import re
from pathlib import Path
from typing import cast

from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import (
    absolute_path,
    installation_backup_path,
    paths_overlap,
    require_unprotected_install_target,
)
from ritebook.features.skill_installation.application.errors import InstallationPersistenceError, UnsafeInstallPathError
from ritebook.shared_kernel.strict_json import parse_strict_json_bytes
from ritebook.shared_kernel.text_safety import require_portable_text

_JOURNAL_FIELDS = {"schema_version", "transaction_id", "phase", "transaction_root", "mutations", "state_files"}
_MUTATION_FIELDS = {"kind", "target_path", "backup_path", "had_prior"}
_STATE_FIELDS = {"path", "backup_path", "had_prior", "candidate_digest", "private"}


def parse_journal(content: bytes, path: Path, *, lock_path: Path, ownership_path: Path) -> dict[str, object]:
    """Validate all records and bind their artifact paths to the held operation lock."""
    try:
        return _validated_document(content, path, lock_path=lock_path, ownership_path=ownership_path)
    except (ValueError, UnsafeInstallPathError) as err:
        msg = f"invalid installation recovery journal; inspect the retained journal at {path}"
        raise InstallationPersistenceError(msg) from err


def _validated_document(content: bytes, path: Path, *, lock_path: Path, ownership_path: Path) -> dict[str, object]:
    payload = parse_strict_json_bytes(content)
    if not isinstance(payload, dict) or set(payload) != _JOURNAL_FIELDS:
        raise ValueError
    document = cast("dict[str, object]", payload)
    identifier = document["transaction_id"]
    if (
        type(document["schema_version"]) is not int
        or document["schema_version"] != 1
        or not isinstance(identifier, str)
        or not re.fullmatch(r"[a-f0-9]{32}", identifier)
        or document["phase"] not in ("prepared", "targets_applied", "preparing_state", "state_committed", "rolled_back")
    ):
        raise ValueError
    root = path.parent / "transactions" / identifier
    if _absolute_record_path(document["transaction_root"]) != root:
        raise ValueError
    mutations = _records(document["mutations"], _MUTATION_FIELDS)
    states = _records(document["state_files"], _STATE_FIELDS)
    if document["phase"] == "state_committed" and not states:
        raise ValueError
    if len(mutations) != 1 or len(states) > 1:
        raise ValueError
    reserved = {path, lock_path, root.parent, ownership_path}
    targets = _validate_mutations(mutations, reserved, identifier)
    destinations: set[Path] = set()
    for position, state in enumerate(states):
        destination = _absolute_record_path(state["path"])
        digest = state["candidate_digest"]
        if (
            _absolute_record_path(state["backup_path"]) != root / "state" / str(position) / "previous"
            or type(state["had_prior"]) is not bool
            or type(state["private"]) is not bool
            or not isinstance(digest, str)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
            or any(paths_overlap(destination, other) for other in (path, lock_path, root.parent))
            or destination in destinations
            or any(paths_overlap(destination, target) for target in targets)
            or destination.parent != ownership_path.parent
            or not state["private"]
        ):
            raise ValueError
        destinations.add(destination)
    return document


def _validate_mutations(mutations: list[dict[str, object]], reserved: set[Path], identifier: str) -> set[Path]:
    targets: set[Path] = set()
    for mutation in mutations:
        target = _absolute_record_path(mutation["target_path"])
        backup = _absolute_record_path(mutation["backup_path"])
        require_unprotected_install_target(target)
        # Existing v1 journals use target-prefixed names and must remain recoverable.
        legacy_backup = target.with_name(f".{target.name}.ritebook-{identifier}.previous")
        if (
            mutation["kind"] != "replace"
            or type(mutation["had_prior"]) is not bool
            or paths_overlap(backup, target)
            or backup not in (installation_backup_path(target, identifier), legacy_backup)
            or any(paths_overlap(target, other) or paths_overlap(backup, other) for other in reserved | targets)
        ):
            raise ValueError
        targets.add(target)
    return targets


def _absolute_record_path(value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError
    require_portable_text(value, field_name="Installation transaction path")
    path = Path(value)
    if not path.is_absolute() or path == Path(path.anchor) or str(absolute_path(path)) != value:
        raise ValueError
    return path


def _records(value: object, required: set[str]) -> list[dict[str, object]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) and set(item) == required for item in value):
        raise ValueError
    return cast("list[dict[str, object]]", value)
