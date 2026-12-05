#!/usr/bin/env python3
"""Git Signoff Attestation (GSA) verifier — stdlib-only, single file.

Verifies GSA v1.0 attestations (skills/git-signoff/specs/gsa-core.md) against a
repository's history using the §5.1 lookup order: git notes
(refs/notes/signoff) on the commit and its tree, then [SIGNOFF *]
attestation commits in the log, with the tree-SHA fallback for squash
merges and rebases.

Two modes:

  head     Verify that a specific commit (default HEAD) is attested — the
           PR-gate check. A commit that is itself an attestation commit
           passes when it is empty (same tree as its parent) and attests
           its own parent's commit and tree (the normal shape of a branch
           ending in /git-signoff); a non-empty attestation commit fails, so
           trailers cannot smuggle unreviewed changes past the gate.
           A 2-parent merge commit (a GitHub pull-request merge, "Update
           branch", git merge) passes when HEAD^{tree} is exactly
           git merge-tree's clean merge of HEAD^1 and HEAD^2 and each parent
           is accounted for: already part of --base (below), attested as a
           commit, or, for HEAD^1, an ancestor of HEAD^2 (the merge is then
           HEAD^2's tree and adds nothing to it). The reviewed tree alone
           covers the target itself (a squash merge, or a merge commit of
           an up-to-date branch, which has that branch's tree), never a
           merge parent, whose history decides what the merge produces
           (see _check_head).
  history  Verify that a ref's history carries valid attestations — the
           repo-badge check. Passes when at least --require valid
           attestations (default 1) are found.

Evidence, not trailers (verify-v1.5). An attestation *commit* found by the
log lookup — in the target's own history or under --scan-refs — counts only
if the commit object corroborates its trailers: exactly one parent, empty
(its tree is the parent's), and that parent is the declared reviewed commit;
its declared tree anchors only when it is the parent's actual tree. Without
this, an empty [SIGNOFF] commit on an unrelated tree whose trailer named some
target's tree would pass that target. Notes are judged as before: they are
statements attached to the very object being verified.

  --scan-refs REF [REF ...]   head mode: also consider sound attestation
           commits reachable from these refs (pull-request head refs the
           composite action fetched for the merged PR associated with the
           target). A match by tree establishes that the same tracked code
           state was attested — not that this pull request, base, or
           interview context was reviewed (gsa-core §5.1). Which refs are
           eligible is the caller's decision (verify/action.yml: merged,
           same-repository PRs); the verifier trusts no ref it was not given.

  --base REV   head mode: history that needs no attestation of its own — the
           pull request's target branch, or the branch tip before a push
           (verify/action.yml reads it from the event). A merge parent that
           is REV or an ancestor of it is accounted for. Without --base no
           parent is, and a merge passes only when both parents are
           attested or it merged a branch that already contained the other
           side. The caller names the base because a commit does not say
           which of its parents was the protected branch: a pull-request
           merge records the reviewed branch second, "Update branch" and
           `git merge main` record it first. Until verify-v1.8 the first
           parent was trusted by position, so merging the protected branch
           into unreviewed work passed the gate.
           REV is a commit id, HEAD or a branch, with git's ^ and ~ after
           it. A name that starts with refs/ is that ref and no other; a
           short name is looked up among branches only, because git itself
           would take a tag of the same name first, and a tag is whatever
           the last person to push it says. Name a tag in full
           (refs/tags/NAME). A name two refs answer to is refused.

  --interview {required,optional}   both modes: what a skip record is worth.
           A skip record (status INTERVIEW_SKIPPED_BY_HUMAN, gsa-core §2.2) is a
           human's recorded decision to sign off without an interview. With
           `optional`, the default, a skip record satisfies the check the way an
           attestation does and is reported as a skip record. With `required`,
           only an interview attestation satisfies the check: a skip record is
           evidence of nothing, the commit that carries it is an empty commit
           like any other, and a failure that found only a skip record says so
           instead of calling it malformed. An interview attestation is never
           hidden by a skip record of the same commit or tree (§5.2).

  --audit [COMMIT]   instead of a mode: is the local transcript the one an
           attestation names? The attestation is the one head mode reports for
           COMMIT (default HEAD). An attestation commit is audited as itself
           and fails when it is malformed. Any other commit is audited through
           an intact note on it or on its tree, or a sound attestation commit
           in its history, an interview before a skip record; a clean merge
           that nothing covers, through a parent, and only when exactly one
           parent is an attestation commit (resolve_audit_record). The
           transcript passes when its first Signoff-Transcript-Bytes bytes
           hash to Signoff-Transcript-Digest. A file that holds fewer bytes
           fails; one that has grown since the signoff passes. --export PATH
           writes the audited bytes out.

Exit 0 on pass, 1 on fail. No dependencies beyond Python 3.10+ and git;
copy this file anywhere or run it via the companion composite action
(verify/action.yml in the git-signoff repository). The file is vendored into
adopter repositories as part of the skill folder, so `--audit` runs locally
without a download, and the producer helper (attest.py, same folder) imports
it to self-check every attestation it writes.

Environment:

  GIT_SIGNOFF_TRANSCRIPT_FILE   --audit: transcript file to hash instead of the
                                harness-resolved path.
  GIT_SIGNOFF_NO_UPDATE_CHECK   set to 1 to skip the stale-pin warning below.
  GIT_SIGNOFF_PIN_REMOTE        repository URL queried for verify-v* tags
                                (tests point it at a local bare repo).

Stale-pin warning: after fetching notes, the verifier lists the verify-v*
tags on the upstream repository and prints a one-line warning to stderr when
a newer pin than VERIFIER_PIN exists (stdout carries only the verdict). It
never changes the verdict and is skipped silently on any network failure.

Single-valued trailers appear exactly once per attestation (gsa-core §2.3):
a commit message or note block that repeats one — the way a line break
inside free text would smuggle a second Reviewed-Tree-SHA — is malformed
and never anchors anything. cat_sort_uniq-merged notes, whose blocks cannot
be separated, anchor only the object they are attached to.

Verification is non-destructive to your signoff notes: origin's notes are
fetched into an isolated mirror ref, never into refs/notes/signoff, so an
attestation you have not pushed yet survives a verifier run.
"""

import sys

if sys.version_info < (3, 10):  # loud, before anything that only parses on newer Pythons
    sys.exit(
        "verify_signoff.py needs Python 3.10 or newer; this is Python %d.%d. "
        "Run it with a newer interpreter (python3.10+)." % sys.version_info[:2]
    )

import argparse  # noqa: E402
import glob  # noqa: E402
import hashlib  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
from collections import namedtuple  # noqa: E402
from pathlib import Path  # noqa: E402

# The pin tag this file ships under. tag.yml's PINS list and the install
# snippets must carry the same value (pinned by tests); the stale-pin warning
# compares it against the tags published upstream.
VERIFIER_PIN = "verify-v1.8"
PIN_REMOTE = "https://github.com/jerrylin96/git-signoff"
PIN_TAG_RE = re.compile(r"refs/tags/verify-v(\d+)(?:\.(\d+))?$")

NOTES_REF = "refs/notes/signoff"
# The verifier's own isolated mirror of origin's notes. Fetching origin straight
# into NOTES_REF force-overwrites attestation notes that have not been pushed
# yet — gsa-core §5.1 forbids exactly that, and a reviewer who runs /git-signoff
# offline and verifies before pushing would silently lose the record. This ref
# is the only ref verification writes; NOTES_REF is read and never modified.
NOTES_FETCH_REF = "refs/notes/signoff-verify"
# How many merges below the target head mode follows parents that the base does
# not contain. Histories people make nest a few deep (one level per "Update
# branch", one per merge in a multi-merge push). The bound keeps a crafted
# pull request from recursing without limit; a merge beyond it fails the run.
MAX_MERGE_DEPTH = 100
SUBJECT_RE = re.compile(r"^\[SIGNOFF [0-9a-f]{7,40}\]: ")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TRAILER_RE = re.compile(r"^(Signoff-[A-Za-z0-9-]+):\s*(.*)$")
REQUIRED_TRAILERS = (
    "Signoff-Spec-Version",
    "Signoff-Status",
    "Signoff-Reviewed-Commit-SHA",
    "Signoff-Reviewed-Tree-SHA",
    "Signoff-Verified-By",
)
INTERVIEW_STATUSES = ("VERIFIED_BY_HUMAN", "VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST")
# A skip record (gsa-core §2.2): the named human signed off without an interview.
# It is a valid payload, reported as what it is. Whether it satisfies a check is
# the caller's policy (§5.2, --interview); by default (optional) it does.
SKIPPED_STATUS = "INTERVIEW_SKIPPED_BY_HUMAN"
VALID_STATUSES = (*INTERVIEW_STATUSES, SKIPPED_STATUS)
# Every trailer except Signoff-Tradeoff / Signoff-Risk carries exactly one value
# per attestation (gsa-core §2.3). A payload that is one attestation — a commit
# message, or one block of a note — is invalid if any of these repeats: the
# format is line-oriented, so a repeated key is how free text (a tradeoff, a
# summary) smuggles a second anchor past the gate.
SINGLE_VALUED_TRAILERS = (
    "Signoff-Spec-Version",
    "Signoff-Status",
    "Signoff-Timestamp",
    "Signoff-Base-SHA",
    "Signoff-Reviewed-Commit-SHA",
    "Signoff-Reviewed-Tree-SHA",
    "Signoff-Harness-ID",
    "Signoff-Conversation-ID",
    "Signoff-Transcript-Digest",
    "Signoff-Transcript-Bytes",
    "Signoff-Transcript-Escrow",
    "Signoff-Verified-By",
    "Signoff-Agent",
)


