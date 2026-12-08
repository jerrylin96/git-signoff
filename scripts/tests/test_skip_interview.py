"""The skip record (gsa-core §2.2, §5.2): a human's recorded decision to sign
off without an interview, and the verifier's policy for it.

A skip record is a valid attestation payload that is never reported as
malformed and never as an interview. It satisfies a check only where the check
says the interview is optional; by default it is evidence of nothing and the
commit that carries it is an ordinary empty commit.
"""

import hashlib
import importlib.util
import os

import pytest
from helpers import commit_file, git, init_repo

_SPEC = importlib.util.spec_from_file_location(
    "verify_signoff",
    os.path.join(os.path.dirname(__file__), "..", "..", "skills", "git-signoff", "verify_signoff.py"),
)
verify_signoff = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(verify_signoff)

SKIPPED = "INTERVIEW_SKIPPED_BY_HUMAN"
INTERVIEWED = "VERIFIED_BY_HUMAN"
INTERVIEWED_NO_DIGEST = "VERIFIED_BY_HUMAN_NO_TRANSCRIPT_DIGEST"
DIGEST = "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
NOTES = "--ref=refs/notes/signoff"


def record(reviewed, tree, status=SKIPPED, digest=DIGEST, by="tester@example.com", extra=""):
    """An attestation payload: a skip record unless `status` says otherwise."""
    subject = "interview skipped, human accountability recorded" if status == SKIPPED else "human comprehension and risk attestation"
    digest_line = f"Signoff-Transcript-Digest: {digest}\n" if digest is not None else ""
    return (
        f"[SIGNOFF {reviewed[:7]}]: {subject}\n"
        "\n"
        "Signoff-Spec-Version: 1.0\n"
        f"Signoff-Status: {status}\n"
        f"Signoff-Reviewed-Commit-SHA: {reviewed}\n"
        f"Signoff-Reviewed-Tree-SHA: {tree}\n"
        f"{digest_line}"
        f"Signoff-Verified-By: {by}\n"
        f"{extra}"
    )


def sha(repo, rev="HEAD"):
    return git(repo, "rev-parse", rev).stdout.strip()


def tree_of(repo, rev="HEAD"):
    return sha(repo, f"{rev}^{{tree}}")


def sign(repo, status=SKIPPED, **fields):
    """An attestation commit on HEAD. Returns (reviewed commit, its tree, the attestation commit)."""
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", record(reviewed, tree, status, **fields))
    return reviewed, tree, sha(repo)


def merge(repo, onto, other, message):
    git(repo, "checkout", "-q", onto)
    git(repo, "merge", "-q", "--no-ff", "-m", message, other)
    return sha(repo)


@pytest.fixture
def repo(tmp_path):
    r = init_repo(tmp_path / "repo")
    commit_file(r, "a.txt", "hello", "initial commit")
    return r


def text_of(lines):
    return "\n".join(lines)


# --- the payload -------------------------------------------------------------


@pytest.mark.parametrize("digest", [DIGEST, "unavailable"])
def test_a_skip_record_is_a_valid_payload_with_or_without_a_transcript(digest):
    trailers = verify_signoff.parse_trailers(record("a" * 40, "b" * 40, digest=digest))
    assert verify_signoff.validate_single(trailers) == []


def test_a_skip_record_without_a_digest_trailer_is_invalid():
    trailers = verify_signoff.parse_trailers(record("a" * 40, "b" * 40, digest=None))
    assert verify_signoff.validate_single(trailers) == [f"status '{SKIPPED}' requires a Signoff-Transcript-Digest"]


def test_a_skip_record_with_a_malformed_digest_is_invalid():
    trailers = verify_signoff.parse_trailers(record("a" * 40, "b" * 40, digest="sha256:beef"))
    assert verify_signoff.validate_single(trailers) == ["malformed Signoff-Transcript-Digest 'sha256:beef'"]


def test_a_skip_record_that_repeats_its_status_is_invalid():
    """One attestation, one status: a payload cannot be a skip record and an
    interview at once."""
    payload = record("a" * 40, "b" * 40, extra=f"Signoff-Status: {INTERVIEWED}\n")
    problems = verify_signoff.validate_single(verify_signoff.parse_trailers(payload))
    assert any(p.startswith("duplicate Signoff-Status") for p in problems)


# --- head mode: the record at the tip ------------------------------------------


def test_head_mode_accepts_a_skip_record_by_default(repo):
    reviewed, _, skip = sign(repo)
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert ok
    assert lines[0] == f"PASS: {skip[:7]} records that the interview was skipped for its parent {reviewed[:7]}"
    assert f"status={SKIPPED}" in lines[1]


def test_head_mode_rejects_a_skip_record_where_the_interview_is_required(repo):
    reviewed, _, skip = sign(repo)
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=False)
    assert not ok
    assert lines[0] == (
        f"FAIL: {skip[:7]} records that the interview was skipped for {reviewed[:7]}; this check requires an interview"
    )
    assert f"status={SKIPPED}" in lines[1]
    assert "malformed" not in text_of(lines)
    assert "interview: optional" in text_of(lines)  # names the setting that would accept it


@pytest.mark.parametrize("allow_skipped", [False, True])
def test_head_mode_an_interview_attestation_reads_the_same_under_either_policy(repo, allow_skipped):
    reviewed, _, attestation = sign(repo, INTERVIEWED)
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=allow_skipped)
    assert ok
    assert lines[0] == f"PASS: {attestation[:7]} is a valid attestation of its parent {reviewed[:7]}"


@pytest.mark.parametrize("allow_skipped", [False, True])
def test_head_mode_a_skip_record_that_carries_changes_is_malformed_under_either_policy(repo, allow_skipped):
    """The policy is about well-formed skip records. One that smuggles a change
    is rejected the way any attestation commit is."""
    reviewed, tree = sha(repo), tree_of(repo)
    (repo / "smuggled.txt").write_text("unreviewed change")
    git(repo, "add", "smuggled.txt")
    git(repo, "commit", "-q", "-m", record(reviewed, tree))
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=allow_skipped)
    assert not ok
    assert "malformed attestation commit" in lines[0]
    assert "not empty" in lines[0]


@pytest.mark.parametrize("allow_skipped", [False, True])
def test_head_mode_a_skip_record_that_names_another_commit_is_malformed_under_either_policy(repo, allow_skipped):
    git(repo, "commit", "-q", "--allow-empty", "-m", record("0" * 40, tree_of(repo)))
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=allow_skipped)
    assert not ok
    assert "does not attest its parent" in lines[0]


def test_head_mode_an_interview_recorded_on_top_of_a_skip_record_passes(repo):
    """The way from a skip record to an interview: the interview covers the same
    range and its attestation sits on the skip record, which holds the same tree."""
    sign(repo)
    _, _, attestation = sign(repo, INTERVIEWED)
    for allow_skipped in (False, True):
        ok, lines = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=allow_skipped)
        assert ok
        assert lines[0].startswith(f"PASS: {attestation[:7]} is a valid attestation of its parent")


