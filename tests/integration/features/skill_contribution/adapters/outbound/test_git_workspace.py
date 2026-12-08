import hashlib
import subprocess
from collections.abc import Sequence
from pathlib import Path
from shutil import which

import pytest

from ritebook.features.skill_contribution.adapters.outbound.git_workspace import (
    GitWorkspaceAdapter,
)
from ritebook.features.skill_contribution.adapters.outbound.git_workspace import (
    adapter as git_workspace_adapter,
)
from ritebook.features.skill_contribution.application.dtos import (
    ContributionLockfileEntry,
)
from ritebook.features.skill_contribution.application.errors import (
    ContributionGitError,
)
from tests.skill_contribution_support import RecordingRunner


class WorkspaceGitRunner(RecordingRunner):
    """Simulate Git responses and create the placeholder checkout for clone commands."""

    def __init__(
        self,
        responses: dict[tuple[str, ...], tuple[int, str, str]] | None = None,
        binary_responses: dict[tuple[str, ...], tuple[int, bytes, bytes]] | None = None,
    ) -> None:
        super().__init__(responses)
        self.binary_responses = binary_responses or {}

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        response = super().__call__(command)
        if "clone" in command:
            Path(command[-1], ".git").mkdir(parents=True, exist_ok=True)
        return response

    def run_bytes(
        self,
        command: Sequence[str],
    ) -> subprocess.CompletedProcess[bytes]:
        response = super().__call__(command)
        returncode, stdout, stderr = self.binary_responses.get(
            tuple(command),
            (response.returncode, response.stdout.encode(), response.stderr.encode()),
        )
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)


def test_git_workspace_clones_git_url_to_deterministic_owned_path(
    tmp_path: Path,
) -> None:
    contribution_root = tmp_path / "contributions"
    entry = contribution_entry()
    checkout_path = expected_checkout_path(contribution_root, entry)
    runner = WorkspaceGitRunner(
        {
            git(checkout_path, "remote", "get-url", "origin"): (
                0,
                "git@example.com:example/skills.git\n",
                "",
            ),
            git(
                checkout_path,
                "symbolic-ref",
                "--quiet",
                "--short",
                "refs/remotes/origin/HEAD",
            ): (0, "origin/main\n", ""),
            git(checkout_path, "rev-parse", "HEAD"): (0, "def456\n", ""),
        },
    )

    workspace = GitWorkspaceAdapter(
        runner=runner,
        binary_runner=runner.run_bytes,
        default_contribution_root=lambda: tmp_path / "unused-default",
    ).prepare_workspace(entry, str(contribution_root))

    assert Path(workspace.checkout_path) == checkout_path
    assert workspace.current_base_revision == "def456"
    assert workspace.locked_revision == entry.source_revision
    assert workspace.source_skill_path == "skills/code-review"
    assert workspace.has_usable_origin is True
    assert entry.source not in workspace.checkout_path
    assert runner.commands == [
        ["git", "--no-pager", "clone", "--", entry.source, str(checkout_path)],
        ["git", "--no-pager", "-C", str(checkout_path), "remote", "get-url", "origin"],
        ["git", "--no-pager", "-C", str(checkout_path), "fetch", "--prune", "origin"],
        [
            "git",
            "--no-pager",
            "-C",
            str(checkout_path),
            "cat-file",
            "-e",
            f"{entry.source_revision}^{{commit}}",
        ],
        [
            "git",
            "--no-pager",
            "-C",
            str(checkout_path),
            "show",
            f"{entry.source_revision}:ritebook-index.json",
        ],
        [
            "git",
            "--no-pager",
            "-C",
            str(checkout_path),
            "symbolic-ref",
            "--quiet",
            "--short",
            "refs/remotes/origin/HEAD",
        ],
        [
            "git",
            "--no-pager",
            "-C",
            str(checkout_path),
            "checkout",
            "--detach",
            "origin/main",
        ],
        [
            "git",
            "--no-pager",
            "-C",
            str(checkout_path),
            "reset",
            "--hard",
            "origin/main",
        ],
        ["git", "--no-pager", "-C", str(checkout_path), "clean", "-fd"],
        ["git", "--no-pager", "-C", str(checkout_path), "rev-parse", "HEAD"],
    ]


