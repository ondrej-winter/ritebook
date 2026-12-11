from pathlib import Path

import pytest

from ritebook.adapters.outbound.filesystem import frontmatter as yaml_adapter
from ritebook.features.skill_linter.adapters.outbound.filesystem import (
    FilesystemSkillHeaderDiscovery,
)
from ritebook.features.skill_linter.application.dtos import (
    LintSkillsCommand,
    SkillValidationIssue,
    ValidatedSkill,
    ValidatedSkillFile,
    ValidateSkillFileCommand,
)
from ritebook.features.skill_linter.application.errors import LintSkillsDiscoveryError
from ritebook.features.skill_linter.application.use_cases import LintSkills, ValidateSkillFile, ValidateSkillHeaders


def test_discover_headers_parses_nested_skill_frontmatter(tmp_path: Path) -> None:
    write_skill(
        tmp_path / "zeta" / "SKILL.md",
        frontmatter(name="zeta", description="Zeta skill."),
    )
    write_skill(
        tmp_path / "group" / "alpha" / "SKILL.md",
        frontmatter(name="alpha", description="Alpha skill."),
    )

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 2
    assert result.issues == ()
    assert [(header.skill_file, header.expected_name) for header in result.headers] == [
        ("group/alpha/SKILL.md", "alpha"),
        ("zeta/SKILL.md", "zeta"),
    ]
    assert result.headers[0].frontmatter == {
        "name": "alpha",
        "description": "Alpha skill.",
    }


def test_read_header_parses_one_explicit_deep_skill_without_catalog_discovery(
    tmp_path: Path,
) -> None:
    skill_file = tmp_path / "one" / "two" / "three" / "code-review" / "SKILL.md"
    write_skill(
        skill_file,
        frontmatter(name="code-review", description="  Helps review code.  "),
    )

    result = FilesystemSkillHeaderDiscovery().read_header(
        str(skill_file),
        "code-review",
    )

    assert not hasattr(result, "message")
    assert result.skill_file == str(skill_file)
    assert result.expected_name == "code-review"
    assert result.frontmatter == {
        "name": "code-review",
        "description": "Helps review code.",
    }


def test_read_header_translates_unreadable_utf8_to_issue(tmp_path: Path) -> None:
    skill_file = tmp_path / "code-review" / "SKILL.md"
    skill_file.parent.mkdir()
    skill_file.write_bytes(b"---\nname: code-review\ndescription: \xff\n---\n")

    result = FilesystemSkillHeaderDiscovery().read_header(
        str(skill_file),
        "code-review",
    )

    assert result == SkillValidationIssue(
        skill_file=str(skill_file),
        message="skill file must be readable UTF-8 text.",
    )


def test_discover_headers_reports_zero_segment_candidate_before_frontmatter(
    tmp_path: Path,
) -> None:
    write_skill(tmp_path / "SKILL.md", "not valid frontmatter")

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 1
    assert result.headers == ()
    assert [issue.format() for issue in result.issues] == [
        "SKILL.md: Catalog path is not a literal relative POSIX path: '.'.",
    ]


def test_discover_headers_reports_invalid_and_over_deep_paths_deterministically(
    tmp_path: Path,
) -> None:
    write_skill(
        tmp_path / "valid" / "SKILL.md",
        frontmatter(name="valid"),
    )
    write_skill(
        tmp_path / "BadCollection" / "skill" / "SKILL.md",
        "not valid frontmatter",
    )
    write_skill(
        tmp_path / "collection" / "nested" / "skill" / "SKILL.md",
        "not valid frontmatter",
    )

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 3
    assert [header.skill_file for header in result.headers] == ["valid/SKILL.md"]
    assert [issue.format() for issue in result.issues] == [
        (
            "BadCollection/skill/SKILL.md: Catalog path contains a non-canonical "
            "identifier segment: 'BadCollection/skill'."
        ),
        ("collection/nested/skill/SKILL.md: Catalog path must contain one or two segments: 'collection/nested/skill'."),
    ]


def test_discovery_rejects_reserved_collection_before_parsing_header(tmp_path: Path) -> None:
    write_skill(tmp_path / "con" / "sample" / "SKILL.md", "not valid frontmatter")

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 1
    assert result.headers == ()
    assert [issue.format() for issue in result.issues] == [
        "con/sample/SKILL.md: Catalog path contains a non-portable segment: 'con/sample'.",
    ]


