from pathlib import Path

import pytest

from ritebook.features.index_registry.adapters.outbound.json_index import (
    JsonIndexReader,
)
from ritebook.features.index_registry.application.errors import (
    InvalidPublishedIndexError,
)
from tests.index_registry_catalog_fixtures import catalog_bytes, catalog_digest


def test_json_index_reader_verifies_cached_digest_before_parsing(
    tmp_path: Path,
) -> None:
    cached_index_path = tmp_path / "ritebook-index.json"
    cached_index_path.write_bytes(b"not-json")

    with pytest.raises(InvalidPublishedIndexError, match="digest"):
        JsonIndexReader().read_skills(
            str(cached_index_path),
            catalog_digest(b"different"),
        )


def test_json_index_reader_parses_cached_bytes_after_digest_verification(
    tmp_path: Path,
) -> None:
    cached_index_path = tmp_path / "custom-cache.json"
    content = catalog_bytes(skills_root="skills")
    cached_index_path.write_bytes(content)

    result = JsonIndexReader().read_skills(
        str(cached_index_path),
        catalog_digest(content),
    )

    assert len(result) == 1
    assert result[0].name == "code-review"
    assert result[0].path == "quality/code-review"
    assert result[0].skill_file == "quality/code-review/SKILL.md"
    assert result[0].description == "Helps review code."
    assert result[0].source_root == "skills"


def test_json_index_reader_translates_cached_parse_errors_after_digest_match(
    tmp_path: Path,
) -> None:
    cached_index_path = tmp_path / "ritebook-index.json"
    content = b"not-json"
    cached_index_path.write_bytes(content)

    with pytest.raises(InvalidPublishedIndexError, match="malformed"):
        JsonIndexReader().read_skills(
            str(cached_index_path),
            catalog_digest(content),
        )


def test_json_index_reader_requires_cached_index_file(tmp_path: Path) -> None:
    with pytest.raises(
        InvalidPublishedIndexError,
        match=r"cached ritebook-index\.json",
    ):
        JsonIndexReader().read_skills(
            str(tmp_path / "missing.json"),
            catalog_digest(b"missing"),
        )
