# Specification: Skill Linter

## Status

- State: Active
- Revision: 1.5
- Acceptance basis: Existing active Agent Skills adoption and validation contract.
- Accepted by / on: Not recorded.
- Owner: Ritebook maintainers
- Last reviewed: 2026-12-10
- Implementation state: Implemented
- Dependencies: [Shared Catalog Contract](shared-catalog-contract-spec.md)

## Objective and Context

Ritebook's validation-only workflow checks the catalog paths and skill headers
required for publication. It emits deterministic diagnostics without modifying
publisher or consumer state. Install and sync reuse the header checks for a single
selected skill.

### Design rationale

The [Agent Skills specification](https://agentskills.io/specification) defines
the portable header baseline. Ritebook adopts it through the explicit rules below
and validates catalog layout separately. Collection-specific profiles may require
standard optional fields, such as flat string lifecycle metadata, without making
those fields mandatory for portable validity.
The upstream [`skills-ref` validator](https://github.com/agentskills/agentskills/tree/main/skills-ref)
is an optional comparison tool, not a runtime dependency or a substitute for
the rules deliberately adopted here. Ritebook requires exact ASCII skill names
in both validation APIs. The Shared Catalog Contract separately governs catalog
paths, including the collection segment.

The linter owns discovery and YAML parsing. Its complete immutable snapshot lets
the publisher use validated data without rereading potentially changed files.
This in-process boundary complements the committed-source verification that
protects installation and contribution.

### Current-state evidence

- The linter is implemented as the `src/ritebook/features/skill_linter/` vertical slice.
- The `skills lint` command exposes the validation use case directly.
- The publisher calls the linter through an application boundary as a hard
  precondition for index generation.
- Filesystem discovery and YAML parsing remain in outbound adapters.
- The application validator accepts the minimal two-field Agent Skills header,
  rejects unknown fields, and checks the types of supported optional fields.
- Discovery counts exact, regular `SKILL.md` entries and aborts if it cannot
  inspect the root or enumerate a traversed directory. Invalid YAML values are
  reported for the affected file without stopping discovery of other candidates.
- Successful lint results expose an immutable publication snapshot; failed lint
  results expose no partial snapshot.
- Standalone lint and publisher prechecks use the catalog API. Install and sync
  use the single-file API. Contribution validates its proposed catalog once
  through the publisher under [Skill Contribution R5](skill-contribution-spec.md#r5--commit-behavior).

## Scope

- In scope: Explicit-root catalog discovery, the adopted Agent Skills header
  rules, deterministic diagnostics and exit behavior, and validation APIs used
  by publication, contribution, install, and sync.
- Out of scope: Mutating skill files or consumer state, changing catalog path
  semantics, and accepting header fields outside the adopted Agent Skills schema.

## Requirements

### R1 — Validation workflow

```bash
uv run ritebook skills lint --root <path>
```

- Require an explicit, non-empty `--root`. An omitted or empty value fails
  with a concise CLI error.
- Discover candidate `SKILL.md` files, then check their catalog paths under
  [Shared Catalog Contract R2](shared-catalog-contract-spec.md#r2--canonical-identifiers)
  and [R3](shared-catalog-contract-spec.md#r3--catalog-structure). Report invalid
  catalog paths without parsing their headers. Apply R2 below to the remaining
  regular candidates.
- Discover the literal filename `SKILL.md`, regardless of filesystem case
  sensitivity. A differently cased filename does not count as a candidate and
  must not produce a snapshot entry.
- Traverse visible directories iteratively without descending into symlinked
  child directories or imposing a discovery-depth cap. Skip hidden directories.
  Catalog depth remains a separate validation rule from traversal depth.
- Count every visible regular `SKILL.md` returned by raw filesystem discovery,
  including candidates that later fail catalog-path, read, parse, or header
  validation.
- Report every visible symlinked `SKILL.md` and every visible symlinked directory
  that resolves to a `SKILL.md` candidate as a path-scoped validation issue.
  For a linked child directory, inspect only whether it has an immediate candidate;
  do not enumerate its subtree. Do not read symlinked candidate headers or include
  them in the regular-file discovery count.
- Treat an existing, readable root with no candidates as a valid empty catalog.
- Report deterministic, path-scoped diagnostics under R3.
- Exit with status code `0` only when every discovered skill is valid.
- Exit non-zero when a skill is invalid or discovery cannot be completed.
- Expose the same validation to the publisher through R4 so lint and publication
  rules cannot drift.

### R2 — Skill header contract

A `SKILL.md` submitted for header validation must begin with YAML frontmatter.
The minimal accepted header is:

```yaml
---
name: conventional-commits
description: Write, review, and validate Conventional Commits messages. Use when creating or checking commit messages.
---
```

A header may also use the standard optional fields:

```yaml
---
name: conventional-commits
description: Write, review, and validate Conventional Commits messages. Use when creating or checking commit messages.
license: MIT
compatibility: Requires Git.
metadata:
  author: ritebook
  version: "1.0.1"
allowed-tools: Bash(git:*) Read
---
```

Validation requirements:

- Frontmatter starts on the first line with `---` and closes with `---` before
  the Markdown body.
- The complete file must be readable UTF-8 text.
- The frontmatter block, including delimiters and line endings, must be at most
  65,536 UTF-8 bytes. The closing delimiter may occur after any number of lines
  within that byte bound; there is no line-count limit.
- The bounded frontmatter block parses with safe YAML semantics to a mapping.
- Duplicate mapping keys are invalid at every nesting level. YAML merges may
  combine mappings with disjoint keys. A repeated merge key or any collision
  between merged and explicit fields produces the duplicate-key diagnostic.
- Only `name`, `description`, `license`, `compatibility`, `metadata`, and
  `allowed-tools` are accepted as top-level frontmatter fields.
- `name` is required and is a string of 1–64 lowercase ASCII letters, digits,
  or hyphens. It must not start or end with a hyphen or contain consecutive
  hyphens. It must match the directory name in catalog lint or the supplied
  expected name in the single-file API, without trimming or normalization.
- `description` is required and is a non-whitespace string of at most 1024
  characters after trimming leading and trailing whitespace.
- Describing both what the skill does and when to use it is authoring guidance,
  not a deterministic validity rule.
- The normalized `description` contains no C0, DEL, C1, or surrogate code points.
  Ordinary Unicode scalar text remains valid and is preserved.
- `license` is optional. When present, it is a string naming the license or a
  bundled license file.
- `compatibility` is optional. When present, it is a non-blank string of at most
  500 characters, including leading and trailing whitespace. Whether it describes
  meaningful environment requirements is authoring guidance, not a deterministic
  validity rule.
- `metadata` is optional. When present, it is a flat string-to-string mapping.
  Numeric, boolean, null, sequence, and nested mapping values are invalid.
- Compatible local metadata keys, including reasonably unique or namespaced keys,
  are accepted when their values are strings. Ritebook treats them as opaque
  metadata and does not require them for portable validity.
- Values such as versions that YAML could interpret as another scalar type must
  be quoted to remain strings.
- Structured tool and environment requirements belong in `compatibility`.
  Related-skill guidance belongs in the Markdown body rather than `metadata`.
- `allowed-tools` is optional. When present, it is a space-separated string of
  pre-approved tools. Support remains agent-dependent because the field is
  experimental in the Agent Skills specification.
- Ritebook-specific nested values such as `metadata.dependencies` are not part of
  the Agent Skills header schema and are invalid.
- Compatible extensions use canonical optional fields, Markdown body content, or
  optional supporting files. Ritebook does not add custom top-level fields.
- Upstream specification changes require a reviewed specification and test update;
  remote documentation changes do not silently alter released behavior.
- The Markdown body is outside the frontmatter header schema and has no
  additional format restrictions.

### R3 — Diagnostics

- Validation output identifies the skill file path and violated rule without
  printing the file contents.
- Order multiple findings by skill file path, then by message.
- The path and message form the stable diagnostic contract. Ritebook promises no
  diagnostic codes beyond those in the application result.
- Control characters reaching the CLI are rendered as visible, deterministic
  ASCII escapes such as `\\n`, `\\t`, or `\\x1b`.
- Missing or unreadable roots and malformed frontmatter produce concise
  user-facing errors at the adapter boundary.
- Malformed YAML, including invalid values for explicit YAML types, produces the
  exact path-scoped message `frontmatter must be valid YAML.` in both validation
  APIs. Do not expose parser exception text or abort catalog validation of other
  candidates on an individual file's parse failure.
- Duplicate YAML mapping keys produce the exact path-scoped message
  `frontmatter must not contain duplicate mapping keys.`.
- Frontmatter over the byte bound produces the exact path-scoped message
  `frontmatter must be at most 65536 UTF-8 bytes.`.
- A visible symlinked candidate produces the exact path-scoped message
  `skill candidates must not use symbolic links.`.
- A discovered file that cannot be read as UTF-8 text produces the exact
  path-scoped message `skill file must be readable UTF-8 text.`.
- Successful standalone lint reports `Checked N skill(s)`, where `N` is the raw
  discovery count defined above.

Example:

```text
conventional-commits/SKILL.md: metadata values must be strings.
```

### R4 — Validated publication snapshot

- A successful lint returns one immutable `ValidatedSkill` per
  discovered regular candidate, sorted deterministically by catalog path.
- Each snapshot contains the catalog-relative path, validated name,
  catalog-relative skill-file path, and normalized description derived from the
  same parsed header that passed validation.
- The normalized description is the trimmed value used for length, control, and
  snapshot validation.
- Any discovery, path, read, parse, or header issue causes the result to expose no
  validated snapshots; partial publication input is prohibited.
- A successful empty catalog returns an empty snapshot.
- Publisher prechecks may map this application snapshot to publisher-owned DTOs,
  but must not rediscover files or reparse frontmatter.
- The linter publishes a single-file application API that accepts one explicit
  `SKILL.md` path and expected name, applies the same parsing and R2 header
  rules, and returns either deterministic issues or the validated name and
  normalized description. It does not discover candidates, validate catalog
  paths, or establish source provenance. [Skill Installation R1](skill-installation-spec.md#r1--exact-direct-installation)
  owns selection of the committed file and comparison with the verified index.

## Constraints and Execution Boundaries

- Keep YAML parsing and filesystem traversal in adapters.
- Keep validation orchestration independent of the publisher and CLI.
- Share the linter through an application port; do not import adapter internals
  across slices.
- Expose publication snapshots only through successful application results and do
  not include filesystem paths or parser-specific objects in that boundary.
- Do not mutate skill files, publisher indexes, registry state, or install state.
- Do not log or print raw skill contents.
- Changes to the adopted header rules go through R2. Changes to catalog depth,
  identifiers, or path semantics belong in the Shared Catalog Contract.

## Acceptance Checks

| ID | Requirement | Conditions and action | Expected observable result | Verification method |
| --- | --- | --- | --- | --- |
| AC1 | R1 | Run lint against valid and empty catalogs, a case-variant filename, invalid paths, deep trees, and symlinked candidates. Try an empty `--root` value and missing or unreadable root directories. | Valid and empty catalogs succeed. Count only regular `SKILL.md` candidates, even on a case-insensitive filesystem; reject invalid paths before reading headers; traverse without a discovery-depth cap; report linked candidates without reading their headers. Invalid input or incomplete discovery exits non-zero without a traceback. Write no publisher or consumer state. | Application, discovery-adapter, and CLI tests. |
| AC2 | R2 | Validate minimal and optional headers, name format and expected-name matching, description normalization, duplicate keys, flat metadata, and the frontmatter byte boundary. | R2-valid values pass, including otherwise valid 65,536-byte frontmatter. Invalid names, malformed or over-limit frontmatter, duplicate keys, unsupported fields, non-string metadata values, and forbidden code points in normalized descriptions produce path-scoped findings. | Header-validator and frontmatter-adapter tests. |
| AC3 | R3 | Render multiple failures in one catalog, including invalid YAML syntax and a typed YAML value the loader cannot construct. Exercise read, UTF-8, symlink, and control-character failures and run lint on a valid catalog. | One file's parse failure does not hide other candidate findings. Failures use the exact R3 messages where applicable and stable path/message ordering. Controls appear as visible ASCII escapes, ordinary Unicode is preserved, and raw contents are not emitted. Success reports `Checked N skill(s)` using the raw discovery count. | Application ordering, discovery-adapter, and CLI rendering tests. |
| AC4 | R4 | Lint a valid, invalid, or empty catalog and pass the result through the publisher precheck. | Successful regular candidates produce the exact deterministic snapshot, failures produce no partial snapshot, empty catalogs produce an empty snapshot, and no second discovery or parse occurs. | Linter application, precheck adapter, and publisher application tests. |
| AC5 | R1-R4 | Publisher or contribution validation receives linter failure, including when discovery cannot inspect the root. | The same validation rules apply. The caller reports the failure and cannot publish or commit invalid skill content; any existing index is preserved. | Publisher and contribution adapter tests. |
| AC7 | R2-R4 | Validate an explicit `SKILL.md` with both valid and malformed frontmatter through the single-file API. | The result uses the same header parser, name checks, and normalized description as catalog linting. For malformed input it returns deterministic path-scoped issues, not parser exceptions. It does not run catalog discovery. | Single-file application and real-parser adapter tests. |

## Assumptions

None. The adopted header baseline and Ritebook's separate catalog rules are
documented above; an upstream update does not silently change either contract.

## Open Questions

- **YAML parser complexity (R2–R3):** A header that reaches the parser's recursion
  limit produces the normal malformed YAML diagnostic. Maintainers must decide
  whether to add a separate complexity limit and a distinct diagnostic. This
  blocks defining limit-specific acceptance checks.
- **Mixed-node diagnostics (R1):** Discovery reports each conflicting child but
  still parses the parent header. Maintainers must decide whether to report and
  exclude both sides of the conflict or explicitly attribute it only to the
  child. This blocks the mixed-node header-skipping acceptance case, not
  rejection of mixed catalogs under the shared contract.
- **Optional-field checks (R2):** The validator accepts any string for `license`
  and `allowed-tools`, including an empty license or a newline-separated tool
  list. Maintainers must decide which structural checks Ritebook enforces and
  which conventions remain authoring guidance. This blocks narrowing what the
  validator accepts; it does not change the meaning of either field upstream.
- **Delimiter line endings (R2):** LF and CRLF work; CR-only files fail at the
  opening delimiter. Maintainers must decide whether to support CR-only input
  or document an LF/CRLF constraint before setting a line-ending acceptance rule.
- **Explicit symlink roots (R1):** Standalone lint currently accepts an explicitly
  supplied root that resolves to a directory. The maintainers' decision on root
  selection and symlinked ancestors blocks any change at that boundary, not the
  existing rules for discovered child links.

## Revision and Handoff Notes

Revision `1.5` remains active. The implementation uses the existing Agent Skills
header and catalog policies.

For a linter change, verify standalone lint, the single-file API, and downstream
snapshot use. Changing the adopted header rules requires the upstream review
and coordinated specification and tests described in R2.

**Focused verification (formerly `AC6`).** Run the
[focused tests](#commands-and-validation) for the application, adapters, and CLI
without live network or global-state dependencies. This is a handoff gate, not
an acceptance check for a distinct behavior.

### Implementation and Verification Evidence

#### Commands and validation

- Focused tests: `PYTEST_ADDOPTS='tests/unit/features/skill_linter tests/integration/features/skill_linter tests/integration/adapters/outbound tests/unit/adapters/inbound/cli/test_adapter.py tests/unit/features/publisher/application/test_publish_index.py tests/integration/features/publisher/adapters/test_publish_cli.py tests/unit/features/skill_contribution tests/unit/features/skill_installation/adapters/outbound/test_committed_skill_validator.py' make test`
- Quality gate: `make quality`
- Manual verification: `uv run ritebook skills lint --root <path>`

- The [linter slice](../../src/ritebook/features/skill_linter/) owns validation,
  discovery, and frontmatter parsing. Its
  [unit tests](../../tests/unit/features/skill_linter/) exercise field rules,
  snapshots, and the single-file API (AC2, AC4, AC7).
- [Header adapter tests](../../tests/integration/features/skill_linter/) and
  [shared filesystem tests](../../tests/integration/adapters/outbound/) exercise
  exact filename discovery, failure when a directory entry cannot be inspected,
  rejection of reserved catalog segments before header parsing, opening
  delimiter diagnostics independent of the body size, a missing closing
  delimiter at the exact byte limit, the full-file UTF-8 check even when
  frontmatter exceeds the byte limit, and typed YAML failure handling in both
  validation APIs (AC1–AC3, AC7). The
  [CLI adapter tests](../../tests/unit/adapters/inbound/cli/test_adapter.py)
  cover error rendering and exit behavior, including an empty root (AC1, AC3).
- The [publisher CLI tests](../../tests/integration/features/publisher/adapters/test_publish_cli.py)
  verify that failed lint or a missing root preserves an existing index. The
  [contribution tests](../../tests/unit/features/skill_contribution/)
  verify that validation failures prevent a commit (AC5). The
  [committed-header adapter tests](../../tests/unit/features/skill_installation/adapters/outbound/test_committed_skill_validator.py)
  verify the adapter's single-file request, result mapping, and error translation
  (AC7).
- `LintSkillsResult.discovered_skill_count` is the raw discovery count;
  `SkillValidationReport.validated_skill_count` counts parsed headers passed
  to field validation. Publisher prechecks map the raw count and exact
  successful `LintSkillsResult.validated_skills` snapshot to their own result.
