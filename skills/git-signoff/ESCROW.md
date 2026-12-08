# Private Git transcript escrow (pilot)

Escrow preserves the full transcript snapshot that a signoff hashes. Anyone with
access to the archive and one matching private key can read the whole development
conversation, including earlier messages. The reviewer chooses the destination
and recipients explicitly at signoff.

## Set up a private archive

Use a dedicated private Git repository, with permissions and backups independent
of the code repository. The archive repository must use Git's default SHA-1
object format (`--object-format=sha1` when `init.defaultObjectFormat` is set to
`sha256`; SHA-256 archive repositories are rejected). The pilot refuses an
archive that is the code repository: one of its registered worktrees, its Git
directory, a code remote, or an address a push to the archive would be
rewritten to. Remote addresses are compared by host and path, without regard
to letter case, a trailing `.git`, doubled or dotted path segments, or a
trailing dot on the host. A port sets two addresses apart only when both use
the same protocol, since a server answers SSH and HTTPS on different ports. An
archive whose address differs from a code remote only in those ways is
refused, so give the archive a name of its own. Confirm access permissions on
the Git host. An existing SSH or HTTPS Git endpoint works, as does an absolute
path to a separately protected bare repository. For a local pilot:

```sh
(umask 077 && git init --bare --object-format=sha1 "$HOME/private-transcripts.git")
```

Install [age](https://github.com/FiloSottile/age) on each machine that archives
or recovers transcripts. Generate a reviewer identity with `age-keygen -o reviewer.key`.
A second person should generate and keep the team's recovery identity on their
own machine. Exchange the **public** recipients printed by `age-keygen`. Keep the
identity files and their backups under their owners' control.

Save an escrow configuration outside the reviewed checkout, for example
`~/.config/git-signoff/escrow.json`. Substitute the real repository address and
full public keys. This pilot supports native age X25519 recipients.

```json
{
  "repository": "ssh://git@git.example.org/lab/private-transcripts.git",
  "recipients": ["age1…reviewer…", "age1…team…"]
}
```

Losing all matching private keys loses the transcript. Rotating a key changes
access to future archives. Older archives remain readable with any original
recipient's private key, including backups. Destroying all such keys can render
those archives unreadable. It cannot erase copies someone already decrypted.
A reviewer sharing recovery with a team should test the team's key from a
separate checkout before relying on it.

## Archive at signoff

Add `--escrow-config ~/.config/git-signoff/escrow.json` to the usual
`attest.py commit` invocation. The helper passes the exact attested bytes to
age on standard input. After successful signoff it publishes the ciphertext and
a minimal manifest together to a new archive branch. Each attestation has its
own branch and a retry cannot overwrite it. The optional
`Signoff-Transcript-Escrow` trailer identifies the branch within the team's
archive. The repository address and recipients stay out of the code repository.

A successful upload prints `escrow: archived`. A failed upload prints a warning
and the attestation SHA. The locator identifies the intended destination even
when publication fails. A configuration that cannot be read or is refused (a
mistyped path, an unusable recipient key, an archive that is the code
repository) is treated as no configuration: the signoff succeeds with a
warning and records no locator. Once the configuration is fixed, `escrow-store`
with that attestation commit archives the transcript under the attestation's
own id. Recovery of such an archive starts from the attestation commit; a
note alone does not lead to it. The JSON result records `escrow_stored`. Dry
runs stay
offline and publish nothing while warning about missing or invalid
configuration, unusable recipient keys, missing `age`, `--no-push`, or an
unavailable transcript. `--no-push` defers upload, and a signoff without
transcript bytes skips escrow. Opportunistic `push.gpgSign=if-asked` pushes
unsigned; an explicit `push.gpgSign=true` requirement is preserved when the
archive remote and non-interactive signing key support signed pushes, and
reported clearly when unsupported. Ordinary signoff and CI require only their
existing tools.

## Recover and retry

From a checkout containing the attestation, run the following with the path to
the vendored helper for your harness. A reader's configuration needs only the
`repository` field. Git credentials grant access to ciphertext. The age identity
grants access to plaintext.

```sh
python3 .claude/skills/git-signoff/attest.py escrow-recover HEAD \
  --escrow-config ~/.config/git-signoff/escrow.json --identity /private/team.key
```

Recovery decrypts locally, checks the exact length and SHA-256 against Git,
and prints the verified count and digest, then the attestation and reviewed
commit the transcript belongs to. Add `--output /private/transcript.jsonl`
to export the verified bytes to a new owner-only file. Recovery also accepts
a commit or tree-matching commit with one intact, locally available escrow
note. For a clean two-parent merge without a matching escrow note, recovery
checks the merge tree and follows a parent only when exactly one parent is an
attestation commit; the output then says the transcript covers that parent and
not the other. A merge does not record which side was reviewed, so recovery
never picks one by position. Only attestation commits are weighed: a parent
whose sign-off exists as a note alone is not followed, and where the other
parent is an attestation commit the transcript recovered is that one's, as the
output says. Name the commit you mean in that case. After a fresh clone, fetch the notes into the verifier's mirror with
`git fetch origin +refs/notes/signoff:refs/notes/signoff-verify` if using this
path. For ambiguous or merged notes, or a merge with no or two attestation
parents, use the original attestation commit.

If publication was interrupted, try recovery first. If the archive is missing,
keep the local transcript and retry from the **original attestation commit**:

```sh
python3 .claude/skills/git-signoff/attest.py escrow-store ATTESTATION_SHA \
  --escrow-config ~/.config/git-signoff/escrow.json --transcript /private/session.jsonl
```

The retry reads only the attested prefix and checks its length and digest
before encryption. Later appends are safe. A changed or truncated prefix fails.
This command also archives older digest-bearing attestations, using the original
commit SHA to locate them on recovery. A signoff with neither a surviving
snapshot nor a successful archive has no recoverable transcript.

Each archive branch holds one commit containing `transcript.age` and
`manifest.json`. The manifest records the original attestation and reviewed
commit IDs, plaintext digest and byte count, encryption format, and SHA-256
fingerprints of recipient public-key strings. The private Git host can see
that metadata. Repository administrators control retention, backup and branch
protection. This pilot implements the user-owned Git target in the
[escrow draft](specs/gsa-escrow.md).
