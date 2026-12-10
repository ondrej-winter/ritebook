"""Prepare and activate verified catalog bindings for one sync invocation."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ritebook.features.index_registry.application.dtos import (
    AliasOrigin,
    IndexSourceType,
    RegisteredIndex,
    SyncCatalogCandidate,
)
from ritebook.features.index_registry.application.errors import (
    DamagedIndexGenerationError,
    IndexCacheError,
    IndexRegistryError,
    IndexSourceError,
    RegistryDurabilityError,
)
from ritebook.shared_kernel import format_canonical_utc_timestamp
from ritebook.shared_kernel.git_sources import require_portable_git_url

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from datetime import datetime

    from ritebook.features.index_registry.application.dtos import (
        DeclaredIndex,
        PublishedIndex,
        SyncCatalogQuery,
        SyncRegistryPaths,
    )
    from ritebook.features.index_registry.application.ports import (
        CachedIndexReaderPort,
        IndexCachePort,
        IndexRegistryTransaction,
        IndexSourceReaderPort,
        SyncCatalogStoragePort,
        SyncGitSourcePort,
        SyncIndexRegistryPort,
    )


@dataclass(frozen=True)
class _Binding:
    alias: str
    declaration: DeclaredIndex | None
    path: str
    registry: IndexRegistryTransaction
    previous: RegisteredIndex | None


@dataclass(frozen=True)
class _PendingBinding:
    binding: _Binding
    candidate: SyncCatalogCandidate
    published: PublishedIndex


class _CatalogSession:
    def __init__(
        self,
        candidates: tuple[SyncCatalogCandidate, ...],
        activate: Callable[[], None],
    ) -> None:
        self._candidates = candidates
        self._activate = activate

    @property
    def candidates(self) -> tuple[SyncCatalogCandidate, ...]:
        """Return verified entries for target planning."""
        return self._candidates

    def activate(self) -> None:
        """Commit confirmed candidates exactly once."""
        callback, self._activate = self._activate, _no_activation
        callback()

    def close(self) -> None:
        """Do not permit activation after releasing the registry locks."""
        self._activate = _closed_session


class SyncCatalogs:
    """Keep candidate selection separate from activation under registry locks."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        registry: SyncIndexRegistryPort,
        storage: SyncCatalogStoragePort,
        git: SyncGitSourcePort,
        index_reader: IndexSourceReaderPort,
        cached_reader: CachedIndexReaderPort,
        cache: IndexCachePort,
        clock: Callable[[], datetime],
    ) -> None:
        """Initialize registry, catalog, and Git boundary dependencies."""
        self._registry = registry
        self._storage = storage
        self._git = git
        self._index_reader = index_reader
        self._cached_reader = cached_reader
        self._cache = cache
        self._clock = clock

    @contextmanager
    def prepare(self, query: SyncCatalogQuery) -> Generator[_CatalogSession]:
        """Expose complete candidates under locks; leave bindings untouched until activation."""
        with ExitStack() as stack:
            session = self._session(query, stack)
            stack.callback(session.close)
            yield session

    def _session(self, query: SyncCatalogQuery, stack: ExitStack) -> _CatalogSession:
        if not query.aliases:
            return _CatalogSession((), _no_activation)
        references = dict.fromkeys(query.aliases)
        declared = {item.alias: item for item in query.declarations if item.alias in references}
        paths = self._storage.registry_paths(
            query.requirements_file,
            query.registry_path,
            uses_project_registry=bool(declared),
        )
        registries = self._locked_registries(paths, query, declared, stack)
        bindings = tuple(_binding(alias, declared.get(alias), paths, registries) for alias in sorted(references))
        for binding in bindings:
            _validate_binding(binding, skip_refresh=query.skip_refresh)
        if query.skip_refresh:
            return _CatalogSession(tuple(self._reuse(binding) for binding in bindings), _no_activation)
        pending = tuple(self._stage(binding, stack) for binding in bindings)
        return _CatalogSession(
            tuple(item.candidate for item in pending),
            lambda: self._activate(pending),
        )

    def _locked_registries(
        self,
        paths: SyncRegistryPaths,
        query: SyncCatalogQuery,
        declared: dict[str, DeclaredIndex],
        stack: ExitStack,
    ) -> dict[str, IndexRegistryTransaction]:
        global_write = not query.skip_refresh and any(alias not in declared for alias in query.aliases)
        scopes = {paths.global_registry: global_write}
        if declared:
            if paths.project_registry in scopes:
                msg = "global registry override must not select Ritebook's project-managed registry"
                raise IndexRegistryError(msg)
            scopes[paths.project_registry] = not query.skip_refresh
        return {
            path: stack.enter_context(
                self._registry.write_transaction(path) if write else self._registry.read_transaction(path)
            )
            for path, write in sorted(scopes.items())
        }

    def _reuse(self, binding: _Binding) -> SyncCatalogCandidate:
        entry = _previous_binding(binding)
        project_path = binding.path if binding.declaration is not None else None
        if project_path is not None:
            try:
                expected_cache_path = self._managed_index_path(binding, entry.index_digest)
            except IndexRegistryError as err:
                raise IndexRegistryError(_reuse_guidance(binding)) from err
            if entry.cached_index_path != expected_cache_path:
                raise IndexRegistryError(_reuse_guidance(binding))
        try:
            self._git.verify_bound_commit(entry, registry_path=binding.path, project_scoped=project_path is not None)
        except IndexRegistryError as err:
            msg = f"{binding.alias}: {err}; {_reuse_guidance(binding)}"
            raise IndexRegistryError(msg) from err
        try:
            skills = self._cached_reader.read_skills(entry.cached_index_path, entry.index_digest)
        except (IndexRegistryError, OSError, ValueError) as err:
            raise IndexRegistryError(_reuse_guidance(binding)) from err
        return SyncCatalogCandidate(index=entry, skills=skills)

    def _stage(self, binding: _Binding, stack: ExitStack) -> _PendingBinding:
        try:
            previous = binding.previous
            if binding.declaration is not None:
                source = self._git.prepare_declared(binding.declaration, binding.path)
            else:
                previous = _previous_binding(binding)
                source = self._git.refresh_source(
                    source=previous.source,
                    source_type=previous.source_type,
                    source_branch=previous.source_branch,
                    source_cache_path=previous.source_cache_path,
                    cache_root=None,
                    registry_path=binding.path,
                )
            if source.source_cache_path is not None and not any(
                item.source_cache_path == source.source_cache_path for item in binding.registry.list()
            ):
                stack.callback(self._discard_unreferenced_source, binding, source.source, source.source_cache_path)
            published = self._index_reader.read_index(source.index_content)
            staged = stack.enter_context(self._storage.stage_index(published.cacheable_content))
            skills = self._cached_reader.read_skills(staged, published.index_digest)
            timestamp = format_canonical_utc_timestamp(self._clock(), field_name="Index registry timestamp")
            return _PendingBinding(
                binding=binding,
                published=published,
                candidate=SyncCatalogCandidate(
                    index=RegisteredIndex(
                        name=binding.alias,
                        published_name=published.published_name,
                        alias_origin=previous.alias_origin if previous is not None else AliasOrigin.EXPLICIT,
                        source=source.source,
                        source_type=source.source_type,
                        source_revision=source.source_revision,
                        source_branch=source.source_branch,
                        index_digest=published.index_digest,
                        source_cache_path=source.source_cache_path,
                        cached_index_path=staged,
                        source_schema_version=published.schema_version,
                        skill_count=published.skill_count,
                        added_at=previous.added_at if previous is not None else timestamp,
                        updated_at=timestamp,
                    ),
                    skills=skills,
                ),
            )
        except (IndexRegistryError, OSError, ValueError) as err:
            msg = f"unable to refresh referenced index {binding.alias}: {err}"
            raise IndexRegistryError(msg) from err

    def _activate(self, pending: tuple[_PendingBinding, ...]) -> None:
        with ExitStack() as cleanup:
            cleanup.callback(self._discard_superseded_sources, pending)
            try:
                for item in pending:
                    self._commit_binding(item)
            except RegistryDurabilityError:
                # Either registry snapshot may survive a system crash.
                cleanup.pop_all()
                raise

    def _discard_superseded_sources(self, pending: tuple[_PendingBinding, ...]) -> None:
        # A later candidate can take over a clone released by an earlier alias.
        for item in pending:
            previous = item.binding.previous
            if previous is not None and previous.source_cache_path is not None:
                self._discard_unreferenced_source(item.binding, previous.source, previous.source_cache_path)

    def _commit_binding(self, item: _PendingBinding) -> None:
        binding = item.binding
        previous = binding.previous
        previous_path = previous.cached_index_path if previous is not None else None
        try:
            try:
                cached_path = self._write_index(item, previous_path, force=False)
            except DamagedIndexGenerationError:
                if binding.declaration is None:
                    raise
                # Project aliases have no standalone force-update command.
                cached_path = self._write_index(item, previous_path, force=True)
            try:
                binding.registry.upsert(replace(item.candidate.index, cached_index_path=cached_path))
            except RegistryDurabilityError:
                raise
            except IndexRegistryError:
                if cached_path != previous_path:
                    self._discard_index(binding, cached_path)
                raise
        except RegistryDurabilityError:
            raise
        except (IndexRegistryError, OSError) as err:
            msg = f"unable to activate verified index {binding.alias}: {err}"
            raise IndexRegistryError(msg) from err
        if previous_path is not None and previous_path != cached_path:
            self._discard_index(binding, previous_path)

    def _write_index(self, item: _PendingBinding, previous_path: str | None, *, force: bool) -> str:
        if item.binding.declaration is not None:
            self._managed_index_path(item.binding, item.published.index_digest)
        return self._cache.write_index(
            name=item.binding.alias,
            content=item.published.cacheable_content,
            index_digest=item.published.index_digest,
            cache_root=None,
            preserve_path=previous_path,
            registry_path=item.binding.path,
            force=force,
        )

    def _managed_index_path(self, binding: _Binding, digest: str) -> str:
        path = self._cache.cached_index_path(
            name=binding.alias, index_digest=digest, cache_root=None, registry_path=binding.path
        )
        self._storage.require_managed_project_path(path)
        return path

    def _discard_index(self, binding: _Binding, path: str) -> None:
        with suppress(IndexCacheError):
            if binding.declaration is not None:
                self._storage.require_managed_project_path(path)
            self._cache.discard_index(
                name=binding.alias, cached_index_path=path, cache_root=None, registry_path=binding.path
            )

    def _discard_unreferenced_source(self, binding: _Binding, source: str, path: str) -> None:
        if not any(item.source_cache_path == path for item in binding.registry.list()):
            with suppress(IndexCacheError, IndexSourceError):
                if binding.declaration is not None:
                    self._storage.require_managed_project_path(path)
                self._git.discard_source(
                    source=source, source_cache_path=path, cache_root=None, registry_path=binding.path
                )