def test_git_workspace_reuses_owned_checkout_without_cloning(tmp_path: Path) -> None:
    contribution_root = tmp_path / "contributions"
    entry = contribution_entry()
    checkout_path = expected_checkout_path(contribution_root, entry)
    write_workspace_marker(checkout_path)
    runner = WorkspaceGitRunner(
        {
            git(checkout_path, "remote", "get-url", "origin"): (
                0,
                "git@example.com:example/skills.git\n",
                "",
            ),
            git(
                checkout_path,
                "symbolic-ref",
                "--quiet",
                "--short",
                "refs/remotes/origin/HEAD",
            ): (0, "origin/main\n", ""),
            git(checkout_path, "rev-parse", "HEAD"): (0, "def456\n", ""),
        },
    )

    GitWorkspaceAdapter(
        runner=runner,
        binary_runner=runner.run_bytes,
    ).prepare_workspace(
        entry,
        str(contribution_root),
    )

    assert all("clone" not in command for command in runner.commands)
    assert git(checkout_path, "reset", "--hard", "origin/main") in [tuple(command) for command in runner.commands]
    assert git(checkout_path, "clean", "-fd") in [tuple(command) for command in runner.commands]


def test_git_workspace_rejects_unavailable_locked_revision_before_cleanup(
    tmp_path: Path,
) -> None:
    entry = contribution_entry()
    checkout_path = expected_checkout_path(tmp_path, entry)
    write_workspace_marker(checkout_path)
    revision_command = git(
        checkout_path,
        "cat-file",
        "-e",
        f"{entry.source_revision}^{{commit}}",
    )
    runner = WorkspaceGitRunner({revision_command: (1, "", "fatal: unavailable")})

    with pytest.raises(ContributionGitError, match="reinstall the skill"):
        GitWorkspaceAdapter(
            runner=runner,
            binary_runner=runner.run_bytes,
        ).prepare_workspace(entry, str(tmp_path))

    assert revision_command in [tuple(command) for command in runner.commands]
    assert_no_cleanup_commands(runner.commands)


def test_git_workspace_rejects_missing_locked_index_before_cleanup(
    tmp_path: Path,
) -> None:
    entry = contribution_entry()
    checkout_path = expected_checkout_path(tmp_path, entry)
    write_workspace_marker(checkout_path)
    index_command = git(
        checkout_path,
        "show",
        f"{entry.source_revision}:ritebook-index.json",
    )
    runner = WorkspaceGitRunner({index_command: (1, "", "fatal: unavailable")})

    with pytest.raises(ContributionGitError, match="reinstall the skill"):
        GitWorkspaceAdapter(
            runner=runner,
            binary_runner=runner.run_bytes,
        ).prepare_workspace(entry, str(tmp_path))

    assert index_command in [tuple(command) for command in runner.commands]
    assert_no_cleanup_commands(runner.commands)


def test_git_workspace_rejects_locked_index_digest_mismatch_before_cleanup(
    tmp_path: Path,
) -> None:
    entry = contribution_entry(index_digest=f"sha256:{'b' * 64}")
    checkout_path = expected_checkout_path(tmp_path, entry)
    write_workspace_marker(checkout_path)
    index_command = git(
        checkout_path,
        "show",
        f"{entry.source_revision}:ritebook-index.json",
    )
    runner = WorkspaceGitRunner(
        binary_responses={index_command: (0, b'{"schema_version":1}\n', b"")},
    )

    with pytest.raises(ContributionGitError, match=r"does not match ritebook\.lock"):
        GitWorkspaceAdapter(
            runner=runner,
            binary_runner=runner.run_bytes,
        ).prepare_workspace(entry, str(tmp_path))

    assert index_command in [tuple(command) for command in runner.commands]
    assert_no_cleanup_commands(runner.commands)


