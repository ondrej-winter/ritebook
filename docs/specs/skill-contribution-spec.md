# Specification: Skill Contribution

## Status

- State: Active
- Revision: 2.13
- Acceptance basis: Existing local Git contribution contract and the confirmed
  contribution audit decisions on selection, branch targeting, review conflicts,
  and closing already-landed edits; installation audit decisions on manifest
  selection and lockfile failure reporting, and the maintainer request for
  personal skill sync; maintainer-confirmed review workspace protection for
  unmanaged sync targets.
- Accepted by / on: Ritebook maintainer / 2026-12-09 (contribution and installation
  audits and personal skill sync) and 2026-12-10 (unmanaged-target protection).
- Owner: Ritebook maintainers
- Last reviewed: 2026-12-10
- Implementation state: Implemented
- Dependencies: [Shared Catalog Contract](shared-catalog-contract-spec.md), [Skill Installation](skill-installation-spec.md), [Index Registry](index-registry-spec.md), [Skill Linter](skill-linter-spec.md), and [Publisher](publisher-spec.md)

## Objective and Context

Developers choose which edits to installed skills belong in one review.
`skills contribute` prepares one local branch and commit for those edits in an
isolated checkout. Separate invocations can prepare independent contributions
without disturbing work already in review. If an edit has already landed on
the branch it came from, Ritebook records that outcome without proposing it again.

### Design rationale

The branch used to fetch the skill is the review target. The verified installation
commit is the review branch's starting point. Keeping those roles separate lets Git
compare both sides during pull or merge request review; copying entire edited
directories over the latest upstream tip could instead turn upstream edits into
unintended reversions. Requiring one shared baseline per group avoids mixing
intervening upstream changes into the proposal.

An exact match on the recorded branch is evidence that the local edit no longer
needs review. Updating the selected lockfile baseline closes that edit without
reinstalling the skill or running sync for unrelated declarations.

The lockfile identifies the contribution baseline; the manifest selects the
target root. An explicit manifest path resolves ambiguous layouts without
guessing which checkout holds the edits or changing the schema.

### Current-state evidence

The CLI accepts one or more exact skill references. It verifies the recorded
branch and shared installation baseline, distinguishes unchanged and landed
edits from edits that still need review, and prepares review changes in a fresh
checkout from that baseline. Publication performs the single catalog validation.
Installation owns the targeted lockfile reconciliation after review commit
creation, if one is needed.

## Scope

- In scope: One contribution per invocation for one or more explicitly selected
  lockfile-backed skills; independent review checkouts; verified source and
  installed-tree comparison; one catalog validation and regeneration per commit;
  targeted lockfile reconciliation for edits already upstream.
- Out of scope: Automatic push or PR/MR creation, provider-specific integrations,
  multiple contributions in one invocation, collection expansion, grouping
  different baselines, automatic conflict resolution, contributions from ad hoc
  direct installs, and automatic checkout cleanup.

## Requirements

### R1 — Contribute selected installed skill changes

- Resolve each explicitly selected reference to one installed skill and verify
  the entire selection under R6 before preparing a review branch or updating the
  lockfile. A missing entry, missing target, or invalid or incompatible baseline
  fails the invocation with a skill-specific diagnostic; do not silently drop it.
- Classify each selected skill under R4. If any still need review, prepare one
  isolated checkout, branch, and commit containing all of those edits (R3, R5).
  Finish any already-landed edits under R7 in the same invocation.
- If no selected skill still needs review, do not create a review branch or
  commit. Do not copy, replace, or reconcile unselected installed skills.

### R2 — CLI shape

The single-reference form remains valid. Multiple exact references create one
contribution, not one contribution per reference:

```bash
uv run ritebook skills contribute platform-skills/code-review platform-skills/testing
```

Path overrides:

```bash
uv run ritebook skills contribute platform-skills/code-review \
  --lockfile build/skills.lock \
  --file config/skills.toml \
  --contribution-root "$HOME/.cache/ritebook/reviews"
```

- Read `ritebook.lock` from the working directory unless `--lockfile` selects
  another file. Store review checkouts under `~/.cache/ritebook/contributions`
  unless `--contribution-root` overrides it.
- `--file` explicitly selects the requirements file for target resolution under
  R6. The standard `ritebook.toml` / `ritebook.lock` layout needs no override.
  Require `--file` only if the selected lockfile does not unambiguously identify
  its requirements file; report how to provide it.
