# Specifications

This directory owns Ritebook's current product, shared-contract, and verification
requirements and the rationale needed to maintain them. Read the owning
specification before changing a supported workflow.

## Catalog

| Specification | Owner | State | Implementation | Purpose |
| --- | --- | --- | --- | --- |
| [Shared Catalog Contract](shared-catalog-contract-spec.md) | Shared kernel and consuming slices | Active | Implemented | Catalog identity, the schema-v1 index format, commit-and-digest provenance, and shared trust rules. |
| [Skill Linter](skill-linter-spec.md) | `skill_linter` | Active | Implemented | Adopted Agent Skills headers, discovery, diagnostics, and the validated snapshot and single-file APIs. |
| [Publisher](publisher-spec.md) | `publisher` | Active | Implemented | `indexes publish`: consume one successful snapshot and atomically write the index. |
| [Index Registry](index-registry-spec.md) | `index_registry` | Active | Implemented | Registration, offline listing, recovery, isolated project bindings, and deferred sync activation. |
| [Skill Installation](skill-installation-spec.md) | `skill_installation` | Active | Implemented | Commit-bound direct install and sync, target ownership, schema-v3 lock state, and landed-contribution reconciliation. |
| [Skill Contribution](skill-contribution-spec.md) | `skill_contribution` | Active | Implemented | Exact or grouped selection, isolated local proposals, and reconciliation of edits already upstream. |
| [Docker E2E Testing](docker-e2e-testing-spec.md) | Cross-feature verification | Active | Implemented | Clean installed-wheel validation of release-critical CLI workflows. |

The catalog provides navigation; each specification owns its metadata and
dependencies. Update both when adding or removing a specification.

Keep the five workflow specifications separate: lint can run without publishing,
publish does not register an index, the registry does not install skills, and
installation does not prepare contributions. Direct install and sync stay together
because they share target identity, source verification, and tree safety, even
though their ownership and recovery rules differ. The Shared Catalog Contract owns
the format and provenance that cross these boundaries. Docker E2E owns verification
of the installed CLI and the release gate, not the workflows it tests.

## Authority and ownership

- Ritebook uses `Active` for the template's `Accepted` state. An `Active`
  specification defines the contract for the behavior it owns. Code,
  tests, CLI help, and derived documentation must conform to it; implementation
  evidence does not silently redefine requirements.
- Feature specifications own workflow rules, interfaces, side effects, failure
  handling, and the rationale for their design. Give each persistent format and
  cross-feature interface one canonical owner. Consumer specs link to it and
  describe only how and when they use it and what happens on failure. In
  particular, the Shared Catalog Contract owns `ritebook-index.json`; Skill
  Installation owns `ritebook.lock`, including the fields used by contribution.
- Explain current decisions and trade-offs under `Objective and Context`. Keep
  normative outcomes in `Requirements` and `Constraints and Execution Boundaries`,
  without a second contract in separate decision records.
- [`README.md`](../../README.md) owns setup and concise usage;
  [`AGENTS.md`](../../AGENTS.md) owns repository policy and
  [execution permissions](../../AGENTS.md#git-and-external-actions).
  Spec acceptance does not authorize implementation or external actions.
- Maintain the current baseline in place. Remove obsolete narratives, amendment
  chains, and completed execution logs after checking that current obligations
  have an owner. Editorial cleanup must not change supported behavior.

## Metadata

Place a `Status` section immediately after the title with these exact fields:

| Field | Meaning |
| --- | --- |
| `State` | `Draft` for proposed requirements; `Active` for the accepted current contract; `Superseded` for a replaced contract. |
| `Revision` | Document contract version, independent of runtime file-format schemas. |
| `Acceptance basis` | Existing active contract, explicit instruction, or delegated decision authority that settles the requirements. Use it as the common basis, noting different authority at the affected requirement. |
| `Accepted by / on` | Recorded person or role and date, when known. Distinguish `Not recorded` from `Not yet accepted`; a maintainer or reviewer is not necessarily the acceptor. |
| `Owner` | Role accountable for review and maintenance. |
| `Last reviewed` | Date of the last contract review against relevant code, tests, CLI, and dependent contracts, in `YYYY-MM-DD` format. A template-only edit does not by itself reset it. |
| `Implementation state` | `Not started`, `Partially implemented`, or `Implemented`. |
| `Dependencies` | Repository-relative links to consumed specifications, or `None`. |

When a distinct specification or revision is replaced, identify it with a
`Supersedes` link. A superseded specification identifies its replacement.

Requirements acceptance and implementation coverage are separate. `Implemented`
means the current tree represents the contract with identifiable evidence; it
does not establish that every verification gate ran. Partial coverage must name
the remaining work and its owner or resolution condition.

## Structure

Adapt the `spec-driven-development` template to the Ritebook lifecycle and use
these headings in order:

1. `Status`
2. `Objective and Context`
3. `Scope`
4. `Requirements`
5. `Constraints and Execution Boundaries`
6. `Acceptance Checks`
7. `Assumptions`
8. `Open Questions`
9. `Revision and Handoff Notes`

Use a `Design rationale` subsection to explain choices or trade-offs. Describe the
current design directly, without making readers reconstruct a timeline. Detailed
contracts may use subsections for schemas, provenance, path safety, or isolation.

Requirements and acceptance checks use stable IDs. Each acceptance check names
the requirement, starting conditions and action, observable pass condition, and
verification method. Cover relevant failure, compatibility, and boundary cases;
requiring tests to exist or pass is insufficient. Put aggregate quality gates in
the handoff, retaining any previously assigned check IDs as references there.

Handoff notes identify affected downstream work and the next step within the
authorized scope. Link the derived plan when there is one. Point to relevant
source, tests, and runnable commands without restating the acceptance criteria
as a second coverage checklist. Files and test definitions provide structural
evidence; a passing gate requires an actual run.
Report current run results and skipped checks in the task handoff rather than
accumulating execution diaries in specifications.

Use `None` when no material assumption or open question remains. For a working
assumption, state what it affects and what would trigger reconsideration. An open
question must identify its impact, what it blocks (requirement acceptance,
affected planning or implementation, or neither), the known owner or needed
evidence, and the resolution condition. Future ideas do not expand the supported
scope.

## Maintenance

1. Compare the affected contract with its implementation, tests, CLI help, and
   dependent specifications. Surface material conflicts before choosing an
   unsupported product outcome.
2. Keep each obligation with its owning specification. Move necessary rationale
   with it, and update references before removing redundant documents.
3. For a behavior, compatibility, data-format, or supported-workflow change,
   settle the requirements and update the contract, implementation
   evidence, and acceptance checks together.
4. Update `Revision` for material contract changes; editorial consolidation alone
   does not require a version change. Set `Last reviewed` only after review.
5. Check dependencies, metadata, catalog state, links, examples, and referenced
   commands. Update the README when setup, usage, or operator guidance changes.