def test_git_workspace_paths_do_not_collide_for_flattened_skill_slugs(
    tmp_path: Path,
) -> None:
    first = contribution_entry(
        requirement="platform-skills/a/b-c",
        skill_name="b-c",
        skill_path="a/b-c",
    )
    second = contribution_entry(
        requirement="platform-skills/a-b/c",
        skill_name="c",
        skill_path="a-b/c",
    )

    runner = WorkspaceGitRunner(
        {
            git(expected_checkout_path(tmp_path, entry), "rev-parse", "HEAD"): (0, "def456\n", "")
            for entry in (first, second)
        },
    )
    adapter = GitWorkspaceAdapter(runner=runner, binary_runner=runner.run_bytes)
    first_path = Path(adapter.prepare_workspace(first, str(tmp_path)).checkout_path)
    second_path = Path(adapter.prepare_workspace(second, str(tmp_path)).checkout_path)

    assert first_path != second_path
    assert first_path.name.startswith("platform-skills-a-b-c-")
    assert second_path.name.startswith("platform-skills-a-b-c-")


def test_git_workspace_rejects_symlinked_checkout_before_git_cleanup(
    tmp_path: Path,
) -> None:
    entry = contribution_entry()
    checkout_path = expected_checkout_path(tmp_path, entry)
    user_repository = tmp_path / "user-repository"
    user_repository.mkdir()
    user_file = user_repository / "keep.txt"
    user_file.write_text("keep me\n", encoding="utf-8")
    checkout_path.parent.mkdir(parents=True)
    checkout_path.symlink_to(user_repository, target_is_directory=True)
    runner = WorkspaceGitRunner()

    with pytest.raises(ContributionGitError, match="contains a symlink"):
        GitWorkspaceAdapter(runner=runner).prepare_workspace(entry, str(tmp_path))

    assert runner.commands == []
    assert user_file.read_text(encoding="utf-8") == "keep me\n"


def test_git_workspace_rejects_unmarked_git_checkout_before_cleanup(
    tmp_path: Path,
) -> None:
    entry = contribution_entry()
    checkout_path = expected_checkout_path(tmp_path, entry)
    (checkout_path / ".git").mkdir(parents=True)
    user_file = checkout_path / "keep.txt"
    user_file.write_text("keep me\n", encoding="utf-8")
    runner = WorkspaceGitRunner()

    with pytest.raises(
        ContributionGitError,
        match="not a reusable Ritebook-owned clone",
    ):
        GitWorkspaceAdapter(runner=runner).prepare_workspace(entry, str(tmp_path))

    assert runner.commands == []
    assert user_file.read_text(encoding="utf-8") == "keep me\n"


def test_git_workspace_uses_injected_default_contribution_root(
    tmp_path: Path,
) -> None:
    default_root = tmp_path / "isolated-default"
    entry = contribution_entry()
    checkout_path = expected_checkout_path(default_root, entry)
    runner = WorkspaceGitRunner(
        {
            git(checkout_path, "remote", "get-url", "origin"): (1, "", "missing"),
            git(checkout_path, "rev-parse", "HEAD"): (0, "def456\n", ""),
        },
    )

    workspace = GitWorkspaceAdapter(
        runner=runner,
        binary_runner=runner.run_bytes,
        default_contribution_root=lambda: default_root,
    ).prepare_workspace(entry, None)

    assert Path(workspace.checkout_path).is_relative_to(default_root)
    assert workspace.has_usable_origin is False
    assert all("fetch" not in command for command in runner.commands)


