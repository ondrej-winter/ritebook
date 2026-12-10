from pathlib import Path

import pytest

from tests.e2e.conftest import run_git


def test_e2e_git_failure_reports_command_status_and_git_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LC_ALL", "C")
    with pytest.raises(AssertionError) as error:
        run_git(tmp_path, "ritebook-missing-fixture-command")

    message = str(error.value)
    assert "ritebook-missing-fixture-command" in message
    assert "returncode: 1" in message
    assert "not a git command" in message