def git(repo, *args, check=True):
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc


def parse_trailers(payload):
    """Repeated-key-aware trailer parse; works on cat_sort_uniq note blobs."""
    trailers = {}
    for line in payload.splitlines():
        m = TRAILER_RE.match(line)
        if m:
            trailers.setdefault(m.group(1), []).append(m.group(2).strip())
    return trailers


DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def validate(trailers):
    """Structural validation of an attestation payload -> list of problems.

    Repeated-key-aware: every value of every key is checked, and the
    status/digest cross-field rule (§2.2) is applied to the payload as a
    whole. Use validate_single() for a payload that is one attestation and
    validate_merged() for a cat_sort_uniq-merged note blob.
    """
    return _structural_problems(trailers) + _cross_field_problems(trailers, merged=False)


def duplicate_problems(trailers):
    """Single-valued trailers (§2.3) that appear more than once."""
    return [
        f"duplicate {key} ({len(values)} values; one attestation carries exactly one)"
        for key in SINGLE_VALUED_TRAILERS
        for values in (trailers.get(key, []),)
        if len(values) > 1
    ]


def validate_single(trailers):
    """Validation of a payload that is exactly one attestation: a commit message,
    or one block of a note. Rejects repeated single-valued trailers."""
    return validate(trailers) + duplicate_problems(trailers)


def validate_merged(trailers):
    """Validation of a cat_sort_uniq-merged note blob (§2.5): the sorted union
    of several attestations' lines. Individual attestations cannot be recovered
    from it, so single-valued trailers legitimately repeat and the status/digest
    rule is applied per status rather than across the blob. Anchoring from such
    a blob is valid only for the object the note is attached to (§5.1)."""
    return _structural_problems(trailers) + _cross_field_problems(trailers, merged=True)


def _structural_problems(trailers):
    problems = []
    for key in REQUIRED_TRAILERS:
        if key not in trailers:
            problems.append(f"missing {key}")
    for version in trailers.get("Signoff-Spec-Version", []):
        if version != "1.0":
            problems.append(f"unsupported Signoff-Spec-Version {version!r}")
    for status in trailers.get("Signoff-Status", []):
        if status not in VALID_STATUSES:
            problems.append(f"invalid Signoff-Status {status!r}")
    for key in ("Signoff-Reviewed-Commit-SHA", "Signoff-Reviewed-Tree-SHA"):
        for sha in trailers.get(key, []):
            if not SHA_RE.match(sha):
                problems.append(f"malformed {key} {sha!r}")
    for email in trailers.get("Signoff-Verified-By", []):
        if "@" not in email:
            problems.append(f"implausible Signoff-Verified-By {email!r}")
    return problems


def _cross_field_problems(trailers, merged):
    # Cross-field status vs transcript digest check (GSA §2.2)
    problems = []
    statuses = trailers.get("Signoff-Status", [])
    digests = trailers.get("Signoff-Transcript-Digest", [])
    if "VERIFIED_BY_HUMAN" in statuses:
        if not digests:
            problems.append("status 'VERIFIED_BY_HUMAN' requires a Signoff-Transcript-Digest")
        elif merged:
            if not any(DIGEST_RE.match(d) for d in digests):
                problems.append("status 'VERIFIED_BY_HUMAN' requires sha256 transcript digest, got 'unavailable'")
        else:
            for d in digests:
                if d == "unavailable":
                    problems.append("status 'VERIFIED_BY_HUMAN' requires sha256 transcript digest, got 'unavailable'")
                elif not DIGEST_RE.match(d):
                    problems.append(f"malformed Signoff-Transcript-Digest {d!r}")
    if "VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST" in statuses:
        if not digests:
            problems.append("status 'VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST' requires 'unavailable' digest")
        elif merged:
            if "unavailable" not in digests:
                problems.append("status 'VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST' requires 'unavailable' digest")
        else:
            for d in digests:
                if d != "unavailable":
                    problems.append(
                        f"status 'VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST' requires 'unavailable' digest, got {d!r}"
                    )
    if SKIPPED_STATUS in statuses:
        # A skip record states its transcript outcome like any attestation, and
        # either outcome is one: a digest, or none to be had.
        if not digests:
            problems.append(f"status '{SKIPPED_STATUS}' requires a Signoff-Transcript-Digest")
        elif not merged:
            for d in digests:
                problem = f"malformed Signoff-Transcript-Digest {d!r}"
                if d != "unavailable" and not DIGEST_RE.match(d) and problem not in problems:
                    problems.append(problem)
    if merged:
        for d in digests:
            if d != "unavailable" and not DIGEST_RE.match(d):
                problems.append(f"malformed Signoff-Transcript-Digest {d!r}")
    return problems


def is_skip_record(trailers):
    """True when the payload records that the interview was skipped (§2.2).

    A cat_sort_uniq-merged blob that holds the skip status among others is one
    too. Its lines cannot be paired again, so nothing says that an interview's
    status line in it belongs to the object in hand (§5.2)."""
    return SKIPPED_STATUS in trailers.get("Signoff-Status", [])


def _evidence_rank(trailers):
    """Sort key: an interview before a skip record, a hashed transcript before none."""
    return is_skip_record(trailers), trailers.get("Signoff-Status", [""])[0] != "VERIFIED_BY_HUMAN"


def describe(trailers):
    who = ", ".join(trailers.get("Signoff-Verified-By", ["?"]))
    status = ", ".join(trailers.get("Signoff-Status", ["?"]))
    reviewed = ", ".join(s[:7] for s in trailers.get("Signoff-Reviewed-Commit-SHA", []))
    return f"reviewed={reviewed} status={status} by={who}"


def history_payloads(repo, ref):
    """(source, payload, sha) for every [SIGNOFF *] commit reachable from ref."""
    proc = git(repo, "log", ref, "--format=%H", r"--grep=^\[SIGNOFF ", check=False)
    out = []
    for sha in proc.stdout.split():
        payload = git(repo, "log", "-1", "--format=%B", sha).stdout
        if SUBJECT_RE.match(payload):
            out.append((f"commit {sha[:7]}", payload, sha))
    return out


def commit_evidence(repo, sha, trailers):
    """What an attestation *commit* has earned: (problems, commit_anchor, tree_anchor).

    The commit object must corroborate the trailers, in the shape the producer
    writes and head mode already demands of an attestation at the tip: exactly
    one parent, empty (its tree is the parent's), and the parent is the
    declared Signoff-Reviewed-Commit-SHA. Failing any of these, `problems` is
    non-empty and nothing is anchored. The declared Signoff-Reviewed-Tree-SHA
    anchors only when it is the parent's actual tree; otherwise the commit
    anchors its reviewed commit alone (this repository's own early history has
    eight such attestations, written by the first skill, that declare a tree no
    reviewed commit has). Notes are not judged here: a note is attached to the
    object it describes, which is its corroboration.
    """
    parents = git(repo, "log", "-1", "--format=%P", sha, check=False).stdout.split()
    if len(parents) != 1:
        return [f"{len(parents)} parents (an attestation commit has exactly one)"], None, None
    parent = parents[0]
    parent_tree = git(repo, "rev-parse", f"{parent}^{{tree}}", check=False).stdout.strip()
    own_tree = git(repo, "rev-parse", f"{sha}^{{tree}}", check=False).stdout.strip()
    if not parent_tree or own_tree != parent_tree:
        return ["not an empty commit (its tree differs from its parent's)"], None, None
    reviewed = trailers.get("Signoff-Reviewed-Commit-SHA", [None])[0]
    if reviewed != parent:
        return [f"parent {parent[:7]} is not the declared reviewed commit {(reviewed or 'none')[:7]}"], None, None
    declared_tree = trailers.get("Signoff-Reviewed-Tree-SHA", [None])[0]
    tree_anchor = declared_tree if declared_tree == parent_tree else None
    return [], reviewed, tree_anchor


