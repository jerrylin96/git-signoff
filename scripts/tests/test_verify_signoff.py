"""Tests for skills/git-signoff/verify_signoff.py (the badge-backing CI verifier).

Covers: PR-gate head mode (attestation tip, missing attestation, integrity
failure), tree-SHA fallback via notes after a squash merge, history mode
counting/validation/dedup, and an end-to-end run against this repository.
"""

import importlib.util
import os
import subprocess
import sys

import pytest
from helpers import commit_file, git, init_repo

_SPEC = importlib.util.spec_from_file_location(
    "verify_signoff",
    os.path.join(os.path.dirname(__file__), "..", "..", "skills", "git-signoff", "verify_signoff.py"),
)
verify_signoff = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(verify_signoff)


def attestation_message(reviewed_sha, tree_sha, spec_version="1.0"):
    version = f"Signoff-Spec-Version: {spec_version}\n" if spec_version else ""
    return (
        f"[SIGNOFF {reviewed_sha[:7]}]: human comprehension and risk attestation\n"
        "\n"
        f"{version}"
        "Signoff-Status: VERIFIED_BY_HUMAN\n"
        f"Signoff-Reviewed-Commit-SHA: {reviewed_sha}\n"
        f"Signoff-Reviewed-Tree-SHA: {tree_sha}\n"
        "Signoff-Transcript-Digest: sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n"
        "Signoff-Verified-By: tester@example.com\n"
    )


@pytest.fixture
def repo(tmp_path):
    r = init_repo(tmp_path / "repo")
    commit_file(r, "a.txt", "hello", "initial commit")
    return r


def attest_head(repo, message=None):
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        message or attestation_message(reviewed, tree),
    )
    return reviewed, tree


def test_head_mode_passes_on_attestation_tip(repo):
    reviewed, _ = attest_head(repo)
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert ok
    assert reviewed[:7] in "\n".join(lines)


def test_head_mode_fails_without_attestation(repo):
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert "FAIL" in lines[0]


def test_head_mode_fails_when_attestation_does_not_attest_parent(repo):
    bogus = "0" * 40
    attest_head(repo, attestation_message(bogus, "1" * 40))
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert "does not attest its parent" in lines[0]


def test_head_mode_fails_on_non_empty_attestation_commit(repo):
    # Valid trailers attesting the parent, but the commit also smuggles a
    # file change the interview never covered — must fail the PR gate.
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    (repo / "smuggled.txt").write_text("unreviewed change")
    git(repo, "add", "smuggled.txt")
    git(repo, "commit", "-q", "-m", attestation_message(reviewed, tree))
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert "not empty" in lines[0]


def test_head_mode_fails_when_attestation_tree_mismatches_parent(repo):
    # Empty commit attesting the right parent commit but the wrong tree.
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    attest_head(repo, attestation_message(reviewed, "1" * 40))
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert "parent's tree" in lines[0]


def test_head_mode_fails_on_unsupported_spec_version(repo):
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    attest_head(repo, attestation_message(reviewed, tree, spec_version="2.0"))
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert "Signoff-Spec-Version" in lines[0]


def test_head_mode_tree_fallback_via_note_after_squash(repo, tmp_path):
    reviewed, tree = attest_head(repo)
    payload = attestation_message(reviewed, tree)
    # Squash-merge shape: a new commit with the same tree, different SHA,
    # attestation commit absent; only the note on the tree survives.
    squashed = init_repo(tmp_path / "squashed")
    commit_file(squashed, "a.txt", "hello", "squash-merged")
    assert git(squashed, "rev-parse", "HEAD^{tree}").stdout.strip() == tree
    git(squashed, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, "HEAD^{tree}")
    ok, lines = verify_signoff.check_head(str(squashed), "HEAD")
    assert ok
    assert "note on tree" in lines[0]


def test_history_mode_counts_valid_and_reports_invalid(repo):
    attest_head(repo)
    commit_file(repo, "b.txt", "x", "more work")
    # Pre-spec attestation (no Signoff-Spec-Version): reported, not counted.
    attest_head(repo, attestation_message("2" * 40, "3" * 40, spec_version=None))
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    text = "\n".join(lines)
    assert ok
    assert "1 valid attestation(s)" in lines[0]
    assert "missing Signoff-Spec-Version" in text
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=2)
    assert not ok


def test_history_mode_dedupes_note_and_commit_payloads(repo):
    reviewed, tree = attest_head(repo)
    payload = attestation_message(reviewed, tree)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, reviewed)
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    assert ok
    assert "1 valid attestation(s)" in lines[0]


def test_history_mode_invalid_copy_does_not_shadow_the_valid_original(repo):
    """verify-v1.6: dedup by reviewed commit lets only a *valid* payload claim
    the key. A cherry-picked copy of an attestation commit (parent is main's
    tip, not the commit it names) is listed first by `git log`; before, it
    claimed the key and the sound original reachable through the merge was
    skipped unjudged, so the badge reported zero attestations."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    reviewed, _ = attest_head(repo)
    attestation = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "c.txt", "main work", "advance main")
    git(repo, "cherry-pick", "--allow-empty", attestation)  # invalid copy: parent is c.txt's commit
    git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")  # original stays reachable
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    text = "\n".join(lines)
    assert ok, text
    assert "1 valid attestation(s)" in lines[0]
    assert f"reviewed={reviewed[:7]}" in text
    # the invalid copy is still reported — once — not hidden by the valid one
    assert text.count("not the declared reviewed commit") == 1


def test_history_mode_invalid_copy_does_not_shadow_the_note_on_the_reachable_commit(repo):
    """The note variant of the shadowing fix: a note published for F, and an
    attestation commit naming F whose parent is main's tip (invalid), listed
    first; F itself reachable through the merge. The invalid commit is
    reported; the note is judged on its own and counts."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), reviewed)
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "c.txt", "main work", "advance main")
    git(repo, "commit", "-q", "--allow-empty", "-m", attestation_message(reviewed, tree))  # parent is not F
    git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")  # F reachable
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    text = "\n".join(lines)
    assert ok, text
    assert "1 valid attestation(s)" in lines[0]
    assert "not the declared reviewed commit" in text
    assert f"valid (note on {reviewed[:7]})" in text


def test_history_mode_rebased_branch_carries_neither_the_commit_nor_its_note(repo):
    """After a rebase onto an advanced base, neither F nor its tree is in the
    branch's history. The rebased attestation commit is invalid (parent
    rewritten) and the note published for F hangs on an object outside this
    history: both are reported, neither counts. The code state changed; the
    interview has to be re-run (verify/README.md, rebase merge)."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    reviewed, tree = attest_head(repo)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), reviewed)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), tree)
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "c.txt", "main work", "advance main")
    git(repo, "checkout", "-q", "feature")
    git(repo, "rebase", "-q", "main")
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    text = "\n".join(lines)
    assert not ok, text
    assert "0 valid attestation(s)" in lines[0]
    assert "not the declared reviewed commit" in text
    assert f"skipped (note on {reviewed[:7]}): object not in HEAD history" in text
    assert f"skipped (note on {tree[:7]}): object not in HEAD history" in text
    assert not [line for line in lines if line.startswith("  valid (")]


def test_history_mode_rejects_a_note_git_copied_onto_the_rebased_commit(repo):
    """Regression (external review of 2ee9b73): with `notes.rewriteRef` set, git
    copies a commit's note onto its rewrite during a rebase. The copied note
    hangs on a commit that *is* in main's history after the fast-forward, but
    its trailers still name the pre-rebase commit and tree, neither of which
    main carries. Reachability of the attachment is not evidence; the note has
    to describe the object it hangs on, as in head mode."""
    git(repo, "config", "notes.rewriteRef", "refs/notes/signoff")
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    reviewed, tree = attest_head(repo)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), reviewed)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), tree)
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "c.txt", "main work", "advance main")
    git(repo, "checkout", "-q", "feature")
    git(repo, "rebase", "-q", "main")
    rewritten = git(repo, "rev-parse", "HEAD~1").stdout.strip()  # the rebased feature commit, below the rebased attestation
    assert rewritten != reviewed
    assert git(repo, "notes", "--ref=refs/notes/signoff", "show", rewritten).stdout, "git copied the note onto the rewrite"
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--ff-only", "feature")
    ok, lines = verify_signoff.check_history(str(repo), "main", require=1)
    text = "\n".join(lines)
    assert not ok, text
    assert "0 valid attestation(s)" in lines[0]
    assert f"invalid (note on {rewritten[:7]}): attests commit {reviewed[:7]} / tree {tree[:7]}, not the object it is attached to ({rewritten[:7]})" in text
    assert f"skipped (note on {reviewed[:7]})" in text and f"skipped (note on {tree[:7]})" in text
    assert not [line for line in lines if line.startswith("  valid (")]
    # head mode agrees, for its own reason: the rebased attestation commit does not attest its parent
    ok, lines = verify_signoff.check_head(str(repo), "main")
    assert not ok


def test_history_mode_ignores_notes_published_for_an_abandoned_branch(repo):
    """Regression (found in the signoff interview of verify-v1.6): a feature
    branch is attested, its notes are published (they survive the branch's
    deletion — that is what notes are for), and the branch is abandoned. main
    has never carried an attestation; its badge must not go green on those
    notes. Before, check_history counted every note in the notes ref."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    reviewed, tree = attest_head(repo)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), reviewed)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), tree)
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-D", "feature")
    assert git(repo, "notes", "--ref=refs/notes/signoff", "show", reviewed).stdout  # the notes survived
    ok, lines = verify_signoff.check_history(str(repo), "main", require=1)
    text = "\n".join(lines)
    assert not ok, text
    assert "0 valid attestation(s)" in lines[0]
    assert f"skipped (note on {reviewed[:7]}): object not in main history" in text
    assert f"skipped (note on {tree[:7]}): object not in main history" in text
    assert not [line for line in lines if line.startswith("  valid (")]


def test_history_mode_keeps_squash_and_rebase_merge_evidence(repo):
    """The legitimate cases the reachability rule must not break: a squash
    merge and a rebase merge onto an unchanged base drop the attestation
    commit and the reviewed commit, but the merged tip has the attested tree,
    and the note on that tree hangs on an object in main's history."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    reviewed, tree = attest_head(repo)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), reviewed)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), tree)
    main_tip = git(repo, "rev-parse", "main").stdout.strip()

    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "feature")
    git(repo, "commit", "-q", "-m", "squash: feature")
    assert git(repo, "rev-parse", "HEAD^{tree}").stdout.strip() == tree
    ok, lines = verify_signoff.check_history(str(repo), "main", require=1)
    text = "\n".join(lines)
    assert ok, text
    assert f"valid (note on {tree[:7]})" in text
    assert f"skipped (note on {reviewed[:7]})" in text  # the reviewed commit itself is not in main

    # rebase merge: GitHub rewrites the commit even onto an unchanged base
    # (a plain cherry-pick here would reproduce the identical object)
    rebased = git(repo, "commit-tree", tree, "-p", main_tip, "-m", "add b.txt (rebased by the merge)").stdout.strip()
    git(repo, "update-ref", "refs/heads/main", rebased)
    git(repo, "reset", "-q", "--hard", "main")
    assert git(repo, "rev-parse", "HEAD^{tree}").stdout.strip() == tree
    assert rebased != reviewed
    ok, lines = verify_signoff.check_history(str(repo), "main", require=1)
    assert ok, lines
    assert f"valid (note on {tree[:7]})" in "\n".join(lines)


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _recent_attestations_in_local_main():
    """True when a full-history main (local `main` or `origin/main`) carrying
    the 2026-08 attestations is available. False on shallow clones and on
    checkouts without main, where the live-repo test skips; CI fetches full
    history so it runs there (see CONTRIBUTING.md)."""
    for ref in ("main", "origin/main"):
        proc = subprocess.run(
            ["git", "log", "--format=%s", r"--grep=^\[SIGNOFF ", ref],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and "[SIGNOFF 979cb45]" in proc.stdout:
            return True
    return False


@pytest.mark.skipif(
    not _recent_attestations_in_local_main(),
    reason="shallow clone or stale local main",
)
def test_end_to_end_against_this_repo():
    """History mode passes on main; head mode passes on an attestation tip."""
    ref = "main" if subprocess.run(["git", "rev-parse", "-q", "--verify", "main"], cwd=REPO_ROOT, capture_output=True).returncode == 0 else "origin/main"
    ok, lines = verify_signoff.check_history(REPO_ROOT, ref, require=1)
    assert ok, lines
    ok, lines = verify_signoff.check_head(REPO_ROOT, "5bec5ee")
    assert ok, lines


def test_verifier_never_overwrites_unpushed_local_notes(repo, tmp_path):
    """Regression: main() used to fetch origin into refs/notes/signoff with a
    force refspec, destroying attestation notes not yet pushed — the failure
    gsa-core §2.5 warns about, hit in practice while dogfooding. Origin's
    notes must land in the verifier's own mirror instead."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    git(repo, "remote", "add", "origin", str(origin))

    reviewed, tree = attest_head(repo)
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")

    payload = attestation_message(reviewed, tree)
    # Note on the commit: pushed, so origin knows about it.
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, reviewed)
    git(repo, "push", "-q", "origin", "refs/notes/signoff")
    # Note on the tree: local only — the record a force-fetch would erase.
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, tree)

    before = git(repo, "rev-parse", "refs/notes/signoff").stdout.strip()
    assert verify_signoff.main(["--repo", str(repo), "--target", "HEAD"]) == 0

    after = git(repo, "rev-parse", "refs/notes/signoff", check=False).stdout.strip()
    assert after == before, "verifier moved refs/notes/signoff"
    shown = git(repo, "notes", "--ref=refs/notes/signoff", "show", tree, check=False)
    assert shown.returncode == 0 and "Signoff-Spec-Version" in shown.stdout, (
        "un-pushed local note was destroyed by the verifier"
    )


def test_head_mode_verifies_an_unpushed_local_note(repo, tmp_path):
    """A note that exists only locally still satisfies the §5.1 lookup."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    git(repo, "remote", "add", "origin", str(origin))

    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(
        repo,
        "notes",
        "--ref=refs/notes/signoff",
        "add",
        "-m",
        attestation_message(reviewed, tree),
        reviewed,
    )

    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert ok, lines
    assert "note on commit" in lines[0]


def test_failed_notes_fetch_is_named_on_failure(repo, tmp_path, capsys):
    """A failing notes fetch must not masquerade as 'never attested'."""
    git(repo, "remote", "add", "origin", str(tmp_path / "nope.git"))
    assert verify_signoff.main(["--repo", str(repo), "--target", "HEAD"]) == 1
    out = capsys.readouterr().out
    assert "no valid attestation" in out
    assert "origin notes fetch failed" in out


def test_remote_without_notes_ref_stays_quiet(repo, tmp_path, capsys):
    """A remote that simply has no notes ref yet is the normal first-adopter
    state, not a fault — no warning for it."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    assert verify_signoff.main(["--repo", str(repo), "--target", "HEAD"]) == 1
    out = capsys.readouterr().out
    assert "no valid attestation" in out
    assert "fetch failed" not in out


def test_no_warning_when_verification_passes(repo, tmp_path, capsys):
    """The warning is a failure diagnostic, not a general nag."""
    git(repo, "remote", "add", "origin", str(tmp_path / "nope.git"))
    attest_head(repo)
    assert verify_signoff.main(["--repo", str(repo), "--target", "HEAD"]) == 0
    assert "fetch failed" not in capsys.readouterr().out


def test_head_mode_passes_on_clean_2_parent_merge_with_attested_pr_head(repo):
    before = git(repo, "rev-parse", "HEAD").stdout.strip()  # main's tip before the merge is pushed
    git(repo, "checkout", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    attest_head(repo)
    pr_head = git(repo, "rev-parse", "HEAD").stdout.strip()

    git(repo, "checkout", "main")
    git(repo, "merge", "--no-ff", "-m", "Merge pull request #1 from feature", "feature")

    merge_commit = git(repo, "rev-parse", "HEAD").stdout.strip()
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", base=before)
    assert ok, lines
    assert lines[0] == (
        f"PASS: merge commit {merge_commit[:7]} is a clean merge of "
        f"{before[:7]} (in base {before[:7]}) and {pr_head[:7]} (attested)"
    )
    assert lines[1].startswith(f"  PASS: {pr_head[:7]} is a valid attestation of its parent")


def test_head_mode_passes_on_clean_2_parent_merge_with_attested_pr_head_via_notes(repo):
    before = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    pr_head = git(repo, "rev-parse", "HEAD").stdout.strip()
    pr_tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    payload = attestation_message(pr_head, pr_tree)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, pr_head)

    git(repo, "checkout", "main")
    git(repo, "merge", "--no-ff", "-m", "Merge pull request #1 from feature", "feature")

    merge_commit = git(repo, "rev-parse", "HEAD").stdout.strip()
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", base=before)
    assert ok, lines
    assert f"PASS: merge commit {merge_commit[:7]} is a clean merge of" in lines[0]
    assert f"and {pr_head[:7]} (attested)" in lines[0]
    assert f"PASS: {pr_head[:7]} attested via note on commit" in lines[1]


def test_head_mode_fails_on_merge_with_unattested_pr_head(repo):
    before = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-b", "feature")
    commit_file(repo, "b.txt", "un-attested feature work", "add b.txt")
    pr_head = git(repo, "rev-parse", "HEAD").stdout.strip()

    git(repo, "checkout", "main")
    git(repo, "merge", "--no-ff", "-m", "Merge pull request #1 from feature", "feature")

    merge_commit = git(repo, "rev-parse", "HEAD").stdout.strip()
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", base=before)
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {merge_commit[:7]} parent {pr_head[:7]} is neither attested nor part of base {before[:7]}"
    )
    assert "Run /git-signoff" in "\n".join(lines)


