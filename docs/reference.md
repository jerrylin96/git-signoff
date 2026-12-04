# Functionality reference

What the shipped scripts do, their flags, exit codes, and environment variables.
All Python files are standard-library Python 3.10+ and shell out to `git` (and
`age` only when optional private Git transcript escrow is configured). Behavior
is pinned by the tests named at the end of each section.

- [`init.py`](#initpy--repository-initializer) — sets a repository up once.
- [`attest.py`](#attestpy--producer) — writes an attestation (called by the
  agent running `/git-signoff`), and archives or recovers snapshots through its
  sibling `escrow.py` when requested.
- [`verify_signoff.py`](#verify_signoffpy--verifier) — checks attestations
  (CI gate, badge, local audit).

The agent-facing workflow that ties them together is
[`skills/git-signoff/SKILL.md`](../skills/git-signoff/SKILL.md); a runnable
end-to-end example is [`walkthrough.md`](walkthrough.md).

---

## `init.py` — repository initializer

```bash
curl -fsSL https://raw.githubusercontent.com/jerrylin96/git-signoff/init-v11/init.py -o /tmp/signoff-init.py
python3 /tmp/signoff-init.py [options]
```

Run inside the repository to set up. Creates a branch, scaffolds the CI
workflow, an interview profile, the ruleset JSON, and a README badge, vendors
the skill folder, and commits — atomically: any failure rolls the repository
back to the state it found.

| Flag | Effect |
|---|---|
| `--profile {domain-science,software-general}` | Interview profile written to `.git-signoff/profile.md`. Default: recommended from the repository's manifests and notebooks, confirmed interactively. |
| `--branch NAME` | Setup branch (default `git-signoff/init`; a timestamp suffix is added if it exists). |
| `--integration-branch NAME` | The branch pull requests merge into. Written to `.git-signoff/config.json` and used for the workflow's push filter, the verify action's `trusted-branches` input, the ruleset's target (`refs/heads/NAME`), the setup branch's base, and `attest.py`'s fallback reference. Default: detected (`origin/HEAD`, else a candidate list), confirmed interactively. An installed GitHub ruleset that targets a different branch is reported with the manual step, never edited. |
| `--interview {optional,required}` | Whether a signoff may skip the interview here. Written to both places that read it: the verify step's `interview` input in the workflow (what the check accepts) and `"interview"` in `.git-signoff/config.json` (what `attest.py commit --skip-interview` does). Default: asked. The value offered, and taken with `--non-interactive`, is what the workflow already installed does, where one that does not mention the input requires the interview; on a first install it is `optional`. What the installed workflow does is read from the `with:` block of its `jerrylin96/git-signoff/verify@` step: `optional` only when that step says `interview: optional` (every such step, if there are several), and never from another step, a script or a comment. A step written in YAML flow style (`with: {interview: optional}`) is not read and counts as not mentioning the input. The installed workflow is read from the integration branch, where the setup branch starts, not from the branch that happens to be checked out. An answer that is neither word stops the run before anything is written. |
| `--skill-target {auto,claude,agents,both}` | Where to vendor the skill: `.claude/skills/git-signoff`, `.agents/skills/git-signoff`, or both. `auto` reads repository markers; a greenfield repo prompts (non-interactive: both). Existing installs are always re-vendored. |
| `--skill-source PATH` | Vendor from a local `skills/git-signoff/` folder instead of cloning the pin tag (offline installs). |
| `--skip-ruleset` | Do not write `.git-signoff/ruleset.json` or try `gh` to create the GitHub ruleset. |
| `--skip-badge` | Do not inject the README badge. |
| `--allow-dirty` | Permit unrelated unstaged/untracked work. Pre-staged changes and any state under managed paths are still refused. |
| `--non-interactive` | No prompts; defaults everywhere. |
| `--open-browser` | Open the GitHub rules settings page when ruleset automation falls back to manual. |
| `--verbose` | On error, print the exception type and traceback. |

Files written (all under the repository root): `.github/workflows/git-signoff.yml`,
`.github/workflows/git-signoff-notes.yml` (notes recovery via the `recover`
composite action, on push to the integration branch),
`.git-signoff/profile.md`, `.git-signoff/config.json` (`{"integration_branch":
NAME, "interview": "optional" | "required"}`), `.git-signoff/ruleset.json` (rendered for that branch; the portable
`verify/ruleset.json` template keeps `~DEFAULT_BRANCH`), `README.md` (badge),
and the skill folder(s) with a `VENDORED-FROM` stamp (source, ref, commit).

The workflow is named `signed off by humans`, and that name is what its badge
says. Through `init-v10` it was `attested by humans`. A re-run over such an
install rewrites the workflow under the new name and renames the alt text of
the badge init wrote, and nothing else in the README: a README that already
has this workflow's badge, or mentions either name, never gets a second one.

Exit status: `0` success, `1` any error (message on stderr; `--verbose` adds
the traceback). Untracked OS metadata (`.DS_Store`, `Thumbs.db`,
`desktop.ini`) does not count as a dirty tree.

Refusals (before any branch is created): not a git repository; staged
changes; dirty tree without `--allow-dirty`; a skill destination that is a
symlink, an ordinary file, git-ignored, holds ignored untracked files, or is
an unrelated non-empty directory; any scaffold path that passes through a
symlink.

Environment: none read by the initializer itself. `gh` is used when present
and authenticated; when it is not, the ruleset falls back to a manual import
URL and says why on stderr.

Tests: `tests/test_init.py`, `tests/test_ruleset.py`.

---

## `attest.py` — producer

Lives in the vendored folder (`.claude/skills/git-signoff/attest.py` or
`.agents/skills/git-signoff/attest.py`) next to `verify_signoff.py` and
`escrow.py`, which it imports by path. Run it from anywhere inside the
repository; it uses `git rev-parse --show-toplevel`.

```
attest.py prepare  [--target BRANCH] [--reference REF] [--json]
                   [--explain | --practice] [--check-snapshot SHA256]
attest.py practice-start [--json]
attest.py targets  [--reference REF] [--limit N] [--all] [--json]
attest.py commit   --email EMAIL --level {cursory,standard,skeptical}
                   [--tradeoff T]... [--risk R]... [--summary TEXT] [--model ID]
                   [--reference REF] [--ack-no-transcript] [--no-sign]
                   [--dry-run] [--no-push] [--escrow-config FILE] [--json]
attest.py escrow-store   TARGET --escrow-config FILE --transcript FILE
attest.py escrow-recover TARGET --escrow-config FILE --identity FILE [--output NEW_FILE]
attest.py marker   [--reference REF]
attest.py --version
```

### `prepare`

**Learning modes** (`--explain` or `--practice`, mutually exclusive): inspect
the current tracked working files against the resolved base, allowing staged
and unstaged work. On the integration branch with nothing unpushed, or with
no usable base in a local-only repository, HEAD is the base for uncommitted
work. `--reference` selects another base. An initial commit is required.
Already-attested tips are allowed. With `--target`, the fetched remote tip
is inspected instead; an explicit earlier reference can select an integration
branch's history. An empty diff is reported, never treated as a failed Git
command or an interview that passed.

Learning creates no preparation record, approval marker, commit, or notes,
and preserves an existing record and the index. Fetching a target still
updates its tracking ref and objects. Untracked files are listed as excluded;
`git add -N -- <path>` is a manual inclusion option. The output warns when
the staged snapshot differs from the tracked working files.

JSON includes `mode`, `state_kind`, `context_head_sha`, the captured `diff`,
`numstat`, `untracked_files`, `staged_differs`, `empty`, and `snapshot_id`.
For local working-tree scope, `reviewed_commit_sha`, `short_sha`, and
`tree_sha` are null; they identify real objects in target scope. Learning
has no `record` or approval `marker` field. Only practice includes
`practice_marker` (null if no session identity/path is available).

Read the captured patch, saving large JSON to an ephemeral scratch file
instead of trusting truncated terminal output. Repeating the inspection with
`--check-snapshot <snapshot_id>` checks scope drift (exit 3 on change); it
does not load or create state. Real prepare rejects that flag (exit 2).
For walkthrough, scoring, and session transition rules, see
[the design](practice-mode.md) and [SKILL.md](../skills/git-signoff/SKILL.md).

The following preparation-record rules describe **real prepare**, without a
learning-mode flag. Its JSON now explicitly says `mode: attest`. Real prepare
first rejects a local practice record for the current session (exit 3), without
replacing an existing preparation record.

**Target mode** (`--target BRANCH`, spelled `feature`, `origin/feature`, or
`refs/heads/feature`): fetches `origin/BRANCH` and reviews its tip. The
working tree is not consulted and need not be clean; the checkout supplies
only `.git-signoff/config.json` and the interview profile. Refused (exit 2)
for the integration branch and for a branch not on `origin`; exit 3 when
the tip is already an attestation. The reference skips the upstream step
below and starts at the integration branch. Output gains `target` and
`target_ref`.

**Over a skip record** (both modes). A tip that is a sound skip record
(status `INTERVIEW_SKIPPED_BY_HUMAN`, accepted by the verifier as an
attestation of its parent) is the one attestation commit `prepare` does not
refuse: nobody was interviewed about the range it covers, so an interview may
still be held. `prepare` warns, naming the record and who wrote it, the
reviewed commit is the skip record itself (it holds the same tree), and
`commit` writes the interview's attestation on top of it. A skip record the
verifier rejects is refused like any other attestation tip.

**HEAD mode** (no `--target`): refuses a dirty tree (exit 3). Resolves HEAD as the reviewed commit and the
reference, in this order: `--reference`; `HEAD@{upstream}` when it is a strict
ancestor of HEAD (after `git push -u origin <feature>` the upstream is the
branch's own remote counterpart and is skipped with a warning); the
integration branch from `.git-signoff/config.json` (`origin/<name>`, then
`<name>`); the branch `origin/HEAD` points at; `main`, `master`,
`origin/main`, `origin/master` — each fallback with a warning. An explicit
reference that already contains HEAD is honored with an empty-range warning.
On the integration branch itself: an upstream that is a strict ancestor of
HEAD is the reviewer's own unpushed range and is attested as such; a diverged
upstream is exit 3 (reconcile first); nothing unpushed is exit 2 (there is no
range here — attest the branch under review). A malformed `config.json` is
exit 2, never a silent fallback, and so is an `"interview"` value other than
`"required"` or `"optional"`. Then the merge-base
and the tree. Writes the preparation record `.git/git-signoff/prepared.json`
(per worktree: reviewed, base and tree SHAs, reference, timestamp, resolved
profile), which is the only state `commit` will attest. Prints:

| Field | Meaning |
|---|---|
| `reviewed_commit_sha`, `base_sha`, `tree_sha`, `reference` | The SHAs the attestation will carry. |
| `integration_branch` | From `.git-signoff/config.json`, else `origin/HEAD`, else null. |
| `diff_command`, `name_status`, `shortstat` | How to read the range and its summary. |
| `profile` | `source` (`env-override`, `repo-local`, `embedded-default`), `path`, `id`, 12-hex `digest` (file-sourced only), `fallback_reason` when a file-sourced profile was malformed. |
| `science_signals` | Categories from the science-detection guard found in the diff. |
| `transcript` | `harness_id`, `conversation_id`, `available`, `path` — informative; the binding snapshot happens in `commit`. |
| `hints` | `changed_files`, `executable_files`, `executable_lines_changed` (excludes docs, tests, lockfiles, binaries), `components` (distinct directories with executable changes; a root file counts as its own), `skeptical_min_probes` (`max(8, 4 + 2 × components)`, the Tier 2 floor SKILL.md applies to expansive ranges), `tier2_triggers` (path/content matches: `security-auth`, `schemas-migrations`, `public-api-contracts`, `scientific-computation`, `executable-blast-radius`). Informative; the agent classifies. |
| `marker` | `GSA-APPROVAL <reviewed-sha> <utc-timestamp>` — the line the agent emits after approval. |
| `record` | Path of the preparation record just written. |
| `warnings` | Also printed to stderr. |

### `practice-start`

Run after inspecting a nonempty learning scope, immediately before the first
practice probe. This explicit step writes
`<git-common-dir>/git-signoff/practice-sessions/<session-key>.json`;
`prepare --practice` and `prepare --explain` remain read-only inspection.
The key hashes the conversation id, or a generic transcript's canonical path.
Linked worktrees share the record. It changes no index, refs, attestation
preparation record, tracked files, commits, or notes.

JSON fields: `guard` (`local-record` or `instruction-only`), `practice_record`,
`created`, `practice_marker`, and `warnings`. Emit the returned marker as a
dedicated assistant message for transcript backup. With no id or path, both
record and marker are null and the helper warns that only instructions can
enforce separation. A missing transcript is otherwise fine.

Creation is exclusive and retries preserve an existing record. A write error
exits 6: stop before the first probe. Presence alone blocks real signoff, even
for empty/partial records. Lookup errors stop signoff with exit 3. There is
no reset/expiry; a fresh conversation uses a new identity. Generic users
without ids must use a different transcript path for each session.

Records are local, not pushed/cloned, and deliberate deletion or identity
changes can bypass the guard. See [the design](practice-mode.md#5-practice-session-separation).

### `targets`

Branches awaiting review: after `git fetch --prune`, every `refs/remotes/origin/*`
not merged into the base (`--reference`, else the integration branch —
neither: exit 2), excluding the base itself and tips whose subject is an
attestation, ordered by most recent committer date, ten by default (`--limit`,
`--all`). Each row: branch, short SHA, date, commits ahead, subject. Where
the repository's config says `"interview": "required"`, a tip that is a skip
record still awaits its interview and is listed. An empty
list prints why (merged / attested / base counts). `--json`: `base`,
`base_source`, `integration_branch`, `candidates`, `total`, `truncated`,
`skipped`.

### `marker`

Prints the recorded `GSA-APPROVAL` line and nothing else. Read-only: with no
preparation record, or one whose reviewed commit is no longer HEAD, it exits 3
with the same message `commit` would give, plus a pointer to `prepare`. It
never re-prepares — that would let a refused commit be retried against the
moved HEAD without an interview of the new range.

### `commit`

Validates arguments (exit 2): `--email` contains `@`; every `--tradeoff`,
`--risk`, `--email`, and `--model` is one line with no carriage return;
`--summary` may span lines but none may match `^Signoff-[A-Za-z0-9-]+:`;
`--model` matches `[A-Za-z0-9._:/-]+`. Reads the preparation record (none →
exit 3: run `prepare` first) and re-verifies it: HEAD is the recorded reviewed
commit and its tree matches (else exit 3, naming both SHAs), the tree is clean
(exit 3), a `--reference` given here resolves to the same commit as the
recorded one (else exit 2), and the interview profile resolves to the recorded
source, id, and digest (else exit 3). The base, reference, and tree in the
trailers come from the record, never re-derived, so the attestation describes
the range the human saw even if the reference moved during the interview.
Then resolves the transcript adapter and reads the bytes **once**; every later
check uses that snapshot.

Then, in order: requires the approval marker in the last 64 KiB of the
snapshot with a SHA equal to HEAD (missing or for an unrelated commit → exit 4;
for an ancestor of HEAD → exit 3, the branch moved after prepare; one retry
after one second covers a slow harness flush); derives the status
(`VERIFIED_BY_HUMAN` with `sha256:<64 hex>` and the byte count, or with
`--ack-no-transcript` and no bytes `VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST`
with `unavailable`/`unavailable`; no bytes without the flag → exit 4); builds
`Signoff-Agent` (`harness=<id>/<CLAUDE_CODE_VERSION|N/A> model=<ANTHROPIC_MODEL
| last "model" in the snapshot | --model | unavailable> reasoning=<CLAUDE_EFFORT|N/A>
interview=<level>/<profile-id>[/sha256:<digest>]`); builds the message and
runs the verifier's structural check on it (a failure here is a bug in the
helper → exit 7).

**`--skip-interview`** writes a skip record instead of an interview
attestation (gsa-core §2.2): the human asked to sign off without the
interview. It replaces `--level`, and `--level`, `--tradeoff` and `--risk`
are refused with it (exit 2), as is a `commit` with neither `--level` nor
`--skip-interview`. Everything else above applies unchanged: the preparation
record, the single snapshot, the approval marker, `--ack-no-transcript`,
signing, notes, target mode, escrow. What differs in the message: the
subject is `[SIGNOFF <sha>]: interview skipped, human accountability
recorded`; `Signoff-Status` is `INTERVIEW_SKIPPED_BY_HUMAN` whether the
digest is `sha256:…` or `unavailable`; there is no `Signoff-Tradeoff` and no
`Signoff-Risk` (`none` would read as a finding); `Signoff-Agent` ends in
`interview=skipped`; `--summary`, when given, is the human's reason. Two
refusals come before the transcript is read, also for `--dry-run`: exit 2
where `.git-signoff/config.json` says `"interview": "required"`, and exit 3
when the prepared tip is itself a skip record (there is nothing to add). The
helper never derives this status: it writes it for this flag and for nothing
else. The self-check runs the verifier as a check that accepts skip records
would (`check_head(..., allow_skipped=True)`). An interview attestation is
still checked the strict way, so a status mix-up in the helper fails the
self-check (exit 7) and leaves nothing behind.

Before loading preparation state, and again after snapshot/retries before
writing, `commit` rejects a local practice record for this session (exit 3,
including dry-run, target mode, and `--ack-no-transcript`). Real prepare and
`marker` also refuse. Transcript contents need not be available or parsable.

As backup, before checking approval and again after a snapshot retry, `commit`
rejects a recognized session-bound practice-start assistant message anywhere
in the final snapshot. Real prepare warns about this condition early. Quotes
in user/tool messages or documentation do not count. Without any session
identity/path, only the skill-level guard remains; see
[HARNESSES.md](../skills/git-signoff/HARNESSES.md). Explanation never starts
practice and can precede a fresh real interview.

`--dry-run` prints the message and stops here (exit 0, nothing written; the
marker is not required because the dry run precedes approval). When
`--escrow-config FILE` is also supplied, `--dry-run` previews the provisional
`Signoff-Transcript-Escrow: refs/heads/gsa-escrow/<32-hex>` locator when
transcript bytes exist and the configuration is usable, and runs offline checks that warn about missing or
invalid escrow configuration, unusable `age` recipient keys, missing `age` on
`PATH`, `--no-push`, or an unavailable transcript without contacting the
remote or failing the preview.

**Target mode** (the record names a target; `--no-push` is exit 2): re-fetches
`origin/<target>` and requires it at the recorded tip (exit 3); builds the
attestation object with `git commit-tree` parented on it (`-S` when signing;
nothing references the object), checks its tree and parent (exit 7), runs
`check_head` on the object (exit 7, nothing published), appends the notes on
the reviewed commit and tree and pushes them (a refusal is a warning naming
the recovery dependency), then pushes the object to `refs/heads/<target>` with
`--force-with-lease=refs/heads/<target>:<reviewed>`. A rejected push is exit 3:
the branch is untouched, the object is unreferenced, and the notes — already
published — stand and are named. No local branch is updated; the
remote-tracking ref is refreshed. Output gains `target` and `branch_pushed`.

**HEAD mode:**

Otherwise: unless `--no-push`, fetches `origin`'s notes into
`refs/notes/signoff-remote` and merges them into `refs/notes/signoff` with
`cat_sort_uniq`, so that the notes written below are appended to what the
remote already has (a remote without notes, or one that cannot be reached,
stops nothing); re-checks HEAD and the clean tree (exit 3), runs
`git commit --allow-empty [-S]` (`-S` when `user.signingkey` is set and
`--no-sign` is absent; a failing commit → exit 6, nothing written), verifies
the new commit's tree and parent (else removes it, exit 7), appends the
message as a note on the reviewed commit and on its tree (failure → notes
restored, commit removed, exit 6), runs `check_head` from the sibling
verifier on HEAD (failure → notes restored, commit removed, exit 7), and
unless `--no-push` fetches and merges `origin`'s notes once more and pushes
`refs/notes/signoff`. A refused push is reported (`notes_pushed: false`,
reason) and the exit is still 0. With `--no-push` no remote is contacted. A
rollback restores the notes as they were after the first merge: what came
from the remote stays, the rejected attestation goes. The
branch is never pushed by the helper. A successful commit removes the preparation
record; a refusal keeps it, and the next `prepare` overwrites it.

**Optional private Git escrow (`--escrow-config FILE`):** when transcript bytes
are available and the configuration can be read and is accepted, `commit`
appends a single-valued repository-relative
`Signoff-Transcript-Escrow: refs/heads/gsa-escrow/<32-hex>` trailer to the
attestation payload and, after the signoff commit succeeds (and unless
`--no-push` is set), encrypts the exact attested snapshot with `age` for the
configured native X25519 recipients and publishes `transcript.age` plus
`manifest.json` (with `sha256:<64-hex>` recipient public-key fingerprints) to a
dedicated SHA-1 archive repository (`--force-with-lease=<ref>:`). Any escrow
failure leaves the signoff commit intact, sets `escrow_stored: false`, and
appends a recovery/retry warning. When no transcript bytes were captured,
escrow is skipped with `escrow_stored: false` and no escrow trailer is written.
The same holds for a configuration that cannot be read or is refused (a
mistyped path, an unusable recipient key, an archive that is the code
repository): the signoff succeeds without a trailer, the warning names the
problem, and `escrow-store` can archive the transcript once it is fixed.
See [`ESCROW.md`](../skills/git-signoff/ESCROW.md).

Output (`--json`: one object; otherwise labeled lines): `attestation_sha`,
`status`, `transcript_digest`, `transcript_bytes`, `transcript_path`,
`marker_found`, `message`, `signed`, `noted_shas`, `notes_pushed`,
`notes_push_reason`, `notes_merged_remote`, `verifier` (the PASS lines),
`warnings`, and (on non-dry-run commits with `--escrow-config`)
`escrow_stored`. On failure in `--json` mode: `{"ok": false, "exit_code": N,
"error": "..."}` on stdout and the message on stderr.

### `escrow-store` and `escrow-recover`

`escrow-store TARGET --escrow-config FILE --transcript FILE` archives an
existing digest-bearing attestation commit (either retrying an interrupted
upload to its `Signoff-Transcript-Escrow` ref or archiving a pre-escrow
attestation under `refs/heads/gsa-escrow/<40-hex-attestation-sha>`). Reads only
the first `Signoff-Transcript-Bytes` bytes of `--transcript`, verifies length
and `Signoff-Transcript-Digest` before encryption, and refuses to overwrite an
existing archive branch.

`escrow-recover TARGET --escrow-config FILE --identity FILE [--output NEW_FILE]`
fetches the archive commit from the repository in `--escrow-config` (`recipients`
may be omitted by readers), validates `manifest.json` against the Git
attestation (`TARGET` may be an attestation commit, a commit or tree-matching
commit carrying one intact escrow note, or a clean two-parent merge exactly one
of whose parents is an attestation commit), decrypts `transcript.age` locally
with `age --decrypt --identity`, verifies exact byte length and SHA-256 against
Git, and optionally writes the verified plaintext to `NEW_FILE` with mode
`0600` (failing if `NEW_FILE` already exists). The output names the attestation
and the reviewed commit the transcript belongs to, and says when it was reached
through a parent of a merge: a merge is not itself what was reviewed, and its
other parent is not covered by that transcript.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. A refused notes push or unconfirmed `commit --escrow-config` upload is reported, not fatal. |
| 2 | Usage or argument error, including unsafe free text; `--reference` that does not resolve; no default reference; missing sibling `verify_signoff.py` or `escrow.py`; `commit` with neither `--level` nor `--skip-interview`, or with `--skip-interview` and any of `--level`, `--tradeoff`, `--risk`; `--skip-interview` on a repository whose config requires the interview; a malformed `.git-signoff/config.json`. |
| 3 | Stale or dirty: no preparation record (`prepare` has not run); HEAD or its tree differs from the record; the interview profile changed since `prepare`; real prepare/commit has unstaged or staged changes; the marker names an ancestor of HEAD; real prepare sees an already-attested tip (a sound skip record excepted); `commit --skip-interview` over a skip record; a local practice record (or an error checking it) prevents real prepare/marker/commit/dry-run; a recognized practice event also prevents commit/dry-run; learning capture or `--check-snapshot` detects drift; target mode: `origin/<target>` moved since `prepare`, or the lease push was rejected (notes already published stand). |
| 4 | Transcript or escrow CLI problem: transcript unavailable without `--ack-no-transcript`; marker not found; marker for an unrelated commit; `escrow-store` or `escrow-recover` configuration, archive Git, manifest, digest, or `age` failure. |
| 5 | `GIT_SIGNOFF_PROFILE_FILE` set but unreadable. A malformed repo-local profile is *not* an error (falls back, reported). |
| 6 | git failure (rev-parse, commit, notes append), or failure to write a local practice-start record. |
| 7 | Self-check failure; anything written has been removed. If a rollback step itself fails, the message says `ROLLBACK INCOMPLETE` and names the step instead of claiming a clean state. |

### Environment

| Variable | Read by | Effect |
|---|---|---|
| `GIT_SIGNOFF_TRANSCRIPT_FILE` | `attest.py`, `verify_signoff.py --audit` | Transcript file; takes precedence over every harness adapter (`generic-file`). |
| `ANTIGRAVITY_CONVERSATION_ID` | `attest.py` | `~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl` |
| `CLAUDE_CODE_SESSION_ID` | `attest.py` | `~/.claude/projects/<slug of repo root>/<id>.jsonl`, falling back to the primary root of a linked worktree via `git rev-parse --git-common-dir`. Also scopes `CLAUDE_CODE_VERSION` and `CLAUDE_EFFORT` into `Signoff-Agent`. |
| `CODEX_SESSION_ID`, `CODEX_HOME` | `attest.py` | Newest `$CODEX_HOME/sessions/**/rollout-*-<id>.jsonl` (default `~/.codex`). |
| `ANTHROPIC_MODEL` | `attest.py` | Model id for `Signoff-Agent`; else the last `"model"` field in the snapshot; else `--model`; else `unavailable`. |
| `GIT_SIGNOFF_PROFILE_FILE` | `attest.py` | Interview profile override; unreadable → exit 5. Otherwise `<root>/.git-signoff/profile.md`, else the embedded default. |
| `GIT_SIGNOFF_VERIFIED_BY` | the agent (SKILL.md) | First choice for the proposed `--email`; then `CLAUDE_CODE_USER_EMAIL`; then `git config user.email` on local harnesses. |

Tests: `scripts/tests/test_attest.py`, `test_attest_adapters.py`,
`test_attest_profile.py`, `test_attest_notes_merge.py`,
`test_escrow.py`, `test_production_vector.py`.

---

## `verify_signoff.py` — verifier

Same file at `skills/git-signoff/verify_signoff.py` (vendored) and behind the
composite action `jerrylin96/git-signoff/verify@verify-v1.8`.

```
verify_signoff.py [--repo PATH] [--mode {head,history}] [--target REV] [--require N] [--base REV] [--scan-refs REF ...]
                  [--interview {required,optional}]
verify_signoff.py --audit [COMMIT] [--export PATH] [--repo PATH]
verify_signoff.py --version
```

| Flag | Effect |
|---|---|
| `--repo PATH` | Repository to verify (default `.`). |
| `--mode head` | PR gate (default): `--target` (default `HEAD`) must be a valid **empty** attestation commit attesting its parent's commit and tree; or be covered by a note on its commit or tree, a *sound* `[SIGNOFF *]` commit in its history or under `--scan-refs` (one parent, empty, parent is the declared reviewed commit; the declared tree anchors only when it is the parent's tree), or (for a 2-parent merge) a clean `merge-tree` each of whose parents is accounted for: already part of `--base`, an ancestor of the other parent (first parent only), attested as a commit, or itself such a merge. A merge parent is attested as a commit when it is an attestation commit, when a note or an attestation commit under `--scan-refs` names it as the reviewed commit, or when nothing but empty commits lies between its attestation commit and it; its reviewed tree alone does not cover it, because a merge depends on its parents' histories. Any other merge (not clean, more than two parents, or one parent already containing the other) is covered only by a note. An attestation commit has exactly one parent. |
| `--mode history` | Badge check: `--target` (a ref) must reach at least `--require` (default 1) valid attestations — attestation commits reachable from the ref that corroborate their trailers (a rebased attestation commit does not), and notes on objects in that history (a reachable commit or the tree of one) whose trailers name that object as the reviewed commit or tree; a note on anything else is reported as skipped, a note that names another object (e.g. copied by `notes.rewriteRef` onto a rebased commit) as invalid — counted once per reviewed commit, a merged note included. |
| `--scan-refs REF ...` | Head mode: also consider sound attestation commits reachable from these refs (patterns expand via `for-each-ref`); a tree match proves the same code state was attested, not that this PR, base, or interview was reviewed. The composite action passes the merged same-repository pull request's head for the target; the verifier trusts no ref it was not given. |
| `--base REV` | Head mode: history that needs no attestation of its own, such as the pull request's target branch or the branch tip before a push. A merge parent that is `REV` or an ancestor of it is accounted for. `REV` is a commit id, `HEAD` or a ref, with `^` and `~` as git reads them. A name under `refs/` means that ref and no other. A short name means a branch (`refs/heads/NAME`, `refs/remotes/NAME`), never a tag of the same name, which git would read first: name a tag in full (`refs/tags/NAME`). A short name that two branches answer to is refused. Without `--base`, or when `REV` does not resolve or already contains the target, no parent is, and both parents of a merge must be attested (the failure line says which of the three it was). A commit does not record which parent was the protected branch, so the caller names it, and should name only history that changes through this check; the composite action reads it from the event (`base: auto` and `trusted-branches`, see `verify/README.md`). |
| `--interview {required,optional}` | Both modes. `required` (default): only an attestation of an interview satisfies the check. `optional`: a skip record (status `INTERVIEW_SKIPPED_BY_HUMAN`) does too, and the report says which was found (`records that the interview was skipped`, `is covered by a skip record`, `(interview skipped)` for a merge parent). Under `required` a skip record is evidence of nothing: the commit that carries it is an ordinary empty commit, and a failure that found only a skip record says so and ends in `this check requires an interview`. Under `optional`, head mode takes the first acceptable evidence in lookup order (the tip, notes, the merge rule, the log), preferring an interview within the notes and within the log; history mode judges interviews first, counts each reviewed commit once, and reports `N with the interview skipped`. A `cat_sort_uniq`-merged note that contains the skip status is read as a skip record only. A skip record is never reported as malformed for being one, and never as an interview (gsa-core §5.2). |
| `--audit [COMMIT]` | Re-hash the local transcript for the attestation covering `COMMIT` (default `HEAD`): its first `Signoff-Transcript-Bytes` bytes must hash to `Signoff-Transcript-Digest`. A file that holds fewer bytes fails, whatever the bytes it holds hash to; one that has grown since the signoff passes. The transcript is resolved from the harness id and conversation id, or from `GIT_SIGNOFF_TRANSCRIPT_FILE`. The attestation is the one head mode reports for `COMMIT` (`verify-v1.8`). An attestation commit is audited as itself, interview or skip record, and fails when it is malformed (not empty, more than one parent, or not attesting its parent and its parent's tree); nothing else is audited in its place. Any other commit is audited through an intact note on it or on its tree, or a sound attestation commit in its history, an interview before a skip record wherever each is found; trailers in its own message are not read, and a `cat_sort_uniq`-merged note cannot be audited. A merge commit that is not a clean 2-parent merge, or that Git cannot compute, is covered only by a note on itself, and the failure gives the reason. A clean merge that nothing covers is audited through a parent only when exactly one parent is an attestation commit (never by parent position, as before `verify-v1.8`), and that parent must be well formed; the report then says the other parent is not covered. Every report names the reviewed commit and the attestation commit or the note the record came from. When it finds nothing, name the attestation commit. |
| `--export PATH` | With `--audit`: write the audited byte snapshot to `PATH`. |
| `--version` | Prints the pin (`verify-v1.8`). |

Before checking, the verifier fetches `origin`'s notes into its own mirror
ref `refs/notes/signoff-verify` and never writes `refs/notes/signoff`, so an
unpushed local attestation survives verification. Then it lists this
repository's `verify-v*` tags and prints
`warning: verifier pin verify-v1.8 is behind verify-vX.Y; see verify/README.md`
on stderr when a newer pin exists (never changes the verdict; stdout carries
only the verdict; silent on network failure).

Exit status: `0` pass, `1` fail (the reason is on stdout; a failed notes
fetch is named so "attested but unreachable" is not mistaken for "never
attested"), `2` for an argument the command line does not know, such as an
`--interview` value other than the two words.

Checking a merge commit needs Git 2.38 or newer (`git merge-tree
--write-tree`). On an older Git the merge check fails with a line that says
so; every other check works there.

| Variable | Effect |
|---|---|
| `GIT_SIGNOFF_TRANSCRIPT_FILE` | `--audit` reads this file instead of the harness path. |
| `GIT_SIGNOFF_NO_UPDATE_CHECK=1` | Skip the stale-pin warning. |
| `GIT_SIGNOFF_PIN_REMOTE` | Repository URL queried for `verify-v*` tags (tests point it at a local bare repo). |
| `CODEX_HOME`, `HOME` | Transcript resolution for `--audit`. |

Composite action inputs (`verify/action.yml`): `mode` (`auto` = `head` on
every event since `verify-v1.5`), `target`, `require`, `scan-refs`, `base`,
`trusted-branches`, and `interview` (passed to `--interview`; default
`required`). They are described in [`verify/README.md`](../verify/README.md).

Tests: `scripts/tests/test_verify_signoff.py`,
`scripts/tests/test_skip_interview.py`,
`scripts/tests/test_verify_action.py`,
`scripts/tests/test_conformance_vectors.py`.

---

## `scripts/recover_notes.py` and `recover/action.yml` — notes recovery

Rebuilds `refs/notes/signoff` from the `[SIGNOFF *]` commits reachable from
each `--ref` (repeatable) plus any `--payload-file` attestations whose objects
no longer exist locally. The composite action `jerrylin96/git-signoff/recover`
runs it in Actions, where pushes are unrestricted (cloud sessions cannot push
notes refs): it fetches the existing notes, resolves the merged pull requests
into the branch that came from this repository (`pull-requests: auto`; the
same eligibility the verifier's `scan-refs: auto` applies; every page of the
pull-request list is read, since `verify-v1.6`; forks are never fetched;
needs `pull-requests: read` on the token), passes `--ref origin/<branch>` plus `--ref refs/remotes/pull/N/head`
for each, and pushes. A run that could not reach every eligible pull request
(a failed or partial lookup, a head that could not be fetched) pushes what it
rebuilt and then fails, naming what it missed; the next push retries. A missing
`gh` CLI in `pull-requests: auto` also marks recovery incomplete; explicitly
choosing `none` is an intentional branch-only scan and needs no CLI. `init.py`
scaffolds it as `.github/workflows/git-signoff-notes.yml`; this repository's
`notes-recovery.yml` uses the same action. Idempotent.

A note is attached only where the commit object backs the trailer's claim.
A commit-sourced payload earns its reviewed-commit anchor when the
attestation commit has exactly one parent, is empty (its tree is the
parent's), and that parent is the declared reviewed commit; it earns its
tree anchor only if the declared tree is the parent's actual tree (else the
note goes on the commit alone, reported as `tree-only-skip`). Anything else
is skipped loudly. Without this, a `[SIGNOFF]` commit on an unrelated tree
whose trailer named some target's tree would mint a tree note and turn that
unattested target green in every verifier. Payload files are trusted as
given: they exist for attestations whose objects are gone and are committed
to this repository. Tests: `scripts/tests/test_recover_notes.py`.