def test_head_mode_a_skip_record_that_is_not_accepted_is_an_ordinary_empty_commit(repo):
    """Where skip records are not accepted the commit that carries one is an
    empty commit like any other: whatever covers its tree still covers it."""
    reviewed, tree, _ = sign(repo, INTERVIEWED)
    git(repo, "commit", "-q", "--allow-empty", "-m", record(sha(repo), tree))  # by hand: the helper would refuse
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=False)
    assert ok, lines
    assert "reviewed tree" in lines[0]
    assert f"reviewed={reviewed[:7]} status={INTERVIEWED}" in lines[1]


# --- head mode: notes ----------------------------------------------------------


def _squashed(repo, tmp_path):
    """A second repository whose only commit holds the first one's tree, the
    way a squash merge does: no attestation commit, a new commit id."""
    squashed = init_repo(tmp_path / "squashed")
    commit_file(squashed, "a.txt", "hello", "squash-merged")
    assert tree_of(squashed) == tree_of(repo)
    return squashed


def test_head_mode_a_skip_note_covers_a_squash_merge_only_where_the_interview_is_optional(repo, tmp_path):
    reviewed, tree = sha(repo), tree_of(repo)
    squashed = _squashed(repo, tmp_path)
    git(squashed, "notes", NOTES, "add", "-m", record(reviewed, tree), tree)

    ok, lines = verify_signoff.check_head(str(squashed), "HEAD", allow_skipped=False)
    assert not ok
    assert lines[0] == (
        f"FAIL: {sha(squashed)[:7]} is covered only by a skip record (note on tree); this check requires an interview"
    )
    assert f"status={SKIPPED}" in lines[1]

    ok, lines = verify_signoff.check_head(str(squashed), "HEAD")
    assert ok
    assert lines[0] == f"PASS: {sha(squashed)[:7]} is covered by a skip record via note on tree"
    assert f"status={SKIPPED}" in lines[1]


@pytest.mark.parametrize("skip_first", [True, False])
@pytest.mark.parametrize("allow_skipped", [False, True])
@pytest.mark.parametrize("interviewed, digest", [(INTERVIEWED, DIGEST), (INTERVIEWED_NO_DIGEST, "unavailable")])
def test_head_mode_an_interview_in_a_note_wins_over_a_skip_record_beside_it(
    repo, tmp_path, skip_first, allow_skipped, interviewed, digest
):
    """`git notes append` puts a second attestation of the same tree after the
    first. Whichever came first, the interview is what is reported, and that
    holds for an interview without a transcript digest too: it ranks below one
    with a digest, never below a skip record."""
    reviewed, tree = sha(repo), tree_of(repo)
    squashed = _squashed(repo, tmp_path)
    blocks = [record(reviewed, tree), record(reviewed, tree, interviewed, digest=digest)]
    first, second = blocks if skip_first else reversed(blocks)
    git(squashed, "notes", NOTES, "add", "-m", first, tree)
    git(squashed, "notes", NOTES, "append", "-m", second, tree)

    ok, lines = verify_signoff.check_head(str(squashed), "HEAD", allow_skipped=allow_skipped)
    assert ok
    assert lines[0] == f"PASS: {sha(squashed)[:7]} attested via note on tree"
    assert f"status={interviewed}" in lines[1]


@pytest.mark.parametrize("allow_skipped", [False, True])
def test_head_mode_a_skip_note_on_the_commit_does_not_hide_an_interview_note_on_its_tree(repo, allow_skipped):
    """The commit's note is read before the tree's. A skip record found first
    must not end the search."""
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "notes", NOTES, "add", "-m", record(reviewed, tree), reviewed)
    git(repo, "notes", NOTES, "add", "-m", record(reviewed, tree, INTERVIEWED), tree)
    ok, lines = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=allow_skipped)
    assert ok, lines
    assert lines[0] == f"PASS: {reviewed[:7]} attested via note on tree"


def _merged_tree_note(repo, tree, *payloads):
    """Attach each payload to `tree` in its own notes ref and merge them with
    git's cat_sort_uniq strategy, as two reviewers pushing notes at once do."""
    for i, payload in enumerate(payloads):
        git(repo, "notes", f"--ref=refs/notes/side{i}", "add", "-m", payload, tree)
    git(repo, "update-ref", "refs/notes/signoff", "refs/notes/side0")
    for i in range(1, len(payloads)):
        git(repo, "notes", NOTES, "merge", "-s", "cat_sort_uniq", f"refs/notes/side{i}")
    merged = git(repo, "notes", NOTES, "show", tree).stdout
    assert merged.count("Signoff-Status:") == len({p.split("Signoff-Status: ")[1].split("\n")[0] for p in payloads})
    return merged


def test_head_mode_a_merged_note_that_holds_a_skip_record_counts_as_a_skip_record_only(repo, tmp_path):
    """A cat_sort_uniq-merged note is one sorted set of lines. With a skip
    record and an interview merged into it, nothing says which reviewed commit
    the interview's status line belonged to, so it is a skip record and no more."""
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    again = sha(repo)
    squashed = _squashed(repo, tmp_path)
    _merged_tree_note(squashed, tree, record(reviewed, tree, by="one@example.com"),
                      record(again, tree, INTERVIEWED, by="two@example.com"))

    ok, lines = verify_signoff.check_head(str(squashed), "HEAD", allow_skipped=False)
    assert not ok
    assert "is covered only by a skip record (note on tree (cat_sort_uniq-merged))" in lines[0]

    ok, lines = verify_signoff.check_head(str(squashed), "HEAD")
    assert ok
    assert "is covered by a skip record via note on tree (cat_sort_uniq-merged)" in lines[0]


# --- head mode: the log lookup, other refs, merges ------------------------------


def test_head_mode_a_skip_record_in_the_history_covers_a_later_empty_commit_only_where_optional(repo):
    reviewed, _, skip = sign(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    tip = sha(repo)

    ok, lines = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=False)
    assert not ok
    assert lines[0] == (
        f"FAIL: {tip[:7]} is covered only by a skip record (commit {skip[:7]}); this check requires an interview"
    )

    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert ok
    assert lines[0] == f"PASS: {tip[:7]} is covered by a skip record via commit {skip[:7]} (reviewed tree)"
    assert f"reviewed={reviewed[:7]} status={SKIPPED}" in lines[1]


def test_head_mode_the_log_lookup_reports_the_interview_when_a_newer_skip_record_covers_the_same_tree(repo):
    """git log lists the newest attestation first. A skip record written by
    hand on top of an interview attestation must not be what is reported."""
    reviewed, tree, attestation = sign(repo, INTERVIEWED)
    git(repo, "commit", "-q", "--allow-empty", "-m", record(sha(repo), tree))
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    ok, lines = verify_signoff.check_head(str(repo), "HEAD")
    assert ok
    assert f"attested via commit {attestation[:7]} (reviewed tree)" in lines[0]
    assert f"status={INTERVIEWED}" in lines[1]


