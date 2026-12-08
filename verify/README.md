# git-signoff — GSA verifier check & badge

A GitHub Actions check that verifies **Git Signoff Attestations** — the
machine-parsable records `/git-signoff` writes after a human passes a Socratic
comprehension interview about a diff — against your repository's history,
plus a README badge that shows the check is green.

Attestations are verified per the
[GSA v1.0 spec](../skills/git-signoff/specs/gsa-core.md) §5.1 lookup order:
git notes (`refs/notes/signoff`) on the commit and its tree, `[SIGNOFF *]`
attestation commits in the log, and the tree-SHA fallback that survives
squash merges.

## Install (60 seconds)

### Option A: Zero-touch 1-line setup (Recommended)

Run inside your repository root:
```bash
curl -fsSL https://raw.githubusercontent.com/jerrylin96/git-signoff/init-v11/init.py -o /tmp/signoff-init.py && python3 /tmp/signoff-init.py
```

This automatically scaffolds the workflow, selects your domain interview profile, configures the README badge, configures GitHub ruleset protection, and creates a setup branch ready for `/git-signoff`.

---

### Option B: Manual Setup

**1.** Add `.github/workflows/git-signoff.yml` to your repository:

```yaml
name: git-signoff

on:
  pull_request:
  push:
    branches: [ main ]

permissions:
  contents: read
  pull-requests: read   # scan-refs: auto asks which merged pull request produced the pushed merge

jobs:
  verify-signoff:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0   # full history — attestations live in it
      - uses: jerrylin96/git-signoff/verify@verify-v1.8
        # with:
        #   interview: required   # reject skip records and require an interview (default: optional)
```

**2.** (Recommended) Enforce signoff before merge with the preconfigured GitHub Ruleset:
Download [`ruleset.json`](ruleset.json) and import it into your repository via **Settings → Rules → Rulesets → Import a ruleset**. The ruleset enforces strict status checks, requiring branches to be up to date with the default branch so the verified attestation state never goes stale.

**3.** Add the badge to your README:

```markdown
[![git-signoff](https://github.com/OWNER/REPO/actions/workflows/git-signoff.yml/badge.svg)](https://github.com/OWNER/REPO/actions/workflows/git-signoff.yml)
```

Done. Pull requests now fail the check until the branch ends in a valid
attestation (run `/git-signoff` before merging), and your default branch badge
reads **git-signoff: passing**.

Pin tags do not move. Backward-compatible fixes ship as new `verify-v1.x`
tags; a breaking change to the action's inputs or pass criteria would ship
as `verify-v2`. Tracking `@main` works but couples your CI to this
repository's development pace.

**Stale-pin warning.** Since `verify-v1.4` the verifier lists this
repository's `verify-v*` tags after fetching notes and prints one line on
stderr (visible in the CI log; stdout stays the verdict) when a newer pin exists:

```text
warning: verifier pin verify-v1.8 is behind verify-v1.9; see verify/README.md
```

It never changes the verdict, is skipped silently when the network is
unavailable, and can be turned off with `GIT_SIGNOFF_NO_UPDATE_CHECK=1`.