def test_discover_headers_reports_every_mixed_skill_collection_child(
    tmp_path: Path,
) -> None:
    write_skill(tmp_path / "quality" / "SKILL.md", frontmatter(name="quality"))
    write_skill(
        tmp_path / "quality" / "alpha" / "SKILL.md",
        frontmatter(name="alpha"),
    )
    write_skill(
        tmp_path / "quality" / "zeta" / "SKILL.md",
        frontmatter(name="zeta"),
    )

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 3
    assert [header.skill_file for header in result.headers] == ["quality/SKILL.md"]
    assert [issue.format() for issue in result.issues] == [
        (
            "quality/alpha/SKILL.md: Catalog node cannot be both a root skill and a "
            "collection: 'quality' conflicts with 'quality/alpha'."
        ),
        (
            "quality/zeta/SKILL.md: Catalog node cannot be both a root skill and a "
            "collection: 'quality' conflicts with 'quality/zeta'."
        ),
    ]


def test_discover_headers_skips_hidden_directories(tmp_path: Path) -> None:
    write_skill(tmp_path / "visible" / "SKILL.md", frontmatter(name="visible"))
    write_skill(tmp_path / ".hidden" / "SKILL.md", frontmatter(name="hidden"))
    write_skill(
        tmp_path / "visible" / ".nested-hidden" / "SKILL.md",
        frontmatter(name="nested-hidden"),
    )

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 1
    assert [header.skill_file for header in result.headers] == ["visible/SKILL.md"]
    assert result.issues == ()


def test_discover_headers_rejects_skill_file_directly_at_skills_root(
    tmp_path: Path,
) -> None:
    write_skill(tmp_path / "SKILL.md", frontmatter(name=tmp_path.name))

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 1
    assert result.headers == ()
    assert [issue.format() for issue in result.issues] == [
        "SKILL.md: Catalog path is not a literal relative POSIX path: '.'.",
    ]


@pytest.mark.parametrize(
    ("content", "expected_message"),
    [
        (
            "# Missing frontmatter\n",
            "frontmatter must start on the first line with ---.",
        ),
        (
            "---\nname: alpha\n# Missing close\n",
            "frontmatter must include a closing --- delimiter.",
        ),
        ("---\nname: [unterminated\n---\n", "frontmatter must be valid YAML."),
    ],
)
def test_discover_headers_reports_frontmatter_parse_issues(
    tmp_path: Path,
    content: str,
    expected_message: str,
) -> None:
    write_skill(tmp_path / "alpha" / "SKILL.md", content)

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 1
    assert result.headers == ()
    assert [issue.format() for issue in result.issues] == [
        f"alpha/SKILL.md: {expected_message}",
    ]


def test_invalid_typed_yaml_is_reported_by_both_header_boundaries(tmp_path: Path) -> None:
    invalid_file = tmp_path / "alpha" / "SKILL.md"
    write_skill(invalid_file, "---\nname: alpha\ndescription: !!timestamp not-a-date\n---\n")
    write_skill(tmp_path / "zeta" / "SKILL.md", "---\nname: [unclosed\n---\n")
    adapter = FilesystemSkillHeaderDiscovery()

    discovery = adapter.discover_headers(str(tmp_path))
    explicit = adapter.read_header(str(invalid_file), "alpha")

    assert discovery.discovered_skill_count == 2
    assert tuple(issue.format() for issue in discovery.issues) == (
        "alpha/SKILL.md: frontmatter must be valid YAML.",
        "zeta/SKILL.md: frontmatter must be valid YAML.",
    )
    assert isinstance(explicit, SkillValidationIssue)
    assert explicit.message == "frontmatter must be valid YAML."


