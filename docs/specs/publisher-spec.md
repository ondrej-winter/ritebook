# Specification: Publisher

## Status

- State: Active
- Revision: 2.5
- Acceptance basis: Active validated-snapshot contract and confirmed publisher audit decisions.
- Accepted by / on: Requester, 2026-12-08.
- Owner: Ritebook maintainers
- Last reviewed: 2026-12-10
- Implementation state: Implemented
- Dependencies: [Shared Catalog Contract](shared-catalog-contract-spec.md) and [Skill Linter](skill-linter-spec.md)

## Objective and Context

Ritebook lets maintainers generate a deterministic, reviewable index of agent
skills from a public or private Git working tree. Downstream consumers use the
committed index to list and install skills.

### Design rationale

The linter owns discovery, parsing, and portable-header validation; the publisher
owns catalog invariants and atomic JSON output. Mapping the successful lint
snapshot into publisher-owned DTOs keeps feature boundaries explicit and prevents
a second traversal from publishing data that did not pass validation.

## Scope

- In scope: Publishing one deterministic schema-v1
  `ritebook-index.json` from an explicit skills root, shared lint validation,
  catalog discovery, safe atomic output, and the publisher CLI contract.
- Out of scope: Consumer registration, listing, installation, synchronization,
  publisher-embedded provenance hashes or signatures, and implicit whole-repository
  or multiple-root discovery. The publisher does not verify committed index
  freshness, commit, push, or require a pull request.

## Requirements

These requirements govern JSON index generation and updates for a
maintainer-controlled skills repository.

### R1 — Publisher workflow

1. A maintainer runs `indexes publish` from the repository root with the inputs
   in R4.
2. Ritebook runs the same validation as standalone `skills lint` (R2). On
   failure, report the issues, exit non-zero, and leave the index untouched.
3. On success, build the catalog from that snapshot and write it under R3. A
   valid empty skills root produces an empty catalog.
4. The maintainer owns index freshness and reviews and commits the generated
   index with the related skill changes according to the repository's workflow.

### R2 — Validated catalog input