def test_head_mode_a_skip_record_on_a_scanned_ref_covers_a_squash_merge_only_where_optional(repo):
    """The merged pull request's head, which the action fetches for a squash
    merge on the integration branch (--scan-refs)."""
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "feature work")
    _, tree, _ = sign(repo)
    git(repo, "update-ref", "refs/remotes/pull/7/head", "feature")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "feature")
    git(repo, "commit", "-q", "-m", "feature work (#7)")
    assert tree_of(repo) == tree
    scan = ("refs/remotes/pull/7/head",)

    ok, lines = verify_signoff.check_head(str(repo), "HEAD", scan, allow_skipped=False)
    assert not ok
    assert "is covered only by a skip record (" in lines[0]

    ok, lines = verify_signoff.check_head(str(repo), "HEAD", scan)
    assert ok
    assert "is covered by a skip record via" in lines[0] and "refs/remotes/pull/7/head" in lines[0]


def test_head_mode_a_merge_of_a_skipped_branch_passes_only_where_the_interview_is_optional(repo):
    before = sha(repo)
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "feature work")
    reviewed, _, skip = sign(repo)
    merged = merge(repo, "main", "feature", "Merge pull request #1")

    ok, lines = verify_signoff.check_head(str(repo), merged, base=before, allow_skipped=False)
    assert not ok
    assert lines[0] == f"FAIL: merge commit {merged[:7]} parent {skip[:7]} is neither attested nor part of base {before[:7]}"
    assert lines[1] == (
        f"  FAIL: {skip[:7]} records that the interview was skipped for {reviewed[:7]}; this check requires an interview"
    )

    ok, lines = verify_signoff.check_head(str(repo), merged, base=before)
    assert ok, lines
    assert lines[0] == f"PASS: merge commit {merged[:7]} is a clean merge of {before[:7]} (in base {before[:7]}) and {skip[:7]} (interview skipped)"
    assert lines[1] == f"  PASS: {skip[:7]} records that the interview was skipped for its parent {reviewed[:7]}"


# --- history mode ----------------------------------------------------------------


def _one_interview_one_skip(repo):
    interviewed, _, _ = sign(repo, INTERVIEWED)
    commit_file(repo, "b.txt", "more", "more work")
    skipped, _, skip = sign(repo)
    return interviewed, skipped, skip


def test_history_mode_does_not_count_skip_records_where_the_interview_is_required(repo):
    _, skipped, skip = _one_interview_one_skip(repo)
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1, allow_skipped=False)
    assert ok
    assert lines[0] == (
        "PASS: 1 valid attestation(s) in HEAD history (1 skip record(s) not counted: this check requires an interview)"
    )
    assert f"  skip record, not counted (commit {skip[:7]}): reviewed={skipped[:7]} status={SKIPPED} by=tester@example.com" in lines
    assert "invalid" not in text_of(lines)

    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=2, allow_skipped=False)
    assert not ok
    assert lines[0] == (
        "FAIL: 1 valid attestation(s) in HEAD history "
        "(required 2; 1 skip record(s) not counted: this check requires an interview)"
    )


def test_history_mode_counts_skip_records_by_default(repo):
    _, skipped, skip = _one_interview_one_skip(repo)
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=2)
    assert ok
    assert lines[0] == "PASS: 2 valid attestation(s) in HEAD history (1 with the interview skipped)"
    assert f"  valid (commit {skip[:7]}): reviewed={skipped[:7]} status={SKIPPED} by=tester@example.com" in lines


@pytest.mark.parametrize("allow_skipped", [False, True])
def test_history_mode_without_skip_records_reads_as_it_always_did(repo, allow_skipped):
    sign(repo, INTERVIEWED)
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1, allow_skipped=allow_skipped)
    assert ok
    assert lines[0] == "PASS: 1 valid attestation(s) in HEAD history"
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=2, allow_skipped=allow_skipped)
    assert lines[0] == "FAIL: 1 valid attestation(s) in HEAD history (required 2)"


@pytest.mark.parametrize("allow_skipped", [False, True])
def test_history_mode_a_commit_with_an_interview_and_a_skip_record_counts_once_as_interviewed(repo, allow_skipped):
    """The skip record is the newer commit, so the log lists it first. The
    interview, here a note on the same reviewed commit, is still what counts."""
    reviewed, tree, _ = sign(repo)
    git(repo, "notes", NOTES, "add", "-m", record(reviewed, tree, INTERVIEWED), reviewed)
    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1, allow_skipped=allow_skipped)
    assert ok, lines
    assert lines[0] == "PASS: 1 valid attestation(s) in HEAD history"
    assert f"status={SKIPPED}" not in text_of(lines)


def test_history_mode_a_merged_note_that_holds_a_skip_record_counts_as_skipped(repo):
    """Two commits share a tree; one was interviewed, the other skipped, and
    their tree notes were merged. Which status line went with which commit is
    gone, so neither counts as interviewed through the blob."""
    first, tree = sha(repo), tree_of(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    second = sha(repo)
    _merged_tree_note(repo, tree, record(first, tree, by="one@example.com"),
                      record(second, tree, INTERVIEWED, by="two@example.com"))

    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=1, allow_skipped=False)
    assert not ok
    assert lines[0] == (
        "FAIL: 0 valid attestation(s) in HEAD history "
        "(required 1; 2 skip record(s) not counted: this check requires an interview)"
    )

    ok, lines = verify_signoff.check_history(str(repo), "HEAD", require=2)
    assert ok
    assert lines[0] == "PASS: 2 valid attestation(s) in HEAD history (2 with the interview skipped)"


# --- the command line --------------------------------------------------------------


def test_the_command_line_accepts_skip_records_by_default_and_rejects_them_when_required(repo, capsys):
    sign(repo)
    assert verify_signoff.main(["--repo", str(repo)]) == 0
    assert "records that the interview was skipped" in capsys.readouterr().out
    assert verify_signoff.main(["--repo", str(repo), "--interview", "required"]) == 1
    assert "this check requires an interview" in capsys.readouterr().out
    assert verify_signoff.main(["--repo", str(repo), "--interview", "optional"]) == 0
    assert "records that the interview was skipped" in capsys.readouterr().out


def test_the_command_line_applies_the_policy_in_history_mode(repo, capsys):
    sign(repo)
    assert verify_signoff.main(["--repo", str(repo), "--mode", "history"]) == 0
    assert "1 valid attestation(s)" in capsys.readouterr().out
    assert verify_signoff.main(["--repo", str(repo), "--mode", "history", "--interview", "required"]) == 1
    assert "0 valid attestation(s)" in capsys.readouterr().out
    assert verify_signoff.main(["--repo", str(repo), "--mode", "history", "--interview", "optional"]) == 0
    assert "1 valid attestation(s)" in capsys.readouterr().out


def test_the_command_line_refuses_a_policy_it_does_not_know(repo, capsys):
    """A typo must not come out as either policy."""
    sign(repo)
    with pytest.raises(SystemExit) as stop:
        verify_signoff.main(["--repo", str(repo), "--interview", "Optional"])
    assert stop.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


