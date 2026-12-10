"""Stage exact verified skill blobs and the regenerated index in a normal Git checkout."""

from __future__ import annotations

import stat
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING

from ritebook.features.skill_contribution.adapters.outbound.review_git_commands import git_output
from ritebook.features.skill_contribution.application.errors import ContributionGitError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ritebook.features.skill_contribution.application.dtos import ReviewSkill


@dataclass(frozen=True)
class _ReviewFile:
    source: Path
    git_path: bytes
    git_mode: bytes


def stage_review_files(checkout: Path, skills: tuple[ReviewSkill, ...], *, index_name: str, revision: str) -> None:
    """Replace only the selected index entries, bypassing checkout filters and file-mode configuration."""
    git_output(checkout, "diff", "--cached", "--quiet", revision, "--", failure="review checkout has staged changes")
    files = [file for skill in skills for file in _snapshot_files(skill)]
    index = checkout / index_name
    files.append(_review_file(index, Path(index_name), index.lstat().st_mode))
    scope = ["--", *(skill.entry.skill_path for skill in skills), index_name]
    original = git_output(
        checkout, "--literal-pathspecs", "ls-files", "-z", *scope, failure="could not list review files"
    )
    # Git's index-info protocol removes existing entries before inserting the new
    # tree. This also handles a file becoming a directory or vice versa.
    remove = b"0 " + b"0" * len(revision) + b"\t"
    records = [remove + path for path in original.split(b"\0") if path]
    expected: set[bytes] = set()
    for batch in batched(files, 16, strict=False):
        hashes = git_output(
            checkout,
            "hash-object",
            "-w",
            "--no-filters",
            "--",
            *(str(file.source) for file in batch),
            failure="could not record the exact review blobs",
        ).splitlines()
        for file, object_id in zip(batch, hashes, strict=True):
            entry = file.git_mode + b" " + object_id
            records.append(entry + b"\t" + file.git_path)
            expected.add(entry + b" 0\t" + file.git_path)
    git_output(
        checkout,
        "update-index",
        "-z",
        "--index-info",
        input_bytes=b"\0".join(records) + b"\0",
        failure="could not stage the exact review files",
    )
    staged = git_output(
        checkout,
        "--literal-pathspecs",
        "ls-files",
        "--stage",
        "-z",
        *scope,
        failure="could not verify review staging",
    )
    if {record for record in staged.split(b"\0") if record} != expected:
        msg = "staged paths, modes, or blob IDs differ from the selected review files"
        raise ContributionGitError(msg)


def _snapshot_files(skill: ReviewSkill) -> Iterator[_ReviewFile]:
    root = Path(skill.snapshot_path)
    pending = [root]
    while pending:
        directory = pending.pop()
        children = list(directory.iterdir())
        if not children:
            msg = f"{skill.entry.requirement} contains an empty directory; remove it or add a file before contributing"
            raise ContributionGitError(msg)
        for child in children:
            mode = child.lstat().st_mode
            if stat.S_ISDIR(mode):
                pending.append(child)
            else:
                yield _review_file(child, Path(skill.entry.skill_path) / child.relative_to(root), mode)


def _review_file(source: Path, relative_path: Path, mode: int) -> _ReviewFile:
    if not stat.S_ISREG(mode):
        msg = "review staging requires regular files"
        raise ContributionGitError(msg)
    executable = mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return _ReviewFile(source, relative_path.as_posix().encode(), b"100755" if executable else b"100644")