def test_git_workspace_local_clone_does_not_mutate_user_working_tree(
    tmp_path: Path,
) -> None:
    if which("git") is None:
        pytest.skip("git executable is required")
    source = tmp_path / "user-source"
    source.mkdir()
    run_git(source, "init", "--initial-branch", "main")
    run_git(source, "config", "user.name", "Ritebook Test")
    run_git(source, "config", "user.email", "ritebook@example.invalid")
    skill_file = source / "skills" / "code-review" / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("# original\n", encoding="utf-8")
    index_content = '{"schema_version":1,"skills":[]}\n'
    (source / "ritebook-index.json").write_text(index_content, encoding="utf-8")
    run_git(source, "add", ".")
    run_git(source, "commit", "--message", "Initial skill")
    source_revision = run_git(source, "rev-parse", "HEAD").stdout.strip()
    untracked = source / "local-notes.txt"
    untracked.write_text("keep me\n", encoding="utf-8")
    status_before = run_git(source, "status", "--short").stdout

    workspace = GitWorkspaceAdapter().prepare_workspace(
        contribution_entry(
            source=str(source),
            source_type="local_git_repo",
            source_revision=source_revision,
            index_digest=f"sha256:{hashlib.sha256(index_content.encode()).hexdigest()}",
        ),
        str(tmp_path / "contributions"),
    )

    checkout_skill_file = Path(workspace.checkout_path) / "skills" / "code-review" / "SKILL.md"
    assert Path(workspace.checkout_path) != source
    assert checkout_skill_file.is_file()
    assert workspace.has_usable_origin is False
    assert run_git(source, "status", "--short").stdout == status_before
    assert untracked.read_text(encoding="utf-8") == "keep me\n"


def test_git_workspace_sanitizes_git_failure_output(tmp_path: Path) -> None:
    entry = contribution_entry(source="https://token@example.com/private/skills.git")
    checkout_path = expected_checkout_path(tmp_path, entry)
    clone_command = (
        "git",
        "--no-pager",
        "clone",
        "--",
        entry.source,
        str(checkout_path),
    )
    runner = WorkspaceGitRunner(
        {clone_command: (1, "", "fatal: token@example.com authentication failed")},
    )

    with pytest.raises(ContributionGitError) as exc_info:
        GitWorkspaceAdapter(runner=runner).prepare_workspace(entry, str(tmp_path))

    assert str(exc_info.value) == "git contribution workspace operation failed"
    assert "token" not in str(exc_info.value)
    assert "example.com" not in str(exc_info.value)


def contribution_entry(
    *,
    requirement: str = "platform-skills/code-review",
    skill_name: str = "code-review",
    skill_path: str = "skills/code-review",
    source: str = "git@example.com:example/skills.git",
    source_type: str = "git_url",
    source_revision: str = "a" * 40,
    index_digest: str = f"sha256:{hashlib.sha256(b'').hexdigest()}",
) -> ContributionLockfileEntry:
    return ContributionLockfileEntry(
        requirement=requirement,
        index_name="platform-skills",
        skill_name=skill_name,
        target=".agents/skills/code-review",
        source=source,
        source_type=source_type,
        source_revision=source_revision,
        source_branch="refs/heads/main",
        index_digest=index_digest,
        skill_path=skill_path,
        skill_file=f"{skill_path}/SKILL.md",
        index_schema_version=1,
        installed_tree_digest=f"sha256:{'c' * 64}",
    )


def expected_checkout_path(
    contribution_root: Path,
    entry: ContributionLockfileEntry,
) -> Path:
    source_digest = hashlib.sha256(entry.source.encode()).hexdigest()[:16]
    skill_digest = hashlib.sha256(entry.requirement.encode()).hexdigest()[:8]
    skill_slug = entry.skill_path.replace("/", "-")
    checkout_name = f"{entry.index_name}-{skill_slug}-{skill_digest}"
    return contribution_root / source_digest / checkout_name


def git(checkout_path: Path, *arguments: str) -> tuple[str, ...]:
    return ("git", "--no-pager", "-C", str(checkout_path), *arguments)


def run_git(repository: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    git_executable = which("git")
    if git_executable is None:
        message = "git executable is required"
        raise RuntimeError(message)
    return subprocess.run(  # noqa: S603
        (git_executable, "--no-pager", "-C", str(repository), *arguments),
        check=True,
        capture_output=True,
        text=True,
    )


def write_workspace_marker(checkout_path: Path) -> None:
    marker = checkout_path / ".git" / git_workspace_adapter.WORKSPACE_MARKER_NAME
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("managed by Ritebook\n", encoding="utf-8")


def assert_no_cleanup_commands(commands: list[list[str]]) -> None:
    assert all("checkout" not in command for command in commands)
    assert all("reset" not in command for command in commands)
    assert all("clean" not in command for command in commands)
