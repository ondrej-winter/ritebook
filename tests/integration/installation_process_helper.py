"""Subprocess helper for real installation lock and interruption tests."""

from __future__ import annotations

import hashlib
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

from ritebook.features.skill_installation.adapters.outbound import (
    FilesystemInstallationTransactionAdapter,
    FilesystemSkillInstallerAdapter,
)
from ritebook.features.skill_installation.adapters.outbound.installation_transaction import adapter as transaction_io
from ritebook.features.skill_installation.adapters.outbound.tree_digest import canonical_tree_digest
from ritebook.features.skill_installation.application.dtos import GeneratedStateFile, StagedSkillTree
from ritebook.features.skill_installation.application.errors import (
    InstallationBusyError,
)


def main(arguments: list[str]) -> int:
    """Run one non-interactive process-level installation scenario."""
    mode, lock_path, journal_path, *rest = arguments
    if mode == "hold-lock":
        ready_path, release_path = map(Path, rest)
        with FilesystemInstallationTransactionAdapter().open(
            lock_path=lock_path,
            journal_path=journal_path,
        ):
            ready_path.write_text("ready\n", encoding="utf-8")
            while not release_path.exists():
                time.sleep(0.01)
        return 0
    if mode == "try-lock":
        try:
            with FilesystemInstallationTransactionAdapter(
                lock_timeout_seconds=0.05,
            ).open(
                lock_path=lock_path,
                journal_path=journal_path,
            ):
                return 0
        except InstallationBusyError:
            return 23
    if mode == "replace-and-wait":
        target_path, staged_path, ready_path = map(Path, rest)
        with FilesystemInstallationTransactionAdapter().open(
            lock_path=lock_path,
            journal_path=journal_path,
        ) as transaction:
            installer = FilesystemSkillInstallerAdapter()
            transaction.replace_tree(
                staged_tree=_staged_tree(staged_path),
                inspection=installer.inspect_target(installer.plan_target(str(target_path))),
            )
            ready_path.write_text("ready\n", encoding="utf-8")
            time.sleep(60)
        return 0
    if mode in {"interrupt-backup", "interrupt-cleanup"}:
        _interrupt_state_transition(mode, lock_path, journal_path, rest)
        return 2
    message = f"unsupported helper mode: {mode}"
    raise ValueError(message)


def _interrupt_state_transition(mode: str, lock_path: str, journal_path: str, paths: list[str]) -> None:
    target, staged, ownership = map(Path, paths)
    create_backup = transaction_io.create_state_backup
    remove_entry = transaction_io.remove_state_entry

    def interrupt_backup(path: Path, content: bytes) -> None:
        create_backup(path, content)
        if mode == "interrupt-backup":
            os._exit(25)

    def interrupt_cleanup(path: Path, *, empty_directory: bool = False) -> None:
        remove_entry(path, empty_directory=empty_directory)
        if mode == "interrupt-cleanup" and path.name == "previous":
            os._exit(25)

    def fail_state_write(_path: Path, _content: bytes, *, private: bool) -> None:
        del private
        msg = "simulated state I/O failure"
        raise OSError(msg)

    with (
        patch.object(transaction_io, "create_state_backup", interrupt_backup),
        patch.object(transaction_io, "remove_state_entry", interrupt_cleanup),
        FilesystemInstallationTransactionAdapter(state_writer=fail_state_write).open(
            lock_path=lock_path, journal_path=journal_path, ownership_path=str(ownership)
        ) as transaction,
    ):
        installer = FilesystemSkillInstallerAdapter()
        transaction.replace_tree(
            staged_tree=_staged_tree(staged), inspection=installer.inspect_target(installer.plan_target(str(target)))
        )
        prior_digest = f"sha256:{hashlib.sha256(ownership.read_bytes()).hexdigest()}"
        transaction.commit_state(
            (GeneratedStateFile(str(ownership), b"new state", private=True, expected_digest=prior_digest),)
        )


def _staged_tree(path: Path) -> StagedSkillTree:
    return StagedSkillTree(str(path), str(path), canonical_tree_digest(path))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
