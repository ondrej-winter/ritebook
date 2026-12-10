import pytest

from ritebook.shared_kernel.git_sources import require_portable_git_url


@pytest.mark.parametrize(
    "source",
    [
        "file:/catalog",
        "FILE:/catalog",
        "https://bad host.invalid/catalog.git",
        "ssh://host.invalid:port-value/catalog.git",
        "https://host.invalid:65536/catalog.git",
    ],
)
def test_portable_source_rejects_file_urls_and_malformed_remote_authorities(source: str) -> None:
    with pytest.raises(ValueError, match="Git URL") as error:
        require_portable_git_url(source)

    assert source not in str(error.value)


@pytest.mark.parametrize(
    "source",
    ["https://host.invalid/catalog.git", "ssh://[::1]:2222/catalog.git", "git@host.invalid:catalog.git"],
)
def test_portable_source_accepts_supported_remote_authorities(source: str) -> None:
    require_portable_git_url(source)
