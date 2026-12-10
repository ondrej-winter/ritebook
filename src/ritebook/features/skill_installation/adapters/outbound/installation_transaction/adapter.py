"""Lock, journal, mutate, commit, and recover installation transactions."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
import uuid
from contextlib import AbstractContextManager, contextmanager, suppress
from pathlib import Path
from typing import IO, TYPE_CHECKING, Protocol, cast

from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import (
    absolute_path,
    entry_metadata,
    installation_backup_path,
    open_verified_directory,
    paths_overlap,
    rename_entry,
    require_directory_identity,
    require_unprotected_install_target,
    same_directory,
    sync_directory_descriptor,
)
from ritebook.features.skill_installation.application.errors import (
    InstallationBusyError,
    InstallationPersistenceError,
    UnsafeInstallPathError,
)

from .journal import parse_journal
from .state_files import create_state_backup, read_regular_file, remove_state_entry, write_regular_file
from .target_evidence import TargetEvidence, evidence_path, inspect_tree
from .target_recovery import recover_targets

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from ritebook.features.skill_installation.application.dtos import (
        GeneratedStateFile,
        StagedSkillTree,
        TargetInspection,
    )


class StateWriter(Protocol):
    """Write one generated-state file with explicit privacy semantics."""

    def __call__(self, path: Path, content: bytes, *, private: bool) -> None:
        """Persist one complete state-file candidate."""


try:
    import fcntl
except ImportError:  # pragma: no cover - POSIX is required by the current contract.
    fcntl = None  # type: ignore[assignment]

JOURNAL_SCHEMA_VERSION = 1


class FilesystemInstallationTransactionAdapter:
    """Coordinate exclusive, recoverable filesystem installation transactions."""

    def __init__(
        self,
        *,
        lock_timeout_seconds: float = 5.0,
        state_writer: StateWriter | None = None,
    ) -> None:
        """Initialize a bounded exclusive-lock timeout."""
        if lock_timeout_seconds < 0:
            msg = "Installation lock timeout must not be negative."
            raise ValueError(msg)
        self._lock_timeout_seconds = lock_timeout_seconds
        self._state_writer = state_writer or write_regular_file

    def open(
        self,
        *,
        lock_path: str,
        journal_path: str,
        ownership_path: str | None = None,
    ) -> AbstractContextManager[FilesystemInstallationTransaction]:
        """Acquire the operation lock, recover prior work, and open a transaction."""
        return self._open(lock_path=lock_path, journal_path=journal_path, ownership_path=ownership_path)

    @contextmanager
    def _open(
        self,
        *,
        lock_path: str,
        journal_path: str,
        ownership_path: str | None,
    ) -> Generator[FilesystemInstallationTransaction]:
        lock_file = absolute_path(Path(lock_path))
        journal = absolute_path(Path(journal_path))
        ownership = absolute_path(Path(ownership_path)) if ownership_path is not None else None
        if ownership is not None and (ownership in {lock_file, journal} or ownership.parent != journal.parent):
            msg = "installation registry must be distinct from the operation lock and journal"
            raise InstallationPersistenceError(msg)
        lock = _acquire_lock(
            lock_file,
            timeout_seconds=self._lock_timeout_seconds,
        )
        try:
            _recover_interrupted_transaction(
                journal,
                lock_path=lock_file,
                ownership_path=ownership or journal.with_name("installations.json"),
                state_writer=self._state_writer,
            )
            transaction = FilesystemInstallationTransaction(
                journal_path=journal,
                lock_path=lock_file,
                ownership_path=ownership,
                state_writer=self._state_writer,
            )
            try:
                yield transaction
            except BaseException:
                transaction.rollback()
                raise
            else:
                transaction.finish()
        except OSError as err:
            msg = f"installation transaction I/O failed; inspect the installation state and journal at {journal}"
            raise InstallationPersistenceError(msg) from err
        finally:
            _release_lock(lock)


class FilesystemInstallationTransaction:
    """One locked set of target mutations and generated-state writes."""

    def __init__(
        self, *, journal_path: Path, lock_path: Path, ownership_path: Path | None, state_writer: StateWriter
    ) -> None:
        """Initialize an empty lazy journal."""
        self._journal_path = journal_path
        self._lock_path = lock_path
        self._ownership_path = ownership_path
        self._transaction_id = uuid.uuid4().hex
        self._transaction_root = journal_path.parent / "transactions" / self._transaction_id
        self._phase = "prepared"
        self._mutations: list[dict[str, object]] = []
        self._applied_mutations: list[dict[str, object]] = []
        self._evidence_count = 0
        self._state_files: list[dict[str, object]] = []
        self._attempted_state_writes: list[dict[str, object]] = []
        self._verified_directories: dict[Path, int] = {}
        self._state_committed = False
        self._finished = False
        self._state_writer = state_writer

    def validate_target(self, target_path: str) -> None:
        """Reject unsafe or reserved targets before staging creates directories."""
        self._require_disjoint_from_state(_require_safe_mutation_target(Path(target_path)))

    def replace_tree(
        self,
        *,
        staged_tree: StagedSkillTree,
        inspection: TargetInspection,
    ) -> None:
        """Replace or create a target while retaining its prior tree for rollback."""
        staged = absolute_path(Path(staged_tree.staged_path))
        target = _require_safe_mutation_target(Path(inspection.canonical_target))
        self._require_disjoint_from_state(target)
        with (
            open_verified_directory(
                target.parent,
                create=True,
                label=f"target parent for {target}",
            ) as target_parent_fd,
            open_verified_directory(
                staged.parent,
                create=False,
                label=f"staging parent for {staged}",
            ) as staged_parent_fd,
        ):
            proof = _capture_evidence(target_parent_fd, target, staged_parent_fd, staged, inspection)
            if proof.candidate.digest != staged_tree.installed_tree_digest:
                msg = "installation candidate changed after staging"
                raise InstallationPersistenceError(msg)
            exists = proof.prior is not None

            backup = installation_backup_path(target, self._transaction_id)
            if entry_metadata(target_parent_fd, backup.name) is not None:
                msg = "installation backup already exists; inspect it before retrying"
                raise InstallationPersistenceError(msg)
            mutation: dict[str, object] = {
                "kind": "replace",
                "target_path": str(target),
                "backup_path": str(backup),
                "had_prior": exists,
            }
            self._mutations.append(mutation)
            self._phase = "targets_applied"
            self._remember_directory(target.parent, target_parent_fd)
            self._write_journal()
            proof.persist(self._transaction_root, len(self._mutations) - 1, target)
            self._evidence_count += 1
            require_directory_identity(target.parent, target_parent_fd)
            require_directory_identity(staged.parent, staged_parent_fd)
            self._require_disjoint_from_state(target)
            if (
                inspect_tree(target_parent_fd, target) != proof.prior
                or inspect_tree(staged_parent_fd, staged) != proof.candidate
            ):
                msg = "installation tree changed before placement"
                raise InstallationPersistenceError(msg)
            try:
                if exists:
                    rename_entry(
                        target_parent_fd,
                        target.name,
                        target_parent_fd,
                        backup.name,
                    )
                    self._applied_mutations.append(mutation)
                    sync_directory_descriptor(target_parent_fd)
                rename_entry(
                    staged_parent_fd,
                    staged.name,
                    target_parent_fd,
                    target.name,
                )
                if not exists:
                    self._applied_mutations.append(mutation)
                sync_directory_descriptor(target_parent_fd)
                if not same_directory(staged_parent_fd, target_parent_fd):
                    sync_directory_descriptor(staged_parent_fd)
                require_directory_identity(target.parent, target_parent_fd)
                require_directory_identity(staged.parent, staged_parent_fd)
            except OSError as err:
                msg = f"unable to replace installation target: {target}"
                raise InstallationPersistenceError(msg) from err

    def _require_disjoint_from_state(self, target: Path) -> None:
        for reserved in (self._lock_path, self._journal_path, self._ownership_path, self._transaction_root.parent):
            if reserved is not None and paths_overlap(target, reserved):
                msg = "installation target overlaps the installer's state"
                raise UnsafeInstallPathError(msg)

    def commit_state(self, files: tuple[GeneratedStateFile, ...]) -> None:
        """Commit all generated-state candidates or restore all prior state."""
        if self._state_committed:
            msg = "Generated installation state was already committed."
            raise InstallationPersistenceError(msg)
        self._verify_remembered_directories()
        try:
            self._prepare_state_backups(files)
        except (OSError, UnsafeInstallPathError) as err:
            msg = "unable to prepare generated installation state"
            raise InstallationPersistenceError(msg) from err
        try:
            for state_file, record in zip(files, self._state_files, strict=True):
                path = Path(cast("str", record["path"]))
                backup = Path(cast("str", record["backup_path"]))
                previous = read_regular_file(backup) if record["had_prior"] else None
                if (record["had_prior"] and previous is None) or read_regular_file(path) != previous:
                    msg = f"generated installation state changed concurrently: {path}"
                    raise InstallationPersistenceError(msg)
                self._attempted_state_writes.append(record)
                self._state_writer(
                    path,
                    state_file.content,
                    private=state_file.private,
                )
        except OSError as err:
            msg = "unable to commit generated installation state"
            raise InstallationPersistenceError(msg) from err
        self._verify_remembered_directories()
        self._phase = "state_committed"
        self._state_committed = True
        self._write_journal()

    def finish(self) -> None:
        """Finalize committed work or roll back a transaction without state commit."""
        if self._finished:
            return
        if self._mutations and not self._state_committed:
            self.rollback()
            return
        try:
            self._verify_remembered_directories()
            self._cleanup_artifacts()
        finally:
            self._close_verified_directories()
        self._finished = True

    def rollback(self) -> None:
        """Restore prior generated state and targets, retaining evidence on failure."""
        if self._finished:
            return
        try:
            self._verify_remembered_directories()
            if self._attempted_state_writes:
                recover_targets(self._transaction_root, self._applied_mutations, mode="inspect")
            _restore_state_files(
                self._attempted_state_writes,
                state_writer=self._state_writer,
            )
            recover_targets(self._transaction_root, self._applied_mutations, mode="rollback")
            if self._applied_mutations or self._state_files:
                self._phase = "rolled_back"
                self._write_journal()
            self._cleanup_artifacts()
        except (OSError, InstallationPersistenceError, UnsafeInstallPathError) as err:
            locations = _recovery_locations(self._journal_path, self._transaction_root, self._mutations)
            msg = f"installation rollback failed; inspect {locations} for manual recovery"
            raise InstallationPersistenceError(msg) from err
        finally:
            self._close_verified_directories()
        self._finished = True

    def _remember_directory(self, path: Path, descriptor: int) -> None:
        if path not in self._verified_directories:
            self._verified_directories[path] = os.dup(descriptor)

    def _verify_remembered_directories(self) -> None:
        for path, descriptor in self._verified_directories.items():
            require_directory_identity(path, descriptor)

    def _close_verified_directories(self) -> None:
        for descriptor in self._verified_directories.values():
            with suppress(OSError):
                os.close(descriptor)
        self._verified_directories.clear()

    def _prepare_state_backups(self, files: tuple[GeneratedStateFile, ...]) -> None:
        state_root = self._transaction_root / "state"
        backups: list[tuple[Path, bytes]] = []
        for position, state_file in enumerate(files):
            path = absolute_path(Path(state_file.path))
            backup = state_root / str(position) / "previous"
            previous = read_regular_file(path)
            if state_file.expected_digest is not None and (
                previous is None or _bytes_digest(previous) != state_file.expected_digest
            ):
                msg = f"generated installation state changed concurrently: {path}"
                raise InstallationPersistenceError(msg)
            if self._ownership_path is not None and state_file.expected_digest is None and previous is not None:
                msg = f"generated installation state changed concurrently: {path}"
                raise InstallationPersistenceError(msg)
            if previous is not None:
                backups.append((backup, previous))
            self._state_files.append(
                {
                    "path": str(path),
                    "backup_path": str(backup),
                    "had_prior": previous is not None,
                    "candidate_digest": _bytes_digest(state_file.content),
                    "private": state_file.private,
                },
            )
        self._phase = "preparing_state"
        self._write_journal()
        for backup, previous in backups:
            create_state_backup(backup, previous)
        self._phase = "targets_applied" if self._mutations else "prepared"
        self._write_journal()

    def _write_journal(self) -> None:
        document = {
            "schema_version": JOURNAL_SCHEMA_VERSION,
            "transaction_id": self._transaction_id,
            "phase": self._phase,
            "transaction_root": str(self._transaction_root),
            "mutations": self._mutations,
            "state_files": self._state_files,
        }
        write_regular_file(
            self._journal_path,
            _json_bytes(document),
            private=True,
        )

    def _cleanup_artifacts(self) -> None:
        recover_targets(self._transaction_root, self._applied_mutations, mode="finalize")
        _remove_state_backups(self._transaction_root, self._state_files, self._evidence_count)
        remove_state_entry(self._journal_path)


def _acquire_lock(path: Path, *, timeout_seconds: float) -> IO[str]:
    if fcntl is None:
        msg = "installation locking is unavailable on this platform"
        raise InstallationPersistenceError(msg)
    try:
        with open_verified_directory(path.parent, create=True, label="installation lock directory") as parent_fd:
            flags = os.O_RDWR | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW
            descriptor = os.open(path.name, flags, 0o600, dir_fd=parent_fd)
            lock = os.fdopen(descriptor, "r+", encoding="utf-8")
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                lock.close()
                msg = "installation lock must be a regular file"
                raise InstallationPersistenceError(msg)
    except OSError as err:
        msg = f"installation lock cannot be opened: {path}"
        raise InstallationPersistenceError(msg) from err

    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            if time.monotonic() >= deadline:
                lock.close()
                msg = "another installation or sync operation is already running"
                raise InstallationBusyError(msg) from err
            time.sleep(min(0.01, timeout_seconds))
        except OSError as err:
            lock.close()
            msg = f"installation lock cannot be acquired: {path}"
            raise InstallationPersistenceError(msg) from err
        else:
            return lock


def _release_lock(lock: IO[str]) -> None:
    if fcntl is not None:
        with suppress(OSError):
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    lock.close()


def _recover_interrupted_transaction(
    journal_path: Path, *, lock_path: Path, ownership_path: Path, state_writer: StateWriter
) -> None:
    try:
        content = read_regular_file(journal_path, private_journal=True)
        if content is None:
            return
        document = parse_journal(content, journal_path, lock_path=lock_path, ownership_path=ownership_path)
    except (OSError, UnsafeInstallPathError) as err:
        msg = f"installation recovery journal cannot be safely read; inspect {journal_path}"
        raise InstallationPersistenceError(msg) from err
    state_files = cast("list[dict[str, object]]", document["state_files"])
    mutations = cast("list[dict[str, object]]", document["mutations"])
    transaction_root = Path(cast("str", document["transaction_root"]))
    try:
        legacy_backup = _verified_unpublished_backup(transaction_root, ownership_path) if not state_files else None
        if document["phase"] == "rolled_back":
            _check_finished_rollback(mutations)
        else:
            ready_states = [] if document["phase"] == "preparing_state" else state_files
            committed = bool(ready_states) and _candidate_state_is_committed(ready_states)
            if ready_states and not committed:
                recover_targets(transaction_root, mutations, mode="inspect")
                _restore_state_files(ready_states, state_writer=state_writer, ownership_path=ownership_path)
            recover_targets(transaction_root, mutations, mode="finalize" if committed else "rollback")
            if not committed:
                document["phase"] = "rolled_back"
                write_regular_file(journal_path, _json_bytes(document), private=True)
        if legacy_backup is not None:
            remove_state_entry(legacy_backup)
            remove_state_entry(legacy_backup.parent, empty_directory=True)
        _remove_state_backups(transaction_root, state_files, len(mutations))
        remove_state_entry(journal_path)
    except (OSError, InstallationPersistenceError, UnsafeInstallPathError) as err:
        locations = _recovery_locations(journal_path, transaction_root, mutations)
        msg = f"interrupted installation recovery failed; inspect {locations} for manual recovery"
        raise InstallationPersistenceError(msg) from err


def _recovery_locations(journal: Path, root: Path, mutations: list[dict[str, object]]) -> str:
    locations = [f"journal {journal}", f"transaction data {root}"]
    for mutation in mutations:
        locations.append(f"target {mutation['target_path']}")
        if mutation["had_prior"]:
            locations.append(f"previous tree {mutation['backup_path']}")
    return ", ".join(locations)


def _verified_unpublished_backup(root: Path, ownership: Path) -> Path:
    # Older v1 writers could finish one original-state backup before publishing
    # its record. Identical current bytes corroborate the derived backup.
    backup = root / "state" / "0" / "previous"
    saved = read_regular_file(backup)
    if saved is not None and saved != read_regular_file(ownership):
        msg = "unpublished ownership backup could not be verified; inspect the retained transaction data"
        raise InstallationPersistenceError(msg)
    return backup


def _check_finished_rollback(mutations: list[dict[str, object]]) -> None:
    for mutation in mutations:
        backup = Path(cast("str", mutation["backup_path"]))
        with open_verified_directory(backup.parent, create=False, label="installation backup directory") as parent_fd:
            if entry_metadata(parent_fd, backup.name) is not None:
                msg = f"rollback still has a previous target tree at {backup}; inspect the retained journal"
                raise InstallationPersistenceError(msg)


def _candidate_state_is_committed(state_files: list[dict[str, object]]) -> bool:
    for state_file in state_files:
        # A previous invocation may have renamed the candidate and then failed
        # to sync its directory. Confirm persistence before releasing backups.
        content = read_regular_file(Path(cast("str", state_file["path"])), sync_parent=True)
        if content is None or _bytes_digest(content) != state_file["candidate_digest"]:
            return False
    return True


def _restore_state_files(
    state_files: list[dict[str, object]],
    *,
    state_writer: StateWriter,
    ownership_path: Path | None = None,
) -> None:
    for state_file in reversed(state_files):
        path = Path(cast("str", state_file["path"]))
        backup = Path(cast("str", state_file["backup_path"]))
        current = read_regular_file(path)
        previous = read_regular_file(backup) if state_file["had_prior"] else None
        if state_file["had_prior"] and previous is None:
            msg = "prior installation state backup is missing"
            raise InstallationPersistenceError(msg)
        if current == previous:
            continue
        # Alternate registry filenames can share this lock. Atomic direct-install
        # state is either already committed or still its prior bytes. Never
        # rewrite another selected registry during recovery.
        if ownership_path is not None and path != ownership_path:
            msg = "installation recovery requires the original --installation-registry-path"
            raise InstallationPersistenceError(msg)
        if current is None or _bytes_digest(current) != state_file["candidate_digest"]:
            msg = "installation state changed independently; retaining recovery data for inspection"
            raise InstallationPersistenceError(msg)
        if previous is not None:
            state_writer(path, previous, private=state_file["private"] is True)
        else:
            remove_state_entry(path)


def _remove_state_backups(root: Path, state_files: list[dict[str, object]], evidence_count: int) -> None:
    for state_file in state_files:
        backup = Path(cast("str", state_file["backup_path"]))
        remove_state_entry(backup)
        remove_state_entry(backup.parent, empty_directory=True)
    remove_state_entry(root / "state", empty_directory=True)
    for position in range(evidence_count):
        remove_state_entry(evidence_path(root, position))
    remove_state_entry(root / "targets", empty_directory=True)
    remove_state_entry(root, empty_directory=True)


def _require_safe_mutation_target(target: Path) -> Path:
    absolute = absolute_path(target)
    require_unprotected_install_target(absolute)
    return absolute


def _capture_evidence(
    target_fd: int, target: Path, staged_fd: int, staged: Path, inspection: TargetInspection
) -> TargetEvidence:
    candidate = inspect_tree(staged_fd, staged)
    if candidate is None:
        msg = "staged installation tree is missing"
        raise InstallationPersistenceError(msg)
    prior = inspect_tree(target_fd, target)
    if prior is not None and not inspection.exists:
        msg = f"target {target} exists without an expected tree digest"
        raise UnsafeInstallPathError(msg)
    digest = prior.digest if prior is not None else None
    identity = (prior.device, prior.inode) if prior is not None else None
    if digest != inspection.installed_tree_digest or identity != inspection.directory_identity:
        msg = f"installation target changed after inspection: {target}"
        raise InstallationPersistenceError(msg)
    return TargetEvidence(candidate, prior)


def _json_bytes(document: Mapping[str, object]) -> bytes:
    return f"{json.dumps(document, indent=2, sort_keys=True)}\n".encode()


def _bytes_digest(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"
