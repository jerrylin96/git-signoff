"""Optional age-encrypted transcript storage in a separate, user-owned Git repository."""

import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import unquote, urlsplit

REF_PREFIX = "refs/heads/gsa-escrow/"
REF_RE = re.compile(re.escape(REF_PREFIX) + r"[a-f0-9]{32}")
SHA_RE = re.compile(r"[0-9a-f]{40}")
RECIPIENT_RE = re.compile(r"age1[023456789acdefghjklmnpqrstuvwxyz]{58}")
BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BECH32_GEN = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)


class EscrowError(ValueError):
    pass


def _valid_recipient(key: str) -> bool:
    """Verify native age X25519 Bech32 checksum, zero padding bits, and non-low-order point."""
    if not isinstance(key, str) or not RECIPIENT_RE.fullmatch(key):
        return False
    values = [3, 3, 3, 0, 1, 7, 5] + [BECH32_CHARSET.index(c) for c in key[4:]]
    chk = 1
    for val in values:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ val
        for bit in range(5):
            if (top >> bit) & 1:
                chk ^= BECH32_GEN[bit]
    if chk != 1:
        return False
    acc = 0
    bits = 0
    raw = bytearray()
    for val in values[7:-6]:
        acc = (acc << 5) | val
        bits += 5
        if bits >= 8:
            bits -= 8
            raw.append((acc >> bits) & 0xFF)
    if bits != 4 or (acc & 0xF) != 0 or len(raw) != 32:
        return False
    prime = (1 << 255) - 19
    x, z = int.from_bytes(raw, "little") & ((1 << 255) - 1), 1
    for _ in range(3):
        a, b = (x + z) ** 2 % prime, (x - z) ** 2 % prime
        c = (a - b) % prime
        x, z = a * b % prime, c * (b + 121666 * c) % prime
    return z != 0


@dataclass(frozen=True)
class Snapshot:
    ref: str
    attestation: str | None  # the original commit can disappear after squash
    reviewed: str
    digest: str
    count: int
    merge: str | None = None  # the merge commit named as target, when the snapshot is one parent's

    def verify(self, data):
        if len(data) != self.count or "sha256:" + hashlib.sha256(data).hexdigest() != self.digest:
            raise EscrowError("snapshot length or SHA-256 differs from the Git attestation")


def _repository_id(location, source):
    """Where a Git location points: a local path, or the host, protocol, port and path of a remote one."""
    if Path(location).is_absolute():
        return Path(location).resolve()
    if "://" not in location:
        scp = re.fullmatch(r"(?:[^@/:]+@)?(\[[^\]]+\]|[^/:]+):(.+)", location)
        if not scp:
            return (Path(source) / location).resolve()
        location = f"ssh://{scp[1]}/{scp[2]}"
    url = urlsplit(location)
    if url.scheme == "file" and url.hostname in (None, "localhost"):
        return Path(unquote(url.path)).resolve()
    port = url.port
    if port is None:
        port = {"ssh": 22, "https": 443, "http": 80, "git": 9418}.get(url.scheme)
    # One repository has many spellings: a trailing dot on the host, a doubled or
    # dotted path segment, a ".git" suffix, and on every common forge any letter case.
    host = (url.hostname or "").removesuffix(".")
    path = posixpath.normpath("/" + unquote(url.path)).strip("/").casefold().removesuffix(".git")
    return host, url.scheme, port, path


def _same_repository(one, other):
    """Whether two locations may name one repository. Errs toward yes: a wrong yes
    asks for another archive, a wrong no publishes transcripts beside the code."""
    if isinstance(one, Path) or isinstance(other, Path):
        return one == other
    (host, protocol, port, path), (other_host, other_protocol, other_port, other_path) = one, other
    if (host, path) != (other_host, other_path):
        return False
    # A server answers SSH and HTTPS on different ports, so a port tells two
    # repositories apart only when both locations use the same protocol.
    return protocol != other_protocol or port == other_port