def test_yaml_numeric_conversion_failure_is_reported_by_both_header_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = tmp_path / "alpha" / "SKILL.md"
    write_skill(alpha, frontmatter(name="alpha"))
    write_skill(tmp_path / "zeta" / "SKILL.md", frontmatter(name="zeta"))
    parse = yaml_adapter._parse_unique_yaml  # noqa: SLF001

    def parse_with_conversion_failure(content: str) -> object:
        if content.startswith("name: alpha\n"):
            msg = "private parser detail"
            raise OverflowError(msg)
        return parse(content)

    monkeypatch.setattr(yaml_adapter, "_parse_unique_yaml", parse_with_conversion_failure)
    adapter = FilesystemSkillHeaderDiscovery()

    discovery = adapter.discover_headers(str(tmp_path))
    explicit = adapter.read_header(str(alpha), "alpha")

    message = "frontmatter must be valid YAML."
    assert discovery.discovered_skill_count == 2
    assert [header.skill_file for header in discovery.headers] == ["zeta/SKILL.md"]
    assert discovery.issues == (SkillValidationIssue("alpha/SKILL.md", message),)
    assert explicit == SkillValidationIssue(str(alpha), message)


@pytest.mark.parametrize("line_ending", [b"\n", b"\r\n"])
def test_both_apis_accept_valid_frontmatter_at_the_exact_byte_limit(tmp_path: Path, line_ending: bytes) -> None:
    skill_file = tmp_path / "alpha" / "SKILL.md"
    skill_file.parent.mkdir()
    prefix = line_ending.join((b"---", b"name: alpha", b'description: "  Alpha skill.  "', b"# "))
    suffix = line_ending.join((b"", b"---", b""))
    header = prefix + b"x" * (65_536 - len(prefix) - len(suffix)) + suffix
    body = "# Body can exceed the frontmatter bound\n" + "ě" * 65_536
    skill_file.write_bytes(header + body.encode("utf-8"))
    adapter = FilesystemSkillHeaderDiscovery()
    validator = ValidateSkillHeaders()

    lint = LintSkills(header_discovery=adapter, header_validator=validator).execute(LintSkillsCommand(str(tmp_path)))
    explicit = ValidateSkillFile(header_reader=adapter, header_validator=validator).execute(
        ValidateSkillFileCommand(str(skill_file), "alpha")
    )

    assert lint.issues == explicit.issues == ()
    assert lint.validated_skills == (ValidatedSkill("alpha", "alpha", "alpha/SKILL.md", "Alpha skill."),)
    assert explicit.validated_skill == ValidatedSkillFile("alpha", "Alpha skill.")


def test_both_apis_report_missing_closing_delimiter_at_the_exact_byte_limit(tmp_path: Path) -> None:
    skill_file = tmp_path / "alpha" / "SKILL.md"
    skill_file.parent.mkdir()
    prefix = b"---\nname: alpha\ndescription: Alpha skill.\n# "
    skill_file.write_bytes(prefix + b"x" * (65_536 - len(prefix)))
    adapter = FilesystemSkillHeaderDiscovery()
    validator = ValidateSkillHeaders()

    lint = LintSkills(header_discovery=adapter, header_validator=validator).execute(LintSkillsCommand(str(tmp_path)))
    explicit = ValidateSkillFile(header_reader=adapter, header_validator=validator).execute(
        ValidateSkillFileCommand(str(skill_file), "alpha")
    )

    message = "frontmatter must include a closing --- delimiter."
    assert lint.validated_skills == ()
    assert lint.issues == (SkillValidationIssue("alpha/SKILL.md", message),)
    assert explicit.validated_skill is None
    assert explicit.issues == (SkillValidationIssue(str(skill_file), message),)


@pytest.mark.parametrize(
    "prefix",
    [
        b"---\nname: alpha\ndescription: Alpha skill.\n---\n",
        b"# No frontmatter\n",
        b"---\nname: alpha\ndescription: Alpha skill.\n# " + b"x" * 65_536 + b"\n---\n",
    ],
    ids=["valid-header", "missing-header", "oversized-header"],
)
def test_both_apis_require_valid_utf8_in_the_body(tmp_path: Path, prefix: bytes) -> None:
    skill_file = tmp_path / "alpha" / "SKILL.md"
    skill_file.parent.mkdir()
    skill_file.write_bytes(prefix + b"# Invalid body: \xff\n")
    adapter = FilesystemSkillHeaderDiscovery()
    validator = ValidateSkillHeaders()

    lint = LintSkills(header_discovery=adapter, header_validator=validator).execute(LintSkillsCommand(str(tmp_path)))
    explicit = ValidateSkillFile(header_reader=adapter, header_validator=validator).execute(
        ValidateSkillFileCommand(str(skill_file), "alpha")
    )

    message = "skill file must be readable UTF-8 text."
    assert lint.discovered_skill_count == 1
    assert lint.validated_skills == ()
    assert lint.issues == (SkillValidationIssue("alpha/SKILL.md", message),)
    assert explicit.validated_skill is None
    assert explicit.issues == (SkillValidationIssue(str(skill_file), message),)


