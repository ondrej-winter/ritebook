# Specification: Skill Installation

## Status

- State: Active
- Revision: 3.11
- Acceptance basis: Existing lockfile-only sync and transactional direct-install
  contracts; maintainer-confirmed checkout-driven sync, landed-contribution
  reconciliation, and installation audit decisions on refresh side effects,
  content, target resolution, and lockfile failure reporting; maintainer request
  for personal skill configuration and sync; maintainer-confirmed rejection of
  a lockfile recorded for a different sync manifest.
- Accepted by / on: Ritebook maintainer / 2026-12-08 (checkout-driven sync)
  and 2026-12-09 (landed contributions, installation audit, and personal sync)
  and 2026-12-10 (sync lockfile manifest matching); original contract acceptance
  not recorded.
- Owner: Ritebook maintainers
- Last reviewed: 2026-12-10
- Implementation state: Implemented
- Dependencies: [Shared Catalog Contract](shared-catalog-contract-spec.md), [Index Registry](index-registry-spec.md), and [Skill Linter](skill-linter-spec.md) (single-file validation)

## Objective and Context

Ritebook installs one exact skill into an explicit target and synchronizes the
skills declared in `ritebook.toml`. Both workflows use the verified source binding
defined by the [Shared Catalog Contract](shared-catalog-contract-spec.md).

### Design rationale

The installed-tree digest records the last installed baseline. Matching an
index's candidate content cannot prove prior ownership or distinguish local
edits from an interrupted update.

A landed contribution may advance a baseline only for an already-owned skill
whose installed tree exactly matches verified content on its recorded branch.
This closes a selected edit without relaxing sync's rules for preserving edits
or adopting unmanaged files.

Project sync uses only the portable lockfile to avoid duplicate ownership state.
This trades whole-sync rollback and automatic recovery for partial progress and
manual repair. Users serialize mutating installation commands. Direct install
retains its user-level ownership registry and recoverable transaction.

Schema-v1 and schema-v2 installation state lack the ownership and provenance
evidence required by the current contract. Reading either requires regeneration.
Schema-v3 state written with the earlier tree ordering remains verifiable under R4.

Sync handles current declarations only. Removing a declaration relinquishes
ownership without deleting files; destructive replacement requires explicit
`--force` and still enforces path and source safety.

Project source declarations remove per-machine alias setup while preserving
update-on-sync: the project shares where and what to resolve, not a fixed
version of each skill. Skipping refresh is a deliberate choice of an existing
verified catalog snapshot, not an offline promise or lockfile replay.

A newly published collection child can introduce a conflict the declarations
cannot reveal. Checking that candidate before making it current avoids both
rejecting valid declarations against stale metadata and advancing a binding on a
run that rejects the target layout.

## Scope

- In scope: exact direct install, declaration-scoped project and personal sync, declared
  source setup, catalog refresh control, generated lock and ownership state,
  content identity, default local-edit and unmanaged-target preservation,
  explicit force replacement, direct-install locking and recovery, sync partial
  completion and manual repair, retirement of project-local installation state,
  path and symlink safety, deterministic output, CLI behavior, schema-v1 and
  schema-v2 migration rejection, and targeted lockfile reconciliation for landed
  contributions.
- Out of scope: ad hoc undeclared sources, exact lockfile replay, a zero-network
  sync mode, per-skill version selection, default direct-install destinations,
  dependency resolution between skills, publisher signatures, cross-host shared
  ownership state, automatic deletion of undeclared targets, and force overrides
  for symlinks, special files, dangerous paths, unsafe ancestry, or invalid
  provenance. Automatic whole-sync rollback, next-run journal recovery, sync
  concurrency coordination, changes to direct-install state, and changes to
  index-registry locking are outside the sync contract. Personal sync does not
  schedule background work or configure agent clients.

## Requirements

### R1 — Exact direct installation

- `skills install` requires a fully qualified
  `<local-alias>/<skill-path>` reference and explicit `--target`.
- The selector is exactly one schema-v1 catalog path: `<skill>` or
  `<collection>/<skill>`. Direct install never expands collections and never
  falls back to `skills[].name`.
- Ritebook verifies the cached index bytes and the root index bytes at the bound
  `source_revision` against the registered `index_digest` before parsing or using
  skill metadata.
- Cached-index digest verification occurs before JSON decoding or parsing.
- `skill_file` must name the canonical `SKILL.md` file inside the selected skill
  directory.
- Ritebook copies the complete tracked skill tree from the bound commit,
  preserving paths, regular-file bytes, and executable bits within the R4 safety
  rules. Git export attributes must not omit or rewrite installed files. Ritebook
  never substitutes a mutable working tree or current `HEAD`.
- Before target planning, staging, or mutation, Ritebook validates the selected
  committed `SKILL.md` through the linter's single-file API. Its validated `name`
  and normalized `description` must exactly match the selected index entry.
- Ritebook may install a missing target. Without `--force`, direct install
  preserves any existing target and exits nonzero.
- With `--force`, an existing normal directory is transactionally replaced even
  when it is unmanaged or differs from its last committed digest. Successful
  replacement establishes fresh ownership and the candidate tree digest.
- `--force` does not authorize replacement of symlinks, regular files, special
  files, dangerous paths, unsafe ancestry, invalid source trees, or targets that
  changed after inspection. The filesystem root, user home, and working
  directory remain protected even when named by a different path spelling or
  when a requested replacement would remove them through an ancestor.

### R2 — Requirements and portable target identity