def _worktree_roots(source):
    """The directory of every worktree registered with the code repository."""
    command = ["git", "worktree", "list", "--porcelain"]
    listing = _run([*command, "-z"], cwd=source, what="listing code worktrees", check=False)
    if listing.returncode == 0:
        fields = listing.stdout.split(b"\0")
    else:
        # Git before 2.36 has no -z. Its line form splits a path with a line break
        # in it across two lines, so a line that is no known field is refused: the
        # first half alone would name a directory that is not the worktree.
        fields = _run(command, cwd=source, what="listing code worktrees").split(b"\n")
        known = (b"worktree ", b"HEAD ", b"branch ", b"bare", b"detached", b"locked", b"prunable")
        if any(field and not field.startswith(known) for field in fields):
            raise EscrowError("could not read the list of code worktrees; a local archive needs Git 2.36 or newer here")
    return [Path(os.fsdecode(field[9:])) for field in fields if field.startswith(b"worktree ")]


def _check_separate_destination(destination, source):
    identity = _repository_id(destination, source)
    if isinstance(identity, Path):
        roots = _worktree_roots(source)
        common = _run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=source,
            what="locating shared Git directory",
        )
        roots.append(Path(os.fsdecode(common).removesuffix("\n")))
        if any(identity.is_relative_to(root.resolve()) for root in roots):
            raise EscrowError("choose an escrow repository outside all code worktrees and their Git directory")
    # Check literal configured URLs too: code-repository rewrite rules may differ
    # from the global rules used by the isolated archive Git process.
    raw = subprocess.run(
        ["git", "config", "--null", "--get-regexp", r"^remote\..*\.(url|pushurl)$"],
        cwd=source, capture_output=True,
    )
    if raw.returncode not in (0, 1):
        raise EscrowError("could not read configured code remotes")
    for record in raw.stdout.split(b"\0"):
        if record and _same_repository(_repository_id(os.fsdecode(record.partition(b"\n")[2]), source), identity):
            raise EscrowError("choose a private repository separate from the code remote")
    remotes = _run(["git", "remote"], cwd=source, what="listing code remotes").decode().splitlines()
    for remote in remotes:
        for direction in ([], ["--push"]):
            urls = _run(
                ["git", "remote", "get-url", "--all", *direction, "--", remote],
                cwd=source,
                what="reading code remote URLs",
            )
            if any(_same_repository(_repository_id(url, source), identity) for url in os.fsdecode(urls).splitlines()):
                raise EscrowError("choose a private repository separate from the code remote")


def config(path, source, writing):
    """Read only the explicitly selected local configuration, never a trailer URL."""
    with open(path, encoding="utf-8") as stream:
        try:
            settings = json.load(stream)
        except RecursionError as exc:
            raise EscrowError("invalid escrow configuration") from exc
    if not isinstance(settings, dict) or not isinstance(settings.get("repository"), str):
        raise EscrowError("set repository in the escrow configuration")
    destination = settings["repository"]
    if not destination or any(ord(c) < 32 for c in destination):
        raise EscrowError("invalid escrow repository")
    local = Path(destination).is_absolute()
    if local:
        destination = str(Path(destination).resolve())
        if Path(destination).is_relative_to(Path(source).resolve()):
            raise EscrowError("choose an escrow repository outside the code checkout")
    else:
        url = urlsplit(destination)
        if (
            url.scheme not in ("ssh", "https")
            or not url.hostname
            or not url.path.strip("/")
            or (url.scheme == "https" and url.username)
            or url.password is not None
            or url.query
            or url.fragment
        ):
            raise EscrowError("use an absolute repository path, ssh:// URL or https:// URL without embedded secrets")
    recipients = settings.get("recipients", [])
    if writing:
        if (
            not isinstance(recipients, list)
            or not recipients
            or not all(isinstance(key, str) and RECIPIENT_RE.fullmatch(key) for key in recipients)
        ):
            raise EscrowError("set recipients to a list of native age X25519 public keys")
        if not all(_valid_recipient(key) for key in recipients):
            raise EscrowError("unusable age recipient public key (invalid checksum or low-order X25519 point)")
        checked = {destination}
        _check_separate_destination(destination, source)
        for push_url in _effective_archive_push_urls(destination):
            if push_url not in checked:
                checked.add(push_url)
                _check_separate_destination(push_url, source)
    return destination, recipients