def test_head_mode_fails_on_dirty_conflict_resolved_merge(repo):
    git(repo, "checkout", "-b", "feature")
    commit_file(repo, "b.txt", "feature content", "feature edit")
    attest_head(repo)

    git(repo, "checkout", "main")
    commit_file(repo, "c.txt", "main content", "main edit")

    git(repo, "merge", "--no-ff", "--no-commit", "feature")
    # Smuggle an unreviewed file modification into the merge commit
    (repo / "smuggled_in_merge.txt").write_text("unreviewed")
    git(repo, "add", "smuggled_in_merge.txt")
    git(repo, "commit", "-m", "Dirty merge with smuggled file")

    merge_commit = git(repo, "rev-parse", "HEAD").stdout.strip()
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert f"FAIL: merge commit {merge_commit[:7]} tree does not match clean 3-way merge" in lines[0]


def test_head_mode_fails_on_a_merge_that_committed_its_conflict_as_is(repo):
    """git merge-tree names a tree even when the merge conflicts: the one with
    the conflict markers written into the files. A commit carrying exactly that
    tree would match it, so a merge that does not resolve cleanly fails on the
    merge calculation's own verdict, before any tree is compared."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "a.txt", "feature's version", "feature edit")
    attest_head(repo)
    feature = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "a.txt", "main's version", "main edit")
    main_tip = git(repo, "rev-parse", "HEAD").stdout.strip()
    conflicted = git(repo, "merge-tree", "--write-tree", main_tip, feature, check=False)
    assert conflicted.returncode == 1
    marked_up_tree = conflicted.stdout.splitlines()[0]
    merge_commit = git(
        repo, "commit-tree", "-p", main_tip, "-p", feature, "-m", "merge, markers and all", marked_up_tree
    ).stdout.strip()

    ok, lines = verify_signoff.check_head(str(repo), merge_commit, base=main_tip)
    assert not ok
    assert lines == [
        f"FAIL: merge commit {merge_commit[:7]} failed clean 3-way merge calculation "
        f"between {main_tip[:7]} and {feature[:7]}"
    ]


def _git_without_merge_tree(repo, tmp_path, monkeypatch):
    """Put a `git` first on PATH that refuses `merge-tree --write-tree` the way
    Git before 2.38 does, and passes everything else to the real one."""
    bindir = tmp_path / "old_git_bin"
    bindir.mkdir()
    shim = bindir / "git"
    real_git = subprocess.run(["sh", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
    shim.write_text(
        "#!/bin/sh\n"
        'case " $* " in\n'
        '  *" merge-tree --write-tree "*) echo "fatal: unknown rev --write-tree" >&2; exit 128 ;;\n'
        "esac\n"
        f'exec "{real_git}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    refused = subprocess.run(["git", "merge-tree", "--write-tree", "HEAD", "HEAD"], cwd=repo, capture_output=True)
    assert refused.returncode == 128, "the stand-in git is not the one being run"


def test_head_mode_says_what_it_needs_when_git_cannot_compute_the_merge(repo, tmp_path, monkeypatch):
    """Stock Ubuntu 22.04 ships Git 2.34, whose merge-tree takes three trees and
    knows no --write-tree. No merge commit can be checked there. The failure
    has to say so: "failed clean 3-way merge" is what a conflict gets, and it
    would send the reader looking for a conflict that is not there."""
    before = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    attest_head(repo)
    pr_head = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge pull request #1 from feature", "feature")
    merge_commit = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert verify_signoff.check_head(str(repo), "HEAD", base=before)[0]

    _git_without_merge_tree(repo, tmp_path, monkeypatch)

    ok, lines = verify_signoff.check_head(str(repo), "HEAD", base=before)
    assert not ok
    assert lines == [
        f"FAIL: merge commit {merge_commit[:7]} could not be checked: git merge-tree --write-tree failed for "
        f"{before[:7]} and {pr_head[:7]} (fatal: unknown rev --write-tree). It needs Git 2.38 or newer and the "
        "full history of both parents."
    ]


def test_head_mode_fails_on_redundant_merge_where_pr_head_is_ancestor(repo):
    commit_file(repo, "b.txt", "b", "commit b")
    p1 = git(repo, "rev-parse", "HEAD").stdout.strip()
    p2 = git(repo, "rev-parse", "HEAD~1").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    merge_commit = git(
        repo, "commit-tree", "-p", p1, "-p", p2, "-m", "Redundant merge", tree
    ).stdout.strip()
    git(repo, "update-ref", "HEAD", merge_commit)

    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {merge_commit[:7]} second parent {p2[:7]} is already an ancestor of "
        f"first parent {p1[:7]} (a redundant merge)"
    )


def test_head_mode_fails_on_octopus_merge(repo):
    git(repo, "checkout", "-b", "branch1")
    commit_file(repo, "b1.txt", "1", "branch 1")
    attest_head(repo)

    git(repo, "checkout", "main")
    git(repo, "checkout", "-b", "branch2")
    commit_file(repo, "b2.txt", "2", "branch 2")
    attest_head(repo)

    git(repo, "checkout", "main")
    commit_file(repo, "m.txt", "m", "main edit")
    git(repo, "merge", "branch1", "branch2", "-m", "Octopus merge")

    merge_commit = git(repo, "rev-parse", "HEAD").stdout.strip()
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert f"FAIL: merge commit {merge_commit[:7]} is an octopus merge with 3 parents" in lines[0]


# --- Merge parents: attested, or already part of the base (verify-v1.8) ---
#
# A merge commit does not say which of its parents was the protected branch.
# A pull-request merge records the reviewed branch second; `git merge main` on
# a feature branch and GitHub's "Update branch" record it first. Until
# verify-v1.8 head mode trusted the first parent by position.


def _sha(repo, rev="HEAD"):
    return git(repo, "rev-parse", rev).stdout.strip()


def _branch_with_work(repo, name, start="main", attested=True):
    """Cut `name` from `start`, add one commit, optionally attest it. Returns the tip."""
    git(repo, "checkout", "-q", "-b", name, start)
    commit_file(repo, f"{name}.txt", f"{name} work", f"work on {name}")
    if attested:
        attest_head(repo)
    return _sha(repo)


def _merge(repo, onto, other, message="merge"):
    """`git merge --no-ff other` on `onto`: the parents are [onto's tip, other's tip]."""
    git(repo, "checkout", "-q", onto)
    git(repo, "merge", "-q", "--no-ff", "-m", message, other)
    return _sha(repo)


def _advance_main(repo):
    """One more commit on main, so a branch cut before it is no longer up to
    date and main's tip is not an ancestor of that branch. Returns main's tip."""
    git(repo, "checkout", "-q", "main")
    return commit_file(repo, "main-moved.txt", "main moved on", "main advances")


def test_head_mode_fails_when_the_protected_branch_is_merged_into_unreviewed_work(repo):
    """The bypass: [unreviewed tip, main tip]. main's tip is an attested
    pull-request merge, so judging only the second parent passed a branch that
    nobody reviewed. The pull-request gate verifies exactly this commit."""
    unreviewed = _branch_with_work(repo, "feature", attested=False)
    _branch_with_work(repo, "other", attested=True)
    main_tip = _merge(repo, "main", "other", "Merge pull request #1")
    ok, lines = verify_signoff.check_head(str(repo), main_tip, base=f"{main_tip}^1")
    assert ok, lines  # the side that used to carry the unreviewed branch through

    updated = _merge(repo, "feature", "main", "Merge branch 'main' into feature")
    assert git(repo, "log", "-1", "--format=%P", updated).stdout.split() == [unreviewed, main_tip]

    ok, lines = verify_signoff.check_head(str(repo), updated, base="main")
    assert not ok
    assert lines[0] == f"FAIL: merge commit {updated[:7]} parent {unreviewed[:7]} is neither attested nor part of base main"
    assert f"no valid attestation covers commit {unreviewed[:7]}" in lines[1]

    ok, lines = verify_signoff.check_head(str(repo), updated)
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {updated[:7]} parent {unreviewed[:7]} is not attested, and no trusted base was given (--base)"
    )


def test_head_mode_passes_when_the_protected_branch_is_merged_into_attested_work(repo):
    """Sign off, the base advances, "Update branch": no new interview. main's
    own unattested commit is not this pull request's to answer for."""
    attested = _branch_with_work(repo, "feature", attested=True)
    git(repo, "checkout", "-q", "main")
    main_tip = commit_file(repo, "main.txt", "direct", "direct commit on main")
    updated = _merge(repo, "feature", "main", "Merge branch 'main' into feature")

    ok, lines = verify_signoff.check_head(str(repo), updated, base="main")
    assert ok, lines
    assert lines[0] == (
        f"PASS: merge commit {updated[:7]} is a clean merge of {attested[:7]} (attested) and {main_tip[:7]} (in base main)"
    )
    assert lines[1].startswith(f"  PASS: {attested[:7]} is a valid attestation of its parent")

    ok, lines = verify_signoff.check_head(str(repo), updated)
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {updated[:7]} parent {main_tip[:7]} is not attested, and no trusted base was given (--base)"
    )


def test_head_mode_passes_a_merge_onto_an_ancestor_of_the_attested_branch(repo):
    """`git merge --no-ff sub` on a branch that has not moved since `sub` was
    cut: the first parent is an ancestor of the second, so the merge is the
    second parent's tree and history plus one commit. The first parent needs
    nothing of its own; whatever accounts for the second accounts for it."""
    git(repo, "checkout", "-q", "-b", "feature")
    in_progress = commit_file(repo, "w.txt", "work in progress", "work in progress, reviewed later with the rest")
    _branch_with_work(repo, "sub", start="feature", attested=True)
    attested = _sha(repo)
    merged = _merge(repo, "feature", "sub")
    assert git(repo, "log", "-1", "--format=%P", merged).stdout.split() == [in_progress, attested]
    assert _sha(repo, f"{merged}^{{tree}}") == _sha(repo, f"{attested}^{{tree}}")

    ok, lines = verify_signoff.check_head(str(repo), merged, base="main")
    assert ok, lines
    assert lines[0] == (
        f"PASS: merge commit {merged[:7]} is a clean merge of {in_progress[:7]} "
        f"(an ancestor of {attested[:7]}) and {attested[:7]} (attested)"
    )
    ok, lines = verify_signoff.check_head(str(repo), merged)  # no base is needed to see it
    assert ok, lines


def test_head_mode_a_merge_onto_an_ancestor_still_needs_the_merged_branch_attested(repo):
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "w.txt", "work in progress", "work in progress")
    unreviewed = _branch_with_work(repo, "sub", start="feature", attested=False)
    merged = _merge(repo, "feature", "sub")
    ok, lines = verify_signoff.check_head(str(repo), merged, base="main")
    assert not ok
    assert lines[0] == f"FAIL: merge commit {merged[:7]} parent {unreviewed[:7]} is neither attested nor part of base main"


def test_head_mode_a_pull_request_merge_of_an_up_to_date_branch_needs_no_base(repo):
    """The pull-request merge of a branch that already contains the target
    branch's tip (what "require branches to be up to date" guarantees) is the
    same shape: main's tip is an ancestor of the attested head."""
    before = _sha(repo, "main")
    pr_head = _branch_with_work(repo, "feature", attested=True)
    merged = _merge(repo, "main", "feature", message="Merge pull request #1")
    ok, lines = verify_signoff.check_head(str(repo), merged)
    assert ok, lines
    assert lines[0] == (
        f"PASS: merge commit {merged[:7]} is a clean merge of {before[:7]} "
        f"(an ancestor of {pr_head[:7]}) and {pr_head[:7]} (attested)"
    )
    # ...while the mirrored merge, an unreviewed branch that pulled main in, has no such excuse
    unreviewed = _branch_with_work(repo, "unreviewed", start=before, attested=False)
    updated = _merge(repo, "unreviewed", "main", message="Merge branch 'main' into unreviewed")
    ok, lines = verify_signoff.check_head(str(repo), updated)
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {updated[:7]} parent {unreviewed[:7]} is not attested, "
        "and no trusted base was given (--base)"
    )


def test_head_mode_without_a_base_needs_both_parents_attested(repo):
    one = _branch_with_work(repo, "one", attested=True)
    two = _branch_with_work(repo, "two", attested=True)
    merged = _merge(repo, "one", "two")
    ok, lines = verify_signoff.check_head(str(repo), merged)
    assert ok, lines
    assert lines[0] == f"PASS: merge commit {merged[:7]} is a clean merge of {one[:7]} (attested) and {two[:7]} (attested)"

    # A pull-request merge has one side nobody attested: the branch it landed
    # on, once that branch has commits the pull request does not contain.
    before = _advance_main(repo)
    on_main = _merge(repo, "main", "one", "Merge pull request #1")
    ok, lines = verify_signoff.check_head(str(repo), on_main)
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {on_main[:7]} parent {before[:7]} is not attested, and no trusted base was given (--base)"
    )


def test_head_mode_ignores_a_base_that_already_contains_the_target(repo):
    """`--base main` while verifying main: both sides of the merge are in it,
    so it would vouch for a pull request that was never attested."""
    _branch_with_work(repo, "feature", attested=False)
    merged = _merge(repo, "main", "feature", "Merge pull request #1")
    ok, lines = verify_signoff.check_head(str(repo), "main", base="main")
    assert not ok
    assert f"and --base main already contains {merged[:7]}, so it cannot tell which side of a merge is new" in lines[0]


def test_head_mode_treats_an_unresolvable_base_as_no_base(repo):
    _branch_with_work(repo, "feature", attested=True)
    before = _advance_main(repo)
    merged = _merge(repo, "main", "feature")
    ok, lines = verify_signoff.check_head(str(repo), merged, base="refs/remotes/origin/main")
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {merged[:7]} parent {before[:7]} is not attested, "
        "and --base refs/remotes/origin/main does not name a commit in this checkout"
    )


def _unreviewed_work_merged_with_an_attested_branch(repo):
    """main as origin has it (refs/remotes/origin/main), and a merge of an
    unreviewed branch with an attested one. Only a base that holds the
    unreviewed branch can pass it. Returns (merge, unreviewed tip)."""
    git(repo, "update-ref", "refs/remotes/origin/main", _sha(repo, "main"))
    unreviewed = _branch_with_work(repo, "feature", attested=False)
    _branch_with_work(repo, "other", attested=True)
    return _merge(repo, "feature", "other", "Merge branch 'other' into feature"), unreviewed


def test_head_mode_a_tag_cannot_stand_in_for_the_branch_a_base_names(repo):
    """git looks a short name such as origin/main up in a list of places and
    takes a tag of that name before a branch. Whoever can push a tag would
    choose the base that way, so a short name means a branch here and a tag is
    named in full."""
    merged, unreviewed = _unreviewed_work_merged_with_an_attested_branch(repo)
    fails_against_main = (
        f"FAIL: merge commit {merged[:7]} parent {unreviewed[:7]} is neither attested nor part of base origin/main"
    )
    ok, lines = verify_signoff.check_head(str(repo), merged, base="origin/main")
    assert not ok
    assert lines[0] == fails_against_main

    git(repo, "tag", "origin/main", unreviewed)
    assert _sha(repo, "origin/main") == unreviewed  # what git itself now makes of the name
    ok, lines = verify_signoff.check_head(str(repo), merged, base="origin/main")
    assert not ok
    assert lines[0] == fails_against_main  # the branch, as before

    # In a checkout that never fetched the branch, the tag is all there is.
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    ok, lines = verify_signoff.check_head(str(repo), merged, base="origin/main")
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {merged[:7]} parent {unreviewed[:7]} is not attested, and --base origin/main names "
        "only a tag in this checkout (a tag is a base under its full name, refs/tags/origin/main)"
    )
    # Named in full, the tag is what the caller asked for.
    ok, lines = verify_signoff.check_head(str(repo), merged, base="refs/tags/origin/main")
    assert ok, lines


def test_head_mode_takes_a_full_ref_name_for_that_ref_only(repo):
    """refs/remotes/origin/main is what the action passes. Where that branch
    was not fetched, git's lookup goes on to refs/tags/refs/remotes/origin/main;
    the base does not."""
    merged, unreviewed = _unreviewed_work_merged_with_an_attested_branch(repo)
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    git(repo, "update-ref", "refs/tags/refs/remotes/origin/main", unreviewed)
    assert _sha(repo, "refs/remotes/origin/main") == unreviewed  # git's own answer
    ok, lines = verify_signoff.check_head(str(repo), merged, base="refs/remotes/origin/main")
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {merged[:7]} parent {unreviewed[:7]} is not attested, "
        "and --base refs/remotes/origin/main does not name a commit in this checkout"
    )


def test_head_mode_refuses_a_base_that_two_branches_answer_to(repo):
    merged, unreviewed = _unreviewed_work_merged_with_an_attested_branch(repo)
    git(repo, "branch", "origin/main", unreviewed)  # a local branch named like the remote one
    ok, lines = verify_signoff.check_head(str(repo), merged, base="origin/main")
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {merged[:7]} parent {unreviewed[:7]} is not attested, and --base origin/main is "
        "ambiguous in this checkout (refs/heads/origin/main, refs/remotes/origin/main); name one of them in full"
    )