def _earned_anchor(repo, sha, trailers, commit, tree):
    """The reason a sound attestation commit anchors `commit`/`tree`, or None."""
    problems, commit_anchor, tree_anchor = commit_evidence(repo, sha, trailers)
    if problems:
        return None
    if commit_anchor == commit:
        return "reviewed commit"
    if tree_anchor is not None and tree_anchor == tree:
        return "reviewed tree"
    return None


def scan_ref_payloads(repo, refs):
    """(source, payload, sha) for [SIGNOFF *] commits reachable from each of
    `refs` (patterns are expanded with for-each-ref; a plain ref is used as is).
    Deduplicated by sha."""
    out, seen = [], set()
    for pattern in refs:
        tips = git(repo, "for-each-ref", "--format=%(objectname)", pattern, check=False).stdout.split()
        if not tips:
            direct = git(repo, "rev-parse", "--verify", "-q", f"{pattern}^{{commit}}", check=False)
            tips = [direct.stdout.strip()] if direct.returncode == 0 else []
        for tip in tips:
            for source, payload, sha in history_payloads(repo, tip):
                if sha not in seen:
                    seen.add(sha)
                    out.append((f"{source} via {pattern}", payload, sha))
    return out


def note_payloads(repo, target):
    """Every payload attached to `target`, across the local notes ref and the
    fetched mirror. Local notes are read first so an un-pushed attestation
    verifies without ever being overwritten by origin."""
    out = []
    for ref in (NOTES_REF, NOTES_FETCH_REF):
        proc = git(repo, "notes", f"--ref={ref}", "show", target, check=False)
        if proc.returncode == 0 and proc.stdout.strip() and proc.stdout not in out:
            out.append(proc.stdout)
    return out


def _anchors(trailers, commit, tree):
    return commit in trailers.get("Signoff-Reviewed-Commit-SHA", []) or tree in trailers.get(
        "Signoff-Reviewed-Tree-SHA", []
    )


def _note_parts(payload):
    """(intact_blocks, merged_blob_or_None, leftover_blocks) of a note payload.

    A note is judged block by block (git notes append concatenates
    attestations). A cat_sort_uniq-merged blob is one sorted line set that the
    splitter cuts into fragments none of which is an attestation; when the
    blocks that are not intact attestations together parse as such a blob, they
    are that blob. Since `git notes append` puts a fresh attestation after an
    existing blob, one payload can hold both — judging the blob's fragments as
    attestations would report a legitimate merge as several invalid fragments
    and lose the evidence it carries (found in external review, verify-v1.6).
    Leftover blocks are the fragments that form neither."""
    blocks = split_attestation_blocks(payload)
    intact = [b for b in blocks if not validate_single(parse_trailers(b))]
    rest = [b for b in blocks if validate_single(parse_trailers(b))]
    # The blob is what remains of the payload once the intact blocks are cut
    # out — not the fragments joined back, since the splitter drops fragments
    # carrying no status, version or subject line (a sorted blob's leading
    # Reviewed-*-SHA lines are exactly such a fragment).
    remainder = payload
    for block in intact:
        remainder = remainder.replace(block, "", 1)
    if remainder.strip():
        trailers = parse_trailers(remainder)
        if duplicate_problems(trailers) and not validate_merged(trailers):
            return intact, remainder, []
    return intact, None, rest


def _anchoring_note_attestation(repo, commit, tree, by_tree=True):
    """(source, trailers) of a valid attestation in a note on `commit` or `tree`
    that covers it, or None. With `by_tree` off the attestation has to name
    `commit`; naming its tree is not enough (see _check_head).

    Notes are evaluated block by block (git notes append concatenates
    attestations; a re-attestation without and then with a transcript is two
    blocks with two statuses, not one payload with a contradiction). The
    strongest valid block wins the report. A cat_sort_uniq-merged blob cannot
    be split into attestations; it is accepted only under the merge-aware
    rules and only because the note is attached to the object being verified —
    membership in a merged blob never anchors any other object (§5.1).

    A skip record never hides an interview (§5.2). The search goes on past one,
    through every note on the commit and on the tree, and a skip record comes
    back only when no interview covers the object; the caller decides whether
    it counts (is_skip_record).
    """
    anchor_tree = tree if by_tree else None
    skip = None
    for note_target, how in ((commit, "note on commit"), (tree, "note on tree")):
        for payload in note_payloads(repo, note_target):
            intact, merged_blob, _ = _note_parts(payload)
            valid = [t for t in (parse_trailers(b) for b in intact) if _anchors(t, commit, anchor_tree)]
            valid.sort(key=_evidence_rank)
            found = [(how, valid[0])] if valid else []
            if merged_blob is not None and (not valid or is_skip_record(valid[0])):
                trailers = parse_trailers(merged_blob)
                if _anchors(trailers, commit, anchor_tree):
                    found.append((f"{how} (cat_sort_uniq-merged)", trailers))
            for evidence in found:
                if not is_skip_record(evidence[1]):
                    return evidence
            skip = skip or (found[0] if found else None)
    return skip


def clean_merge_parents(repo, commit, tree):
    """(parents, error) of a merge commit; an ordinary commit has neither.

    A 2-parent merge yields its two parents only when its tree is exactly
    git's 3-way merge of them: a conflict resolution or an edit made in the
    merge commit is a change that no attestation of either parent covers.

    The parents come back in recorded order and that order carries no trust.
    A commit does not say which side was the protected branch: a pull-request
    merge records the branch second, while `git merge main` on a feature branch
    and GitHub's "Update branch" record it first. Each caller decides what it
    requires of each parent (check_head, escrow.resolve_snapshot).
    """
    parents = git(repo, "log", "-1", "--format=%P", commit).stdout.split()
    prefix = f"FAIL: merge commit {commit[:7]}"
    if len(parents) > 2:
        return None, f"{prefix} is an octopus merge with {len(parents)} parents (only 2-parent merges supported for provenance verification)"
    if len(parents) != 2:
        return None, None
    first, second = parents
    ancestry = git(repo, "merge-base", "--is-ancestor", second, first, check=False)
    if ancestry.returncode == 0:
        return None, f"{prefix} second parent {second[:7]} is already an ancestor of first parent {first[:7]} (a redundant merge)"
    if ancestry.returncode != 1:
        return None, f"{prefix} could not check ancestry of {first[:7]} and {second[:7]}"
    merged = git(repo, "merge-tree", "--write-tree", first, second, check=False)
    if merged.returncode == 1:  # git's exit status for a merge with conflicts
        return None, f"{prefix} failed clean 3-way merge calculation between {first[:7]} and {second[:7]}"
    if merged.returncode:
        # Not a verdict on the merge: git could not compute one. Git before
        # 2.38 has no --write-tree (stock Ubuntu 22.04 ships 2.34), and a
        # checkout without the parents' history has no merge base to start from.
        why = (merged.stderr.strip().splitlines() or [f"exit status {merged.returncode}"])[0][:200]
        return None, (f"{prefix} could not be checked: git merge-tree --write-tree failed for {first[:7]} and "
                      f"{second[:7]} ({why}). It needs Git 2.38 or newer and the full history of both parents.")
    if merged.stdout.strip().splitlines()[:1] != [tree]:
        return None, (f"{prefix} tree does not match clean 3-way merge of parents {first[:7]} and {second[:7]} "
                      "(manual conflict resolution or unreviewed changes introduced in merge)")
    return (first, second), None


def _only_empty_commits_since(repo, attestation, commit, tree):
    """True when `commit` descends from the attestation commit through
    single-parent commits that all hold `tree`, the reviewed tree. No commit on
    the way changed anything, so wherever a merge base falls, this side of a
    merge brings what the reviewed commit brings, or nothing.

    A straight line alone does not give that. A change followed by its revert
    ends on the reviewed tree too, but when the other side of a merge holds the
    change, the change is the merge base, and the revert, which nobody
    reviewed, is everything this side brings."""
    if not _is_ancestor(repo, attestation, commit):
        return False
    since = git(repo, "log", "--format=%T %P", f"{attestation}..{commit}", check=False)
    if since.returncode != 0:
        return False
    rows = [row.split() for row in since.stdout.splitlines()]  # tree, then every parent
    return all(len(row) == 2 and row[0] == tree for row in rows)