> **Current pin: `@verify-v1.8`. If you pinned `@verify-v1.2` through
> `@verify-v1.7`, move to it.** It closes a pull-request gate bypass in the
> merge-commit rule those pins share. They judged only the second parent of a
> merge and trusted the first by position, so merging the default branch into
> a branch nobody reviewed (`git merge main`, or GitHub's *Update branch*,
> both of which record the branch first) passed whenever the default branch's
> tip was attested. Every parent of a merge must now be attested as a commit
> or already part of a trusted base, which the action reads from the event
> (see *Trusted base* below). What that changes for a workflow that moves to
> this pin:
>
> - Nothing, when it runs on `pull_request` and on `push` to the default
>   branch with `fetch-depth: 0`, as the scaffolded workflow does.
> - Pull requests that merge into another branch (`develop`, `release/*`):
>   name that branch in `trusted-branches`, or merges on it fail (`init-v11`
>   scaffolds the input).
> - A merge commit verified where no event says what its branch held before
>   (a tag or a manual run on a commit already on the default branch,
>   `schedule`, a direct `verify_signoff.py` run) passes only when both of its
>   parents are attested or it merged an up-to-date branch, until you name
>   the base (`base` / `--base`).
> - A merge parent that is covered only by its reviewed *tree* (a branch
>   squashed, rebased, or changed and changed back after its interview, then
>   merged into a base that has advanced) no longer passes: run `/git-signoff`
>   on the updated branch.
> - An attestation commit with a second parent is rejected.
>
> `verify-v1.8` also adds the `interview` input (see *Interview policy*
> below). A third status, `INTERVIEW_SKIPPED_BY_HUMAN`, records an explicit
> human decision to skip the interview: it is reported as a skipped interview
> and accepted by default (`interview: optional`), or rejected when a workflow
> sets `interview: required`. Earlier pins reject that status as malformed.
>
> `verify-v1.8` also enforces single-valued `Signoff-Transcript-Escrow`
> locators and exposes clean two-parent merge parent resolution
> (`clean_merge_parents`) for transcript escrow recovery.
> `init-v11` vendors the opt-in private Git transcript escrow pilot
> (`escrow.py` and `ESCROW.md`). Earlier `@verify-v1.7` made recovery report a
> missing `gh` CLI as incomplete when `pull-requests: auto`, and `init-v10`
> vendored the explanation and practice modes. Existing pins never move.
>
> **Migrating from `@verify-v1.5` or earlier:** the `verify-v1.6` changes below
> are included in the current pin. Add
> `permissions: { contents: read, pull-requests: read }` to the workflow if
> it has no `permissions:` block. `verify-v1.6` fixes three fail-closed gaps
> found in review of `verify-v1.5`: history mode let an invalid copy of an
> attestation commit (rebased or cherry-picked, so its parent is not the
> commit it names) hide a valid note or commit for the same reviewed commit
> and report zero attestations; `scan-refs: auto` and the recover action
> listed pull requests by creation date and stopped at 100, so a long-lived
> pull request merged late was never found (both now read every page, most
> recently updated first); and GitHub's restricted
> default token has no `pull-requests` scope, so the lookup silently scanned
> nothing (`init-v9` scaffolds the permissions block). A fourth, found in the
> signoff interview of this very release: history mode counted every note in
> the notes ref, so notes published for a branch that was then abandoned, or
> squash-merged onto an advanced base, made the integration branch's badge
> green over a code state it never carried; a note now counts only when the
> object it hangs on is in the ref's history and its trailers name that object
> (a note `notes.rewriteRef` copied onto a rebased commit names the old one).
> Head-mode verdicts are unchanged; a history badge that was green only on
> such notes turns red. The actions also stopped splicing the branch name
> into the API URL, where `+`, `&` and `#` broke the lookup.
> **If you pinned `@verify-v1` through `@verify-v1.4`, move to `@verify-v1.5`.**
> `verify-v1.5` makes the log lookup judge attestation *commits* by their
> objects, not their trailers (an empty `[SIGNOFF]` commit naming a target's
> tree no longer passes that target; a rebased attestation commit no longer
> counts in history mode), adds `--scan-refs` so a squash or rebase merge
> passes head mode via the merged pull request's head, and makes `auto` mode
> `head` on every event, so an adopter with unattested history starts red
> until the first attestation lands (the failure line names the command).
> `verify-v1.4` moves the verifier into the skill folder
> (`skills/git-signoff/verify_signoff.py`, vendored into every adopter
> repository, so `--audit` runs locally without a download and the producer
> helper `attest.py` self-checks every attestation it writes), renames the
> `--audit` override to `GIT_SIGNOFF_TRANSCRIPT_FILE`, and adds the stale-pin
> warning described below. `verify-v1.3` closed a PR-gate bypass: earlier verifiers accepted an
> attestation whose single-valued trailers appeared twice, so a line break
> smuggled into a trade-off could carry a second `Signoff-Reviewed-Tree-SHA`
> that made a later, unreviewed commit pass as attested. One attestation now
> carries each single-valued trailer exactly once (gsa-core §2.3), notes are
> judged block by block (so re-attesting a commit first without and then with
> a transcript no longer fails the squash-merge check), and the verifier exits
> with a clear message below Python 3.10. Earlier history: `verify-v1`
> predates a fix for a bug that could destroy attestation notes you had
> created but not yet pushed (origin's notes were fetched directly into
> `refs/notes/signoff`); `verify-v1.2` added native 2-parent merge commit
> provenance verification. Because pins never move, earlier pins keep running
> older behavior until you re-pin.