def test_discover_headers_reports_invalid_utf8_and_continues(
    tmp_path: Path,
) -> None:
    write_skill(tmp_path / "alpha" / "SKILL.md", frontmatter(name="alpha"))
    invalid_file = tmp_path / "beta" / "SKILL.md"
    invalid_file.parent.mkdir(parents=True)
    invalid_file.write_bytes(b"---\nname: beta\ndescription: \xff\n---\n")

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 2
    assert [header.skill_file for header in result.headers] == ["alpha/SKILL.md"]
    assert [issue.format() for issue in result.issues] == [
        "beta/SKILL.md: skill file must be readable UTF-8 text.",
    ]


def test_discover_headers_reports_read_failure_and_continues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readable_file = tmp_path / "alpha" / "SKILL.md"
    unreadable_file = tmp_path / "beta" / "SKILL.md"
    write_skill(readable_file, frontmatter(name="alpha"))
    write_skill(unreadable_file, frontmatter(name="beta"))
    original_open = Path.open

    def fail_selected_file(path: Path, *args: object, **kwargs: object) -> object:
        if path == unreadable_file:
            message = "private filesystem detail"
            raise OSError(message)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_selected_file)

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 2
    assert [header.skill_file for header in result.headers] == ["alpha/SKILL.md"]
    assert [issue.format() for issue in result.issues] == [
        "beta/SKILL.md: skill file must be readable UTF-8 text.",
    ]


@pytest.mark.parametrize(
    ("content", "expected_frontmatter"),
    [
        ("---\n---\n# Empty\n", None),
        ("---\n- one\n- two\n---\n# List\n", ["one", "two"]),
    ],
)
def test_discover_headers_returns_non_mapping_frontmatter_for_application_validation(
    tmp_path: Path,
    content: str,
    expected_frontmatter: object,
) -> None:
    write_skill(tmp_path / "alpha" / "SKILL.md", content)

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 1
    assert result.issues == ()
    assert result.headers[0].frontmatter == expected_frontmatter


def test_discover_headers_rejects_missing_root(tmp_path: Path) -> None:
    missing_root = tmp_path / "missing"

    with pytest.raises(LintSkillsDiscoveryError, match="does not exist") as err:
        FilesystemSkillHeaderDiscovery().discover_headers(str(missing_root))
    assert err.value.__cause__ is not None


def test_discover_headers_rejects_non_directory_root(tmp_path: Path) -> None:
    file_root = tmp_path / "not-a-directory"
    file_root.write_text("not a directory", encoding="utf-8")

    with pytest.raises(LintSkillsDiscoveryError, match="not a directory") as err:
        FilesystemSkillHeaderDiscovery().discover_headers(str(file_root))
    assert err.value.__cause__ is not None


def write_skill(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def frontmatter(name: str, description: str = "A visible skill.") -> str:
    return f"""---
name: {name}
description: {description}
---
# {name}
"""


def test_discover_headers_reports_symlinked_skill_file(tmp_path: Path) -> None:
    target = tmp_path / "outside-SKILL.md"
    target.write_text(frontmatter(name="alpha"), encoding="utf-8")
    skill_file = tmp_path / "alpha" / "SKILL.md"
    skill_file.parent.mkdir()
    skill_file.symlink_to(target)

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(tmp_path))

    assert result.discovered_skill_count == 0
    assert result.headers == ()
    assert [issue.format() for issue in result.issues] == [
        "alpha/SKILL.md: skill candidates must not use symbolic links.",
    ]


def test_discover_headers_reports_symlinked_skill_directory(tmp_path: Path) -> None:
    target = tmp_path / "outside"
    write_skill(target / "SKILL.md", frontmatter(name="alpha"))
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    (skills_root / "alpha").symlink_to(target, target_is_directory=True)

    result = FilesystemSkillHeaderDiscovery().discover_headers(str(skills_root))

    assert result.discovered_skill_count == 0
    assert result.headers == ()
    assert [issue.format() for issue in result.issues] == [
        "alpha/SKILL.md: skill candidates must not use symbolic links.",
    ]