@pytest.mark.parametrize(
    "spelling",
    [
        "{before}",
        "{before:.12}",
        "{merged}^1",
        "HEAD^1",
        "@~1",
        "main^1",
        "heads/main^1",
        "refs/heads/main^",
        "origin/main",
        "remotes/origin/main",
        "refs/remotes/origin/main",
        "origin",
        "tags/before-the-merge",
        "refs/tags/before-the-merge",
        "refs/tags/before-the-merge^{{commit}}",
    ],
)
def test_head_mode_reads_a_base_in_the_usual_spellings(repo, spelling):
    _branch_with_work(repo, "feature", attested=True)
    before = _advance_main(repo)
    git(repo, "update-ref", "refs/remotes/origin/main", before)
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git(repo, "tag", "-a", "-m", "an annotated tag", "before-the-merge", before)
    merged = _merge(repo, "main", "feature")
    # Refs that share a name with HEAD or with a commit id change nothing: git
    # reads HEAD and a full id before any ref, and so does the base.
    for shadow in ("refs/tags/HEAD", "refs/heads/HEAD", f"refs/tags/{before}", f"refs/heads/{before}", f"refs/heads/{merged}"):
        git(repo, "update-ref", shadow, _sha(repo, "feature"))
    base = spelling.format(before=before, merged=merged)
    ok, lines = verify_signoff.check_head(str(repo), merged, base=base)
    assert ok, lines
    label = before[:7] if base == before else base
    assert lines[0].startswith(f"PASS: merge commit {merged[:7]} is a clean merge of {before[:7]} (in base {label})")


def test_head_mode_does_not_guess_a_base_when_git_cannot_list_refs(repo, monkeypatch):
    """Which ref a name means is read from the list of refs. Without the list
    the name means nothing, rather than whatever git's own lookup would pick."""
    _branch_with_work(repo, "feature", attested=True)
    before = _advance_main(repo)
    merged = _merge(repo, "main", "feature")
    ok, lines = verify_signoff.check_head(str(repo), merged, base="main^1")
    assert ok, lines
    real = verify_signoff.git

    def fake(repo_path, *args, check=True):
        if args[0] == "for-each-ref":
            return subprocess.CompletedProcess(args, 128, "", "fatal: bad ref")
        return real(repo_path, *args, check=check)

    monkeypatch.setattr(verify_signoff, "git", fake)
    ok, lines = verify_signoff.check_head(str(repo), merged, base="main^1")
    assert not ok
    assert lines[0] == (
        f"FAIL: merge commit {merged[:7]} parent {before[:7]} is not attested, "
        "and git could not list the refs --base main^1 may name"
    )


def test_head_mode_fails_when_git_cannot_decide_ancestry(repo, monkeypatch):
    """`git merge-base --is-ancestor` answers 0 or 1; anything else (a shallow
    or damaged checkout) is no answer, and no answer is never a pass."""
    pr_head = _branch_with_work(repo, "feature", attested=True)
    before = _advance_main(repo)
    merged = _merge(repo, "main", "feature")
    real = verify_signoff.git

    def undecided(only):
        def fake(repo_path, *args, check=True):
            if args[:2] == ("merge-base", "--is-ancestor") and args[2:] == only:
                return subprocess.CompletedProcess(args, 128, "", "fatal: could not parse commit")
            return real(repo_path, *args, check=check)

        return fake

    # ...whether a parent is part of the base
    monkeypatch.setattr(verify_signoff, "git", undecided((before, before)))
    ok, lines = verify_signoff.check_head(str(repo), merged, base=before)
    assert not ok
    assert lines[0] == f"FAIL: merge commit {merged[:7]} could not check whether parent {before[:7]} is part of base {before[:7]}"

    # ...whether the base already contains the target
    monkeypatch.setattr(verify_signoff, "git", undecided((merged, before)))
    ok, lines = verify_signoff.check_head(str(repo), merged, base=before)
    assert not ok
    assert f"and git could not compare --base {before[:7]} with {merged[:7]}" in lines[0]

    # ...whether the first parent is already contained in the second
    monkeypatch.setattr(verify_signoff, "git", undecided((before, pr_head)))
    ok, lines = verify_signoff.check_head(str(repo), merged)
    assert not ok
    assert lines == [f"FAIL: merge commit {merged[:7]} could not check ancestry of {before[:7]} and {pr_head[:7]}"]


def test_head_mode_fails_when_git_cannot_tell_whether_a_merge_is_redundant(repo, monkeypatch):
    """Before it compares trees, the clean-merge check asks whether the second
    parent is already contained in the first. No answer to that is a failure
    as well, even though both parents are attested and every later check would
    pass."""
    left = _branch_with_work(repo, "left", attested=True)
    right = _branch_with_work(repo, "right", attested=True)
    merged = _merge(repo, "left", "right")
    ok, lines = verify_signoff.check_head(str(repo), merged)
    assert ok, lines
    real = verify_signoff.git

    def fake(repo_path, *args, check=True):
        if args == ("merge-base", "--is-ancestor", right, left):
            return subprocess.CompletedProcess(args, 128, "", "fatal: could not parse commit")
        return real(repo_path, *args, check=check)

    monkeypatch.setattr(verify_signoff, "git", fake)
    ok, lines = verify_signoff.check_head(str(repo), merged)
    assert not ok
    assert lines == [f"FAIL: merge commit {merged[:7]} could not check ancestry of {left[:7]} and {right[:7]}"]


def test_head_mode_follows_update_branch_merges_below_the_target(repo):
    attested = _branch_with_work(repo, "feature", attested=True)
    for n in (1, 2):
        git(repo, "checkout", "-q", "main")
        commit_file(repo, f"main{n}.txt", str(n), f"main advances {n}")
        _merge(repo, "feature", "main", f"update branch {n}")
    ok, lines = verify_signoff.check_head(str(repo), "feature", base="main")
    assert ok, lines
    assert f"{attested[:7]} (attested)" in lines[1]

    # An unreviewed commit between two updates is still found.
    git(repo, "checkout", "-q", "feature")
    sneaked = commit_file(repo, "sneaked.txt", "unreviewed", "one more change")
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "main3.txt", "3", "main advances 3")
    updated = _merge(repo, "feature", "main", "update branch 3")
    ok, lines = verify_signoff.check_head(str(repo), "feature", base="main")
    assert not ok
    assert lines[0] == f"FAIL: merge commit {updated[:7]} parent {sneaked[:7]} is neither attested nor part of base main"


def test_head_mode_push_of_several_merges_needs_every_pull_request_attested(repo):
    before = _sha(repo, "main")
    _branch_with_work(repo, "pr1", attested=True)
    unattested = _branch_with_work(repo, "pr2", attested=False)
    _branch_with_work(repo, "pr3", attested=True)
    _merge(repo, "main", "pr1", "Merge pull request #1")
    middle = _merge(repo, "main", "pr2", "Merge pull request #2")
    tip = _merge(repo, "main", "pr3", "Merge pull request #3")
    ok, lines = verify_signoff.check_head(str(repo), tip, base=before)
    assert not ok
    assert lines[0] == f"FAIL: merge commit {tip[:7]} parent {middle[:7]} is neither attested nor part of base {before[:7]}"
    assert lines[1] == (
        f"  FAIL: merge commit {middle[:7]} parent {unattested[:7]} is neither attested nor part of base {before[:7]}"
    )


def test_head_mode_push_of_several_attested_merges_passes(repo):
    before = _sha(repo, "main")
    for n in (1, 2, 3):
        _branch_with_work(repo, f"pr{n}", attested=True)
        _merge(repo, "main", f"pr{n}", f"Merge pull request #{n}")
    ok, lines = verify_signoff.check_head(str(repo), "main", base=before)
    assert ok, lines


def _reviewed_tree_on(repo, reviewed, parent):
    """A commit built by hand: `reviewed`'s tree on top of `parent` (`git commit-tree`)."""
    return git(repo, "commit-tree", "-p", parent, "-m", "an old reviewed tree, put here by hand", f"{reviewed}^{{tree}}").stdout.strip()


@pytest.mark.parametrize(
    "evidence",
    ["an attestation commit in its history", "a note on the reviewed tree", "a merged note on the reviewed tree"],
)
def test_head_mode_a_reviewed_tree_does_not_carry_a_merge_parent(repo, evidence):
    """A reviewed tree says which state was reviewed, not how a commit holding
    it merges: the merge base comes from the commit's history, and a commit
    built by hand around the tree has whatever history its author gave it.
    Here a tree reviewed before a fix is put on top of the fix and main is
    merged in. The merge is clean and keeps all main has gained since, except
    the fix, and nobody reviewed that."""
    if evidence == "an attestation commit in its history":
        _branch_with_work(repo, "feature", attested=True)
        reviewed = _sha(repo, "feature~1")
    elif evidence == "a note on the reviewed tree":
        reviewed = _branch_with_work(repo, "feature", attested=False)
        tree = _sha(repo, f"{reviewed}^{{tree}}")
        git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), tree)
    else:
        # Two sign-offs of the same tree (the second after an empty commit), whose
        # notes git merged into one sorted blob. It names both reviewed commits
        # and anchors the tree it hangs on; it does not name the stand-in.
        reviewed = _branch_with_work(repo, "feature", attested=False)
        tree = _sha(repo, f"{reviewed}^{{tree}}")
        git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
        again = _sha(repo)
        _merge_tree_notes_cat_sort_uniq(repo, tree, attestation_message(reviewed, tree), attestation_message(again, tree))
    _merge(repo, "main", "feature", "Merge pull request #1")
    the_fix = commit_file(repo, "a.txt", "hello, with the fix", "fix a.txt")
    commit_file(repo, "later.txt", "later work", "main moves on")

    stand_in = _reviewed_tree_on(repo, reviewed, the_fix)
    ok, lines = verify_signoff.check_head(str(repo), stand_in, base="main")
    assert ok, lines  # on its own it is the reviewed state, as a squash merge is
    assert "reviewed tree" in lines[0] or "note on tree" in lines[0]

    git(repo, "branch", "crafted", stand_in)
    merged = _merge(repo, "crafted", "main", "Merge branch 'main' into crafted")
    assert git(repo, "show", f"{merged}:a.txt").stdout == "hello"  # the fix is gone...
    assert git(repo, "show", f"{merged}:later.txt").stdout == "later work"  # ...and only the fix

    ok, lines = verify_signoff.check_head(str(repo), merged, base="main")
    assert not ok
    assert lines[0] == f"FAIL: merge commit {merged[:7]} parent {stand_in[:7]} is neither attested nor part of base main"
    assert lines[1].startswith(f"  FAIL: {stand_in[:7]} is covered only by its reviewed tree (")
    assert "a merge parent must be attested as a commit" in lines[1]


def test_head_mode_the_reviewed_tree_covers_a_merge_target_as_it_covers_any_other(repo):
    """The target may be covered by its reviewed tree alone, whichever commit
    holds it, and a merge commit holds it when the branch it merged was up to
    date. Here the branch was changed and changed back after its interview, so
    its tip is covered only by its tree and does not count as a merge parent.
    But the merge is the target, and it is the reviewed state. No note says so
    (a fork cannot push notes); the attestation commit in the history does."""
    _branch_with_work(repo, "feature", attested=True)
    attestation = _sha(repo)
    commit_file(repo, "feature.txt", "feature work, changed", "a change after the interview")
    tip = commit_file(repo, "feature.txt", "feature work", "and back")
    before = _sha(repo, "main")
    assert verify_signoff.check_head(str(repo), tip, base=before)[0]  # the pull request's head passes

    landed = _merge(repo, "main", "feature", "Merge pull request #1")
    assert _sha(repo, f"{landed}^{{tree}}") == _sha(repo, f"{attestation}^{{tree}}")
    ok, lines = verify_signoff.check_head(str(repo), landed, base=before)
    assert ok, lines
    assert lines[0] == f"PASS: {landed[:7]} attested via commit {attestation[:7]} (reviewed tree)"

    # Merged into a branch that has moved on, the result is not the reviewed
    # state, and what it is depends on a history nobody reviewed.
    git(repo, "checkout", "-q", "-b", "moved", before)
    moved = commit_file(repo, "moved.txt", "moved on", "the target branch moves on")
    behind = _merge(repo, "moved", "feature", "Merge pull request #1")
    ok, lines = verify_signoff.check_head(str(repo), behind, base=moved)
    assert not ok
    assert lines[0] == f"FAIL: merge commit {behind[:7]} parent {tip[:7]} is neither attested nor part of base {moved[:7]}"
    assert lines[1].startswith(f"  FAIL: {tip[:7]} is covered only by its reviewed tree (commit {attestation[:7]})")

    # Below the target the first merge is a merge parent like any other: one
    # push that delivers it together with a second pull request does not pass.
    _branch_with_work(repo, "second", start=before, attested=True)
    both = _merge(repo, "main", "second", "Merge pull request #2")
    ok, lines = verify_signoff.check_head(str(repo), both, base=before)
    assert not ok
    assert lines[0] == f"FAIL: merge commit {both[:7]} parent {landed[:7]} is neither attested nor part of base {before[:7]}"


def test_head_mode_a_merge_that_is_not_clean_is_not_looked_up_by_its_tree(repo):
    """`git merge -s ours` keeps one side's tree and records the other side as
    merged. On an attested branch that is the reviewed tree with main's newer
    history joined to it: merged back, it undoes everything main has gained.
    Without a note on that tree nothing covers such a commit."""
    _branch_with_work(repo, "feature", attested=True)
    _advance_main(repo)
    git(repo, "checkout", "-q", "feature")
    git(repo, "merge", "-q", "-s", "ours", "-m", "Merge branch 'main' into feature, keeping ours", "main")
    ours = _sha(repo)
    assert _sha(repo, "HEAD^{tree}") == _sha(repo, "HEAD^1^{tree}")
    ok, lines = verify_signoff.check_head(str(repo), ours, base="main")
    assert not ok
    assert lines == [
        f"FAIL: merge commit {ours[:7]} tree does not match clean 3-way merge of parents "
        f"{_sha(repo, 'HEAD^1')[:7]} and {_sha(repo, 'main')[:7]} "
        "(manual conflict resolution or unreviewed changes introduced in merge)"
    ]


def test_head_mode_a_note_that_names_the_parent_commit_attests_it_wherever_it_hangs(repo):
    """The note on the reviewed tree names the reviewed commit too. For that
    commit it is an attestation of the commit, history and all."""
    reviewed = _branch_with_work(repo, "feature", attested=False)
    tree = _sha(repo, f"{reviewed}^{{tree}}")
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), tree)
    before = _advance_main(repo)
    merged = _merge(repo, "main", "feature", "Merge pull request #1")
    ok, lines = verify_signoff.check_head(str(repo), merged, base=before)
    assert ok, lines
    assert lines[1] == f"  PASS: {reviewed[:7]} attested via note on tree"