def _is_ancestor(repo, commit, of):
    """True when `commit` is `of` or an ancestor of it, False when it is not,
    None when git could not tell (which callers treat as a failure)."""
    ancestry = git(repo, "merge-base", "--is-ancestor", commit, of, check=False)
    return {0: True, 1: False}.get(ancestry.returncode)


_REVISION_SUFFIX_RE = re.compile(r"\^|~|:|@\{")


def _resolve_base(repo, base, label):
    """(commit, None) for the revision `--base` names, or (None, why not).

    git reads a short name through a list of places and takes the first that
    exists: refs/NAME, refs/tags/NAME, refs/heads/NAME, refs/remotes/NAME. A
    tag therefore wins over a branch of the same name, and a full name that
    does not exist is tried again under refs/tags/. The base is the history
    nobody has to attest, so neither may happen quietly: whoever can push a
    tag called origin/main would choose it. Here a name that starts with refs/
    is that ref or nothing, a short name is looked up among branches only (a
    tag is named in full), and a name two refs answer to is refused."""
    missing = f"--base {label} does not name a commit in this checkout"

    def commit_of(revision):
        found = git(repo, "rev-parse", "--verify", "-q", "--end-of-options", f"{revision}^{{commit}}", check=False)
        sha = found.stdout.strip() if found.returncode == 0 else ""
        return (sha, None) if sha else (None, missing)

    cut = _REVISION_SUFFIX_RE.search(base)
    name, suffix = (base[: cut.start()], base[cut.start() :]) if cut else (base, "")
    if name in ("", "HEAD", "@") or SHA_RE.match(name):
        return commit_of(base)  # HEAD and a full object id are read before any ref
    if name.startswith("refs/"):
        candidates = [name]
    else:
        candidates = [f"refs/{name}", f"refs/heads/{name}", f"refs/remotes/{name}", f"refs/remotes/{name}/HEAD"]
    tag = f"refs/tags/{name}"
    listed = git(repo, "for-each-ref", "--format=%(refname)", *candidates, tag, check=False)
    if listed.returncode != 0:
        return None, f"git could not list the refs --base {label} may name"
    existing = set(listed.stdout.split())  # a pattern also lists what lies below it
    found = [ref for ref in candidates if ref in existing]
    if len(found) > 1:
        return None, f"--base {label} is ambiguous in this checkout ({', '.join(found)}); name one of them in full"
    if found:
        return commit_of(found[0] + suffix)
    if name.startswith("refs/"):
        return None, missing
    if tag in existing:
        return None, (f"--base {label} names only a tag in this checkout "
                      f"(a tag is a base under its full name, {tag})")
    return commit_of(base)  # no ref of that name: an object id, abbreviated or described


class _HeadRun:
    """What one head-mode run carries from the target down into merge parents:
    the trusted base, and the verdict already reached for each commit.

    The base is the only history head mode accepts without an attestation, and
    the caller names it (--base): the pull request's target branch, or the
    branch tip before a push. It cannot be derived from the commits, because a
    merge of an attested and an unattested parent looks the same whether the
    unattested side is the protected branch or unreviewed work. A base that
    cannot vouch for anything leaves `sha` unset and says why in `gap`.

    `allow_skipped` is the interview policy (§5.2), the same for the target
    and for every merge parent below it; `skipped` holds the commits that
    passed on a skip record, for the report."""

    def __init__(self, repo, base, target, allow_skipped=True):
        self.repo = repo
        self.allow_skipped = allow_skipped
        self.skipped = set()
        self.sha = None
        self.label = base[:7] if base and SHA_RE.match(base) else base
        self.gap = None
        self.verdicts = {}
        self.detailed = set()
        if not base:
            self.gap = "no trusted base was given (--base)"
            return
        sha, self.gap = _resolve_base(repo, base, self.label)
        if not sha:
            return
        # A base that already contains the target contains both sides of every
        # merge in it, so it can no longer say which side was new: verifying a
        # branch against its own tip would pass any merge with no attestation.
        contained = _is_ancestor(repo, target, sha)
        if contained:
            self.gap = f"--base {self.label} already contains {target[:7]}, so it cannot tell which side of a merge is new"
        elif contained is None:
            self.gap = f"git could not compare --base {self.label} with {target[:7]}"
        else:
            self.sha = sha

    def contains(self, commit):
        """True when `commit` is the base or an ancestor of it, False when it
        is not, None when git could not tell."""
        if self.sha is None:
            return False
        return _is_ancestor(self.repo, commit, self.sha)


def check_head(repo, target, scan_refs=(), base=None, allow_skipped=True):
    """PR-gate check: is `target` attested?

    An attestation commit attests its parent; any commit may be covered by a
    note or by a sound attestation commit in its history. A 2-parent merge is
    covered when its tree is the clean merge of its parents and every parent is
    accounted for: attested as a commit (see _check_head), already part of
    `base`, or (the first parent) an ancestor of the second, to which the
    merge then adds nothing. No parent is trusted for its position. A clean
    merge that is the target is also covered the way any target is, when its
    own tree is a reviewed tree.

    `scan_refs`: additional refs whose sound attestation commits may anchor the
    target by tree (verify-v1.5; see the module docstring for what that means).
    `base`: a revision whose history needs no attestation (see _HeadRun).
    `allow_skipped`: whether a skip record, the human's recorded decision to
    sign off without an interview, satisfies the check (§5.2; default True).
    Off, it is evidence of nothing: the commit that carries one is an empty
    commit like any other, and a failure that found only a skip record says so.
    Returns (passed, lines-to-print)."""
    commit = git(repo, "rev-parse", f"{target}^{{commit}}").stdout.strip()
    return _check_head(repo, target, scan_refs, _HeadRun(repo, base, commit, allow_skipped), 0)


def _check_merge(repo, commit, parents, scan_refs, run, depth):
    """Verdict for a clean 2-parent merge: every parent accounted for."""
    prefix = f"merge commit {commit[:7]}"
    if depth > MAX_MERGE_DEPTH:
        return False, [f"FAIL: {prefix} is more than {MAX_MERGE_DEPTH} merges below the target; "
                       "attest the merged result itself (run /git-signoff on it) instead"]
    first, second = parents
    accounted, detail = [], []
    for parent in parents:
        in_base = run.contains(parent)
        if in_base is None:
            return False, [f"FAIL: {prefix} could not check whether parent {parent[:7]} is part of base {run.label}"]
        if in_base:
            accounted.append(f"{parent[:7]} (in base {run.label})")
            continue
        if parent == first:
            # `git merge --no-ff` onto a commit the merged branch already
            # contains (a pull-request merge of an up-to-date branch is one):
            # the merge is the second parent's tree and history plus this one
            # commit, so whatever accounts for the second parent accounts for
            # the first. The mirrored case never reaches here: a merge whose
            # second parent is an ancestor of its first is refused as redundant.
            behind = _is_ancestor(repo, first, second)
            if behind is None:
                return False, [f"FAIL: {prefix} could not check ancestry of {first[:7]} and {second[:7]}"]
            if behind:
                accounted.append(f"{first[:7]} (an ancestor of {second[:7]})")
                continue
        if parent not in run.verdicts:
            run.verdicts[parent] = _check_head(repo, parent, scan_refs, run, depth + 1)
        ok, lines = run.verdicts[parent]
        if not ok:
            if run.sha:
                reason = f"is neither attested nor part of base {run.label}"
            elif depth:
                reason = "is not attested"
            else:
                reason = f"is not attested, and {run.gap}"
            return False, [f"FAIL: {prefix} parent {parent[:7]} {reason}", *[f"  {line}" for line in lines]]
        accounted.append(f"{parent[:7]} ({'interview skipped' if parent in run.skipped else 'attested'})")
        # A commit reached along several paths is written out the first time
        # only. Two branches that keep merging each other double the number of
        # paths with every merge, and the report with it.
        if parent in run.detailed:
            detail.append(f"  PASS: {parent[:7]} is accounted for above")
        else:
            run.detailed.add(parent)
            detail += [f"  {line}" for line in lines]
    return True, [f"PASS: {prefix} is a clean merge of {' and '.join(accounted)}", *detail]


