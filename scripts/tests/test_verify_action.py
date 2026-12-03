"""Contract tests for verify/action.yml (verify-v1.6): head mode on every event,
and evidence eligibility resolved from the API — the merged, same-repository
pull request whose merge commit is the target — never from a ref-name pattern
(docs/attest-any-target.md §2.13, §3.3). The eligibility step runs for real
(action_harness.py): its shell against a bare origin carrying refs/pull/N/head
and a stand-in gh serving fixture pages."""

import os
import re
import subprocess

import pytest
from _attest_loader import verify_signoff
from action_harness import Fixture, pull_request, step_script
from helpers import commit_file, git, init_repo

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
REPO = "org/project"
STEP = "Resolve eligible pull-request heads"
BASE_STEP = "Resolve trusted base"
BEFORE = "1" * 40  # github.event.before on a push to an existing branch


def _action():
    with open(os.path.join(ROOT, "verify", "action.yml"), encoding="utf-8") as f:
        return f.read()


def push_env(**extra):
    return {"MODE": "head", "SCAN_INPUT": "auto", "GITHUB_EVENT_NAME": "push", "TARGET": "HEAD", **extra}


def unrelated(count, start=1000):
    """A full page of merged same-repository pull requests whose merge commits are other commits."""
    return [pull_request(start + i, True, f"{i:040x}", REPO) for i in range(count)]


def test_auto_mode_is_head_on_every_event():
    text = _action()
    assert re.search(r'if \[ "\$MODE" = auto \]; then\s+MODE=head', text), "auto must resolve to head unconditionally"
    assert "MODE=history" not in text, "history mode is explicit, never an event default"


def test_lookup_is_the_paginated_branch_pull_request_list():
    text = _action()
    assert "scan-refs:" in text and "default: 'auto'" in text
    assert 'gh api --paginate --method GET "repos/$GITHUB_REPOSITORY/pulls"' in text
    assert '-f "base=$GITHUB_REF_NAME"' in text, "the branch name is a field gh encodes, never spliced into the URL"
    assert "pulls?" not in text
    assert "gh pr list" not in text, "gh pr list orders by creation date, has no sort option, and stops at --limit"
    assert "refs/pull/*/head" not in text, "no wildcard fetch of every pull request"
    assert "--scan-refs $SCAN" in text
    assert "GH_TOKEN: ${{ github.token }}" in text


def test_eligible_pull_request_on_page_two_is_found_and_fetched(tmp_path):
    """The reviewer's reproduction: a hundred more recently updated pull
    requests ahead of the eligible one (a delayed or re-run workflow). One
    page would miss it and fail a valid squash or rebase merge."""
    fx = Fixture(tmp_path, pr_numbers=(7,))
    fx.serve(unrelated(100), [pull_request(7, True, fx.target_sha, REPO)])
    stdout, outputs = fx.run(step_script("verify/action.yml", STEP), push_env())
    assert outputs["scan"].split() == ["refs/remotes/pull/7/head"]
    assert fx.fetched_pull_refs() == ["refs/remotes/pull/7/head"]
    assert git(fx.repo, "rev-parse", "refs/remotes/pull/7/head").stdout.strip() == fx.pr_heads[7]
    assert "eligible: pull request #7" in stdout
    (call,) = fx.gh_calls()
    assert call["url"] == "repos/org/project/pulls" and call["method"] == "GET" and call["paginate"] == "1"
    assert call["fields"] == {"state": "closed", "base": "main", "sort": "updated", "direction": "desc", "per_page": "100"}


def test_ineligible_entries_on_later_pages_are_excluded(tmp_path):
    fx = Fixture(tmp_path, pr_numbers=(7, 9, 10, 11))
    fx.serve(
        unrelated(100),
        [
            pull_request(9, False, fx.target_sha, REPO),  # closed unmerged: GitHub still fills merge_commit_sha
            pull_request(10, True, fx.target_sha, "someone/fork"),  # fork: never trusted
            pull_request(11, True, fx.target_sha, None),  # fork whose repository was deleted
        ],
        [pull_request(7, True, fx.target_sha, REPO)],
    )
    _, outputs = fx.run(step_script("verify/action.yml", STEP), push_env())
    assert outputs["scan"].split() == ["refs/remotes/pull/7/head"]
    assert fx.fetched_pull_refs() == ["refs/remotes/pull/7/head"]