def test_head_mode_a_parent_that_follows_its_attestation_through_empty_commits_still_counts(repo):
    """An empty commit made after the attestation (to run CI again) changes
    nothing at any point, so the commit merges exactly as the reviewed one
    would, wherever the merge base falls."""
    _branch_with_work(repo, "feature", attested=True)
    attestation = _sha(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    git(repo, "commit", "-q", "--allow-empty", "-m", "and again")
    rerun = _sha(repo)
    _advance_main(repo)
    updated = _merge(repo, "feature", "main", "Merge branch 'main' into feature")

    ok, lines = verify_signoff.check_head(str(repo), updated, base="main")
    assert ok, lines
    assert lines[1] == (
        f"  PASS: {rerun[:7]} attested via commit {attestation[:7]} "
        "(reviewed tree, only empty commits since the attestation)"
    )


def test_head_mode_does_not_take_a_failed_log_for_no_commits_since_the_attestation(repo, monkeypatch):
    """The empty-commit exception reads the commits between the attestation
    and the merge parent. When git cannot list them, nothing is known about
    them, and that is not the same as there being none."""
    _branch_with_work(repo, "feature", attested=True)
    attestation = _sha(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    rerun = _sha(repo)
    _advance_main(repo)
    updated = _merge(repo, "feature", "main", "Merge branch 'main' into feature")
    ok, lines = verify_signoff.check_head(str(repo), updated, base="main")
    assert ok, lines
    real = verify_signoff.git

    def fake(repo_path, *args, check=True):
        if args[0] == "log" and args[-1] == f"{attestation}..{rerun}":
            return subprocess.CompletedProcess(args, 128, "", "fatal: bad object")
        return real(repo_path, *args, check=check)

    monkeypatch.setattr(verify_signoff, "git", fake)
    ok, lines = verify_signoff.check_head(str(repo), updated, base="main")
    assert not ok
    assert lines[:2] == [
        f"FAIL: merge commit {updated[:7]} parent {rerun[:7]} is neither attested nor part of base main",
        f"  FAIL: {rerun[:7]} is covered only by its reviewed tree (commit {attestation[:7]}); a merge parent must be "
        "attested as a commit, because its history decides what the merge produces",
    ]


def test_head_mode_the_empty_commit_exception_does_not_reach_across_a_merge(repo):
    """Between the attestation and the merge parent only one-parent commits
    count as empty. A merge on the way joins a second history to the parent,
    even when every commit it brings holds the reviewed tree, as the squashed
    copy of the branch does here."""
    start = _sha(repo, "main")
    _branch_with_work(repo, "feature", attested=True)
    attestation = _sha(repo)
    reviewed = _sha(repo, "feature~1")
    squashed = _reviewed_tree_on(repo, reviewed, start)
    joined = _merge(repo, "feature", squashed, "Merge the squashed copy into feature")
    assert _sha(repo, f"{joined}^{{tree}}") == _sha(repo, f"{reviewed}^{{tree}}")
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    tip = _sha(repo)
    _advance_main(repo)
    updated = _merge(repo, "feature", "main", "Merge branch 'main' into feature")

    ok, lines = verify_signoff.check_head(str(repo), updated, base="main")
    assert not ok
    assert lines[0] == f"FAIL: merge commit {updated[:7]} parent {tip[:7]} is neither attested nor part of base main"
    assert lines[1].startswith(f"  FAIL: {tip[:7]} is covered only by its reviewed tree (commit {attestation[:7]})")


def test_head_mode_a_revert_to_the_reviewed_tree_does_not_carry_a_merge_parent(repo):
    """Single-parent commits since the attestation are not enough when one of
    them changed something. The branch is attested, a fix is added on top and
    attested again, and that lands on main. A revert of the fix, committed on
    top of it, has the tree of the first attestation and a straight line back
    to it. But main holds the fix too, so the merge base is the fix, and the
    revert is all the branch brings to the merge: main loses the fix, which
    nobody reviewed."""
    _branch_with_work(repo, "feature", attested=True)
    first_attestation = _sha(repo)
    commit_file(repo, "a.txt", "hello, with the fix", "fix a.txt")
    attest_head(repo)
    _merge(repo, "main", "feature", "Merge pull request #1")
    commit_file(repo, "later.txt", "later work", "main moves on")

    git(repo, "checkout", "-q", "-b", "crafted", "feature")
    git(repo, "revert", "--no-edit", "feature~1")
    reverted = _sha(repo)
    assert _sha(repo, f"{reverted}^{{tree}}") == _sha(repo, f"{first_attestation}^{{tree}}")
    assert git(repo, "rev-list", "--count", "--merges", f"{first_attestation}..{reverted}").stdout.strip() == "0"
    merged = _merge(repo, "crafted", "main", "Merge branch 'main' into crafted")
    assert git(repo, "show", f"{merged}:a.txt").stdout == "hello"  # the fix is gone...
    assert git(repo, "show", f"{merged}:later.txt").stdout == "later work"  # ...and only the fix

    ok, lines = verify_signoff.check_head(str(repo), merged, base="main")
    assert not ok
    assert lines[0] == f"FAIL: merge commit {merged[:7]} parent {reverted[:7]} is neither attested nor part of base main"
    assert lines[1].startswith(
        f"  FAIL: {reverted[:7]} is covered only by its reviewed tree (commit {first_attestation[:7]})"
    )


def test_head_mode_a_reviewed_tree_does_not_carry_a_parent_across_a_merge(repo):
    """`git merge -s ours main` keeps the branch's tree and records main as
    merged. The reviewed tree is still there, the attestation is still in the
    history, and a later clean merge now leaves out what main had gained: the
    history between the attestation and the parent is no longer the reviewed
    history alone."""
    _branch_with_work(repo, "feature", attested=True)
    attestation = _sha(repo)
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "a.txt", "hello, with the fix", "fix a.txt")
    git(repo, "checkout", "-q", "feature")
    git(repo, "merge", "-q", "-s", "ours", "-m", "Merge branch 'main' into feature", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    kept = _sha(repo)
    assert _sha(repo, f"{kept}^{{tree}}") == _sha(repo, f"{attestation}^{{tree}}")
    _branch_with_work(repo, "other", start="main~1", attested=True)
    merged = _merge(repo, "feature", "other")
    assert git(repo, "show", f"{merged}:a.txt").stdout == "hello"  # main's fix is not in it

    ok, lines = verify_signoff.check_head(str(repo), merged, base="main")
    assert not ok
    assert lines[0] == f"FAIL: merge commit {merged[:7]} parent {kept[:7]} is neither attested nor part of base main"
    assert lines[1].startswith(f"  FAIL: {kept[:7]} is covered only by its reviewed tree (commit {attestation[:7]})")


def test_head_mode_rejects_an_attestation_commit_with_a_second_parent(repo):
    """An attestation commit has one parent, the commit it attests. A second
    parent is a merge the attestation says nothing about: with main's tip as
    that parent and the reviewed tree kept, merging the pull request drops
    what main has gained since the review."""
    reviewed = _branch_with_work(repo, "feature", attested=False)
    tree = _sha(repo, f"{reviewed}^{{tree}}")
    main_tip = _advance_main(repo)
    forged = git(
        repo, "commit-tree", "-p", reviewed, "-p", main_tip, "-m", attestation_message(reviewed, tree), tree
    ).stdout.strip()

    ok, lines = verify_signoff.check_head(str(repo), forged, base="main")
    assert not ok
    assert lines == [
        f"FAIL: {forged} is a malformed attestation commit: "
        "attestation commit has 2 parents (an attestation commit has exactly one)"
    ]
    # ...and as a merge parent it vouches for nothing either
    git(repo, "branch", "forged", forged)
    _branch_with_work(repo, "other", start="main~1", attested=True)
    merged = _merge(repo, "forged", "other")
    ok, lines = verify_signoff.check_head(str(repo), merged, base="main")
    assert not ok
    assert "is a malformed attestation commit" in lines[1]


def test_head_mode_reports_a_commit_reached_twice_only_once(repo):
    """Two long-lived branches that keep merging each other form a ladder: each
    rung is reachable along twice as many paths as the one above it. Every
    commit is judged once, and its verdict is written out once; later mentions
    are one line. Repeating it in full doubled the report with every rung."""
    left = _branch_with_work(repo, "left", attested=True)
    right = _branch_with_work(repo, "right", attested=True)
    tree = git(repo, "merge-tree", "--write-tree", left, right).stdout.split()[0]
    rungs = 16
    for _ in range(rungs):
        left, right = (
            git(repo, "commit-tree", "-p", a, "-p", b, "-m", "sync", tree).stdout.strip()
            for a, b in ((left, right), (right, left))
        )
    ok, lines = verify_signoff.check_head(str(repo), left)
    assert ok, lines[:3]
    assert len(lines) < 10 * rungs
    assert sum("is accounted for above" in line for line in lines) >= rungs - 1


def test_head_mode_stops_at_the_merge_depth_bound(repo, monkeypatch):
    _branch_with_work(repo, "feature", attested=True)
    for n in (1, 2, 3):
        git(repo, "checkout", "-q", "main")
        commit_file(repo, f"main{n}.txt", str(n), f"main advances {n}")
        _merge(repo, "feature", "main", f"update branch {n}")
    # The target is the third update; the first is two merges below it.
    monkeypatch.setattr(verify_signoff, "MAX_MERGE_DEPTH", 1)
    ok, lines = verify_signoff.check_head(str(repo), "feature", base="main")
    assert not ok
    assert "is more than 1 merges below the target" in "\n".join(lines)
    monkeypatch.setattr(verify_signoff, "MAX_MERGE_DEPTH", 2)
    ok, lines = verify_signoff.check_head(str(repo), "feature", base="main")
    assert ok, lines


def test_head_mode_judges_a_shared_parent_once(repo, monkeypatch):
    """Two merges that share a parent both reach it. Without the per-run
    verdicts a crafted history of nested diamonds doubles the work per level."""
    shared = _branch_with_work(repo, "shared", attested=True)
    _branch_with_work(repo, "left", attested=True)
    _branch_with_work(repo, "right", attested=True)
    left = _merge(repo, "left", "shared")
    right = _merge(repo, "right", "shared")
    top = _merge(repo, "left", "right")
    judged = []
    real = verify_signoff._check_head

    def counting(repo_path, target, *rest):
        judged.append(_sha(repo_path, target))
        return real(repo_path, target, *rest)

    monkeypatch.setattr(verify_signoff, "_check_head", counting)
    ok, lines = verify_signoff.check_head(str(repo), top)
    assert ok, lines
    assert {left, right} <= set(judged)
    assert judged.count(shared) == 1


def test_main_passes_base_to_head_mode(repo, capsys):
    _branch_with_work(repo, "feature", attested=True)
    before = _advance_main(repo)
    merged = _merge(repo, "main", "feature")
    assert verify_signoff.main(["--repo", str(repo), "--target", merged, "--base", before]) == 0
    assert "is a clean merge of" in capsys.readouterr().out
    assert verify_signoff.main(["--repo", str(repo), "--target", merged]) == 1
    assert "no trusted base was given (--base)" in capsys.readouterr().out


def test_clean_merge_parents_returns_both_parents_and_ranks_neither(repo):
    assert verify_signoff.clean_merge_parents(str(repo), _sha(repo), _sha(repo, "HEAD^{tree}")) == (None, None)
    before = _sha(repo, "main")
    pr_head = _branch_with_work(repo, "feature", attested=True)
    merged = _merge(repo, "main", "feature")
    tree = _sha(repo, f"{merged}^{{tree}}")
    assert verify_signoff.clean_merge_parents(str(repo), merged, tree) == ((before, pr_head), None)


def test_head_mode_passes_on_fast_forward_merge_with_attested_pr_head(repo):
    git(repo, "checkout", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    attest_head(repo)
    pr_head = git(repo, "rev-parse", "HEAD").stdout.strip()

    git(repo, "checkout", "main")
    git(repo, "merge", "--ff-only", "feature")

    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert ok, lines
    assert pr_head[:7] in "\n".join(lines)


def test_head_mode_fails_on_rebase_onto_advanced_base_without_resignoff(repo):
    git(repo, "checkout", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    attest_head(repo)

    git(repo, "checkout", "main")
    commit_file(repo, "c.txt", "main work", "advance main")

    git(repo, "checkout", "feature")
    git(repo, "rebase", "main")

    # In head mode: rebase rewrote parent SHA, so old attestation commit does not attest new parent
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert "does not attest its parent" in lines[0]

    # In history mode (verify-v1.5): the rebased copy of the attestation commit
    # no longer corroborates its trailers — its parent is the rewritten commit,
    # not the one it names — so it is reported, not counted. Before v1.5 the
    # badge counted an attestation of a commit that is not in this history.
    ok_hist, lines_hist = verify_signoff.check_history(str(repo), "HEAD", require=1)
    assert not ok_hist, lines_hist
    assert "0 valid attestation(s)" in lines_hist[0]
    assert "not the declared reviewed commit" in "\n".join(lines_hist)


def test_head_mode_fails_on_squash_merge_onto_advanced_base_without_resignoff(repo):
    git(repo, "checkout", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    reviewed, tree = attest_head(repo)

    payload = attestation_message(reviewed, tree)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, reviewed)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, tree)

    git(repo, "checkout", "main")
    commit_file(repo, "c.txt", "main work", "advance main")

    git(repo, "merge", "--squash", "feature")
    git(repo, "commit", "-m", "Squash merge feature")

    # In head mode: squashed tree combines base + PR changes, so tree SHA lookup misses
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert "no valid attestation covers commit" in lines[0]

    # In history mode (verify-v1.6): the reviewed commit and its tree are not in
    # main's history — the squashed tree is base + PR, a code state nobody
    # reviewed — so the notes published for them hang on objects outside it and
    # are skipped, not counted. Before v1.6 history mode counted every note in
    # the notes ref, so this squash turned the badge green over an unreviewed
    # code state.
    ok_hist, lines_hist = verify_signoff.check_history(str(repo), "HEAD", require=1)
    assert not ok_hist, lines_hist
    assert "0 valid attestation(s)" in lines_hist[0]
    text = "\n".join(lines_hist)
    assert f"skipped (note on {reviewed[:7]}): object not in HEAD history" in text
    assert f"skipped (note on {tree[:7]}): object not in HEAD history" in text


# --- Audit Mode Tests ---

import hashlib


def audit_attestation_message(
    reviewed_sha,
    tree_sha,
    harness_id="generic-file",
    conv_id="test-conv-123",
    digest="sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    nbytes="12",
    status="VERIFIED_BY_HUMAN",
):
    return (
        f"[SIGNOFF {reviewed_sha[:7]}]: human comprehension and risk attestation\n"
        "\n"
        "Signoff-Spec-Version: 1.0\n"
        f"Signoff-Status: {status}\n"
        f"Signoff-Reviewed-Commit-SHA: {reviewed_sha}\n"
        f"Signoff-Reviewed-Tree-SHA: {tree_sha}\n"
        f"Signoff-Harness-ID: {harness_id}\n"
        f"Signoff-Conversation-ID: {conv_id}\n"
        f"Signoff-Transcript-Digest: {digest}\n"
        f"Signoff-Transcript-Bytes: {nbytes}\n"
        "Signoff-Verified-By: tester@example.com\n"
    )


def _record_for(transcript, reviewed, tree, conv_id, nbytes=None, status="VERIFIED_BY_HUMAN"):
    """An attestation payload whose digest is that of the bytes `transcript`,
    and whose byte count is their length unless `nbytes` says otherwise."""
    return audit_attestation_message(
        reviewed, tree, conv_id=conv_id, status=status,
        digest=f"sha256:{hashlib.sha256(transcript).hexdigest()}",
        nbytes=str(len(transcript) if nbytes is None else nbytes),
    )


def test_check_audit_valid_match(repo, tmp_path, monkeypatch):
    t_file = tmp_path / "transcript.jsonl"
    raw_content = b'{"msg": "interview log"}\n{"msg": "extra"}\n'
    t_file.write_bytes(raw_content)
    nbytes = 25
    expected_digest = f"sha256:{hashlib.sha256(raw_content[:nbytes]).hexdigest()}"
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(t_file))

    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id="conv-1",
        digest=expected_digest, nbytes=str(nbytes),
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    combined = "\n".join(lines)
    assert "VALID MATCH" in combined
    assert expected_digest in combined


def _attested_with_transcript(repo, name, transcript, start="main"):
    """Cut `name` from `start`, add one commit and an attestation commit whose
    digest is that of `transcript`. Returns the attestation commit."""
    git(repo, "checkout", "-q", "-b", name, start)
    reviewed = commit_file(repo, f"{name}.txt", f"{name} work", f"work on {name}")
    digest = f"sha256:{hashlib.sha256(transcript).hexdigest()}"
    message = audit_attestation_message(
        reviewed, _sha(repo, "HEAD^{tree}"), conv_id=name, digest=digest, nbytes=str(len(transcript))
    )
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return _sha(repo)


def test_check_audit_does_not_pick_a_merge_parent_by_position(repo, tmp_path, monkeypatch):
    """A merge commit has no transcript of its own, and parent order does not
    say which side was reviewed. --audit followed the second parent: after
    `git merge main` that is main, so it audited whichever pull request main
    had merged last, for an attested branch and for an unreviewed one alike."""
    start = _sha(repo, "main")
    mine, theirs = tmp_path / "mine.jsonl", tmp_path / "theirs.jsonl"
    mine.write_bytes(b"my interview\n")
    theirs.write_bytes(b"the interview of another pull request\n")
    _attested_with_transcript(repo, "other", theirs.read_bytes())
    landed = _merge(repo, "main", "other", "Merge pull request #1")

    # The landing of an up-to-date pull request holds the reviewed tree: that
    # attestation covers it, whichever parent it is.
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(theirs))
    ok, lines = verify_signoff.check_audit(str(repo), landed)
    assert ok, lines
    assert "VALID MATCH" in lines[0] and not any("merge commit" in line for line in lines)

    # An attested branch that merged main in is audited against its own interview...
    attestation = _attested_with_transcript(repo, "feature", mine.read_bytes(), start=start)
    reviewed = _sha(repo, f"{attestation}~1")
    updated = _merge(repo, "feature", "main", "Merge branch 'main' into feature")
    assert git(repo, "log", "-1", "--format=%P", updated).stdout.split() == [attestation, landed]
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(mine))
    ok, lines = verify_signoff.check_audit(str(repo), updated)
    assert ok, lines
    assert "VALID MATCH" in lines[0]
    assert lines[1] == (
        f"  Attestation of {reviewed[:7]}, reached through one parent of merge commit {updated[:7]}; "
        "the other parent is not covered by it"
    )
    # ...and not against the other pull request's.
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(theirs))
    ok, lines = verify_signoff.check_audit(str(repo), updated)
    assert not ok
    assert "MISMATCH" in lines[0] and lines[1].startswith(f"  Attestation of {reviewed[:7]}, reached through")

    # An unreviewed branch that merged main in has no attestation to audit.
    git(repo, "checkout", "-q", "-b", "unreviewed", start)
    commit_file(repo, "unreviewed.txt", "unreviewed work", "work nobody reviewed")
    sneaked = _merge(repo, "unreviewed", "main", "Merge branch 'main' into unreviewed")
    ok, lines = verify_signoff.check_audit(str(repo), sneaked)
    assert not ok
    assert lines == [
        f"FAIL: No signoff attestation found for {sneaked}",
        f"  {sneaked[:7]} is a merge commit without an attestation of its own, and not exactly one of its parents "
        "is an attestation commit; name the attestation commit to audit",
    ]


def test_check_audit_does_not_follow_a_parent_through_a_merge_that_is_not_clean(repo, tmp_path, monkeypatch):
    """A merge that carries a change of its own is not what either parent's
    attestation covers, and the audit says what the gate says about it. A
    record of the merge itself is another matter: it names what was reviewed."""
    transcript = tmp_path / "feature.jsonl"
    transcript.write_bytes(b"the interview\n")
    attestation = _attested_with_transcript(repo, "feature", transcript.read_bytes())
    git(repo, "checkout", "-q", "main")
    moved = commit_file(repo, "main-moved.txt", "main moved on", "main advances")
    git(repo, "merge", "-q", "--no-ff", "--no-commit", "feature")
    (repo / "smuggled.txt").write_text("not in either parent")
    git(repo, "add", "smuggled.txt")
    git(repo, "commit", "-q", "-m", "Merge pull request #1, with a change of its own")
    dirty = _sha(repo)
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    ok, lines = verify_signoff.check_audit(str(repo), dirty)
    assert not ok
    assert lines == [
        f"FAIL: merge commit {dirty[:7]} tree does not match clean 3-way merge of parents {moved[:7]} and "
        f"{attestation[:7]} (manual conflict resolution or unreviewed changes introduced in merge)"
    ]
    assert lines == verify_signoff.check_head(str(repo), dirty)[1]

    own = tmp_path / "merge.jsonl"
    own.write_bytes(b"an interview about the merge as it stands\n")
    record = _record_for(own.read_bytes(), dirty, _sha(repo, f"{dirty}^{{tree}}"), "conv-merge")
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", record, dirty)
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(own))
    ok, lines = verify_signoff.check_audit(str(repo), dirty)
    assert ok, lines
    assert "VALID MATCH" in lines[0]
    assert lines[1:3] == [f"  Reviewed commit: {dirty}", f"  Found in: note on commit {dirty[:7]}"]