- Use [Skill Linter R1](skill-linter-spec.md#r1--validation-workflow) for discovery
  and [R4](skill-linter-spec.md#r4--validated-publication-snapshot) for the
  snapshot. A skill package need not follow any other internal file layout;
  a nested `SKILL.md` is still a candidate under the shared catalog rules.
- Publisher prechecks return publisher-owned `SkillEntry` values mapped from the
  linter's exact successful snapshot. Failed prechecks return issues and no
  partial entries. Do not rediscover files or reparse frontmatter.
- The successful precheck count must equal the number of mapped entries, including
  zero for a valid empty catalog.
- Publisher domain construction applies the shared schema-v1 portable path, text,
  timestamp, skill-entry coherence, and entry-count bound before serialization.
  The writer checks the serialized byte bound before creating output. A catalog
  over that bound reports the size limit and how to reduce the catalog.
- Missing or unreadable skills roots must produce clear user-facing errors at
  the adapter boundary.
- Catalog-structure failures must identify the offending path and whether it is
  over-deep or combines skill and collection roles.

### R3 — Index output

- Write `ritebook-index.json` in the exact closed JSON format owned by
  [Shared Catalog Contract R4](shared-catalog-contract-spec.md#r4--publisher-index-schema-v1),
  with two-space indentation for review. With the same inputs, only
  `generated_at` may vary. Do not include the full parsed header,
  publisher-generated per-skill or repository hashes, or the
  [consumer binding](shared-catalog-contract-spec.md#r6--source-provenance-contract).
- Ritebook must serialize the complete index before creating or replacing output.
- Ritebook must create a uniquely named, permission-restricted temporary file in
  the output directory, write and flush the complete UTF-8 payload, synchronize
  the file, and atomically replace `ritebook-index.json` only after those steps
  succeed.
- The output directory path and existing `ritebook-index.json` must not contain
  symlinks. Unsafe output paths must be rejected without modifying the symlink
  target.
- Serialization, temporary-write, flush, synchronization, or replacement failure
  must leave the prior index unchanged, or leave it absent if none existed.
  After a handled failure, attempt to remove only this invocation's temporary
  file. If removal fails, report the original publication error first, then the
  escaped temporary filename and manual cleanup guidance. Do not retry or sweep
  leftover files on later runs.

### R4 — CLI and workflow requirements

The CLI is simple and explicit:

```bash
uv run ritebook indexes publish --skills-root <path> --name <published-name>
```

Requirements:

- Require exactly one explicit, non-empty `--skills-root`. Reject empty values
  and repeated flags before scanning or writing. `.` selects the working-tree root.
- Require Git on `PATH` and invocation from the root of a Git working tree.
  Reject non-Git directories, bare repositories, and invocations below the
  working-tree root before scanning or writing. Repository visibility does not
  affect eligibility.
- Require `--skills-root` to resolve to that root or one of its descendants.
- Normalize relative and absolute `--skills-root` inputs to the same portable
  repository-relative `skills_root` value.
- Require an explicit stable kebab-case `--name` for `indexes publish`.
- Always write the canonical `ritebook-index.json` in the invocation working
  directory; no output argument is needed.
- Overwrite an existing generated index only on explicit invocation; no background
  or implicit updates.
- Emit concise success output that includes discovered skill count and output
  path.

## Constraints and Execution Boundaries

- The publisher owns catalog construction and index writes, not traversal or
  YAML parsing. Keep I/O, external-input validation, CLI parsing, and
  serialization at adapter or bootstrap boundaries under
  [repository policy](../../AGENTS.md#architecture-boundaries).
- Apply the [shared diagnostics boundary](shared-catalog-contract-spec.md#r7--shared-trust-and-path-rules)
  when reporting a publication failure. Consumer policy enforcement and trust
  chains do not belong in the publisher artifact.

## Acceptance Checks

| ID | Requirement | Conditions and action | Expected observable result | Verification method |
| --- | --- | --- | --- | --- |
| AC1 | R1 | A maintainer publishes from an explicit valid or invalid skills root. | A valid root produces `ritebook-index.json`; validation failure exits non-zero and does not create or overwrite the prior index. | Publisher use-case and CLI tests. |
| AC2 | R2 | The linter encounters root skills, collection children, duplicate names at distinct paths, hidden directories, over-deep candidates, mixed nodes, symlinks, or an empty root. | Valid entries are mapped once into an exact deterministic snapshot; empty roots produce an empty catalog; invalid input exposes no partial entries; the publisher does not rediscover or reparse. | Linter adapter, precheck adapter, and publisher application tests. |
| AC3 | R3 | Serialize and replace an index. Simulate serialization, write, flush, sync, replacement, unsafe-symlink, and cleanup failures. | Output is two-space schema-v1 JSON with no publisher provenance fields. Publication failures preserve the prior index. Ritebook removes its temporary file when possible; if removal fails, it reports the original error first, then the escaped filename and cleanup guidance. | JSON writer, CLI integration, and schema tests. |
| AC4 | R4 | Invoke `indexes publish` at a Git working-tree root with equivalent relative and absolute skills roots. Repeat with a missing or invalid name, a missing, repeated, or out-of-root skills path, an invalid Git invocation directory, or lint failure. | Equivalent inputs yield the same portable `skills_root` and write only the canonical index. Success reports the count and path. Invalid arguments or inputs produce actionable errors without exposing skill contents or replacing the index. Repeated roots and invalid Git invocation directories never enter the publication use case. | CLI adapter, Git working-tree integration, and publisher application tests. |
| AC5 | R2, R4 | Review the publisher-to-linter boundary and invoke publication with a precheck snapshot. | The publisher consumes that snapshot through the application port. Traversal and YAML parsing stay in linter adapters, and publisher domain code does not perform I/O or invoke the CLI. | Source and import-contract review plus [focused publisher checks](#commands-and-validation). |

## Assumptions

None.

## Open Questions

None.

## Revision and Handoff Notes

Revision `2.5` makes the Git working-tree boundary and duplicate flag rejection
explicit and distinguishes index preservation from best-effort cleanup.
Linting, schema rules, and consumer provenance retain their existing owners.

For a publisher change, check the validated-snapshot and output boundaries with
the linter and shared catalog contracts before running the gates below.

**Implementation handoff gate (`AC6`).** Use the commands under
[Commands and validation](#commands-and-validation) to check formatting, lint,
types, import contracts, non-E2E tests, package builds, and Docker E2E.

### Implementation and Verification Evidence

- The [publisher slice](../../src/ritebook/features/publisher/) owns catalog
  construction, publication, and the index writer. Its
  [unit tests](../../tests/unit/features/publisher/) exercise the catalog and
  precheck boundary (AC1–AC2, AC5); its
  [writer tests](../../tests/integration/features/publisher/) exercise real
  filesystem writes (AC3).
- The [linter spec](skill-linter-spec.md) owns discovery and snapshot evidence.
  The [CLI adapter tests](../../tests/unit/adapters/inbound/cli/test_adapter.py)
  cover argument handling, and the
  [publisher CLI integration tests](../../tests/integration/features/publisher/adapters/test_publish_cli.py)
  cover the working-tree boundary, missing roots, invalid output types, and
  cleanup diagnostics (AC1, AC3–AC4).

#### Commands and validation

Run the focused checks from the repository root, followed by the handoff gate:

```bash
make architecture
PYTEST_ADDOPTS='tests/unit/features/publisher tests/integration/features/publisher tests/unit/adapters/inbound/cli/test_adapter.py' make test
make verify
```
