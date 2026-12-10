from __future__ import annotations

from datetime import UTC
from typing import TYPE_CHECKING

import ritebook.cli as cli_module
from ritebook.features.skill_contribution.adapters.outbound.git_review import (
    GitReviewAdapter,
)
from ritebook.features.skill_contribution.adapters.outbound.index_regeneration import (
    PublisherIndexRegeneratorAdapter,
)
from ritebook.features.skill_contribution.adapters.outbound.json_lockfile import (
    JsonContributionLockfileReader,
)
from ritebook.features.skill_contribution.adapters.outbound.landed_reconciliation import (
    InstallationLandedReconciliation,
)
from ritebook.features.skill_contribution.application.use_cases.prepare_contribution import (
    PrepareContribution,
)
from ritebook.features.skill_installation.adapters.outbound import (
    FilesystemInstallationTransactionAdapter,
    FilesystemSyncWriterAdapter,
)
from ritebook.features.skill_installation.application.use_cases import InstallFromRequirements, InstallSkill

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest


def test_main_wires_skill_contribution_with_existing_application_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_ports: dict[str, object] = {}

    def capture_run(
        argv: Sequence[str] | None,
        **ports: object,
    ) -> int:
        assert argv == ["skills", "contribute", "company-skills/code-review"]
        captured_ports.update(ports)
        return 17

    monkeypatch.setattr(cli_module, "run", capture_run)

    exit_code = cli_module.main(
        ["skills", "contribute", "company-skills/code-review"],
    )

    assert exit_code == 17
    sync = captured_ports["install_from_requirements"]
    direct = captured_ports["install_skill"]
    assert isinstance(sync, InstallFromRequirements)
    assert isinstance(direct, InstallSkill)
    assert isinstance(sync._writer, FilesystemSyncWriterAdapter)  # noqa: SLF001
    assert not hasattr(sync, "_transactions")
    assert isinstance(direct._transactions, FilesystemInstallationTransactionAdapter)  # noqa: SLF001
    assert set(captured_ports) == {
        "add_index",
        "initialize_user_requirements",
        "install_from_requirements",
        "install_skill",
        "linter",
        "list_indexes",
        "list_skills",
        "publish_skill_change",
        "publisher",
        "update_index",
    }

    contribution = captured_ports["publish_skill_change"]
    assert isinstance(contribution, PrepareContribution)
    assert isinstance(contribution._selection, JsonContributionLockfileReader)  # noqa: SLF001
    review = contribution._review  # noqa: SLF001
    assert isinstance(review, GitReviewAdapter)
    assert review._clock().tzinfo is UTC  # noqa: SLF001
    regenerator = contribution._index_regenerator  # noqa: SLF001
    assert isinstance(regenerator, PublisherIndexRegeneratorAdapter)
    assert regenerator._publisher is captured_ports["publisher"]  # noqa: SLF001
    assert isinstance(contribution._landed, InstallationLandedReconciliation)  # noqa: SLF001
