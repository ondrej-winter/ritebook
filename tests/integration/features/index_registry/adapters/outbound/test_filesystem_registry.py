import json
import os
import stat
from dataclasses import replace
from pathlib import Path
from typing import TextIO

import pytest

from ritebook.features.index_registry.adapters.outbound.filesystem_registry import (
    FilesystemIndexRegistry,
)
from ritebook.features.index_registry.adapters.outbound.index_cache import FilesystemIndexCache
from ritebook.features.index_registry.application.dtos import (
    AliasOrigin,
    IndexSourceType,
    RecoverableIndex,
    RegisteredIndex,
)
from ritebook.features.index_registry.application.errors import (
    IndexRegistryBusyError,
    IndexRegistryPersistenceError,
)

SOURCE_REVISION = "a" * 40
INDEX_DIGEST = f"sha256:{'b' * 64}"


def test_filesystem_registry_reads_missing_registry_as_empty(tmp_path: Path) -> None:
    registry = FilesystemIndexRegistry()

    assert registry.get("company-skills", str(tmp_path / "indexes.json")) is None
    assert registry.list(str(tmp_path / "missing" / "indexes.json")) == ()
    assert list(tmp_path.iterdir()) == []


def test_registry_refuses_a_fifo_without_reading_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "indexes.json"
    os.mkfifo(path)

    def fail_before_blocking(_path: Path, **_kwargs: object) -> str:
        pytest.fail("must reject a non-regular registry before reading its content")

    monkeypatch.setattr(Path, "read_text", fail_before_blocking)
    with pytest.raises(IndexRegistryPersistenceError, match="unable to read index registry"):
        FilesystemIndexRegistry().list(str(path))


def test_filesystem_registry_rejects_schema_v1_without_migration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "indexes.json"
    path.write_text('{"schema_version": 1, "indexes": []}\n', encoding="utf-8")

    with pytest.raises(IndexRegistryPersistenceError, match="schema version 2"):
        FilesystemIndexRegistry().list(str(path))


@pytest.mark.parametrize(
    "entries",
    [
        [{"name": "alpha", "source": "https://user:sentinel-secret@example.com/skills.git", "source_type": "git_url"}],
        [{"name": "alpha", "source": "relative-checkout", "source_type": "git_url"}],
        [{"name": "alpha", "source": "https:///missing-host.git", "source_type": "git_url"}],
        [{"name": "alpha", "source": "unsupported::opaque-locator", "source_type": "git_url"}],
        [{"name": "../outside", "source": "git@example.com:skills.git", "source_type": "git_url"}],
        [{"name": "alpha", "source": "git@example.com:skills.git", "source_type": "unknown"}],
        [{"name": "alpha", "source": 1, "source_type": "git_url"}],
        [None],
        [{"name": "alpha", "source": "git@example.com:skills.git", "source_type": "git_url"}] * 2,
    ],
)
def test_recovery_rejects_unsafe_or_ambiguous_registrations_without_writing(
    tmp_path: Path,
    entries: list[object],
) -> None:
    path = tmp_path / "indexes.json"
    original = json.dumps({"schema_version": 1, "indexes": entries}).encode()
    path.write_bytes(original)

    with (
        pytest.raises(IndexRegistryPersistenceError) as error,
        FilesystemIndexRegistry().recovery_transaction(str(path)),
    ):
        pytest.fail("invalid registrations must fail before opening the transaction")

    assert "sentinel-secret" not in str(error.value)
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "source",
    [
        "file:///var/git/skills.git",
        "file://LOCALHOST/var/git/skills.git",
        "git+ssh://git.example.com:8022/skills.git",
        "https://git.example.com/skills.git?parameter=value#fragment",
        "git@git.example.com:tools/skills.git",
        "x:/tools/skills.git",
    ],
)
def test_registry_round_trips_supported_git_url_spellings(tmp_path: Path, source: str) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    binding = replace(entry(), source=source)

    registry.upsert(binding, str(path))

    assert registry.list(str(path)) == (binding,)