# --- audit ---------------------------------------------------------------------------


def _audit_record(reviewed, tree, digest, nbytes):
    return record(
        reviewed, tree, digest=digest,
        extra=f"Signoff-Harness-ID: generic-file\nSignoff-Conversation-ID: conv-1\nSignoff-Transcript-Bytes: {nbytes}\n",
    )


def test_audit_of_a_skip_record_without_a_transcript_is_a_notice(repo):
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", _audit_record(reviewed, tree, "unavailable", "unavailable"))
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert lines == [
        f"[NOTICE] Attestation for HEAD records a skipped interview without a transcript digest (status: {SKIPPED}).",
        f"  Reviewed commit: {reviewed}",
        f"  Attestation: {sha(repo)}",
    ]


def test_audit_of_a_skip_record_checks_the_transcript_and_says_no_interview_was_held(repo, tmp_path, monkeypatch):
    transcript = tmp_path / "transcript.jsonl"
    content = b'{"msg": "skip the interview for this one"}\n'
    transcript.write_bytes(content + b'{"msg": "later"}\n')
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", _audit_record(reviewed, tree, digest, len(content)))

    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is True
    assert "VALID MATCH" in lines[0]
    assert f"  Status: {SKIPPED} (no interview was held)" in lines

    transcript.write_bytes(b"something else entirely, and long enough to cover the byte count")
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok is False
    assert "MISMATCH" in lines[0]


def _two_transcripts(tmp_path):
    """(path, content) of the session in which the interview was skipped, and of the interview held later."""
    skipped = tmp_path / "skipped.jsonl", b'{"msg": "skip the interview for this one"}\n'
    held = tmp_path / "interview.jsonl", b'{"msg": "what does this change do, and what can go wrong?"}\n'
    for path, content in (skipped, held):
        path.write_bytes(content)
    return skipped, held


def _audit_payload(reviewed, tree, content, status=SKIPPED):
    return record(
        reviewed, tree, status, digest=f"sha256:{hashlib.sha256(content).hexdigest()}",
        extra=f"Signoff-Harness-ID: generic-file\nSignoff-Conversation-ID: conv-1\nSignoff-Transcript-Bytes: {len(content)}\n",
    )


def test_audit_of_a_named_skip_record_audits_that_record_whatever_else_covers_the_commit(repo, tmp_path, monkeypatch):
    """Naming an attestation commit asks about that record. An interview held
    later for the same commit, in a note or on top of it, is another record."""
    (skip_file, skip_bytes), (held_file, held_bytes) = _two_transcripts(tmp_path)
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", _audit_payload(reviewed, tree, skip_bytes))
    skip = sha(repo)
    git(repo, "notes", NOTES, "add", "-m", _audit_payload(reviewed, tree, held_bytes, INTERVIEWED), tree)
    git(repo, "commit", "-q", "--allow-empty", "-m", _audit_payload(skip, tree, held_bytes, INTERVIEWED))
    interview = sha(repo)

    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(skip_file))
    ok, lines = verify_signoff.check_audit(str(repo), skip)
    assert ok, lines
    assert "VALID MATCH" in lines[0]
    assert lines[1:4] == [
        f"  Status: {SKIPPED} (no interview was held)",
        f"  Reviewed commit: {reviewed}",
        f"  Attestation: {skip}",
    ]
    ok, lines = verify_signoff.check_audit(str(repo), interview)  # the other record, against the wrong file
    assert not ok and "MISMATCH" in lines[0] and f"  Attestation: {interview}" in lines

    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(held_file))
    ok, lines = verify_signoff.check_audit(str(repo), interview)
    assert ok, lines
    assert lines[1:3] == [f"  Reviewed commit: {skip}", f"  Attestation: {interview}"]
    assert not any("no interview was held" in line for line in lines)
    ok, lines = verify_signoff.check_audit(str(repo), skip)
    assert not ok and "MISMATCH" in lines[0] and f"  Status: {SKIPPED} (no interview was held)" in lines


def _skip_note_on_the_commit_interview_note_on_the_tree(repo, skip_bytes, held_bytes):
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "notes", NOTES, "add", "-m", _audit_payload(reviewed, tree, skip_bytes), reviewed)
    git(repo, "notes", NOTES, "add", "-m", _audit_payload(reviewed, tree, held_bytes, INTERVIEWED), tree)
    return f"  Found in: note on tree {tree[:7]}"


def _skip_then_interview_in_one_note(repo, skip_bytes, held_bytes):
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "notes", NOTES, "add", "-m", _audit_payload(reviewed, tree, skip_bytes), tree)
    git(repo, "notes", NOTES, "append", "-m", _audit_payload(reviewed, tree, held_bytes, INTERVIEWED), tree)
    return f"  Found in: note on tree {tree[:7]}"


def _skip_note_and_an_interview_in_the_history(repo, skip_bytes, held_bytes):
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", _audit_payload(reviewed, tree, held_bytes, INTERVIEWED))
    interview = sha(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    git(repo, "notes", NOTES, "add", "-m", _audit_payload(reviewed, tree, skip_bytes), tree)
    return f"  Attestation: {interview}"


def _skip_record_on_top_of_an_interview_in_the_history(repo, skip_bytes, held_bytes):
    reviewed, tree = sha(repo), tree_of(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", _audit_payload(reviewed, tree, held_bytes, INTERVIEWED))
    interview = sha(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", _audit_payload(interview, tree, skip_bytes))  # by hand
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    return f"  Attestation: {interview}"


@pytest.mark.parametrize(
    "arrange",
    [
        _skip_note_on_the_commit_interview_note_on_the_tree,
        _skip_then_interview_in_one_note,
        _skip_note_and_an_interview_in_the_history,
        _skip_record_on_top_of_an_interview_in_the_history,
    ],
)
def test_audit_of_a_commit_checks_the_interview_wherever_a_skip_record_is_found_first(repo, tmp_path, monkeypatch, arrange):
    """A commit that is no attestation commit is covered by whatever the gate
    would count for it, and the gate never lets a skip record hide an interview
    (§5.2). --audit took the first record it met: the commit's note before the
    tree's, the first block of a note, the newest commit in the log."""
    (skip_file, skip_bytes), (held_file, held_bytes) = _two_transcripts(tmp_path)
    where = arrange(repo, skip_bytes, held_bytes)

    passed, gate = verify_signoff.check_head(str(repo), "HEAD", allow_skipped=False)  # an interview is required, and there is one
    assert passed, gate

    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(held_file))
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok, lines
    assert "VALID MATCH" in lines[0] and where in lines
    assert not any("no interview was held" in line for line in lines)

    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(skip_file))
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert not ok and "MISMATCH" in lines[0] and where in lines


def test_audit_of_a_commit_that_only_a_skip_record_covers_checks_the_skip_record(repo, tmp_path, monkeypatch):
    (skip_file, skip_bytes), _ = _two_transcripts(tmp_path)
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(skip_file))
    reviewed, tree = sha(repo), tree_of(repo)

    # in a note, after a squash merge
    squashed = _squashed(repo, tmp_path)
    git(squashed, "notes", NOTES, "add", "-m", _audit_payload(reviewed, tree, skip_bytes), tree)
    ok, lines = verify_signoff.check_audit(str(squashed), "HEAD")
    assert ok, lines
    assert lines[1:4] == [
        f"  Status: {SKIPPED} (no interview was held)",
        f"  Reviewed commit: {reviewed}",
        f"  Found in: note on tree {tree[:7]}",
    ]

    # in the history, under a later empty commit
    git(repo, "commit", "-q", "--allow-empty", "-m", _audit_payload(reviewed, tree, skip_bytes))
    skip = sha(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "run CI again")
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok, lines
    assert lines[1:4] == [
        f"  Status: {SKIPPED} (no interview was held)",
        f"  Reviewed commit: {reviewed}",
        f"  Attestation: {skip}",
    ]

    # in both: the note is read first, as it is at the gate
    git(repo, "notes", NOTES, "add", "-m", _audit_payload(reviewed, tree, skip_bytes), tree)
    ok, lines = verify_signoff.check_audit(str(repo), "HEAD")
    assert ok and f"  Found in: note on tree {tree[:7]}" in lines