def _binding(
    alias: str,
    declaration: DeclaredIndex | None,
    paths: SyncRegistryPaths,
    registries: dict[str, IndexRegistryTransaction],
) -> _Binding:
    if declaration is not None:
        global_entry = registries[paths.global_registry].get(alias)
        if global_entry is not None and not _matches_source(global_entry, declaration):
            msg = f"local alias {alias} has a different global source; resolve the registration or project declaration"
            raise IndexRegistryError(msg)
        path = paths.project_registry
    else:
        path = paths.global_registry
    registry = registries[path]
    return _Binding(alias, declaration, path, registry, registry.get(alias))


def _validate_binding(binding: _Binding, *, skip_refresh: bool) -> None:
    previous = binding.previous
    declaration = binding.declaration
    if declaration is None and previous is None:
        msg = f"local alias {binding.alias} is not registered; run indexes add or declare it in the requirements file"
        raise IndexRegistryError(msg)
    if declaration is None and previous is not None:
        _require_portable_registration(previous)
    if (
        skip_refresh
        and declaration is not None
        and (
            previous is None
            or not _matches_source(previous, declaration)
            or (declaration.branch is not None and previous.source_branch != declaration.branch)
        )
    ):
        raise IndexRegistryError(_reuse_guidance(binding))


def _matches_source(entry: RegisteredIndex, declaration: DeclaredIndex) -> bool:
    return entry.source_type == IndexSourceType.GIT_URL and entry.source == declaration.source


def _require_portable_registration(entry: RegisteredIndex) -> None:
    try:
        if entry.source_type == IndexSourceType.GIT_URL:
            require_portable_git_url(entry.source)
            return
    except ValueError as err:
        raise IndexRegistryError(_portable_registration_guidance(entry.name)) from err
    raise IndexRegistryError(_portable_registration_guidance(entry.name))


def _portable_registration_guidance(alias: str) -> str:
    return (
        f"ritebook.lock requires a portable Git URL source for {alias}; "
        "register the index from a Git URL and rerun skills sync"
    )


def _previous_binding(binding: _Binding) -> RegisteredIndex:
    if binding.previous is None:
        raise IndexRegistryError(_reuse_guidance(binding))
    return binding.previous


def _reuse_guidance(binding: _Binding) -> str:
    if binding.declaration is not None:
        return f"no matching verified project binding for {binding.alias}; run normal skills sync"
    return f"unable to verify the binding for {binding.alias}; run indexes update {binding.alias} --force"


def _no_activation() -> None:
    """Skip-refresh and empty catalogs have no bindings to commit."""


def _closed_session() -> None:
    msg = "sync catalog session is closed"
    raise IndexRegistryError(msg)