def test_registry_rejects_mislabeled_sources_on_read_and_write(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    invalid_source = "relative-checkout"
    registry.upsert(entry(), str(path))
    original = path.read_bytes()

    with pytest.raises(IndexRegistryPersistenceError, match="unsafe Git source"):
        registry.upsert(replace(entry(), source=invalid_source), str(path))

    assert path.read_bytes() == original
    payload = json.loads(original)
    payload["indexes"][0]["source"] = invalid_source
    path.write_text(json.dumps(payload))
    with pytest.raises(IndexRegistryPersistenceError, match="unsafe Git source"):
        registry.list(str(path))


def test_recovery_commit_failure_preserves_legacy_registration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "indexes.json"
    original = json.dumps(
        {
            "schema_version": 1,
            "indexes": [
                {
                    "name": "company-skills",
                    "source": "git@example.com:skills.git",
                    "source_type": "git_url",
                }
            ],
        }
    ).encode()
    path.write_bytes(original)

    def fail_replace(_source: Path, _destination: Path) -> None:
        message = "injected registry commit failure"
        raise OSError(message)

    with FilesystemIndexRegistry().recovery_transaction(str(path)) as transaction:
        monkeypatch.setattr(Path, "replace", fail_replace)
        with pytest.raises(IndexRegistryPersistenceError):
            transaction.upsert(entry())
        assert path.read_bytes() == original
        assert transaction.get("company-skills") is not None


def test_recovery_does_not_relax_malformed_current_schema(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    original = b'{"schema_version":2,"indexes":[{"name":"alpha","source":"git@example.com:skills.git"}]}'
    path.write_bytes(original)

    with (
        pytest.raises(IndexRegistryPersistenceError),
        FilesystemIndexRegistry().recovery_transaction(str(path)),
    ):
        pytest.fail("current-schema validation must remain strict")

    assert path.read_bytes() == original


def test_current_registry_rejects_duplicate_aliases_before_opening_a_writer(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))
    payload = json.loads(path.read_bytes())
    payload["indexes"].append({**payload["indexes"][0], "skill_count": 2})
    original = json.dumps(payload).encode()
    path.write_bytes(original)
    with (
        pytest.raises(IndexRegistryPersistenceError, match="duplicate aliases"),
        registry.recovery_transaction(str(path)),
    ):
        pytest.fail("duplicate aliases opened a registry transaction")
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "change",
    [
        {"source_type": "local_git_repo", "source": "checkout", "source_cache_path": None},
        {"source_cache_path": "cache/git/clone"},
        {"cached_index_path": "cache/index.json"},
    ],
)
def test_registry_refuses_ambiguous_stored_paths(tmp_path: Path, change: dict[str, object]) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))
    payload = json.loads(path.read_bytes())
    payload["indexes"][0].update(change)
    original = json.dumps(payload).encode()
    path.write_bytes(original)
    with pytest.raises(IndexRegistryPersistenceError, match="absolute"):
        registry.list(str(path))
    assert path.read_bytes() == original


@pytest.mark.parametrize("field", ["added_at", "updated_at"])
def test_registry_refuses_malformed_timestamps_without_echoing_input(tmp_path: Path, field: str) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))
    payload = json.loads(path.read_bytes())
    payload["indexes"][0][field] = "2026-07-08T18:00:00Z\nuntrusted-timestamp-value"
    path.write_text(json.dumps(payload))
    with pytest.raises(IndexRegistryPersistenceError) as error:
        registry.list(str(path))
    assert "untrusted-timestamp-value" not in str(error.value)


def test_recovery_ignores_all_legacy_fields_except_source_registration(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))
    payload = json.loads(path.read_bytes())
    payload["schema_version"] = 1
    payload["indexes"][0]["source_branch"] = "invalid legacy branch"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with registry.recovery_transaction(str(path)) as transaction:
        assert transaction.get("company-skills") == RecoverableIndex(
            name="company-skills",
            source="git@example.com:company/skills.git",
            source_type=IndexSourceType.GIT_URL,
        )


