import sys
from collections.abc import Callable
from os import stat_result
from pathlib import Path
from re import escape

import pytest

from ritebook.adapters.outbound.filesystem import (
    FilesystemSkillDiscoveryError,
    SkillFileReadError,
    SkillsRootNotDirectoryError,
    SkillsRootNotFoundError,
    discover_named_file_candidates,
    discover_named_files,
    read_skill_file_text,
)
from ritebook.shared_kernel import SKILL_FILE_NAME


def test_discover_skill_files_returns_sorted_filesystem_facts(tmp_path: Path) -> None:
    write_skill(tmp_path / "zeta" / "SKILL.md", "# Zeta\n")
    write_skill(tmp_path / "group" / "alpha" / "SKILL.md", "# Alpha\n")

    discovered = discover_named_files(tmp_path, file_name=SKILL_FILE_NAME)

    assert [(skill.directory_name, skill.relative_dir, skill.relative_file) for skill in discovered] == [
        ("alpha", "group/alpha", "group/alpha/SKILL.md"),
        ("zeta", "zeta", "zeta/SKILL.md"),
    ]


def test_discover_skill_files_skips_hidden_directories(tmp_path: Path) -> None:
    write_skill(tmp_path / "visible" / "SKILL.md", "# Visible\n")
    write_skill(tmp_path / ".hidden" / "SKILL.md", "# Hidden\n")
    write_skill(tmp_path / "visible" / ".nested-hidden" / "SKILL.md", "# Hidden\n")

    discovered = discover_named_files(tmp_path, file_name=SKILL_FILE_NAME)

    assert [skill.relative_dir for skill in discovered] == ["visible"]


def test_discovery_uses_exact_entry_names_even_when_lookup_ignores_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skills_root = tmp_path / "skills"
    write_skill(skills_root / "variant" / "skill.md", "# Case variant\n")
    write_skill(tmp_path / "linked-target" / "skill.md", "# Linked case variant\n")
    (skills_root / "linked").symlink_to(tmp_path / "linked-target", target_is_directory=True)
    original_is_file = Path.is_file

    def case_insensitive_is_file(path: Path) -> bool:
        return original_is_file(path) or (path.name == "SKILL.md" and original_is_file(path.with_name("skill.md")))

    monkeypatch.setattr(Path, "is_file", case_insensitive_is_file)
    assert (skills_root / "variant" / "SKILL.md").is_file()
    assert (skills_root / "linked" / "SKILL.md").is_file()

    result = discover_named_file_candidates(skills_root, file_name=SKILL_FILE_NAME)

    assert result.files == ()
    assert result.symlinks == ()


def test_discover_skill_files_skips_symlinked_directories(tmp_path: Path) -> None:
    outside_root = tmp_path / "outside-root"
    skills_root = tmp_path / "skills"
    write_skill(outside_root / "external" / "SKILL.md", "# External\n")
    write_skill(skills_root / "visible" / "SKILL.md", "# Visible\n")
    (skills_root / "linked").symlink_to(outside_root, target_is_directory=True)

    discovered = discover_named_files(skills_root, file_name=SKILL_FILE_NAME)

    assert [skill.relative_dir for skill in discovered] == ["visible"]


def test_discover_skill_files_skips_symlink_cycles(tmp_path: Path) -> None:
    skills_root = tmp_path / "skills"
    write_skill(skills_root / "visible" / "SKILL.md", "# Visible\n")
    (skills_root / "visible" / "cycle").symlink_to(
        skills_root,
        target_is_directory=True,
    )

    discovered = discover_named_files(skills_root, file_name=SKILL_FILE_NAME)

    assert [skill.relative_dir for skill in discovered] == ["visible"]


def test_discover_skill_files_supports_root_skill_directory(tmp_path: Path) -> None:
    write_skill(tmp_path / "SKILL.md", "# Root\n")

    discovered = discover_named_files(tmp_path, file_name=SKILL_FILE_NAME)

    assert [(skill.directory_name, skill.relative_dir, skill.relative_file) for skill in discovered] == [
        (tmp_path.name, ".", "SKILL.md")
    ]