def test_audit_of_a_merge_that_is_not_clean_checks_a_skip_record_of_the_merge_itself(repo, tmp_path, monkeypatch):
    """Nothing is inferred about a merge that carries a change of its own, from
    its parents or from the history. A record written for the merge itself
    stands, and a skip record is one."""
    (skip_file, skip_bytes), _ = _two_transcripts(tmp_path)
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(skip_file))
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "b.txt", "feature work", "feature work")
    sign(repo, INTERVIEWED)
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "c.txt", "main moved on", "main advances")
    git(repo, "merge", "-q", "--no-ff", "--no-commit", "feature")
    (repo / "smuggled.txt").write_text("not in either parent")
    git(repo, "add", "smuggled.txt")
    git(repo, "commit", "-q", "-m", "Merge pull request #1, with a change of its own")
    dirty = sha(repo)

    ok, lines = verify_signoff.check_audit(str(repo), dirty)
    assert not ok
    assert len(lines) == 1 and "tree does not match clean 3-way merge of parents" in lines[0]

    git(repo, "notes", NOTES, "add", "-m", _audit_payload(dirty, tree_of(repo, dirty), skip_bytes), dirty)
    ok, lines = verify_signoff.check_audit(str(repo), dirty)
    assert ok, lines
    assert lines[1:4] == [
        f"  Status: {SKIPPED} (no interview was held)",
        f"  Reviewed commit: {dirty}",
        f"  Found in: note on commit {dirty[:7]}",
    ]


# --- the producer: attest.py commit --skip-interview --------------------------------

import json  # noqa: E402

from _attest_loader import attest  # noqa: E402

SKIP_SUBJECT = "interview skipped, human accountability recorded"


@pytest.fixture(autouse=True)
def _fast_marker_retry(monkeypatch):
    monkeypatch.setattr(attest, "MARKER_RETRY_DELAY", 0)


def cli(monkeypatch, capsys, cwd, *argv, env=None):
    """Run attest.py in-process from `cwd`; returns (exit code, stdout, stderr)."""
    monkeypatch.chdir(cwd)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    try:
        code = attest.main(list(argv))
    except SystemExit as stop:  # argparse errors
        code = stop.code
    out, err = capsys.readouterr()
    return code, out, err


def cli_json(monkeypatch, capsys, cwd, *argv, env=None):
    code, out, err = cli(monkeypatch, capsys, cwd, *argv, "--json", env=env)
    return code, json.loads(out), err


def transcript_for(tmp_path, repo, with_marker=True, name="transcript.jsonl"):
    body = b'{"role":"user","content":"skip the interview, I take responsibility"}\n'
    if with_marker:
        body += f"GSA-APPROVAL {sha(repo)} 2026-09-09T00:00:00Z\n".encode()
    path = tmp_path / name
    path.write_bytes(body)
    return {"GIT_SIGNOFF_TRANSCRIPT_FILE": str(path)}, body


def skip_args(*extra):
    return ("commit", "--skip-interview", "--email", "dev@example.com", "--reference", "main", "--no-push", *extra)


def interview_args(*extra):
    return ("commit", "--email", "dev@example.com", "--level", "standard", "--reference", "main", "--no-push", *extra)


def configure(repo, **settings):
    """Commit .git-signoff/config.json on the current branch."""
    (repo / ".git-signoff").mkdir(exist_ok=True)
    (repo / ".git-signoff" / "config.json").write_text(json.dumps(settings) + "\n")
    git(repo, "add", ".git-signoff")
    git(repo, "commit", "-q", "-m", "config")


def test_commit_skip_interview_writes_a_skip_record(scratch_repo, tmp_path, monkeypatch, capsys):
    attest.prepare(str(scratch_repo), "main")
    reviewed, tree = sha(scratch_repo), tree_of(scratch_repo)
    env, body = transcript_for(tmp_path, scratch_repo)
    code, data, err = cli_json(monkeypatch, capsys, scratch_repo, *skip_args(), env=env)
    assert code == 0, err
    assert data["status"] == SKIPPED
    assert data["transcript_digest"] == f"sha256:{hashlib.sha256(body).hexdigest()}"
    assert data["marker_found"] is True
    assert data["attestation_sha"] == sha(scratch_repo)
    assert data["verifier"][0] == f"PASS: {sha(scratch_repo)[:7]} records that the interview was skipped for its parent {reviewed[:7]}"

    # an empty commit on the reviewed commit, like every attestation
    assert sha(scratch_repo, "HEAD~1") == reviewed and tree_of(scratch_repo) == tree
    message = git(scratch_repo, "log", "-1", "--format=%B").stdout
    assert message.splitlines()[0] == f"[SIGNOFF {reviewed[:7]}]: {SKIP_SUBJECT}"
    trailers = attest.parse_trailers(message)
    assert trailers["Signoff-Status"] == [SKIPPED]
    assert trailers["Signoff-Reviewed-Commit-SHA"] == [reviewed] and trailers["Signoff-Reviewed-Tree-SHA"] == [tree]
    assert trailers["Signoff-Verified-By"] == ["dev@example.com"]
    # nothing was examined: no trade-off, no risk, no interview level, no profile
    assert "Signoff-Tradeoff" not in trailers and "Signoff-Risk" not in trailers
    assert trailers["Signoff-Agent"] == ["harness=generic-file/N/A model=unavailable reasoning=N/A interview=skipped"]
    for noted in (reviewed, tree):
        assert git(scratch_repo, "notes", "--ref=signoff", "show", noted).stdout.rstrip("\n") == message.rstrip("\n")

    # the independent verifier: accepted by default, rejected where an interview is required
    ok, lines = verify_signoff.check_head(str(scratch_repo), "HEAD")
    assert ok, lines
    ok, lines = verify_signoff.check_head(str(scratch_repo), "HEAD", allow_skipped=False)
    assert not ok and "this check requires an interview" in lines[0]