## What it checks

| Event | Mode | Passes when |
|---|---|---|
| every event (default `mode: auto`, since `verify-v1.5`) | `head` | The target commit is (or carries) a valid attestation: an **empty** attestation commit attesting its own parent's commit and tree — the normal shape of a branch ending in `/git-signoff`; a non-empty attestation commit fails, so trailers cannot smuggle unreviewed changes — a note on the commit or its tree, a *sound* attestation commit in its history or under `scan-refs` whose earned anchor matches (see below), or (for a 2-parent merge commit) a clean 3-way merge (`git merge-tree --write-tree HEAD^1 HEAD^2`) each of whose parents is attested as a commit or already part of the trusted base (below). On `push`, the badge therefore means "the current tip of this branch is attested", not "this repository has used the tool". |
| explicit `mode: history` | `history` | The ref's history carries at least `require` (default 1) valid attestations — attestation commits reachable from the ref that corroborate their trailers, and notes hanging on objects in that history (a reachable commit, or the tree of one) that attest that very object, as head mode requires. A note on an object outside the ref's history — a branch attested and then abandoned, a commit rebased away — is reported as skipped; a note whose trailers name another commit and tree — one `notes.rewriteRef` copied onto a rebased commit — is reported as invalid; neither counts (since `verify-v1.6`). |

**Evidence, not trailers (`verify-v1.5`).** An attestation *commit* found by the
log lookup counts only if the commit object corroborates its trailers: exactly
one parent, empty (its tree is the parent's), and that parent is the declared
reviewed commit; its declared tree anchors only when it is the parent's actual
tree. Without this, an empty `[SIGNOFF]` commit on an unrelated tree whose
trailer named some target's tree passed that target. A consequence for
history mode: a rebased attestation commit (parent rewritten) is reported,
not counted — re-run `/git-signoff` after a rebase, as head mode always
required.

**`scan-refs` (`verify-v1.5`).** On `push`, `auto` asks the API for the merged
pull request from *this* repository whose merge commit is the target, fetches
exactly its `refs/pull/N/head`, and lets a sound attestation there anchor the
target by tree. That is what makes a squash or rebase merge pass head mode
even when the interview ran in a cloud session whose notes push was refused.
A match by tree establishes that the same tracked code state was attested,
not that this pull request, base, or interview context was reviewed. Fork
pull requests are never fetched by `auto`; broader evidence is an explicit
`scan-refs` value you choose. Requires the `gh` CLI (present on GitHub
runners) and a workflow token with `pull-requests: read` — the scaffolded
workflow sets it; GitHub's restricted default token (the default for
repositories created since 2023) does not include it — and without either
nothing is scanned, and the log says which: a complete lookup that found no
eligible pull request, or a lookup that failed or stopped early (the API's
error is kept as a workflow warning). The lookup reads
every page of the closed pull requests into the pushed branch, most recently
updated first (since `verify-v1.6`; `verify-v1.5` read one page of 100 by
creation date), so a delayed or re-run workflow finds the pull request too.

**Trusted base (`verify-v1.8`).** A merge commit joins two histories, and
only one of them is the change under review. The commit does not say which: a
pull-request merge records the reviewed branch as its second parent, while
GitHub's *Update branch* and `git merge main` record it as the first. So head
mode trusts no parent for its position. A clean 2-parent merge passes when
each of its parents is accounted for in one of these ways:

- It is already part of the **trusted base**: history that the caller names
  (`--base`) as needing no attestation of its own.
- It is the first parent and an ancestor of the second. The merge then adds
  nothing to its second parent (a pull-request merge of a branch that is up
  to date with its target).