- `skills sync` reads `ritebook.toml` by default and accepts `--file`.
- Optional `[indexes.<local-alias>]` tables in the selected requirements file
  declare project catalog sources. Each table contains a required string
  `source` and may contain a string `branch`; reject unknown fields and invalid
  declarations using
  [Index Registry R10](index-registry-spec.md#r10--project-declared-source-selection-and-isolation).
  The table key is the alias in `[[skills]].name`, not the publisher name.
- `[targets]` maps simple nicknames to non-empty relative target-base paths.
- Every `[[skills]]` entry defines `name` and exactly one of `target` or
  `target_path`.
- Sync target paths must be portable relative paths. They resolve relative to the
  requirements-file directory unless R13 selects the personal manifest.
  Absolute, root-like, home-prefixed, current-directory, and escaping paths are
  invalid in both scopes.
- Exact selectors resolve one indexed skill. A single-segment selector that is
  not an exact skill may expand one first-level collection to its immediate
  indexed children in deterministic path order.
- Collection selectors require `target`; `target_path` represents one exact
  target only.
- Every resolved target receives a deterministic `target_id` computed from its
  normalized portable target path. The identifier does not contain a
  machine-specific canonical path.
- Reject duplicate requirements (subject to R13) and equal, equivalent, or parent-child target
  conflicts provable from the declarations before contacting a source. If
  detecting a conflict requires catalog resolution, check the fully resolved
  targets under R3 before registering or advancing any selected catalog binding,
  mutating a target, or writing the lockfile. `--force` does not bypass either
  check.
- Compare destination components using canonical Unicode equivalence and
  case folding. Keep the requested spelling in the installed path and lockfile.
  A destination must also be disjoint from the selected manifest and lockfile,
  including a custom project lockfile and targets discovered by collection expansion.

Example with an explicit branch and a catalog that follows the remote default:

```toml
[indexes.platform-skills]
source = "git@github.com:company/platform-skills.git"
branch = "stable"

[indexes.dev-skills]
source = "git@github.com:company/dev-skills.git"

[targets]
agents = ".agents/skills"

[[skills]]
name = "platform-skills/code-review"
target = "agents"

[[skills]]
name = "dev-skills/debugging"
target = "agents"
```

### R3 — Referenced-index refresh and verified resolution

- After the declaration-only checks in R2, normal sync obtains a verified
  refresh candidate for each distinct referenced alias, scoped to the project's
  binding for a declared alias or the selected global binding otherwise. R12
  owns checkout-driven setup and skip-refresh.
- Resolve selectors against those candidates, not against stale bindings. Do
  not register or advance any selected binding until the full resolved target
  set passes R2. If a candidate reveals a conflict, leave all selected bindings,
  target trees, and the lockfile unchanged. Source access to verify a candidate
  is permitted. On a conflict-free run, activate bindings through the registry's
  [sync refresh boundary](index-registry-spec.md#r11--refresh-or-reuse-a-declared-catalog-snapshot)
  before target mutation.
- An unresolved alias or any refresh failure aborts sync before target mutation or
  lock or ownership-state changes. Sync never falls back to stale
  cached metadata after a requested refresh fails.
- Verify the selected commit and exact index bytes before parsing the verified
  cached index. Materialize each selected skill from that same commit with the
  exact tracked-tree semantics in R1.
- Every selected exact or collection-expanded skill passes committed-header
  coherence before any target or generated installation-state mutation begins.
- Direct install remains explicitly offline against the already registered
  binding; users choose `indexes update` when they want a newer direct-install
  source.

### R4 — Canonical installed-tree digest

- Every owned installation records `installed_tree_digest` as
  `sha256:<64-lowercase-hex>`.
- The digest input begins with a versioned Ritebook tree-hash domain marker.
- Ritebook walks the complete skill tree without following symlinks and sorts
  entries by relative POSIX path encoded as UTF-8.
- For each directory the digest includes entry type and path. For each regular
  file it includes entry type, path, executable-bit state, byte length, and exact
  file bytes.
- Timestamps, uid/gid, platform inode numbers, and non-executable permission bits
  are excluded.
- Symlinks, sockets, devices, fifos, and other special files make a source or
  managed target invalid.
- Staged candidates, installed targets, ownership checks, local-edit detection,
  and contribution baselines all use the same algorithm.
- Existing schema-v3 records may carry a digest from an earlier writer that
  visited directory children immediately after their parent. On a canonical
  digest mismatch, verify the recorded digest against that historical ordering.
  A successful sync writes the canonical digest for each verified, unchanged
  target without rewriting its files. Preserve the recorded baseline for a
  locally modified target. Contribution verifies the historical digest against
  the locked commit before comparing its canonical tree with the installed tree.

### R5 — Lockfile authority and direct-install ownership

- Sync reads its installation baseline only from the selected strict
  schema-v3 `ritebook.lock`, including an explicit project `--lockfile`
  override. It uses the target root defined by R2 and R13 and derives canonical
  machine paths in memory.
- An index supplies verified candidate content and provenance, but establishes no
  prior installation ownership or authority to replace existing files, even when
  they match the current candidate.
- Sync must not read, create, update, or depend on a separate installation ledger,
  journal, or sync operation-lock file, either in `.ritebook/` or elsewhere.
- When the lockfile is absent, sync has no prior ownership evidence. It installs
  missing targets and skips existing directories without `--force`. It records
  the skips as issues and exits nonzero; force may establish a new baseline for
  safe replaced directories.
- Use R6 to decide whether to replace an existing target. For a preserved local
  edit, keep the prior digest and provenance; never adopt the edited bytes as a
  new baseline.
- Direct install stores ownership in
  `~/.config/ritebook/installations.json`, or the explicit
  `--installation-registry-path` override.
- Direct-install ownership entries are sorted by `target_id` and record the
  owning workflow, requirement, target identity, canonical target, installed tree
  digest, and verified source provenance.
- Direct entries bind `target_id` to the SHA-256 of the UTF-8 bytes of the
  canonical absolute target. Historical sync ownership rows use their portable
  target identity. Each desired row identifies one distinct canonical destination.
  When an existing destination has more than one spelling on the current
  filesystem, a forced replacement records one fresh ownership row for it.
  Distinct directories on a case-sensitive filesystem keep separate records.
  Direct ownership supports both registered Git URLs and local Git repositories.
- Direct-install ownership files use schema version 3, strict root and entry
  validation, no unknown fields, atomic same-directory replacement, and POSIX
  mode `0600` where supported.
- Schema-v1 and schema-v2 direct-install registries are not current ownership
  evidence. Ritebook rejects them with instructions to inspect and remove or
  relocate legacy targets before reinstalling.

### R6 — Declaration-scoped sync and explicit force replacement

For each target resolved from the current requirements file, sync classifies the
current tree against ownership from R5 and the recorded `installed_tree_digest`:

- **missing:** install the candidate and establish ownership;
- **owned and unchanged, candidate unchanged:** keep the target without rewriting
  it, unless `--force` requests rematerialization;
- **owned and unchanged, candidate changed:** replace it from the staged candidate;
- **owned but locally modified:** preserve it and record a local-change issue
  without `--force`; replace it with `--force`;
- **unmanaged existing target:** preserve it and record an unmanaged-target issue
  without `--force`; replace it with `--force`;
- **unsafe or unverifiable:** fail closed without replacing the target.

Targets not resolved from the current requirements file are outside sync's scope:
Ritebook does not plan, inspect, modify, delete, or retain ownership metadata for
them. Removing a declaration leaves its directory untouched and removes its entry
from newly generated sync state.

Force replacement is exact: Ritebook stages the verified index candidate,
revalidates the observed current tree digest immediately before mutation,
replaces the selected directory, and establishes new ownership only after
replacement and the lockfile write succeed.
`--force` does not relax source, target, symlink, special-file, path-containment,
or inspection-snapshot checks. Sync does not promise a transaction spanning all
targets and the lockfile. Direct install retains R7's transaction guarantees.

### R7 — Staged writes, sync interruption, and direct-install transactions

#### Shared target protection

- Each replacement is staged beside the target. Immediately before mutation,
  Ritebook revalidates symlink-free ancestry, target type, canonical identity,
  and the tree digest captured during inspection.
- Staging and backup names are bounded independently of the target basename.
  Creating a sibling artifact must not fail merely because a valid target
  basename already uses the filesystem's name limit.
- Tree hashing opens every ancestor and descendant directory without following
  symlinks. Replacement uses descriptor-relative mutation against verified parent
  directories. Removing sync transactions does not weaken these path protections.

#### Project sync

- Sync stages and validates complete candidate content before replacing its
  target; it must not copy candidate files into a live target incrementally.
- Sync writes the lockfile by atomic same-directory replacement. A failed write
  before replacement preserves the previous complete file, or leaves it absent
  if no file existed. A directory I/O failure after replacement reports that the
  new lockfile may be visible with unconfirmed durability. A target placement
  with unconfirmed durability retains any prior tree and reports its location.
- Sync does not acquire an installation operation lock, implement an alternative
  concurrency coordinator, or promise compare-and-swap protection of lockfile
  writes. Users must run one mutating installation command at a time for the
  affected targets and project. Overlapping invocations are unsupported.
- Index refresh still uses the index registry's independent transaction and
  locking protocol. This does not serialize sync target mutations.
- Sync does not persist a recovery journal, retain batch-wide rollback state, or
  automatically recover earlier invocations. Completed replacements may remain
  after a later target failure, lockfile-write failure, or process interruption.
- A later sync compares current targets with the available lockfile baseline.
  Mismatches are preserved and reported as local changes; existing directories
  without a baseline are preserved and reported as unmanaged. Neither matching
  current index content nor a suspected interrupted run authorizes adoption.
- On handled failure, diagnostics must explain possible partial progress and
  manual repair. After interruption, users inspect affected content and rerun;
  force replacement requires explicit choice after review, never automatic retry.
- Temporary staging and per-target replacement artifacts may exist beside a
  target. Clean up artifacts belonging to the current invocation when possible;
  report retained paths on handled cleanup failures. Interrupted runs may require
  manual inspection and cleanup. There is no cross-target atomicity guarantee
  or guarantee that a target is continuously present during replacement.

#### Direct install

- Direct install acquires an exclusive operation lock before reading
  ownership state. The lock remains held through verification of the registered
  snapshot, target inspection, mutation, generated-state commit, and finalization.
- Lock acquisition is bounded and a conflicting live operation produces a
  user-facing error. Direct install acquires its operation lock before registry
  access and target or generated-state work.
- Hold the registry's shared snapshot lock until the committed index is verified
  and the selected tree is exported. Release it before inspecting or mutating the
  installation target, once further work uses the private export.
- Backup, rollback, and interrupted-run recovery use descriptor-relative mutation
  against verified parent directories; journal entries retain stable path strings
  only for durable recovery guidance.
- Target and recovery paths must not overlap installer-owned state, including
  when existing directory prefixes have different spellings on the filesystem.
- The prior target is moved to an installer-owned same-filesystem backup. The
  backup is retained until all generated-state files for the operation commit.
- Ownership reads compute a SHA-256 digest from the exact bytes they parse.
  Direct install attaches the ownership snapshot digest to its generated
  ownership candidate.
- Immediately before state backup or replacement, the transaction compares each
  supplied snapshot digest with the current file bytes and fails without writing
  generated state when a file changed concurrently.
- A persistent schema-v1 transaction journal records the operation identifier,
  phase, target mutations, backup paths, generated-state paths, prior-state
  backups, and candidate-state digests. Journal and phase changes use atomic
  replacement and file/directory synchronization where supported.
- On an ordinary failure before state commit, Ritebook restores prior targets and
  prior generated state before releasing the lock. If restoration fails, it
  retains the journal and backups and reports exact safe recovery paths.
- At the start of the next operation under the same lock, Ritebook recovers an
  existing journal. If every generated-state file matches its candidate digest,
  it confirms directory synchronization where supported before finalizing
  committed target changes. A synchronization error retains the recovery
  evidence for inspection. When the candidate digests do not match, restore
  prior targets and generated state.
- Before recovery mutates any path, validate the private journal's ownership,
  schema, transaction identifier, and derived backup locations. State backups
  and restoration use verified directory descriptors. An invalid journal or
  independently changed state is retained for inspection.
- Journal the state-backup locations before copying prior state. Record
  completed rollback before deleting its backups so a second interruption
  during cleanup can resume without repeating restoration.
- Before placement, save the candidate and prior directory identities and tree
  digests in private transaction data bound to the target and operation ID.
  Rollback may remove a live candidate only when this evidence still matches.
  If a v1 journal predates this evidence, restore a backup into a missing
  target or finalize a confirmed state commit when safe. Preserve an
  unverifiable live tree, its journal, and backup for manual inspection.
- A successful operation removes only its own journal, staging paths, backups,
  and prior-state snapshots.

### R8 — Truthful schema-v3 lock state

`ritebook.lock` is portable, deterministic state, shared only for project sync. The closed
root object contains `schema_version` (`3`), `requirements_file`, `state`
(`complete` or `partial`), and the `skills` and `issues` arrays. Both readers
reject missing required or unknown fields.

`requirements_file` records a portable reference to the manifest used for sync,
not an absolute machine path. In the standard layout, `ritebook.toml` identifies
the manifest beside `ritebook.lock`. For a custom layout, a coincidentally
matching filename is not evidence that the files belong together. Before
refreshing catalogs or using an existing lockfile as a baseline, sync compares
the stored reference with the selected manifest's path relative to the lockfile.
A mismatch fails even with `--force`, without changing the lockfile, bindings,
or targets. A checkout moved with that relative layout unchanged still matches.
[Skill Contribution R6](skill-contribution-spec.md#r6--data-and-provenance-requirements)
owns manifest selection and target resolution for contribution. The lockfile
field set and schema version do not change.

Each skill entry has these fields:

| Fields | Meaning |
| --- | --- |
| `requirement`, `index_name`, `skill_name` | The resolved exact qualified reference, its local index alias (not the published name), and the resolved skill name. The selector follows the [shared catalog identity and path rules](shared-catalog-contract-spec.md#r1--shared-terminology-and-identity). |
| `target`, `target_id` | The safe portable path relative to the target root (R2, R13) and its SHA-256 identity from R2. |
| `source`, `source_type` | A portable remote Git URL with type `git_url`. Local repository paths and `file:` URLs identify machine-local sources and are invalid in a lockfile. |
| `source_revision`, `source_branch`, `index_digest` | The verified full Git commit, canonical retrieval branch, and exact-byte index digest in [Shared Catalog Contract R6](shared-catalog-contract-spec.md#r6--source-provenance-contract). |
| `index_schema_version` | The publisher index schema version used to install the skill. |
| `skill_path`, `skill_file` | Safe source-repository-relative skill and `SKILL.md` paths. They include the published `skills_root` and may have more segments than the catalog selector. |
| `installed_tree_digest` | The digest of the accepted installed baseline, computed as in R4 after installation or reconciliation under R10. |
| `desired`, `status` | Whether the entry is desired and its state: `materialized` or `local_changes`. |
| `target_ref` (optional) | The requirements target nickname. |

An issue entry contains `code`, `target`, and `detail`, with an optional
`requirement`. In this example, source and content digests are illustrative;
`target_id` is computed from the shown target path:

```json
{
  "schema_version": 3,
  "requirements_file": "ritebook.toml",
  "state": "complete",
  "skills": [
    {
      "requirement": "platform-skills/code-review",
      "index_name": "platform-skills",
      "skill_name": "code-review",
      "target": ".claude/skills/code-review",
      "target_id": "sha256:f7cbdcdef65a2824eae9956bc4be1fc8d86859db63584e2e203b9efae9381b87",
      "target_ref": "claude",
      "desired": true,
      "status": "materialized",
      "source": "git@github.com:company/internal-skills.git",
      "source_type": "git_url",
      "source_revision": "0123456789abcdef0123456789abcdef01234567",
      "source_branch": "refs/heads/main",
      "index_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "index_schema_version": 1,
      "skill_path": "skills/code-review",
      "skill_file": "skills/code-review/SKILL.md",
      "installed_tree_digest": "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
    }
  ],
  "issues": []
}
```

- `skills` describes only currently declared targets that Ritebook owns, including
  locally modified owned targets preserved by sync.
- New sync writes set `desired` to `true`. Valid older schema-v3 entries with
  `desired: false` remain readable but do not establish sync ownership. A
  redeclared target with only an undesired entry is unmanaged until sync
  establishes a new baseline. Omit undeclared entries from new state.
- The historical status `retained` is readable only on an undesired row.
  Reject a desired row with that status before accepting any ownership from the file.
- `status` is `materialized` for an unchanged, installed, or reconciled target,
  or `local_changes` for a declared edited owned target preserved without force.
- `issues` describes current declared targets that could not be materialized.
  Issues use stable codes and terminal-safe detail.
- `state` is `complete` only when every current declared target is materialized
  and no issue remains. Undeclared directories do not make state partial.
- Entries are sorted by `target_id`; issues are sorted by target and code.
- The file contains no timestamps, canonical machine paths, credentials, or local
  repository sources. Re-running a complete no-change sync produces identical
  bytes.
- Schema-v1 and schema-v2 lockfiles are rejected without automatic migration.
  They cannot bootstrap current ownership or provenance. `--force` authorizes
  target replacement but does not migrate invalid generated state.

### R9 — Partial reconciliation and CLI results

- Skipping a declared target does not erase independent successful target mutations.
- After processing current declarations normally, Ritebook writes lock state
  describing current declared owned targets and issues. Sync writes no companion
  ownership file. Handled per-target failures must not be recorded as materialized
  successes.
- Sync exits zero only when every current declaration is materialized. It exits
  nonzero when any declared target was skipped or failed, lockfile persistence or
  cleanup failed, or index refresh failed. A fatal error may leave the previous
  lockfile and already changed targets; output must not claim batch rollback.
- Success output reports installed, updated, and unchanged counts.
- Partial output reports those counts plus one terminal-safe diagnostic per issue.
- A local-change skip explains that `--force` overwrites the selected skill and
  that `skills contribute <qualified-reference>` can prepare an upstream change
  when the lockfile contains one eligible match; explain the ambiguity instead
  when it contains multiple destinations for the reference. Where the manifest cannot be determined
  unambiguously, include the required `--file` argument in the suggested command
  under [Skill Contribution R2](skill-contribution-spec.md#r2--cli-shape).
  The contribution workflow prepares a local commit and manual push/review
  instructions; diagnostics must not promise automatic merge-request creation.
- An unmanaged-target skip explains that the directory was preserved and force
  can establish a new baseline. Missing-lockfile guidance must not suggest
  contributing an entry that has no recorded baseline.
- If an existing destination is a regular file or a special entry, explain
  that installation requires a directory and advise choosing a different
  destination or relocating the entry.
- CLI handlers translate command-construction, application, adapter-validation,
  and persistence errors without traceback leakage or terminal-control injection.
- Direct install reports success only after ownership state commits and
  transaction artifacts are finalized.

### R10 — Contribution compatibility

Sync preserves the verified provenance and installed-tree digest in R8 for both
materialized targets and owned targets it leaves locally edited. Do not invent a
contribution baseline for a target recorded only as an issue. The consumer's
selection and reconciliation triggers are owned by
[Skill Contribution R6–R7](skill-contribution-spec.md#r6--data-and-provenance-requirements).

Installation owns the lockfile update for selected, already-owned edits that
contribution has verified as landed. Expose that update through an
installation-owned application boundary:

- Reconcile only the explicitly supplied landed entries in the selected
  schema-v3 lockfile. Require the existing desired entry, target identity, and
  baseline to agree with the verified selection. Recheck that the installed tree
  still matches the candidate before accepting it as the new baseline.
- Advance the verified source binding, index and source paths, and
  `installed_tree_digest` together. Preserve the requirement, target identity,
  source locator, and recorded fetch branch; set the entry to `materialized`.
  Clear only the local-change issue for the reconciled target. Preserve all
  unrelated entries and issues and apply R8's state and deterministic ordering
  rules; do not mark unresolved work complete.
- Persist all reconciled entries in one atomic lockfile replacement. A failure
  before replacement leaves the previous bytes intact. If persistence fails
  after replacement, report that the new lockfile may already be visible but its
  durability was not confirmed. Do not claim rollback. Follow R7's
  serialized-writer boundary and reject a detected change to the lockfile or
  selected target before replacement instead of overwriting newer state.
- Do not write to installed targets, a direct-install registry, the index
  registry, or any companion ownership file. This operation does not change
  the schema or make ordinary sync adopt a matching edited or unmanaged tree.

### R11 — Retire project-local sync state

- Sync must not create `.ritebook/` for bookkeeping. The absence of that directory
  must have no effect on sync, contribution, or lockfile validation.
- Existing `.ritebook/` contents are obsolete to new sync, regardless of their
  format. Sync must not consult, migrate, replay, modify, or automatically delete
  them. The selected lockfile remains authoritative even if an old ledger
  disagrees with it or contains malformed data.
- Project sync rejects skill targets overlapping the `.ritebook/` directory
  beside the selected manifest and lockfile paths inside or naming that directory.
  Reject those paths before activating a catalog binding, even with `--force`
  and even when the directory does not yet exist.
- Upgrade guidance must distinguish disposable old ledgers and lock files from
  possible recovery journals and backups. Users with an unfinished old operation
  resolve it with the previous version or inspect and repair it manually before
  removing old artifacts. New sync does not infer recovery instructions from
  those files.
- After confirming that no old operation or recovery remains pending, users may
  remove obsolete generated `.ritebook/` data. Preserve unrelated files; no new
  automatic cleanup command is required.
- Direct-install registries, locks, and journals, and index-registry locking and
  provenance, retain their existing contracts.

### R12 — Checkout-driven sync and refresh control

- Sync passes the selected requirements file and its referenced catalog
  declarations to the registry's published application interface. Apply the R2–R3
  conflict boundary with
  [Index Registry R10–R11](index-registry-spec.md#r10--project-declared-source-selection-and-isolation)
  for catalog selection and activation. A checkout that declares every referenced
  source can sync without any prior `indexes add`. A requirements file without
  declarations keeps its existing global-registry workflow.
  `--registry-path` selects the global registry used for undeclared aliases and
  conflict checking; it does not change project scope.
- `skills sync --skip-index-refresh` uses each referenced alias's existing
  verified binding instead of refreshing it. A declared alias must use its
  matching project binding under
  [Index Registry R11](index-registry-spec.md#r11--refresh-or-reuse-a-declared-catalog-snapshot);
  an undeclared alias must use its existing global binding. The flag must
  neither register a missing alias nor advance a catalog. Git may retrieve the
  recorded commit if it is missing, but must never substitute another commit.
  If a verified binding is missing or invalid, report the alias and how to
  establish it (run normal sync for a declared alias; register an undeclared
  alias if absent, or repair its catalog if damaged).
- A declaration error, alias conflict, failed refresh, or unavailable verified
  source snapshot fails non-interactively before target mutation or lockfile
  writes, even with `--force`. Sync does not fall back to another source or
  stale metadata in normal mode. This guarantee does not add whole-sync
  rollback or turn the lockfile into a source selector.
- Installation and contribution continue to use R8's existing schema-v3
  provenance and ownership fields. Project catalog bindings are registry state;
  they do not reintroduce a sync ledger, journal, or `.ritebook/` bookkeeping
  prohibited under R5 and R11.

### R13 — Personal skill configuration and sync

- `skills init --user` creates `~/.config/ritebook.toml` with an empty skill
  list and target nicknames for Claude Code (`.claude/skills`), Copilot
  (`.copilot/skills`), and Codex (`.agents/skills`). Do not overwrite an
  existing entry, follow symlinks, choose catalog sources, or install skills.
  The installation use case supplies the starter targets. Its filesystem
  adapter creates the TOML file and the CLI reports the outcome.
- `skills sync --user` selects that manifest instead of the current
  directory's manifest; it cannot be combined with `--file`. Selecting the
  canonical personal manifest directly with `--file` uses the same scope.
  Project sync does not fall back to personal settings. Reject aliases to the
  personal manifest rather than elevating a project selection to user scope.
- The personal manifest uses the same target syntax and catalog selection rules
  as project sync, but resolves targets relative to the home directory. A
  selector may be declared for distinct destinations. Keep R2's conflict
  checks, reject targets overlapping the personal manifest or lockfile, and
  retain the normal ownership, path safety, and force behavior.
- Personal sync uses only `~/.config/ritebook.lock` for ownership. Reject
  `--lockfile` overrides in personal scope, and reject project lockfile paths
  that would overwrite either personal configuration file. Require regular
  personal files and no symlinks in their paths. Do not mix project and personal
  lock baselines or change the schema-v3 fields.

The fixed manifest location makes the target root unambiguous without granting
project manifests access to home-relative targets. Separate lockfiles let
personal and project sync update independently.

## Constraints and Execution Boundaries

- Domain and application code remain independent of JSON, TOML, Git commands,
  filesystem APIs, process-lock APIs, and CLI rendering.
- Adapters validate all untrusted generated state before returning application
  DTOs.
- Cross-slice refresh uses the index registry's published application port; the
  installation application does not import index-registry adapters.
- Production diagnostics do not reveal Git credentials, raw state payloads, raw
  index bytes, raw skill contents, or terminal controls.
- Target mutation uses same-filesystem atomic rename semantics. Cross-device
  target replacement is unsupported. A directory replacement may use multiple
  renames; it is not a whole-sync atomic operation.
- Direct install may use a platform-specific advisory lock where supported, but
  unsupported locking must fail closed. Sync has no installation lock requirement
  and must not substitute a user-global sync lock or stale-lock protocol.

## Acceptance Checks

| ID | Requirement | Conditions and action | Expected observable result | Verification method |
| --- | --- | --- | --- | --- |
| AC1 | R1, R4, R5, R7 | Direct install missing and existing targets with and without force; vary case spelling and use a basename at the filesystem's limit; inject state-write failures and terminate a process. | Existing targets remain without force; force records verified replacement, with one row per physical destination; protected directories remain disallowed; rollback and next-run recovery guarantees hold. | Direct-install application, adapter, process integration, and installed-wheel tests. |
| AC2 | R2, R3 | Sync exact and collection requirements after sources advance, then fail one refresh. | Select from verified refreshed candidates and activate bindings after conflict checks. Refresh failure changes no targets or installation state and has no stale fallback. | Application fakes and local-Git integration/E2E tests. |
| AC3 | R4 | Vary tree creation order, timestamps, paths, executable bits, bytes, and entry types. | Equivalent trees hash identically; content-identity changes alter the digest; symlinks and special files fail. | Existing canonical-tree and filesystem adapter tests. |
| AC4 | R5, R6 | Sync missing, unchanged, outdated, modified, and unmanaged declared targets, with and without force; omit prior declarations. | Missing targets are installed. Owned unmodified targets are rewritten only when the candidate changes or force is set. Modified or unmanaged targets survive without force; preserved edits retain the old baseline. Force replaces only safe selected targets. Omitted directories remain untouched and lose their lock entries. | Reconciliation unit tests and installed-wheel sync tests. |
| AC5 | R7, R9 | Install and update a target with a basename at the filesystem's limit. Fail staging allocation, a later target replacement, or lockfile persistence; kill sync after an installed target changes but before lockfile replacement. | Long-name targets use bounded artifacts. On failure, no incomplete candidate is copied into a live target; earlier replacements may remain; lockfile bytes remain whole; an actionable diagnostic reports possible partial progress without a traceback. Rerun preserves mismatches or unmanaged targets and permits reviewed force repair without journal recovery. | Filesystem fault injection, a deterministic process-kill sync integration test, and installed-wheel long-target sync. |
| AC6 | R7, R11 | Exercise sync with no local state directory and with an old operation-lock file held; inspect its ports and wiring. | Sync acquires no installation operation lock or alternative coordinator and does not use the transaction journal. Concurrent sync correctness is not promised; direct-install locks still work. | Sync orchestration spy/fake tests, held legacy-lock integration fixture, and direct-install process-lock regression test. |
| AC7 | R8, R9 | Combine a successful target, local edits, and an unmanaged directory. | Lock schema v3 records only current owned targets and sorted issues with partial state; success remains; exit is nonzero; edits suggest force or contribution, and unmanaged content suggests force without inventing a contribution baseline. | Application, CLI diagnostic, and installed-wheel tests. |
| AC8 | R8, R11 | Run a complete sync twice, including a relocated checkout and a custom lockfile path. | No-change sync mutates no targets, produces byte-identical portable lock state, and creates no `.ritebook/` bookkeeping directory. | Local filesystem integration and installed-wheel tests. |
| AC9 | R5, R8, R10 | Supply legacy or malformed selected lockfiles, unsafe sources, unknown fields, undesired entries, and issue-only contribution state. | Strict readers retain rejection behavior even with force; undesired entries establish no ownership or contribution baseline. | State-reader, contribution-reader, and application tests. |
| AC11 | R5, R8, R9 | Delete the selected lockfile while both missing and existing declared skills are present; rerun with and without force. | Missing targets install; existing directories remain and are reported without force; force establishes a new verified baseline; existing old ledgers cannot override this rule. | Reconciliation tests and installed-wheel missing-lockfile workflow. |
| AC12 | R5, R11 | Present conflicting or malformed old `.ritebook/` ledgers, journals, and unrelated sentinel files. Separately, select a skill target or lockfile overlapping the legacy directory; read upgrade guidance. | The selected lockfile governs normal sync, which ignores and leaves all old contents unchanged. An overlapping path is rejected before bindings advance. Docs distinguish pending old recovery from disposable state and describe manual retirement. | Filesystem integration/E2E tests plus documentation review. |
| AC13 | R9, R10, R11 | Edit a lockfile-backed skill, sync, and prepare a contribution without `.ritebook/`. Repeat with a custom layout that requires `--file`. | Sync preserves edits and prior provenance and includes `--file` in guidance when needed. Contribution uses the unchanged schema-v3 baseline and prepares a local review without automatic push or MR creation. | Installed-wheel sync/contribution workflow. |
| AC14 | R1, R3 | Try direct install and sync when the committed header is invalid or its validated name or trimmed description differs from the verified index entry. In sync, include another valid selected skill. | Direct install rejects the candidate before target planning. Neither workflow modifies selected targets or writes installation state, including for the otherwise valid sync selection. | Committed-header adapter and installation reconciliation tests. |
| AC15 | R2, R3 | First sync with duplicate requirements or overlaps provable from the declarations. Separately, select multiple aliases and publish a collection child that creates an equal, equivalent, or parent-child overlap only after expansion. Repeat with force. | The first case fails without source contact. The second reads the verified candidate and discovers the conflict without registering or advancing any selected binding, including otherwise valid aliases. Both leave targets and lockfile bytes unchanged. | Recording source and registry ports with local-Git fixtures and binding, target, and lockfile snapshots. |
| AC16 | R2, R3, R12 | In a clean checkout and user environment, sync from a selected requirements file with declared sources, advance the selected upstream, then sync again. | No manual or global registration is needed. The first run installs the declared skills; the second advances verified content and records actual schema-v3 provenance. Neither run creates `.ritebook/` bookkeeping. | Requirements-reader, orchestration, and installed-wheel CLI checks with controlled Git sources. |
| AC17 | R3, R12 | After normal sync, advance upstream and run with `--skip-index-refresh`; repeat on a clean checkout without a corresponding binding and with a conflicting global alias. | A populated project uses the previously selected snapshot, even if exact-commit retrieval is needed. Missing or conflicting state yields a nonzero, actionable result and leaves targets and the lockfile unchanged. | Recording Git adapter, CLI and filesystem integration checks. |
| AC18 | R2, R3, R12 | Sync a requirements file with no project declarations, using a global registry override, with and without `--skip-index-refresh`. | Global registration remains the source of undeclared aliases. Normal sync refreshes it; skip-refresh uses its verified binding without advancing it. Direct install and global listings are unchanged. | CLI and application regression checks. |
| AC19 | R4, R8, R10 | Reconcile selected landed entries alongside another edited skill and an unrelated issue, then reconcile the last outstanding issue. Separately, change a selected tree or the lockfile before replacement, and inject persistence failures before and after replacement. | On success one atomic update advances only verified selected entries, sets them to `materialized`, and clears only their local-change issues. All installed files and unrelated records stay unchanged. State stays partial until all declarations are materialized and no issues remain. A detected mismatch or pre-replacement failure leaves the existing bytes intact; a post-replacement failure reports possible visibility without confirmed durability or a rollback claim. | Installation-port integration, deterministic lockfile, and separate pre- and post-replacement fault injection. |
| AC20 | R1, R3, R4 | Direct-install and sync a skill from a verified commit with tracked files affected by `export-ignore` and `export-subst`, including an executable file. | Both workflows preserve the complete tracked tree, exact committed file bytes, and executable bits; the recorded installed digest matches that tree. | Local-Git snapshot and installed-wheel tests. |
| AC21 | R2, R5, R6, R9, R13 | In an isolated home, initialize twice; sync one skill to multiple clients from different working directories, advance Git upstream, edit one copy locally, then sync again and run project sync separately. Try escaping or reserved paths, and symlinked configuration. | Init preserves existing data; sync installs and updates only the appropriate scope, keeps local edits, renders portable lock state, and rejects unsafe paths without overwriting user configuration. | Source-CLI and installed-wheel tests with temporary homes and local Git. |
| AC22 | R5, R8 | Select a valid custom lockfile recorded for another manifest of the same name; repeat with `--force`. Move a matching pair with its relative layout intact and rerun. | The mismatched pair is rejected before bindings, targets, or lockfile change; the relocated matching pair remains usable. | [Source-CLI sync tests](../../tests/integration/test_sync_workflows.py). |

## Assumptions

None. Serialization of mutating commands and repair after interrupted sync are
explicit operational constraints in R7.

## Open Questions

None.

## Revision and Handoff Notes

Revision `3.11` binds sync ownership to the recorded relative manifest reference.
Sync reports when a replacement is visible but directory synchronization fails.
Direct-install recovery must confirm ownership
state before removing backups and retain unverifiable legacy journals. The
contribution spec owns manifest selection and reconciliation triggers.

When implementing, verify direct-install recovery and sync interruption
separately. Coordinate the sync candidate boundary with the registry and verify
contribution compatibility when lockfile behavior changes.

**Implementation handoff gate (`AC10`).** Run `make verify` from the repository
root for formatting, lint, types, import contracts, non-E2E tests, package
builds, and Docker E2E. Report unavailable checks as unverified.

### Implementation and Verification Evidence

- [`install_from_requirements.py`](../../src/ritebook/features/skill_installation/application/use_cases/install_from_requirements.py)
  reads lockfile ownership and uses the dedicated `SyncWriterPort` for staged
  target replacement and atomic lockfile writes.
- `application/use_cases/install_skill.py` uses the direct-install ownership
  registry and recoverable transaction. The composition root wires these
  workflows separately.
- For R1, R6, and R7 (AC1 and AC5), both replacement paths revalidate the
  inspected directory identity and the verified staged digest. The
  [source-CLI regressions](../../tests/integration/test_sync_workflows.py)
  schedule a byte-identical directory replacement or change the staged
  candidate before placement. Even with force, both workflows fail without
  replacing the live target or writing installation state.
- For R1 (AC1), the [source adapter tests](../../tests/integration/features/skill_installation/adapters/outbound/test_source_repository.py)
  reject an oversized cached index before Git access and a nonregular committed
  index even when its blob bytes match the recorded digest. They also verify that
  inherited Git environment variables cannot substitute another object store for
  the registered source.
- For R9 and R12, the [target adapter tests](../../tests/integration/features/skill_installation/adapters/outbound/test_filesystem_installer.py)
  cover typed errors on denied target inspection. The
  [requirements reader tests](../../tests/integration/features/skill_installation/adapters/outbound/test_toml_requirements_reader.py)
  verify invalid UTF-8 produces a manifest diagnostic and sync refuses a
  nonregular manifest without blocking or writing a lockfile. [Source-CLI
  tests](../../tests/integration/test_sync_workflows.py) cover permission errors
  resolving the selected manifest or lockfile without a traceback or writes.
- The [landed reconciliation use case](../../src/ritebook/features/skill_installation/application/use_cases/reconcile_landed_skills.py)
  validates the selected schema-v3 snapshot and replaces only the lockfile. Its
  writer rechecks the inspected bytes and installed trees before replacement.

| Acceptance checks | Current evidence |
| --- | --- |
| AC1 | [Filesystem transaction tests](../../tests/integration/features/skill_installation/adapters/outbound/test_installation_transaction.py) cover physical ownership identity, long target and custom ownership registry names, ownership directory I/O failures, verified recovery before backup removal, and an unverifiable live tree in a legacy journal. [Source-CLI tests](../../tests/integration/test_sync_workflows.py) exercise rejection of installer-state overlap before staging. [Target adapter tests](../../tests/integration/features/skill_installation/adapters/outbound/test_filesystem_installer.py) cover protection of ancestors of the home or working directory, including equivalent filesystem spellings. Application, process recovery, and installed-wheel workflows cover locking, rollback, and recovery. |
| AC2 | [Sync catalog workflow tests](../../tests/integration/test_sync_catalogs.py), reconciliation tests, and installed-wheel exact/collection selection exercise candidate resolution and activation. |
| AC3 | Filesystem-installer tests check an independent globally sorted digest vector, content, path, executable bits, symlinks, and special files. [Sync workflow tests](../../tests/integration/test_sync_workflows.py) exercise historical digests with unchanged and edited installations. |
| AC4, AC7 | Mixed successful/edited/unmanaged reconciliation, deterministic partial-state rendering, terminal-safe CLI tests, and installed-wheel force and contribution workflows. |
| AC5 | [Sync writer tests](../../tests/integration/features/skill_installation/adapters/outbound/test_filesystem_sync_writer.py) exercise long target and custom lockfile names, CLI guidance after partial progress, visible lockfile bytes, and retained target backups after directory I/O failures. [Source adapter tests](../../tests/integration/features/skill_installation/adapters/outbound/test_source_repository.py) cover reporting snapshot cleanup failures without losing the primary diagnostic. Staging fault and process-interruption tests cover restoration and conservative repair with stale or absent lock state. |
| AC6 | No-transaction application test, held legacy-lock integration fixture, composition-root assertions, and retained direct-install process-lock test. |
| AC8, AC11, AC12 | `test_sync_workflows.py` and installed-wheel `test_sync_lockfile_is_portable_idempotent_and_authoritative` cover relocation, custom lockfiles, missing-lock partial progress/force, and unchanged legacy artifacts. |
| AC9 | [Installation state reader tests](../../tests/integration/features/skill_installation/adapters/outbound/test_json_installation_state.py) and contribution reader tests cover historical undesired state, invalid desired statuses, and malformed issues; the installation reader also rejects nonregular lockfiles without a blocking read. [Sync catalog integration tests](../../tests/integration/test_sync_catalogs.py) reject machine-local source paths and `file:` URLs in global registrations selected for sync and in project source declarations. |
| AC13 | [Sync integration tests](../../tests/integration/test_sync_workflows.py) and [installed-wheel contribution workflows](../../tests/e2e/test_skill_contribution_workflow.py) cover preserved edits, local review without `.ritebook/`, and explicit manifest selection for a dislocated lockfile. |
| AC14 | Committed-header adapter and reconciliation tests cover invalid headers and a mismatch between the committed header and its index entry. |
| AC15–AC18 | [Sync catalog integration tests](../../tests/integration/test_sync_catalogs.py) and the [installed-wheel sync workflow](../../tests/e2e/test_sync_catalog_workflow.py) exercise declaration-only and expanded conflicts, nonportable targets, project scope, and skip-refresh with real Git fixtures. |
| AC19 | [Landed lockfile integration tests](../../tests/integration/features/skill_installation/test_landed_reconciliation.py) cover targeted updates, preserved unrelated state, a manifest mismatch within the same target root, concurrent changes, and failures before and after replacement. |
| AC20 | [Installed-wheel provenance tests](../../tests/e2e/test_installation_provenance_workflow.py) verify that direct install and sync preserve tracked bytes and executable modes despite Git export attributes. |
| AC21 | [Personal sync integration tests](../../tests/integration/test_user_skill_sync.py) cover initialization, scope and path isolation (including hard-link aliases), multi-client installation and updates, and preserved edits. The [installed-wheel test](../../tests/e2e/test_sync_catalog_workflow.py) covers a personal manifest with a declared catalog and sync from different working directories. |
| AC22 | [Source-CLI sync tests](../../tests/integration/test_sync_workflows.py) cover rejection of another manifest's lockfile and reuse of a relocated matching pair. |