def test_commit_skip_interview_takes_the_humans_reason_as_the_paragraph(scratch_repo, tmp_path, monkeypatch, capsys):
    attest.prepare(str(scratch_repo), "main")
    env, _ = transcript_for(tmp_path, scratch_repo)
    code, data, err = cli_json(monkeypatch, capsys, scratch_repo, *skip_args("--summary", "Lockfile bump only."), env=env)
    assert code == 0, err
    assert data["message"].splitlines()[:3] == [f"[SIGNOFF {sha(scratch_repo, 'HEAD~1')[:7]}]: {SKIP_SUBJECT}", "", "Lockfile bump only."]


@pytest.mark.parametrize(
    "extra, named",
    [(["--level", "cursory"], "--level"), (["--tradeoff", "speed"], "--tradeoff"), (["--risk", "none found"], "--risk")],
)
def test_commit_skip_interview_refuses_what_only_an_interview_produces(scratch_repo, tmp_path, monkeypatch, capsys, extra, named):
    attest.prepare(str(scratch_repo), "main")
    head = sha(scratch_repo)
    env, _ = transcript_for(tmp_path, scratch_repo)
    code, _, err = cli(monkeypatch, capsys, scratch_repo, *skip_args(*extra), env=env)
    assert code == 2 and named in err and "--skip-interview" in err
    assert sha(scratch_repo) == head


def test_commit_without_skip_interview_still_requires_a_level(scratch_repo, tmp_path, monkeypatch, capsys):
    attest.prepare(str(scratch_repo), "main")
    head = sha(scratch_repo)
    env, _ = transcript_for(tmp_path, scratch_repo)
    code, _, err = cli(monkeypatch, capsys, scratch_repo, "commit", "--email", "dev@example.com", "--reference", "main", "--no-push", env=env)
    assert code == 2 and "--level" in err
    assert sha(scratch_repo) == head


def test_commit_skip_interview_requires_the_approval_marker(scratch_repo, tmp_path, monkeypatch, capsys):
    """The marker binds the transcript, where the human asked for the skip, to
    this reviewed commit. A skip record is no exception."""
    attest.prepare(str(scratch_repo), "main")
    head = sha(scratch_repo)
    env, _ = transcript_for(tmp_path, scratch_repo, with_marker=False)
    code, _, err = cli(monkeypatch, capsys, scratch_repo, *skip_args(), env=env)
    assert code == 4 and "approval marker not found" in err
    assert sha(scratch_repo) == head


def test_commit_skip_interview_without_a_transcript_needs_the_acknowledgement(scratch_repo, tmp_path, monkeypatch, capsys):
    attest.prepare(str(scratch_repo), "main")
    head = sha(scratch_repo)
    code, _, err = cli(monkeypatch, capsys, scratch_repo, *skip_args())
    assert code == 4 and "--ack-no-transcript" in err
    assert "VERIFIED_BY_HUMAN" not in err  # it names the record that would be written, not an interview status
    assert sha(scratch_repo) == head

    code, data, err = cli_json(monkeypatch, capsys, scratch_repo, *skip_args("--ack-no-transcript"))
    assert code == 0, err
    assert data["status"] == SKIPPED
    assert data["transcript_digest"] == "unavailable" and data["transcript_bytes"] == "unavailable"
    ok, lines = verify_signoff.check_head(str(scratch_repo), "HEAD")
    assert ok, lines


def test_commit_skip_interview_dry_run_shows_the_record_and_writes_nothing(scratch_repo, tmp_path, monkeypatch, capsys):
    attest.prepare(str(scratch_repo), "main")
    head = sha(scratch_repo)
    env, _ = transcript_for(tmp_path, scratch_repo, with_marker=False)  # the dry run comes before approval
    code, out, err = cli(monkeypatch, capsys, scratch_repo, *skip_args("--dry-run"), env=env)
    assert code == 0, err
    assert out.startswith(f"[SIGNOFF {head[:7]}]: {SKIP_SUBJECT}\n")
    assert f"Signoff-Status: {SKIPPED}\n" in out and f"status: {SKIPPED}\n" in out
    assert sha(scratch_repo) == head
    assert git(scratch_repo, "notes", "--ref=signoff", "list", check=False).stdout.strip() == ""


def test_commit_skip_interview_is_refused_where_the_repository_requires_the_interview(scratch_repo, tmp_path, monkeypatch, capsys):
    configure(scratch_repo, interview="required")
    attest.prepare(str(scratch_repo), "main")
    head = sha(scratch_repo)
    env, _ = transcript_for(tmp_path, scratch_repo)
    for extra in ([], ["--dry-run"]):
        code, _, err = cli(monkeypatch, capsys, scratch_repo, *skip_args(*extra), env=env)
        assert code == 2, err
        assert "requires the interview" in err and ".git-signoff/config.json" in err
        assert sha(scratch_repo) == head
    # the interview itself is what the setting asks for
    code, _, err = cli(monkeypatch, capsys, scratch_repo, *interview_args(), env=env)
    assert code == 0, err


def test_commit_skip_interview_is_available_where_the_repository_says_optional(scratch_repo, tmp_path, monkeypatch, capsys):
    configure(scratch_repo, interview="optional", integration_branch="main")
    attest.prepare(str(scratch_repo), "main")
    env, _ = transcript_for(tmp_path, scratch_repo)
    code, data, err = cli_json(monkeypatch, capsys, scratch_repo, *skip_args(), env=env)
    assert code == 0, err
    assert data["status"] == SKIPPED


@pytest.mark.parametrize("value", ["sometimes", True, ["optional"]])
def test_an_interview_setting_that_is_neither_word_is_a_usage_error(scratch_repo, monkeypatch, capsys, value):
    """A setting that fell back to either meaning would decide the policy by typo."""
    configure(scratch_repo, interview=value)
    code, _, err = cli(monkeypatch, capsys, scratch_repo, "prepare", "--reference", "main")
    assert code == 2
    assert 'interview must be "required" or "optional"' in err


def test_the_helper_holds_an_interview_attestation_to_the_interview_standard(scratch_repo, tmp_path, monkeypatch, capsys):
    """Its own check runs under the default policy. Were a bug ever to put the
    skip status on an interview attestation, the helper would refuse its own
    output and leave nothing behind."""
    monkeypatch.setattr(attest, "STATUS_VERIFIED", SKIPPED)
    attest.prepare(str(scratch_repo), "main")
    head = sha(scratch_repo)
    env, _ = transcript_for(tmp_path, scratch_repo)
    code, _, err = cli(monkeypatch, capsys, scratch_repo, *interview_args(), env=env)
    assert code == 7, err
    assert "this check requires an interview" in err
    assert sha(scratch_repo) == head
    assert git(scratch_repo, "notes", "--ref=signoff", "list", check=False).stdout.strip() == ""


