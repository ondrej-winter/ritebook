"""Git command recording for skill-contribution adapter tests."""

import subprocess
from collections.abc import Sequence


class RecordingRunner:
    def __init__(
        self,
        responses: dict[tuple[str, ...], tuple[int, str, str]] | None = None,
    ) -> None:
        self.responses = responses or {}
        self.commands: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        recorded = list(command)
        self.commands.append(recorded)
        returncode, stdout, stderr = self.responses.get(tuple(recorded), (0, "", ""))
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)