def test_check_audit_reports_a_merge_git_cannot_compute_instead_of_auditing_a_parent(repo, tmp_path, monkeypatch):
    """Whether a merge is clean decides whether a parent's attestation says
    anything about it. Where Git cannot compute the merge that is not known,
    and the audit reports it rather than say that no attestation exists."""
    mine = tmp_path / "mine.jsonl"
    mine.write_bytes(b"my interview\n")
    attestation = _attested_with_transcript(repo, "feature", mine.read_bytes())
    moved = _advance_main(repo)
    updated = _merge(repo, "feature", "main", "Merge branch 'main' into feature")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(mine))
    ok, lines = verify_signoff.check_audit(str(repo), updated)
    assert ok, lines
    assert lines[1].startswith("  Attestation of ") and "reached through one parent of merge commit" in lines[1]

    _git_without_merge_tree(repo, tmp_path, monkeypatch)
    ok, lines = verify_signoff.check_audit(str(repo), updated)
    assert not ok
    assert lines == [
        f"FAIL: merge commit {updated[:7]} could not be checked: git merge-tree --write-tree failed for "
        f"{attestation[:7]} and {moved[:7]} (fatal: unknown rev --write-tree). It needs Git 2.38 or newer and the "
        "full history of both parents."
    ]

    # A record of the merge commit itself needs no merge computed.
    own = tmp_path / "merge.jsonl"
    own.write_bytes(b"an interview about the merged result\n")
    record = _record_for(own.read_bytes(), updated, _sha(repo, f"{updated}^{{tree}}"), "conv-merge")
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", record, _sha(repo, f"{updated}^{{tree}}"))
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(own))
    ok, lines = verify_signoff.check_audit(str(repo), updated)
    assert ok, lines
    assert "VALID MATCH" in lines[0] and f"  Reviewed commit: {updated}" in lines


def test_check_audit_prefers_an_attestation_of_the_target_to_one_of_a_merge_parent(repo, tmp_path, monkeypatch):
    """A merge whose tree is one that was reviewed is covered the way any
    commit is, and the gate reports that attestation. --audit looked at the
    parents first and audited the one that covers a single side."""
    whole, left_only = tmp_path / "whole.jsonl", tmp_path / "left.jsonl"
    whole.write_bytes(b"the interview about x and y together\n")
    left_only.write_bytes(b"the interview about x alone\n")
    # main: x and y arrive together and are attested, then both are backed out
    (repo / "x.txt").write_text("x")
    (repo / "y.txt").write_text("y")
    git(repo, "add", "x.txt", "y.txt")
    git(repo, "commit", "-q", "-m", "add x and y")
    together, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(whole.read_bytes(), together, tree, "conv-whole"))
    of_the_whole = _sha(repo)
    git(repo, "rm", "-q", "x.txt", "y.txt")
    git(repo, "commit", "-q", "-m", "back x and y out")
    # one branch restores x and is attested, another restores y and is not
    git(repo, "checkout", "-q", "-b", "left")
    restored_x = commit_file(repo, "x.txt", "x", "restore x")
    left_record = _record_for(left_only.read_bytes(), restored_x, _sha(repo, "HEAD^{tree}"), "conv-left")
    git(repo, "commit", "-q", "--allow-empty", "-m", left_record)
    git(repo, "checkout", "-q", "-b", "right", "main")
    commit_file(repo, "y.txt", "y", "restore y")
    merged = _merge(repo, "left", "right", "Merge branch 'right' into left")
    assert _sha(repo, f"{merged}^{{tree}}") == tree  # the merge holds the tree that was reviewed whole

    passed, gate = verify_signoff.check_head(str(repo), merged)
    assert passed and f"attested via commit {of_the_whole[:7]} (reviewed tree)" in gate[0]

    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(whole))
    ok, lines = verify_signoff.check_audit(str(repo), merged)
    assert ok, lines
    assert "VALID MATCH" in lines[0]
    assert lines[1:3] == [f"  Reviewed commit: {together}", f"  Attestation: {of_the_whole}"]
    assert not any("reached through" in line for line in lines)


def test_check_audit_refuses_a_merge_whose_attestation_parent_is_malformed(repo, tmp_path, monkeypatch):
    """One parent of a clean merge is an attestation commit, and it is the one
    that would be audited. A malformed one is refused as it is when named:
    --audit went on into that parent's history and audited an older attestation
    of the tree the parent happened to sit on."""
    older = tmp_path / "older.jsonl"
    older.write_bytes(b"an older interview\n")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(older))
    base, base_tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(older.read_bytes(), base, base_tree, "conv-older"))
    start = _sha(repo)
    attestation = _attested_with_transcript(repo, "feature", b"the feature interview\n", start=start)
    git(repo, "checkout", "-q", "-b", "rebased", start)
    git(repo, "cherry-pick", "--allow-empty", attestation)
    rebased = _sha(repo)
    git(repo, "checkout", "-q", "-b", "other", start)
    commit_file(repo, "other.txt", "other work", "work on other")
    merged = _merge(repo, "rebased", "other", "Merge branch 'other' into rebased")

    ok, lines = verify_signoff.check_audit(str(repo), merged)
    assert not ok
    assert lines == [
        f"FAIL: merge commit {merged[:7]} has one attestation-commit parent, {rebased[:7]}, and it is malformed: "
        "attestation commit does not attest its parent; attestation does not attest its parent's tree"
    ]


def test_check_audit_does_not_choose_between_two_attested_parents(repo, tmp_path, monkeypatch):
    start = _sha(repo, "main")
    transcript = tmp_path / "left.jsonl"
    transcript.write_bytes(b"the left interview\n")
    left = _attested_with_transcript(repo, "left", transcript.read_bytes())
    _attested_with_transcript(repo, "right", b"the right interview\n", start=start)
    both = _merge(repo, "left", "right", "Merge branch 'right' into left")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    ok, lines = verify_signoff.check_audit(str(repo), both)
    assert not ok
    assert lines[0] == f"FAIL: No signoff attestation found for {both}"
    ok, lines = verify_signoff.check_audit(str(repo), left)
    assert ok, lines


def test_check_audit_export(repo, tmp_path, monkeypatch):
    t_file = tmp_path / "transcript.jsonl"
    raw_content = b'{"msg": "first"}\n{"msg": "second"}\n'
    t_file.write_bytes(raw_content)
    nbytes = 17
    expected_digest = f"sha256:{hashlib.sha256(raw_content[:nbytes]).hexdigest()}"
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(t_file))

    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id="conv-2",
        digest=expected_digest, nbytes=str(nbytes),
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    export_path = tmp_path / "exported.jsonl"
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD", export_path=str(export_path))
    assert ok is True
    assert export_path.is_file()
    assert export_path.read_bytes() == raw_content[:nbytes]


def test_check_audit_mismatch(repo, tmp_path, monkeypatch):
    t_file = tmp_path / "transcript.jsonl"
    t_file.write_bytes(b'{"msg": "altered content"}\n')
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(t_file))

    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id="conv-3",
        digest="sha256:" + "a" * 64, nbytes="10",
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert any("MISMATCH" in line for line in lines)


def test_check_audit_missing_file(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(tmp_path / "nonexistent.jsonl"))

    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id="conv-4",
        digest="sha256:" + "b" * 64, nbytes="10",
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert any("Transcript file not found" in line for line in lines)
    assert lines[1:] == [f"  Reviewed commit: {reviewed}", f"  Attestation: {_sha(repo)}"]  # which record it was


@pytest.mark.parametrize(
    "bad_conv_id",
    [
        "..",
        ".",
        ".hidden",
        "escape..double",
        "../../etc/passwd",
        "../escape",
        "session/123",
        "id;rm -rf",
        "id with space",
        "id\\0null",
    ],
)
def test_check_audit_security_path_traversal(repo, bad_conv_id):
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="claude-code", conv_id=bad_conv_id,
        digest="sha256:" + "c" * 64, nbytes="10",
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert any("Malformed or unsafe" in line for line in lines)
    assert lines[1:] == [f"  Reviewed commit: {reviewed}", f"  Attestation: {_sha(repo)}"]


def test_check_audit_security_null_byte(repo, monkeypatch):
    trailers = {
        "Signoff-Spec-Version": ["1.0"],
        "Signoff-Status": ["VERIFIED_BY_HUMAN"],
        "Signoff-Reviewed-Commit-SHA": ["a" * 40],
        "Signoff-Reviewed-Tree-SHA": ["b" * 40],
        "Signoff-Harness-ID": ["claude-code"],
        "Signoff-Conversation-ID": ["id\x00null"],
        "Signoff-Transcript-Digest": ["sha256:" + "c" * 64],
        "Signoff-Transcript-Bytes": ["10"],
        "Signoff-Verified-By": ["tester@example.com"],
    }
    found = verify_signoff.AuditRecord(trailers)
    monkeypatch.setattr(verify_signoff, "resolve_audit_record", lambda repo, target: (found, None))
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert any("Malformed or unsafe" in line for line in lines)



def test_check_audit_no_transcript_notice(repo):
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="unknown", conv_id="unavailable",
        digest="unavailable", nbytes="unavailable",
        status="VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST",
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert any("NOTICE" in line for line in lines)
    assert lines[1:] == [f"  Reviewed commit: {reviewed}", f"  Attestation: {_sha(repo)}"]


def test_check_audit_no_attestation_fails(repo):
    # Regular commit with no signoff message and no notes
    commit_file(repo, "feature.txt", "content\n", "regular commit")
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert any("No signoff attestation found" in line for line in lines)


def test_check_audit_from_git_notes_on_commit(repo, tmp_path, monkeypatch):
    t_file = tmp_path / "notes_transcript.jsonl"
    raw_content = b'{"msg": "note interview log"}\n'
    t_file.write_bytes(raw_content)
    nbytes = len(raw_content)
    expected_digest = f"sha256:{hashlib.sha256(raw_content).hexdigest()}"
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(t_file))

    commit_file(repo, "feature.txt", "content\n", "regular feature commit")
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    note_msg = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id="conv-note-1",
        digest=expected_digest, nbytes=str(nbytes),
    )
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", note_msg, reviewed)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert any("VALID MATCH" in line for line in lines)


def test_check_audit_from_git_notes_on_tree(repo, tmp_path, monkeypatch):
    t_file = tmp_path / "tree_transcript.jsonl"
    raw_content = b'{"msg": "tree note interview log"}\n'
    t_file.write_bytes(raw_content)
    nbytes = len(raw_content)
    expected_digest = f"sha256:{hashlib.sha256(raw_content).hexdigest()}"
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(t_file))

    commit_file(repo, "feature.txt", "content\n", "squash commit without commit note")
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    note_msg = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id="conv-tree-1",
        digest=expected_digest, nbytes=str(nbytes),
    )
    # Attach note strictly to tree SHA
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", note_msg, tree)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert any("VALID MATCH" in line for line in lines)


def test_check_audit_multi_note_block_selection(repo, tmp_path, monkeypatch):
    t_file = tmp_path / "multi_transcript.jsonl"
    raw_content = b'{"msg": "selected block"}\n'
    t_file.write_bytes(raw_content)
    nbytes = len(raw_content)
    expected_digest = f"sha256:{hashlib.sha256(raw_content).hexdigest()}"
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(t_file))

    commit_file(repo, "feature.txt", "content\n", "multi-note target commit")
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    other_sha = "1" * 40
    other_tree = "2" * 40
    block1 = audit_attestation_message(
        other_sha, other_tree, harness_id="generic-file", conv_id="other-conv",
        digest="sha256:" + "0" * 64, nbytes="10",
    )
    block2 = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id="matching-conv",
        digest=expected_digest, nbytes=str(nbytes),
    )
    combined_notes = f"{block1}\n\n{block2}"
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", combined_notes, reviewed)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert any("VALID MATCH" in line for line in lines)


def test_check_audit_harness_claude_code(repo, tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    root_str = str(repo.resolve())
    slug = root_str.replace("/", "-")
    conv_id = "claude-session-999"

    claude_dir = home / ".claude" / "projects" / slug
    claude_dir.mkdir(parents=True, exist_ok=True)
    transcript_file = claude_dir / f"{conv_id}.jsonl"
    raw_content = b'{"role": "assistant", "content": "audited session"}\n'
    transcript_file.write_bytes(raw_content)
    nbytes = len(raw_content)
    expected_digest = f"sha256:{hashlib.sha256(raw_content).hexdigest()}"

    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="claude-code", conv_id=conv_id,
        digest=expected_digest, nbytes=str(nbytes),
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert any("VALID MATCH" in line for line in lines)


def test_check_audit_harness_antigravity_cli(repo, tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    conv_id = "agy-session-888"
    agy_dir = home / ".gemini" / "antigravity-cli" / "brain" / conv_id / ".system_generated" / "logs"
    agy_dir.mkdir(parents=True, exist_ok=True)
    transcript_file = agy_dir / "transcript.jsonl"
    raw_content = b'{"action": "test", "result": "ok"}\n'
    transcript_file.write_bytes(raw_content)
    nbytes = len(raw_content)
    expected_digest = f"sha256:{hashlib.sha256(raw_content).hexdigest()}"

    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="antigravity-cli", conv_id=conv_id,
        digest=expected_digest, nbytes=str(nbytes),
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert any("VALID MATCH" in line for line in lines)


def test_check_audit_cli_flags(repo, tmp_path, monkeypatch):
    t_file = tmp_path / "cli_transcript.jsonl"
    raw_content = b'{"msg": "cli test"}\n'
    t_file.write_bytes(raw_content)
    nbytes = len(raw_content)
    expected_digest = f"sha256:{hashlib.sha256(raw_content).hexdigest()}"
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(t_file))

    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id="cli-conv",
        digest=expected_digest, nbytes=str(nbytes),
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    export_path = tmp_path / "cli_exported.jsonl"

    # 1. --export without --audit should fail
    with pytest.raises(SystemExit):
        verify_signoff.main(["--repo", str(repo), "--export", str(export_path)])

    # 2. --audit with --export should succeed and write snapshot
    rc = verify_signoff.main(["--repo", str(repo), "--audit", "HEAD", "--export", str(export_path)])
    assert rc == 0
    assert export_path.is_file()
    assert export_path.read_bytes() == raw_content


def test_check_history_preserves_target_ref_name(repo):
    reviewed, tree = attest_head(repo)
    payload = attestation_message(reviewed, tree)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, reviewed)

    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    assert ok is True
    # Crucial regression test: must not be shadowed by refs/notes/signoff-verify
    assert lines[0] == "PASS: 1 valid attestation(s) in HEAD history"
    assert "refs/notes" not in lines[0]


def test_check_history_multi_block_notes(repo):
    commit_file(repo, "feat1.txt", "1\n", "feat1")
    sha1 = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree1 = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    commit_file(repo, "feat2.txt", "2\n", "feat2")
    sha2 = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree2 = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    block1 = attestation_message(sha1, tree1)
    block2 = attestation_message(sha2, tree2)
    combined = f"{block1}\n\n{block2}"

    # Attach concatenated note blocks to sha2 (what `git notes append` produces).
    # Blocks are judged one by one; each counts only if it describes the object
    # the note hangs on (verify-v1.6, as head mode always did): block2 attests
    # sha2 and counts; block1 attests sha1 from a note on sha2 and does not,
    # although sha1 is in this history — a note on X is evidence about X only.
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", combined, sha2)

    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=2)
    text = "\n".join(lines)
    assert not ok, text
    assert "FAIL: 1 valid attestation(s) in HEAD history (required 2)" in lines[0]
    assert f"valid (note on {sha2[:7]}): reviewed={sha2[:7]}" in text
    assert f"invalid (note on {sha2[:7]}): attests commit {sha1[:7]} / tree {tree1[:7]}, not the object it is attached to ({sha2[:7]})" in text

    # the same two blocks each on their own object: two attestations
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-f", "-m", block2, sha2)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", block1, sha1)
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=2)
    assert ok, lines
    assert "PASS: 2 valid attestation(s) in HEAD history" in lines[0]


