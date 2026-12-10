"""Filesystem scope and temporary candidates for checkout-driven sync."""

from __future__ import annotations

import hashlib
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from ritebook.features.index_registry.adapters.outbound.cache_paths import (
    DEFAULT_CACHE_ROOT,
    canonical_filesystem_location,
    canonical_registry_path,
    is_symlink_free_under_home,
)
from ritebook.features.index_registry.application.dtos import SyncRegistryPaths
from ritebook.features.index_registry.application.errors import IndexCacheError

if TYPE_CHECKING:
    from collections.abc import Generator


class FilesystemSyncCatalogStorage:
    """Keep project bindings outside checkout trees in managed user state."""

    def registry_paths(
        self, requirements_file: str, registry_path: str | None, *, uses_project_registry: bool
    ) -> SyncRegistryPaths:
        """Key project registry identity by the canonical selected manifest."""
        try:
            manifest = canonical_filesystem_location(Path(requirements_file).expanduser())
            digest = hashlib.sha256(str(manifest).encode("utf-8")).hexdigest()
            project = Path(DEFAULT_CACHE_ROOT).expanduser() / "projects" / digest / "indexes.json"
            if uses_project_registry:
                self.require_managed_project_path(str(project))
                self.require_managed_project_path(str(project.with_name("indexes.json.lock")))
            return SyncRegistryPaths(
                global_registry=str(canonical_registry_path(registry_path)),
                project_registry=str(canonical_registry_path(str(project))),
            )
        except (OSError, RuntimeError) as err:
            msg = "unable to resolve the selected catalog registry scope"
            raise IndexCacheError(msg) from err

    def require_managed_project_path(self, path: str) -> None:
        """Reject symlinks before operating on managed project state."""
        if not is_symlink_free_under_home(Path(path)):
            msg = "managed project index path contains a symbolic link or is unavailable"
            raise IndexCacheError(msg)

    @contextmanager
    def stage_index(self, content: bytes) -> Generator[str]:
        """Expose exact index bytes without publishing a cache generation."""
        try:
            scratch = tempfile.TemporaryDirectory(prefix="ritebook-catalog-")
        except OSError as err:
            msg = "unable to create a temporary workspace for a verified catalog"
            raise IndexCacheError(msg) from err
        failure: BaseException | None = None
        try:
            path = Path(scratch.name) / "ritebook-index.json"
            try:
                path.write_bytes(content)
            except OSError as err:
                msg = "unable to stage a verified catalog"
                raise IndexCacheError(msg) from err
            yield str(path)
        except BaseException as err:
            failure = err
            raise
        finally:
            try:
                scratch.cleanup()
            except OSError as err:
                msg = f"unable to clean up verified catalog staging; inspect {scratch.name} before rerunning"
                if failure is None:
                    msg += "; the selected binding may already have advanced"
                    raise IndexCacheError(msg) from err
                failure.add_note(msg)
