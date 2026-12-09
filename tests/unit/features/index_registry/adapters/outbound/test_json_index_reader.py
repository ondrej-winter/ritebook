import json

import pytest

from ritebook.features.index_registry.adapters.outbound.json_index import (
    JsonIndexReader,
)
from ritebook.features.index_registry.application.errors import (
    InvalidPublishedIndexError,
)
from tests.index_registry_catalog_fixtures import catalog_bytes, catalog_digest


def test_json_index_reader_preserves_exact_committed_bytes() -> None:
    content = catalog_bytes(description="Příliš žluťoučký kůň 検証 🔍.")

    result = JsonIndexReader().read_index(content)

    assert result.published_name == "company-skills"
    assert result.schema_version == 1
    assert result.skill_count == 1
    assert result.cacheable_content == content
    assert result.index_digest == catalog_digest(content)


def test_json_index_reader_translates_strict_catalog_errors() -> None:
    with pytest.raises(InvalidPublishedIndexError, match="duplicate member names"):
        JsonIndexReader().read_index(
            b'{"schema_version":1,"schema_version":1}',
        )


def test_json_index_reader_guides_republication_of_unsorted_catalog() -> None:
    payload = json.loads(catalog_bytes())
    payload["skills"].insert(
        0,
        {
            "name": "zulu",
            "path": "zulu",
            "skill_file": "zulu/SKILL.md",
            "description": "Example skill.",
        },
    )

    with pytest.raises(
        InvalidPublishedIndexError,
        match=r"sorted by path.*Republish.*indexes publish",
    ):
        JsonIndexReader().read_index(json.dumps(payload).encode())


def test_json_index_reader_adds_catalog_structure_remediation() -> None:
    content = catalog_bytes().replace(
        b'"quality/code-review"',
        b'"quality/python/code-review"',
    )

    with pytest.raises(
        InvalidPublishedIndexError,
        match="Reorganize skills into root or collection/skill paths",
    ):
        JsonIndexReader().read_index(content)
