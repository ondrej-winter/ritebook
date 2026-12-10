"""Read and validate TOML skill installation requirements."""

import re
import tomllib
from pathlib import Path
from typing import Any, cast

from ritebook.adapters.outbound.filesystem.regular_file import read_regular_file
from ritebook.features.index_registry.application.dtos import DeclaredIndex
from ritebook.features.skill_installation.application.dtos import (
    SkillReference,
    SkillRequirement,
    SkillRequirements,
    require_portable_sync_target,
)
from ritebook.features.skill_installation.application.errors import (
    RequirementsReadError,
)

ROOT_FIELDS = frozenset({"indexes", "targets", "skills"})
INDEX_FIELDS = frozenset({"source", "branch"})
SKILL_FIELDS = frozenset({"name", "target", "target_path"})
TARGET_NICKNAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


class TomlRequirementsReader:
    """TOML-backed adapter for installation requirements files."""

    def read_requirements(self, requirements_file: str) -> SkillRequirements:
        """Read a requirements file and return application-owned DTOs."""
        data = _read_toml(requirements_file)
        _require_fields(data, ROOT_FIELDS, context="requirements file")

        targets = _parse_targets(data.get("targets"))
        skills = _parse_skills(data.get("skills"), targets, requirements_file)
        indexes = _parse_indexes(data.get("indexes"))
        return SkillRequirements(targets=targets, skills=skills, indexes=indexes)


def _parse_indexes(value: object) -> tuple[DeclaredIndex, ...]:
    if value is None:
        return ()
    if not isinstance(value, dict):
        msg = "[indexes] must be a table"
        raise RequirementsReadError(msg)
    indexes: list[DeclaredIndex] = []
    for alias, entry in sorted(cast("dict[str, object]", value).items()):
        if not isinstance(entry, dict):
            msg = "declared index must be a table"
            raise RequirementsReadError(msg)
        declaration = cast("dict[str, object]", entry)
        if declaration.keys() - INDEX_FIELDS:
            msg = "declared index contains an unknown field"
            raise RequirementsReadError(msg)
        source = declaration.get("source")
        branch = declaration.get("branch")
        if not isinstance(source, str) or (branch is not None and not isinstance(branch, str)):
            msg = "declared index requires a string source and accepts an optional string branch"
            raise RequirementsReadError(msg)
        try:
            indexes.append(DeclaredIndex(alias=alias, source=source, branch=branch))
        except ValueError as err:
            raise RequirementsReadError(str(err)) from err
    return tuple(indexes)


def _read_toml(requirements_file: str) -> dict[str, Any]:
    try:
        data = tomllib.loads(read_regular_file(Path(requirements_file)).decode("utf-8"))
    except FileNotFoundError as err:
        msg = f"requirements file does not exist: {requirements_file}"
        raise RequirementsReadError(msg) from err
    except OSError as err:
        msg = f"requirements file must be a readable regular file: {requirements_file}"
        raise RequirementsReadError(msg) from err
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        msg = f"requirements file is invalid TOML: {requirements_file}"
        raise RequirementsReadError(msg) from err

    if not isinstance(data, dict):
        msg = "requirements file root must be a table"
        raise RequirementsReadError(msg)
    return data


def _parse_targets(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        msg = "[targets] must be a table"
        raise RequirementsReadError(msg)
    target_values = cast("dict[str, object]", value)

    targets: dict[str, str] = {}
    for nickname, target_path in target_values.items():
        if not TARGET_NICKNAME_PATTERN.fullmatch(nickname):
            msg = "target nickname must contain only ASCII letters, digits, underscores, or hyphens"
            raise RequirementsReadError(msg)
        if not isinstance(target_path, str) or not target_path:
            msg = f"target {nickname} must be a non-empty string path"
            raise RequirementsReadError(msg)
        try:
            targets[nickname] = require_portable_sync_target(target_path)
        except ValueError as err:
            raise RequirementsReadError(str(err)) from err
    return targets


def _parse_skills(
    value: object,
    targets: dict[str, str],
    requirements_file: str,
) -> tuple[SkillRequirement, ...]:
    if not isinstance(value, list):
        msg = "[[skills]] must be an array of tables"
        raise RequirementsReadError(msg)

    skills: list[SkillRequirement] = []
    for entry in value:
        if not isinstance(entry, dict):
            msg = "each [[skills]] entry must be a table"
            raise RequirementsReadError(msg)
        skill_entry = cast("dict[str, Any]", entry)
        _require_fields(skill_entry, SKILL_FIELDS, context="skill entry")
        skills.append(_parse_skill(skill_entry, targets, requirements_file))
    return tuple(skills)


def _parse_skill(
    entry: dict[str, Any],
    targets: dict[str, str],
    requirements_file: str,
) -> SkillRequirement:
    name = entry.get("name")
    if not isinstance(name, str) or not name:
        msg = "skill entry name must be a non-empty string"
        raise RequirementsReadError(msg)
    try:
        SkillReference.parse(name)
    except ValueError as err:
        raise RequirementsReadError(str(err)) from err

    target = _optional_string(entry, "target")
    target_path = _optional_string(entry, "target_path")
    if (target is None) == (target_path is None):
        msg = "skill entries must define exactly one of target or target_path"
        raise RequirementsReadError(msg)
    if target is not None and target not in targets:
        msg = f"target nickname {target} is not defined in {requirements_file}"
        raise RequirementsReadError(msg)

    try:
        if target_path is not None:
            target_path = require_portable_sync_target(target_path)
        return SkillRequirement(name=name, target=target, target_path=target_path)
    except ValueError as err:
        raise RequirementsReadError(str(err)) from err


def _optional_string(entry: dict[str, Any], field_name: str) -> str | None:
    value = entry.get(field_name)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        msg = f"skill entry {field_name} must be a non-empty string"
        raise RequirementsReadError(msg)
    return value


def _require_fields(
    value: dict[str, Any],
    allowed_fields: frozenset[str],
    *,
    context: str,
) -> None:
    unknown_fields = sorted(set(value) - allowed_fields)
    if unknown_fields:
        unknown = ", ".join(unknown_fields)
        msg = f"unknown field in {context}: {unknown}"
        raise RequirementsReadError(msg)
