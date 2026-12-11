# Specification: Index Registry

## Status

- State: Active
- Revision: 2.10
- Acceptance basis: Existing registry, cache, and explicit recovery contract;
  maintainer-confirmed checkout-driven sync, refresh policy, and deferred
  binding activation for sync conflict checks.
- Accepted by / on: Ritebook maintainer / 2026-12-08 (checkout-driven sync
  intent) and 2026-12-09 (sync conflict boundary); original contract acceptance
  not recorded.
- Owner: Ritebook maintainers
- Last reviewed: 2026-12-10
- Implementation state: Implemented
- Dependencies: [Shared Catalog Contract](shared-catalog-contract-spec.md)

## Objective and Context

Ritebook's index registry serves users of curated internal Agent Skills from
company-maintained Git repositories. Users can add a Git-backed skill index,
cache its current root `ritebook-index.json` locally, list registered indexes,
and update one or all cached copies from remembered Git sources. The registry
supports `skills list`, `skills install`, and requirements-file
`skills sync` workflows.

### Design rationale

The registry file is the commit record for a validated source and cached index.
Writing durable candidates before replacing that file prevents mixed bindings.
Registry locks serialize read and write snapshots; namespacing caches by the
canonical registry path prevents independent registries from claiming or cleaning
each other's files.

Legacy recovery rebuilds bindings from saved safe source locations, preserving
registrations for retry without treating old cached bytes or paths as authority.

Teams need the same catalog sources and selectors on laptops and in CI, not
fixed skill bytes across runs. A checkout can declare those sources so sync
does not depend on prior per-machine registration. Project-scoped bindings
avoid reserving aliases globally; refusing conflicting global registrations
exposes an unexpected source instead of silently choosing one.

### Current-state evidence

- Ritebook supports publisher-side skill index generation through
  `indexes publish`.
- Publisher indexes are written as root-level `ritebook-index.json` files.
- Publisher schema v1 includes index metadata and skill entries with required
  `name`, `path`, `skill_file`, and non-empty `description`.
- Schema-v1 parsing validates literal catalog paths, one-or-two-segment depth,
  canonical segments, duplicate paths, and mixed nodes before candidate cache or
  registry mutation.
- The registry supports `indexes add`, `indexes list`, `skills list`, and
  `indexes update`. Direct install consumes registered cached indexes. Sync
  uses a separate registry query that stages candidates before activating them
  or reuses the verified bindings without selecting newer commits.
- Project declarations use a managed registry scoped to the canonical
  requirements-file path. Project-only aliases are absent from global listings.
- Registry schema v2 persists source revision, branch, and exact-index digest
  and points to an immutable content-addressed cache generation.
- [Shared Catalog Contract](shared-catalog-contract-spec.md) defines the implemented
  end-to-end provenance binding.
- Internal skill distribution should primarily support Git repositories because
  company skills are expected to live in private Git repositories.
- The project follows hexagonal architecture with vertical feature slices under
  `src/ritebook/features/`.

## Scope

- In scope: Adding and updating Git-backed publisher indexes, maintaining
  coherent registry and content-addressed cache state, listing indexes and cached
  skills offline, alias semantics, Git source safety, and project-scoped source
  selection and snapshot binding for sync.
- Out of scope: Skill installation side effects, non-Git remote indexes, live
  source refresh while listing, search or script-oriented listing formats, trust
  signatures or approvals, policy enforcement, installation lockfiles and target
  conventions, and publisher schema changes.

## Requirements

### R1 — Add index

A user can register a curated skill index from either:

1. A Git repository URL that Ritebook clones into its own local cache.
2. An existing local Git clone's path, which Ritebook reads.

Example CLI shape:

```bash
uv run ritebook indexes add --source git@github.com:company/internal-skills.git
uv run ritebook indexes add --source ./internal-skills
```

Optional local alias:

```bash
uv run ritebook indexes add \
  --source git@github.com:company/internal-skills.git \
  --alias platform-skills
```

- Read and validate the committed root index according to R5 and use the cache
  and registry commit protocol in R6. Apply the Git source rules in R8.
- `indexes add`, including forced replacement, must reject a structurally invalid
  schema-v1 index before committing cache or registry state and direct the user to
  reorganize and republish the source catalog.
- Default the local alias to the published name. An explicit `--alias` chooses
  a different registry namespace without rewriting the index contents or the
  published name.