- It is **attested as a commit**: it is an attestation commit; a note, or an
  attestation commit under `scan-refs`, names it as the reviewed commit; or
  nothing but empty commits lies between its attestation commit and it (an
  empty commit pushed to run CI again).
- It is itself a clean merge of parents accounted for in these ways, up to
  100 merges below the target.

The reviewed *tree* alone covers the target itself, which is what lets a
squash or rebase merge pass. It does not cover a merge parent. What a merge
produces depends on its parents' histories, because they decide the merge
base, and a tree records no history: a commit built by hand around an old
reviewed tree and placed on top of a later fix merges cleanly with the branch
and takes the fix out. Such a parent fails with a line that says it is
covered only by its reviewed tree.

With `base: auto` the action reads the base from the event. Only a **trusted
branch** can be one: the default branch, or a branch listed in the
`trusted-branches` input (the branch pull requests merge into, when that is
not the default branch). Any other branch is work in progress, whatever
GitHub's protection settings say about it; trusting its tip would pass an
unreviewed branch as soon as its author merged the default branch into it.

Being trusted describes a branch as a *base*. A pull request *from* one
trusted branch into another (a release from `develop` into `main`) is checked
like any other: what it carries beyond its target must be attested, and a tip
that is covered only by its reviewed tree (a squash merge on `develop`) stops
passing once the pull request is updated from its target. Run `/git-signoff`
on the release branch when that check fails.

| Event | Trusted base |
|---|---|
| `pull_request` into a trusted branch | that branch as GitHub merged it with the head for this event (the first parent of the test merge commit, `GITHUB_SHA`); in a checkout without that commit, the branch as fetched (`refs/remotes/origin/<branch>`) |
| `merge_group` for a trusted branch | that branch as fetched, so every pull request ahead in the queue is judged too (the group's own parent commit would vouch for them unseen); the group's parent commit once the branch already holds the group |
| `push` to a trusted branch | the branch tip before the push |
| a pull request into, a merge group for, or a push to any other branch; a tag push; the push that creates a trusted branch; `workflow_dispatch` on a tag or on any other branch | the default branch as fetched: what the ref holds beyond the default branch must be attested |
| anything else (`schedule`, `workflow_dispatch` on a trusted branch, `pull_request_target`) | none: both parents of a merge must be attested |

A branch "as fetched" is `refs/remotes/origin/<branch>`, and only while
`origin` is this repository: a workflow that checks out a pull request's fork
gets no base from it. The log line `trusted base: … (…)` names the choice and
the reason.

A base that cannot vouch for anything is treated as none, and the failure line
says why. Either it does not resolve in the checkout (use `fetch-depth: 0`;
the step warns about a shallow checkout; a force-push can also leave the old
tip unreachable), or it already contains the target, where verifying a branch
against its own tip would pass any merge. The second is what a tag or a new
branch gets on a commit that is already on the default branch, and `schedule`
and manual runs on a trusted branch get no base at all: no event says what
the branch held before that commit. To verify a merge commit there, set
`base` to a revision you trust, for example `HEAD^1` on a branch that only
receives GitHub pull-request merges. Every verdict is relative to the base at
the time of the run.

### Interview policy

`interview: optional` is the default, and what a workflow that does not
mention the input gets: both an interview attestation and a **skip record**
(status `INTERVIEW_SKIPPED_BY_HUMAN`) satisfy the check. `interview: required`
accepts only an attestation of an interview. `/git-signoff --skip-interview`
writes a skip record when a person asks to sign off without the interview: it
names them, the commit and the tree, and says that nobody was interviewed
([gsa-core §2.2 and §5.2](../skills/git-signoff/specs/gsa-core.md)).

- **Same lookup, different word in the log.** A skip record is found and
  anchored like any attestation (as a commit, by tree, as a merge parent).
  Under `optional` the log says which kind passed: `records that the
  interview was skipped` or `is covered by a skip record` where an interview
  says `is a valid attestation` or `attested via`, and `(interview skipped)`
  where a merge parent's interview says `(attested)`.
- **Under `required` a skip record is evidence of nothing.** The commit that
  carries it is an ordinary empty commit. The failure names what was found,
  `… records that the interview was skipped for <sha>; this check requires an
  interview`, and running `/git-signoff` on the branch records the interview
  on top of the skip record.
- **A skip does not hide an interview.** Where both cover the same commit,
  `required` finds the interview, and history mode counts the commit once,
  as interviewed. History mode counts skip records toward `require` only
  under `optional`, and its first line says how many of each it found. One
  case fails closed: a note that Git merged line by line (`cat_sort_uniq`)
  out of a skip record and an interview cannot say which line belonged to
  which, and is read as a skip record only. The attestation commit that the
  note mirrors still counts. `attest.py` keeps this from happening when an
  interview follows a skip record that was already pushed: it merges the
  remote's notes in before it appends its own (since `v0.6.0`), so the
  interview is a block of its own under the skip record. Two signoffs of
  the same commit written at the same moment from two clones can still be
  merged this way.
- **Only this input decides.** The `"interview"` key that `init.py` writes to
  `.git-signoff/config.json` is read by `attest.py`, which refuses to write a
  skip record where it says `required`. That is early word for the person
  signing off. The check does not read the file, so editing it loosens
  nothing.
- **The workflow file is the policy, and a pull request can edit it.** On
  `pull_request` GitHub runs the workflow as the pull request has it, so a
  pull request that changes `interview: required` to `optional` is checked
  under `optional`. The same is true of every line of every workflow (the
  edit could as well delete the check), and the edit is in the diff a
  reviewer sees. Where the policy has to hold against the people who open
  pull requests, require someone else's review of `.github/workflows/` (a
  `CODEOWNERS` entry together with *Require review from Code Owners*), or,
  where your GitHub plan offers it, require the workflow from an
  organization ruleset, which runs a copy the pull request cannot touch.
  `pull_request_target` also runs the base branch's copy, but it is not a
  drop-in replacement: it checks out the base branch unless told otherwise,
  the action reads no trusted base from that event, and its token is more
  privileged.
