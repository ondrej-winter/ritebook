"""YAML frontmatter parsing helpers for filesystem adapters."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from typing import TYPE_CHECKING, override

import yaml

from ritebook.adapters.outbound.filesystem.exceptions import SkillFileReadError

if TYPE_CHECKING:
    from collections.abc import Hashable
    from pathlib import Path
    from typing import BinaryIO

FRONTMATTER_DELIMITER = "---"
FRONTMATTER_CONTENT_START_LINE_INDEX = 1
MAX_FRONTMATTER_BYTE_COUNT = 64 * 1024


@dataclass(frozen=True)
class FrontmatterParseError:
    """Adapter-level error for invalid or missing YAML frontmatter."""

    message: str


class _DuplicateMappingKeyError(yaml.YAMLError):
    """Raised when YAML contains an ambiguous duplicate mapping key."""


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate keys in every mapping."""

    @override
    def construct_mapping(
        self,
        node: yaml.nodes.MappingNode,
        deep: bool = False,
    ) -> dict[Hashable, object]:
        mapping: dict[Hashable, object] = {}
        has_merge = False
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                if has_merge:
                    raise _DuplicateMappingKeyError
                has_merge = True
                self._merge_unique(mapping, value_node)
                continue
            if key_node.tag == "tag:yaml.org,2002:value":
                key_node.tag = "tag:yaml.org,2002:str"
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in mapping
            except TypeError as err:
                raise yaml.YAMLError from err
            if duplicate:
                raise _DuplicateMappingKeyError
            # Finish each value before a later alias can use its mapping in a merge.
            mapping[key] = self.construct_object(value_node, deep=True)
        return mapping

    def _merge_unique(self, target: dict[Hashable, object], node: yaml.nodes.Node) -> None:
        sources = node.value if isinstance(node, yaml.nodes.SequenceNode) else (node,)
        for source in sources:
            if not isinstance(source, yaml.nodes.MappingNode):
                raise yaml.YAMLError
            values = self.construct_object(source, deep=True)
            if not isinstance(values, dict):
                raise yaml.YAMLError
            if not target.keys().isdisjoint(values):
                raise _DuplicateMappingKeyError
            target.update(values)


def parse_yaml_frontmatter(skill_file: Path) -> object | FrontmatterParseError:
    """Parse size-bounded YAML frontmatter and validate the file as UTF-8."""
    lines_or_error = _read_frontmatter_lines(skill_file)
    if isinstance(lines_or_error, FrontmatterParseError):
        return lines_or_error
    lines = lines_or_error
    closing_index = _closing_delimiter_index(lines)
    if closing_index is None:
        return FrontmatterParseError(
            "frontmatter must include a closing --- delimiter.",
        )

    try:
        frontmatter = _parse_unique_yaml(
            "\n".join(lines[FRONTMATTER_CONTENT_START_LINE_INDEX:closing_index]),
        )
    except _DuplicateMappingKeyError:
        return FrontmatterParseError(
            "frontmatter must not contain duplicate mapping keys.",
        )
    except (yaml.YAMLError, ValueError, LookupError, AttributeError, OverflowError, RecursionError):
        # SafeLoader's explicit scalar constructors can raise built-in exceptions.
        return FrontmatterParseError("frontmatter must be valid YAML.")
    return frontmatter


def _parse_unique_yaml(content: str) -> object:
    loader = _UniqueKeySafeLoader(content)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _read_frontmatter_lines(
    skill_file: Path,
) -> list[str] | FrontmatterParseError:
    try:
        with skill_file.open("rb") as file:
            opening = file.readline(MAX_FRONTMATTER_BYTE_COUNT + 1)
            if len(opening) > MAX_FRONTMATTER_BYTE_COUNT or opening.rstrip(b"\r\n") != FRONTMATTER_DELIMITER.encode():
                _validate_remaining_utf8(file, prefix=opening)
                return FrontmatterParseError("frontmatter must start on the first line with ---.")
            lines = [FRONTMATTER_DELIMITER]
            byte_count = len(opening)
            while True:
                remaining = MAX_FRONTMATTER_BYTE_COUNT - byte_count
                raw_line = file.readline(remaining + 1)
                if len(raw_line) > remaining:
                    # Preserve the whole-file UTF-8 check without extending the YAML buffer.
                    _validate_remaining_utf8(file, prefix=raw_line)
                    return _frontmatter_size_error()
                if not raw_line:
                    break
                byte_count += len(raw_line)
                lines.append(raw_line.decode("utf-8").rstrip("\r\n"))
                if len(lines) > FRONTMATTER_CONTENT_START_LINE_INDEX and (lines[-1] == FRONTMATTER_DELIMITER):
                    _validate_remaining_utf8(file)
                    break
    except (OSError, UnicodeError) as err:
        msg = f"Unable to read discovered skill file: {skill_file}"
        raise SkillFileReadError(msg) from err
    return lines


def _validate_remaining_utf8(file: BinaryIO, *, prefix: bytes = b"") -> None:
    decoder = codecs.getincrementaldecoder("utf-8")()
    decoder.decode(prefix)
    while chunk := file.read(8192):
        decoder.decode(chunk)
    decoder.decode(b"", final=True)


def _frontmatter_size_error() -> FrontmatterParseError:
    return FrontmatterParseError(
        f"frontmatter must be at most {MAX_FRONTMATTER_BYTE_COUNT} UTF-8 bytes.",
    )


def _closing_delimiter_index(lines: list[str]) -> int | None:
    for index, line in enumerate(
        lines[FRONTMATTER_CONTENT_START_LINE_INDEX:],
        start=FRONTMATTER_CONTENT_START_LINE_INDEX,
    ):
        if line == FRONTMATTER_DELIMITER:
            return index
    return None