def test_no_eligible_pull_request_scans_nothing(tmp_path):
    fx = Fixture(tmp_path, pr_numbers=(7,))
    fx.serve(unrelated(3), [pull_request(7, True, "d" * 40, REPO)])
    stdout, outputs = fx.run(step_script("verify/action.yml", STEP), push_env())
    assert outputs["scan"].strip() == ""
    assert fx.fetched_pull_refs() == []
    assert "nothing scanned" in stdout


def test_branch_name_with_url_characters_reaches_gh_verbatim_as_a_field(tmp_path):
    """`release/1+hotfix#2&x` is a legal ref name. Spliced into a URL it read as
    `release/1 hotfix` with the rest lost (external review of 2ee9b73); as a
    field, gh URL-encodes it and the eligible pull request is found."""
    fx = Fixture(tmp_path, pr_numbers=(7,))
    fx.serve([pull_request(7, True, fx.target_sha, REPO)])
    _, outputs = fx.run(step_script("verify/action.yml", STEP), push_env(GITHUB_REF_NAME="release/1+hotfix#2&x"))
    (call,) = fx.gh_calls()
    assert call["fields"]["base"] == "release/1+hotfix#2&x"
    assert "?" not in call["url"] and "#" not in call["url"]
    assert outputs["scan"].split() == ["refs/remotes/pull/7/head"]


def test_failed_lookup_is_told_apart_from_an_empty_one(tmp_path):
    """A 403 (token without pull-requests: read) used to be swallowed and
    reported as 'no merged pull request has this SHA' — sending the adopter
    to look for a missing pull request instead of at the token. The error is
    kept and the log says the lookup failed."""
    fx = Fixture(tmp_path, pr_numbers=(7,))
    fx.serve([pull_request(7, True, fx.target_sha, REPO)])
    stdout, outputs = fx.run(step_script("verify/action.yml", STEP), push_env(), fail_after=0)
    assert outputs["scan"].strip() == ""
    assert "::warning::pull-request lookup failed or stopped early: gh: HTTP 403" in stdout
    assert "the pull-request lookup failed before it found one; nothing scanned" in stdout
    assert "no merged same-repository pull request has" not in stdout


def test_partial_lookup_keeps_what_it_got_and_still_warns(tmp_path):
    """Rate limit hit on page two: the eligible pull request on page one is
    scanned (partial results only add candidates), and the run still carries
    the warning so a later red badge is not blamed on a missing pull request."""
    fx = Fixture(tmp_path, pr_numbers=(7,))
    fx.serve([pull_request(7, True, fx.target_sha, REPO)], unrelated(100))
    stdout, outputs = fx.run(step_script("verify/action.yml", STEP), push_env(), fail_after=1)
    assert outputs["scan"].split() == ["refs/remotes/pull/7/head"]
    assert "::warning::pull-request lookup failed or stopped early" in stdout
    assert "eligible: pull request #7" in stdout


def test_unfetchable_eligible_head_is_reported_not_silently_skipped(tmp_path):
    fx = Fixture(tmp_path, pr_numbers=(7,))  # origin has refs/pull/7/head only
    fx.serve([pull_request(8, True, fx.target_sha, REPO), pull_request(7, True, fx.target_sha, REPO)])
    stdout, outputs = fx.run(step_script("verify/action.yml", STEP), push_env())
    assert outputs["scan"].split() == ["refs/remotes/pull/7/head"]
    assert "::warning::could not fetch refs/pull/8/head" in stdout


def test_auto_scan_happens_only_on_push_events(tmp_path):
    fx = Fixture(tmp_path, pr_numbers=(7,))
    fx.serve([pull_request(7, True, fx.target_sha, REPO)])
    _, outputs = fx.run(step_script("verify/action.yml", STEP), push_env(GITHUB_EVENT_NAME="pull_request"))
    assert outputs["scan"].strip() == ""
    assert fx.gh_calls() == []
    assert fx.fetched_pull_refs() == []


