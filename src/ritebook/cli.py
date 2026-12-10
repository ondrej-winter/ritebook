"""Ritebook command-line entry point and composition root."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ritebook.adapters.inbound.cli import run
from ritebook.features.index_registry.adapters.outbound.filesystem_registry import (
    FilesystemIndexRegistry,
)
from ritebook.features.index_registry.adapters.outbound.git import GitSourceAdapter
from ritebook.features.index_registry.adapters.outbound.index_cache import (
    FilesystemIndexCache,
)
from ritebook.features.index_registry.adapters.outbound.json_index import (
    JsonIndexReader,
)
from ritebook.features.index_registry.adapters.outbound.sync_catalog import FilesystemSyncCatalogStorage
from ritebook.features.index_registry.application.use_cases import (
    AddIndex,
    ListIndexes,
    ListSkills,
    SyncCatalogs,
    UpdateIndex,
)
from ritebook.features.publisher.adapters.outbound.json_index import JsonIndexWriter
from ritebook.features.publisher.application.use_cases import PublishIndex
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
    FilesystemSkillInstallerAdapter,
    FilesystemSyncWriterAdapter,
    IndexRegistrySkillCatalogAdapter,
    IndexRegistrySyncCatalogAdapter,
    JsonInstallationStateAdapter,
    LinterCommittedSkillValidatorAdapter,
    SourceRepositoryAdapter,
    TomlRequirementsReader,
)
from ritebook.features.skill_installation.adapters.outbound.filesystem_installer.adapter import snapshot_installed_skill
from ritebook.features.skill_installation.adapters.outbound.toml_requirements.user_writer import (
    TomlUserRequirementsWriter,
)
from ritebook.features.skill_installation.adapters.outbound.tree_digest import (
    canonical_tree_digest,
    inspect_tree_baseline,
)
from ritebook.features.skill_installation.application.use_cases import (
    InstallFromRequirements,
    InstallSkill,
)
from ritebook.features.skill_installation.application.use_cases.initialize_user_requirements import (
    InitializeUserRequirements,
)
from ritebook.features.skill_installation.application.use_cases.reconcile_landed_skills import ReconcileLandedSkills
from ritebook.features.skill_linter.adapters.outbound.filesystem import (
    FilesystemSkillHeaderDiscovery,
)
from ritebook.features.skill_linter.adapters.outbound.publisher_precheck import (
    LinterPublisherPrecheck,
)
from ritebook.features.skill_linter.application.use_cases import (
    LintSkills,
    ValidateSkillFile,
    ValidateSkillHeaders,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Ritebook command-line interface."""
    header_adapter = FilesystemSkillHeaderDiscovery()
    header_validator = ValidateSkillHeaders()
    linter = LintSkills(
        header_discovery=header_adapter,
        header_validator=header_validator,
    )
    single_file_validator = ValidateSkillFile(header_reader=header_adapter, header_validator=header_validator)
    committed_skill_validator = LinterCommittedSkillValidatorAdapter(validator=single_file_validator)
    publisher = PublishIndex(
        precheck=LinterPublisherPrecheck(linter=linter),
        index_writer=JsonIndexWriter(),
        clock=lambda: datetime.now(UTC),
    )
    registry = FilesystemIndexRegistry()
    cache = FilesystemIndexCache()
    git_source = GitSourceAdapter()
    index_reader = JsonIndexReader()
    add_index = AddIndex(
        git_source=git_source,
        index_reader=index_reader,
        registry=registry,
        cache=cache,
        clock=lambda: datetime.now(UTC),
    )
    list_indexes = ListIndexes(registry=registry)
    list_skills = ListSkills(registry=registry, cached_index_reader=index_reader)
    update_index = UpdateIndex(
        git_source=git_source,
        index_reader=index_reader,
        registry=registry,
        cache=cache,
        clock=lambda: datetime.now(UTC),
    )
    installation_catalog = IndexRegistrySkillCatalogAdapter(
        registry=registry,
        index_reader=index_reader,
    )
    source_repository = SourceRepositoryAdapter()
    skill_installer = FilesystemSkillInstallerAdapter()
    installation_state = JsonInstallationStateAdapter()
    installation_transactions = FilesystemInstallationTransactionAdapter()
    install_skill = InstallSkill(
        catalog=installation_catalog,
        source_resolver=source_repository,
        committed_skill_validator=committed_skill_validator,
        installer=skill_installer,
        state=installation_state,
        transactions=installation_transactions,
    )
    install_from_requirements = InstallFromRequirements(
        requirements_reader=TomlRequirementsReader(),
        catalog=IndexRegistrySyncCatalogAdapter(
            catalog=SyncCatalogs(
                registry=registry,
                storage=FilesystemSyncCatalogStorage(),
                git=git_source,
                index_reader=index_reader,
                cached_reader=index_reader,
                cache=cache,
                clock=lambda: datetime.now(UTC),
            ),
        ),
        source_resolver=source_repository,
        committed_skill_validator=committed_skill_validator,
        installer=skill_installer,
        state=installation_state,
        writer=FilesystemSyncWriterAdapter(),
    )
    publish_skill_change = PrepareContribution(
        selection=JsonContributionLockfileReader(),
        review=GitReviewAdapter(
            digest_tree=canonical_tree_digest,
            inspect_baseline=inspect_tree_baseline,
            snapshot_tree=snapshot_installed_skill,
            validator=single_file_validator,
            clock=lambda: datetime.now(UTC),
        ),
        index_regenerator=PublisherIndexRegeneratorAdapter(publisher=publisher),
        landed=InstallationLandedReconciliation(
            ReconcileLandedSkills(state=installation_state, writer=FilesystemSyncWriterAdapter())
        ),
    )
    return run(
        argv,
        linter=linter,
        publisher=publisher,
        add_index=add_index,
        list_indexes=list_indexes,
        list_skills=list_skills,
        update_index=update_index,
        initialize_user_requirements=InitializeUserRequirements(writer=TomlUserRequirementsWriter()),
        install_skill=install_skill,
        install_from_requirements=install_from_requirements,
        publish_skill_change=publish_skill_change,
    )