def test_filesystem_registry_writes_deterministic_entries(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()

    registry.upsert(entry(name="zeta-skills"), str(path))
    registry.upsert(entry(name="alpha-skills"), str(path))

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert [item["name"] for item in payload["indexes"]] == [
        "alpha-skills",
        "zeta-skills",
    ]
    assert registry.get("alpha-skills", str(path)) == entry(name="alpha-skills")
    assert payload["indexes"][0]["source_revision"] == SOURCE_REVISION
    assert payload["indexes"][0]["index_digest"] == INDEX_DIGEST
    assert payload["indexes"][0]["alias_origin"] == "explicit"
    assert payload["schema_version"] == 2
    assert payload["indexes"][0]["source_branch"] == "refs/heads/main"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_filesystem_registry_lists_entries_in_deterministic_order(
    tmp_path: Path,
) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()

    registry.upsert(entry(name="zeta-skills"), str(path))
    registry.upsert(entry(name="alpha-skills"), str(path))

    assert registry.list(str(path)) == (
        entry(name="alpha-skills"),
        entry(name="zeta-skills"),
    )


def test_filesystem_registry_preserves_unrelated_entries(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()

    registry.upsert(entry(name="alpha-skills", skill_count=1), str(path))
    registry.upsert(entry(name="zeta-skills", skill_count=2), str(path))

    alpha_entry = registry.get("alpha-skills", str(path))
    zeta_entry = registry.get("zeta-skills", str(path))

    assert alpha_entry is not None
    assert zeta_entry is not None
    assert alpha_entry.skill_count == 1
    assert zeta_entry.skill_count == 2


def test_short_registry_write_preserves_the_previous_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(skill_count=1), str(path))
    before = path.read_bytes()
    open_descriptor = os.fdopen

    def open_with_short_write(
        descriptor: int, mode: str = "r", *, encoding: str | None = None, closefd: bool = True
    ) -> TextIO:
        stream = open_descriptor(descriptor, mode, encoding=encoding, closefd=closefd)
        if mode == "w":
            write = stream.write
            monkeypatch.setattr(stream, "write", lambda content: write(content[:-16]))
        return stream

    monkeypatch.setattr(os, "fdopen", open_with_short_write)
    with pytest.raises(IndexRegistryPersistenceError, match="unable to write"):
        registry.upsert(entry(skill_count=2), str(path))

    assert path.read_bytes() == before
    assert not list(tmp_path.glob(".indexes.json.ritebook-*.tmp"))


def test_filesystem_registry_write_transaction_preserves_unrelated_entries(
    tmp_path: Path,
) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(name="alpha-skills", skill_count=1), str(path))

    with registry.write_transaction(str(path)) as transaction:
        assert transaction.get("alpha-skills") == entry(
            name="alpha-skills",
            skill_count=1,
        )
        transaction.upsert(entry(name="zeta-skills", skill_count=2))

    assert registry.list(str(path)) == (
        entry(name="alpha-skills", skill_count=1),
        entry(name="zeta-skills", skill_count=2),
    )


def test_filesystem_registry_read_fails_when_writer_holds_lock(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    writer = FilesystemIndexRegistry(lock_timeout_seconds=0.01)
    reader = FilesystemIndexRegistry(lock_timeout_seconds=0.01)

    with (
        writer.write_transaction(str(path)),
        pytest.raises(IndexRegistryBusyError, match="already running"),
    ):
        reader.list(str(path))


def test_filesystem_registry_rejects_schema_v2_entry_without_alias_origin(
    tmp_path: Path,
) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))
    payload = json.loads(path.read_text(encoding="utf-8"))
    del payload["indexes"][0]["alias_origin"]
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(IndexRegistryPersistenceError, match="malformed"):
        registry.get("company-skills", str(path))


def test_registry_update_through_an_alias_keeps_one_registry(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    alias = tmp_path / "alias.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(skill_count=1), str(path))
    alias.symlink_to(path)

    registry.upsert(entry(skill_count=2), str(alias))

    assert alias.is_symlink()
    assert registry.list(str(path)) == (entry(skill_count=2),)
    assert registry.list(str(alias)) == registry.list(str(path))
    assert list(tmp_path.glob("*.lock")) == [path.with_suffix(".json.lock")]


def test_registry_alias_coordinates_with_the_same_writer(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    alias = tmp_path / "alias.json"
    registry = FilesystemIndexRegistry(lock_timeout_seconds=0)
    registry.upsert(entry(), str(path))
    alias.symlink_to(path)

    with registry.write_transaction(str(path)), pytest.raises(IndexRegistryBusyError, match="already running"):
        registry.list(str(alias))


def test_registry_and_cache_use_existing_on_disk_spelling(tmp_path: Path) -> None:
    directory = tmp_path / "Configuration"
    path = directory / "Indexes.json"
    alias = tmp_path / "configuration" / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(skill_count=1), str(path))
    if not alias.exists():
        pytest.skip("requires a case-insensitive filesystem")

    registry.upsert(entry(skill_count=2), str(alias))

    assert {candidate.name for candidate in directory.iterdir()} == {"Indexes.json", "Indexes.json.lock"}
    assert registry.list(str(path)) == (entry(skill_count=2),)
    cache = FilesystemIndexCache()
    settings = {"name": "company-skills", "index_digest": INDEX_DIGEST, "cache_root": str(tmp_path)}
    assert cache.cached_index_path(registry_path=str(alias), **settings) == cache.cached_index_path(
        registry_path=str(path), **settings
    )


def test_filesystem_registry_recovers_abandoned_temporary_file(tmp_path: Path) -> None:
    path = tmp_path / "indexes.json"
    abandoned = tmp_path / f".indexes.json.ritebook-{'a' * 32}.tmp"
    abandoned.write_text("partial", encoding="utf-8")
    unrelated = tmp_path / f".indexes.json.{'d' * 32}.tmp"
    unrelated.write_text("keep", encoding="utf-8")

    FilesystemIndexRegistry().upsert(entry(), str(path))

    assert path.is_file()
    assert not abandoned.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"


def test_registry_write_continues_if_abandoned_temp_cannot_be_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "indexes.json"
    blocked = tmp_path / f".indexes.json.ritebook-{'b' * 32}.tmp"
    blocked.write_text("partial", encoding="utf-8")
    removable = tmp_path / f".indexes.json.ritebook-{'c' * 32}.tmp"
    removable.write_text("partial", encoding="utf-8")
    unlink = Path.unlink

    def deny_cleanup(candidate: Path, *, missing_ok: bool = False) -> None:
        if candidate == blocked:
            msg = "injected cleanup permission error"
            raise PermissionError(msg)
        unlink(candidate, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", deny_cleanup)
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))

    assert registry.list(str(path)) == (entry(),)
    assert blocked.is_file()
    assert not removable.exists()