def own_attestation(repo, commit):
    """(trailers, parent, problems) when `commit` is itself an attestation
    commit, judged as an attestation of its parent; None when its message is
    not one. `problems` is empty for a well-formed attestation, a skip record
    included (is_skip_record tells the two apart)."""
    message = git(repo, "log", "-1", "--format=%B", commit).stdout
    if not SUBJECT_RE.match(message):
        return None
    tree = git(repo, "rev-parse", f"{commit}^{{tree}}").stdout.strip()
    trailers = parse_trailers(message)
    problems = validate_single(trailers)
    parent = git(repo, "rev-parse", f"{commit}~1", check=False).stdout.strip()
    parent_tree = ""
    if parent:
        parent_tree = git(repo, "rev-parse", f"{parent}^{{tree}}", check=False).stdout.strip()
    own_parents = git(repo, "log", "-1", "--format=%P", commit).stdout.split()
    if len(own_parents) != 1:
        # A second parent is a merge the attestation says nothing about
        # (commit_evidence asks the same of an attestation in the history).
        problems.append(f"attestation commit has {len(own_parents)} parents (an attestation commit has exactly one)")
    if trailers.get("Signoff-Reviewed-Commit-SHA", [None])[0] != parent:
        problems.append("attestation commit does not attest its parent")
    if not parent_tree or tree != parent_tree:
        problems.append(
            "attestation commit is not empty (its tree differs from its parent's — "
            "it smuggles changes the attestation does not cover)"
        )
    if trailers.get("Signoff-Reviewed-Tree-SHA", [None])[0] != parent_tree:
        problems.append("attestation does not attest its parent's tree")
    return trailers, parent, problems


def _check_head(repo, target, scan_refs, run, depth):
    """check_head for one commit of a run; `depth` counts the merges above it.

    The target itself may be covered by its reviewed tree alone: the tree is
    the state that was reviewed, whichever commit holds it (a squash merge
    holds it in a new one, a merge commit of an up-to-date branch in another).
    A merge parent may not. What a merge produces
    depends on its parents' histories, which decide the merge base; a tree
    records no history, and a commit built by hand around a reviewed tree has
    whatever history its author gave it. So below the target an attestation
    counts only when it names the commit, or when nothing but empty commits
    lies between the attestation commit and the commit."""
    as_parent = depth > 0
    commit = git(repo, "rev-parse", f"{target}^{{commit}}").stdout.strip()
    tree = git(repo, "rev-parse", f"{commit}^{{tree}}").stdout.strip()
    # Where an interview is required: the skip record that covers this commit,
    # as (what it is, its trailers). It passes nothing and names the failure.
    skipped = None

    own = own_attestation(repo, commit)
    if own:
        trailers, parent, problems = own
        if problems:
            return False, [f"FAIL: {target} is a malformed attestation commit: "
                           + "; ".join(problems)]
        if not is_skip_record(trailers):
            return True, [
                f"PASS: {commit[:7]} is a valid attestation of its parent {parent[:7]}",
                f"  {describe(trailers)}",
            ]
        if run.allow_skipped:
            run.skipped.add(commit)
            return True, [
                f"PASS: {commit[:7]} records that the interview was skipped for its parent {parent[:7]}",
                f"  {describe(trailers)}",
            ]
        # Not accepted here, so an empty commit like any other: whatever covers
        # its tree still covers it. Failing that, the report says what it is.
        skipped = f"records that the interview was skipped for {parent[:7]}", trailers

    found = _anchoring_note_attestation(repo, commit, tree, by_tree=not as_parent)
    if found:
        source, trailers = found
        if not is_skip_record(trailers):
            return True, [
                f"PASS: {commit[:7]} attested via {source}",
                f"  {describe(trailers)}",
            ]
        if run.allow_skipped:
            run.skipped.add(commit)
            return True, [
                f"PASS: {commit[:7]} is covered by a skip record via {source}",
                f"  {describe(trailers)}",
            ]
        skipped = skipped or (f"is covered only by a skip record ({source})", trailers)

    parents, error = clean_merge_parents(repo, commit, tree)
    if error:
        return False, [error]
    as_merge = None
    if parents:
        as_merge = _check_merge(repo, commit, parents, scan_refs, run, depth)
        if as_merge[0] or as_parent:
            return as_merge
        # The target is a clean merge with a parent that is not accounted for.
        # It may still hold a reviewed tree itself, as any target may: a merge
        # of an up-to-date branch has that branch's tree.

    # Log lookup (§5.1 steps 2–3): an attestation commit is evidence only when
    # its object corroborates its trailers — see commit_evidence.
    tree_only = None
    skip_in_log = None  # git log lists the newest first, and an interview may lie behind a skip record
    for source, payload, sha in history_payloads(repo, commit) + scan_ref_payloads(repo, scan_refs):
        trailers = parse_trailers(payload)
        if validate_single(trailers):
            continue
        how = _earned_anchor(repo, sha, trailers, commit, tree)
        if how == "reviewed tree" and as_parent:
            if not _only_empty_commits_since(repo, sha, commit, tree):
                tree_only = tree_only or source
                continue
            how = "reviewed tree, only empty commits since the attestation"
        if how and is_skip_record(trailers):
            skip_in_log = skip_in_log or (source, how, trailers)
        elif how:
            return True, [
                f"PASS: {commit[:7]} attested via {source} ({how})",
                f"  {describe(trailers)}",
            ]
    if skip_in_log:
        source, how, trailers = skip_in_log
        if run.allow_skipped:
            run.skipped.add(commit)
            return True, [
                f"PASS: {commit[:7]} is covered by a skip record via {source} ({how})",
                f"  {describe(trailers)}",
            ]
        skipped = skipped or (f"is covered only by a skip record ({source})", trailers)

    if as_merge:
        return as_merge
    if skipped:
        what, trailers = skipped
        return False, [
            f"FAIL: {commit[:7]} {what}; this check requires an interview",
            f"  {describe(trailers)}",
            "  Run /git-signoff on this branch and answer the interview, or configure "
            "interview: optional if skip records should pass here.",
        ]
    if as_parent and not tree_only:
        tree_only = (_anchoring_note_attestation(repo, commit, tree) or (None,))[0]
    if tree_only:
        return False, [
            f"FAIL: {commit[:7]} is covered only by its reviewed tree ({tree_only}); a merge parent must be "
            "attested as a commit, because its history decides what the merge produces",
            "  Run /git-signoff on this branch before merging.",
        ]
    return False, [
        f"FAIL: no valid attestation covers commit {commit[:7]} (or tree {tree[:7]})",
        "  Run /git-signoff on this branch before merging.",
    ]


def _describes_other_object(trailers, target):
    """Why a note that is attached to `target` does not attest it."""
    reviewed = ", ".join(v[:7] for v in trailers.get("Signoff-Reviewed-Commit-SHA", [])) or "none"
    declared_tree = ", ".join(v[:7] for v in trailers.get("Signoff-Reviewed-Tree-SHA", [])) or "none"
    return f"attests commit {reviewed} / tree {declared_tree}, not the object it is attached to ({target[:7]})"


