import json
import os
import subprocess
from pathlib import Path

import pytest

from ritebook.cli import main
from ritebook.features.publisher.adapters.outbound.json_index import writer


@pytest.mark.parametrize("workspace", ["plain", "bare", "git-directory", "subdirectory"])
def test_publish_requires_git_working_tree_root(
    workspace: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if workspace == "bare":
        _git(tmp_path, "init", "--bare")
    elif workspace in {"git-directory", "subdirectory"}:
        _git(tmp_path, "init")
        tmp_path /= ".git" if workspace == "git-directory" else "nested"
        tmp_path.mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path)
    index = tmp_path / "ritebook-index.json"
    index.write_bytes(b"prior index")

    def forbid_publication(_publisher: object, _command: object) -> None:
        pytest.fail("A rejected workspace must not enter the publication use case")

    monkeypatch.setattr(
        "ritebook.features.publisher.application.use_cases.publish_index.PublishIndex.execute",
        forbid_publication,
    )
    assert _publish(".") != 0

    captured = capsys.readouterr()
    assert "root of a Git working tree" in captured.err
    assert captured.out == ""
    assert index.read_bytes() == b"prior index"


def test_publish_reports_an_unavailable_working_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    workspace.rmdir()

    assert _publish(".") != 0

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "root of a Git working tree" in captured.err
    assert len(captured.err.splitlines()) == 1


def test_publish_does_not_redirect_workspace_through_git_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init")
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    monkeypatch.setenv("GIT_DIR", str(repository / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))

    assert _publish(".") != 0

    assert "root of a Git working tree" in capsys.readouterr().err
    assert not (other / "ritebook-index.json").exists()


def test_publish_accepts_linked_worktree_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GIT_INDEX_FILE", ".git/index")
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init")
    _git(
        repository,
        "-c",
        "user.name=Ritebook Test",
        "-c",
        "user.email=ritebook-test@example.invalid",
        "-c",
        "commit.gpgSign=false",
        "commit",
        "--allow-empty",
        "-m",
        "Initial commit",
    )
    worktree = tmp_path / "linked worktree"
    _git(repository, "worktree", "add", "--detach", str(worktree))
    monkeypatch.chdir(worktree)

    assert _publish(".") == 0

    assert (worktree / "ritebook-index.json").is_file()
    assert not (repository / "ritebook-index.json").exists()


def test_publish_normalizes_roots_and_preserves_index_after_failed_lint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(tmp_path, "init")
    skills_root = tmp_path / "skills"
    skill_file = skills_root / "example" / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("---\nname: example\ndescription: Tests local publication.\n---\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    index = tmp_path / "ritebook-index.json"

    for root in ("skills", str(skills_root)):
        assert _publish(root) == 0
        assert capsys.readouterr().out == "Published skill index with 1 skill(s) to ritebook-index.json\n"
        assert json.loads(index.read_bytes())["skills_root"] == "skills"

    baseline = index.read_bytes()
    skill_file.write_text("---\nname: example\n---\n", encoding="utf-8")

    assert _publish("skills") != 0

    assert capsys.readouterr().err == "example/SKILL.md: description is required.\n"
    assert index.read_bytes() == baseline


def test_publish_reports_unavailable_git_without_writing_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(tmp_path, "init")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))

    assert _publish(".") != 0

    assert "Ensure Git is installed and available on PATH" in capsys.readouterr().err
    assert not (tmp_path / "ritebook-index.json").exists()


def test_publish_reports_missing_skills_root_and_preserves_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(tmp_path, "init")
    monkeypatch.chdir(tmp_path)
    index = tmp_path / "ritebook-index.json"
    index.write_bytes(b"prior index")

    assert _publish("missing") == 1

    captured = capsys.readouterr()
    assert captured.err.startswith("ritebook: error: Skills root does not exist:")
    assert len(captured.err.splitlines()) == 1
    assert captured.out == ""
    assert index.read_bytes() == b"prior index"


def test_publish_rejects_empty_skills_root_without_replacing_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(tmp_path, "init")
    monkeypatch.chdir(tmp_path)
    index = tmp_path / "ritebook-index.json"
    index.write_bytes(b"prior index")

    assert _publish("") == 1

    assert "--skills-root must not be empty" in capsys.readouterr().err
    assert index.read_bytes() == b"prior index"


def test_publish_reports_catalog_size_limit_without_replacing_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(tmp_path, "init")
    monkeypatch.chdir(tmp_path)
    index = tmp_path / "ritebook-index.json"
    index.write_bytes(b"prior index")
    monkeypatch.setattr(writer, "MAX_STRICT_JSON_INPUT_BYTES", 1)

    assert _publish(".") == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "exceeds the 16 MiB size limit" in captured.err
    assert "shorten descriptions" in captured.err
    assert index.read_bytes() == b"prior index"
    assert not list(tmp_path.glob(".ritebook-index.json.*.tmp"))


def test_publish_identifies_invalid_output_type_without_replacing_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(tmp_path, "init")
    monkeypatch.chdir(tmp_path)
    index = tmp_path / "ritebook-index.json"
    index.mkdir()
    marker = index / "notes.txt"
    marker.write_bytes(b"not part of the catalog")

    assert _publish(".") == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "ritebook-index.json" in captured.err
    assert "regular file" in captured.err
    assert marker.read_bytes() == b"not part of the catalog"
    assert not list(tmp_path.glob(".ritebook-index.json.*.tmp"))


def test_publish_reports_primary_failure_then_leftover_temporary_filename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(tmp_path, "init")
    monkeypatch.chdir(tmp_path)
    index = tmp_path / "ritebook-index.json"
    index.write_bytes(b"prior index")
    leftover_files: list[Path] = []

    def fail_replacement(_path: Path, _destination: Path) -> None:
        msg = "raw replacement detail"
        raise OSError(msg)

    def fail_cleanup(path: Path, **_kwargs: bool) -> None:
        leftover_files.append(path)
        msg = "raw cleanup detail"
        raise PermissionError(msg)

    monkeypatch.setattr(writer.Path, "replace", fail_replacement)
    monkeypatch.setattr(writer.Path, "unlink", fail_cleanup)

    assert _publish(".") != 0

    captured = capsys.readouterr()
    assert captured.out == ""
    assert index.read_bytes() == b"prior index"
    leftover = leftover_files[0]
    assert leftover.is_file()
    primary, guidance = captured.err.splitlines()
    assert primary == "ritebook: error: Unable to write JSON skill index: ritebook-index.json"
    assert leftover.name in guidance
    assert "remove" in guidance.lower()
    assert str(tmp_path) not in captured.err
    assert "raw " not in captured.err


def _git(directory: Path, *args: str) -> None:
    environment = os.environ.copy()
    # Commit hooks export an index path for the caller's repository, not this fixture.
    environment.pop("GIT_INDEX_FILE", None)
    subprocess.run(  # noqa: S603
        ["git", "-C", str(directory), *args],  # noqa: S607
        capture_output=True,
        check=True,
        env=environment,
    )


def _publish(skills_root: str) -> int:
    return main(["indexes", "publish", "--skills-root", skills_root, "--name", "test-skills"])
