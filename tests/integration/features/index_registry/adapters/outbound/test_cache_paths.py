from pathlib import Path

import pytest

from ritebook.features.index_registry.adapters.outbound.cache_paths import (
    UnsafeCachePathError,
    open_owned_cache_directory,
    require_owned_cache_path,
)


def test_managed_cache_validation_accepts_an_absent_candidate_under_a_real_directory(tmp_path: Path) -> None:
    directory = tmp_path / "owned"
    directory.mkdir()

    require_owned_cache_path(directory / "index.json", tmp_path, regular_file=True)

    assert list(directory.iterdir()) == []


def test_managed_cache_validation_rejects_a_link_as_a_directory_component(tmp_path: Path) -> None:
    directory = tmp_path / "owned"
    directory.mkdir()
    link = tmp_path / "view"
    link.symlink_to(directory, target_is_directory=True)

    with pytest.raises(UnsafeCachePathError, match="unsafe entry type"):
        require_owned_cache_path(link / "index.json", tmp_path, regular_file=True)
    with pytest.raises(UnsafeCachePathError, match="unsafe entry type"), open_owned_cache_directory(link, tmp_path):
        pytest.fail("the directory boundary followed a link")

    assert list(directory.iterdir()) == []
