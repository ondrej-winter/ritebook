# ritebook

Ritebook is a Python CLI for validating, installing, synchronizing, and
contributing Agent Skills, and for publishing, registering, and browsing
Git-backed skill indexes. Publishers generate reviewable `ritebook-index.json`
files; consumers install skills from registered indexes.

## Specifications

This README covers setup and common workflows. [Specifications](docs/specs/README.md)
define current contracts and their design rationale.
[Repository instructions](AGENTS.md) govern agent contributions.

## Requirements

- Python 3.13 or newer
- [uv](https://docs.astral.sh/uv/) 0.13.0 or newer for host development and CI
  dependency management and command execution
- GNU Make for the shared local and CI task interface
- Git for index, installation, and contribution workflows
- Docker for the complete verification gate

## Development setup

Install development dependencies:

```bash
make setup
```

Setup checks that `uv.lock` matches `pyproject.toml`; it does not implicitly
update the lockfile.

Install the Git pre-commit hook:

```bash
make install-hooks
```

Run pre-commit across the repository when changing hook configuration or before
opening a PR:

```bash
make pre-commit
```

Pre-commit checks file hygiene, Ruff formatting and linting, ty types, Import
Linter architecture contracts, and tests. It supplements the full quality gate.

The Ruff hooks check without rewriting Python files. Ruff, ty, and pytest run
when Python files, `pyproject.toml`, `uv.lock`, `Makefile`, or
`.pre-commit-config.yaml` change.

For an interactive commit, `make commit` runs pre-commit, sends staged diffs
to Fabrica's model, and prompts you to approve the proposed message. For a
non-interactive commit, review the staged diff and use `git commit -m "<message>"`.

Run the standard local quality gate:

```bash
make quality
```

This checks formatting, Ruff linting, ty types, Import Linter architecture
contracts, and the default non-E2E pytest suite. `make help` lists the leaf targets
and formatting or lint-fix commands.

`make architecture` enforces inward dependencies, private slice boundaries,
shared-kernel and composition-root isolation, and an explicit I/O-library denylist,
including imports under `TYPE_CHECKING`. See [repository instructions](AGENTS.md)
for boundary rules. Dynamic imports and side effects through permitted APIs still
need code review.

Plain pytest deselects Docker E2E tests. The Docker image opts in with
`--run-e2e -m e2e`; direct host opt-in is rejected because it cannot establish the
clean installed-wheel boundary.

For implementation changes, run the complete verification gate before handoff:

```bash
make verify
```

`make verify` runs the standard quality gate, checks lockfile freshness, builds
distributions, and builds and runs Docker E2E. It fails if Docker is unavailable.
`make docker-e2e` runs only the Docker build and test steps.

`Dockerfile.e2e` tests an installed wheel in a clean consumer environment, with
separate locked test tooling and no project source or developer-local state.
Tests run unprivileged against local Git fixtures. CI runs the same Docker gate
in parallel with non-E2E quality checks. The
[Docker E2E specification](docs/specs/docker-e2e-testing-spec.md) defines isolation,
networking, and the limits of this verification.

Build the package distributions without running the other gates:

```bash
make build
```

The source distribution excludes the externally sourced `.agents/` tree.

Audit locked runtime and development dependencies for known vulnerabilities and
adverse package status:

```bash
make deps-audit
```

This target uses uv's preview audit command and requires network access. It does
not update `uv.lock`.

Print the installed Ritebook version:

```bash
uv run ritebook --version
```

## CLI command structure

Ritebook groups operations by resource:

```text
ritebook skills <lint|list|install|init|sync|contribute> ...
ritebook indexes <publish|add|list|update> ...
```

## Publisher skill index generation

Validate skill headers under an explicit skills root:

```bash
uv run ritebook skills lint --root <path>
```

`skills lint` finds visible `SKILL.md` candidates. It reports invalid nested
declarations and symlinked candidates without reading linked headers or
traversing linked subtrees.

A skill must be either `<skill>/SKILL.md` at the catalog root or
`<collection>/<skill>/SKILL.md` one level below an implicit collection. Every
catalog segment must be a canonical kebab-case identifier. A node cannot be both
a root skill and a collection, and a `SKILL.md` directly at the skills root is
invalid. The [Agent Skills specification](https://agentskills.io/specification) is
the canonical baseline for portable skill headers. The minimal accepted header
contains only `name` and `description`; Ritebook also supports the standard
optional `license`, `compatibility`, `metadata`, and `allowed-tools` fields.
Every `metadata` value must be a string; nested metadata is invalid. An empty
catalog is valid. Successful lint runs report `Checked N skill(s)` without writing
an index. The [Skill Linter specification](docs/specs/skill-linter-spec.md) defines
the full header and diagnostic contract.

The Git-tracked `.agents/` tree contains externally sourced skills. Their owning
collections validate them; Ritebook's local, pre-commit, and CI quality gates
exclude the tree, including file-hygiene hooks.

Generate an index from the validated catalog:

```bash
uv run ritebook indexes publish --skills-root <path> --name <published-name>
```

With Git on `PATH`, run `indexes publish` from the root of a public or private
Git working tree. Specify a non-empty `--skills-root` exactly once. Use `.`
for the working-tree root or a relative or absolute path to a descendant. Ritebook
stores it as a portable repository-relative `skills_root`. The required `--name`
must be a stable single-segment kebab-case identifier such as `company-skills`.
It becomes `index.name` in the generated index and the default consumer local alias.

`indexes publish` uses the same validation flow as `skills lint`. It writes only
when every discovered skill is valid, using that pass's immutable snapshot.

Maintainers keep the index current and review and commit it with the related skill
changes. Ritebook only generates the local file; it does not check freshness,
commit, or push. The [publisher specification](docs/specs/publisher-spec.md)
defines generation and output safety; the
[shared catalog contract](docs/specs/shared-catalog-contract-spec.md) defines
schema-v1 fields, paths, and input limits.

## Consumer index registry

Register and refresh Git-backed Ritebook skill indexes, then browse and install
their skills.

Register a Git URL source:

```bash
uv run ritebook indexes add --source git@github.com:company/internal-skills.git
```

Use SSH configuration, a Git credential helper, or another Git-managed
authentication mechanism. Do not embed usernames, passwords, or tokens in a
standard URL: Ritebook rejects URL authority user-info before running Git or
writing local state. scp-like SSH sources such as the example above remain
supported.

Register an existing local Git clone without Ritebook mutating it:

```bash
uv run ritebook indexes add --source ./internal-skills
```

Ritebook records absolute locations for local sources and index caches, so updates
and listings work from another directory. If an older registration contains a
relative filesystem path, restore its known absolute location in `indexes.json`
or set aside the affected entry and register the source again. If a local
repository moves, restore it at the recorded location or register its new path.

Assign a local alias to resolve a published-name collision, or replace an
existing registration with the same alias:

```bash
uv run ritebook indexes add \
  --source git@github.com:company/internal-skills.git \
  --alias platform-skills \
  --force
```

Each index has a publisher-owned name in `ritebook-index.json` and a local alias
in the consumer registry. The alias defaults to the published name. `--alias`
changes only the local namespace used for cache paths, updates, listing, and
skill references; it does not rewrite publisher metadata. If a project does not
declare a source for an alias in `ritebook.toml`, collaborators and CI must
register that source under the same alias before syncing.

Registry schema v2 records whether an alias came from the published name or an
explicit `--alias`. Legacy schema-v1 registries require the force recovery
described below.

Consumers reject a publisher index whose `skills` array is not sorted by path.
If an index is rejected for this reason, regenerate it with `indexes publish`,
commit it at the source, then refresh the registered alias.

Refresh a registered index from its remembered Git source:

```bash
uv run ritebook indexes update platform-skills
```

Force a clean rebuild of Ritebook-owned consumer state when the managed clone or
cached index may be damaged:

```bash
uv run ritebook indexes update platform-skills --force
uv run ritebook indexes update --all --force
```

For Git URL registrations, `--force` fetches through a fresh managed clone and
switches the registry only after the committed root `ritebook-index.json`
validates. For local repository registrations, it re-reads the clean committed
repository without deleting or mutating it. The previous coherent registry/cache
binding remains usable if rebuilding fails. Ritebook removes a superseded managed
clone only after no registry alias references it. This flag repairs consumer
state; it does not generate or publish an upstream index. If a saved clone path
is rejected as unsafe, use this forced rebuild rather than editing the path in
the registry.

The same forced update recovers schema-v1 `indexes.json` registrations from their
saved aliases and source locations. It discovers each source's current branch and
rebuilds validated provenance. Failed registrations remain saved for retry; rerun
`indexes update --all --force` after fixing their sources. The registry becomes
schema v2 once all registrations are rebuilt. Ordinary reads remain unavailable
until recovery completes. Use `--all` to finish a registry with multiple legacy
entries. Legacy cache paths are left untouched.

List registered indexes:

```bash
uv run ritebook indexes list
```

List skills from all cached registered indexes:

```bash
uv run ritebook skills list
```

List skills from one local index alias:

```bash
uv run ritebook skills list --index platform-skills
```

Show available cached skill descriptions:

```bash
uv run ritebook skills list --show-description
```

`skills list` works offline from the local registry and digest-verified cached
indexes. It does not refresh sources or read skill files. Listing a registry
that has never been initialized does not create its directory or lock file.

Non-empty output is grouped by local alias in a deterministic tree:

```text
Indexes
├── data-skills
│   └── query-helper
└── platform-skills
    ├── browser/skill-b
    └── skill-a
```

The tree shows each skill's catalog-relative path. Append it to the local alias
for `skills install`. With `--show-description`, Ritebook appends the cached
description:

```text
Indexes
└── platform-skills
    └── skill-a — Helps with platform workflows.
```

Relative paths identify skills within an index. Skill names may repeat at
different paths, such as `backend/code-review` and `frontend/code-review`;
Ritebook does not fall back from a path to the final skill name.

When no registered cached skills are available, Ritebook prints:

```text
No skills found
```

### Registry storage and overrides

Default registry and cache locations:

```text
~/.config/ritebook/indexes.json
~/.cache/ritebook/registries/<registry-id>/indexes/<local-alias>/<sha256-hex>/ritebook-index.json
~/.cache/ritebook/registries/<registry-id>/git/<source-cache-id>/
```

`<registry-id>` is the canonical registry path's SHA-256 hex, separating caches
even when registries share aliases and a cache root. Local aliases are single,
path-safe kebab-case segments. Each validated index is stored as an immutable
generation under its alias, keyed by the lowercase SHA-256 hex in registry
metadata. The registry file atomically switches to the new generation only after
the complete cache file has been synchronized.

Tests and automation can override these locations:

```bash
uv run ritebook indexes add \
  --source <git-url-or-local-git-repo> \
  --registry-path <path-to-indexes.json> \
  --cache-root <cache-directory>

uv run ritebook indexes update <local-alias> \
  --registry-path <path-to-indexes.json> \
  --cache-root <cache-directory>

uv run ritebook skills list \
  --registry-path <path-to-indexes.json>

uv run ritebook skills list \
  --index <local-alias> \
  --registry-path <path-to-indexes.json>
```

Consumer registration requires published schema version `1` indexes to include
`index.name` metadata. Legacy `ritebook-index.json` files without that metadata
are rejected. The [Index Registry specification](docs/specs/index-registry-spec.md)
defines registration, refresh, cache safety, and recovery.

## Consumer skill installation

Ritebook installs skills from registered Git-backed indexes. Direct `skills
install` is offline against the currently registered commit-and-index binding.
Repository `skills sync` refreshes every referenced local alias before resolving
requirements and aborts without target or installation-state mutation if any
refresh fails.

### Install one skill

Install one fully qualified skill into an explicit target path:

```bash
uv run ritebook skills install platform-skills/code-review \
  --target .claude/skills/code-review
```

For skills published in a first-level collection, use the relative skill path
shown by `skills list` after the local alias:

```bash
uv run ritebook skills install platform-skills/browser/runtime-verification \
  --target .claude/skills/runtime-verification
```

`skills install` resolves that path exactly and never expands a collection.
`platform-skills/runtime-verification` does not select
`platform-skills/browser/runtime-verification`.

Ritebook copies the whole skill directory and creates missing target parent
directories. Without `--force`, direct install preserves an existing target and
exits nonzero. With `--force`, Ritebook transactionally replaces the exact
existing directory even when it is unmanaged or locally edited. It retains the
previous tree for rollback until ownership state commits. Symlinks, regular
files, special files, dangerous paths, unsafe ancestry, and targets that change
after inspection are still rejected.

Before planning target mutations, Ritebook validates the selected committed
`SKILL.md` and requires its name and normalized description to match the
digest-bound index entry.

```bash
uv run ritebook skills install platform-skills/code-review \
  --target .claude/skills/code-review \
  --force
```

Direct `skills install` writes user-level installation state to:

```text
~/.config/ritebook/installations.json
```

Direct installation state uses strict schema version 3 and records ownership,
verified source provenance, and the installed-tree digest. On POSIX, Ritebook
writes `indexes.json` and `installations.json` with mode `0600`. Persisted sources
exclude standard-URL user-info. `indexes list` omits URL user-info, queries, and
fragments from its display. Legacy or unsafe installation state requires
inspection and regeneration.

After an interrupted direct install, the next install under the same lock
attempts recovery. If a live candidate was edited, replaced, or installed by
an older version that recorded insufficient evidence, Ritebook preserves the
live tree and reports the journal and transaction directory. Inspect these
alongside the named previous tree before repairing the installation.

Tests and automation can override the index registry and direct-install state
paths:

```bash
uv run ritebook skills install platform-skills/code-review \
  --target .claude/skills/code-review \
  --registry-path <path-to-indexes.json> \
  --installation-registry-path <path-to-installations.json>
```

### Sync declared skills

Declare repeatable repository installations in `ritebook.toml`:

```toml
[targets]
claude = ".claude/skills"
agents = ".agents/skills"

[[skills]]
name = "platform-skills/code-review"
target = "claude"

[[skills]]
name = "platform-skills/test-driven-development"
target = "agents"

[[skills]]
name = "company-agents/security-review"
target_path = "shared-agent-skills/security-review"
```

Refresh referenced indexes and process the skills declared by the default
`ritebook.toml` in the current working directory:

```bash
uv run ritebook skills sync
```

Declare a catalog in the checkout to sync without a prior `indexes add`:

```toml
[indexes.platform-skills]
source = "git@github.com:company/platform-skills.git"
branch = "stable" # Optional; normal sync otherwise follows the remote default.

[targets]
agents = ".agents/skills"

[[skills]]
name = "platform-skills/code-review"
target = "agents"
```

Declared bindings are scoped to the selected requirements file and do not appear
in the global registry. A conflicting global registration for a declared alias
fails before Git access, even with `--force`. An undeclared alias uses the global
registry. Sync validates declarations and checks the full set of resolved
targets for conflicts before committing any new catalog binding.

Run `uv run ritebook skills sync --skip-index-refresh` to reuse the existing
verified bindings without selecting newer commits. This may retrieve a missing
bound Git object, but does not refresh or advance a catalog. Run normal sync to
establish or repair a declared binding; register or repair a global alias
explicitly when an undeclared binding is missing or damaged.

Use `--file` to read another requirements file, `--force` to replace any
existing safe declared target directory with verified index content, and
`--lockfile` to choose where generated lock state is written. An existing
lockfile must record the selected manifest relative to that lockfile; even
`--force` cannot reuse one recorded for a different manifest. Moving both
files together with their relative layout unchanged still works.

```bash
uv run ritebook skills sync \
  --file path/to/ritebook.toml \
  --force \
  --registry-path <path-to-indexes.json> \
  --lockfile <path-to-ritebook.lock>
```

`target = "nickname"` resolves to `<targets.nickname>/<final-skill-name>`.
`target_path` specifies the exact target path for that skill entry. Each entry
must use exactly one of `target` or `target_path`. Project sync targets are
relative to the requirements-file directory. All sync targets use portable
paths: absolute paths, `~/`, and parent traversal are rejected.
Keep the manifest and lockfile outside every installed skill directory.
Destinations that differ only by case or canonically equivalent Unicode
spellings conflict, including on filesystems that distinguish them.

In `ritebook.toml` only, a one-segment selector may select an implicit
first-level collection. For example, `platform-skills/browser` expands to the
indexed immediate children `browser/<skill>` in deterministic catalog-path order.
A collection requirement must use `target`, so each child is installed below the
target base by its final skill name; it cannot use `target_path`. Expansion never
matches deeper descendants or searches by `skills[].name`. Direct `skills install`
and `skills contribute` commands remain exact-only and never expand collections.

Sync uses the selected schema-v3 `ritebook.lock` as its sole persistent
installation record and creates no `.ritebook/` bookkeeping. Commit the lockfile
when a repository uses `ritebook.toml`. It records owned declarations,
installed-tree digests, provenance, status, and processing issues. Complete
no-change syncs produce byte-identical lock state. Skipped targets produce
`state = "partial"`, diagnostics, and a nonzero exit while independent successful
changes remain installed.

An existing schema-v3 lockfile may use an earlier directory traversal order
for its tree digest. A normal sync verifies an unchanged installation and
writes its canonical digest without reinstalling files. Edited skills keep
their recorded baseline and remain available for contribution.

Locally modified skills are preserved with their recorded baseline. Diagnostics
show how to prepare a local contribution or explicitly replace the skill with
`--force`. If the selected lockfile is missing, sync installs missing targets but
preserves existing directories, even when they match the current index. Review
every current declaration before a force rerun: sync `--force` replaces **all**
selected targets, discarding local edits and unmanaged contents.

### Sync failures and legacy state

Run one mutating installation command at a time for the affected project and
targets. Sync acquires no installation operation lock and provides no concurrent
writer guarantee. Index-registry locking and direct-install recovery remain in
place.

Sync stages complete trees, revalidates each target, and atomically replaces the
lockfile document. It provides no whole-sync rollback or automatic next-run
recovery. A failed or interrupted run may leave completed replacements with an
older or absent lockfile, an absent target during a directory swap, or temporary
sibling staging/previous-tree artifacts. Inspect targets, the lockfile, and
reported retained paths; rerun normally to identify preserved mismatches or
unmanaged targets. After reviewing or backing up valuable content in every
declaration, use `--force` to establish verified baselines. Inspect interrupted-run
artifacts before removing them; later syncs neither replay nor delete them.

Existing `.ritebook/` files are ignored and left untouched. Project sync will not
use the `.ritebook/` directory beside the manifest for a skill target or lockfile,
even with `--force`. Before retiring old state, finish any pending recovery with
the previous Ritebook version or inspect and reconcile it manually. A journal,
transaction data, or sibling backup may be the only copy of prior content. Once
no old operation or recovery is pending, remove only confirmed obsolete generated
ledgers, lock files, and completed
recovery artifacts; preserve unrelated files. Do not delete the whole directory
without inspecting its contents. See the
[installation specification](docs/specs/skill-installation-spec.md) for the full
sync and direct-install contracts.

Removing an entry from `ritebook.toml` makes the next sync remove it from generated
lock state while leaving its directory untouched. Delete or archive an undeclared
skill directory when it is no longer wanted. If declared again later, the path is
unmanaged and requires `--force` to replace.

Older valid schema-v3 state may contain `desired: false` entries. Ritebook parses
those files, but such entries do not establish ownership and disappear from newly
generated state unless the target is declared.

Schema-v1 and schema-v2 lockfiles and installation registries are rejected,
including with `--force`; they lack current ownership or canonical source-branch
provenance. Inspect and back up legacy state and targets, then move the rejected
state file aside before reinstalling. A fresh `skills sync` installs missing
targets and preserves existing directories until reviewed force replacement.
Shared `ritebook.lock` files have no forced private mode; Ritebook rejects
credential-bearing standard source URLs before writing.

Project declarations and schema-v3 lockfiles require portable remote Git URLs.
Use HTTPS or SSH for a catalog shared across machines. Local paths and
`file:` URLs support global browsing and direct install. Sync rejects both.
To migrate, update the source in the manifest or replace its global registration
with `indexes add --source <remote-url> --alias <alias> --force`. If both are
present, use the same locator. If the lockfile already contains a `file:` URL,
back up the lockfile and local skill edits, then set the rejected lockfile aside.
Review the unmanaged targets
reported by normal sync before choosing any force replacement.

### Sync personal skills across projects

```bash
ritebook skills init --user
# Edit ~/.config/ritebook.toml and add the skills you want.
ritebook skills sync --user
```

Init creates a starter file without overwriting an existing one or installing
anything. Its target nicknames map to these personal skill directories:

| Target | Directory |
| --- | --- |
| `claude` | [Claude Code](https://code.claude.com/docs/en/skills#where-skills-live): `~/.claude/skills` |
| `copilot` | [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills) and [VS Code](https://code.visualstudio.com/docs/agents/reference/agent-skills-reference): `~/.copilot/skills` |
| `codex` | [Codex](https://learn.chatgpt.com/docs/build-skills#where-codex-loads-local-skills): `~/.agents/skills` |

Use aliases already registered with `ritebook indexes add` or add
`[indexes.<alias>]` declarations to the manifest. For example, replace the
starter `skills` array with the following to install the same skill for two
clients:

```toml
skills = [
  { name = "platform-skills/code-review", target = "claude" },
  { name = "platform-skills/code-review", target = "copilot" },
]
```

Add custom nicknames under `[targets]` for other clients. Write paths relative
to home, such as `.config/my-agent/skills`, not `~/.config/my-agent/skills`.
Personal paths use the home directory as their root only when the selected
manifest is `~/.config/ritebook.toml`. A project manifest still uses its own
directory, and project sync does not fall back to personal settings.

Run `ritebook skills sync --user` again from any directory to refresh the
selected indexes and update unchanged managed installations. The command keeps a
separate `~/.config/ritebook.lock` and preserves unmanaged directories and local
edits by default. It does not schedule background updates. Do not manage the
same installation directory from multiple manifests.

## Contributing installed skill changes upstream

After editing one or more skills installed from `ritebook.toml`,
prepare one reviewable upstream contribution from their `ritebook.lock`
provenance:

```bash
uv run ritebook skills contribute platform-skills/code-review platform-skills/testing
```

Each reference must be an exact `<local-alias>/<skill-path>` from the lockfile;
collection selectors are not expanded. A group must share one verified source,
branch, and installation baseline. By default, Ritebook reads `ritebook.lock`
from the current working directory and locates project targets relative to the
requirements file. For personal skills, pass `--lockfile ~/.config/ritebook.lock`;
the reference must identify one installed copy. If the manifest cannot be
determined unambiguously, use `--file` to select the manifest recorded in the
lockfile. Reviews use a fresh checkout under
`~/.cache/ritebook/contributions` and preserve earlier checkouts and edits.
Choose a custom contribution root outside installed skill trees, unmanaged
targets reported by sync, source repositories, managed Git state, and earlier
review checkouts.
If catalog validation fails, run `ritebook skills lint --root <path>` on the
retained catalog path printed by the command to see what needs correcting.

```bash
uv run ritebook skills contribute platform-skills/code-review \
  --lockfile <path-to-ritebook.lock> \
  --file <path-to-ritebook.toml> \
  --contribution-root <checkout-root>
```

Ritebook compares the installed tree with its recorded baseline and the verified
skill on the recorded upstream branch. An unchanged skill needs no branch or
commit:

```text
No local changes to publish for platform-skills/code-review
```

When an edited tree exactly matches the verified upstream skill, Ritebook updates
only that entry's lockfile baseline and leaves the installed files untouched.
For changes that still need review, Ritebook starts a fresh checkout from the
locked commit, applies only the selected reviewable edits, and validates the
catalog once to regenerate `ritebook-index.json`. Unchanged descriptions come
from their committed headers even when Git checkout attributes transform them.
It creates a single local
branch and commit that preserves exact file bytes and executable bits. Git
cannot stage an empty directory. Remove it or add a file before contributing.
The recorded branch remains the review target as it advances. Git surfaces
overlapping edits during review.

Git attributes can make `git status` report a change in the prepared checkout
even when the file and its committed blob contain identical bytes. To check a
file from that checkout, compare `git hash-object --no-filters -- path/to/file`
with `git rev-parse HEAD:path/to/file`. Matching object IDs confirm the bytes
are identical. Use `git diff HEAD^ HEAD` to review the prepared commit.

```text
Prepared contribution for platform-skills/code-review
Branch: ritebook/skills-code-review-20260718201534
Commit: 0123456789abcdef0123456789abcdef01234567
Checkout: /path/to/contributions/0123456789abcdef/review-01234567
Review target: stable
Next: cd /path/to/contributions/0123456789abcdef/review-01234567 && git push origin ritebook/skills-code-review-20260718201534
```

Ritebook does not run the suggested command, push a branch, or open a merge
request or pull request. Inspect the checkout and commit before following it. The
[Skill Contribution specification](docs/specs/skill-contribution-spec.md) defines
provenance checks, checkout ownership, and failure behavior.

Contribution publishing accepts only desired schema-v3 lock entries with
`materialized` or `local_changes` status, an installed-tree digest, and a portable
`git_url` source. Schema-v1, schema-v2, issue-only, retained, and hand-written
`local_git_repo` entries fail before any contribution clone or Git operation,
with guidance to re-register by Git URL and regenerate the lockfile.

If a review commit exists but an already-upstream lockfile update fails, Ritebook
exits nonzero and reports the retained checkout and commit. Inspect the reported
lockfile outcome before retrying; failure after replacement may leave the new
lockfile visible without confirmed durability.

## Publishing

The GitHub Actions workflow in `.github/workflows/ci-cd.yaml` runs formatting,
linting, type checking, non-E2E tests, package builds, Docker E2E, patch
releases, and PyPI publishing. Docker E2E runs as a separate mandatory job in
parallel with the main quality-check job, and releases require both jobs to pass.

During initial development, releases stay on the `0.1.x` line and every
accepted push to `master` increments the patch version. The CI/CD workflow uses
Python Semantic Release to:

1. run the quality gate,
2. bump `pyproject.toml` from `0.1.x` to the next patch version,
3. update `uv.lock` to the same package version,
4. commit both version files together in a release commit,
5. atomically push that release commit to `master` with the matching `v0.1.x`
   tag,
6. publish a GitHub release without maintaining a changelog, and
7. publish the built distributions to PyPI in the same workflow run.

The release commit becomes the new `master` head, keeping repository metadata in
sync with Git tags and published packages. Its commit body contains `[skip ci]`,
so the generated push does not start another CI/CD workflow after the parent
commit has passed quality and Docker E2E. The release job also skips commits whose
message starts with `release: bump version to` to guard against release loops.
When the project is ready to move beyond patch-only `0.1.x` releases, the same
Semantic Release tooling can support normal commit-derived SemVer releases.

The default branch requires the stable `Quality checks` and `Docker E2E` status
checks. The repository owner retains an explicit ruleset bypass for the current
solo-maintainer direct-push workflow; other actors and pull requests remain
subject to the required checks. The release job uses a short-lived installation
token from the repository-scoped release GitHub App, which has an explicit
`Master` ruleset bypass. Before generating a release, the job verifies that
`origin/master` still identifies the triggering commit. It then uses a non-force,
atomic push for the generated release commit and tag, so a concurrent update fails
without partially publishing Git refs.

The GitHub App client ID is stored in the repository variable
`RITEBOOK_RELEASE_APP_CLIENT_ID`; its private key is stored as the `pypi`
environment secret `RITEBOOK_RELEASE_APP_PRIVATE_KEY`. The app must remain
installed only on this repository with `Contents: read and write` permission.

Publishing uses PyPI Trusted Publishing through GitHub Actions OIDC. Before the
first release, configure a trusted publisher for this repository in the PyPI
project settings:

- Repository owner: `ondrej-winter`
- Repository name: `ritebook`
- Workflow filename: `ci-cd.yaml`
- Environment name: `pypi`
