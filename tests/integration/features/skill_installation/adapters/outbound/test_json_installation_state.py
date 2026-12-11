import hashlib
import json
import os
import stat
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from ritebook.features.skill_installation.adapters.outbound import (
    JsonInstallationStateAdapter,
)
from ritebook.features.skill_installation.application.dtos import (
    InstallationStatus,
    InstallationWorkflow,
    OwnedInstallation,
)
from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
)
from tests.skill_installation_support import owned_installation


def test_json_installation_state_resolves_direct_and_sync_operation_paths(
    tmp_path: Path,
) -> None:
    adapter = JsonInstallationStateAdapter()
    direct_registry = tmp_path / "config" / "installations.json"
    requirements_file = tmp_path / "project" / "config" / "ritebook.toml"
    lockfile = tmp_path / "project" / "custom.lock"

    direct = adapter.direct_paths(str(direct_registry))
    sync = adapter.sync_paths(
        requirements_file=str(requirements_file),
        lockfile_path=str(lockfile),
    )

    assert direct.ownership_path == str(direct_registry)
    assert direct.lock_path == str(direct_registry.parent / "installation.lock")
    assert direct.journal_path == str(
        direct_registry.parent / "installation-transaction.json",
    )
    assert sync.lockfile_path == str(lockfile)