def test_explicit_scan_refs_pass_through_and_none_disables(tmp_path):
    fx = Fixture(tmp_path, pr_numbers=(7,))
    fx.serve([pull_request(7, True, fx.target_sha, REPO)])
    script = step_script("verify/action.yml", STEP)
    _, outputs = fx.run(script, push_env(SCAN_INPUT="refs/remotes/pull/7/head refs/heads/topic"))
    assert outputs["scan"] == "refs/remotes/pull/7/head refs/heads/topic"
    _, outputs = fx.run(script, push_env(SCAN_INPUT="none"))
    assert outputs["scan"].strip() == ""
    assert fx.gh_calls() == [], "an explicit value never consults the API"


def test_degrades_without_gh():
    text = _action()
    assert "command -v gh" in text and "no pull-request heads scanned" in text


# --- Trusted base (verify-v1.8): what a merge may bring in unattested ---


def resolve_base(tmp_path, origin=f"https://github.com/{REPO}", cwd=None, files=(), **env):
    """Run the base step as the runner does, in a checkout whose origin is
    `origin`. The defaults are a push to the default branch. Returns (base, log)."""
    if cwd is None:
        cwd = tmp_path / "checkout"
        subprocess.run(["git", "init", "-q", str(cwd)], check=True)
        if origin:
            git(cwd, "remote", "add", "origin", origin)
        for name in files:
            (cwd / name).write_text("", encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    full_env = {
        "PATH": os.environ["PATH"],
        "GITHUB_OUTPUT": str(output),
        "GITHUB_REPOSITORY": REPO,
        "MODE": "head",
        "BASE_INPUT": "auto",
        "TRUSTED_BRANCHES": "",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF_TYPE": "branch",
        "GITHUB_REF_NAME": "main",
        "GITHUB_REF_PROTECTED": "false",
        "GITHUB_BASE_REF": "",
        "DEFAULT_BRANCH": "main",
        "PUSH_BEFORE": BEFORE,
        "MERGE_GROUP_BASE": "",
        **env,
    }
    script = step_script("verify/action.yml", BASE_STEP)
    proc = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script], cwd=cwd, env=full_env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines() if "=" in line)
    return outputs["base"], proc.stdout


PULL_REQUEST = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_REF_NAME": "7/merge"}