def check_history(repo, ref, require, allow_skipped=True):
    """Repo-badge check: does ref's history carry valid attestations? Evidence is
    attestation commits reachable from ref and notes on objects reachable from
    ref (a commit, or the tree of a commit); nothing outside that history.

    `allow_skipped`: whether a skip record counts (§5.2; default True). Off, it
    is listed and not counted. A reviewed commit that has an interview
    attestation and a skip record counts once, as interviewed, under either policy."""
    lines, interviewed, skipped = [], 0, 0
    seen = set()
    payloads = []
    # Enumerate the history first, and say so when it cannot be enumerated: a
    # ref this checkout does not have must not come back as "0 attestations"
    # plus a confident wrong reason on every note (verify-v1.6). A shallow
    # checkout enumerates only what it has, so history beyond its boundary —
    # and every note hanging there — looks absent; the warning names the cause.
    enumeration = git(repo, "log", ref, "--format=%H %T", check=False)
    if enumeration.returncode != 0:
        reason = (enumeration.stderr.strip().splitlines() or ["git log failed"])[0]
        return False, [
            f"FAIL: cannot enumerate {ref}: {reason}",
            "  history mode needs a ref this checkout has (a full clone: fetch-depth: 0 in Actions, "
            "git fetch --unshallow locally); nothing was judged",
        ]
    if git(repo, "rev-parse", "--is-shallow-repository", check=False).stdout.strip() == "true":
        lines.append(
            f"  warning: shallow checkout — history beyond the shallow boundary is not visible, so attestations "
            f"and notes there are reported as not in {ref} history (git fetch --unshallow, or fetch-depth: 0)"
        )
    for source, payload, sha in history_payloads(repo, ref):
        trailers = parse_trailers(payload)
        problems = validate_single(trailers)
        if not problems:
            problems, _, _ = commit_evidence(repo, sha, trailers)
        payloads.append((source, payload, problems or None, None))
    annotated = []
    for n_ref in (NOTES_REF, NOTES_FETCH_REF):
        listing = git(repo, "notes", f"--ref={n_ref}", "list", check=False)
        if listing.returncode != 0:
            continue
        for entry in listing.stdout.split("\n"):
            if entry and entry.split()[1] not in annotated:
                annotated.append(entry.split()[1])
    # A note is evidence for *this ref's* history only under head mode's own
    # rule, applied to every object in that history (verify-v1.6): the object it
    # hangs on must be reachable — a commit, or the tree some reachable commit
    # has — and the attestation must describe that object, naming it as the
    # reviewed commit or its tree as the reviewed tree. Attachment alone is not
    # enough: `notes.rewriteRef` copies a note onto a rebased commit whose
    # trailers still name the pre-rebase commit and tree, neither of which the
    # branch carries any more. Reachability alone is not enough either: notes
    # outlive branches by design, so notes published for a branch that was then
    # abandoned, or squash-merged onto an advanced base, would otherwise turn
    # the integration branch's badge green. A squash or rebase merge onto an
    # unchanged base keeps its evidence: the merged tip has the attested tree.
    commit_tree, history_trees = {}, set()  # reachable commit -> its tree; reachable trees
    for line in enumeration.stdout.split("\n"):
        if line:
            commit_sha, tree_sha = line.split()
            commit_tree[commit_sha] = tree_sha
            history_trees.add(tree_sha)
    for target in annotated:
        if target in commit_tree:
            commit, tree = target, commit_tree[target]
        elif target in history_trees:
            commit, tree = None, target
        else:
            lines.append(f"  skipped (note on {target[:7]}): object not in {ref} history")
            continue
        for payload in note_payloads(repo, target):
            intact, merged_blob, leftover = _note_parts(payload)
            if merged_blob is not None:
                merged = parse_trailers(merged_blob)
                problems = [] if _anchors(merged, commit, tree) else [_describes_other_object(merged, target)]
                payloads.append((f"note on {target[:7]} (cat_sort_uniq-merged)", merged_blob, problems or None, (commit, tree)))
            for block in intact + leftover:
                trailers = parse_trailers(block)
                problems = validate_single(trailers)
                if not problems and not _anchors(trailers, commit, tree):
                    problems = [_describes_other_object(trailers, target)]
                payloads.append((f"note on {target[:7]}", block, problems or None, (commit, tree)))
    # One rule throughout: count distinct reviewed commits, each independently
    # supported; copying or merging records never manufactures another. The
    # unit is the reviewed commit, never the payload, however many copies of
    # its attestation exist (commit in history, note on the commit, note on
    # the tree, a line set inside a cat_sort_uniq-merged blob). An intact
    # attestation — a commit, or one block of a note — supports its one
    # reviewed commit by its own claims, judged above. A merged blob is the
    # sorted union of several attestations' lines: which tree went with which
    # commit is gone, and a stale attestation merged in (a note git copied onto
    # a rebased commit) is indistinguishable from a live one. So a blob counts
    # a reviewed commit only when the support is unambiguous: either the blob
    # names exactly one reviewed tree and hangs on it (or on a commit that has
    # it) — then every attestation merged in declared that tree, and the blob
    # is squash or rebase evidence exactly as an intact tree note is — or the
    # commit is reachable and is the object the blob hangs on or has the tree
    # it hangs on. Once, whatever the line repeats, and it names what it could
    # not count. Blobs are judged after intact attestations so they never pre-empt
    # the sound commits behind them (verify-v1.6; before, a blob's whole SHA
    # tuple was the key, so (A, B) counted beside (A,) and (B,), a stale SHA
    # merged into a valid blob counted, and a repeated SHA counted twice).
    # Only a *valid* payload claims a commit: an invalid copy — a rebased or
    # cherry-picked attestation commit whose parent is no longer the commit it
    # names — is reported but must not shadow sound evidence for the same
    # reviewed commit listed after it.
    # Skip records are judged after every interview attestation, merged blobs
    # included, so that a commit somebody was interviewed about is never
    # counted as one whose interview was skipped (§5.2).
    reported = set()

    def is_merged(entry):
        return entry[0].endswith("(cat_sort_uniq-merged)")

    def judged_later(entry):
        return is_skip_record(parse_trailers(entry[1])), is_merged(entry)

    for source, payload, precomputed, anchor in sorted(payloads, key=judged_later):
        trailers = parse_trailers(payload)
        merged = is_merged((source,))
        problems = precomputed if precomputed is not None else ([] if merged else validate_single(trailers))
        reviewed = list(dict.fromkeys(trailers.get("Signoff-Reviewed-Commit-SHA") or [source]))
        if problems:
            if any(sha not in seen for sha in reviewed) and (tuple(reviewed), tuple(problems)) not in reported:
                reported.add((tuple(reviewed), tuple(problems)))
                lines.append(f"  invalid ({source}): " + "; ".join(problems))
            continue
        if merged:
            note_commit, note_tree = anchor
            declared_trees = list(dict.fromkeys(trailers.get("Signoff-Reviewed-Tree-SHA", [])))
            if declared_trees == [note_tree]:
                supported = reviewed  # one tree, and the blob hangs on it: every merged attestation reviewed this tree
            else:
                supported = [
                    sha for sha in reviewed
                    if sha in commit_tree and (sha == note_commit or commit_tree[sha] == note_tree)
                ]
            unsupported = [sha for sha in reviewed if sha not in supported]
            if unsupported:
                lines.append(
                    f"  not counted ({source}): reviewed commit(s) {', '.join(sha[:7] for sha in unsupported)} "
                    f"are not in {ref} history at the object this note is attached to"
                )
            reviewed = supported
        unseen = [sha for sha in reviewed if sha not in seen]
        if not unseen:
            continue
        seen.update(reviewed)
        if is_skip_record(trailers):
            skipped += len(unseen)
            if not allow_skipped:
                lines.append(f"  skip record, not counted ({source}): {describe(trailers)}")
                continue
        else:
            interviewed += len(unseen)
        counted = f" ({len(unseen)} reviewed commit(s) counted)" if merged else ""
        lines.append(f"  valid ({source}): {describe(trailers)}{counted}")
    valid = interviewed + (skipped if allow_skipped else 0)
    passed = valid >= require
    remarks = [] if passed else [f"required {require}"]
    if skipped and allow_skipped:
        remarks.append(f"{skipped} with the interview skipped")
    elif skipped:
        remarks.append(f"{skipped} skip record(s) not counted: this check requires an interview")
    lines.insert(
        0,
        f"{'PASS' if passed else 'FAIL'}: {valid} valid attestation(s) in {ref} history"
        + (f" ({'; '.join(remarks)})" if remarks else ""),
    )
    return passed, lines


CONV_ID_SAFE_RE = re.compile(r"^[a-zA-Z0-9._-]+$")


def split_attestation_blocks(payload):
    """Split a note payload into individual attestation blocks (handles cat_sort_uniq concatenation)."""
    blocks = []
    current = []
    has_reviewed_sha = False

    for line in payload.splitlines():
        is_new_block = False
        if SUBJECT_RE.match(line) and current:
            is_new_block = True
        elif line.startswith("Signoff-Spec-Version:") and has_reviewed_sha:
            is_new_block = True

        if is_new_block:
            block_text = "\n".join(current).strip()
            if block_text and (
                "Signoff-Spec-Version:" in block_text
                or "Signoff-Status:" in block_text
                or SUBJECT_RE.search(block_text)
            ):
                blocks.append(block_text)
            current = [line]
            has_reviewed_sha = False
        else:
            if "Signoff-Reviewed-Commit-SHA:" in line:
                has_reviewed_sha = True
            current.append(line)

    if current:
        block_text = "\n".join(current).strip()
        if block_text and (
            "Signoff-Spec-Version:" in block_text
            or "Signoff-Status:" in block_text
            or SUBJECT_RE.search(block_text)
        ):
            blocks.append(block_text)

    return blocks if blocks else ([payload.strip()] if payload.strip() else [])


# The one attestation record --audit checks: its trailers, and where it was
# found. `attestation` is the attestation commit, `found_in` the note, and
# `merge` the merge commit whose parent `attestation` is when the record was
# reached through that parent and covers it alone.
AuditRecord = namedtuple("AuditRecord", "trailers attestation found_in merge", defaults=(None, None, None))


