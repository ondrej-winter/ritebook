"""Operation-owned target identities for direct-install placement and recovery."""

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import entry_metadata
from ritebook.features.skill_installation.adapters.outbound.tree_digest import canonical_tree_digest_at
from ritebook.features.skill_installation.application.errors import InstallationPersistenceError
from ritebook.shared_kernel.strict_json import parse_strict_json_bytes

from .state_files import read_regular_file, write_regular_file


@dataclass(frozen=True)
class TreeIdentity:
    """The same directory object with the same installed contents."""

    device: int
    inode: int
    digest: str


def inspect_tree(parent_fd: int, path: Path) -> TreeIdentity | None:
    """Capture a symlink-free tree and its identity relative to a verified parent."""
    metadata = entry_metadata(parent_fd, path.name)
    if metadata is None:
        return None
    digest = canonical_tree_digest_at(parent_fd, path.name, display_path=path)
    after = entry_metadata(parent_fd, path.name)
    if after is None or (after.st_dev, after.st_ino) != (metadata.st_dev, metadata.st_ino):
        msg = "installation tree changed during inspection"
        raise InstallationPersistenceError(msg)
    return TreeIdentity(after.st_dev, after.st_ino, digest)


@dataclass(frozen=True)
class TargetEvidence:
    """Bind the planned rename and its previous tree to one transaction."""

    candidate: TreeIdentity
    prior: TreeIdentity | None

    def persist(self, root: Path, position: int, target: Path) -> None:
        """Publish the recovery evidence before either directory is renamed."""
        path = evidence_path(root, position)
        if read_regular_file(path) is not None:
            msg = "installation target recovery evidence already exists"
            raise InstallationPersistenceError(msg)
        record = {"schema_version": 1, "transaction_id": root.name, "target": str(target), **asdict(self)}
        write_regular_file(path, json.dumps(record).encode(), private=True)


def read_evidence(root: Path, position: int, target: Path, *, had_prior: bool) -> TargetEvidence | None:
    """Read the exact operation's proof, or return None for an older v1 journal."""
    content = read_regular_file(evidence_path(root, position), private_journal=True)
    if content is None:
        return None
    try:
        record = parse_strict_json_bytes(content)
    except ValueError as err:
        msg = "invalid installation target recovery evidence"
        raise InstallationPersistenceError(msg) from err
    if (
        not isinstance(record, dict)
        or set(record) != {"schema_version", "transaction_id", "target", "candidate", "prior"}
        or type(record["schema_version"]) is not int
        or record["schema_version"] != 1
        or record["transaction_id"] != root.name
        or record["target"] != str(target)
        or had_prior != (record["prior"] is not None)
    ):
        msg = "installation target recovery evidence disagrees with the journal"
        raise InstallationPersistenceError(msg)
    return TargetEvidence(_identity(record["candidate"]), _identity(record["prior"]) if had_prior else None)


def evidence_path(root: Path, position: int) -> Path:
    """Derive the evidence filename independently of user and journal input."""
    return root / "targets" / f"{position}.json"


def _identity(value: object) -> TreeIdentity:
    if (
        not isinstance(value, dict)
        or set(value) != {"device", "inode", "digest"}
        or type(value["device"]) is not int
        or type(value["inode"]) is not int
        or not isinstance(value["digest"], str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", value["digest"])
    ):
        msg = "invalid installation tree identity; inspect the retained transaction data"
        raise InstallationPersistenceError(msg)
    return TreeIdentity(value["device"], value["inode"], value["digest"])