- Registry schema v2 persists `alias_origin = "published_name"` for the default
  and `alias_origin = "explicit"` for a supplied alias. Updates preserve both
  the origin and local alias.

Use the local alias for registry lookups, cache paths, listings, and qualified
installation references. For aliases without an R10 declaration, collaborators
and CI must register the same source under the same alias. To explicitly replace
a registered alias under R7:

```bash
uv run ritebook indexes add --source <git-source> --alias <alias> --force
```

### R2 — List indexes

A user can list locally registered indexes.

Example CLI shape:

```bash
uv run ritebook indexes list
```

Requirements:

- Ritebook reads the same local registry used by `indexes add` and `indexes update`.
- Output is deterministic and sorted by local alias.
- Empty registries produce concise output: `No indexes registered`.
- Non-empty output includes the local alias, skill count, source type,
  updated timestamp, and remembered source.
- Remembered sources are rendered through a defensive display form that removes
  standard-URL user-info, queries, and fragments rather than risking display of
  embedded credentials.
- Both registry timestamps use canonical UTC text ending in `Z`. Reject
  malformed timestamps at the registry boundary before displaying metadata.

### R3 — List cached skills

A user can browse all cached skills or filter by one local alias without network
access:

```bash
uv run ritebook skills list
uv run ritebook skills list --index platform-skills
uv run ritebook skills list --show-description
uv run ritebook skills list --registry-path /tmp/indexes.json
uv run ritebook skills list --index platform-skills --registry-path /tmp/indexes.json
```

Requirements:

- Read selected entries from the local registry and validate their immutable
  cached index bytes under R5–R6 before displaying metadata.
- Hold the shared registry lock through cache verification so a concurrent
  writer cannot discard a selected generation before it has been read.
- Do not invoke Git, inspect publisher directories, read
  `SKILL.md`, mutate the registry/cache, or repair provenance.
- An absent registry with no lock sidecar returns an empty snapshot without
  creating directories or a lock. Existing snapshots use their registry's
  lock sidecar; one may be initialized for an existing registry without a lock.
- List all indexes in deterministic local-alias order and skills in catalog-path
  order. Duplicate names at distinct paths remain valid.
- Treat `--index` as a local-alias filter. Unknown aliases fail clearly.
- Render non-empty output as a tree rooted at `Indexes`, with local aliases as
  first-level nodes and catalog paths as second-level nodes.
- Show descriptions only with `--show-description`; default output remains paths
  only. `skill_file` is never displayed.
- Preserve ordinary Unicode descriptions and visibly escape control characters at
  the CLI boundary.
- Print `No skills found` when no selected cached index contains a skill.
- Accept `--registry-path` as an explicit test and automation override without
  changing the default user registry location.

Example:

```text
Indexes
├── data-skills
│   └── query-helper
└── platform-skills
    ├── browser/skill-b
    └── skill-a
```

### R4 — Update index

A user can refresh an existing registered index from its remembered Git source.

Example CLI shape:

```bash
uv run ritebook indexes update platform-skills
uv run ritebook indexes update platform-skills --force
uv run ritebook indexes update --all
uv run ritebook indexes update --all --force
```

Requirements:

- Ritebook looks up the registered index by the positional local alias, never the
  publisher-owned name.
- Refresh or re-read the remembered source under R8. `--force` is valid with
  either one local alias or `--all`.
- Select the candidate commit after refreshing or reading the source and apply
  R5 before replacing the locally cached copy.
- The cached bytes, `source_revision`, `index_digest`, and registry metadata form
  one coherent logical state.
- A failure before registry replacement keeps the previous binding intact.
  If the replacement becomes visible but its directory fails to synchronize,
  apply R6's retention and retry rules.
- A forced Git URL update switches `source_cache_path` only after candidate index
  validation, cache synchronization, and registry replacement succeed. R6
  governs same-digest cache repair and cleanup of failed or superseded clones.
- If the published name inside the refreshed `ritebook-index.json` changes,
  Ritebook keeps the local alias and records the refreshed published name.
- `indexes update` requires exactly one target mode: `<local-alias>` or `--all`.
- `indexes update --all` refreshes all registered indexes in deterministic
  local-alias order.
- If one index fails during `--all`, Ritebook continues updating the others,
  reports failed local aliases to stderr, and exits non-zero after the batch.
- `--force` repairs consumer-managed source and cache state only. It does not run
  publisher-side index discovery or regenerate `ritebook-index.json`.