def _classify_failure(stderr: bytes) -> str | None:
    lower = stderr.lower()
    if b"does not support --signed push" in lower:
        return "push.gpgSign requires signed pushes, which the archive repository does not support"
    if any(
        token in lower
        for token in (
            b"failed to sign",
            b"gpg failed to sign",
            b"unable to sign",
            b"user.signingkey",
            b"defaultkeycommand",
            b"committer identity unknown",
        )
    ):
        return "Git could not sign the archive push non-interactively (check push.gpgSign and user.signingkey)"
    if b"hash algorithm" in lower or b"mismatched algorithms" in lower:
        return "archive repository object format is incompatible (SHA-1 is required)"
    return None


def _run(args, *, what, cwd=None, data=None, env=None, check=True):
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            env=env,
            input=data if data is not None else b"",
            capture_output=True,
            timeout=45,
            start_new_session=(os.name != "nt"),
        )
    except FileNotFoundError as exc:
        raise EscrowError(f"{args[0]} is required for escrow") from exc
    except subprocess.TimeoutExpired as exc:
        raise EscrowError(f"{what} timed out") from exc
    if check and proc.returncode:
        detail = _classify_failure(proc.stderr)
        if detail:
            raise EscrowError(f"{what} failed: {detail}")
        # External diagnostics may contain credentials or transcript fragments.
        raise EscrowError(f"{what} failed (exit {proc.returncode})")
    return proc if not check else proc.stdout


def _archive_git(directory, *args, data=None, what="archive Git operation", check=True):
    # Use a fresh SHA-1 object database, with no code objects, worktree filters, or hooks.
    # Ignore Git environment overrides that could redirect the database or index.
    env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
    for key in (
        "GIT_SSH_COMMAND",
        "GIT_SSH",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_ASKPASS",
        "GIT_SSL_CAINFO",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    env.update(GIT_ALLOW_PROTOCOL="file:ssh:https", GIT_TERMINAL_PROMPT="0")
    return _run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "init.defaultObjectFormat=sha1",
            *args,
        ],
        what=what,
        cwd=directory,
        data=data,
        env=env,
        check=check,
    )


def _effective_archive_push_urls(destination):
    probe = f"gsa-escrow-{os.urandom(8).hex()}"
    with tempfile.TemporaryDirectory(prefix="gsa-escrow-") as directory:
        _archive_git(directory, "init", "--bare", "--template=", "-q")
        _archive_git(directory, "remote", "add", probe, destination)
        effective = _archive_git(directory, "remote", "get-url", "--push", "--all", "--", probe)
        return [url for url in os.fsdecode(effective).splitlines() if url]


def _push_signing_flag(directory) -> str:
    bool_proc = _archive_git(directory, "config", "--type=bool", "--get", "push.gpgSign", check=False)
    if bool_proc.returncode == 1:
        return "--no-signed"
    if bool_proc.returncode == 0:
        return "--signed=true" if bool_proc.stdout.strip() == b"true" else "--no-signed"
    proc = _archive_git(directory, "config", "--get", "push.gpgSign", check=False)
    if proc.returncode != 0:
        raise EscrowError("could not read Git push.gpgSign configuration")
    setting = proc.stdout.decode("utf-8", errors="replace").strip().lower()
    if setting == "if-asked":
        return "--no-signed"
    raise EscrowError(f"invalid Git push.gpgSign setting: {setting!r}")


def preview_warnings(source, config_path, *, has_transcript: bool, push: bool) -> list[str]:
    warnings = []
    if not has_transcript:
        warnings.append("Escrow skipped because this signoff has no transcript.")
    elif not push:
        warnings.append("Escrow upload will be skipped (--no-push).")
    recipients = None
    try:
        _, recipients = config(config_path, source, writing=True)
    except (ValueError, OSError) as exc:
        warnings.append(f"Escrow configuration problem: {exc}. The attestation will record no escrow locator.")
    if not shutil.which("age"):
        warnings.append("Escrow unavailable: age is required on PATH to encrypt transcripts.")
    elif recipients:
        args = ["age", "--encrypt"]
        for recipient in recipients:
            args.extend(["--recipient", recipient])
        try:
            _run(args, what="recipient key check", data=b"")
        except ValueError as exc:
            warnings.append(f"Escrow recipient key problem: {exc}")
    return warnings


