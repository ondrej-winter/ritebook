import json
from typing import Any, cast

import pytest

from ritebook.features.skill_installation.adapters.outbound import (
    JsonInstallationStateAdapter,
)
from ritebook.features.skill_installation.application.dtos import (
    InstallationStatus,
    ReconciliationIssue,
)
from ritebook.features.skill_installation.application.errors import (
    InstallationPersistenceError,
)
from tests.skill_installation_support import owned_installation


def test_json_installation_state_renders_deterministic_complete_lockfile() -> None:
    entries = (
        owned_installation(target=".agents/skills/zeta", skill_name="zeta"),
        owned_installation(target=".agents/skills/alpha", skill_name="alpha"),
    )
    adapter = JsonInstallationStateAdapter()

    first = adapter.lockfile(
        entries,
        (),
        "ritebook.lock",
        requirements_file="ritebook.toml",
    )
    second = adapter.lockfile(
        tuple(reversed(entries)),
        (),
        "ritebook.lock",
        requirements_file="ritebook.toml",
    )
    payload = cast("dict[str, Any]", json.loads(first.content))

    assert first.content == second.content
    assert payload["schema_version"] == 3
    assert payload["state"] == "complete"
    assert payload["issues"] == []
    assert [entry["target_id"] for entry in payload["skills"]] == sorted(entry.target_id for entry in entries)
    assert "canonical_target" not in first.content.decode()
    assert "locked_at" not in first.content.decode()
    assert first.private is False


def test_json_installation_state_renders_truthful_partial_lockfile() -> None:
    retained = owned_installation(
        target=".agents/skills/old",
        skill_name="old",
        desired=False,
        status=InstallationStatus.LOCAL_CHANGES,
    )
    issue = ReconciliationIssue(
        code="local-changes",
        target=retained.target,
        requirement=retained.requirement,
        detail="target has local changes and was preserved",
    )

    state_file = JsonInstallationStateAdapter().lockfile(
        (retained,),
        (issue,),
        "ritebook.lock",
        requirements_file="ritebook.toml",
    )
    payload = cast("dict[str, Any]", json.loads(state_file.content))

    assert payload["state"] == "partial"
    assert payload["skills"][0]["desired"] is False
    assert payload["skills"][0]["status"] == "local_changes"
    assert payload["issues"] == [
        {
            "code": "local-changes",
            "target": retained.target,
            "requirement": retained.requirement,
            "detail": "target has local changes and was preserved",
        },
    ]


def test_json_installation_state_rejects_local_source_in_shared_lockfile() -> None:
    entry = owned_installation(source="../local-skills", source_type="local_git_repo")

    with pytest.raises(InstallationPersistenceError, match="portable Git URL"):
        JsonInstallationStateAdapter().lockfile(
            (entry,),
            (),
            "ritebook.lock",
            requirements_file="ritebook.toml",
        )