def _strongest(found):
    """The record that ranks first (_evidence_rank), the earliest of equals; None of none."""
    return min(found, key=lambda record: _evidence_rank(record.trailers), default=None)


def resolve_audit_record(repo, target):
    """(record, None) for the attestation --audit checks for `target`, or
    (None, lines) saying why there is none.

    The rule is the gate's, so that --audit and head mode speak of the same
    record for the same commit.

    An attestation commit is audited as itself. It is judged the way the gate
    judges one at the tip (own_attestation), and a malformed one fails here:
    no note and no older attestation is audited in its place. Whether it
    records an interview or a skipped one, it is the record that was named.

    Any other commit is covered by an intact attestation in a note on it or on
    its tree, or by a sound attestation commit in its history (commit_evidence).
    Trailers in its own message are not an attestation: anyone can write them,
    and a squash merge copies them there. An interview is audited before a
    skip record wherever the two are found (§5.2), and an interview with a
    transcript digest before one without. A cat_sort_uniq-merged note cannot
    be audited, since its lines no longer say which digest went with which
    byte count.

    A merge that cannot be judged (clean_merge_parents says why) is covered by
    a note on itself or not at all. A clean merge that nothing covers is
    followed into a parent only when exactly one parent is an attestation
    commit, the rule escrow.resolve_snapshot follows; that parent is judged as
    strictly as a named one, and the record says it covers that parent alone.
    """
    nothing = f"FAIL: No signoff attestation found for {target}"
    resolved = git(repo, "rev-parse", f"{target}^{{commit}}", check=False)
    if resolved.returncode != 0:
        return None, [nothing]
    commit = resolved.stdout.strip()
    tree = git(repo, "rev-parse", f"{commit}^{{tree}}", check=False).stdout.strip()

    own = own_attestation(repo, commit)
    if own:
        trailers, _, problems = own
        if problems:
            return None, [f"FAIL: {target} is a malformed attestation commit: " + "; ".join(problems)]
        return AuditRecord(trailers, attestation=commit), None

    in_notes = []
    for note_target, where in ((commit, f"note on commit {commit[:7]}"), (tree, f"note on tree {tree[:7]}")):
        for payload in note_payloads(repo, note_target):
            for block in split_attestation_blocks(payload):
                trailers = parse_trailers(block)
                if not validate_single(trailers) and _anchors(trailers, commit, tree):
                    in_notes.append(AuditRecord(trailers, found_in=where))
    noted = _strongest(in_notes)
    if noted and not is_skip_record(noted.trailers):
        return noted, None
    skip = noted  # a skip record is held back: an interview may lie further on

    parents, error = clean_merge_parents(repo, commit, tree)
    if error:
        return (skip, None) if skip else (None, [error])

    in_history = []
    for _, payload, sha in history_payloads(repo, commit):
        trailers = parse_trailers(payload)
        if validate_single(trailers) or not _earned_anchor(repo, sha, trailers, commit, tree):
            continue
        in_history.append(AuditRecord(trailers, attestation=sha))
        if _evidence_rank(trailers) == (False, False):
            break  # an interview with a transcript digest: nothing ranks above it
    found = _strongest(in_history)
    if found and not is_skip_record(found.trailers):
        return found, None
    skip = skip or found
    if skip:
        return skip, None

    if not parents:
        return None, [nothing]
    parent = _sole_attestation_parent(repo, parents)
    if not parent:
        return None, [
            nothing,
            f"  {commit[:7]} is a merge commit without an attestation of its own, and not exactly one of its "
            "parents is an attestation commit; name the attestation commit to audit",
        ]
    trailers, _, problems = own_attestation(repo, parent)
    if problems:
        return None, [
            f"FAIL: merge commit {commit[:7]} has one attestation-commit parent, {parent[:7]}, and it is malformed: "
            + "; ".join(problems)
        ]
    return AuditRecord(trailers, attestation=parent, merge=commit), None


def extract_attestation_trailers(repo, target):
    """Trailers of the attestation --audit checks for `target`, or None."""
    found, _ = resolve_audit_record(repo, target)
    return found.trailers if found else None


def _sole_attestation_parent(repo, parents):
    """The one of a clean merge's two `parents` that is an attestation commit;
    None when neither is one or both are."""
    attested = [
        parent
        for parent in parents
        if SUBJECT_RE.match(git(repo, "log", "-1", "--format=%B", parent, check=False).stdout)
    ]
    return attested[0] if len(attested) == 1 else None


def _read_prefix(path, nbytes):
    """The first `nbytes` bytes of the file at `path`, or all of it when it
    holds fewer.

    Read in pieces. `nbytes` comes from a commit message or a note, which
    anyone can write, and a single read of that size asks for the memory
    before it finds out that the file is short."""
    pieces, wanted = [], nbytes
    with open(path, "rb") as stream:
        while wanted > 0:
            piece = stream.read(min(wanted, 1 << 20))
            if not piece:
                break
            pieces.append(piece)
            wanted -= len(piece)
    return b"".join(pieces)


