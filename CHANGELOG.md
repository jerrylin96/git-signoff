# Changelog

All notable changes to git-signoff. Release tags are `vX.Y.Z`; pin tags for
the composite action (`verify-vX.Y`) and the initializer (`init-vN`) never
move and are listed with the release that introduced them. Dates are the tag
dates on `origin`.

## v0.6.1 — 2026-12-11 (no new pins; `verify-v1.8` and `init-v11` unchanged)

- **Fixed** the release metadata so that Zenodo archives the release.
  `CITATION.cff` has listed two licenses (`MIT` and `Apache-2.0`) since the
  specifications were relicensed, which the citation file format allows.
  Zenodo accepts one value in that field and rejected `v0.6.0` for it, so
  `v0.6.0` has no Zenodo record. The field is `MIT` again, the software's
  license as in `pyproject.toml`; the specifications stay under Apache-2.0
  (`skills/git-signoff/specs/LICENSE`). A test fails if the field holds
  more than one value.
- **Unchanged:** the verifier, the initializer, the specifications and the
  pins. Apart from the version that `attest.py --version` reports, the code
  is that of `v0.6.0`.

## v0.6.0 — 2026-12-05 (`verify-v1.8`, `init-v11`, spec 3.9.0, escrow spec 1.0.2)

- **Security:** closed a pull-request gate bypass in head mode's merge-commit
  rule, present since `verify-v1.2` (issue class: a merge-commit check that
  lets unreviewed changes through). A 2-parent merge passed when its second
  parent was attested; its first parent was trusted by position. Merging the
  protected branch into a branch nobody reviewed (`git merge main`, or GitHub's
  *Update branch*, which the shipped ruleset's up-to-date requirement makes
  routine) records the unreviewed tip first, so the branch passed. No parent
  is trusted for its position now. Every parent of a clean merge must be
  already part of a trusted base that the caller names (`verify_signoff.py
  --base REV`, or the action's new `base` input), an ancestor of the other
  parent (first parent only), attested as a commit, or itself such a merge.
  Evidence that only matches a parent's *tree* does not count for a merge
  parent: a merge depends on its parents' histories, and a commit built by
  hand around a reviewed tree has whatever history its author gave it. The
  exception is a parent with nothing but empty commits between its
  attestation commit and it. An attestation commit with more than one parent
  is rejected. Pins `verify-v1.2` through `verify-v1.7` keep the old
  rule; move to `verify-v1.8`.
- **Added** the action inputs `base` and `trusted-branches`. `base: auto`
  (default) reads the trusted base from the event: the target branch as
  GitHub merged the pull request (`pull_request`), the branch a merge group
  is queued for (`merge_group`; the group's own parent commit would vouch for
  an unattested pull request ahead of it), the branch tip before the push
  (`push`). Only the default branch and the branches listed in
  `trusted-branches` are used that way, whatever protection GitHub reports
  for a branch; a pull request into, or a push or manual run on, any other
  ref is judged against the default branch. The step logs its choice and
  warns about a shallow checkout. `--base` and `base` read a short name as a
  branch, never as a tag of the same name (which git reads first), take a
  name under `refs/` for that ref only, and refuse a name two branches
  answer to. `init-v11` scaffolds `trusted-branches` with the integration
  branch, and quotes the branch name wherever a workflow names it (a plain
  YAML scalar such as `1.10` or `True` is not that branch).
- **Behavior changes** in head mode for adopters who move to `verify-v1.8`.
  A workflow on `pull_request` and on `push` to the default branch needs no
  change. Pull requests into another branch need that branch in
  `trusted-branches`. A merge commit verified where no event says what its
  branch held before (a tag or a manual run on a commit already on the
  default branch, `schedule`, a direct `verify_signoff.py` run, a force-push
  whose old tip is gone) passes only when both of its parents are attested
  or it merged an up-to-date branch, until `base` / `--base` is given. A
  branch covered only by its reviewed tree (squashed or rebased after its
  interview) still passes as it stands, but not as the parent of a merge
  into a base that has advanced: run `/git-signoff` on the updated branch.
- **Changed** the head-mode report for nested merges: a commit reached along
  several paths is written out once, and merges nested more than 100 deep
  fail with a line that says so.
- **Added** signing off without the interview, as a recorded decision.
  `/git-signoff --skip-interview` (or the same request in the person's own
  words, at any point) writes a **skip record**: the usual empty commit and
  notes with the new status `INTERVIEW_SKIPPED_BY_HUMAN`, the subject
  `interview skipped, human accountability recorded`, no `Signoff-Tradeoff` or
  `Signoff-Risk`, `interview=skipped` in `Signoff-Agent`, and the person's
  reason, when they gave one, as the paragraph. It records who took
  responsibility for which commit and that nobody was interviewed; it claims
  nothing about understanding. The pieces:
  - `gsa-core.md` 3.9.0 defines the status (§2.1–§2.3, §4.1) and the rule for
    verifiers (new §5.2): a skip record is a valid payload, is reported as a
    skipped interview and never as an interview, satisfies a check by default
    (`optional`), and is rejected where the verifier is configured to require
    an interview (`required`). `Signoff-Spec-Version` stays `1.0`.
  - `attest.py commit --skip-interview` writes the record. It replaces
    `--level` and refuses `--level`, `--tradeoff` and `--risk` (exit 2). The
    preparation record, the approval marker and `--ack-no-transcript` apply
    as for any commit. It is refused (exit 2) where `.git-signoff/config.json`
    says `"interview": "required"`, and (exit 3) on top of another skip
    record. The helper never derives the status, and its self-check checks a
    skip record as a skip record and an interview strictly as an interview.
  - `verify_signoff.py --interview {required,optional}`, default `optional`,
    and the action input `interview` with the same default. Under `optional` a
    skip record passes and the report says `records that the interview was
    skipped`; under `required` a skip record is evidence of nothing and the
    failure says what was found. History mode counts a reviewed commit once, as
    interviewed when it has both, and reports skip records separately.
    `--audit` names the status.
  - `init.py --interview {optional,required}` asks, and writes the answer to
    the workflow and to the config. A first install defaults to `optional`;
    running it over an existing install keeps what that workflow does (`optional`
    when the verify step omits `interview` or sets `interview: optional`,
    `required` when it sets `interview: required` or cannot be parsed cleanly).
    What the workflow does is read strictly from the `with:` block of its
    `jerrylin96/git-signoff/verify@` step, each one if it has several; the
    same words in another step, a script or a comment are not read. The
    installed workflow is read from the integration branch, where the setup
    branch starts, whatever branch is checked out.
  - An interview can follow a skip: `attest.py prepare` accepts a tip that is
    a sound skip record, with a warning, and the attestation is written on
    top of it. `attest.py targets` lists such a branch where the config
    requires the interview.
  - `attest.py commit` merges the remote's notes into the local ones before
    it appends its own, where it used to do so only before the push
    (`gsa-core.md` §2.5 item 2, a producer SHOULD). An interview recorded
    from a clone that had not fetched the author's notes was a second note on
    the tree the author's skip record already had one on, and the merge at
    the push sorted the lines of the two together. A squash merge of that
    branch then failed a check that requires the interview with `covered only
    by a skip record (note on tree (cat_sort_uniq-merged))`, and `--audit`
    found no attestation for it. The interview is now a block of its own
    under the skip record, in HEAD mode and in target mode. With `--no-push`
    and in a dry run no remote is contacted; a remote that cannot be reached
    stops nothing; a rollback keeps what was merged in from the remote. Two
    signoffs of one commit written at the same moment from two clones can
    still be merged line by line.
  - `SKILL.md` Section 4 has the procedure and the rule that the agent never
    raises, suggests or infers a skip.
  - Four conformance vectors (17 in total): two skip records written by the
    reference producer, a `cat_sort_uniq`-merged note that holds a skip record
    and an interview, and a skip record without its transcript outcome. The
    in-toto mapping draft (0.1.2) omits `tradeoffs` and `risks` for a skip
    record.
- **Behavior notes** for the skip record. Pins before `verify-v1.8` reject the
  new status as malformed, which fails closed; a branch that ends in a skip
  record needs `verify-v1.8` (default `interview: optional`), or an interview
  on top when `interview: required` is configured. The policy is a line in the
  workflow file, which a pull request can edit like any other line of it;
  `verify/README.md` ("Interview policy") says how to protect it.
- **Renamed** the badge and the workflow from "attested by humans" to
  "git-signoff". The badge is GitHub's rendering of the workflow's `name:`,
  and one name serves both `interview` settings (`optional` and `required`)
  without promising an interview when a skip record was accepted. `init-v11`
  writes the new name. A re-run over an earlier install renames the workflow
  and the alt text of the badge init wrote, and nothing else in the README. A
  workflow installed by hand keeps its name until its `name:` line is edited.
  The required check is the job, `verify-signoff`, and does not change;
  anything of yours that refers to the workflow by name, such as a
  `workflow_run` trigger, needs the new name.
- **Changed** the verify action's last step to read `require` from the
  environment, like its other inputs, instead of from the script text.
- **Fixed** the failure line for a merge commit where Git cannot compute the
  merge at all. Git before 2.38 has no `merge-tree --write-tree` (stock Ubuntu
  22.04 ships 2.34), and the verifier reported "failed clean 3-way merge
  calculation" there, which reads as a conflict. It now says that the commit
  could not be checked, quotes Git's error, and names the requirement. The
  verdict is unchanged: fail.
- **Documented** what a pass does not establish (`gsa-core.md` §5.3,
  informative, and `verify/README.md`): an attestation records its base
  (`Signoff-Base-SHA`) as context for a reader, but a commit is covered
  through `Signoff-Reviewed-Commit-SHA` or an exact
  `Signoff-Reviewed-Tree-SHA`, and a tree match is not bound to that base, so
  a commit that restores an earlier attested tree passes; a clean merge of
  two attested histories passes without a review of the combination; Git
  reads `.gitattributes` from the checkout when it computes a merge. Also new
  there: which merge-queue method the check supports (merge commits), and the
  minimum Git version.
- **Changed** what the site and `verify/README.md` say a green badge means.
  It is evidence of a signoff record under the workflow's interview policy:
  by default (`interview: optional`) a completed comprehension interview or a
  recorded skip, or under `interview: required` a completed interview only,
  with a named human's declared accountability either way. They no longer say
  that a green badge means a named human understands the code.
- **Changed** `verify_signoff.clean_merge_pr_parent` to `clean_merge_parents`,
  which returns both parents of a clean merge and ranks neither. Escrow
  recovery no longer picks a merge parent by position (it could hand back
  another pull request's transcript): it follows a parent only when exactly one
  is an attestation commit, and `escrow-recover` now prints the attestation and
  reviewed commit the transcript belongs to. `--audit` follows the same rule
  (it took the second parent before) and its report says that the other
  parent is not covered.
- **Fixed** `--audit` reporting a match for a transcript shorter than the
  attestation's `Signoff-Transcript-Bytes`, when the digest in the trailers
  was that of the shorter file. It now reads up to that many bytes and fails
  when the file holds fewer, before anything is hashed or exported. A file
  that has grown since the signoff still passes.
- **Changed** which attestation `--audit` checks, to the one the gate reports
  for the same commit. An attestation commit is audited as itself and fails
  when it is malformed (not empty, more than one parent, not attesting its
  parent and its parent's tree); it used to fall through to notes and to
  older attestations of the tree it sat on. Trailers in the message of any
  other commit are no longer read. For such a commit an interview is audited
  before a skip record wherever each is found (the commit's note, the tree's
  note, the history), where the first record met used to win. A merge that is
  not clean, or that Git cannot compute, is covered only by a note on itself,
  and the failure gives the reason. An attestation of the commit's own tree
  in its history is audited before a merge parent's, and a malformed
  attestation parent fails. Every report names the reviewed commit and the
  attestation commit or note the record came from.
- **Added** an opt-in private Git transcript escrow pilot (`escrow.py` and
  `ESCROW.md`): `attest.py commit --escrow-config FILE` encrypts the attested
  transcript snapshot locally with `age` for native X25519 recipients and
  publishes `transcript.age` plus `manifest.json` (`sha256:<64-hex>` recipient
  public-key fingerprints) to a dedicated SHA-1 archive repository under a
  repository-relative `Signoff-Transcript-Escrow: refs/heads/gsa-escrow/<32-hex>`
  locator. Ordinary signoff and CI remain independent of escrow availability.
  The locator is written only for a configuration that can be read and is
  accepted. With a mistyped path, an unusable recipient key or an archive
  that is the code repository, the signoff succeeds without one and
  `escrow-store` can archive the transcript later.
- **Added** `attest.py escrow-store` and `attest.py escrow-recover` for
  post-commit retries, legacy digest-bearing attestations, and local decryption
  with byte-length and SHA-256 verification (including recovery across intact
  escrow notes and clean two-parent merges with one attestation-commit parent).
- **Added** offline `--dry-run` escrow checks warning about missing or invalid
  configuration, unusable recipient keys, missing `age` on `PATH`, `--no-push`,
  or an unavailable transcript without contacting remote servers.
- **Hardened** archive Git isolation across registered worktrees, effective push
  URLs (including multiple `pushurl` values and `pushInsteadOf` rewrites),
  global `init.defaultObjectFormat = sha256`, and `push.gpgSign` (preserving
  explicit signing requirements when supported and reporting incompatibilities
  clearly). The archive is refused when its address is the code repository's
  under another spelling: letter case, a `.git` suffix, doubled or dotted path
  segments, a trailing dot on the host, or SSH and HTTPS on different ports.
  The worktree check also runs on Git older than 2.36, which has no
  `git worktree list -z`.
- **Updated** `verify_signoff.py` to enforce single-valued
  `Signoff-Transcript-Escrow` trailers and `gsa-escrow.md` §3.2–§3.3 to match
  the pilot's manifest fingerprint encoding and repository-relative locators.
- **Changed** how the project is cited. The README and the site each show two
  citations, as BibTeX and as one plain-text line: the paper
  ([arXiv:2612.13894](https://arxiv.org/abs/2612.13894)) and the software.
  `CITATION.cff` names the paper as `preferred-citation`, so GitHub's "Cite
  this repository" button gives the paper; its top-level fields still
  describe the software. The software citation carries the Zenodo concept
  DOI and no version number, so a release edits it only when the release
  year changes (a test fails until the year is updated).
- **Delivery:** new immutable `init-v11` and `verify-v1.8` pins, published on
  merge, and the first project release since `v0.5.0`. The project, helper
  and citation versions move to `0.6.0` together (`pyproject.toml`,
  `attest.py --version`, `CITATION.cff`). The two pin updates below shipped
  as pins without a release of their own and are part of this one.

## Previous pin update (`verify-v1.6` → `verify-v1.7`, `init-v9` → `init-v10`, spec 3.8.1)

- **Added** `/git-signoff --explain`: a guided, read-only walkthrough with
  source-grounded rationale, Q&A, and explicit coverage. It can precede a
  fresh real interview in the same conversation on request.
- **Added** `/git-signoff --practice`: rehearsal with the existing profiles,
  tier rules, hints/reveals, and an advisory readiness scorecard. Real
  interviews retain explanation followed by independent re-probing.
- **Added** learning inspection to `attest.py prepare`: captured working-tree
  or remote-target diffs, explicit staged/untracked scope, dirty-main and
  local-only base fallback, and stateless snapshot drift checks. It preserves
  the index and any existing real preparation record.
- **Added** practice-session separation with an explicit `practice-start`
  local record, shared across linked worktrees. Real prepare, marker, and
  commit/dry-run refuse recorded sessions even without readable transcripts.
  Structured assistant events provide backup detection; documentation/tool
  examples do not count, and snapshot retries are checked. Only sessions
  without any identity/path lack a local guard. Records are not pushed or
  cloned, and deliberate record/identity changes remain outside the guarantee.
- **Fixed** recovery silently finishing green when `pull-requests: auto`
  cannot find `gh`. It reports the missing prerequisite, publishes available
  recovered notes, then fails as incomplete. Explicit `none` remains valid.
- **Delivery:** new immutable `init-v10` and `verify-v1.7` pins; the latter
  changes recovery behavior, not verifier evidence rules. The core spec's
  patch update is informative. No release tags have been published here;
  the project/helper version and Zenodo citation metadata remain at v0.5.0
  until a project release is cut.

## Earlier pin update (`verify-v1.5` → `verify-v1.6`, `init-v8` → `init-v9`, spec 3.8.0)

Three fixes from an external review of the merged `verify-v1.5` range, shipped
as `verify-v1.6` and `init-v9` (pins never move; `tag.yml` creates both at
merge). Verdicts on sound evidence are unchanged; each fix turns a false
"nothing found" into the evidence being found.

- **Fixed** history mode letting an invalid copy of an attestation commit
  hide valid evidence for the same reviewed commit. Payloads are deduplicated
  by reviewed commit, and the first copy `git log` listed claimed the key
  before it was judged: a rebased or cherry-picked attestation commit (its
  parent is no longer the commit it names, so `verify-v1.5` rightly rejects
  it) shadowed a sound note or the sound original reachable through a merge,
  and the badge reported zero attestations. Reproduced; now only a valid
  payload claims the key and the invalid copy is still reported.
- **Fixed** history mode counting every note in the notes ref, wherever its
  object lived. Notes outlive branches by design, so notes published for a
  feature branch that was then abandoned and deleted, or squash-merged onto
  an advanced base (a code state nobody reviewed), made the integration
  branch's badge green although its history never carried the attested
  commit or tree. Found in the signoff interview of this release, when the
  fix above made it observable. A note now counts toward a ref only under
  head mode's own rule applied to every object in that history: the object
  it hangs on is reachable — the commit itself, or the tree of a reachable
  commit — *and* its trailers name that object as the reviewed commit or
  tree. Reachability alone was not enough (external review of the first
  fix): with `notes.rewriteRef` set, git copies a commit's note onto its
  rewrite during a rebase, so a note whose trailers still named the
  pre-rebase commit and tree hung on a commit main did carry, and the badge
  went green over code nobody reviewed. Unreachable notes are reported as
  `skipped`, notes that name another object as `invalid`; a block of a
  multi-block note counts only for the object the note is on. Squash and
  rebase merges onto an unchanged base keep their evidence: the merged tip
  has the attested tree. Head mode is unchanged (it always judged the
  target's own objects this way); a history badge that was green only on
  such notes turns red. A ref the checkout cannot enumerate is now reported
  as that (`FAIL: cannot enumerate <ref>: <git's reason>`) instead of as zero
  attestations with a "not in history" line for every note, and a shallow
  checkout gets a warning that history beyond its boundary is invisible
  (found in the signoff interview).
- **Fixed** history mode over-counting a `cat_sort_uniq`-merged note. The
  blob names every commit the attestations it was merged from reviewed, and
  keyed by its whole tuple of SHAs it counted beside the single attestations
  of the same commits, so `--require 3` passed on two attestations (external
  review; predates this range). The unit of counting is now the reviewed
  commit, each independently supported. An intact attestation — a commit or
  one block of a note — supports its one reviewed commit by its own claims.
  A merged blob has lost which tree went with which commit, and a stale
  attestation merged into it (a note git copied onto a rebased commit) is
  indistinguishable from a live one, so a blob counts a reviewed commit only
  when the support is unambiguous: the blob names exactly one reviewed tree
  and hangs on it — every attestation merged in declared that tree, so it
  is squash or rebase evidence exactly as an intact tree note is (a third
  review pass caught the strict rule rejecting this) — or the commit is
  reachable and is the object the blob hangs on or of the tree it hangs on;
  once, however often the blob repeats it (appending a blob to itself
  doubles every line); and it names what it could not count. Blobs are judged after intact attestations so
  they never pre-empt the sound commits behind them. Three reproductions
  with git's real notes merge (a second review pass found the stale-SHA and
  repeated-SHA cases in the first fix); the default `--require 1` and head
  mode were never affected.
- **Fixed** both modes losing a `cat_sort_uniq`-merged blob once an intact
  attestation was appended to the same note — what recovery does when it
  rebuilds a note that already holds a merged blob. The merge-aware reading
  applied only when *no* block of the note was intact, so the blob's
  fragments were judged as broken attestations and its reviewed commits
  vanished: history mode fell from PASS 2 to FAIL 1 at `--require 2`
  (external review of `e54887d`, reproduced with git's real merge and
  `git notes append`). A note is now read as its intact blocks plus, when
  the rest of the payload parses as a merged blob, that blob, in both head
  and history mode.
- **Fixed** the actions' pull-request lookup reporting a failed or partial
  lookup — a 403 without `pull-requests: read`, a rate limit hit on a later
  page — as "no merged pull request has this SHA", sending an adopter to
  look for a missing pull request instead of at the token or the limit.
  stderr is kept and surfaced as a workflow warning, the numbers a partial
  lookup did return are still used (they only add candidates; the verdict
  stays fail-closed), and the "nothing scanned" line says which of the two
  happened. A pull-request head that cannot be fetched is a warning too,
  never a silent skip.
- **Fixed** the recover action finishing green after an incomplete run: a
  head that could not be fetched was dropped silently and the rebuilt notes
  pushed as if complete (external review, reproduced against the step). The
  step now records every pull request it did not reach and a failed or
  partial lookup; what was rebuilt is still pushed, then a final step fails
  the run naming what was missed, and the next push retries everything.
- **Fixed** both actions splicing the branch name into the API URL's query
  string. `+`, `&` and `#` are legal in a ref name and were read as a space,
  a parameter separator and a fragment, so pull requests into such a branch
  were never found (external review). The parameters now go through
  `gh api -f`/`-F`, which URL-encodes them, with `--method GET` stated
  because gh switches to POST once a field is given. The eligibility tests
  run the step with a branch named `release/1+hotfix#2&x`.
- **Fixed** the pull-request lookup behind `scan-refs: auto` and the recover
  action stopping at the 100 most recently *created* pull requests (`gh pr
  list`, which has no sort option). A long-lived pull request merged after a
  hundred newer ones had been opened was never found: the verifier failed a
  legitimate squash or rebase merge until notes existed, and recovery — which
  uses the same window on every run — never rebuilt its note. Both now read
  every page of the closed pull requests into the branch, most recently
  updated first (`GET /repos/{owner}/{repo}/pulls?state=closed&base=…&sort=updated`,
  paginated), so a delayed or re-run workflow finds the pull request too.
  The filters are unchanged (merged, merge commit is the target, head
  repository is this repository). The tests now execute each action's
  eligibility step in bash against a real `origin` and a stand-in `gh` that
  serves fixture pages — the eligible pull request on page two, ineligible
  ones (unmerged, fork, deleted fork) on later pages — instead of asserting
  the step's text.
- **Fixed** the scaffolded verify workflow carrying no `permissions:` block.
  GitHub's restricted default token — the default for repositories and
  organizations created since 2023, not only private ones — has no
  `pull-requests` scope, so the lookup got a 403 that the action swallows
  as "nothing scanned", and every squash or rebase merge failed until
  recovery ran. `init.py` (`init-v9`) writes `contents: read` and
  `pull-requests: read`; existing adopters add the block by hand (the README
  and `verify/README.md` snippets show it). This repository's own workflow
  carries it too.
- **Confirmed** end to end: the first `notes-recovery` run after the
  `verify-v1.5` merge fetched all 22 merged pull-request heads from Actions
  with the default token while only `main` remained on origin, rebuilt the
  new attestation's notes, and pushed them. The fetch assumption below is
  closed; the third `Signoff-Risk` of the attestation on `480b410` is retired.

- **Added** notes recovery for adopters: `init.py` scaffolds
  `.github/workflows/git-signoff-notes.yml`, which runs the new composite
  action `jerrylin96/git-signoff/recover` on every push to the integration
  branch. It rebuilds `refs/notes/signoff` from attestation commits in the
  branch's history and in the heads of merged, same-repository pull requests
  (the same eligibility the verifier applies), then pushes it. Only this
  repository had a recovery workflow before; `scripts/recover_notes.py`
  accepts repeated `--ref`. This repository's own workflow now uses the
  action.
- **Changed** `gsa-core.md` to 3.8.0: attestations are recorded on the
  branch whose tip is the reviewed commit, from any checkout (§2, §2.5 item
  3, §4.1); §5.1 gains the evidence rules — object integrity for attestation
  commits, source eligibility beyond the target's history, and what a
  cross-history match establishes. No trailer changes.
- **Fetch assumption behind `scan-refs: auto` and the recover action:**
  `refs/pull/N/head` must stay fetchable after the pull request's branch is
  deleted. Confirmed on this repository on 2026-09-17: origin retains only
  `main` and the feature branch, yet advertises and serves the head ref of
  all 22 merged pull requests over `git fetch`; the first `notes-recovery`
  run after merge then fetched all 22 from Actions and pushed the rebuilt
  notes (see the **Confirmed** entry above). If the fetch ever fails, the
  guard skips that ref and
  the verifier scans nothing: squash merges without a pushed note fail
  loudly, never pass falsely.
- **Changed** the verifier (`verify-v1.5`): an attestation *commit* found by
  the log lookup counts only if its object corroborates its trailers — one
  parent, empty, parent is the declared reviewed commit; the declared tree
  anchors only when it is the parent's tree. Closes the forgery an external
  review constructed (an empty `[SIGNOFF]` commit naming a later tree passed
  that tree). History mode no longer counts a rebased attestation commit.
  Added `--scan-refs REF ...`: sound attestation commits under the given
  refs may anchor the target by tree, which establishes that the same code
  state was attested, not that this PR or interview was reviewed. The
  composite action's `auto` mode is now `head` on every event (the badge
  means "the current tip is attested"), and on `push` it resolves the merged
  same-repository pull request whose merge commit is the target via the API
  and scans exactly its `refs/pull/N/head`; forks are never fetched by
  `auto`. New input `scan-refs` (`auto` | `none` | explicit). Adopters with
  unattested history start red until the first attestation lands.
- **Added** target mode: `attest.py prepare --target <branch>` reviews
  `origin/<branch>`'s tip from any checkout (the working tree is not read),
  and `commit` builds the attestation object with `commit-tree`,
  self-checks it, publishes the notes, then pushes it to the branch under a
  lease on the reviewed tip — no local ref moves, and a rejected push
  leaves the branch untouched with the already-published notes named.
  `attest.py targets` lists fetched remote branches awaiting review (not
  merged into the integration branch, not already attested; ten most recent
  by default). The integration branch is never a target. `/git-signoff
  <branch>` in SKILL.md; the Worktree Target Mandate is rewritten around it.
  Not available from web sessions, whose git proxy pushes only to the
  session's branch (HARNESSES.md).
- **Added** `.git-signoff/config.json` with `integration_branch`, written by
  `init.py` (`--integration-branch`, else detected and confirmed). One
  choice read by the workflow's push filter, the rendered ruleset
  (`refs/heads/<name>` instead of `~DEFAULT_BRANCH`), the setup branch's
  base, and `attest.py`. The producer's reference precedence is now
  `--reference`, a usable upstream, the configured branch, `origin/HEAD`,
  then `main`/`master`; the `origin/HEAD` step is a behaviour change for
  repositories without a config whose default branch is neither. On the
  integration branch, an unpushed range is attested as the reviewer's own
  (direct-push case), a diverged upstream is exit 3, and nothing unpushed
  is exit 2. An installed GitHub ruleset targeting a different branch is
  reported with the manual step and never edited (`mismatch`).
- **Added** interview scaling for expansive ranges: `prepare` reports
  `components` and `skeptical_min_probes` (`max(8, 4 + 2 × components)`),
  and SKILL.md's Tier 2 floor uses it, with one probe per component.
- **Changed** `scripts/recover_notes.py` to attach a note only where the
  attestation commit object backs the trailer: one parent, empty commit,
  parent is the declared reviewed commit (else skipped), and the declared
  tree is the parent's tree (else the commit anchor only). A `[SIGNOFF]`
  commit on an unrelated tree naming a target's tree could otherwise mint a
  tree note and turn an unattested target green (constructed in external
  review, 2026-09-16). Eight attestations from 2026-08-01..05 in this
  repository's own history declare a tree no reviewed commit has; they now
  recover on their commit anchor only. Payload files remain trusted as
  committed fixtures.
- **Fixed** `attest.py commit` attesting a commit the interview never covered
  when no transcript was available. `commit` re-ran `prepare` and took
  whatever HEAD was; only the transcript's approval marker tied it to the
  reviewed commit, so with `--ack-no-transcript` a commit added after the
  interview was attested with exit 0 (reproduced; found in external review
  2026-09-16). `prepare` now writes `.git/git-signoff/prepared.json`
  (reviewed, base and tree SHAs, reference, timestamp, resolved profile) and
  `commit` attests exactly that record: no record, a moved HEAD or tree, or a
  changed interview profile is exit 3, with or without a transcript; a
  `--reference` at commit must resolve to the recorded one (else exit 2); the
  base in the trailers is the recorded one even if the reference moved during
  the interview. A successful commit removes the record; `marker` reprints the
  recorded marker and is read-only (a stale or missing record is exit 3, so it
  cannot restart a review the way a silent re-prepare would; caught in the
  second external review pass). Spec `gsa-core.md` 3.7.2 (informative §4.1).
- **Changed** the license of the three specification documents under
  `skills/git-signoff/specs/` from the Community Specification License 1.0
  to the Apache License 2.0 (`gsa-core.md` 3.7.1, since superseded by 3.7.2 above, `gsa-escrow.md` 1.0.1,
  `gsa-in-toto-predicate.md` 0.1.1; no normative change). `LICENSE-SPEC` is
  removed; the Apache text lives at `skills/git-signoff/specs/LICENSE` and a
  copy of the MIT `LICENSE` at `skills/git-signoff/LICENSE`, so the vendored
  folder carries both notices. Code was and remains MIT.
- **Changed** `LICENSE` copyright holder to the author's name; `CITATION.cff`
  gains the author's affiliation and lists both licenses.
- **Changed** README: "Who it's for" is now "Statement of need"; the
  License section names which files fall under which license.

## v0.5.0 — 2026-09-10 (`verify-v1.4`, `init-v7`, spec 3.7.0)

The deterministic-producer release: the agent conducts the interview, a
standard-library helper does every mechanical step.

- **Added** `skills/git-signoff/attest.py`: `prepare` (SHAs, range summary,
  profile resolution, science signals, intensity hints, approval marker),
  `commit` (one transcript snapshot, status derived from the bytes, trailer
  construction, empty signed commit, dual `refs/notes/signoff` notes,
  `cat_sort_uniq` merge before push, verifier self-check with rollback),
  `marker`, `--dry-run`, `--json`, documented exit codes 0/2/3/4/5/6/7. A
  rollback step that fails is reported as `ROLLBACK INCOMPLETE` rather than
  asserted as done, and `prepare` refuses a HEAD that is already an
  attestation commit, so a failed rollback cannot be followed by an
  attestation of the rejected attestation (both found during this branch's
  own signoff interview).
- **Added** the approval marker `GSA-APPROVAL <reviewed-sha> <timestamp>`:
  `commit` refuses a transcript that does not carry this conversation's marker
  for this commit, so a stale or foreign session file fails closed (exit 4)
  instead of being hashed. Recorded as a producer SHOULD in gsa-core §2.3.
- **Changed** `SKILL.md`: sections 1 and 3–5 invoke the helper; the bash
  heredoc, digest regexes, and trailer template are gone. The injection
  refused at the verifier since `verify-v1.3` is now refused at the producer
  (exit 2) as well.
- **Changed** every user-facing name to `git-signoff`: `skills/git-signoff/`,
  `.claude/skills/git-signoff`, `.agents/skills/git-signoff`, `/git-signoff`,
  `.git-signoff/profile.md`, `.git-signoff/ruleset.json`,
  `.github/workflows/git-signoff.yml`, `GIT_SIGNOFF_TRANSCRIPT_FILE`,
  `GIT_SIGNOFF_PROFILE_FILE`, `GIT_SIGNOFF_VERIFIED_BY`, branch
  `git-signoff/init`. Protocol identifiers are unchanged; existing
  attestations verify as before.
- **Changed** the verifier: moved into the skill folder
  (`skills/git-signoff/verify_signoff.py`, vendored into adopter repositories
  for a local `--audit`), `VERIFIER_PIN`, `--version`, and a stale-pin warning
  (`GIT_SIGNOFF_NO_UPDATE_CHECK=1` to skip). `verify/action.yml` runs the moved
  file.
- **Changed** `init.py`: vendors the renamed folder (skipping `__pycache__`),
  tolerates untracked OS metadata (`.DS_Store` and friends) in the repo-wide
  clean-tree guard as it already did inside skill destinations, logs why
  ruleset automation fell back to the manual URL, and gains `--verbose`.
- **Fixed** the unborn-repository bootstrap identity: `init.py` probed
  `git var GIT_AUTHOR_IDENT`, which succeeds on hosts whose hostname has a
  domain (macOS) because git synthesizes `<user>@<host>`, so the "Signoff Bot"
  fallback never fired there and the bootstrap author depended on the machine.
  It now probes `user.name` / `user.email`, the `GIT_*` variables, and `EMAIL`
  explicitly (pre-existing since v0.4.0; found by adversarial review).
- **Removed** the `git_signoff/` Python reference library; its tests now run
  against `attest.py`. `pyproject.toml` builds nothing (version and ruff
  configuration only).
- **Repository hygiene:** GitHub Actions pinned by commit SHA with Dependabot
  updates; `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, issue
  templates; `docs/reference.md` (flags, exit codes, environment variables) and
  `docs/walkthrough.md` (reproducible end-to-end run); CI fetches full history
  so the live-repo tests run there; ruff `target-version = "py310"` with the
  `B` and `I` rule sets.

## v0.4.0 — tagged 2026-09-08, released 2026-09-09 (`verify-v1.3`, `init-v6`, spec 3.6.0)

- **Security:** closed a PR-gate bypass in the verifier — a line break inside a
  trade-off could smuggle a second `Signoff-Reviewed-Tree-SHA` that anchored
  an unreviewed tree. One attestation now carries each single-valued trailer
  exactly once; notes are judged block by block; merged-note anchoring is
  scoped to the annotated object. New conformance vector
  `invalid-duplicate-reviewed-tree-sha.txt`.
- **Changed** the repository name to `jerrylin96/git-signoff` (old URLs
  redirect) and the import package to `git_signoff`.
- **Removed** the MCP server, the PyPI publish path, console scripts, the
  `mcp` dependency, and the duplicated `init.py`. Nothing is installed by name.
- **Fixed** five initializer defects (rollback ordering, symlink refusal,
  mutation boundary, staged-path guard, ruleset warning on rollback) and
  added Python-floor guards to `init.py` and the verifier.
- CI now runs on Python 3.10 and 3.13.

## init-v5, init-v4, init-v3, init-v2, init-v1 — 2026-08-25 to 2026-09-04

Initializer pins between releases: multi-harness destination resolution
(`--skill-target`), Policy A validation (symlinks, ignored destinations,
unrelated directories), atomic rollback of partial setups, the
`VENDORED-FROM` provenance stamp, and the single-destination hint.

## verify-v1.2 — 2026-08-21

- **Added** native verification of 2-parent merge commits: the merge tree
  must equal `git merge-tree --write-tree HEAD^1 HEAD^2` and the PR head must
  be attested.

## verify-v1.1 — 2026-08-20

- **Fixed** a bug that could destroy attestation notes created but not yet
  pushed: origin's notes were fetched straight into `refs/notes/signoff`. The
  verifier now fetches into its own mirror ref (`refs/notes/signoff-verify`).

## v0.3.0 — 2026-08-06 (`verify-v1` on 2026-08-18, spec 3.5.0)

- **Added** the badge and CI verifier check (`verify/`), the notes-recovery
  workflow, the project website, the transcript-escrow spec
  (`gsa-escrow.md`), the Community Specification License for spec documents,
  conformance vectors, and the in-toto predicate draft.
- **Added** `--audit` / `--export` to the verifier for the auditor–reviewer
  transcript loop.

## v0.2.0 — 2026-08-05

- **Added** repo-local interview profiles (`.signoff/profile.md`, now
  `.git-signoff/profile.md`), the default-on science-detection guard, and
  profile provenance digests in `Signoff-Agent`.

## v0.1.0 — 2026-08-05

- First tagged release: GSA v1.0 trailers, harness adapters (Antigravity,
  Claude Code with worktree fallback, generic file), signed empty attestation
  commits, `refs/notes/signoff` dual persistence, the `Signoff-Agent`
  provenance trailer, named interview intensity levels, and the MCP server
  (since removed).
