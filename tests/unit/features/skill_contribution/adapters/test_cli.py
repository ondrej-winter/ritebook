"""Verify grouped contribution CLI results retain completed reviews on lock errors."""

from io import StringIO

import pytest

from ritebook.adapters.inbound.cli.parser import build_parser
from ritebook.features.skill_contribution.adapters.inbound.cli import run_publish_skill_change
from ritebook.features.skill_contribution.application.dtos import (
    PreparedContribution,
    PublishSkillChangeCommand,
    PublishSkillChangeResult,
    SkillChangeStatus,
)

_REFERENCES = ("platform-skills/code-review", "platform-skills/testing")


class CompletedReviewWithLockfileFailure:
    def __init__(self, detail: str) -> None:
        self.detail = detail

    def execute(self, command: PublishSkillChangeCommand) -> PublishSkillChangeResult:
        assert command.skill_references == _REFERENCES
        assert command.requirements_file == "config/manifest.toml"
        return PublishSkillChangeResult(
            _REFERENCES[0],
            SkillChangeStatus.CHANGED,
            PreparedContribution(
                _REFERENCES[0], "/tmp/a review checkout", "ritebook/review", "a" * 40, review_target="stable"
            ),
            already_upstream=(_REFERENCES[1],),
            review_target="stable",
            lockfile_error=self.detail,
        )


@pytest.mark.parametrize(
    "detail",
    ["prior lockfile bytes were not replaced", "replacement may already be visible; durability was not confirmed"],
)
def test_cli_separately_reports_retained_review_and_failed_lockfile_phase(detail: str) -> None:
    args = build_parser().parse_args(["skills", "contribute", *_REFERENCES, "--file", "config/manifest.toml"])
    stdout, stderr = StringIO(), StringIO()
    status = run_publish_skill_change(
        args, publish_skill_change=CompletedReviewWithLockfileFailure(detail), stdout=stdout, stderr=stderr
    )
    assert status != 0
    assert "Review target: stable" in stdout.getvalue()
    assert "updated ritebook.lock" not in stdout.getvalue()
    assert f"lockfile update for {_REFERENCES[1]} failed: {detail}" in stderr.getvalue()
    assert f"Retained review commit {'a' * 40} in /tmp/a review checkout." in stderr.getvalue()