def test_discover_skill_files_rejects_missing_root(tmp_path: Path) -> None:
    with pytest.raises(SkillsRootNotFoundError, match="does not exist"):
        discover_named_files(tmp_path / "missing", file_name=SKILL_FILE_NAME)


def test_discover_skill_files_rejects_non_directory_root(tmp_path: Path) -> None:
    file_root = tmp_path / "not-a-directory"
    file_root.write_text("not a directory", encoding="utf-8")

    with pytest.raises(SkillsRootNotDirectoryError, match="not a directory"):
        discover_named_files(file_root, file_name=SKILL_FILE_NAME)


@pytest.mark.parametrize("entry_name", ["SKILL.md", "subdirectory"])
def test_discovery_fails_when_it_cannot_classify_an_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_name: str,
) -> None:
    entry = tmp_path / entry_name
    if entry_name == SKILL_FILE_NAME:
        entry.touch()
    else:
        write_skill(entry / SKILL_FILE_NAME, "# Skill")
    original_stat = Path.stat

    def inaccessible_stat(path: Path, *, follow_symlinks: bool = True) -> stat_result:
        if path == entry:
            msg = "test metadata access denied"
            raise PermissionError(msg)
        return original_stat(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", inaccessible_stat)
    # Python 3.14+ predicates suppress stat errors, interpreting them as False.
    # Model that behavior on older Python versions too.
    for predicate in ("is_symlink", "is_file", "is_dir"):
        original_predicate = getattr(Path, predicate)
        monkeypatch.setattr(Path, predicate, _suppress_os_errors(original_predicate))

    with pytest.raises(FilesystemSkillDiscoveryError, match=escape(entry_name)):
        discover_named_files(tmp_path, file_name=SKILL_FILE_NAME)


def test_read_skill_file_text_reads_utf8_content(tmp_path: Path) -> None:
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text("# Dovednost\n", encoding="utf-8")

    assert read_skill_file_text(skill_file) == "# Dovednost\n"


def test_read_skill_file_text_wraps_read_errors(tmp_path: Path) -> None:
    with pytest.raises(
        SkillFileReadError,
        match="Unable to read discovered skill file",
    ):
        read_skill_file_text(tmp_path / "missing" / "SKILL.md")


def write_skill(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _suppress_os_errors(predicate: Callable[[Path], bool]) -> Callable[[Path], bool]:
    def forgiving(path: Path) -> bool:
        try:
            return predicate(path)
        except OSError:
            return False

    return forgiving


def test_discover_named_file_candidates_reports_symlinked_skill_file(
    tmp_path: Path,
) -> None:
    target = tmp_path / "outside-SKILL.md"
    target.write_text("# Outside\n", encoding="utf-8")
    skill_file = tmp_path / "alpha" / "SKILL.md"
    skill_file.parent.mkdir()
    skill_file.symlink_to(target)

    result = discover_named_file_candidates(tmp_path, file_name=SKILL_FILE_NAME)

    assert result.files == ()
    assert [path.relative_to(tmp_path).as_posix() for path in result.symlinks] == [
        "alpha/SKILL.md",
    ]


def test_discover_named_file_candidates_reports_symlinked_skill_directory(
    tmp_path: Path,
) -> None:
    target = tmp_path / "outside"
    write_skill(target / "SKILL.md", "# Outside\n")
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    (skills_root / "alpha").symlink_to(target, target_is_directory=True)

    result = discover_named_file_candidates(skills_root, file_name=SKILL_FILE_NAME)

    assert result.files == ()
    assert [path.relative_to(skills_root).as_posix() for path in result.symlinks] == [
        "alpha/SKILL.md",
    ]


def test_discover_named_files_handles_tree_deeper_than_recursion_limit(
    tmp_path: Path,
) -> None:
    current = tmp_path
    for _ in range(120):
        current /= "a"
        current.mkdir()
    write_skill(current / "SKILL.md", "# Deep\n")
    original_limit = sys.getrecursionlimit()

    try:
        sys.setrecursionlimit(100)
        discovered = discover_named_files(tmp_path, file_name=SKILL_FILE_NAME)
    finally:
        sys.setrecursionlimit(original_limit)

    assert len(discovered) == 1
    assert discovered[0].path == current / "SKILL.md"