def store(source, config_path, snapshot, data):
    snapshot.verify(data)
    destination, recipients = config(config_path, source, writing=True)
    args = ["age", "--encrypt"]
    for recipient in recipients:
        args.extend(["--recipient", recipient])
    ciphertext = _run(args, what="age encryption", data=data)
    manifest = {
        "attestation_sha": snapshot.attestation,
        "reviewed_commit_sha": snapshot.reviewed,
        "transcript_digest": snapshot.digest,
        "transcript_bytes": snapshot.count,
        "encryption": "age",
        "recipients": ["sha256:" + hashlib.sha256(key.encode("ascii")).hexdigest() for key in recipients],
    }
    with tempfile.TemporaryDirectory(prefix="gsa-escrow-") as directory:
        _archive_git(directory, "init", "--bare", "--template=", "-q")
        # Git applies pushInsteadOf/insteadOf in the archive process; verify
        # every effective push endpoint without inheriting any named remote's pushurls.
        probe = f"gsa-escrow-{os.urandom(8).hex()}"
        _archive_git(directory, "remote", "add", probe, destination)
        effective = _archive_git(directory, "remote", "get-url", "--push", "--all", "--", probe)
        for push_url in os.fsdecode(effective).splitlines():
            if push_url and push_url != destination:
                _check_separate_destination(push_url, source)
        sign_flag = _push_signing_flag(directory)
        entries = []
        for name, payload in [("manifest.json", json.dumps(manifest).encode()), ("transcript.age", ciphertext)]:
            oid = _archive_git(directory, "hash-object", "-w", "--stdin", data=payload).decode("ascii").strip()
            entries.append(f"100644 blob {oid}\t{name}\n")
        tree = _archive_git(directory, "mktree", data="".join(entries).encode()).decode("ascii").strip()
        commit = _archive_git(
            directory,
            "-c",
            "user.name=GSA escrow",
            "-c",
            "user.email=escrow@localhost",
            "commit-tree",
            tree,
            "-m",
            "Encrypted GSA transcript",
        ).decode("ascii").strip()
        # Publish both blobs atomically, once. A concurrent/retried write cannot
        # replace an existing archive even if its randomly encrypted bytes differ.
        _archive_git(
            directory,
            "push",
            sign_flag,
            "--no-follow-tags",
            "--no-verify",
            f"--force-with-lease={snapshot.ref}:",
            "--",
            destination,
            f"{commit}:{snapshot.ref}",
            what="archive publication (check repository access or recover an existing archive)",
        )


def recover(source, config_path, snapshot, identity, output):
    destination, _ = config(config_path, source, writing=False)
    with tempfile.TemporaryDirectory(prefix="gsa-escrow-") as directory:
        _archive_git(directory, "init", "--bare", "--template=", "-q")
        _archive_git(
            directory, "fetch", "--no-tags", "--depth=1", "--", destination, snapshot.ref, what="archive fetch"
        )
        raw = _archive_git(directory, "cat-file", "blob", "FETCH_HEAD:manifest.json")
        try:
            manifest = json.loads(raw)
        except RecursionError as exc:
            raise EscrowError("invalid archive manifest") from exc
        expected = {
            "reviewed_commit_sha": snapshot.reviewed,
            "transcript_digest": snapshot.digest,
            "transcript_bytes": snapshot.count,
            "encryption": "age",
        }
        if not isinstance(manifest, dict) or not all(manifest.get(k) == v for k, v in expected.items()):
            raise EscrowError("archive manifest differs from the Git attestation")
        original = manifest.get("attestation_sha")
        if (
            not isinstance(original, str)
            or not SHA_RE.fullmatch(original)
            or (snapshot.attestation and original != snapshot.attestation)
        ):
            raise EscrowError("archive manifest names a different attestation")
        ciphertext = _archive_git(directory, "cat-file", "blob", "FETCH_HEAD:transcript.age")
    data = _run(["age", "--decrypt", "--identity", str(identity)], what="age decryption", data=ciphertext)
    snapshot.verify(data)
    if output:
        # Publish a complete, verified file with owner-only permissions. A hard
        # link is atomic and fails if the user already has a file at that path.
        with tempfile.NamedTemporaryFile(dir=Path(output).parent) as stream:
            stream.write(data)
            stream.flush()
            os.link(stream.name, output)