def check_audit(repo, target="HEAD", export_path=None):
    """Audit the local transcript against the attestation that covers `target`.

    Which attestation that is, resolve_audit_record decides. The transcript is
    the attested one when its first Signoff-Transcript-Bytes bytes hash to
    Signoff-Transcript-Digest. A file that holds fewer bytes is not, whatever
    the bytes it does hold hash to; one that has grown since is, because a
    session goes on after the signoff. Every report names the record that was
    checked. Returns (passed, lines-to-print)."""
    found, failure = resolve_audit_record(repo, target)
    if not found:
        return False, failure
    trailers = found.trailers
    reviewed = trailers.get("Signoff-Reviewed-Commit-SHA", ["?"])[0]
    status = trailers.get("Signoff-Status", [""])[0]
    skip = status == SKIPPED_STATUS
    through_merge = [
        f"  Attestation of {reviewed[:7]}, reached through one parent of merge commit {found.merge[:7]}; "
        "the other parent is not covered by it"
    ] if found.merge else []
    record = [
        f"  Reviewed commit: {reviewed}",
        *([f"  Attestation: {found.attestation}"] if found.attestation else []),
        *([f"  Found in: {found.found_in}"] if found.found_in else []),
    ]
    # Under the first line of every report but the two notices, whose first line gives the status.
    about = [*through_merge, *([f"  Status: {status} (no interview was held)"] if skip else []), *record]

    if status == "VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST":
        return True, [
            f"[NOTICE] Attestation for {target} verified without transcript digest (status: {status}).",
            *through_merge,
            *record,
        ]
    if skip and trailers.get("Signoff-Transcript-Digest", [""])[0] == "unavailable":
        return True, [
            f"[NOTICE] Attestation for {target} records a skipped interview without a transcript digest (status: {status}).",
            *through_merge,
            *record,
        ]

    conv_id = trailers.get("Signoff-Conversation-ID", [""])[0]
    if (
        not conv_id
        or not CONV_ID_SAFE_RE.match(conv_id)
        or ".." in conv_id
        or conv_id.startswith(".")
    ):
        return False, [f"FAIL: Malformed or unsafe Signoff-Conversation-ID {conv_id!r}", *about]

    expected_digest = trailers.get("Signoff-Transcript-Digest", [""])[0]
    bytes_str = trailers.get("Signoff-Transcript-Bytes", [""])[0]
    harness_id = trailers.get("Signoff-Harness-ID", [""])[0]

    try:
        nbytes = int(bytes_str)
        if nbytes < 0:
            raise ValueError()
    except (ValueError, TypeError):
        return False, [f"FAIL: Malformed Signoff-Transcript-Bytes {bytes_str!r}", *about]

    # Resolve transcript path
    if os.environ.get("GIT_SIGNOFF_TRANSCRIPT_FILE"):
        transcript_path = Path(os.environ["GIT_SIGNOFF_TRANSCRIPT_FILE"])
    else:
        home_dir = Path(os.environ.get("HOME") or os.environ.get("USERPROFILE") or Path.home())
        if harness_id == "claude-code":
            proc = git(repo, "rev-parse", "--show-toplevel", check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                root = proc.stdout.strip()
            else:
                proc_common = git(repo, "rev-parse", "--git-common-dir", check=False)
                if proc_common.returncode == 0 and proc_common.stdout.strip():
                    root = proc_common.stdout.strip()
                else:
                    root = os.path.abspath(repo)
            try:
                root = str(Path(root).resolve())
            except Exception:
                pass
            slug = root.replace("/", "-")
            transcript_path = home_dir / ".claude" / "projects" / slug / f"{conv_id}.jsonl"
            if not transcript_path.is_file():
                proc_common = git(repo, "rev-parse", "--git-common-dir", check=False)
                if proc_common.returncode == 0 and proc_common.stdout.strip():
                    common_dir = proc_common.stdout.strip()
                    main_root = os.path.abspath(os.path.join(root, common_dir, os.pardir))
                    try:
                        main_root = str(Path(main_root).resolve())
                    except Exception:
                        pass
                    fallback_slug = main_root.replace("/", "-")
                    fallback_path = home_dir / ".claude" / "projects" / fallback_slug / f"{conv_id}.jsonl"
                    if fallback_path.is_file():
                        transcript_path = fallback_path
        elif harness_id == "antigravity-cli":
            transcript_path = (
                home_dir
                / ".gemini"
                / "antigravity-cli"
                / "brain"
                / conv_id
                / ".system_generated"
                / "logs"
                / "transcript.jsonl"
            )
        elif harness_id == "codex-cli":
            base = os.environ.get("CODEX_HOME") or os.path.join(str(home_dir), ".codex")
            sessions_dir = os.path.join(base, "sessions")
            escaped_sid = glob.escape(conv_id)
            pattern = os.path.join(glob.escape(sessions_dir), "**", f"rollout-*-{escaped_sid}.jsonl")
            try:
                matches = glob.glob(pattern, recursive=True)
                if matches:
                    newest = max(matches, key=lambda p: (os.path.getmtime(p), p))
                    transcript_path = Path(newest)
                else:
                    transcript_path = Path(sessions_dir) / f"rollout-*-{conv_id}.jsonl"
            except OSError:
                transcript_path = Path(sessions_dir) / f"rollout-*-{conv_id}.jsonl"
        elif harness_id == "generic-file":
            candidate = Path(conv_id)
            if candidate.is_file():
                transcript_path = candidate
            else:
                return False, [
                    "FAIL: For generic-file harnesses, the conversation ID is not a local file path. "
                    "Please set GIT_SIGNOFF_TRANSCRIPT_FILE=<path/to/transcript.jsonl> to audit.",
                    *about,
                ]
        else:
            return False, [f"FAIL: Unsupported or unknown harness {harness_id!r}", *about]

    if not transcript_path.is_file():
        return False, [f"FAIL: Transcript file not found at {transcript_path}", *about]

    # The length is checked on the bytes that were read, before anything is
    # hashed or exported: the digest of a shorter file may well be the trailer's.
    raw_bytes = _read_prefix(transcript_path, nbytes)
    if len(raw_bytes) != nbytes:
        return False, [
            f"❌ MISMATCH: Transcript at {transcript_path} holds {len(raw_bytes)} bytes, fewer than the {nbytes} the "
            "attestation records (Signoff-Transcript-Bytes)",
            *about,
        ]
    actual_digest = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"

    if actual_digest != expected_digest:
        return False, [
            f"❌ MISMATCH: Transcript SHA-256 {actual_digest} does not match trailer {expected_digest}",
            *about,
        ]

    if export_path:
        export_file = Path(export_path)
        export_file.parent.mkdir(parents=True, exist_ok=True)
        export_file.write_bytes(raw_bytes)

    lines = [
        f"✅ VALID MATCH: Transcript SHA-256 matches {expected_digest}",
        *about,
        f"  Harness: {harness_id}",
        f"  Conversation ID: {conv_id}",
        f"  Bytes verified: {len(raw_bytes)}",
    ]
    if export_path:
        lines.append(f"  Exported snapshot to: {export_path}")
    return True, lines


def _pin_version(tag):
    """(major, minor) of a verify-v* tag name, or None."""
    m = PIN_TAG_RE.match(tag if tag.startswith("refs/tags/") else f"refs/tags/{tag}")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2) or 0)


def newest_upstream_pin(remote=None, timeout=10):
    """Newest verify-v* pin published at `remote`, as a tag name, or None on any
    failure (offline, proxy refusal, timeout, unparseable output)."""
    remote = remote or os.environ.get("GIT_SIGNOFF_PIN_REMOTE") or PIN_REMOTE
    try:
        proc = subprocess.run(
            ["git", "ls-remote", "--tags", "--refs", remote, "refs/tags/verify-v*"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    best = None
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        version = _pin_version(parts[1])
        if version and (best is None or version > best[0]):
            best = (version, parts[1].rsplit("/", 1)[1])
    return best[1] if best else None


def stale_pin_warning(remote=None):
    """One warning line when a newer verify-v* pin than VERIFIER_PIN exists
    upstream, else None. Skipped when GIT_SIGNOFF_NO_UPDATE_CHECK=1."""
    if os.environ.get("GIT_SIGNOFF_NO_UPDATE_CHECK", "").strip() == "1":
        return None
    newest = newest_upstream_pin(remote)
    if newest is None:
        return None
    mine = _pin_version(VERIFIER_PIN)
    theirs = _pin_version(newest)
    if mine and theirs and theirs > mine:
        return f"warning: verifier pin {VERIFIER_PIN} is behind {newest}; see verify/README.md"
    return None


def main(argv=None):
    p = argparse.ArgumentParser(description="Verify Git Signoff Attestations (GSA v1.0)")
    p.add_argument("--repo", default=".", help="repository to verify")
    p.add_argument("--mode", choices=("head", "history"), default="head")
    p.add_argument("--target", default="HEAD", help="commit (head mode) or ref (history mode)")
    p.add_argument("--require", type=int, default=1, help="history mode: minimum valid attestations")
    p.add_argument(
        "--scan-refs",
        nargs="+",
        default=[],
        metavar="REF",
        help="head mode: also consider sound attestation commits reachable from these refs (e.g. the merged "
        "pull request's refs/remotes/pull/N/head); a tree match proves the same code state was attested",
    )
    p.add_argument(
        "--base",
        default=None,
        metavar="REV",
        help="head mode: history that needs no attestation of its own, such as the pull request's target branch or "
        "the branch tip before a push. A merge commit passes when each parent is attested as a commit, already part "
        "of it, or (the first parent) an ancestor of the second. REV is a commit id, HEAD or a branch (with ^ or ~); "
        "a name starting with refs/ is that exact ref, and a tag is named in full (refs/tags/NAME)",
    )
    p.add_argument(
        "--interview",
        choices=("required", "optional"),
        default="optional",
        help="whether a skip record, a human's recorded decision to sign off without an interview (status "
        f"{SKIPPED_STATUS}), satisfies the check: 'optional' (default) accepts both interview attestations and "
        "skip records, reporting which was found; 'required' accepts interview attestations only",
    )
    p.add_argument("--version", action="version", version=f"verify_signoff.py {VERIFIER_PIN}")
    p.add_argument(
        "--audit",
        nargs="?",
        const="HEAD",
        default=None,
        metavar="COMMIT",
        help="audit local transcript against signoff trailers",
    )
    p.add_argument(
        "--export",
        default=None,
        metavar="PATH",
        help="export audited transcript snapshot to path (requires --audit)",
    )
    args = p.parse_args(argv)

    if args.export and args.audit is None:
        p.error("--export requires --audit")

    fetched = git(args.repo, "fetch", "origin", f"+{NOTES_REF}:{NOTES_FETCH_REF}", check=False)
    stale = stale_pin_warning()
    if stale:
        print(stale, file=sys.stderr)  # visible in CI logs; stdout stays the verdict

    if args.audit is not None:
        ok, lines = check_audit(args.repo, target=args.audit, export_path=args.export)
        if not ok and fetched.returncode != 0:
            err = fetched.stderr.strip()
            if err and "couldn't find remote ref" not in err:
                lines.append(f"  warning: origin notes fetch failed ({err.splitlines()[-1]})")
        print("\n".join(lines))
        return 0 if ok else 1

    allow_skipped = args.interview == "optional"
    if args.mode == "head":
        ok, lines = check_head(args.repo, args.target, tuple(args.scan_refs), base=args.base, allow_skipped=allow_skipped)
    else:
        ok, lines = check_history(args.repo, args.target, args.require, allow_skipped=allow_skipped)
    if not ok and fetched.returncode != 0:
        # A failed notes fetch turns "attested, note unreachable" into the same
        # message as "never attested", sending the reader to re-run an interview
        # instead of at the network. Name the real cause — but stay quiet about
        # a remote that simply has no notes ref yet, which is the normal state
        # for a first-time adopter and not a fault.
        err = fetched.stderr.strip()
        if err and "couldn't find remote ref" not in err:
            lines.append(f"  warning: origin notes fetch failed ({err.splitlines()[-1]})")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