def test_filesystem_registry_replace_failure_preserves_previous_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(skill_count=1), str(path))
    previous_content = path.read_text(encoding="utf-8")

    def fail_replace(_source: Path, _destination: Path) -> None:
        message = "injected registry replace failure"
        raise OSError(message)

    monkeypatch.setattr(Path, "replace", fail_replace)

    with pytest.raises(IndexRegistryPersistenceError, match="unable to write"):
        registry.upsert(entry(skill_count=2), str(path))

    assert path.read_text(encoding="utf-8") == previous_content
    assert list(tmp_path.glob(".indexes.json.*.tmp")) == []


@pytest.mark.parametrize("missing_field", ["source_revision", "source_branch", "index_digest"])
def test_filesystem_registry_rejects_legacy_entries_without_provenance(
    tmp_path: Path,
    missing_field: str,
) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))
    payload = json.loads(path.read_text(encoding="utf-8"))
    del payload["indexes"][0][missing_field]
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        IndexRegistryPersistenceError,
        match="indexes add",
    ):
        registry.get("company-skills", str(path))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", 123),
        ("source_revision", int("1" * 40)),
        ("skill_count", 1.5),
        ("source_schema_version", True),
        ("skill_count", "12"),
        ("source", "git@example.test:some\nrepo"),
        ("cached_index_path", "/cache/some\nindex"),
        ("source_cache_path", "/cache/\ud800repo"),
    ],
)
def test_registry_rejects_mistyped_or_nonportable_persisted_metadata(tmp_path: Path, field: str, value: object) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))
    payload = json.loads(path.read_bytes())
    payload["indexes"][0][field] = value
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(IndexRegistryPersistenceError):
        registry.list(str(path))


def test_filesystem_registry_rejects_credential_bearing_persisted_source(
    tmp_path: Path,
) -> None:
    path = tmp_path / "indexes.json"
    registry = FilesystemIndexRegistry()
    registry.upsert(entry(), str(path))
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["indexes"][0]["source"] = "https://user:sentinel-secret@example.com/company/skills.git"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(IndexRegistryPersistenceError) as exc_info:
        registry.get("company-skills", str(path))

    assert "unsafe Git source" in str(exc_info.value)
    assert "sentinel-secret" not in str(exc_info.value)


def entry(
    *,
    name: str = "company-skills",
    published_name: str = "company-skills",
    alias_origin: AliasOrigin = AliasOrigin.EXPLICIT,
    skill_count: int = 1,
) -> RegisteredIndex:
    return RegisteredIndex(
        name=name,
        published_name=published_name,
        alias_origin=alias_origin,
        source="git@example.com:company/skills.git",
        source_type=IndexSourceType.GIT_URL,
        source_revision=SOURCE_REVISION,
        source_branch="refs/heads/main",
        index_digest=INDEX_DIGEST,
        source_cache_path="/cache/git/source-id",
        cached_index_path=f"/cache/indexes/{name}/ritebook-index.json",
        source_schema_version=1,
        skill_count=skill_count,
        added_at="2026-07-08T18:00:00Z",
        updated_at="2026-07-08T18:00:00Z",
    )