def resolve_snapshot(repo, verifier, target, writing):
    sha = repo.out("rev-parse", "--verify", "--end-of-options", f"{target}^{{commit}}")
    message = repo.out("log", "-1", "--format=%B", sha)
    if verifier.SUBJECT_RE.match(message):
        trailers = verifier.parse_trailers(message)
        problems, _, tree = verifier.commit_evidence(repo.path, sha, trailers)
        if problems or not tree or verifier.validate_single(trailers):
            raise EscrowError("target is a malformed attestation commit")
        # Attestations predating escrow can be archived by their original object ID.
        ref = REF_PREFIX + sha
    else:
        if writing:
            raise EscrowError("escrow-store requires the original attestation commit")
        # After squash/rebase an intact note can retain the locator. Never mix
        # fields from multiple signoffs or guess which of several archives is wanted.
        tree = repo.out("rev-parse", f"{sha}^{{tree}}")
        candidates = []
        for obj in (sha, tree):
            for note in verifier.note_payloads(repo.path, obj):
                for block in verifier.split_attestation_blocks(note):
                    fields = verifier.parse_trailers(block)
                    if verifier.validate_single(fields) or not fields.get("Signoff-Transcript-Escrow"):
                        continue
                    anchored = (
                        sha in fields["Signoff-Reviewed-Commit-SHA"] or tree in fields["Signoff-Reviewed-Tree-SHA"]
                    )
                    if anchored and fields not in candidates:
                        candidates.append(fields)
        if not candidates:
            parents, error = verifier.clean_merge_parents(repo.path, sha, tree)
            if error:
                raise EscrowError(error)
            if parents:
                # A merge has no transcript of its own, and parent order does
                # not say which side was reviewed (verify_signoff.clean_merge_parents).
                # Follow a parent only when exactly one is an attestation
                # commit; otherwise the caller names the attestation they mean.
                attested = [p for p in parents if verifier.SUBJECT_RE.match(repo.out("log", "-1", "--format=%B", p))]
                if len(attested) != 1:
                    raise EscrowError(
                        f"merge commit {sha[:7]} has {len(attested)} attestation-commit parents, not one; "
                        "select the original attestation commit"
                    )
                return replace(resolve_snapshot(repo, verifier, attested[0], writing=False), merge=sha)
        if len(candidates) != 1:
            raise EscrowError("expected one intact escrow note; select the original attestation commit")
        trailers = candidates[0]
        ref = None
        sha = None
    locators = trailers.get("Signoff-Transcript-Escrow", [])
    if locators:
        if len(locators) != 1 or not REF_RE.fullmatch(locators[0]):
            raise EscrowError("unsupported escrow locator")
        ref = locators[0]
    digest = trailers.get("Signoff-Transcript-Digest", [""])[0]
    size = trailers.get("Signoff-Transcript-Bytes", [""])[0]
    if not verifier.DIGEST_RE.fullmatch(digest) or not re.fullmatch(r"[0-9]+", size):
        raise EscrowError("attestation needs a plaintext SHA-256 and byte count")
    return Snapshot(ref, sha, trailers["Signoff-Reviewed-Commit-SHA"][0], digest, int(size))


def run_cli(repo, verifier, args):
    writing = args.command == "escrow-store"
    snapshot = resolve_snapshot(repo, verifier, args.target, writing)
    if writing:
        with open(args.transcript, "rb") as stream:
            if os.fstat(stream.fileno()).st_size < snapshot.count:
                raise EscrowError("transcript is shorter than the attested byte count")
            data = stream.read(snapshot.count)
        store(repo.path, args.escrow_config, snapshot, data)
    else:
        recover(repo.path, args.escrow_config, snapshot, args.identity, args.output)
    print(f"{'Archived' if writing else 'Recovered and verified'} {snapshot.count} bytes, {snapshot.digest}")
    if not writing:
        # Say whose transcript this is: a merge target is not what was reviewed.
        source = f"attestation {snapshot.attestation[:7]}, " if snapshot.attestation else ""
        print(f"Transcript of {source}reviewed commit {snapshot.reviewed[:7]}")
        if snapshot.merge:
            print(f"Reached through one parent of merge commit {snapshot.merge[:7]}; the other parent is not covered by it")