- For a prepared contribution, identify the included skills, checkout, local
  branch, commit, and upstream review target. Show a shell-safe suggested push
  command when a usable origin exists, or manual inspection guidance otherwise.
- Report unchanged skills as no-ops; for already-upstream edits, name the skills
  and state whether the lockfile update succeeded. If no review was needed:
  `Already upstream on stable: platform-skills/code-review; updated ritebook.lock. No contribution created.`
- Errors identify the affected selection or phase and give actionable guidance.
  When regeneration fails validation, identify the retained catalog root and how
  to lint it without printing raw skill content or publisher diagnostics.
  If a complete review commit exists despite a later lockfile failure, report it
  separately from the failed update (R7).

### R3 — Contribution checkout behavior

- Fetch the recorded `source_branch` from the verified source locator. Keep that
  branch as the review target even if the remote default changes. If the branch
  cannot be read, fail with guidance; do not fall back to another branch or tag.
- When a review commit is needed, branch from the verified shared installation
  commit (R6), not from the fetched tip. If rewritten history makes that commit
  unusable as a common base without adding unrelated history to the proposal,
  fail with explicit recovery guidance. Changes to skill content alone do not
  block preparation.
- Prepare each new contribution in its own Ritebook-owned checkout. Preserve
  existing contribution branches, checkouts, and uncommitted edits, including on
  repeated or overlapping selections. Never reset, clean, or replace a prior
  review checkout to make room.
- Do not use the managed index clone as the contribution workspace. Reject
  symlink components before using the contribution checkout path. Reject a
  symlinked root `ritebook-index.json` before reading it or invoking the
  publisher. Do not write through links or replace unowned paths.
- Check the proposed review directory before creating it. Keep the review
  namespace disjoint from current desired installed targets and from portable
  targets recorded in `unmanaged-target` lockfile issues. These issues protect
  paths but do not establish ownership or make a skill eligible for contribution.
  Keep the namespace outside source repositories, managed clones, and existing
  reviews. A separate directory in an unrelated consumer checkout remains a
  valid `--contribution-root`.

### R4 — Upstream comparison behavior

