"""Private-Git escrow exercised through the vendored producer, with real age identities."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from _attest_loader import SKILL_DIR, attest, verify_signoff
from helpers import commit_file, git

# Fixed synthetic X25519 public key and corrupted/low-order variants for age-independent tests.
SYNTHETIC_RECIPIENT = "age1k9ay9j596cm0zfemvmqnc3ln3yya3sv7ukftmnzxeqesyc8u33fs70nnd0"
BAD_CHECKSUM_RECIPIENT = "age1p9ay9j596cm0zfemvmqnc3ln3yya3sv7ukftmnzxeqesyc8u33fs70nnd0"
LOW_ORDER_RECIPIENT = "age1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq5cu47z"


def cli(repo, *args, check=True):
    result = subprocess.run(
        [sys.executable, str(Path(SKILL_DIR) / "attest.py"), *map(str, args)], cwd=repo, capture_output=True, text=True
    )
    if check:
        assert result.returncode == 0, result.stderr
    return result


@pytest.fixture
def archive(tmp_path):
    if not shutil.which("age") or not shutil.which("age-keygen"):
        pytest.skip("real escrow integration requires age and age-keygen")
    keys = {}
    recipients = []
    for name in ("reviewer", "team", "outsider"):
        identity = tmp_path / (name + ".key")
        subprocess.run(["age-keygen", "-o", str(identity)], capture_output=True, check=True)
        keys[name] = identity
        if name != "outsider":
            recipients.append(subprocess.check_output(["age-keygen", "-y", str(identity)], text=True).strip())
    remote = tmp_path / "private.git"
    git(tmp_path, "init", "--bare", str(remote))
    settings = tmp_path / "escrow.json"
    settings.write_text(json.dumps({"repository": str(remote), "recipients": recipients}))
    return settings, remote, keys


def prepare(repo, tmp_path, monkeypatch, *args):
    transcript = tmp_path / "session.jsonl"
    monkeypatch.setenv("GIT_SIGNOFF_TRANSCRIPT_FILE", str(transcript))
    progress = json.loads(cli(repo, "prepare", "--reference", "main", "--json", *args).stdout)
    snapshot = b"synthetic private conversation\r\n" + progress["marker"].encode() + b"\n\xff\n"
    transcript.write_bytes(snapshot)
    return transcript, snapshot


def commit(repo, *args):
    result = cli(repo, "commit", "--no-sign", "--email", "tester@example.org", "--level", "standard", "--json", *args)
    return json.loads(result.stdout)


def recovery(repo, target, settings, key, *args, check=True):
    return cli(repo, "escrow-recover", target, "--escrow-config", settings, "--identity", key, *args, check=check)


def test_recover_after_original_is_gone(scratch_repo, archive, tmp_path, monkeypatch):
    settings, remote, keys = archive
    transcript, snapshot = prepare(scratch_repo, tmp_path, monkeypatch)
    flags = ["--escrow-config", settings]
    assert not commit(scratch_repo, "--dry-run", *flags).get("escrow_stored")
    assert not git(remote, "for-each-ref").stdout.strip()
    result = commit(scratch_repo, *flags)
    assert result["escrow_stored"], result["warnings"]
    sha = result["attestation_sha"]
    ref = git(remote, "for-each-ref", "--format=%(refname)").stdout.strip()
    assert "Signoff-Transcript-Escrow: " + ref in result["message"]
    assert str(remote) not in result["message"]
    assert set(git(remote, "ls-tree", "--name-only", ref).stdout.splitlines()) == {"transcript.age", "manifest.json"}
    ciphertext = subprocess.check_output(["git", "show", ref + ":transcript.age"], cwd=remote)
    assert snapshot not in ciphertext and ciphertext.startswith(b"age-encryption.org/v1")
    manifest = json.loads(git(remote, "show", ref + ":manifest.json").stdout)
    assert manifest["attestation_sha"] == sha and len(manifest["recipients"]) == 2
    assert all(x.startswith("sha256:") for x in manifest["recipients"])
    transcript.unlink()
    monkeypatch.delenv("GIT_SIGNOFF_TRANSCRIPT_FILE")
    other = tmp_path / "other"
    git(tmp_path, "clone", "--no-local", str(scratch_repo), str(other))
    recovered = tmp_path / "recovered.jsonl"
    # The auditor needs only the private repository address and their own key.
    settings.write_text(json.dumps({"repository": str(remote)}))
    assert recovery(other, sha, settings, keys["outsider"], "--output", recovered, check=False).returncode != 0
    assert not recovered.exists()
    verified = recovery(other, sha, settings, keys["team"], "--output", recovered)
    assert hashlib.sha256(snapshot).hexdigest() in verified.stdout
    assert recovered.read_bytes() == snapshot and stat.S_IMODE(recovered.stat().st_mode) == 0o600
    assert recovery(other, sha, settings, keys["team"], "--output", recovered, check=False).returncode != 0
    git(other, "config", "user.name", "Auditor")
    git(other, "config", "user.email", "auditor@example.org")
    git(other, "checkout", "main")
    commit_file(other, "unrelated.txt", "main advanced", "advance main")
    git(other, "merge", "--no-ff", sha, "-m", "merge reviewed PR")
    recovery(other, "HEAD", settings, keys["team"])
    git(other, "fetch", "origin", "refs/notes/signoff:refs/notes/signoff")
    recovery(other, sha + "^", settings, keys["reviewer"])


def test_offline_retry_uses_exact_prefix_and_never_overwrites(scratch_repo, archive, tmp_path, monkeypatch):
    settings, remote, keys = archive
    transcript, snapshot = prepare(scratch_repo, tmp_path, monkeypatch)
    offline = tmp_path / "offline"
    remote.rename(offline)
    result = commit(scratch_repo, "--escrow-config", settings)
    assert result["ok"] and result["escrow_stored"] is False
    assert any("Escrow unconfirmed" in w for w in result["warnings"])
    offline.rename(remote)
    args = ["escrow-store", result["attestation_sha"], "--escrow-config", settings, "--transcript", transcript]
    for bad in (snapshot[:-1], b"X" + snapshot[1:]):
        transcript.write_bytes(bad)
        assert cli(scratch_repo, *args, check=False).returncode != 0
    assert not git(remote, "for-each-ref").stdout.strip()
    transcript.write_bytes(snapshot + b"later conversation")
    cli(scratch_repo, *args)
    before = git(remote, "for-each-ref").stdout
    assert cli(scratch_repo, *args, check=False).returncode != 0
    assert git(remote, "for-each-ref").stdout == before
    recovery(scratch_repo, "HEAD", settings, keys["team"])


@pytest.mark.parametrize(
    "damage", ["manifest", "manifest of another attestation", "ciphertext", "different plaintext", "extra bytes"]
)
def test_refuses_damaged_archive(scratch_repo, archive, tmp_path, monkeypatch, damage):
    settings, remote, keys = archive
    _, snapshot = prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--escrow-config", settings)
    assert result["escrow_stored"], result["warnings"]
    ref = git(remote, "for-each-ref", "--format=%(refname)").stdout.strip()
    editor = tmp_path / "editor"
    git(tmp_path, "clone", "-b", ref.removeprefix("refs/heads/"), str(remote), str(editor))
    if damage == "manifest":
        (editor / "manifest.json").write_text("{}")
    elif damage == "manifest of another attestation":
        # Everything else still matches, so only the attestation id tells the two apart.
        manifest = json.loads((editor / "manifest.json").read_text())
        assert manifest["attestation_sha"] == result["attestation_sha"]
        (editor / "manifest.json").write_text(json.dumps(manifest | {"attestation_sha": "0" * 40}))
    elif damage == "ciphertext":
        cipher = editor / "transcript.age"
        cipher.write_bytes(cipher.read_bytes()[:-1])
    else:
        data = snapshot + b"extra" if damage == "extra bytes" else b"x" * len(snapshot)
        recipient = json.loads(settings.read_text())["recipients"][1]
        changed = subprocess.check_output(["age", "-r", recipient], input=data)
        (editor / "transcript.age").write_bytes(changed)
    git(editor, "-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-am", "corrupted archive")
    git(editor, "push", "origin", "HEAD:" + ref)
    output = tmp_path / "export"
    fail = recovery(scratch_repo, "HEAD", settings, keys["team"], "--output", output, check=False)
    assert fail.returncode != 0 and not output.exists()


def test_legacy_attestation_can_be_archived_later(scratch_repo, archive, tmp_path, monkeypatch):
    settings, _, keys = archive
    transcript, _ = prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--no-push")
    assert "Signoff-Transcript-Escrow" not in result["message"]
    cli(scratch_repo, "escrow-store", "HEAD", "--escrow-config", settings, "--transcript", transcript)
    recovery(scratch_repo, "HEAD", settings, keys["team"])


def test_signoff_made_with_an_unusable_configuration_can_be_archived_once_it_is_fixed(
    scratch_repo, archive, tmp_path, monkeypatch
):
    """The warning says to run escrow-store with the attestation. That has to work without a locator."""
    settings, remote, keys = archive
    transcript, snapshot = prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--escrow-config", tmp_path / "typo.json")
    assert result["ok"] and "Signoff-Transcript-Escrow" not in result["message"]
    sha = result["attestation_sha"]
    cli(scratch_repo, "escrow-store", sha, "--escrow-config", settings, "--transcript", transcript)
    assert git(remote, "for-each-ref", "--format=%(refname)").stdout.split() == ["refs/heads/gsa-escrow/" + sha]
    assert hashlib.sha256(snapshot).hexdigest() in recovery(scratch_repo, sha, settings, keys["team"]).stdout


def test_target_mode_escrows_remote_attestation(scratch_repo, archive, tmp_path, monkeypatch):
    settings, _, keys = archive
    code = tmp_path / "code.git"
    git(tmp_path, "clone", "--bare", str(scratch_repo), str(code))
    git(scratch_repo, "remote", "add", "origin", str(code))
    git(scratch_repo, "checkout", "main")
    initial = git(scratch_repo, "rev-parse", "HEAD").stdout
    prepare(scratch_repo, tmp_path, monkeypatch, "--target", "feature")
    result = commit(scratch_repo, "--escrow-config", settings)
    assert result["branch_pushed"] and result["escrow_stored"]
    assert git(scratch_repo, "rev-parse", "HEAD").stdout == initial
    recovery(scratch_repo, "origin/feature", settings, keys["team"])


def test_no_push_and_no_digest_leave_archive_empty(scratch_repo, archive, tmp_path, monkeypatch):
    settings, remote, _ = archive
    prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--no-push", "--escrow-config", settings)
    assert not result["escrow_stored"] and any("--no-push" in w for w in result["warnings"])
    git(scratch_repo, "checkout", "-b", "another", "main")
    (scratch_repo / "another").write_text("new")
    git(scratch_repo, "add", "another")
    git(scratch_repo, "commit", "-m", "another")
    monkeypatch.delenv("GIT_SIGNOFF_TRANSCRIPT_FILE")
    cli(scratch_repo, "prepare", "--reference", "main")
    result = commit(scratch_repo, "--ack-no-transcript", "--escrow-config", settings)
    assert not result["escrow_stored"] and "Signoff-Transcript-Escrow" not in result["message"]
    assert not git(remote, "for-each-ref").stdout


def test_escrow_error_preserves_core_signoff(scratch_repo, tmp_path, monkeypatch):
    # No external age installation is required to exercise a configuration failure.
    prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--escrow-config", tmp_path / "missing.json")
    assert result["ok"] and not result["escrow_stored"] and result["warnings"]
    assert result["attestation_sha"] == git(scratch_repo, "rev-parse", "HEAD").stdout.strip()
    # A locator is a permanent record. None is written for an archive that was never configured.
    written = git(scratch_repo, "log", "-1", "--format=%B", "HEAD").stdout
    notes = [git(scratch_repo, "notes", "--ref=signoff", "show", obj).stdout for obj in ("HEAD^", "HEAD^^{tree}")]
    assert not any("Signoff-Transcript-Escrow" in text for text in (result["message"], written, *notes))
    told = [w for w in result["warnings"] if "missing.json" in w]
    assert told and "no escrow locator" in told[0] and f"escrow-store {result['attestation_sha']}" in told[0]
    verifier = str(Path(SKILL_DIR) / "verify_signoff.py")
    checked = subprocess.run(
        [sys.executable, verifier, "--audit", "HEAD"], cwd=scratch_repo, capture_output=True, text=True
    )
    assert checked.returncode == 0, checked.stderr


def test_rejects_shared_destination(scratch_repo, archive, tmp_path, monkeypatch):
    settings, remote, _ = archive
    git(scratch_repo, "remote", "add", "code", str(remote))
    prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--escrow-config", settings)
    assert not result["escrow_stored"] and any("separate from the code remote" in w for w in result["warnings"])
    assert "Signoff-Transcript-Escrow" not in result["message"]
    assert not git(remote, "for-each-ref", "--format=%(refname)", "refs/heads/gsa-escrow/").stdout


@pytest.mark.parametrize(
    ("code_url", "archive_url", "collides"),
    [
        ("git@Example.org:lab/code.git", "ssh://git@example.org/lab/code", True),
        ("https://example.org/lab/code.git", "https://example.org:443/lab/code/", True),
        (
            "ssh://git@example.org:2222/lab/code.git",
            "ssh://git@example.org:2223/lab/code.git",
            False,
        ),
        (
            "https://example.org/lab/code",
            "ssh://git@example.org/lab/archive.git",
            False,
        ),
        # The same repository under another spelling. Forges compare paths
        # without regard to letter case, and serve SSH beside HTTPS on a port of
        # its own, so neither tells two repositories apart.
        ("https://github.com/Lab/Code.git", "ssh://git@github.com/lab/code.git", True),
        ("git@github.com:Lab/Code.git", "https://github.com/lab/code", True),
        ("https://gitlab.example.org/lab/code.git", "ssh://git@gitlab.example.org:2222/lab/code.git", True),
        ("http://example.org:8080/lab/code.git", "https://example.org/lab/code.git", True),
        ("https://github.com./lab/code.git", "https://github.com/lab/code.git", True),
        ("https://example.org/lab//code.git", "https://example.org/lab/./code.git", True),
        ("https://example.org/lab/other/../code.git", "https://example.org/lab/code.git", True),
        ("https://example.org/lab/code.GIT", "git+ssh://git@example.org/lab/code", True),
        # Two ports of one protocol are two services, as before.
        ("https://example.org:8443/lab/code.git", "https://example.org/lab/code.git", False),
        ("https://example.org/lab/code.git", "https://example.com/lab/code.git", False),
    ],
)
def test_remote_destination_identity(scratch_repo, code_url, archive_url, collides):
    escrow = attest.load_sibling("escrow.py")
    git(
        scratch_repo,
        "remote",
        "add",
        "origin",
        "https://example.org/readonly/mirror.git",
    )
    git(scratch_repo, "remote", "set-url", "--push", "origin", code_url)
    if collides:
        with pytest.raises(escrow.EscrowError, match="separate from the code remote"):
            escrow._check_separate_destination(archive_url, scratch_repo)
    else:
        escrow._check_separate_destination(archive_url, scratch_repo)


def test_archive_outside_all_linked_worktrees(scratch_repo, tmp_path):
    escrow = attest.load_sibling("escrow.py")
    linked = tmp_path / "linked checkout"
    git(scratch_repo, "worktree", "add", "--detach", str(linked))
    for caller, other in ((linked, scratch_repo), (scratch_repo, linked)):
        with pytest.raises(escrow.EscrowError, match="outside all code worktrees"):
            escrow._check_separate_destination(str(other / "private.git"), caller)
        escrow._check_separate_destination(str(tmp_path / "private.git"), caller)


def _git_without_worktree_z(tmp_path, monkeypatch):
    """Put a `git` first on PATH that rejects `worktree list -z`, as Git before 2.36 does."""
    bindir = tmp_path / "old_git_bin"
    bindir.mkdir()
    shim = bindir / "git"
    shim.write_text(
        "#!/bin/sh\n"
        'case " $* " in\n'
        '  *" worktree list --porcelain -z "*) echo "error: unknown switch \\`z\'" >&2; exit 129 ;;\n'
        "esac\n"
        f'exec "{shutil.which("git")}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    refused = subprocess.run(["git", "worktree", "list", "--porcelain", "-z"], capture_output=True)
    assert refused.returncode == 129, "the stand-in git is not the one being run"


def test_archive_outside_all_linked_worktrees_with_git_that_lacks_worktree_z(scratch_repo, tmp_path, monkeypatch):
    """Stock Ubuntu 22.04 ships Git 2.34. The check must still see every worktree there."""
    escrow = attest.load_sibling("escrow.py")
    linked = tmp_path / "linked checkout"
    git(scratch_repo, "worktree", "add", "--detach", str(linked))
    _git_without_worktree_z(tmp_path, monkeypatch)
    for caller, other in ((linked, scratch_repo), (scratch_repo, linked)):
        with pytest.raises(escrow.EscrowError, match="outside all code worktrees"):
            escrow._check_separate_destination(str(other / "private.git"), caller)
        escrow._check_separate_destination(str(tmp_path / "private.git"), caller)


def test_worktree_listing_that_cannot_be_read_line_by_line_is_refused(scratch_repo, tmp_path, monkeypatch):
    """Without -z a path with a line break in it arrives as two lines. Reading only
    the first would test the archive against a directory that is not the worktree."""
    escrow = attest.load_sibling("escrow.py")
    linked = tmp_path / "linked\ncheckout"
    git(scratch_repo, "worktree", "add", "--detach", str(linked))
    inside = str(linked / "private.git")
    with pytest.raises(escrow.EscrowError, match="outside all code worktrees"):
        escrow._check_separate_destination(inside, scratch_repo)
    _git_without_worktree_z(tmp_path, monkeypatch)
    with pytest.raises(escrow.EscrowError, match="Git 2.36 or newer"):
        escrow._check_separate_destination(inside, scratch_repo)


def _uncontacted_settings(tmp_path):
    """A usable configuration for sign-offs made with --no-push: nothing is uploaded, and age is not needed."""
    settings = tmp_path / "uncontacted-escrow.json"
    archive_path = str(tmp_path / "never-created.git")
    settings.write_text(json.dumps({"repository": archive_path, "recipients": [SYNTHETIC_RECIPIENT]}))
    return settings


def test_resolve_clean_merge_and_direct_note(scratch_repo, tmp_path, monkeypatch):
    escrow = attest.load_sibling("escrow.py")
    prepare(scratch_repo, tmp_path, monkeypatch)
    feature = commit(scratch_repo, "--no-push", "--escrow-config", _uncontacted_settings(tmp_path))
    assert "Signoff-Transcript-Escrow: refs/heads/gsa-escrow/" in feature["message"]
    git(scratch_repo, "checkout", "main")
    commit_file(scratch_repo, "unrelated.txt", "main advanced", "advance main")
    git(scratch_repo, "merge", "--no-ff", "feature", "-m", "merge reviewed PR")
    repo = attest.GitRepo(str(scratch_repo))
    resolve = escrow.resolve_snapshot
    assert resolve(repo, verify_signoff, "HEAD", writing=False).attestation == feature["attestation_sha"]
    with pytest.raises(escrow.EscrowError, match="original attestation commit"):
        resolve(repo, verify_signoff, "HEAD", writing=True)
    # A later review of the merge itself takes precedence over the PR transcript.
    prepare(scratch_repo, tmp_path, monkeypatch, "--reference", "HEAD^")
    merged = commit(scratch_repo, "--no-push", "--escrow-config", _uncontacted_settings(tmp_path))
    assert resolve(repo, verify_signoff, "HEAD^", writing=False).digest == merged["transcript_digest"]


def test_escrow_note_copied_onto_another_commit_is_not_followed(scratch_repo, tmp_path, monkeypatch):
    """A note is only words attached to an object. Its locator counts for a commit
    when the note says that commit, or its tree, is what was reviewed."""
    escrow = attest.load_sibling("escrow.py")
    prepare(scratch_repo, tmp_path, monkeypatch)
    commit(scratch_repo, "--no-push", "--escrow-config", _uncontacted_settings(tmp_path))
    repo = attest.GitRepo(str(scratch_repo))
    reviewed_note = git(scratch_repo, "notes", "--ref=signoff", "show", "HEAD^").stdout
    assert "Signoff-Transcript-Escrow: refs/heads/gsa-escrow/" in reviewed_note
    assert escrow.resolve_snapshot(repo, verify_signoff, "HEAD^", writing=False).ref.startswith(escrow.REF_PREFIX)
    git(scratch_repo, "notes", "--ref=signoff", "add", "-m", reviewed_note, "main")
    with pytest.raises(escrow.EscrowError, match="expected one intact escrow note"):
        escrow.resolve_snapshot(repo, verify_signoff, "main", writing=False)


@pytest.mark.parametrize(
    "locator",
    [
        "refs/heads/main",
        "refs/heads/gsa-escrow/" + "A" * 32,
        "refs/heads/gsa-escrow/" + "a" * 31,
        "refs/heads/gsa-escrow/" + "a" * 32 + "/../../main",
        "refs/notes/signoff",
        "s3://lab-escrow/signoff/transcript.age",
    ],
)
def test_locator_that_is_not_an_escrow_branch_is_refused(scratch_repo, tmp_path, monkeypatch, locator):
    """The locator comes from the code repository and names what to fetch from the
    private archive. Only a branch this tool could have written is fetched."""
    escrow = attest.load_sibling("escrow.py")
    prepare(scratch_repo, tmp_path, monkeypatch)
    written = commit(scratch_repo, "--no-push", "--escrow-config", _uncontacted_settings(tmp_path))
    repo = attest.GitRepo(str(scratch_repo))
    assert escrow.resolve_snapshot(repo, verify_signoff, "HEAD", writing=False).ref in written["message"]
    lines = written["message"].splitlines()
    (index,) = [i for i, line in enumerate(lines) if line.startswith("Signoff-Transcript-Escrow: ")]
    lines[index] = "Signoff-Transcript-Escrow: " + locator
    git(scratch_repo, "reset", "-q", "--hard", "HEAD^")
    git(scratch_repo, "commit", "-q", "--allow-empty", "-m", "\n".join(lines) + "\n")
    for writing in (False, True):
        with pytest.raises(escrow.EscrowError, match="unsupported escrow locator"):
            escrow.resolve_snapshot(repo, verify_signoff, "HEAD", writing=writing)


def test_archive_git_does_not_follow_the_callers_git_environment(scratch_repo, tmp_path, monkeypatch):
    """Git exports GIT_DIR and friends to hooks and aliases. Run from one, the
    archive's scratch repository would otherwise be the code repository: `init
    --bare` would reconfigure it and the ciphertext would be written into it."""
    escrow = attest.load_sibling("escrow.py")
    code_git = scratch_repo / ".git"
    count = len(list((code_git / "objects").rglob("*")))
    monkeypatch.setenv("GIT_DIR", str(code_git))
    monkeypatch.setenv("GIT_WORK_TREE", str(scratch_repo))
    monkeypatch.setenv("GIT_INDEX_FILE", str(code_git / "index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(code_git / "objects"))
    scratch = tmp_path / "archive scratch"
    scratch.mkdir()
    escrow._archive_git(str(scratch), "init", "--bare", "--template=", "-q")
    blob = escrow._archive_git(str(scratch), "hash-object", "-w", "--stdin", data=b"ciphertext").decode().strip()
    assert (scratch / "objects" / blob[:2] / blob[2:]).is_file()
    assert len(list((code_git / "objects").rglob("*"))) == count
    assert git(scratch_repo, "config", "--get", "core.bare").stdout.strip() == "false"


def _attest_branch(repo, tmp_path, monkeypatch):
    prepare(repo, tmp_path, monkeypatch)
    return commit(repo, "--no-push", "--escrow-config", _uncontacted_settings(tmp_path))


def test_resolve_merge_follows_its_one_attestation_parent_in_either_position(scratch_repo, tmp_path, monkeypatch):
    """"Update branch" records the reviewed branch first and main second.
    Following the second parent by position led wherever main's tip led."""
    escrow = attest.load_sibling("escrow.py")
    feature = _attest_branch(scratch_repo, tmp_path, monkeypatch)
    git(scratch_repo, "checkout", "main")
    commit_file(scratch_repo, "unrelated.txt", "main advanced", "advance main")
    git(scratch_repo, "checkout", "feature")
    git(scratch_repo, "merge", "--no-ff", "main", "-m", "Merge branch 'main' into feature")
    updated = git(scratch_repo, "rev-parse", "HEAD").stdout.strip()
    assert git(scratch_repo, "log", "-1", "--format=%P").stdout.split()[0] == feature["attestation_sha"]
    snapshot = escrow.resolve_snapshot(attest.GitRepo(str(scratch_repo)), verify_signoff, "HEAD", writing=False)
    assert snapshot.attestation == feature["attestation_sha"]
    assert snapshot.merge == updated


def test_resolve_merge_refuses_to_pick_a_parent_by_position(scratch_repo, tmp_path, monkeypatch):
    escrow = attest.load_sibling("escrow.py")
    repo = attest.GitRepo(str(scratch_repo))
    _attest_branch(scratch_repo, tmp_path, monkeypatch)
    git(scratch_repo, "checkout", "main")
    git(scratch_repo, "merge", "--no-ff", "feature", "-m", "Merge pull request #1")
    # Unreviewed work with main merged into it: [unreviewed tip, main's merge of
    # pull request #1]. Position led to pull request #1's transcript.
    git(scratch_repo, "checkout", "-q", "-b", "unreviewed", "main~1")
    commit_file(scratch_repo, "unreviewed.txt", "nobody read this", "unreviewed work")
    git(scratch_repo, "merge", "--no-ff", "main", "-m", "Merge branch 'main' into unreviewed")
    with pytest.raises(escrow.EscrowError, match="0 attestation-commit parents"):
        escrow.resolve_snapshot(repo, verify_signoff, "HEAD", writing=False)
    # Two reviewed branches merged together: two transcripts, and the merge does not say which is meant.
    git(scratch_repo, "checkout", "-q", "-b", "second", "main~1")
    commit_file(scratch_repo, "second.txt", "second\n", "second feature")
    _attest_branch(scratch_repo, tmp_path, monkeypatch)
    git(scratch_repo, "merge", "--no-ff", "feature", "-m", "merge the first reviewed branch")
    with pytest.raises(escrow.EscrowError, match="2 attestation-commit parents"):
        escrow.resolve_snapshot(repo, verify_signoff, "HEAD", writing=False)


def test_resolve_merge_says_why_a_changed_merge_is_not_followed(scratch_repo, tmp_path, monkeypatch):
    """A merge that added something of its own is not a clean merge of its
    parents; recovery gives that reason, not a request for an escrow note."""
    escrow = attest.load_sibling("escrow.py")
    _attest_branch(scratch_repo, tmp_path, monkeypatch)
    git(scratch_repo, "checkout", "main")
    commit_file(scratch_repo, "unrelated.txt", "main advanced", "advance main")
    git(scratch_repo, "merge", "--no-ff", "--no-commit", "feature")
    (scratch_repo / "added-in-merge.txt").write_text("nobody reviewed this")
    git(scratch_repo, "add", "added-in-merge.txt")
    git(scratch_repo, "commit", "-m", "Merge pull request #1, plus one file")
    with pytest.raises(escrow.EscrowError, match="tree does not match clean 3-way merge"):
        escrow.resolve_snapshot(attest.GitRepo(str(scratch_repo)), verify_signoff, "HEAD", writing=False)


def test_recovery_says_whose_transcript_it_is(scratch_repo, archive, tmp_path, monkeypatch):
    settings, _, keys = archive
    prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--escrow-config", settings)
    assert result["escrow_stored"], result["warnings"]
    attestation = result["attestation_sha"]
    reviewed = git(scratch_repo, "rev-parse", f"{attestation}^").stdout.strip()
    direct = recovery(scratch_repo, attestation, settings, keys["team"]).stdout.splitlines()
    assert direct[1:] == [f"Transcript of attestation {attestation[:7]}, reviewed commit {reviewed[:7]}"]
    git(scratch_repo, "checkout", "main")
    commit_file(scratch_repo, "unrelated.txt", "main advanced", "advance main")
    git(scratch_repo, "merge", "--no-ff", "feature", "-m", "Merge pull request #1")
    merged = git(scratch_repo, "rev-parse", "HEAD").stdout.strip()
    via_merge = recovery(scratch_repo, "HEAD", settings, keys["team"]).stdout.splitlines()
    assert via_merge[1] == direct[1]
    assert via_merge[2] == f"Reached through one parent of merge commit {merged[:7]}; the other parent is not covered by it"


def test_archive_push_rewrite_respects_code_destination(scratch_repo, archive, tmp_path, monkeypatch):
    settings, private, _ = archive
    code = tmp_path / "code.git"
    git(tmp_path, "init", "--bare", str(code))
    git(scratch_repo, "remote", "add", "origin", str(code))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    git(scratch_repo, "config", "--global", f"url.{code}.pushInsteadOf", str(private))
    prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--escrow-config", settings)
    assert not result["escrow_stored"] and any("separate from the code remote" in w for w in result["warnings"])
    assert "Signoff-Transcript-Escrow" not in result["message"]
    assert not git(code, "for-each-ref", "refs/heads/gsa-escrow/").stdout


def _git_only_path(tmp_path):
    bindir = tmp_path / "git_only_bin"
    bindir.mkdir(exist_ok=True)
    git_bin = shutil.which("git")
    assert git_bin, "git must be on PATH"
    link = bindir / "git"
    if not link.exists():
        link.symlink_to(git_bin)
    return str(bindir)


def test_global_sha256_default_with_sha1_archive_and_sha256_archive_rejected(scratch_repo, archive, tmp_path, monkeypatch):
    settings, remote, keys = archive
    gitconfig = tmp_path / "sha256.gitconfig"
    gitconfig.write_text("[init]\n\tdefaultObjectFormat = sha256\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))

    # Local Git defaults to SHA-256 while code and archive repositories are SHA-1.
    assert git(remote, "rev-parse", "--show-object-format").stdout.strip() == "sha1"
    prepare(scratch_repo, tmp_path, monkeypatch)
    result = commit(scratch_repo, "--escrow-config", settings)
    assert result["escrow_stored"], result["warnings"]
    recovery(scratch_repo, "HEAD", settings, keys["team"])

    # A SHA-256 archive repository is unsupported and reported clearly.
    sha256_archive = tmp_path / "sha256-archive.git"
    git(tmp_path, "init", "--bare", "--object-format=sha256", str(sha256_archive))
    bad_settings = tmp_path / "sha256-escrow.json"
    bad_settings.write_text(json.dumps({"repository": str(sha256_archive), "recipients": [SYNTHETIC_RECIPIENT]}))
    git(scratch_repo, "checkout", "-b", "sha256-check", "main")
    commit_file(scratch_repo, "s.txt", "sha256 archive test", "add s.txt")
    prepare(scratch_repo, tmp_path, monkeypatch)
    failed = commit(scratch_repo, "--escrow-config", bad_settings)
    assert not failed["escrow_stored"]
    assert any("SHA-1" in w for w in failed["warnings"]), failed["warnings"]


def test_global_push_gpgsign_preserved_when_supported_and_clear_when_not(scratch_repo, archive, tmp_path, monkeypatch):
    settings, remote, keys = archive
    gitconfig = tmp_path / "gpgsign.gitconfig"
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))

    # 1. Opportunistic push.gpgSign=if-asked does not break unsigned archives.
    gitconfig.write_text("[push]\n\tgpgSign = if-asked\n", encoding="utf-8")
    prepare(scratch_repo, tmp_path, monkeypatch)
    if_asked = commit(scratch_repo, "--escrow-config", settings)
    assert if_asked["escrow_stored"], if_asked["warnings"]

    # 2. Explicit push.gpgSign=true against an archive without signed-push support reports clearly.
    if not shutil.which("ssh-keygen"):
        pytest.skip("the signed-push cases need ssh-keygen to make a signing key (the if-asked case above ran)")
    ssh_key = tmp_path / "id_ed25519"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(ssh_key)], check=True)
    gitconfig.write_text(
        f"[push]\n\tgpgSign = true\n[gpg]\n\tformat = ssh\n[user]\n\tsigningkey = {ssh_key}.pub\n",
        encoding="utf-8",
    )
    git(scratch_repo, "checkout", "-b", "unsigned-remote", "main")
    commit_file(scratch_repo, "u.txt", "unsigned remote", "add u.txt")
    prepare(scratch_repo, tmp_path, monkeypatch)
    unsupported = commit(scratch_repo, "--no-sign", "--escrow-config", settings)
    assert not unsupported["escrow_stored"]
    assert any("push.gpgSign" in w and "signed push" in w for w in unsupported["warnings"]), unsupported["warnings"]

    # 3. Explicit valueless `[push] gpgSign` (Git boolean true) with receive.certNonceSeed
    #    preserves signed push and succeeds; missing signing key reports clearly without hanging.
    git(remote, "config", "receive.certNonceSeed", "local-test-seed")
    gitconfig.write_text("[push]\n\tgpgSign\n[gpg]\n\tformat = ssh\n", encoding="utf-8")
    git(scratch_repo, "checkout", "-b", "missing-key-remote", "main")
    commit_file(scratch_repo, "mk.txt", "missing key", "add mk.txt")
    prepare(scratch_repo, tmp_path, monkeypatch)
    missing_key = commit(scratch_repo, "--no-sign", "--escrow-config", settings)
    assert not missing_key["escrow_stored"]
    assert any("user.signingkey" in w for w in missing_key["warnings"]), missing_key["warnings"]

    gitconfig.write_text(
        f"[push]\n\tgpgSign\n[gpg]\n\tformat = ssh\n[user]\n\tsigningkey = {ssh_key}.pub\n",
        encoding="utf-8",
    )
    git(scratch_repo, "checkout", "-b", "signed-remote", "main")
    commit_file(scratch_repo, "sr.txt", "signed remote", "add sr.txt")
    prepare(scratch_repo, tmp_path, monkeypatch)
    signed_ok = commit(scratch_repo, "--no-sign", "--escrow-config", settings)
    assert signed_ok["escrow_stored"], signed_ok["warnings"]
    recovery(scratch_repo, "HEAD", settings, keys["reviewer"])


def test_age_independent_config_recipient_and_digest_validation(scratch_repo, tmp_path, monkeypatch):
    escrow = attest.load_sibling("escrow.py")
    monkeypatch.setenv("PATH", _git_only_path(tmp_path))

    # Snapshot.verify enforces exact byte length and SHA-256 digest without age.
    payload = b"exact attested prefix"
    digest = "sha256:" + hashlib.sha256(payload).hexdigest()
    snap = escrow.Snapshot("refs/heads/gsa-escrow/" + "a" * 32, "b" * 40, "c" * 40, digest, len(payload))
    snap.verify(payload)
    for tampered in (payload[:-1], payload + b"!", b"X" + payload[1:]):
        with pytest.raises(escrow.EscrowError, match="length or SHA-256"):
            snap.verify(tampered)

    # Configuration and recipient validation work completely offline without age.
    dest = str(tmp_path / "offline-archive.git")
    cfg = tmp_path / "cfg.json"
    for invalid_body, match in [
        ("{not json", "Expecting property name"),
        (json.dumps(["list"]), "set repository"),
        (json.dumps({"repository": "relative/path.git", "recipients": [SYNTHETIC_RECIPIENT]}), "absolute repository path"),
        (json.dumps({"repository": "https://user@example.org/lab/p.git", "recipients": [SYNTHETIC_RECIPIENT]}), "without embedded secrets"),
        (json.dumps({"repository": "ssh://git@example.org/lab/p.git?foo=1", "recipients": [SYNTHETIC_RECIPIENT]}), "without embedded secrets"),
        (json.dumps({"repository": dest, "recipients": []}), "native age X25519"),
        (json.dumps({"repository": dest, "recipients": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5"]}), "native age X25519"),
        (json.dumps({"repository": dest, "recipients": [BAD_CHECKSUM_RECIPIENT]}), "unusable age recipient"),
        (json.dumps({"repository": dest, "recipients": [LOW_ORDER_RECIPIENT]}), "unusable age recipient"),
    ]:
        cfg.write_text(invalid_body, encoding="utf-8")
        with pytest.raises(ValueError, match=match):
            escrow.config(str(cfg), str(scratch_repo), writing=True)

    cfg.write_text(json.dumps({"repository": dest, "recipients": [SYNTHETIC_RECIPIENT]}), encoding="utf-8")
    resolved_dest, resolved_keys = escrow.config(str(cfg), str(scratch_repo), writing=True)
    assert resolved_dest == str((tmp_path / "offline-archive.git").resolve())
    assert resolved_keys == [SYNTHETIC_RECIPIENT]


def test_destination_validation_checks_multiple_pushurls_both_sides(scratch_repo, tmp_path, monkeypatch):
    escrow = attest.load_sibling("escrow.py")
    gitconfig = tmp_path / "multi.gitconfig"
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    gitconfig.write_text("", encoding="utf-8")

    # Multiple pushurl values on a code remote: second pushurl matches archive destination.
    git(scratch_repo, "remote", "add", "origin", "https://example.org/lab/fetch-mirror.git")
    git(scratch_repo, "remote", "set-url", "--push", "origin", "https://example.org/lab/push-one.git")
    git(scratch_repo, "remote", "set-url", "--add", "--push", "origin", "https://example.org/lab/push-two.git")

    cfg = tmp_path / "escrow.json"
    cfg.write_text(
        json.dumps({"repository": "ssh://git@example.org/lab/push-two", "recipients": [SYNTHETIC_RECIPIENT]}),
        encoding="utf-8",
    )
    with pytest.raises(escrow.EscrowError, match="separate from the code remote"):
        escrow.config(str(cfg), str(scratch_repo), writing=True)

    # Global pushInsteadOf rewrite redirecting safe archive URL to the second code pushurl is caught in config().
    gitconfig.write_text(
        '[url "https://example.org/lab/push-two.git"]\n'
        '\tpushInsteadOf = "ssh://git@example.org/lab/safe-archive.git"\n',
        encoding="utf-8",
    )
    cfg.write_text(
        json.dumps({"repository": "ssh://git@example.org/lab/safe-archive.git", "recipients": [SYNTHETIC_RECIPIENT]}),
        encoding="utf-8",
    )
    with pytest.raises(escrow.EscrowError, match="separate from the code remote"):
        escrow.config(str(cfg), str(scratch_repo), writing=True)

    # Multiple pushurl values on code remote where the second pushurl is rewritten via insteadOf,
    # and multiple url values on another remote rewritten via pushInsteadOf.
    git(scratch_repo, "remote", "set-url", "--add", "--push", "origin", "alias:second-target")
    git(scratch_repo, "config", "url.ssh://git@example.org/lab/rewritten-two.git.insteadOf", "alias:second-target")
    gitconfig.write_text("", encoding="utf-8")
    cfg.write_text(
        json.dumps({"repository": "https://example.org/lab/rewritten-two", "recipients": [SYNTHETIC_RECIPIENT]}),
        encoding="utf-8",
    )
    with pytest.raises(escrow.EscrowError, match="separate from the code remote"):
        escrow.config(str(cfg), str(scratch_repo), writing=True)

    git(scratch_repo, "remote", "add", "mirror", "https://example.org/lab/mirror-one.git")
    git(scratch_repo, "remote", "set-url", "--add", "mirror", "alias:mirror-two")
    git(scratch_repo, "config", "url.ssh://git@example.org/lab/mirror-two.git.pushInsteadOf", "alias:mirror-two")
    cfg.write_text(
        json.dumps({"repository": "https://example.org/lab/mirror-two", "recipients": [SYNTHETIC_RECIPIENT]}),
        encoding="utf-8",
    )
    with pytest.raises(escrow.EscrowError, match="separate from the code remote"):
        escrow.config(str(cfg), str(scratch_repo), writing=True)


def test_dry_run_warns_offline_without_blocking_signoff(scratch_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", _git_only_path(tmp_path))
    prepare(scratch_repo, tmp_path, monkeypatch)

    # 1. Missing configuration + missing age both surface on dry-run; exit remains 0.
    missing_res = commit(scratch_repo, "--dry-run", "--escrow-config", tmp_path / "missing.json")
    assert missing_res["ok"] and "escrow_stored" not in missing_res
    assert any("missing.json" in w or "No such file" in w for w in missing_res["warnings"]), missing_res["warnings"]
    assert any("age" in w for w in missing_res["warnings"]), missing_res["warnings"]
    assert "Signoff-Transcript-Escrow" not in missing_res["message"]
    assert any("no escrow locator" in w for w in missing_res["warnings"]), missing_res["warnings"]

    # 2. Unusable recipient key surfaces on dry-run without needing age installed.
    bad_key_cfg = tmp_path / "bad-key.json"
    bad_key_cfg.write_text(
        json.dumps(
            {
                "repository": "ssh://git@unreachable.invalid/lab/private-transcripts.git",
                "recipients": [BAD_CHECKSUM_RECIPIENT],
            }
        ),
        encoding="utf-8",
    )
    bad_key_res = commit(scratch_repo, "--dry-run", "--escrow-config", bad_key_cfg)
    assert bad_key_res["ok"] and "Signoff-Transcript-Escrow" not in bad_key_res["message"]
    assert any("recipient" in w for w in bad_key_res["warnings"]), bad_key_res["warnings"]

    # 3. Valid remote SSH config stays offline during dry-run (unreachable host is never contacted)
    #    and warns about missing age; ordinary dry-run without --escrow-config emits no escrow warnings.
    valid_offline_cfg = tmp_path / "valid-offline.json"
    valid_offline_cfg.write_text(
        json.dumps(
            {
                "repository": "ssh://git@unreachable.invalid/lab/private-transcripts.git",
                "recipients": [SYNTHETIC_RECIPIENT],
            }
        ),
        encoding="utf-8",
    )
    offline_res = commit(scratch_repo, "--dry-run", "--escrow-config", valid_offline_cfg)
    assert offline_res["ok"] and "Signoff-Transcript-Escrow: refs/heads/gsa-escrow/" in offline_res["message"]
    assert any("age" in w for w in offline_res["warnings"]), offline_res["warnings"]
    assert not any("configuration" in w.lower() or "recipient" in w.lower() for w in offline_res["warnings"])

    no_push_res = commit(scratch_repo, "--dry-run", "--no-push", "--escrow-config", valid_offline_cfg)
    assert no_push_res["ok"] and any("--no-push" in w for w in no_push_res["warnings"]), no_push_res["warnings"]

    plain_res = commit(scratch_repo, "--dry-run")
    assert plain_res["ok"] and not any("escrow" in w.lower() for w in plain_res["warnings"])

    # 4. Unavailable transcript warns during dry-run too.
    monkeypatch.delenv("GIT_SIGNOFF_TRANSCRIPT_FILE")
    no_tx_res = commit(scratch_repo, "--dry-run", "--ack-no-transcript", "--escrow-config", valid_offline_cfg)
    assert no_tx_res["ok"] and "Signoff-Transcript-Escrow" not in no_tx_res["message"]
    assert any("no transcript" in w.lower() for w in no_tx_res["warnings"]), no_tx_res["warnings"]