def test_check_audit_harness_claude_code_worktree_fallback(repo, tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    root_str = str(repo.resolve())
    main_slug = root_str.replace("/", "-")
    conv_id = "claude-worktree-session"

    # Transcript saved under main repo slug
    claude_dir = home / ".claude" / "projects" / main_slug
    claude_dir.mkdir(parents=True, exist_ok=True)
    transcript_file = claude_dir / f"{conv_id}.jsonl"
    raw_content = b'{"role": "assistant", "content": "worktree audit"}\n'
    transcript_file.write_bytes(raw_content)
    nbytes = len(raw_content)
    expected_digest = f"sha256:{hashlib.sha256(raw_content).hexdigest()}"

    # Create linked git worktree
    wt_dir = tmp_path / "worktree_claude"
    git(repo, "worktree", "add", "-b", "wt-branch", str(wt_dir))

    reviewed = git(wt_dir, "rev-parse", "HEAD").stdout.strip()
    tree = git(wt_dir, "rev-parse", "HEAD^{tree}").stdout.strip()
    msg = audit_attestation_message(
        reviewed, tree, harness_id="claude-code", conv_id=conv_id,
        digest=expected_digest, nbytes=str(nbytes),
    )
    git(wt_dir, "commit", "--allow-empty", "-m", msg)

    # Auditing from inside the worktree should resolve transcript from main repo slug
    ok, lines = verify_signoff.check_audit(str(wt_dir), "HEAD")
    assert ok is True
    assert any("VALID MATCH" in line for line in lines)


def test_check_audit_rejects_unrelated_reviewed_commit_sha(repo):
    # A commit with valid trailers but pointing to an unrelated commit and tree
    unrelated_sha = "a" * 40
    unrelated_tree = "b" * 40
    msg = audit_attestation_message(
        unrelated_sha,
        unrelated_tree,
        harness_id="generic-file",
        conv_id="some-conv",
        digest="sha256:" + "c" * 64,
        nbytes="100",
    )
    commit_file(repo, "normal_file.txt", "normal content", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert len(lines) == 1 and lines[0].startswith("FAIL: HEAD is a malformed attestation commit: ")
    assert "attestation commit does not attest its parent" in lines[0]


def test_check_audit_fetches_origin_notes(repo, monkeypatch):
    fetched_cmds = []
    original_git = verify_signoff.git

    def tracking_git(repo_arg, *args, **kwargs):
        if "fetch" in args and "origin" in args:
            fetched_cmds.append(list(args))
            return subprocess.CompletedProcess(["git", *args], 0, "", "")
        return original_git(repo_arg, *args, **kwargs)

    monkeypatch.setattr(verify_signoff, "git", tracking_git)

    # Calling main with --audit should trigger origin notes fetch
    verify_signoff.main(["--repo", str(repo), "--audit", "HEAD"])
    assert any(
        cmd[0] == "fetch" and cmd[1] == "origin" and "+refs/notes/signoff:refs/notes/signoff-verify" in cmd[2]
        for cmd in fetched_cmds
    )


def test_split_attestation_blocks_three_blocks():
    block1 = (
        "[SIGNOFF 2026-09-01T12:00:00Z]\n"
        "Signoff-Spec-Version: 0.1.0\n"
        "Signoff-Status: passed\n"
        "Signoff-Reviewed-Commit-SHA: 1111111111111111111111111111111111111111\n"
        "Signoff-Reviewed-Tree-SHA: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n"
        "Signoff-Agent: model=claude harness=test\n"
        "Signoff-Human: user@example.com\n"
    )
    block2 = (
        "[SIGNOFF 2026-09-02T12:00:00Z]\n"
        "Signoff-Spec-Version: 0.1.0\n"
        "Signoff-Status: passed\n"
        "Signoff-Reviewed-Commit-SHA: 2222222222222222222222222222222222222222\n"
        "Signoff-Reviewed-Tree-SHA: bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n"
        "Signoff-Agent: model=claude harness=test\n"
        "Signoff-Human: user@example.com\n"
    )
    block3 = (
        "[SIGNOFF 2026-09-03T12:00:00Z]\n"
        "Signoff-Spec-Version: 0.1.0\n"
        "Signoff-Status: passed\n"
        "Signoff-Reviewed-Commit-SHA: 3333333333333333333333333333333333333333\n"
        "Signoff-Reviewed-Tree-SHA: cccccccccccccccccccccccccccccccccccccccc\n"
        "Signoff-Agent: model=claude harness=test\n"
        "Signoff-Human: user@example.com\n"
    )
    combined = f"{block1}\n{block2}\n\n{block3}"
    blocks = verify_signoff.split_attestation_blocks(combined)
    assert len(blocks) == 3
    assert "1111111111111111111111111111111111111111" in blocks[0]
    assert "2222222222222222222222222222222222222222" in blocks[1]
    assert "3333333333333333333333333333333333333333" in blocks[2]


def test_check_audit_harness_codex_cli(repo, tmp_path, monkeypatch):
    codex_home = tmp_path / "codex_home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    conv_id = "codex-session-abc"

    # Codex stores sessions in date-partitioned paths: sessions/YYYY/MM/DD/rollout-*-<id>.jsonl
    session_dir = codex_home / "sessions" / "2026" / "09" / "04"
    session_dir.mkdir(parents=True)
    transcript_file = session_dir / f"rollout-20260904-123456-{conv_id}.jsonl"
    raw_content = b'{"role": "user", "content": "codex prompt"}\n'
    transcript_file.write_bytes(raw_content)

    nbytes = len(raw_content)
    expected_digest = f"sha256:{hashlib.sha256(raw_content).hexdigest()}"

    commit_file(repo, "codex_feature.py", "x = 1\n", "add codex feature")
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    msg = audit_attestation_message(
        reviewed, tree, harness_id="codex-cli", conv_id=conv_id,
        digest=expected_digest, nbytes=str(nbytes),
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert any("VALID MATCH" in line for line in lines)


def test_check_audit_generic_file_missing_env(repo, monkeypatch):
    monkeypatch.delenv("GIT_SIGNOFF_TRANSCRIPT_FILE", raising=False)
    conv_id = "session-not-a-file-id"

    commit_file(repo, "generic_feature.py", "y = 2\n", "add generic feature")
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    msg = audit_attestation_message(
        reviewed, tree, harness_id="generic-file", conv_id=conv_id,
        digest="sha256:" + "0" * 64, nbytes="50",
    )
    git(repo, "commit", "--allow-empty", "-m", msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert any("GIT_SIGNOFF_TRANSCRIPT_FILE" in line for line in lines)
    assert lines[1:] == [f"  Reviewed commit: {reviewed}", f"  Attestation: {_sha(repo)}"]


@pytest.mark.parametrize(
    "fields, problem",
    [
        ({"nbytes": "many"}, "FAIL: Malformed Signoff-Transcript-Bytes 'many'"),
        ({"nbytes": "-1"}, "FAIL: Malformed Signoff-Transcript-Bytes '-1'"),
        ({"harness_id": "some-other-harness"}, "FAIL: Unsupported or unknown harness 'some-other-harness'"),
    ],
)
def test_check_audit_names_the_record_whose_transcript_it_could_not_look_for(repo, monkeypatch, fields, problem):
    monkeypatch.delenv("GIT_SIGNOFF_TRANSCRIPT_FILE", raising=False)
    reviewed, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "commit", "-q", "--allow-empty", "-m", audit_attestation_message(reviewed, tree, **fields))
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert lines == [problem, f"  Reviewed commit: {reviewed}", f"  Attestation: {_sha(repo)}"]


def test_check_audit_rejects_malformed_trailers(repo):
    commit_file(repo, "target.py", "z = 3\n", "target commit")
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    # Create attestation with invalid status
    bad_msg = (
        f"[SIGNOFF {reviewed[:7]}]: bad status\n\n"
        f"Signoff-Spec-Version: 1.0\n"
        f"Signoff-Status: INVALID_STATUS\n"
        f"Signoff-Reviewed-Commit-SHA: {reviewed}\n"
        f"Signoff-Reviewed-Tree-SHA: {tree}\n"
        f"Signoff-Verified-By: test@example.com\n"
        f"Signoff-Conversation-ID: some-id\n"
        f"Signoff-Transcript-Digest: sha256:{'0'*64}\n"
        f"Signoff-Transcript-Bytes: 10\n"
        f"Signoff-Harness-ID: generic-file\n"
    )
    git(repo, "commit", "--allow-empty", "-m", bad_msg)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert lines == ["FAIL: HEAD is a malformed attestation commit: invalid Signoff-Status 'INVALID_STATUS'"]


# --- Audit: the byte count, and which record is audited (verify-v1.8) ---
#
# --audit answers one question: is this local file the transcript an attestation
# names? Until verify-v1.8 it could say yes about fewer bytes than the
# attestation records, and it chose the attestation by its own rules, which
# were not the gate's.


def test_check_audit_fails_when_the_transcript_is_shorter_than_the_attested_byte_count(repo, tmp_path, monkeypatch):
    """An attestation names a digest and a byte count. A file that holds fewer
    bytes is not the attested transcript, even when the digest is that of the
    bytes it does hold: --audit hashed whatever it could read and reported a
    match over a count it never looked at."""
    transcript = tmp_path / "transcript.jsonl"
    held = b'{"msg": "all there is"}\n'
    transcript.write_bytes(held)
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    reviewed, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    claimed = len(held) + 100
    git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(held, reviewed, tree, "conv-short", nbytes=claimed))
    attestation = _sha(repo)
    exported = tmp_path / "exported.jsonl"

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD", export_path=str(exported))
    assert ok is False
    assert lines == [
        f"❌ MISMATCH: Transcript at {transcript} holds {len(held)} bytes, fewer than the {claimed} the attestation "
        "records (Signoff-Transcript-Bytes)",
        f"  Reviewed commit: {reviewed}",
        f"  Attestation: {attestation}",
    ]
    assert not exported.exists()  # nothing is exported from a file that failed the audit


def test_check_audit_still_matches_after_bytes_are_appended_to_the_transcript(repo, tmp_path, monkeypatch):
    """A session goes on after the signoff and its transcript file grows. The
    attested bytes are the first Signoff-Transcript-Bytes of it, and the export
    is those bytes and no more."""
    transcript = tmp_path / "transcript.jsonl"
    snapshot = b'{"msg": "the interview"}\n'
    transcript.write_bytes(snapshot)
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    reviewed, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(snapshot, reviewed, tree, "conv-grows"))
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok, lines

    with open(transcript, "ab") as stream:
        stream.write(b'{"msg": "the session went on"}\n' * 50_000)  # well past one read
    exported = tmp_path / "exported.jsonl"
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD", export_path=str(exported))
    assert ok, lines
    assert "VALID MATCH" in lines[0]
    assert f"  Bytes verified: {len(snapshot)}" in lines
    assert exported.read_bytes() == snapshot


def test_check_audit_reads_a_snapshot_larger_than_one_read(repo, tmp_path, monkeypatch):
    transcript = tmp_path / "transcript.jsonl"
    snapshot = b'{"msg": "a long interview"}\n' * 100_000  # 2.7 MB
    transcript.write_bytes(snapshot + b"later\n")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    reviewed, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(snapshot, reviewed, tree, "conv-long"))
    exported = tmp_path / "exported.jsonl"
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD", export_path=str(exported))
    assert ok, lines
    assert f"  Bytes verified: {len(snapshot)}" in lines
    assert exported.read_bytes() == snapshot


@pytest.mark.parametrize("claimed", [2**40, 10**30])
def test_check_audit_fails_cleanly_on_a_byte_count_no_file_holds(repo, tmp_path, monkeypatch, claimed):
    """The count is read from a commit message or a note, which anyone can
    write. It does not decide how much memory the audit asks for."""
    transcript = tmp_path / "transcript.jsonl"
    held = b"a short file\n"
    transcript.write_bytes(held)
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    reviewed, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(held, reviewed, tree, "conv-huge", nbytes=claimed))
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert f"holds {len(held)} bytes, fewer than the {claimed} the attestation records" in lines[0]


def test_check_audit_names_the_record_it_audited(repo, tmp_path, monkeypatch):
    """Which attestation was checked is part of the answer: the commit that
    was reviewed, and the attestation commit or the note the record came from."""
    transcript = tmp_path / "transcript.jsonl"
    content = b"the interview\n"
    transcript.write_bytes(content)
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
    reviewed, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(content, reviewed, tree, "conv-named"))
    attestation = _sha(repo)

    for target in ("HEAD", attestation):
        ok, lines = verify_signoff.check_audit(str(repo), target)
        assert ok and lines == [
            f"✅ VALID MATCH: Transcript SHA-256 matches {digest}",
            f"  Reviewed commit: {reviewed}",
            f"  Attestation: {attestation}",
            "  Harness: generic-file",
            "  Conversation ID: conv-named",
            f"  Bytes verified: {len(content)}",
        ]

    # A later commit with the same tree is covered by the attestation in its history.
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok and lines[1:3] == [f"  Reviewed commit: {reviewed}", f"  Attestation: {attestation}"]

    # After a squash merge only the note on the tree is left, and there is no attestation commit to name.
    squashed = init_repo(tmp_path / "squashed")
    commit_file(squashed, "a.txt", "hello", "squash-merged")
    assert _sha(squashed, "HEAD^{tree}") == tree
    git(squashed, "notes", "--ref=refs/notes/signoff", "add", "-m", _record_for(content, reviewed, tree, "conv-named"), tree)
    ok, lines = verify_signoff.check_audit(str(squashed), "HEAD")
    assert ok and lines[1:3] == [f"  Reviewed commit: {reviewed}", f"  Found in: note on tree {tree[:7]}"]
    assert not any(line.startswith("  Attestation:") for line in lines)

    # The record is named when the transcript does not match it, too.
    transcript.write_bytes(b"another file!\n")
    ok, lines = verify_signoff.check_audit(str(repo), attestation)
    assert not ok and "MISMATCH" in lines[0]
    assert lines[1:] == [f"  Reviewed commit: {reviewed}", f"  Attestation: {attestation}"]


@pytest.mark.parametrize("declares_its_own_tree", [False, True])
def test_check_audit_refuses_an_attestation_commit_that_carries_a_change(repo, tmp_path, monkeypatch, declares_its_own_tree):
    """--audit was given an attestation commit that also changes a file. It is
    malformed, as it is at the gate, and nothing is audited in its place: not a
    note on the tree it produced, and not its own trailers on the strength of
    naming that tree."""
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_bytes(b"the interview\n")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    reviewed, parent_tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    (repo / "smuggled.txt").write_text("not reviewed")
    git(repo, "add", "smuggled.txt")
    own_tree = git(repo, "write-tree").stdout.strip()
    declared = own_tree if declares_its_own_tree else parent_tree
    git(repo, "commit", "-q", "-m", _record_for(transcript.read_bytes(), reviewed, declared, "conv-smuggle"))
    note = _record_for(transcript.read_bytes(), reviewed, own_tree, "conv-note")
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", note, own_tree)

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert not ok
    assert len(lines) == 1 and lines[0].startswith("FAIL: HEAD is a malformed attestation commit: ")
    assert "attestation commit is not empty" in lines[0]
    assert lines == verify_signoff.check_head(str(repo), "HEAD")[1]


def test_check_audit_refuses_an_attestation_commit_with_two_parents(repo, tmp_path, monkeypatch):
    """An attestation commit has one parent. One with two is a merge that kept
    its first parent's tree and dropped the other side, and the attestation of
    the first parent says nothing about that."""
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_bytes(b"the interview\n")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    reviewed, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "checkout", "-q", "-b", "other")
    other = commit_file(repo, "other.txt", "other work", "work on other")
    message = _record_for(transcript.read_bytes(), reviewed, tree, "conv-merge")
    merged = git(repo, "commit-tree", tree, "-p", reviewed, "-p", other, "-m", message).stdout.strip()

    ok, lines = verify_signoff.check_audit(str(repo), merged)
    assert not ok
    assert lines == [
        f"FAIL: {merged} is a malformed attestation commit: attestation commit has 2 parents "
        "(an attestation commit has exactly one)"
    ]


def test_check_audit_refuses_a_rebased_attestation_commit_and_audits_nothing_in_its_place(repo, tmp_path, monkeypatch):
    """A rebase or a cherry-pick gives an attestation commit a new parent, which
    it does not attest. --audit of it went on into the history and audited an
    older attestation of the tree it now sits on, without saying so."""
    older = tmp_path / "older.jsonl"
    older.write_bytes(b"an older interview\n")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(older))
    base, base_tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(older.read_bytes(), base, base_tree, "conv-older"))
    start = _sha(repo)
    attestation = _attested_with_transcript(repo, "feature", b"the feature interview\n", start=start)
    git(repo, "checkout", "-q", "main")
    git(repo, "cherry-pick", "--allow-empty", attestation)
    rebased = _sha(repo)
    assert _sha(repo, f"{rebased}~1") == start and _sha(repo, f"{rebased}^{{tree}}") == base_tree

    ok, lines = verify_signoff.check_audit(str(repo), rebased)
    assert not ok
    assert lines == [
        f"FAIL: {rebased} is a malformed attestation commit: attestation commit does not attest its parent; "
        "attestation does not attest its parent's tree"
    ]
    # The older attestation is still there to be audited, under its own name.
    ok, lines = verify_signoff.check_audit(str(repo), start)
    assert ok, lines


def test_check_audit_does_not_take_trailers_from_a_commit_that_is_not_an_attestation_commit(repo):
    """Anyone can write trailers into a commit message, and a squash merge
    copies them there. They are an attestation where the gate reads one: in an
    attestation commit, or in a note. --audit took them from any commit whose
    message named its own tree, and reported the attestation as verified."""
    (repo / "feature.txt").write_text("work")
    git(repo, "add", "feature.txt")
    tree = git(repo, "write-tree").stdout.strip()
    payload = audit_attestation_message(
        _sha(repo), tree, harness_id="unknown", conv_id="unavailable", digest="unavailable", nbytes="unavailable",
        status="VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST",
    )
    git(repo, "commit", "-q", "-m", "Add the feature (#12)\n\n" + payload.split("\n\n", 1)[1])
    assert _sha(repo, "HEAD^{tree}") == tree

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert not ok
    assert lines == ["FAIL: No signoff attestation found for HEAD"]
    assert not verify_signoff.check_head(str(repo), "HEAD")[0]


@pytest.mark.parametrize("where", ["note", "history"])
def test_check_audit_does_not_audit_a_record_the_gate_calls_invalid(repo, tmp_path, monkeypatch, where):
    """A payload the gate rejects is no attestation for the audit either, in a
    note or in the history, however well its digest matches the file."""
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_bytes(b"the interview\n")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    reviewed, tree = _sha(repo), _sha(repo, "HEAD^{tree}")
    payload = _record_for(transcript.read_bytes(), reviewed, tree, "conv-v2").replace(
        "Signoff-Spec-Version: 1.0", "Signoff-Spec-Version: 2.0"
    )
    if where == "note":
        git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", payload, tree)
    else:
        git(repo, "commit", "-q", "--allow-empty", "-m", payload)
        git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert not ok
    assert lines == ["FAIL: No signoff attestation found for HEAD"]
    assert not verify_signoff.check_head(str(repo), "HEAD")[0]