# --- from a skip record to an interview ------------------------------------------------


def _skipped(scratch_repo, tmp_path, monkeypatch, capsys):
    attest.prepare(str(scratch_repo), "main")
    env, _ = transcript_for(tmp_path, scratch_repo)
    code, _, err = cli(monkeypatch, capsys, scratch_repo, *skip_args(), env=env)
    assert code == 0, err
    return sha(scratch_repo)


def test_an_interview_can_follow_a_skip_record(scratch_repo, tmp_path, monkeypatch, capsys):
    """A branch that ends in a skip record is not done where an interview is
    required. Prepare takes the skip record as the reviewed commit, whose range
    and tree are the skipped one's, and the attestation goes on top of it."""
    skip = _skipped(scratch_repo, tmp_path, monkeypatch, capsys)
    code, data, err = cli_json(monkeypatch, capsys, scratch_repo, "prepare", "--reference", "main")
    assert code == 0, err
    assert data["reviewed_commit_sha"] == skip
    assert data["name_status"] == ["A\tfeat.txt"]  # the range the skip record covered
    assert any("skipped the interview" in w and skip[:7] in w for w in data["warnings"])

    env, _ = transcript_for(tmp_path, scratch_repo, name="interview.jsonl")
    code, data, err = cli_json(monkeypatch, capsys, scratch_repo, *interview_args(), env=env)
    assert code == 0, err
    assert data["status"] == INTERVIEWED
    assert sha(scratch_repo, "HEAD~1") == skip
    ok, lines = verify_signoff.check_head(str(scratch_repo), "HEAD", allow_skipped=False)  # passes even where an interview is required
    assert ok, lines


def test_a_second_skip_record_is_not_written_on_top_of_the_first(scratch_repo, tmp_path, monkeypatch, capsys):
    skip = _skipped(scratch_repo, tmp_path, monkeypatch, capsys)
    code, _, err = cli(monkeypatch, capsys, scratch_repo, "prepare", "--reference", "main")
    assert code == 0, err
    env, _ = transcript_for(tmp_path, scratch_repo, name="again.jsonl")
    for extra in ([], ["--dry-run"]):
        code, _, err = cli(monkeypatch, capsys, scratch_repo, *skip_args(*extra), env=env)
        assert code == 3, err
        assert "already records that the interview was skipped" in err
        assert sha(scratch_repo) == skip


def test_prepare_still_refuses_a_skip_record_the_verifier_rejects(scratch_repo, monkeypatch, capsys):
    """What a failed rollback leaves behind is a rejected attestation commit.
    One with the skip status is no more a base for a review than any other."""
    reviewed, tree = sha(scratch_repo), tree_of(scratch_repo)
    git(scratch_repo, "commit", "-q", "--allow-empty", "-m", record(reviewed, "1" * 40))  # names a tree that is not its parent's
    code, _, err = cli(monkeypatch, capsys, scratch_repo, "prepare", "--reference", "main")
    assert code == 3 and "already an attestation commit" in err
    assert tree  # the reviewed tree is untouched; only the record is wrong


def _clone(tmp_path, origin, name, email):
    git(tmp_path, "clone", "-q", str(origin), name)
    for key, value in (("user.email", email), ("user.name", name), ("commit.gpgsign", "false")):
        git(tmp_path / name, "config", key, value)
    return tmp_path / name