- Explicit force also permits schema-v1 registry recovery. Validate saved aliases,
  source locations, and source types; rebuild selected entries from fresh
  committed content with newly discovered canonical branches. Do not reuse or
  delete paths from legacy entries, or infer provenance for their cached bytes.
- Preserve failed legacy entries verbatim alongside successful rebuilt entries.
  Keep schema v1 until every entry has been rebuilt in that run, then atomically
  write schema v2. Ordinary consumers reject incomplete recovery. Rerun
  `indexes update --all --force` after resolving failures to complete recovery.
- Malformed JSON, unsupported versions, duplicate aliases, invalid aliases, and
  unsafe source locators fail before Git or registry mutation. Force is not a
  general registry salvage mode.

### R5 — Publisher index metadata

Apply the complete [schema-v1 index contract](shared-catalog-contract-spec.md#r4--publisher-index-schema-v1)
when adding, updating, or reading a cached index. On add or update, read the
root `ritebook-index.json` from the selected full Git commit, not the working
tree. Apply strict preflight and semantic validation before mutating the index
cache or registry. Compute the digest over the unmodified bytes and cache them under
[Shared Catalog Contract R6](shared-catalog-contract-spec.md#r6--source-provenance-contract).
On a cached read, verify the recorded digest before decoding or parsing (R6).

### R6 — Local registry and cache

Ritebook maintains a local consumer registry and cached index contents.

Recommended default location:

```text
~/.config/ritebook/indexes.json
~/.cache/ritebook/registries/<registry-id>/indexes/<local-alias>/<sha256-hex>/ritebook-index.json
~/.cache/ritebook/registries/<registry-id>/git/<source-cache-id>/
```

Tests and automation should support path overrides through explicit CLI options
or injected settings so unit tests do not mutate real user state.

Resolve relative local repository and cache-root arguments at registration and
store absolute filesystem locations. A historical registration with a relative
location has no recorded base directory. Reject it before accessing its files
and direct the operator to restore the known absolute paths or set aside the
affected registration and register its source again.

Current registry example (schema v2):

The existing registry `name` field stores the local alias; `published_name`
stores publisher-owned metadata; `alias_origin` records how the alias was chosen.

```json
{
  "schema_version": 2,
  "indexes": [
    {
      "name": "platform-skills",
      "published_name": "company-skills",
      "alias_origin": "explicit",
      "source": "git@github.com:company/internal-skills.git",
      "source_type": "git_url",
      "source_cache_path": "/Users/me/.cache/ritebook/registries/<registry-id>/git/<cache-id>",
      "cached_index_path": "/Users/me/.cache/ritebook/registries/<registry-id>/indexes/platform-skills/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/ritebook-index.json",
      "source_revision": "0123456789abcdef0123456789abcdef01234567",
      "source_branch": "refs/heads/main",
      "index_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "source_schema_version": 1,
      "skill_count": 12,
      "added_at": "2026-07-08T18:20:00Z",
      "updated_at": "2026-07-08T18:20:00Z"
    }
  ]
}
```

For local repository sources:

```json
{
  "name": "platform-skills-local",
  "published_name": "company-skills",
  "alias_origin": "explicit",
  "source": "/absolute/path/to/internal-skills",
  "source_type": "local_git_repo",
  "source_cache_path": null,
  "cached_index_path": "/Users/me/.cache/ritebook/registries/<registry-id>/indexes/platform-skills-local/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/ritebook-index.json",
  "source_revision": "0123456789abcdef0123456789abcdef01234567",
  "source_branch": "refs/heads/main",
  "index_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "source_schema_version": 1,
  "skill_count": 12,
  "added_at": "2026-07-08T18:20:00Z",
  "updated_at": "2026-07-08T18:20:00Z"
}
```

Registry provenance follows the
[Shared Catalog Contract](shared-catalog-contract-spec.md):

- `source_revision` is required and stores the full commit object ID whose root
  index was validated.
- `source_branch` is required and stores the canonical `refs/heads/...` branch
  selected during registration or explicit legacy recovery.
- `index_digest` is required and binds `cached_index_path` to the exact validated
  index bytes.
- Ordinary reads reject schema-v1 registries with guidance to run explicit force
  recovery. Recovery creates new bindings from validated committed content; it
  does not infer provenance for old bytes or silently migrate on first use.
- Schema-v2 entries require `alias_origin`. Recovered legacy aliases are retained
  as explicit aliases, independently of the freshly discovered published name.

#### Registry ownership and locking

- Registry snapshots use a shared POSIX lock; add, update, recovery, and cleanup
  use an exclusive lock. Acquisition is bounded and reports a busy error when
  another operation holds the lock beyond the timeout.
- Use the same canonical registry path for locking, replacement, and cache
  identity. Resolve path aliases and keep the on-disk spelling when the selected
  filesystem treats multiple spellings as the same entry.
- Standalone registry write transactions span reading the registry, preparing
  Git and cache candidates, committing metadata, and cleanup. Sync does not
  commit a candidate until R11 permits activation, which uses the same locking
  and commit protocol. Registry code does not wait for installation or
  contribution-checkout locks.
- Managed clones and index generations live beneath
  `<cache-root>/registries/<registry-id>/`, where `<registry-id>` is the SHA-256
  hex of the canonical registry path. Sharing a cache root does not grant a
  registry ownership of another registry's namespace.
- Verify the expected registry namespace and artifact identity before mutating
  managed state. Index generation writes and cleanup use directory descriptors
  without following symlinks. Use only a standalone managed clone at its
  generated path for Git URL updates or exact-object retrieval. A registered
  absolute cache-root override stays usable when a later update omits that
  override, provided the recorded clone still satisfies those ownership checks.
  Registry locks coordinate Ritebook operations; they do not coordinate
  unrelated processes changing paths or Git metadata during a Git command.
- The registry replacement remains the commit point. Source or cache cleanup
  failures do not reverse a committed binding.

#### Registry/cache commit protocol

- Cached indexes use content-addressed generations. Ordinary writes treat an
  existing digest path as immutable and verify its exact bytes. Explicit
  `indexes update --force` atomically rewrites that path with validated bytes
  even when the digest is unchanged, so local corruption is repaired. Declared
  project aliases have no standalone update command: after R11 permits candidate
  activation, normal sync may perform the same repair using the freshly verified
  bytes for that project binding. This exception does not apply to undeclared
  global aliases or `--skip-index-refresh`. The directory name is the lowercase
  SHA-256 hex from `index_digest`.
- Every cached read receives the registered digest, reads bytes, verifies the
  digest, and only then runs strict JSON and semantic validation.
- `indexes add --force` and `indexes update` preserve the current registry's
  referenced generation while writing and synchronizing its candidate.
- The deterministic registry file is the commit record. Ritebook writes and
  synchronizes a uniquely named same-directory temporary registry file, then
  atomically replaces `indexes.json` so readers see a complete old or new entry.
  Preserve unrelated entries when updating a single alias.
- Synchronize newly created cache and registry directory entries in their
  parents, including the managed clone and its ancestors. After replacing a
  cached index or the registry, synchronize the directory containing that
  file. A later writer confirms the visible registry directory is synchronized
  before cleaning up old generations.
- A directory synchronization failure after registry replacement reports that
  the replacement is visible and its durability is uncertain. Retain the
  generations and clones needed by either binding so the operator can retry.
- Before replacement, the temporary registry file receives POSIX mode `0600` where
  supported so newly written user-owned registry state is private.
- Registry readers reject legacy entries containing standard-URL user-info and
  direct users to remove and regenerate the unsafe registration.
- If candidate cache writing or registry replacement fails, the previous registry
  entry continues to reference its unchanged generation. Ritebook attempts to
  discard the unreferenced candidate without changing the reported commit failure.
- Candidate and abandoned-generation cleanup is best-effort. Atomic registry
  replacement remains authoritative; cleanup failure never rewrites or masks a
  successful registry commit.
- Forced Git URL updates apply the same rule to managed clones: failed candidates
  are best-effort discarded, and a superseded clone is discarded only after a
  successful registry commit and only when no other alias still references it.
- A process interruption may leave an unreferenced generation or adapter-owned
  temporary file. The next add or update for that local alias preserves the
  registry-referenced generation and the current candidate while deterministically
  removing other content-addressed generations and temporary files. Registry
  writes similarly remove abandoned adapter-owned registry temporary files.
  Use the reserved `.<artifact-name>.ritebook-<32-lowercase-hex>.tmp` namespace
  for new temporary files; leave other temporary names untouched.
- Cleanup never deletes legacy cache paths or files outside the expected
  content-addressed alias directory. Such paths remain readable until a successful
  registration or update switches the registry to a generated path.

### R7 — Duplicate behavior

- Refuse a duplicate local alias unless `indexes add --force` explicitly
  replaces the registration. Distinct local aliases may use the same published
  name.
- Scope each skill to its local alias and
  [canonical catalog path](shared-catalog-contract-spec.md#r3--catalog-structure).
  Identical names at distinct paths or in different indexes are valid;
  `skills[].name` is not a fallback selector.

### R8 — Git source behavior

#### Git URL sources

- Ritebook manages its own cached clone.
- `indexes add` clones the repository into Ritebook's cache area.
- `indexes update` refreshes that managed clone from the remote by fetching,
  pulling, or recloning as needed.
- `indexes update --force` clones the remembered source into a fresh uniquely named
  registry-owned path, validates and caches from that clone, then atomically
  switches the registry binding. It does not delete the prior clone while another
  registry alias references the same path.
- Advancing mutable refs in the managed clone does not replace the previous
  registry/cache binding until the candidate commit and index are validated and
  persisted coherently.
- Registration records the canonical remote branch; normal refresh follows
  that saved branch at the remembered source locator, even when the clone's
  `origin` configuration has changed. Reading a bound commit does not require
  checking it out. Rewritten refs do not invalidate an existing binding while its commit
  object remains available.
- If a bound commit is not available in the managed clone, Ritebook may fetch the
  remembered source to recover that exact object. If recovery fails, downstream
  use fails safely rather than substituting a current ref.
- Authentication is delegated to the user's existing Git setup, such as SSH keys,
  credential helpers, or configured Git access.
- Standard URLs containing authority user-info are rejected before Git or
  filesystem mutation. This includes username-only, password/token, and
  percent-encoded forms; scp-like SSH sources remain supported because the
  username is an SSH identity, not embedded URL credentials.
- The CLI redacts credentials from source identifiers, then renders terminal
  control characters as visible, deterministic escapes. Remembered sources
  cannot inject output lines or ANSI formatting.
- Ritebook surfaces a stable, generic Git failure without exposing raw subprocess
  stdout or stderr, which may contain credentials.

#### Local Git repository sources

- Ritebook validates that the path appears to be a Git repository.
- Select the requested repository independently of repository and index paths
  exported by the caller. Inspect local status with Git's optional writes disabled.
- Ritebook does not own or mutate the local repository. Registration requires
  a checked-out branch to record canonical retrieval metadata; refresh reads
  the saved branch without checking it out.
- `indexes add` and `indexes update` reject staged, unstaged, or untracked changes
  and provide guidance to commit or discard them.
- `indexes update --force` does not change that ownership boundary; it re-reads the
  clean committed repository without deleting or modifying it.
- Ritebook reads root `ritebook-index.json` from the selected commit object without
  checking out, resetting, or cleaning the user-owned repository.
- Users are responsible for keeping local repositories up to date.
- Ritebook does not snapshot local repositories. A missing repository or bound
  commit fails safely and requires the user to restore it or explicitly refresh
  the registration from a new clean committed state.

### R9 — CLI and workflow requirements

Registry commands:

```bash
uv run ritebook indexes add --source <git-url-or-local-git-repo> [--alias <local-alias>] [--force]
uv run ritebook indexes update <local-alias> [--force]
uv run ritebook indexes update --all [--force]
uv run ritebook indexes list
```

Supported path overrides for tests and automation:

```bash
uv run ritebook indexes add \
  --source <source> \
  --registry-path <path> \
  --cache-root <path>

uv run ritebook indexes update <local-alias> \
  [--force] \
  --registry-path <path> \
  --cache-root <path>

uv run ritebook indexes update \
  --all \
  [--force] \
  --registry-path <path> \
  --cache-root <path>

uv run ritebook indexes list \
  --registry-path <path>

uv run ritebook skills list \
  [--index <local-alias>] \
  [--show-description] \
  --registry-path <path>
```

Success output should be concise, for example:

```text
Added index platform-skills with 12 skill(s)
Updated index platform-skills with 14 skill(s)
Updated 2 index(es) with 26 total skill(s)
No indexes registered
platform-skills	14 skill(s)	git_url	2026-07-08T18:20:00Z	git@github.com:company/internal-skills.git
```

Error output should be clear and user-facing, for example:

```text
ritebook: error: local alias platform-skills already exists; use --force to replace it
ritebook: error: ritebook-index.json was not found at the repository root
ritebook: error: unsupported index schema_version; expected 1
Failed to update 1 index(es): platform-skills
```

### R10 — Project-declared source selection and isolation

- For repository sync only, accept a source declaration keyed by the same local
  alias as the qualified skill reference. The declaration supplies a portable
  remote Git URL and may specify a branch. Validate declarations before source
  access: require canonical aliases, reject credential-bearing URLs, local
  paths (including `file:` URLs), and executable Git transports, and apply R8
  and the shared trust rules.
  A branch selects a Git branch, not a tag, commit, or arbitrary revision.
- The selected requirements file defines the project scope. Its canonical path
  identifies the project bindings so a different checkout or selected file
  cannot inherit them merely by using the same alias. Equivalent spellings of
  the same path select the same binding scope. Persist generated
  bindings and cached index bytes in Ritebook-managed state outside the checkout.
  Apply R5–R6 to the project binding. Do not write to the user-level registry or
  expose project-only aliases in global `indexes list`.
- Before fetching any referenced catalog, compare each referenced project alias
  with the corresponding entry in the user-level registry selected for the run.
  If the registered source type or stored locator differs from the declared one,
  fail non-interactively with the alias and instructions to resolve the
  registration or project declaration. Do not infer equivalence between
  different locators, change either binding, or let force bypass the conflict.
- A matching global registration does not determine the project's branch or
  replace its project binding. An alias without a project declaration continues
  to resolve through the selected user-level registry; do not reuse a leftover
  project binding for it. Sync neither registers nor fetches unreferenced
  declarations.

### R11 — Refresh or reuse a declared catalog snapshot

- Normal sync may contact a referenced declared source on the first run, with
  no separate approval or manual registration. Use Git-managed authentication
  under R8. Select the declared branch or, if omitted, the remote's current
  default branch. Determine the default during normal refresh, not from stale
  local registry metadata. If the branch cannot be determined or read, fail
  without falling back to another branch or a stale snapshot.
- For normal sync, expose a verified refresh candidate before registering or
  advancing its binding. Read the committed root index, verify it under R5,
  and supply the candidate's exact index bytes or verified cache generation,
  commit, index digest, and canonical branch to installation. Apply this
  boundary to both project and global bindings selected by sync. Candidate
  preparation may fetch objects and prepare immutable cache content without
  changing the selected binding or invalidating its referenced state.
- Activate candidates through the R6 commit protocol only after installation
  confirms the full target set under
  [Skill Installation R2–R3](skill-installation-spec.md#r2--requirements-and-portable-target-identity).
  Without that confirmation, leave existing bindings unchanged and absent ones
  unregistered. Preserve the previous coherent binding on failures before its
  commit point under R6. This sync-specific boundary does not change standalone
  `indexes add` or `indexes update`, or add batch-wide registry rollback.
- On a skip-refresh request, validate and reuse an existing project binding that
  matches the declared source and any explicit branch. Verify the cached index
  under R5–R6. Do not discover the current remote default, refresh branch heads
  for selection, or create or advance a catalog binding. Retrieval of the exact
  bound commit remains permitted under R8; never substitute newer content.
  If the binding is missing, mismatched, or unverifiable, fail with guidance to
  run normal sync. If the bound commit cannot be retrieved, report that failure.

## Constraints and Execution Boundaries

- The registry may mutate only its own state and managed cache. It never writes
  installation state or mutates a user-owned Git repository. Installation paths
  and ownership are governed by [Skill Installation](skill-installation-spec.md).
- Apply [Shared Catalog Contract R7](shared-catalog-contract-spec.md#r7--shared-trust-and-path-rules)
  at input and diagnostic boundaries. Run Git non-interactively; keep Git,
  filesystem, JSON, and user-state path handling in adapters or the composition
  root under [repository policy](../../AGENTS.md#architecture-boundaries).

## Acceptance Checks

| ID | Requirement | Conditions and action | Expected observable result | Verification method |
| --- | --- | --- | --- | --- |
| AC1 | R1 | Add a valid Git URL or clean local Git repository with a root schema-v1 index. | Ritebook validates committed index bytes, records the full commit and digest, writes an immutable cached generation, and commits one coherent registry entry. | Add-index application, Git adapter, cache, registry, and JSON-reader tests. |
| AC2 | R1 | Add an invalid, dirty, unsafe-credential, duplicate-alias, or over-deep source, with and without `--force`. | Invalid sources fail before coherent state changes; duplicate aliases require explicit replacement; published names remain unchanged by local aliases. | Boundary and failure-path tests. |
| AC3 | R2 | List an empty or populated registry. | Output is deterministic by local alias, includes remembered metadata, and prints the documented empty result without source mutation. | List-index application and CLI tests. |
| AC4 | R3 | List all or one cached index, with and without descriptions, while sources are offline. | Verified cached skills render in deterministic tree order; unknown aliases fail; descriptions are opt-in; empty results print `No skills found`; no Git or raw `SKILL.md` reads occur. | List-skills application, cached-reader, and CLI tests. |
| AC5 | R4, R6 | Update one or all indexes, with and without `--force`, and inject failures before and after registry replacement. | Successful updates atomically replace the binding. Force uses fresh managed clones and repairs same-digest cache bytes. Before replacement, failures preserve the previous binding. After replacement, directory synchronization failure reports uncertainty and retains both bindings' generations and clones. Superseded clones remain while another alias references them. `--all` continues and reports failures with a non-zero status. | Update-index application, CLI, cache, Git-adapter, integration, and E2E tests. |
| AC6 | R5 | Add, update, or read publisher schema-v1 metadata. | The complete shared catalog contract is validated, publisher `index.name` is preserved, and local alias selection remains consumer-owned. | Publisher metadata and JSON-reader tests. |
| AC7 | R6 | Write a candidate cache generation and registry replacement, including simulated failures, forced repair, declared-project sync repair, and concurrent readers. | Ordinary writes keep generations immutable. Force update and normal activation of a freshly verified declared-project binding may replace damaged bytes at the same digest path. The synchronized registry is the atomic commit record; failed candidates do not invalidate referenced state. | Filesystem registry, index-cache, and sync catalog integration tests. |
| AC8 | R7 | Register duplicate published names or skill names at distinct aliases or paths. | Distinct local aliases and catalog paths remain valid; only duplicate local aliases require refusal or explicit replacement. | Application and reader duplicate tests. |
| AC9 | R8 | Use Git URL and local repository sources, including dirty, missing, detached, unavailable, or credential-bearing cases. | Ritebook uses committed objects without mutating user repositories, rejects unsafe or unavailable state, and never infers required provenance from mutable refs. | Git-source adapter tests. |
| AC10 | R9 | Invoke the documented registry and skill-list commands with default and overridden paths; try update with a positional alias, `--all`, both, or neither. | Commands use the selected paths. Update accepts exactly one target mode. Success reports the documented counts or empty result, and errors are actionable without exposing credentials or raw input. | CLI parser and adapter tests. |
| AC12 | R4, R6 | Force-update a schema-v1 registry, including partial failure and retry. | Saved aliases and safe sources rebuild into validated schema-v2 bindings; failed registrations remain saved; legacy paths stay untouched; ordinary reads remain strict. | Recovery integration, filesystem boundary, and installed-wheel Docker E2E tests. |
| AC13 | R6 | Hold a registry writer lock, then attempt another snapshot. Use a registry through equivalent paths and compare its cache paths with those of a separate registry sharing the same alias and cache root. | The competing read fails busy after its bounded timeout. Equivalent paths share the registry and cache identity; distinct registries keep separate cache namespaces. | Filesystem registry lock tests and adapter-level cache-path checks. |
| AC14 | R10, R11 | Resolve a declared alias in two checkouts with no global registration. Inspect global listings and the checkout trees, then remove a declaration and try to resolve again. | Each checkout obtains its own verified binding; no global alias or checkout bookkeeping is created. The removed declaration's cached binding is not used as a fallback. | Registry-port and local-Git/filesystem integration checks. |
| AC15 | R10 | Try a conflicting global locator in normal and skip-refresh sync, with and without force. Then try a matching global locator. | A mismatch fails before fetching any catalog or changing either binding and reports the alias and remediation. A match does not override project branch selection or mutate the global registration. | Boundary and local-Git integration checks with recorded Git calls and registry snapshots. |
| AC16 | R10, R11 | In separate runs, supply invalid declarations, include a valid unused declaration, refresh a named or default branch, change the remote default, and make the selected branch unavailable. | Invalid declarations fail before Git; unused sources are not contacted. An explicit branch wins over the default. An omitted branch follows the remote default on each normal refresh. Failure does not switch branches or advance a previous binding. | Declaration validation and local-Git integration checks. |
| AC17 | R11 | Request skip-refresh with an upstream-advanced catalog, with its previously selected Git object absent, and with a missing, mismatched, or damaged binding. | No catalog refresh or branch discovery occurs. Only the exact bound commit may be retrieved; the binding does not advance. Missing or invalid bindings fail with normal-sync guidance; unavailable exact content fails safely. | Recording Git adapter and local-Git integration checks. |
| AC18 | R11 | Prepare sync candidates for a previously unregistered project alias and a registered global alias. Withhold activation after a target conflict, then verify the successful activation path separately. | Both verified candidates are available to installation before activation. A rejected target set leaves the project alias unregistered and the global binding unchanged and usable. A passing target check permits activation through R6. | Registry-port and local-Git/filesystem integration checks with binding and cache snapshots. |

## Assumptions

None. Supported Git sources and the shared provenance binding are requirements.

## Open Questions

None.

## Revision and Handoff Notes

Revision `2.10` applies one canonical registry identity to cache and lock
operations, and records the existing narrow declared-project repair exception.
Verify directory synchronization for the
managed clone, cached generation, and registry, and retention of both bindings
on a post-replacement failure. The installation spec owns the
[requirements-file syntax](skill-installation-spec.md#r2--requirements-and-portable-target-identity)
and [sync CLI behavior](skill-installation-spec.md#r12--checkout-driven-sync-and-refresh-control).
The publisher index and shared provenance contract do not change.

For a registry change, check the affected requirements against the shared catalog
contract and use the focused tests and repository gate below.

**Implementation handoff gate (`AC11`).** Use the commands under
[Commands and validation](#commands-and-validation) to check formatting, lint,
types, import contracts, non-E2E tests, package builds, and Docker E2E.

### Implementation and Verification Evidence

The [registry slice](../../src/ritebook/features/index_registry/) owns the use
cases and Git, registry, cache, and index-reader adapters. The publisher's
schema-v1 output is covered by the [publisher spec](publisher-spec.md).

| Checks | Evidence |
| --- | --- |
| AC1–AC6, AC8–AC9 | [Registry unit tests](../../tests/unit/features/index_registry/) exercise use cases and index parsing. [Registry integration tests](../../tests/integration/features/index_registry/) exercise real Git and filesystem boundaries. Use injected clocks to verify timestamps. |
| AC7, AC13 | [Registry and cache adapter tests](../../tests/integration/features/index_registry/adapters/outbound/) exercise snapshot locking, isolated cache paths, commit failures, and interrupted cleanup. |
| AC3–AC4, AC10 | [CLI adapter tests](../../tests/unit/adapters/inbound/cli/test_adapter.py) and [installed CLI workflows](../../tests/e2e/test_cli_workflows.py). |
| AC2, AC4, AC5, AC7, AC9, AC10 | [Registry workflow tests](../../tests/integration/features/index_registry/test_registry_workflows.py) exercise guidance and binding preservation when a forced add rejects a malformed catalog, unresolvable home directories in sources and path overrides, working-directory and remote configuration changes, preflight before registry creation, failed directory synchronization after replacement, an unreadable generation during a batch, and writer contention during cache verification. |
| AC9 | [Git-source adapter tests](../../tests/integration/features/index_registry/adapters/outbound/test_git_source.py) verify that malformed URL locators and non-standalone managed clones are rejected before dispatching Git. [Registry adapter tests](../../tests/integration/features/index_registry/adapters/outbound/test_filesystem_registry.py) verify locator validation on read and write, including standalone file URLs. |
| AC12 | [Recovery integration tests](../../tests/integration/test_index_registry_recovery.py) and [installed CLI legacy recovery](../../tests/e2e/test_index_registry_recovery_workflow.py). [Registry adapter tests](../../tests/integration/features/index_registry/adapters/outbound/test_filesystem_registry.py) verify that malformed or mislabeled locators fail before recovery. |
| AC14–AC18 | [Sync catalog integration tests](../../tests/integration/test_sync_catalogs.py) and the [installed-wheel sync workflow](../../tests/e2e/test_sync_catalog_workflow.py) exercise project scope, global conflicts, branch selection, exact reuse, and deferred activation. [Registry workflow tests](../../tests/integration/features/index_registry/test_registry_workflows.py) cover catalog staging cleanup failure after activation and preservation of an earlier error. |

#### Commands and validation

Run focused tests through the Makefile, then the complete verification gate:

```bash
PYTEST_ADDOPTS='tests/unit/features/index_registry tests/integration/features/index_registry tests/integration/test_sync_catalogs.py tests/unit/adapters/inbound/cli/test_adapter.py' make test
make verify
```