- A value other than the two words fails the check (exit 2). An unset
  variable is not read as either.

### Merge queues

Use the queue's **merge commit** method. A merge group is then a 2-parent
merge of the pull request's head onto the queue, and passes when that head is
attested as a commit, like any pull-request merge; every pull request ahead in
the queue is judged in the same run. The **squash** and **rebase** methods
build single commits whose trees combine the pull request with everything
ahead of it in the queue. No interview covered such a tree, so the group
passes only when nothing is ahead of it in the queue, its branch was up to
date, and the note on the reviewed tree has reached the repository.

### Supported Merge Strategies

`verify_signoff.py` supports standard Git / GitHub merge workflows:

- **Standard PR Merge (2-parent merge commit)**: When merging via GitHub's "Create a merge commit" button (or `git merge --no-ff`), `mode: head` verifies that `HEAD^{tree}` cleanly matches `git merge-tree --write-tree HEAD^1 HEAD^2`, that the merged branch `HEAD^2` is attested as a commit (it ends in the attestation commit `/git-signoff` wrote), and that `HEAD^1` is already part of the trusted base (the branch tip before the push). Any manual conflict resolution or unreviewed changes introduced during merge cause verification to fail.
- **Update branch (the base merged into the pull request)**: The merge commit GitHub adds to a pull-request branch passes when the branch tip it was made from is attested as a commit and its other parent is already on the target branch. Signing off and then updating keeps the pull-request check green, and the pull request then lands attested as a merge commit. Landed by squash or rebase it does not: the commit that lands holds the updated tree, which no interview covered, so run `/git-signoff` on the updated branch first (*Squash Merge* and *Rebase Merge* below). Updating a branch that was never attested does not make it pass.
- **Fast-Forward Merge**: Preserves the attestation commit directly at the branch tip, passing `mode: head`.
- **Squash Merge**: In `mode: head`, the squashed tip passes when its tree was attested — via the note on the reviewed **tree** (gsa-core §2.5) or, since `verify-v1.5`, via the merged pull request's head under `scan-refs` — which holds when the base branch has not advanced. If the base has advanced, the squashed tree combines base and branch changes (a new code state), requiring `/git-signoff` to be re-run on the updated branch before merge.
- **Rebase Merge**: GitHub drops intentionally empty commits during rebase-and-merge, so the attestation commit itself does not land; the rebased tip passes `mode: head` only via the reviewed tree (note or `scan-refs`), which holds when the base has not advanced. Rebasing onto an advanced base rewrites the code state, requiring `/git-signoff` to be re-run on the rebased branch before merge.