def test_json_installation_state_round_trips_strict_schema_v3_ownership(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".ritebook" / "installations.json"
    adapter = JsonInstallationStateAdapter()
    entries = (
        owned_installation(target=".agents/skills/zeta", skill_name="zeta"),
        owned_installation(target=".agents/skills/alpha", skill_name="alpha"),
    )

    state_file = adapter.ownership_file(entries, str(path))
    path.parent.mkdir(parents=True)
    path.write_bytes(state_file.content)
    path.chmod(0o600)

    result = adapter.read_ownership(str(path))
    payload = _read_json(path)

    assert result.entries == tuple(sorted(entries, key=lambda entry: entry.target_id))
    assert result.digest == _bytes_digest(state_file.content)
    assert payload["schema_version"] == 3
    assert payload["installations"][0]["source_branch"] == "refs/heads/main"
    assert [entry["target_id"] for entry in payload["installations"]] == sorted(entry.target_id for entry in entries)
    assert state_file.private is True
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_json_installation_state_does_not_restore_undesired_local_ownership(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".ritebook" / "installations.json"
    adapter = JsonInstallationStateAdapter()
    current = owned_installation(target=".agents/skills/current", skill_name="current")
    legacy_undesired = owned_installation(
        target=".agents/skills/removed",
        skill_name="removed",
        desired=False,
    )
    state_file = adapter.ownership_file((current, legacy_undesired), str(path))
    path.parent.mkdir(parents=True)
    path.write_bytes(state_file.content)

    result = adapter.read_ownership(str(path))

    assert [entry.skill_name for entry in result.entries] == ["current"]
    assert result.digest == _bytes_digest(state_file.content)


def test_json_installation_state_reads_missing_state_as_an_absent_snapshot(
    tmp_path: Path,
) -> None:
    path = tmp_path / "missing.json"

    snapshot = JsonInstallationStateAdapter().read_ownership(str(path))

    assert snapshot.entries == ()
    assert snapshot.digest is None


def test_json_installation_state_bootstraps_sync_ownership_from_schema_v3_lock(
    tmp_path: Path,
) -> None:
    requirements_file = tmp_path / "project" / "ritebook.toml"
    lockfile_path = requirements_file.parent / "ritebook.lock"
    entry = owned_installation(target=".agents/skills/code-review")
    state_file = JsonInstallationStateAdapter().lockfile(
        (entry,),
        (),
        str(lockfile_path),
        requirements_file="ritebook.toml",
    )
    lockfile_path.parent.mkdir(parents=True)
    lockfile_path.write_bytes(state_file.content)

    result = JsonInstallationStateAdapter().read_lockfile_ownership(
        str(lockfile_path),
        requirements_file=str(requirements_file),
    )

    assert result.entries == (
        OwnedInstallation(
            workflow=InstallationWorkflow.SYNC,
            requirement=entry.requirement,
            index_name=entry.index_name,
            skill_name=entry.skill_name,
            target=entry.target,
            target_id=entry.target_id,
            canonical_target=str(
                (requirements_file.parent / entry.target).resolve(strict=False),
            ),
            source=entry.source,
            source_type=entry.source_type,
            source_revision=entry.source_revision,
            source_branch=entry.source_branch,
            index_digest=entry.index_digest,
            index_schema_version=entry.index_schema_version,
            skill_path=entry.skill_path,
            skill_file=entry.skill_file,
            installed_tree_digest=entry.installed_tree_digest,
            desired=entry.desired,
            status=entry.status,
            target_ref=entry.target_ref,
        ),
    )
    assert result.digest == _bytes_digest(state_file.content)


def test_json_installation_state_does_not_bootstrap_undesired_lock_entries(
    tmp_path: Path,
) -> None:
    requirements_file = tmp_path / "project" / "ritebook.toml"
    lockfile_path = requirements_file.parent / "ritebook.lock"
    current = owned_installation(target=".agents/skills/current", skill_name="current")
    legacy_undesired = owned_installation(
        target=".agents/skills/removed",
        skill_name="removed",
        desired=False,
        status=InstallationStatus.RETAINED,
    )
    state_file = JsonInstallationStateAdapter().lockfile(
        (current, legacy_undesired),
        (),
        str(lockfile_path),
        requirements_file="ritebook.toml",
    )
    lockfile_path.parent.mkdir(parents=True)
    lockfile_path.write_bytes(state_file.content)

    result = JsonInstallationStateAdapter().read_lockfile_ownership(
        str(lockfile_path),
        requirements_file=str(requirements_file),
    )

    assert [entry.skill_name for entry in result.entries] == ["current"]
    assert result.digest == _bytes_digest(state_file.content)


def test_json_installation_state_rejects_nonregular_lockfile_before_opening_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lockfile = tmp_path / "ritebook.lock"
    os.mkfifo(lockfile)

    def reject_fifo_read(path: Path) -> bytes:
        pytest.fail(f"attempted a blocking read of {path.name}")

    monkeypatch.setattr(Path, "read_bytes", reject_fifo_read)

    with pytest.raises(InstallationPersistenceError, match="regular file"):
        JsonInstallationStateAdapter().read_lockfile_ownership(
            str(lockfile), requirements_file=str(tmp_path / "ritebook.toml")
        )
    assert lockfile.is_fifo()


def test_json_installation_state_rejects_non_directory_lockfile_parent(tmp_path: Path) -> None:
    parent = tmp_path / "not-a-directory"
    parent.write_text("preserve this file", encoding="utf-8")

    with pytest.raises(InstallationPersistenceError, match="safe path"):
        JsonInstallationStateAdapter().read_lockfile_ownership(
            str(parent / "ritebook.lock"), requirements_file=str(tmp_path / "ritebook.toml")
        )
    assert parent.read_text(encoding="utf-8") == "preserve this file"


@pytest.mark.parametrize("overrides", [{"requirement": None}, {"target": "/machine/skills/code-review"}])
def test_json_installation_state_rejects_malformed_lockfile_issues(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    lockfile = tmp_path / "ritebook.lock"
    lockfile.write_text(
        json.dumps(
            {
                "schema_version": 3,
                "requirements_file": "ritebook.toml",
                "state": "partial",
                "skills": [],
                "issues": [
                    {"code": "local-changes", "target": "code-review", "detail": "preserved", **overrides},
                ],
            }
        )
    )

    with pytest.raises(InstallationPersistenceError, match="issue entry is malformed"):
        JsonInstallationStateAdapter().read_lockfile_ownership(
            str(lockfile), requirements_file=str(tmp_path / "ritebook.toml")
        )


def test_json_installation_state_hashes_the_exact_bytes_it_parses(
    tmp_path: Path,
) -> None:
    path = tmp_path / "installations.json"
    content = b'{ "schema_version": 3, "installations": [] }\n'
    path.write_bytes(content)

    snapshot = JsonInstallationStateAdapter().read_ownership(str(path))

    assert snapshot.entries == ()
    assert snapshot.digest == _bytes_digest(content)


@pytest.mark.parametrize(
    "entry_override",
    [
        {
            "target": "../outside",
            "target_id": f"sha256:{hashlib.sha256(b'../outside').hexdigest()}",
        },
        {"target_id": f"sha256:{'e' * 64}"},
        {"source": "../local", "source_type": "local_git_repo"},
        {"source_type": "svn"},
        {"source": "not-a-git-locator"},
        {"skill_file": "skills/code-review/README.md"},
        {"skill_path": "other", "skill_file": "other/SKILL.md"},
        {"index_name": "other"},
        {"skill_name": "other"},
        {"target_ref": 4},
        {"target_ref": "not a nickname"},
        {"target_ref": None},
        {"desired": True, "status": "retained"},
        {"source_branch": None},
        {"unexpected": True},
    ],
)
def test_json_installation_state_rejects_unsafe_lock_bootstrap_entries(
    tmp_path: Path,
    entry_override: dict[str, object],
) -> None:
    requirements_file = tmp_path / "project" / "ritebook.toml"
    lockfile_path = requirements_file.parent / "ritebook.lock"
    entry = _lock_entry_json(owned_installation())
    entry.update(entry_override)
    lockfile_path.parent.mkdir(parents=True)
    lockfile_path.write_text(
        json.dumps(
            {
                "schema_version": 3,
                "requirements_file": "ritebook.toml",
                "state": "complete",
                "skills": [entry],
                "issues": [],
            },
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        InstallationPersistenceError,
        match=r"ritebook\.lock|target|source",
    ):
        JsonInstallationStateAdapter().read_lockfile_ownership(
            str(lockfile_path),
            requirements_file=str(requirements_file),
        )


@pytest.mark.parametrize(
    "scenario",
    [
        "legacy",
        "schema-v2",
        "unknown-root",
        "unknown-entry",
    ],
)
def test_json_installation_state_rejects_legacy_or_unknown_ownership_fields(
    tmp_path: Path,
    scenario: str,
) -> None:
    path = tmp_path / "installations.json"
    if scenario == "legacy":
        payload: dict[str, object] = {"schema_version": 1, "installations": []}
    elif scenario == "schema-v2":
        payload = {"schema_version": 2, "installations": []}
    elif scenario == "unknown-root":
        payload = {
            "schema_version": 3,
            "installations": [],
            "unexpected": True,
        }
    else:
        payload = {
            "schema_version": 3,
            "installations": [{**_owned_json(), "unexpected": True}],
        }
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        InstallationPersistenceError,
        match=r"schema version 3|malformed",
    ):
        JsonInstallationStateAdapter().read_ownership(str(path))


def test_json_installation_state_rejects_ownership_without_source_branch(
    tmp_path: Path,
) -> None:
    path = tmp_path / "installations.json"
    entry = _owned_json()
    del entry["source_branch"]
    path.write_text(
        json.dumps({"schema_version": 3, "installations": [entry]}),
        encoding="utf-8",
    )

    with pytest.raises(InstallationPersistenceError, match="malformed"):
        JsonInstallationStateAdapter().read_ownership(str(path))


@pytest.mark.parametrize(
    ("source_type", "source"),
    [
        ("git_url", "git@example.com:company/skills.git"),
        ("local_git_repo", "/local/company skills"),
        ("local_git_repo", "../company-skills"),
    ],
)
def test_direct_ownership_reads_historical_bound_locators(tmp_path: Path, source_type: str, source: str) -> None:
    record = _direct_owned_json()
    path = tmp_path / "installations.json"
    record.update(source_type=source_type, source=source)
    path.write_text(json.dumps({"schema_version": 3, "installations": [record]}))
    result = JsonInstallationStateAdapter().read_ownership(str(path))
    assert result.entries[0].source_type == source_type
    assert result.entries[0].source == source


@pytest.mark.parametrize(
    "change",
    [
        {"target_id": f"sha256:{'e' * 64}"},
        {"canonical_target": "relative/skill", "target_id": f"sha256:{hashlib.sha256(b'relative/skill').hexdigest()}"},
        {
            "canonical_target": "/project/a/../skill",
            "target_id": f"sha256:{hashlib.sha256(b'/project/a/../skill').hexdigest()}",
        },
        {"source_type": "unknown"},
    ],
)
def test_direct_ownership_rejects_invalid_identity_before_use(tmp_path: Path, change: dict[str, object]) -> None:
    record = {**_direct_owned_json(), **change}
    path = tmp_path / "installations.json"
    original = json.dumps({"schema_version": 3, "installations": [record]}).encode()
    path.write_bytes(original)
    with pytest.raises(InstallationPersistenceError):
        JsonInstallationStateAdapter().read_ownership(str(path))
    assert path.read_bytes() == original


@pytest.mark.parametrize("field", ["source", "target", "canonical_target"])
@pytest.mark.parametrize("character", ["\n", "\x7f", "\x85", "\ud800"])
def test_ownership_rejects_nonportable_path_text_at_both_boundaries(
    tmp_path: Path,
    field: str,
    character: str,
) -> None:
    entry = owned_installation()
    record = _owned_json()
    # Historical sync entries bind the portable target, not the canonical path.
    # A direct entry binds the canonical path, not the display target.
    if field == "target":
        entry = replace(
            entry, workflow=InstallationWorkflow.DIRECT, target_id=_bytes_digest(entry.canonical_target.encode())
        )
        record = _direct_owned_json()
    value = f"{record[field]}{character}private-path-value"
    record[field] = value
    path = tmp_path / "installations.json"
    path.write_text(json.dumps({"schema_version": 3, "installations": [record]}), encoding="utf-8")
    adapter = JsonInstallationStateAdapter()

    with pytest.raises(InstallationPersistenceError) as read_error:
        adapter.read_ownership(str(path))
    with pytest.raises(InstallationPersistenceError) as write_error:
        adapter.ownership_file((replace(entry, **{field: value}),), str(path))

    assert "private-path-value" not in str(read_error.value)
    assert "private-path-value" not in str(write_error.value)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("workflow", "private-fixture-value"),
        ("status", "private-fixture-value"),
        ("index_schema_version", 9876543210123456789),
        ("requirement", "platform-skills/private fixture value"),
        ("requirement", "platform-skills/private-fixture-value"),
    ],
)
def test_direct_ownership_does_not_echo_invalid_metadata(tmp_path: Path, field: str, value: str | int) -> None:
    record = {**_direct_owned_json(), field: value}
    path = tmp_path / "installations.json"
    path.write_text(json.dumps({"schema_version": 3, "installations": [record]}), encoding="utf-8")

    with pytest.raises(InstallationPersistenceError, match="invalid ownership entry") as failure:
        JsonInstallationStateAdapter().read_ownership(str(path))

    assert str(value).split("/")[-1] not in str(failure.value)


def test_ownership_rejects_two_workflows_claiming_the_same_canonical_directory(tmp_path: Path) -> None:
    path = tmp_path / "installations.json"
    records = [_owned_json(), _direct_owned_json()]
    path.write_text(json.dumps({"schema_version": 3, "installations": records}))
    with pytest.raises(InstallationPersistenceError, match="duplicate targets"):
        JsonInstallationStateAdapter().read_ownership(str(path))


def _direct_owned_json() -> dict[str, object]:
    entry = _owned_json()
    canonical = str(entry["canonical_target"])
    return {**entry, "workflow": "direct", "target_id": _bytes_digest(canonical.encode())}


def _owned_json() -> dict[str, object]:
    entry = owned_installation()
    return {
        "workflow": entry.workflow.value,
        "requirement": entry.requirement,
        "index_name": entry.index_name,
        "skill_name": entry.skill_name,
        "target": entry.target,
        "target_id": entry.target_id,
        "canonical_target": entry.canonical_target,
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
        "target_ref": entry.target_ref,
    }


def _lock_entry_json(entry: OwnedInstallation) -> dict[str, object]:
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


def _bytes_digest(value: bytes) -> str:
    return f"sha256:{hashlib.sha256(value).hexdigest()}"


def _read_json(path: Path) -> dict[str, Any]:
    return cast("dict[str, Any]", json.loads(path.read_text(encoding="utf-8")))