@pytest.mark.parametrize(
    "env, expected",
    [
        # pull request into the default branch: that branch, as the runner fetched it
        ({**PULL_REQUEST, "GITHUB_BASE_REF": "main"}, "refs/remotes/origin/main"),
        # pull request into a branch the workflow calls trusted
        ({**PULL_REQUEST, "GITHUB_BASE_REF": "develop", "TRUSTED_BRANCHES": "develop"}, "refs/remotes/origin/develop"),
        (
            {**PULL_REQUEST, "GITHUB_BASE_REF": "release/1+hotfix", "TRUSTED_BRANCHES": "develop\nrelease/*"},
            "refs/remotes/origin/release/1+hotfix",
        ),
        # pull request into any other branch: that branch is work in progress, so the default branch stands in
        ({**PULL_REQUEST, "GITHUB_BASE_REF": "someones-feature"}, "refs/remotes/origin/main"),
        ({**PULL_REQUEST, "GITHUB_BASE_REF": "develop", "TRUSTED_BRANCHES": "release/*"}, "refs/remotes/origin/main"),
        # merge queue: the commit the group was built on
        ({"GITHUB_EVENT_NAME": "merge_group", "MERGE_GROUP_BASE": "2" * 40, "GITHUB_REF_NAME": "gh-readonly-queue/main/pr-7"}, "2" * 40),
        # push to the default branch, or to a branch the workflow calls trusted: what was there before the push
        ({}, BEFORE),
        ({"GITHUB_REF_NAME": "develop", "TRUSTED_BRANCHES": "develop"}, BEFORE),
        ({"GITHUB_REF_NAME": "release/1", "TRUSTED_BRANCHES": "develop release/*"}, BEFORE),
        # a branch that did not exist before the push has no earlier tip (all zeros, whatever the hash length)
        ({"PUSH_BEFORE": "0" * 40}, ""),
        ({"PUSH_BEFORE": "0" * 64}, ""),
        ({"PUSH_BEFORE": ""}, ""),
        # push to any other branch: its previous tip is work in progress
        ({"GITHUB_REF_NAME": "feature"}, "refs/remotes/origin/main"),
        ({"GITHUB_REF_NAME": "feature", "DEFAULT_BRANCH": "trunk"}, "refs/remotes/origin/trunk"),
        ({"GITHUB_REF_NAME": "maintenance", "TRUSTED_BRANCHES": "main"}, "refs/remotes/origin/main"),
        # ...and GitHub calling it protected changes nothing: any rule at all sets that flag
        ({"GITHUB_REF_NAME": "feature", "GITHUB_REF_PROTECTED": "true"}, "refs/remotes/origin/main"),
        # a tag, and events that say nothing about what was there before
        ({"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v1"}, ""),
        ({"GITHUB_EVENT_NAME": "workflow_dispatch"}, ""),
        ({"GITHUB_EVENT_NAME": "schedule"}, ""),
        ({"GITHUB_EVENT_NAME": "pull_request_target", "GITHUB_BASE_REF": "main"}, ""),
        # explicit input
        ({"BASE_INPUT": "none"}, ""),
        ({"BASE_INPUT": "HEAD^1", "GITHUB_EVENT_NAME": "schedule"}, "HEAD^1"),
        ({**PULL_REQUEST, "BASE_INPUT": "refs/remotes/origin/develop", "GITHUB_BASE_REF": "main"}, "refs/remotes/origin/develop"),
        # history mode has no use for a base
        ({"MODE": "history"}, ""),
    ],
)
def test_trusted_base_for_each_event(tmp_path, env, expected):
    base, _ = resolve_base(tmp_path, **env)
    assert base == expected


def test_trusted_branch_patterns_match_names_and_never_expand_into_files(tmp_path):
    """`f*` is a pattern for branch names. Unquoted in a shell it would become
    the names of matching files in the checkout, and stop matching branches."""
    base, _ = resolve_base(tmp_path, files=("foo",), GITHUB_REF_NAME="feature", TRUSTED_BRANCHES="f*")
    assert base == BEFORE


@pytest.mark.parametrize(
    "origin, is_this_repository",
    [
        (f"https://github.com/{REPO}", True),
        (f"https://github.com/{REPO}.git", True),
        (f"https://github.com/{REPO}/", True),
        (f"https://GitHub.com/{REPO.upper()}", True),
        (f"git@github.com:{REPO}.git", True),
        (f"https://ghes.example.com/{REPO}", True),
        ("https://github.com/someone-else/project", False),  # the pull request's fork
        (f"https://github.com/x{REPO}", False),  # an owner whose name merely ends the same way
        (f"https://github.com/{REPO}-fork", False),
        (None, False),  # no origin at all
    ],
)
def test_a_branch_name_is_trusted_only_in_a_checkout_of_this_repository(tmp_path, origin, is_this_repository):
    """refs/remotes/origin/main is the fork's main when a workflow checks out
    the pull request's fork: a branch its author controls."""
    base, log = resolve_base(tmp_path, origin=origin, **PULL_REQUEST, GITHUB_BASE_REF="main")
    if is_this_repository:
        assert base == "refs/remotes/origin/main"
    else:
        assert base == ""
        assert f"trusted base: none (none: origin is not {REPO}, so its branches are not this repository's)" in log
    # A commit ID from the event needs no origin.
    base, _ = resolve_base(tmp_path, cwd=tmp_path / "checkout")
    assert base == BEFORE


