"""Diverged-notes concurrency merge per GSA §2.5 (tracking ref + cat_sort_uniq)."""

import subprocess

import pytest
from _attest_loader import attest as core
from _attest_loader import verify_signoff
from helpers import commit_file, git, init_repo


@pytest.fixture
def two_clones(tmp_path):
    """Bare origin plus two clones sharing the same reviewed commit."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "-q", "--bare", "-b", "main")
    seed = init_repo(tmp_path / "seed")
    commit_file(seed, "base.txt", "base\n", "base commit")
    commit_file(seed, "feat.txt", "feature\n", "feature commit")
    git(seed, "remote", "add", "origin", str(origin))
    git(seed, "push", "-q", "origin", "main")

    clones = []
    for name in ("alice", "bob"):
        path = tmp_path / name
        git(tmp_path, "clone", "-q", str(origin), name)
        git(path, "config", "user.email", f"{name}@example.com")
        git(path, "config", "user.name", name)
        git(path, "config", "commit.gpgsign", "false")
        clones.append(path)
    return clones


def _attest(path, tmp_path, who, timestamp, push=False, dry_run=False, verifier=None):
    repo = core.GitRepo(str(path))
    head = repo.out("rev-parse", "HEAD")
    f = tmp_path / f"{who}.log"
    f.write_bytes(f"{who} transcript\nGSA-APPROVAL {head} 2026-01-01T00:00:00Z\n".encode())
    adapter = core.GenericFileAdapter(str(f), conversation_id=who)
    core.prepare(str(path), "origin/main", env={}, adapter=adapter)
    opts = core.CommitOptions(
        email=f"{who}@example.com", level="standard", reference="origin/main", push=push, dry_run=dry_run, timestamp=timestamp
    )
    result = core.commit(str(path), opts, env={"ANTHROPIC_MODEL": f"{who}-model"}, adapter=adapter, verifier=verifier)
    return repo, result, head  # (repo, result, reviewed commit sha)


def test_diverged_notes_merge_and_push(two_clones, tmp_path):
    alice, bob = two_clones
    repo_a, result_a, state_a = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z")
    repo_b, result_b, state_b = _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z")
    # prepare() after the attestation now sees the attestation commit as HEAD;
    # the noted (reviewed) SHAs are what must agree between the clones.
    assert result_a.noted_shas[0] == result_b.noted_shas[0]
    reviewed = result_b.noted_shas[0]

    assert core.push_notes(repo_a)[0] is True
    # Bob's local notes diverged from remote (both noted the same SHAs). A direct
    # fetch into refs/notes/signoff would be a rejected non-fast-forward; the
    # tracking-ref cat_sort_uniq flow must succeed and preserve both payloads.
    pushed, merged_remote, reason = core.push_notes(repo_b)
    assert merged_remote is True and pushed is True and reason is None

    merged = git(bob, "notes", "--ref=signoff", "show", reviewed).stdout
    trailers = core.parse_trailers(merged)
    assert sorted(trailers["Signoff-Conversation-ID"]) == ["alice", "bob"]
    assert sorted(a.split()[1] for a in trailers["Signoff-Agent"]) == ["model=alice-model", "model=bob-model"]
    # origin now holds the merged ref
    assert git(bob, "rev-parse", "refs/notes/signoff").stdout == git(
        bob, "ls-remote", "origin", "refs/notes/signoff"
    ).stdout.split()[0] + "\n"


def test_push_notes_idempotent_repeat_run(two_clones, tmp_path):
    alice, bob = two_clones
    repo_a, _, state_a = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z")
    repo_b, _, _ = _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z")
    core.push_notes(repo_a)
    core.push_notes(repo_b)
    # Repeat run on alice: forced (+) tracking-ref fetch must not be rejected,
    # merge pulls in bob's payload, push succeeds.
    pushed, merged_remote, _ = core.push_notes(repo_a)
    assert merged_remote is True and pushed is True
    merged = git(alice, "notes", "--ref=signoff", "show", state_a).stdout
    assert sorted(core.parse_trailers(merged)["Signoff-Conversation-ID"]) == ["alice", "bob"]


def test_push_notes_first_ever_push_tolerates_missing_remote_ref(two_clones, tmp_path):
    alice, _ = two_clones
    repo_a, _, state_a = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z")
    pushed, merged_remote, _ = core.push_notes(repo_a)
    assert pushed is True and merged_remote is False
    assert git(alice, "ls-remote", "origin", "refs/notes/signoff").stdout.strip() != ""


def test_push_notes_bad_remote_is_reported_not_raised(two_clones, tmp_path):
    alice, _ = two_clones
    repo_a, _, _ = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z")
    pushed, merged_remote, reason = core.push_notes(repo_a, remote=str(tmp_path / "no-such-remote"))
    assert pushed is False and merged_remote is False
    assert reason and "notes push refused" in reason


# --- commit merges the remote's notes in before it appends its own ---------------------
#
# The merge at the push joins two notes on one object by sorting their lines
# together, and no record can be read out of the result. So a commit that will
# push appends to what the remote already has: one note, a block for each
# attestation.


def _whose(path, noted):
    """Whose attestations the note on `noted` holds, block by block. Each block is valid by itself."""
    note = git(path, "notes", "--ref=signoff", "show", noted).stdout
    blocks = [core.parse_trailers(block) for block in verify_signoff.split_attestation_blocks(note)]
    assert all(not verify_signoff.validate_single(block) for block in blocks), note
    return [block["Signoff-Conversation-ID"] for block in blocks]


def _noted(path, reviewed):
    return reviewed, git(path, "rev-parse", f"{reviewed}^{{tree}}").stdout.strip()


def _remote_calls(monkeypatch):
    """Record every git command attest.py runs that talks to a remote."""
    calls, real_git = [], core.GitRepo.git

    def recording(self, *args, check=True):
        if args[0] in ("fetch", "push", "pull", "ls-remote", "clone", "remote"):
            calls.append(args)
        return real_git(self, *args, check=check)

    monkeypatch.setattr(core.GitRepo, "git", recording)
    return calls


class _RejectingVerifier:
    parse_trailers = staticmethod(verify_signoff.parse_trailers)
    validate_single = staticmethod(verify_signoff.validate_single)

    @staticmethod
    def check_head(repo, target):
        return False, ["FAIL: simulated verifier rejection"]


def _merge_that_fails(monkeypatch):
    real_git = core.GitRepo.git

    def failing_merge(self, *args, check=True):
        if args[:3] == ("notes", "--ref=refs/notes/signoff", "merge"):
            return subprocess.CompletedProcess(["git", *args], 1, "", "error: simulated: the notes could not be merged")
        return real_git(self, *args, check=check)

    monkeypatch.setattr(core.GitRepo, "git", failing_merge)


def test_merge_remote_notes_says_what_it_did(two_clones, tmp_path, monkeypatch):
    alice, bob = two_clones
    repo_b = core.GitRepo(str(bob))
    assert core.merge_remote_notes(repo_b) == (False, None)  # the remote has no notes yet: nothing merged, no failure
    assert git(bob, "for-each-ref", "refs/notes").stdout == ""

    _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z", push=True)
    assert core.merge_remote_notes(repo_b) == (True, None)
    assert git(bob, "rev-parse", "refs/notes/signoff").stdout == git(alice, "rev-parse", "refs/notes/signoff").stdout
    assert core.merge_remote_notes(repo_b) == (True, None)  # and again: nothing new, still no failure
    assert core.merge_remote_notes(repo_b, remote=str(tmp_path / "no-such-remote")) == (False, None)

    _merge_that_fails(monkeypatch)
    assert core.merge_remote_notes(repo_b) == (False, "notes merge failed: error: simulated: the notes could not be merged")


def test_commit_appends_its_notes_to_the_ones_the_remote_already_has(two_clones, tmp_path):
    """Bob's clone has none of Alice's notes when he attests the commit she
    attested. His record goes under hers, on the commit and on the tree."""
    alice, bob = two_clones
    _, result_a, reviewed = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z", push=True)
    assert result_a.notes_pushed is True and result_a.notes_merged_remote is False  # nothing there to merge yet
    assert git(bob, "for-each-ref", "refs/notes").stdout == ""

    _, result_b, _ = _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z", push=True)
    assert result_b.notes_pushed is True and result_b.notes_merged_remote is True and result_b.notes_push_reason is None
    for noted in _noted(bob, reviewed):
        assert _whose(bob, noted) == [["alice"], ["bob"]]
        assert _whose(tmp_path / "origin.git", noted) == [["alice"], ["bob"]]
    # a clone that has only the published notes reads two attestations, not one merged line set
    carol = tmp_path / "carol"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), "carol")
    git(carol, "fetch", "-q", "origin", "refs/notes/signoff:refs/notes/signoff")
    ok, lines = verify_signoff.check_head(str(carol), reviewed)
    assert ok and "cat_sort_uniq-merged" not in "\n".join(lines), lines


def test_commit_without_push_contacts_no_remote(two_clones, tmp_path, monkeypatch):
    alice, bob = two_clones
    _, _, reviewed = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z", push=True)
    calls = _remote_calls(monkeypatch)
    _, result, _ = _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z", push=False)
    assert calls == []
    assert result.notes_pushed is False and result.notes_push_reason == "skipped (--no-push)"
    assert git(bob, "for-each-ref", "--format=%(refname)", "refs/notes").stdout.split() == ["refs/notes/signoff"]
    for noted in _noted(bob, reviewed):
        assert _whose(bob, noted) == [["bob"]]


def test_a_dry_run_contacts_no_remote_and_writes_no_notes(two_clones, tmp_path, monkeypatch):
    alice, bob = two_clones
    _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z", push=True)
    calls = _remote_calls(monkeypatch)
    _, result, _ = _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z", push=True, dry_run=True)
    assert result.dry_run is True and result.attestation_sha is None
    assert calls == []
    assert git(bob, "for-each-ref", "refs/notes").stdout == ""


def test_commit_fetches_the_remotes_notes_before_it_writes_anything(two_clones, tmp_path, monkeypatch):
    """The order is the point: fetched and merged before the commit and before
    the first append, then again at the push."""
    alice, bob = two_clones
    _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z", push=True)
    order, real_git = [], core.GitRepo.git

    def recording(self, *args, check=True):
        if args[0] in ("fetch", "push", "commit") or args[:3] == ("notes", "--ref=refs/notes/signoff", "append"):
            order.append(args[2] if args[0] == "notes" else args[0])
        return real_git(self, *args, check=check)

    monkeypatch.setattr(core.GitRepo, "git", recording)
    _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z", push=True)
    assert order == ["fetch", "commit", "append", "append", "fetch", "push"]


def test_commit_goes_on_when_the_remotes_notes_cannot_be_fetched(two_clones, tmp_path):
    """No network, a remote that refuses: the attestation is written all the
    same, and the push that follows says what was refused."""
    alice, bob = two_clones
    _, _, reviewed = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z", push=True)
    git(bob, "remote", "set-url", "origin", str(tmp_path / "no-such-remote"))
    repo_b, result, _ = _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z", push=True)
    assert result.attestation_sha == repo_b.out("rev-parse", "HEAD") and repo_b.out("rev-parse", "HEAD~1") == reviewed
    assert result.notes_pushed is False and result.notes_merged_remote is False
    assert "notes push refused" in result.notes_push_reason
    for noted in _noted(bob, reviewed):
        assert _whose(bob, noted) == [["bob"]]


def test_commit_goes_on_when_the_remotes_notes_cannot_be_merged(two_clones, tmp_path, monkeypatch):
    alice, bob = two_clones
    _, _, reviewed = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z", push=True)
    published = git(alice, "rev-parse", "refs/notes/signoff").stdout
    _merge_that_fails(monkeypatch)
    repo_b, result, _ = _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z", push=True)
    assert result.attestation_sha == repo_b.out("rev-parse", "HEAD")
    assert result.notes_pushed is False and result.notes_merged_remote is False
    assert result.notes_push_reason == "notes merge failed: error: simulated: the notes could not be merged"
    for noted in _noted(bob, reviewed):
        assert _whose(bob, noted) == [["bob"]]  # local, and it stays
    assert git(tmp_path / "origin.git", "rev-parse", "refs/notes/signoff").stdout == published  # nothing pushed over hers


def test_a_rollback_keeps_the_notes_that_were_merged_in_from_the_remote(two_clones, tmp_path):
    """The verifier rejects Bob's attestation after Alice's notes were merged
    into his clone. The rollback takes his record out and leaves hers: put back
    as they were before the merge, his notes would have none on that commit,
    and his next push would take hers off the remote."""
    alice, bob = two_clones
    _, _, reviewed = _attest(alice, tmp_path, "alice", "2026-01-01T00:00:00Z", push=True)
    published = git(alice, "rev-parse", "refs/notes/signoff").stdout
    origin = tmp_path / "origin.git"

    with pytest.raises(core.AttestError) as refused:
        _attest(bob, tmp_path, "bob", "2026-01-02T00:00:00Z", push=True, verifier=_RejectingVerifier())
    assert refused.value.code == 7 and "commit and notes removed" in str(refused.value)
    assert git(bob, "rev-parse", "HEAD").stdout.strip() == reviewed
    for noted in _noted(bob, reviewed):
        assert _whose(bob, noted) == [["alice"]]
    assert git(origin, "rev-parse", "refs/notes/signoff").stdout == published  # nothing was pushed

    _, result, _ = _attest(bob, tmp_path, "bob", "2026-01-03T00:00:00Z", push=True)
    assert result.notes_pushed is True
    for noted in _noted(bob, reviewed):
        assert _whose(origin, noted) == [["alice"], ["bob"]]