def test_check_audit_stops_at_the_first_interview_with_a_digest_in_the_history(repo, tmp_path, monkeypatch):
    """Nothing ranks above an interview with a transcript digest, so the lookup
    ends there as the gate's does, and a long history is not judged in full."""
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_bytes(b"the newest interview\n")
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    tree = _sha(repo, "HEAD^{tree}")
    for conv_id, content in (("oldest", b"the oldest interview\n"), ("middle", b"the middle interview\n"),
                             ("newest", transcript.read_bytes())):
        git(repo, "commit", "-q", "--allow-empty", "-m", _record_for(content, _sha(repo), tree, conv_id))
    newest = _sha(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")

    judged = []
    commit_evidence = verify_signoff.commit_evidence

    def counting(repo_path, sha, trailers):
        judged.append(sha)
        return commit_evidence(repo_path, sha, trailers)

    monkeypatch.setattr(verify_signoff, "commit_evidence", counting)
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok, lines
    assert f"  Attestation: {newest}" in lines
    assert judged == [newest]


def test_extract_attestation_trailers_returns_what_the_audit_would_check(repo):
    assert verify_signoff.extract_attestation_trailers(str(repo), "HEAD") is None
    reviewed, _ = attest_head(repo)
    assert verify_signoff.extract_attestation_trailers(str(repo), "HEAD")["Signoff-Reviewed-Commit-SHA"] == [reviewed]
    assert verify_signoff.extract_attestation_trailers(str(repo), "no-such-ref") is None



# --- Trailer-injection hardening (single-valued trailers appear exactly once) ---


def _no_digest_message(reviewed_sha, tree_sha):
    return (
        f"[SIGNOFF {reviewed_sha[:7]}]: human comprehension and risk attestation\n"
        "\n"
        "Signoff-Spec-Version: 1.0\n"
        "Signoff-Status: VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST\n"
        "Signoff-Timestamp: 2026-09-01T00:00:00Z\n"
        f"Signoff-Reviewed-Commit-SHA: {reviewed_sha}\n"
        f"Signoff-Reviewed-Tree-SHA: {tree_sha}\n"
        "Signoff-Transcript-Digest: unavailable\n"
        "Signoff-Transcript-Bytes: unavailable\n"
        "Signoff-Verified-By: tester@example.com\n"
    )


def test_validate_single_rejects_repeated_single_valued_trailers():
    payload = attestation_message("1" * 40, "2" * 40) + "Signoff-Reviewed-Tree-SHA: " + "3" * 40 + "\n"
    trailers = verify_signoff.parse_trailers(payload)
    assert verify_signoff.validate(trailers) == []  # structurally well-formed values
    problems = verify_signoff.validate_single(trailers)
    assert any("duplicate Signoff-Reviewed-Tree-SHA" in p for p in problems)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("Signoff-Spec-Version", "1.0"),
        ("Signoff-Status", "VERIFIED_BY_HUMAN"),
        ("Signoff-Timestamp", "2026-09-01T00:00:00Z"),
        ("Signoff-Base-SHA", "4" * 40),
        ("Signoff-Reviewed-Commit-SHA", "1" * 40),
        ("Signoff-Reviewed-Tree-SHA", "2" * 40),
        ("Signoff-Harness-ID", "claude-code"),
        ("Signoff-Conversation-ID", "0f6f5e3a-7c1d-4b62-9d3e-2a1b4c5d6e7f"),
        ("Signoff-Transcript-Digest", "sha256:" + "0123456789abcdef" * 4),
        ("Signoff-Transcript-Bytes", "1024"),
        ("Signoff-Transcript-Escrow", "refs/heads/gsa-escrow/" + "a" * 32),
        ("Signoff-Verified-By", "tester@example.com"),
        ("Signoff-Agent", "claude"),
    ],
)
def test_every_single_valued_trailer_is_rejected_when_it_appears_twice(key, value):
    """The keys are written out here, not read from the verifier, so that taking
    one off the verifier's list fails a test. A released pin is never moved."""
    once = attestation_message("1" * 40, "2" * 40)
    if key not in verify_signoff.parse_trailers(once):
        once += f"{key}: {value}\n"
    assert verify_signoff.validate_single(verify_signoff.parse_trailers(once)) == []
    twice = verify_signoff.parse_trailers(once + f"{key}: {value}\n")
    assert any(f"duplicate {key}" in problem for problem in verify_signoff.validate_single(twice))


def test_head_mode_rejects_an_attestation_that_names_two_escrow_archives(repo):
    """One attestation, one archive (verify-v1.8). A second locator would let the
    record point a reader at an archive that is not the reviewed conversation's."""
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    locator = "Signoff-Transcript-Escrow: refs/heads/gsa-escrow/"
    one = attestation_message(reviewed, tree) + locator + "a" * 32 + "\n"
    git(repo, "commit", "--allow-empty", "-m", one)
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert ok, "\n".join(lines)
    git(repo, "reset", "-q", "--hard", reviewed)
    git(repo, "commit", "--allow-empty", "-m", one + locator + "b" * 32 + "\n")
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok and "duplicate Signoff-Transcript-Escrow" in "\n".join(lines)


def test_head_mode_rejects_tree_sha_injected_via_tradeoff_text(repo):
    """A tradeoff containing a newline + a second Reviewed-Tree-SHA line must not
    let a later unreviewed commit with that tree pass the PR gate via history."""
    # Stage the future (unreviewed) content and learn its tree without committing.
    (repo / "evil.sh").write_text("rm -rf /\n")
    git(repo, "add", "evil.sh")
    future_tree = git(repo, "write-tree").stdout.strip()
    git(repo, "reset", "-q")  # unstage; keep the file untracked for now
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    injected = attestation_message(reviewed, tree) + (
        "Signoff-Tradeoff: accepted\n" f"Signoff-Reviewed-Tree-SHA: {future_tree}\n"
    )
    git(repo, "commit", "--allow-empty", "-m", injected)
    # The attestation commit itself is malformed at the tip.
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok
    assert "duplicate Signoff-Reviewed-Tree-SHA" in "\n".join(lines)
    # Now land the unreviewed commit; its tree equals the injected value.
    git(repo, "add", "evil.sh")
    git(repo, "commit", "-q", "-m", "unreviewed")
    assert git(repo, "rev-parse", "HEAD^{tree}").stdout.strip() == future_tree
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert not ok, "\n".join(lines)


def test_history_mode_reports_duplicate_single_valued_trailer_as_invalid(repo):
    reviewed, tree = attest_head(repo)
    commit_file(repo, "b.txt", "x", "more work")
    reviewed2 = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree2 = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        attestation_message(reviewed2, tree2) + "Signoff-Status: VERIFIED_BY_HUMAN\n",
    )
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    text = "\n".join(lines)
    assert ok
    assert "1 valid attestation(s)" in lines[0]
    assert "duplicate Signoff-Status" in text


def test_head_mode_squash_passes_when_note_holds_no_digest_then_digest_blocks(repo, tmp_path):
    """Re-attesting the same commit (first without a transcript, then with one)
    appends two blocks to the same note; the squash-merge tree lookup must
    evaluate them per block, not as one payload with two statuses."""
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    squashed = init_repo(tmp_path / "squashed")
    commit_file(squashed, "a.txt", "hello", "squash-merged")
    assert git(squashed, "rev-parse", "HEAD^{tree}").stdout.strip() == tree
    git(squashed, "notes", "--ref=refs/notes/signoff", "add", "-m", _no_digest_message(reviewed, tree), "HEAD^{tree}")
    git(squashed, "notes", "--ref=refs/notes/signoff", "append", "-m", attestation_message(reviewed, tree), "HEAD^{tree}")
    ok, lines = verify_signoff.check_head(str(squashed), "HEAD")
    assert ok, "\n".join(lines)
    assert "status=VERIFIED_BY_HUMAN " in lines[1] or "status=VERIFIED_BY_HUMAN\n" in lines[1] + "\n"


def test_head_mode_accepts_cat_sort_uniq_merged_note_on_the_verified_object(repo, tmp_path):
    """A cat_sort_uniq-merged note cannot be split into attestations; it is
    accepted only on the strength of its attachment to the verified object."""
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    a = attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n"
    b = attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n"
    merged = "\n".join(sorted(set(a.splitlines()) | set(b.splitlines()))) + "\n"
    squashed = init_repo(tmp_path / "squashed")
    commit_file(squashed, "a.txt", "hello", "squash-merged")
    git(squashed, "notes", "--ref=refs/notes/signoff", "add", "-m", merged, "HEAD^{tree}")
    ok, lines = verify_signoff.check_head(str(squashed), "HEAD")
    assert ok, "\n".join(lines)
    assert "merged" in lines[0]