def test_base_step_logs_what_it_chose_and_why(tmp_path):
    _, log = resolve_base(tmp_path, GITHUB_REF_NAME="feature")
    assert "trusted base: refs/remotes/origin/main (the default branch; feature is not a trusted branch)" in log
    _, log = resolve_base(tmp_path, cwd=tmp_path / "checkout", **PULL_REQUEST, GITHUB_BASE_REF="stack/1")
    assert (
        "trusted base: refs/remotes/origin/main "
        "(the default branch; the pull request's target stack/1 is not a trusted branch)"
    ) in log
    _, log = resolve_base(tmp_path, cwd=tmp_path / "checkout", GITHUB_EVENT_NAME="schedule")
    assert "trusted base: none (none: both parents of a merge must be attested)" in log
    _, log = resolve_base(tmp_path, cwd=tmp_path / "checkout")
    assert f"trusted base: {BEFORE} (the tip of main before this push)" in log


def test_base_reaches_the_verifier_through_env_never_spliced_into_the_script():
    text = _action()
    assert "BASE: ${{ steps.base.outputs.base }}" in text
    assert '${BASE:+--base "$BASE"}' in text
    step = step_script("verify/action.yml", BASE_STEP)
    assert "${{" not in step, "event values reach the shell as environment variables, not as script text"


def _checkout_with_an_updated_branch(tmp_path, attested):
    """A runner's checkout (a clone of origin) of a repository where `feature`
    took GitHub's "Update branch" merge. Returns (checkout, feature tip, head)."""
    builder = init_repo(tmp_path / "builder")
    commit_file(builder, "a.txt", "hello", "initial commit")
    origin = tmp_path / "remotes" / f"{REPO}.git"
    origin.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    git(builder, "remote", "add", "origin", str(origin))
    git(builder, "checkout", "-q", "-b", "feature")
    tip = commit_file(builder, "feature.txt", "work", "work on feature")
    if attested:
        tree = git(builder, "rev-parse", "HEAD^{tree}").stdout.strip()
        message = (
            f"[SIGNOFF {tip[:7]}]: human comprehension and risk attestation\n\n"
            "Signoff-Spec-Version: 1.0\nSignoff-Status: VERIFIED_BY_HUMAN\n"
            f"Signoff-Reviewed-Commit-SHA: {tip}\nSignoff-Reviewed-Tree-SHA: {tree}\n"
            "Signoff-Transcript-Digest: sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n"
            "Signoff-Verified-By: tester@example.com\n"
        )
        git(builder, "commit", "-q", "--allow-empty", "-m", message)
        tip = git(builder, "rev-parse", "HEAD").stdout.strip()
    git(builder, "checkout", "-q", "main")
    commit_file(builder, "main.txt", "moved", "main advances")
    git(builder, "checkout", "-q", "feature")
    git(builder, "merge", "-q", "--no-ff", "-m", "Merge branch 'main' into feature", "main")
    head = git(builder, "rev-parse", "HEAD").stdout.strip()
    git(builder, "push", "-q", "origin", "main", "feature")
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    return work, tip, head


def test_pull_request_base_fails_an_unreviewed_branch_updated_from_main(tmp_path, capsys):
    """The step and the verifier together, on the checkout a runner has. The
    pull request's head is the "Update branch" merge on a branch nobody
    attested: the shape every pin from verify-v1.2 to verify-v1.7 passed."""
    work, unreviewed, head = _checkout_with_an_updated_branch(tmp_path, attested=False)
    base, _ = resolve_base(tmp_path, cwd=work, **PULL_REQUEST, GITHUB_BASE_REF="main")
    assert base == "refs/remotes/origin/main"
    assert verify_signoff.main(["--repo", str(work), "--target", head, "--base", base]) == 1
    out = capsys.readouterr().out
    assert f"parent {unreviewed[:7]} is neither attested nor part of base refs/remotes/origin/main" in out


def test_pull_request_base_passes_an_attested_branch_updated_from_main(tmp_path, capsys):
    """Signing off and then updating the branch needs no second interview."""
    work, attestation, head = _checkout_with_an_updated_branch(tmp_path, attested=True)
    base, _ = resolve_base(tmp_path, cwd=work, **PULL_REQUEST, GITHUB_BASE_REF="main")
    assert verify_signoff.main(["--repo", str(work), "--target", head, "--base", base]) == 0
    out = capsys.readouterr().out
    assert f"is a clean merge of {attestation[:7]} (attested) and" in out
    assert "(in base refs/remotes/origin/main)" in out