Use the [canonical installed-tree identity](skill-installation-spec.md#r4--canonical-installed-tree-digest),
including entry types, paths, executable bits, and exact file bytes.

- **Unchanged:** The installed tree matches its recorded baseline. Report a
  no-op and do not advance its lockfile entry just because the branch moved.
- **Already upstream:** The installed tree differs from the baseline but
  exactly matches the current committed skill resolved by the same
  catalog selector on the recorded branch. The current commit, committed index
  and entry, and skill tree must form a verified candidate before Ritebook may
  record it under R7. An open PR, a partial tree match, or matching bytes at an
  unrelated path is not sufficient.
- **Needs review:** An edited installed tree has no verified exact match at the
  recorded branch tip. Include it in the proposal even if its upstream path has
  changed. Do not resolve or conceal overlaps with upstream edits.
- Fail without a review commit or lockfile update if the recorded baseline
  cannot be verified or the installed tree cannot be safely inspected.

### R5 — Commit behavior

- Use a `ritebook/` branch and a UTC timestamp. Preserve the single-skill
  `ritebook/<skill-path-with-dashes>-<YYYYMMDDHHMMSS>` form when it is available;
  use a safe group slug for grouped selections and avoid collisions without
  overwriting review work. Within a shared source review namespace, overlapping
  preparations and branches stored by Git in packed refs must not reuse a
  prior review branch name. Collected skill paths use dashes in the branch slug.
- The generated commit message must be clear and imperative.
- Before committing, run the [linter's validation](skill-linter-spec.md#r4--validated-publication-snapshot)
  and regenerate `ritebook-index.json` from that exact successful snapshot
  through the [publisher](publisher-spec.md#r2--validated-catalog-input).
  Do not rediscover or reparse skill files after validation.
- Validate the proposed catalog once, after all reviewable edits have been
  applied. Do not run a separate discovery or lint pass before the publisher.
- Publication reads unchanged headers and the existing index as committed Git
  bytes, including when checkout attributes would expand or re-encode them.
  Every regenerated entry must describe the skill in the resulting commit.
- Create one normal Git commit containing only the selected skill directories
  still needing review and the regenerated `ritebook-index.json`. Stage the
  exact selected file bytes and executable modes, including new files and
  deletions, independently of Git attributes and `core.filemode`. Preserve
  the regenerated index bytes. If a selected edit contains an empty directory,
  fail with guidance before committing or updating the lockfile. Do not
  create a commit or update the lockfile if validation, regeneration, or commit
  creation fails. Do not push.

The review checkout retains its normal Git attribute configuration. If clean
filters would transform a selected file, Git may report a working-tree change
even when its bytes equal the prepared blob. The commit records the verified
bytes and remains available for review and push.

Example generated commit message:

```text
Update code-review skill from Ritebook contribution
```

### R6 — Data and provenance requirements

Read only the strict schema-v3 `ritebook.lock` defined by
[Skill Installation R8](skill-installation-spec.md#r8--truthful-schema-v3-lock-state),
including the [shared binding](shared-catalog-contract-spec.md#r6--source-provenance-contract).
Reject invalid fields and legacy versions; do not infer missing provenance,
ownership, branch, or installed content from the source's current `HEAD`.

For each supplied reference, select exactly one `skills` entry whose
`requirement` equals the requested `<local-alias>/<catalog-selector>`, with
`desired: true` and `status` of `materialized` or `local_changes`. Do not select
issue-only or undesired entries, expand a collection, or fall back to
`skill_name` or `skill_path`. Distinct qualified paths may have the same skill
name. Reject duplicate references and selections that map to duplicate or
overlapping source skill directories. If a personal reference has multiple
eligible installed copies, reject rather than choosing a destination.

All selected entries must share the same verified Git source, fetch branch,
installation commit, and committed index. Reject incompatible groups with
guidance to submit them separately. Verify the full locked commit and the exact
root `ritebook-index.json` bytes against `index_digest` before using the bound
catalog. Verify the selected paths against its entries and the baseline tree
against `installed_tree_digest`. Do not use the current branch tip in place of
that baseline.

Select the requirements file from explicit `--file` or unambiguous lockfile
context under [Skill Installation R8](skill-installation-spec.md#r8--truthful-schema-v3-lock-state).
The selected manifest's path relative to the lockfile must match the recorded
reference, including when `--file` is supplied. If the manifest cannot be
identified without guessing or does not match, fail with `--file` guidance
before inspecting any installed tree. The requirements file locates the target
root; it does not replace the lockfile as the source of selection or provenance.

Resolve the installed target from the root selected under
[Skill Installation R2](skill-installation-spec.md#r2--requirements-and-portable-target-identity):
the project manifest directory, or home for the
[personal manifest](skill-installation-spec.md#r13--personal-skill-configuration-and-sync).
The personal manifest and `~/.config/ritebook.lock` must be selected together.
Verify that `target_id` matches the portable target, including when `--lockfile`
is used. Do not resolve the target directly from the invocation directory or the
lockfile directory. Apply the catalog depth and segment rules only to the
selector; validate the installed target and repository-relative `skill_path`
and `skill_file` independently.

Index regeneration derives the published `skills_root` from the verified
repository-relative `skill_path` and exact catalog selector in `requirement`.
Contribution does not use a secondary permissive JSON parser. When existing index
metadata is needed, it uses the shared strict schema-v1 reader and keeps the
provenance-derived root authoritative.

Legacy or hand-written lock entries with `source_type = "local_git_repo"` are
rejected at lockfile ingestion before contribution workspace or Git operations.
The diagnostic does not echo the machine-local path and directs the user to
register the index from a Git URL and reinstall to regenerate `ritebook.lock`.

### R7 — Close edits that are already upstream

- Send only the selected already-upstream edits (R4) for reconciliation through
  the installation-owned [lockfile update contract](skill-installation-spec.md#r10--contribution-compatibility).
  Do not reinstall files, run a whole-project sync, refresh the index registry,
  or touch other entries.
- If other selected edits need review, prepare their complete review commit
  before attempting the lockfile update. When all edits are already upstream,
  update the lockfile without creating a review branch or commit.
- Report success only after every required action has succeeded. On lockfile
  failure, exit nonzero and report the pre- or post-replacement outcome under
  [Skill Installation R10](skill-installation-spec.md#r10--contribution-compatibility).
  If a review commit exists, identify the retained commit and checkout. Do not
  reset completed review work or report the matching edits as successfully
  closed. Git and lockfile updates are not a single transaction.

## Constraints and Execution Boundaries

- Apart from the selected lockfile under R7, only Ritebook-owned contribution
  workspace state may be written. Do not mutate upstream or user-owned source
  repositories, managed index clones, or installed skill directories.
- `--push`, `--open-mr`, explicit `--base`, and checkout cleanup or pruning are
  outside the supported local workflow. Changing the lockfile schema or
  installation provenance belongs with Skill Installation and the Shared Catalog
  Contract respectively, not with the contribution reader alone.
- Treat lockfile and index paths as untrusted and do not disclose secrets or
  raw index or skill contents, including copied files. Run Git non-interactively
  and without paging.

## Acceptance Checks

| ID | Requirement | Conditions and action | Expected observable result | Verification method |
| --- | --- | --- | --- | --- |
| AC1 | R1, R6 | Edit three skills. Contribute two exact references, including a collection child. Repeat with a duplicate, a collection selector, a missing entry or target, and a different source, branch, or baseline. | Only the two selected edits go into one proposal; the third stays untouched. Invalid or incompatible selections produce no review commit or lockfile update. | Application, lockfile-reader, and installed-wheel CLI tests. |
| AC2 | R2 | Invoke the single-reference and grouped forms with applicable path overrides. Include unchanged, already-upstream, ready-for-review, and publication validation failure results. | Output distinguishes the outcomes, names the recorded review target when applicable, identifies the local review artifacts when present, and gives shell-safe guidance. Validation failure provides the retained catalog root and lint guidance without exposing raw validation content. No push, PR/MR, explicit-base, or multi-contribution command is exposed. | CLI parser, adapter, and source-CLI workflow tests. |
| AC3 | R3 | Prepare two contributions in separate invocations, including a repeated selection with a prior checkout that has uncommitted changes. Try a destination inside an unmanaged target recorded only as a lockfile issue, a symlink ancestor, and a symlinked index. | The proposals coexist. Earlier branches, checkouts, and edits remain intact. Issue-only targets and unsafe links are not written through; issues do not establish contribution eligibility. Source repositories and registry caches are unchanged. | Lockfile-reader, local Git, and filesystem integration tests. |
| AC4 | R3, R4, R6 | Install from a non-default branch; advance it with overlapping upstream edits and change the remote default. Repeat with an unchanged installed tree, an unavailable recorded branch or commit, and a locked digest mismatch. | The review commit starts at the lockfile commit and targets the recorded branch; the diff contains the local proposal, not a reversion of upstream work. Git can surface overlap when comparing the proposal with the target. An unchanged tree is a no-op; unavailable or unverifiable provenance produces no review commit or lockfile update. | Local Git history, merge, and application tests. |
| AC5 | R1, R5 | Prepare a group with valid local edits and an already-upstream skill; then inject validation, index-writing, or commit failures. | One normal commit on a `ritebook/` branch contains only the reviewable edits and regenerated index. One validation snapshot supplies the index without a second discovery or parse. Failed preparation produces no commit or lockfile update. No case pushes. | Validation, publisher-boundary, and local Git tests. |
| AC6 | R2, R6 | Contribute using the standard layout without path flags. Then sync with the manifest and lockfile in separate locations and contribute from a third directory, first with only the ambiguous `--lockfile`, then with the correct and an incorrect `--file`. Include decoy targets in the invocation and lockfile directories. Also try a mismatched target ID, legacy or malformed state, and issue-only, undesired, or machine-local sources. | The standard case needs no flags. An ambiguous or mismatched manifest produces `--file` guidance before inspecting an installed tree. With the correct manifest supplied, only the requirements-relative target and its exact qualified entry are used; decoys are ignored. Unsafe or unsupported inputs fail without exposing raw state or local source paths. Selector depth is applied only to the catalog selector. | Lockfile-reader, local filesystem, and installed-wheel CLI tests. |
| AC8 | R4, R7 | Select an edited tree that exactly matches the verified upstream skill. Repeat with a mixed group, a mode-only difference, and lockfile failures before and after replacement once a review commit exists. | The exact match updates only the selected entry as required by [Skill Installation AC19](skill-installation-spec.md#acceptance-checks), leaves installed files untouched, and creates no review branch or commit by itself. In a mixed group, only edits still needing review appear in the commit. A mode-only difference is not a match. Both failures retain and identify the review commit and checkout, exit nonzero, and distinguish unchanged prior bytes from possible replacement with unconfirmed durability. | Local Git, lockfile fault-injection, and installed-wheel CLI tests. |
| AC9 | R2, R6 | Edit a personal skill and contribute using the personal lockfile from another working directory. Repeat for a reference with multiple eligible copies or a mismatched manifest. | The unique match prepares an edit from home. Ambiguous selections and mismatched scope fail before review work. | Local-Git CLI integration. |
| AC10 | R5 | Prepare different reviews at the same UTC second in a shared source review namespace, first with a prior packed branch and then with concurrent preparations. | The first review keeps the conventional timestamp name. All proposals use distinct branch names and push destinations without altering existing branches. | Local Git branch-allocation integration tests. |

## Assumptions

None. The lockfile baseline and Git provenance are requirements, not assumptions.

## Open Questions

None.

## Revision and Handoff Notes

Revision `2.13` includes unmanaged sync targets in review-workspace protection.
The contract specifies which directories may hold review workspaces and
requires regenerated catalog entries to describe the committed bytes of
unchanged skills. [Installation R4](skill-installation-spec.md#r4--canonical-installed-tree-digest)
owns digest compatibility for historical baselines. The operating guide is in
the [README](../../README.md#contributing-installed-skill-changes-upstream).

Verify review diffs, isolated workspaces, and lockfile failure recovery with
temporary Git sources, without external pushes or PR creation.

**Implementation handoff gate (`AC7`).** Run the focused application, adapter,
and CLI tests and the complete gate under
[Commands and validation](#commands-and-validation).

### Implementation and Verification Evidence

The [contribution slice](../../src/ritebook/features/skill_contribution/) owns
selection, Git review preparation, and the publisher and installation bridges.

| Checks | Evidence |
| --- | --- |
| AC1, AC3–AC5 | [Application tests](../../tests/unit/features/skill_contribution/), [Git integration tests](../../tests/integration/features/skill_contribution/), and [installed-wheel workflows](../../tests/e2e/test_skill_contribution_workflow.py) exercise selected edits, fresh workspaces, locked bases, recorded branches, and publication before commit. |
| AC2 | [CLI adapter tests](../../tests/unit/adapters/inbound/cli/test_adapter.py) and [installed-wheel workflows](../../tests/e2e/test_skill_contribution_workflow.py) exercise single and grouped outcomes. [Source-CLI tests](../../tests/integration/features/skill_contribution/test_contribution_workflow.py) cover guidance when path overrides cannot be resolved or inspected, or Git is unavailable, without changing the lockfile or creating a review. |
| AC4–AC5 | [Source-CLI tests](../../tests/integration/features/skill_contribution/test_contribution_workflow.py) verify that overlapping edits produce an ordinary Git merge conflict on the recorded branch. [Regeneration adapter tests](../../tests/integration/features/skill_contribution/adapters/outbound/test_index_regeneration_adapter.py) verify stage-specific discovery and write guidance without exposing publisher diagnostics. |
| AC6 | [Schema-v3 selection tests](../../tests/integration/features/skill_contribution/adapters/outbound/test_json_lockfile_reader.py) cover exact references, manifest resolution, rejection of a same-named manifest in the wrong directory, portable target identity, and recovery guidance for legacy local sources. |
| AC8 | [Installed-wheel workflows](../../tests/e2e/test_skill_contribution_workflow.py) exercise mixed review and landed results; [contribution orchestration tests](../../tests/unit/features/skill_contribution/) and [lockfile write tests](../../tests/integration/features/skill_installation/test_landed_reconciliation.py) cover persistence failure and retained review results. |
| AC9 | [Personal sync integration tests](../../tests/integration/test_user_skill_sync.py) exercise home-relative contribution selection. |
| AC10 | [Branch-allocation integration tests](../../tests/integration/features/skill_contribution/test_review_branch_allocation.py) verify packed and concurrently created Git refs and preservation of the full timestamped name when a long single-skill path fits. |
| AC3, AC5 | [Review workspace and catalog tests](../../tests/integration/features/skill_contribution/test_review_inputs_and_paths.py) exercise protected destinations and a separate consumer-repository override. Both these tests and the [installed-wheel grouped review](../../tests/e2e/test_skill_contribution_workflow.py) install an untouched skill with checkout attributes from the completed proposal. [Git review tests](../../tests/integration/features/skill_contribution/test_review_branch_allocation.py) verify that staging failures retain the checkout without a commit. |

#### Commands and validation

Run focused tests through the Makefile, then the complete verification gate:

```bash
PYTEST_ADDOPTS='tests/unit/features/skill_contribution tests/integration/features/skill_contribution tests/unit/adapters/inbound/cli/test_adapter.py' make test
make verify
```