def test_head_mode_merged_note_does_not_anchor_an_unrelated_tree(repo, tmp_path):
    """Membership in a merged note attached to object X anchors only X."""
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    other = init_repo(tmp_path / "other")
    commit_file(other, "z.txt", "unrelated", "unrelated work")
    other_tree = git(other, "rev-parse", "HEAD^{tree}").stdout.strip()
    a = attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n"
    b = attestation_message(reviewed, other_tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n"
    merged = "\n".join(sorted(set(a.splitlines()) | set(b.splitlines()))) + "\n"
    # Note lives on `tree`, but `other` is verified: nothing is attached to other_tree.
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", merged, tree)
    ok, _ = verify_signoff.check_head(str(other), "HEAD")
    assert not ok


def test_history_mode_counts_cat_sort_uniq_merged_note_once(repo):
    reviewed, tree = attest_head(repo)
    a = attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n"
    b = attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n"
    merged = "\n".join(sorted(set(a.splitlines()) | set(b.splitlines()))) + "\n"
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", merged, tree)
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    text = "\n".join(lines)
    assert ok
    assert "invalid" not in text, text
    # The commit payload and the merged note describe the same reviewed commit: one attestation.
    assert "1 valid attestation(s)" in lines[0]


def _merge_tree_notes_cat_sort_uniq(repo, tree, *payloads):
    """Attach each payload to `tree` in its own notes ref and merge them into
    refs/notes/signoff with git's real cat_sort_uniq strategy (gsa-core §2.5)."""
    for i, payload in enumerate(payloads):
        git(repo, "notes", f"--ref=refs/notes/side{i}", "add", "-m", payload, tree)
    git(repo, "update-ref", "refs/notes/signoff", "refs/notes/side0")
    for i in range(1, len(payloads)):
        git(repo, "notes", "--ref=refs/notes/signoff", "merge", "-s", "cat_sort_uniq", f"refs/notes/side{i}")
    merged = git(repo, "notes", "--ref=refs/notes/signoff", "show", tree).stdout
    distinct = {line for p in payloads for line in p.splitlines() if line.startswith("Signoff-Reviewed-Commit-SHA:")}
    assert merged.count("Signoff-Reviewed-Commit-SHA") == len(distinct), merged
    return merged


def test_history_mode_merged_note_adds_nothing_over_the_attestations_it_was_merged_from(repo):
    """Regression (external review of 8252d0a): two attested commits share a
    tree; their tree notes are merged with git's cat_sort_uniq. The blob names
    both reviewed commits, and keyed by its whole SHA tuple it counted as a
    third attestation, so `--require 3` passed on two. The unit of counting is
    the reviewed commit: the blob adds nothing here."""
    a, tree = attest_head(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "same tree, second commit")
    b = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert git(repo, "rev-parse", "HEAD^{tree}").stdout.strip() == tree
    attest_head(repo)
    _merge_tree_notes_cat_sort_uniq(
        repo, tree,
        attestation_message(a, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n",
        attestation_message(b, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n",
    )
    ok, lines = verify_signoff.check_history(str(repo), "main", require=2)
    text = "\n".join(lines)
    assert ok, text
    assert "PASS: 2 valid attestation(s)" in lines[0]
    assert "cat_sort_uniq-merged" not in text  # nothing left for the blob to add, so it is not listed
    ok, lines = verify_signoff.check_history(str(repo), "main", require=3)
    assert not ok and "2 valid attestation(s)" in lines[0], lines


def test_history_mode_merged_note_as_the_only_evidence_counts_each_reviewed_commit_once(repo):
    """The blob's other side: both attestation commits are gone (squashed
    away), the merged tree note is all that survives, and it names two
    reviewed commits that are in main's history — two attestations, once each,
    however many blobs repeat them."""
    a = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    git(repo, "commit", "-q", "--allow-empty", "-m", "same tree, second commit")
    b = git(repo, "rev-parse", "HEAD").stdout.strip()
    _merge_tree_notes_cat_sort_uniq(
        repo, tree,
        attestation_message(a, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n",
        attestation_message(b, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n",
    )
    ok, lines = verify_signoff.check_history(str(repo), "main", require=2)
    text = "\n".join(lines)
    assert ok, text
    assert "PASS: 2 valid attestation(s)" in lines[0]
    assert "(cat_sort_uniq-merged)" in text and "(2 reviewed commit(s) counted)" in text
    # the same blob on the commit too: the reviewed commits are already counted
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", git(repo, "notes", "--ref=refs/notes/signoff", "show", tree).stdout, b)
    ok, lines = verify_signoff.check_history(str(repo), "main", require=3)
    assert not ok and "2 valid attestation(s)" in lines[0], lines


def test_history_mode_merged_note_does_not_revive_a_stale_attestation_merged_into_it(repo):
    """Regression (external review of d263bc6): with `notes.rewriteRef`, a rebase
    copies F's note onto its rewrite F'. F' is then attested for real and the
    two notes on F' are merged with cat_sort_uniq. The blob anchors F' (one of
    its claims is F' itself), and counting every SHA inside it revived F, which
    main does not carry. A blob counts only the reviewed commits this history
    supports on its own: reachable, and the object the blob hangs on or of the
    tree it hangs on."""
    git(repo, "config", "notes.rewriteRef", "refs/notes/signoff")
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    stale, stale_tree = attest_head(repo)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(stale, stale_tree), stale)
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "c.txt", "main work", "advance main")
    git(repo, "checkout", "-q", "feature")
    git(repo, "rebase", "-q", "main")
    git(repo, "reset", "-q", "--hard", "HEAD~1")  # drop the rebased (invalid) attestation commit; keep F'
    rewritten = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert git(repo, "notes", "--ref=refs/notes/signoff", "show", rewritten).stdout  # the copied stale note
    reviewed, tree = attest_head(repo)  # a real attestation of F'
    assert reviewed == rewritten
    git(repo, "notes", "--ref=refs/notes/live", "add", "-m", attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n", reviewed)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--ff-only", "feature")

    ok, lines = verify_signoff.check_history(str(repo), "main", require=1)
    assert ok and "1 valid attestation(s)" in lines[0], lines  # before the merge: the stale note is invalid on F'

    git(repo, "notes", "--ref=refs/notes/signoff", "merge", "-s", "cat_sort_uniq", "refs/notes/live")
    blob = git(repo, "notes", "--ref=refs/notes/signoff", "show", rewritten).stdout
    assert blob.count("Signoff-Reviewed-Commit-SHA") == 2
    ok, lines = verify_signoff.check_history(str(repo), "main", require=2)
    text = "\n".join(lines)
    assert not ok, text
    assert "1 valid attestation(s)" in lines[0]
    assert f"not counted (note on {rewritten[:7]} (cat_sort_uniq-merged)): reviewed commit(s) {stale[:7]} are not in main history" in text


def test_history_mode_counts_a_reviewed_commit_repeated_inside_one_merged_note_once(repo):
    """Regression (external review of d263bc6): appending a merged note to
    itself repeats every line, so the blob names the same reviewed commit
    twice. Distinct commits are counted, not lines."""
    a = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    git(repo, "commit", "-q", "--allow-empty", "-m", "same tree, second commit")
    b = git(repo, "rev-parse", "HEAD").stdout.strip()
    blob = _merge_tree_notes_cat_sort_uniq(
        repo, tree,
        attestation_message(a, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n",
        attestation_message(b, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n",
    )
    git(repo, "notes", "--ref=refs/notes/signoff", "append", "-m", blob, tree)
    doubled = git(repo, "notes", "--ref=refs/notes/signoff", "show", tree).stdout
    assert doubled.count("Signoff-Reviewed-Commit-SHA") == 4
    ok, lines = verify_signoff.check_history(str(repo), "main", require=2)
    assert ok and "2 valid attestation(s)" in lines[0], lines
    ok, lines = verify_signoff.check_history(str(repo), "main", require=3)
    assert not ok and "2 valid attestation(s)" in lines[0], lines


def test_history_mode_merged_tree_note_still_covers_a_squash_merge(repo):
    """Regression (external review of c365566): a feature attested twice (the
    two tree notes merged with cat_sort_uniq), then squash-merged onto an
    unchanged base. The blob names one reviewed commit and one tree, and hangs
    on that tree, which the squash tip has. Nothing was lost in the merge —
    every attestation merged in declared that tree — so it is squash evidence
    exactly as an intact tree note is. The strict per-commit rule of c365566
    demanded the squashed-away commit be reachable and rejected it."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "add b.txt")
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    blob = _merge_tree_notes_cat_sort_uniq(
        repo, tree,
        attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n",
        attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n",
    )
    assert blob.count("Signoff-Reviewed-Commit-SHA") == 1 and blob.count("Signoff-Reviewed-Tree-SHA") == 1
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "feature")
    git(repo, "commit", "-q", "-m", "squash: feature")
    assert git(repo, "rev-parse", "HEAD^{tree}").stdout.strip() == tree
    ok, lines = verify_signoff.check_history(str(repo), "main", require=1)
    text = "\n".join(lines)
    assert ok, text
    assert "PASS: 1 valid attestation(s)" in lines[0]
    assert f"valid (note on {tree[:7]} (cat_sort_uniq-merged)): reviewed={reviewed[:7]}" in text
    assert "not counted" not in text
    ok, _ = verify_signoff.check_head(str(repo), "main")
    assert ok  # head mode agreed all along


def test_history_mode_keeps_a_merged_blob_after_an_intact_attestation_is_appended(repo):
    """Regression (external review of e54887d): recovery appends a fresh
    attestation to an existing cat_sort_uniq-merged tree note. The parser
    applied its merge-aware reading only when *no* block was intact, so once
    the appended block validated, the blob's fragments were judged as broken
    attestations and its two reviewed commits vanished: PASS 2 became FAIL 1
    at `--require 2`. The blob is now recognised beside intact blocks."""
    a = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    git(repo, "commit", "-q", "--allow-empty", "-m", "same tree, second commit")
    b = git(repo, "rev-parse", "HEAD").stdout.strip()
    _merge_tree_notes_cat_sort_uniq(
        repo, tree,
        attestation_message(a, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n",
        attestation_message(b, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n",
    )
    ok, lines = verify_signoff.check_history(str(repo), "main", require=2)
    assert ok and "2 valid attestation(s)" in lines[0], lines
    git(repo, "commit", "-q", "--allow-empty", "-m", "same tree, third commit")
    c = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "notes", "--ref=refs/notes/signoff", "append", "-m", attestation_message(c, tree) + "Signoff-Timestamp: 2026-09-03T00:00:00Z\n", tree)
    ok, lines = verify_signoff.check_history(str(repo), "main", require=3)
    text = "\n".join(lines)
    assert ok, text
    assert "PASS: 3 valid attestation(s)" in lines[0]
    assert f"valid (note on {tree[:7]}): reviewed={c[:7]}" in text  # the intact block, judged first
    assert f"valid (note on {tree[:7]} (cat_sort_uniq-merged)): reviewed=" in text and "(2 reviewed commit(s) counted)" in text
    assert "invalid" not in text, text


def test_head_mode_reads_a_merged_blob_beside_an_intact_block_that_does_not_anchor(repo, tmp_path):
    """Head mode, same shape: the intact block appended to the tree note attests
    another commit with another tree and does not anchor the squash tip; the
    blob beside it does. Before, an intact block present meant the blob was
    never consulted."""
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    squashed = init_repo(tmp_path / "squashed")
    commit_file(squashed, "a.txt", "hello", "squash-merged")
    assert git(squashed, "rev-parse", "HEAD^{tree}").stdout.strip() == tree
    _merge_tree_notes_cat_sort_uniq(
        squashed, tree,
        attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-01T00:00:00Z\n",
        attestation_message(reviewed, tree) + "Signoff-Timestamp: 2026-09-02T00:00:00Z\n",
    )
    git(squashed, "notes", "--ref=refs/notes/signoff", "append", "-m", attestation_message("9" * 40, "8" * 40), tree)
    ok, lines = verify_signoff.check_head(str(squashed), "HEAD")
    assert ok, lines
    assert "cat_sort_uniq-merged" in lines[0] or "cat_sort_uniq-merged" in "\n".join(lines)


def test_history_mode_names_a_ref_it_cannot_enumerate_instead_of_skipping_every_note(repo):
    """A missing ref used to yield FAIL 0 plus a 'not in history' line for every
    note — a confident wrong reason. The git error is the reason now, and
    nothing is judged."""
    reviewed, tree = attest_head(repo)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), reviewed)
    ok, lines = verify_signoff.check_history(str(repo), "refs/heads/no-such-branch", require=1)
    assert not ok
    assert lines[0].startswith("FAIL: cannot enumerate refs/heads/no-such-branch: ")
    assert "nothing was judged" in lines[1]
    assert not [line for line in lines if "skipped" in line or "valid" in line]


def test_history_mode_warns_on_a_shallow_checkout(repo, tmp_path):
    """A shallow clone enumerates only what it has; the verifier says so rather
    than reporting the invisible history's notes as outside it."""
    commit_file(repo, "b.txt", "x", "second")
    reviewed, tree = attest_head(repo)
    git(repo, "notes", "--ref=refs/notes/signoff", "add", "-m", attestation_message(reviewed, tree), reviewed)
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "2", f"file://{repo}", str(shallow)], check=True)  # the attestation and the commit it attests; nothing older
    assert git(shallow, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    ok, lines = verify_signoff.check_history(str(shallow), "HEAD", require=1)
    assert ok, lines  # the attestation tip itself is within the shallow history
    assert lines[1].startswith("  warning: shallow checkout"), lines
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    assert not [line for line in lines if "shallow" in line]  # the full clone gets no warning


def test_verifier_exits_loudly_below_python_floor(tmp_path):
    """The verifier runs under whatever python3 a runner or laptop has; below the
    documented floor it must say so instead of dying on a syntax or type error."""
    script = os.path.join(REPO_ROOT, "skills", "git-signoff", "verify_signoff.py")
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import runpy, sys\n"
        "sys.version_info = (3, 9, 18, 'final', 0)\n"
        "sys.argv = ['verify_signoff.py', '--mode', 'history']\n"
        f"runpy.run_path({script!r}, run_name='__main__')\n"
    )
    proc = subprocess.run([sys.executable, str(probe)], capture_output=True, text=True)
    assert proc.returncode == 1
    assert "needs Python 3.10 or newer" in proc.stderr
    assert "3.9" in proc.stderr


# --- stale-pin warning and VERIFIER_PIN consistency ---------------------------


def _fake_pin_remote(tmp_path, tags):
    """Bare repo carrying the given tags, standing in for the upstream repository."""
    remote = tmp_path / "upstream.git"
    remote.mkdir()
    git(remote, "init", "-q", "--bare", "-b", "main")
    seed = init_repo(tmp_path / "seed")
    commit_file(seed, "a.txt", "a", "seed")
    for tag in tags:
        git(seed, "tag", tag)
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-q", "origin", "main", "--tags")
    return str(remote)


def test_verifier_pin_matches_newest_verify_tag_in_tag_workflow():
    """VERIFIER_PIN must be the newest verify-v* pin tag.yml creates, or the
    warning would fire against our own release (or never fire at all)."""
    import re

    wf = open(os.path.join(REPO_ROOT, ".github", "workflows", "tag.yml"), encoding="utf-8").read()
    m = re.search(r"^\s*PINS:\s*(.+?)\s*$", wf, re.MULTILINE)
    assert m, "PINS not declared in tag.yml"
    verify_pins = [p for p in m.group(1).split() if p.startswith("verify-v")]
    newest = max(verify_pins, key=verify_signoff._pin_version)
    assert verify_signoff.VERIFIER_PIN == newest, (verify_signoff.VERIFIER_PIN, verify_pins)
    assert verify_signoff.VERIFIER_PIN in verify_pins


def test_pin_version_parsing():
    assert verify_signoff._pin_version("verify-v1") == (1, 0)
    assert verify_signoff._pin_version("verify-v1.4") == (1, 4)
    assert verify_signoff._pin_version("refs/tags/verify-v2.10") == (2, 10)
    assert verify_signoff._pin_version("init-v7") is None
    assert verify_signoff._pin_version("verify-v1.4-rc1") is None


def test_stale_pin_warning_when_upstream_has_newer_tag(repo, tmp_path, monkeypatch, capsys):
    major, minor = verify_signoff._pin_version(verify_signoff.VERIFIER_PIN)
    newer = f"verify-v{major}.{minor + 1}"
    remote = _fake_pin_remote(tmp_path, ["verify-v1", verify_signoff.VERIFIER_PIN, newer, "init-v11"])
    monkeypatch.delenv("GIT_SIGNOFF_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("GIT_SIGNOFF_PIN_REMOTE", remote)
    attest_head(repo)
    rc = verify_signoff.main(["--repo", str(repo), "--mode", "head"])
    captured = capsys.readouterr()
    assert rc == 0, captured.out  # the warning never changes the verdict
    # stderr carries the warning so stdout stays the verdict for pipelines
    assert f"warning: verifier pin {verify_signoff.VERIFIER_PIN} is behind {newer}" in captured.err
    assert "see verify/README.md" in captured.err
    assert "warning: verifier pin" not in captured.out
    assert captured.out.startswith("PASS")


def test_no_stale_pin_warning_when_upstream_is_not_newer(repo, tmp_path, monkeypatch, capsys):
    remote = _fake_pin_remote(tmp_path, ["verify-v1", "verify-v1.3", verify_signoff.VERIFIER_PIN])
    monkeypatch.delenv("GIT_SIGNOFF_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("GIT_SIGNOFF_PIN_REMOTE", remote)
    attest_head(repo)
    verify_signoff.main(["--repo", str(repo), "--mode", "head"])
    captured = capsys.readouterr()
    assert "warning: verifier pin" not in captured.out + captured.err


def test_stale_pin_check_is_silent_when_remote_unreachable(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GIT_SIGNOFF_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("GIT_SIGNOFF_PIN_REMOTE", str(tmp_path / "no-such-remote"))
    attest_head(repo)
    rc = verify_signoff.main(["--repo", str(repo), "--mode", "head"])
    captured = capsys.readouterr()
    assert rc == 0
    assert "warning: verifier pin" not in captured.out + captured.err
    assert "no-such-remote" not in captured.out + captured.err


def test_stale_pin_check_skipped_by_env(repo, tmp_path, monkeypatch, capsys):
    remote = _fake_pin_remote(tmp_path, ["verify-v9"])
    monkeypatch.setenv("GIT_SIGNOFF_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("GIT_SIGNOFF_PIN_REMOTE", remote)
    attest_head(repo)
    verify_signoff.main(["--repo", str(repo), "--mode", "head"])
    captured = capsys.readouterr()
    assert "warning: verifier pin" not in captured.out + captured.err


def test_version_flag_prints_pin(capsys):
    with pytest.raises(SystemExit) as exc:
        verify_signoff.main(["--version"])
    assert exc.value.code == 0
    assert verify_signoff.VERIFIER_PIN in capsys.readouterr().out



# --- evidence, not trailers (verify-v1.5; docs/attest-any-target.md §2.13) --------


def _complete(reviewed, tree):
    return attestation_message(reviewed, tree)


def test_log_lookup_ignores_a_forged_tree_trailer(repo):
    """The reviewer's construction: an empty [SIGNOFF] commit whose trailer names
    a *later* tree it can predict. Its parent matches the declared reviewed
    commit, but the declared tree is not the parent's tree, so the tree anchor
    is not earned. Before v1.5 this passed head mode on the later commit."""
    a = git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "z.txt").write_text("predicted")
    git(repo, "add", "z.txt")
    predicted_tree = git(repo, "write-tree").stdout.strip()
    git(repo, "reset", "-q")  # unstage; keep the file out of the forged commit
    (repo / "z.txt").unlink()
    git(repo, "commit", "-q", "--allow-empty", "-m", _complete(a, predicted_tree))
    forged = git(repo, "rev-parse", "HEAD").stdout.strip()
    commit_file(repo, "z.txt", "predicted", "the later commit whose tree was predicted")
    later = git(repo, "rev-parse", "HEAD").stdout.strip()
    assert git(repo, "rev-parse", "HEAD^{tree}").stdout.strip() == predicted_tree
    ok, lines = verify_signoff.check_head(str(repo), later)
    assert not ok, lines
    # the forged commit still earns its own commit anchor: a is attested by it
    problems, commit_anchor, tree_anchor = verify_signoff.commit_evidence(str(repo), forged, verify_signoff.parse_trailers(_complete(a, predicted_tree)))
    assert problems == [] and commit_anchor == a and tree_anchor is None
    # and history mode counts it (it is a real attestation of a), once
    ok, hist = verify_signoff.check_history(str(repo), "HEAD", require=1)
    assert ok and "1 valid attestation(s)" in hist[0]


def test_log_lookup_ignores_an_attestation_whose_parent_is_not_the_declared_commit(repo):
    """An attestation committed after a merge, naming the PR head (real in this
    repository's history): the object does not back the claim."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "f.txt", "feature", "feature work")
    pr_head = git(repo, "rev-parse", "HEAD").stdout.strip()
    pr_tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge feature", "feature")
    git(repo, "commit", "-q", "--allow-empty", "-m", _complete(pr_head, pr_tree))
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    assert not ok and "not the declared reviewed commit" in "\n".join(lines)
    ok, lines = verify_signoff.check_head(str(repo), pr_head)
    assert not ok  # pr_head has no attestation in *its* history either


def test_log_lookup_ignores_a_non_empty_attestation_commit_in_history(repo):
    reviewed = git(repo, "rev-parse", "HEAD").stdout.strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    (repo / "smuggled.txt").write_text("payload")
    git(repo, "add", "smuggled.txt")
    git(repo, "commit", "-q", "-m", _complete(reviewed, tree))
    commit_file(repo, "later.txt", "x", "later")
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1)
    assert not ok and "not an empty commit" in "\n".join(lines)


def test_scan_refs_lets_a_merged_pull_requests_head_anchor_a_squash_tip(repo, tmp_path):
    """The positive case the design rests on, without any note: the PR head
    carries a sound attestation; the squash tip has the same tree; the ref the
    action fetched is scanned; a later change to the tree is not covered; a
    ref the caller did not pass is not consulted."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "f.txt", "feature", "feature work")
    attest_head(repo)
    pr_head = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "update-ref", "refs/remotes/pull/7/head", pr_head)  # what the action fetches
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "feature")
    git(repo, "commit", "-q", "-m", "squash: feature (#7)")
    squash = git(repo, "rev-parse", "HEAD").stdout.strip()
    ok, _ = verify_signoff.check_head(str(repo), squash)
    assert not ok  # nothing in main's history, no note
    ok, lines = verify_signoff.check_head(str(repo), squash, scan_refs=("refs/remotes/pull/7/head",))
    assert ok, lines
    assert "via commit" in lines[0] and "refs/remotes/pull/7/head" in lines[0] and "reviewed tree" in lines[0]
    ok, lines = verify_signoff.check_head(str(repo), squash, scan_refs=("refs/remotes/pull/*/head",))
    assert ok, lines  # patterns expand through for-each-ref
    ok, _ = verify_signoff.check_head(str(repo), squash, scan_refs=("refs/remotes/pull/8/head",))
    assert not ok  # a ref that does not exist anchors nothing
    commit_file(repo, "g.txt", "more", "after the squash")
    ok, _ = verify_signoff.check_head(str(repo), "HEAD", scan_refs=("refs/remotes/pull/7/head",))
    assert not ok  # changed tree: not covered
    # CLI surface
    rc = verify_signoff.main(["--repo", str(repo), "--mode", "head", "--target", squash, "--scan-refs", "refs/remotes/pull/7/head"])
    assert rc == 0


def test_scan_refs_apply_the_same_integrity_rules(repo):
    """A forged attestation on a scanned ref is no better than one in history."""
    a = git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "z.txt").write_text("predicted")
    git(repo, "add", "z.txt")
    predicted_tree = git(repo, "write-tree").stdout.strip()
    git(repo, "reset", "-q")
    (repo / "z.txt").unlink()
    git(repo, "checkout", "-q", "-b", "fork-ish")
    commit_file(repo, "unrelated.txt", "different", "unrelated work")
    unrelated = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "commit", "-q", "--allow-empty", "-m", _complete(unrelated, predicted_tree))  # parent ok, tree forged
    git(repo, "update-ref", "refs/remotes/pull/9/head", git(repo, "rev-parse", "HEAD").stdout.strip())
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "z.txt", "predicted", "target with the predicted tree")
    assert git(repo, "rev-parse", "HEAD^{tree}").stdout.strip() == predicted_tree
    ok, _ = verify_signoff.check_head(str(repo), "HEAD", scan_refs=("refs/remotes/pull/9/head",))
    assert not ok
    assert a  # (unused sha kept for clarity of the setup)


def test_scan_refs_attest_a_merge_parent_only_as_a_commit(repo):
    """What --scan-refs offers the target it offers every merge parent that
    has to be attested, with the one difference every merge parent meets: the
    attestation has to name that commit. The tree it reviewed is not enough."""
    start = _sha(repo, "main")
    _branch_with_work(repo, "feature", attested=True)
    reviewed = _sha(repo, "feature~1")
    git(repo, "update-ref", "refs/remotes/pull/7/head", _sha(repo, "feature"))  # the attested pull-request head
    scan = ("refs/remotes/pull/7/head",)
    before = _advance_main(repo)  # main's tip when each merge below is made

    # The reviewed commit is merged without the attestation commit on top of it.
    git(repo, "branch", "landed", reviewed)
    merged = _merge(repo, "main", "landed", "Merge pull request #7")
    ok, lines = verify_signoff.check_head(str(repo), merged, base=before)
    assert not ok
    assert lines[1] == f"  FAIL: no valid attestation covers commit {reviewed[:7]} (or tree {_sha(repo, f'{reviewed}^{{tree}}')[:7]})"
    ok, lines = verify_signoff.check_head(str(repo), merged, base=before, scan_refs=scan)
    assert ok, lines
    assert "refs/remotes/pull/7/head" in lines[1] and "(reviewed commit)" in lines[1]

    # The same change committed again from the same start: the same tree in a
    # new commit, which the scanned attestation does not name.
    git(repo, "checkout", "-q", "-b", "again", start)
    again = commit_file(repo, "feature.txt", "feature work", "the same work, committed again")
    assert _sha(repo, "again^{tree}") == _sha(repo, f"{reviewed}^{{tree}}")
    git(repo, "checkout", "-q", "-b", "main-again", before)
    merged = _merge(repo, "main-again", "again", "Merge pull request #8")
    ok, lines = verify_signoff.check_head(str(repo), merged, base=before, scan_refs=scan)
    assert not ok
    assert lines[0] == f"FAIL: merge commit {merged[:7]} parent {again[:7]} is neither attested nor part of base {before[:7]}"
    assert lines[1].startswith(f"  FAIL: {again[:7]} is covered only by its reviewed tree (")
    assert "refs/remotes/pull/7/head" in lines[1]