The two kinds of evidence carry differently. An attestation that names the
*commit* (the attestation commit at the branch tip) survives a clean merge
with the trusted base in either direction. One that only matches the *tree*
(the branch was squashed, rebased or tidied after its interview) covers that
exact tree: the branch passes as it stands, and it lands attested only where
the commit that lands has the same tree, which a merge into a base that has
advanced does not. The ruleset above keeps the two the same by requiring
branches to be up to date.

Override with inputs:

```yaml
      - uses: jerrylin96/git-signoff/verify@verify-v1.8
        with:
          mode: history      # or: head (the default on every event)
          target: main       # commit (head) or ref (history)
          require: '1'       # history mode: minimum valid attestations
          scan-refs: auto    # head mode: auto | none | explicit refs (see above)
          base: auto         # head mode: auto | none | a revision (see Trusted base)
          trusted-branches: develop release/*   # head mode: branches besides the default that only change through this check
          interview: optional   # optional (default): also accept a recorded skip | required (see Interview policy)
```

The verifier is a single stdlib-only Python file
([`skills/git-signoff/verify_signoff.py`](../skills/git-signoff/verify_signoff.py))
— no dependencies beyond git and Python 3.10+. Checking a merge commit needs
Git 2.38 or newer (`git merge-tree --write-tree`); GitHub's hosted runners
have it, stock Ubuntu 22.04 (Git 2.34) does not, and the failure line says so
there. It ships inside the skill
folder, so every repository that vendored `/git-signoff` already has it at
`.claude/skills/git-signoff/verify_signoff.py` (or `.agents/…`) for local
`--mode head` and `--audit` runs; the composite action in this directory runs
that same file. Copy it into any CI system; GitHub Actions is just the
packaged path. Outside the action, pass `--base` yourself wherever the target
can be a merge commit: the pull request's target branch, or the branch tip
before the push. Name only history that changes through this check; a branch
anyone can push to vouches for nothing. Name it by commit id or full ref name
(`refs/remotes/origin/main`) where you can: a short name is read as a branch,
never as a tag of the same name, and is refused when two branches answer to
it.

Running it is non-destructive to your signoff notes: it fetches origin's
notes into an isolated mirror (`refs/notes/signoff-verify`) and never writes
to `refs/notes/signoff` — ensuring any unpushed local attestations remain
intact and verifiable (gsa-core §5.1).

## Auditing & retrieving interview transcripts

Git signoff attestations bind the interview transcript's SHA-256 digest (`Signoff-Transcript-Digest`) into immutable git history and notes. Transcripts remain locally on the reviewer's laptop for privacy and security. Anyone — leads, reviewers, compliance auditors — can verify or audit the transcript at any time using the verifier CLI.

### The 3-Step Verification Loop (Auditor $\leftrightarrow$ Reviewer)

```text
Auditor (Lead / Compliance)                  Reviewer (Employee)
           │                                          │
           │  1. Request transcript snapshot          │
           │  (quotes commit or PR)                   │
           ├─────────────────────────────────────────>│
           │                                          │  2. Export snapshot:
           │                                          │     verify_signoff.py --audit HEAD
           │                                          │       --export transcript.jsonl
           │  3. Send transcript.jsonl                │
           │<─────────────────────────────────────────┤
           │                                          │
           │  4. Verify against git trailers:         │
           │     GIT_SIGNOFF_TRANSCRIPT_FILE=transcript.jsonl
           │     python3 verify_signoff.py --audit HEAD
           │                                          │
           │  Output: ✅ VALID MATCH                   │
```

#### Step 1: Auditor requests transcript
The auditor identifies the attestation on the commit or PR (e.g. `[SIGNOFF 979cb45]`) and asks the reviewer to export the session transcript.