def _lab(tmp_path, default="dev"):
    """origin (default branch `default`), an author clone that pushed
    `feature`, and a reviewer clone sitting on the default branch."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", default)
    author = init_repo(tmp_path / "author", branch=default)
    commit_file(author, "base.txt", "base\n", "base commit")
    git(author, "remote", "add", "origin", str(origin))
    git(author, "push", "-q", "-u", "origin", default)
    git(author, "checkout", "-q", "-b", "feature")
    commit_file(author, "feat.py", "x = 1\n", "feature work")
    git(author, "push", "-q", "-u", "origin", "feature")
    reviewer = _clone(tmp_path, origin, "reviewer", "pi@example.com")
    git(reviewer, "remote", "set-head", "origin", default)
    return origin, author, reviewer


@pytest.fixture
def lab(tmp_path):
    return _lab(tmp_path)


def _author_skips(lab, tmp_path, monkeypatch, capsys, reference="dev"):
    origin, author, _ = lab
    attest.prepare(str(author), reference)
    env, _ = transcript_for(tmp_path, author, name="author.jsonl")
    code, _, err = cli(monkeypatch, capsys, author, "commit", "--skip-interview", "--email", "a@example.com", env=env)
    assert code == 0, err
    git(author, "push", "-q", "origin", "feature")
    return sha(author)


def test_a_reviewer_can_interview_a_branch_that_ends_in_a_skip_record(lab, tmp_path, monkeypatch, capsys):
    origin, author, reviewer = lab
    skip = _author_skips(lab, tmp_path, monkeypatch, capsys)
    code, data, err = cli_json(monkeypatch, capsys, reviewer, "prepare", "--target", "feature", "--reference", "origin/dev")
    assert code == 0, err
    assert data["reviewed_commit_sha"] == skip
    assert any("skipped the interview" in w for w in data["warnings"])

    path = tmp_path / "reviewer.jsonl"
    path.write_bytes(f"GSA-APPROVAL {skip} 2026-09-09T00:00:00Z\n".encode())
    code, data, err = cli_json(
        monkeypatch, capsys, reviewer, "commit", "--email", "pi@example.com", "--level", "skeptical",
        env={"GIT_SIGNOFF_TRANSCRIPT_FILE": str(path)},
    )
    assert code == 0, err
    tip = git(origin, "rev-parse", "refs/heads/feature").stdout.strip()
    assert tip == data["attestation_sha"] and git(origin, "rev-parse", f"{tip}~1").stdout.strip() == skip
    git(author, "fetch", "-q", "origin")
    ok, lines = verify_signoff.check_head(str(author), "origin/feature", allow_skipped=False)
    assert ok, lines


def test_a_skip_record_can_be_written_for_a_branch_from_another_checkout(lab, tmp_path, monkeypatch, capsys):
    """Target mode (`/git-signoff --skip-interview <branch>`). The object is
    built, self-checked and pushed under a lease, and nothing local moves. Its
    self-check has to be the skip record's own: held to the interview standard
    it would be rejected and nothing would be published."""
    origin, author, reviewer = lab
    reviewed = git(origin, "rev-parse", "refs/heads/feature").stdout.strip()
    code, _, err = cli_json(monkeypatch, capsys, reviewer, "prepare", "--target", "feature", "--reference", "origin/dev")
    assert code == 0, err
    path = tmp_path / "reviewer.jsonl"
    path.write_bytes(f"GSA-APPROVAL {reviewed} 2026-09-09T00:00:00Z\n".encode())
    local_before = git(reviewer, "for-each-ref", "refs/heads").stdout, sha(reviewer)

    code, data, err = cli_json(
        monkeypatch, capsys, reviewer, "commit", "--skip-interview", "--email", "pi@example.com",
        env={"GIT_SIGNOFF_TRANSCRIPT_FILE": str(path)},
    )
    assert code == 0, err
    assert data["status"] == SKIPPED
    tip = git(origin, "rev-parse", "refs/heads/feature").stdout.strip()
    assert tip == data["attestation_sha"] and git(origin, "rev-parse", f"{tip}~1").stdout.strip() == reviewed
    assert git(origin, "log", "-1", "--format=%s", tip).stdout.strip() == f"[SIGNOFF {reviewed[:7]}]: {SKIP_SUBJECT}"
    assert (git(reviewer, "for-each-ref", "refs/heads").stdout, sha(reviewer)) == local_before

    git(author, "fetch", "-q", "origin")
    ok, lines = verify_signoff.check_head(str(author), "origin/feature")
    assert ok, lines
    ok, lines = verify_signoff.check_head(str(author), "origin/feature", allow_skipped=False)
    assert not ok and "this check requires an interview" in lines[0]


def test_targets_lists_a_skipped_branch_only_where_the_repository_requires_the_interview(lab, tmp_path, monkeypatch, capsys):
    """Where skipping is allowed, a branch that ends in a skip record is done.
    Where it is not, that branch still awaits its interview."""
    origin, author, reviewer = lab
    _author_skips(lab, tmp_path, monkeypatch, capsys)
    code, data, err = cli_json(monkeypatch, capsys, reviewer, "targets", "--reference", "origin/dev")
    assert code == 0, err
    assert [c["branch"] for c in data["candidates"]] == [] and data["skipped"]["attested"] == 1

    (reviewer / ".git-signoff").mkdir()
    (reviewer / ".git-signoff" / "config.json").write_text(json.dumps({"interview": "required"}) + "\n")
    code, data, err = cli_json(monkeypatch, capsys, reviewer, "targets", "--reference", "origin/dev")
    assert code == 0, err
    assert [c["branch"] for c in data["candidates"]] == ["feature"] and data["skipped"]["attested"] == 0
    assert SKIP_SUBJECT in data["candidates"][0]["subject"]


# --- a skip, then an interview from a clone that never saw the skip's notes ---------------


def _intact_records(note):
    """The attestation blocks of a note that are valid on their own, as trailers."""
    blocks = [verify_signoff.parse_trailers(block) for block in verify_signoff.split_attestation_blocks(note)]
    return [trailers for trailers in blocks if not verify_signoff.validate_single(trailers)]


@pytest.mark.parametrize("reviewer_works", ["from-another-checkout", "on-the-branch"])
def test_an_interview_that_follows_a_published_skip_record_survives_a_squash_merge(tmp_path, monkeypatch, capsys, reviewer_works):
    """Three clones. The author skips the interview on `feature` and pushes. A
    reviewer whose clone has none of the author's notes interviews the branch.
    A third clone squash-merges it: no attestation commit can be reached from
    the squash commit, so the note on its tree is all the gate has to go on.

    The reviewer's note has to be appended to the note the author published.
    Written in a clone that had not fetched it, the two notes on the tree are
    joined at the push by cat_sort_uniq, which sorts their lines together. No
    record can be read out of that, and a note that holds the skip status
    counts as a skip record and nothing more."""
    origin, author, reviewer = clones = _lab(tmp_path, default="main")
    skip = _author_skips(clones, tmp_path, monkeypatch, capsys, reference="main")
    tree = tree_of(author)
    assert git(reviewer, "for-each-ref", "refs/notes").stdout == "", "the reviewer starts without anybody's notes"

    held = tmp_path / "reviewer.jsonl"
    held.write_bytes(b'{"role":"user","content":"the interview"}\n' + f"GSA-APPROVAL {skip} 2026-09-09T00:00:00Z\n".encode())
    interview = ("commit", "--email", "pi@example.com", "--level", "skeptical")
    env = {"GIT_SIGNOFF_TRANSCRIPT_FILE": str(held)}
    if reviewer_works == "from-another-checkout":
        code, data, err = cli_json(monkeypatch, capsys, reviewer, "prepare", "--target", "feature", "--reference", "origin/main")
        assert code == 0 and data["reviewed_commit_sha"] == skip, err
        code, data, err = cli_json(monkeypatch, capsys, reviewer, *interview, env=env)
        assert code == 0, err
    else:
        git(reviewer, "fetch", "-q", "origin")
        git(reviewer, "checkout", "-q", "feature")
        code, data, err = cli_json(monkeypatch, capsys, reviewer, "prepare", "--reference", "origin/main")
        assert code == 0 and data["reviewed_commit_sha"] == skip, err
        code, data, err = cli_json(monkeypatch, capsys, reviewer, *interview, env=env)
        assert code == 0, err
        git(reviewer, "push", "-q", "origin", "feature")
    assert data["status"] == INTERVIEWED and data["notes_pushed"] is True, data

    # what the remote holds on the tree: the author's record, then the reviewer's, each whole
    published = _intact_records(git(origin, "notes", NOTES, "show", tree).stdout)
    assert [(r["Signoff-Status"], r["Signoff-Verified-By"]) for r in published] == [
        ([SKIPPED], ["a@example.com"]),
        ([INTERVIEWED], ["pi@example.com"]),
    ]

    third = _clone(tmp_path, origin, "third", "maintainer@example.com")
    git(third, "merge", "-q", "--squash", "origin/feature")
    git(third, "commit", "-q", "-m", "feature work (squashed)")
    assert tree_of(third) == tree
    assert "[SIGNOFF" not in git(third, "log", "--format=%s").stdout, "no attestation commit is reachable from the squash commit"
    ok, lines = verify_signoff.check_head(str(third), "HEAD")
    assert not ok, "without the notes nothing covers the squash commit"

    git(third, "fetch", "-q", "origin", "refs/notes/signoff:refs/notes/signoff")
    ok, lines = verify_signoff.check_head(str(third), "HEAD", allow_skipped=False)  # strict policy: interview required, no refs scanned
    assert ok, lines
    assert "skipped" not in text_of(lines)
    ok_default, lines_default = verify_signoff.check_head(str(third), "HEAD")
    assert ok_default and "skipped" not in text_of(lines_default)

    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(held))
    ok, lines = verify_signoff.check_audit(str(third), "HEAD")
    assert ok, lines
    assert lines[0].startswith("✅ VALID MATCH")
    assert lines[1:3] == [f"  Reviewed commit: {skip}", f"  Found in: note on tree {tree[:7]}"]  # the interview attests the skip record
    assert f"  Bytes verified: {held.stat().st_size}" in lines
    assert not any("no interview was held" in line for line in lines)
    # ... and the author's transcript, which is the skip record's, is not the one this audit is about
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(tmp_path / "author.jsonl"))
    ok, lines = verify_signoff.check_audit(str(third), "HEAD")
    assert not ok and lines[0].startswith("❌ MISMATCH") and f"  Reviewed commit: {skip}" in lines