#### Step 2: Reviewer exports transcript
On the machine where the signoff interview occurred, the reviewer runs the verifier CLI with `--audit` and `--export`:
```bash
python3 .claude/skills/git-signoff/verify_signoff.py --audit HEAD --export /tmp/transcript.jsonl
```
The verifier resolves the local transcript for the harness (`claude-code`, `antigravity-cli`, `codex-cli`, etc.), checks that the first $N$ bytes (`Signoff-Transcript-Bytes`) match the `Signoff-Transcript-Digest` trailer, and writes the snapshot to the specified path. A file that holds fewer than $N$ bytes fails; one that has grown since the signoff passes. The report names the attestation that was checked:
```text
✅ VALID MATCH: Transcript SHA-256 matches sha256:1675b6...
  Reviewed commit: 979cb450d23460cfa98eabcada909b22f38c7346
  Attestation: 5bec5ee31eb7955b56072a0c44fe85f08bbd0939
  Harness: claude-code
  Conversation ID: 979cb45-session
  Bytes verified: 8432
  Exported snapshot to: /tmp/transcript.jsonl
```
The reviewer sends `/tmp/transcript.jsonl` to the auditor.

#### Step 3: Auditor verifies snapshot against git trailers
The auditor points `GIT_SIGNOFF_TRANSCRIPT_FILE` at the received file and audits the target commit:
```bash
GIT_SIGNOFF_TRANSCRIPT_FILE=/tmp/transcript.jsonl python3 .claude/skills/git-signoff/verify_signoff.py --audit HEAD
```
The verifier recomputes the SHA-256 digest and confirms it matches the git attestation byte-for-byte.

## What a green badge means — and doesn't

Green means that the check found, for the commit it ran on, a signoff record
that satisfies the workflow's [interview policy](#interview-policy):

- **`interview: optional`, the default.** A record that a named human
  completed the comprehension interview about this code (answered it in their
  own words, acknowledged the trade-offs and risks it named, and declared
  accountability), or a record that a named human declared accountability and
  decided to skip the interview. The check's log and each attestation's
  `Signoff-Status` say which, and `--mode history` reports how many of each a
  branch carries.
- **`interview: required`.** Only a record of a completed comprehension
  interview satisfies the check; skip records are rejected.

Either way the record survives in git, tamper-evident. It is evidence that
the interview was completed, or that the skip was recorded, and of who took
responsibility. It is not proof that this person understands the code, and
it does **not** mean the code is correct.

A pass is a statement about one commit and the evidence found for it. It does
not establish:

- **That a tree was reviewed against the history it now sits on.** An
  attestation does record the base its review started from
  (`Signoff-Base-SHA`), as context for whoever reads it. The check binds
  nothing to that base: a commit is covered by an attestation that names it
  (`Signoff-Reviewed-Commit-SHA`) or that names exactly its tree
  (`Signoff-Reviewed-Tree-SHA`). A commit that restores a tree attested
  earlier therefore passes, even when restoring it undoes work that reached
  the branch since. Binding a tree match to the recorded base would change
  the verification rule and is not in this version.
- **That two separately attested histories were reviewed together.** A clean
  merge of both passes without a review of the combination. Whether they work
  together is a question for your tests.
- **That a file merged the way Git merges by default.** The merge check asks
  Git for its clean merge of the two parents, and Git reads `.gitattributes`
  from the checkout for it: under `merge=union` two conflicting edits merge
  "cleanly" into a file that keeps both. Review changes to `.gitattributes`
  as code.
- **Anything about a repository Git itself misreports.** Outside the action,
  the verifier reads the local repository as Git presents it, replacement
  refs (`git replace`) included. The action's fresh checkout has none.

Two enforcement caveats. First, the check is advisory until you enforce
it on your default branch via branch protection or by importing
[`ruleset.json`](ruleset.json) (**Settings → Rules → Rulesets → Import a
ruleset**) — without that, a red check does not block the merge button.
Second, unsigned trailers are self-attested: they verify that a
structurally valid GSA record binds to this exact code state, not who wrote
it. Where independent identity assurance matters, combine the gate with
signed attestation commits (`git commit -S`, GSA §2.4) and your platform's
signature verification.
