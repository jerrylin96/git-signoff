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
        "MERGE_GROUP_BASE_REF": "",
        "PR_HEAD_SHA": "",
        "GITHUB_SHA": "",
        "TARGET": "HEAD",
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
MERGE_GROUP = {
    "GITHUB_EVENT_NAME": "merge_group",
    "GITHUB_REF_NAME": "gh-readonly-queue/main/pr-7-abc",
    "MERGE_GROUP_BASE_REF": "refs/heads/main",
    "MERGE_GROUP_BASE": "2" * 40,
}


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
        # merge queue: the branch the group is queued for, when that branch is trusted
        (MERGE_GROUP, "refs/remotes/origin/main"),
        (
            {**MERGE_GROUP, "MERGE_GROUP_BASE_REF": "refs/heads/release/1", "TRUSTED_BRANCHES": "release/*"},
            "refs/remotes/origin/release/1",
        ),
        ({**MERGE_GROUP, "MERGE_GROUP_BASE_REF": "refs/heads/develop"}, "refs/remotes/origin/main"),
        ({**MERGE_GROUP, "MERGE_GROUP_BASE_REF": ""}, "refs/remotes/origin/main"),
        # push to the default branch, or to a branch the workflow calls trusted: what was there before the push
        ({}, BEFORE),
        ({"GITHUB_REF_NAME": "develop", "TRUSTED_BRANCHES": "develop"}, BEFORE),
        ({"GITHUB_REF_NAME": "release/1", "TRUSTED_BRANCHES": "develop release/*"}, BEFORE),
        # a trusted branch that did not exist before the push has no earlier tip
        # (all zeros, whatever the hash length): what it holds beyond the default branch is new
        ({"GITHUB_REF_NAME": "release/2", "TRUSTED_BRANCHES": "release/*", "PUSH_BEFORE": "0" * 40}, "refs/remotes/origin/main"),
        ({"GITHUB_REF_NAME": "release/2", "TRUSTED_BRANCHES": "release/*", "PUSH_BEFORE": "0" * 64}, "refs/remotes/origin/main"),
        ({"GITHUB_REF_NAME": "release/2", "TRUSTED_BRANCHES": "release/*", "PUSH_BEFORE": ""}, "refs/remotes/origin/main"),
        # push to any other branch: its previous tip is work in progress
        ({"GITHUB_REF_NAME": "feature"}, "refs/remotes/origin/main"),
        ({"GITHUB_REF_NAME": "feature", "DEFAULT_BRANCH": "trunk"}, "refs/remotes/origin/trunk"),
        ({"GITHUB_REF_NAME": "maintenance", "TRUSTED_BRANCHES": "main"}, "refs/remotes/origin/main"),
        # ...and GitHub calling it protected changes nothing: any rule at all sets that flag
        ({"GITHUB_REF_NAME": "feature", "GITHUB_REF_PROTECTED": "true"}, "refs/remotes/origin/main"),
        # a tag, and a manual run on a ref that is not a trusted branch: as a push to another branch
        ({"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v1"}, "refs/remotes/origin/main"),
        ({"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "main"}, "refs/remotes/origin/main"),  # a tag named like the branch
        ({"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF_NAME": "feature"}, "refs/remotes/origin/main"),
        ({"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v1"}, "refs/remotes/origin/main"),
        # events that say nothing about what a trusted branch held before
        ({"GITHUB_EVENT_NAME": "workflow_dispatch"}, ""),
        ({"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF_NAME": "develop", "TRUSTED_BRANCHES": "develop"}, ""),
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
        assert f"trusted base: none (origin is not {REPO}, so its branches are not this repository's)" in log
    # A commit ID from the event needs no origin.
    base, _ = resolve_base(tmp_path, cwd=tmp_path / "checkout")
    assert base == BEFORE


@pytest.mark.parametrize(
    "configure, is_this_repository",
    [
        # url.<base>.insteadOf rewrites the configured text before git uses it
        (["remote.origin.url", f"https://github.com/{REPO}",
          "url.https://github.com/someone-else/.insteadOf", "https://github.com/org/"], False),
        (["remote.origin.url", "upstream:project", "url.https://github.com/org/.insteadOf", "upstream:"], True),
        # of several url values git fetches from the first
        (["remote.origin.url", "https://github.com/someone-else/project", "remote.origin.url", f"https://github.com/{REPO}"], False),
        (["remote.origin.url", f"https://github.com/{REPO}", "remote.origin.url", "https://github.com/someone-else/project"], True),
    ],
)
def test_the_origin_that_counts_is_the_one_git_fetches_from(tmp_path, configure, is_this_repository):
    """The configured url is text. What decides whose branches refs/remotes/origin
    holds is where git fetched them from."""
    cwd = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(cwd)], check=True)
    for key, value in zip(configure[::2], configure[1::2], strict=True):
        git(cwd, "config", "--add", key, value)
    base, log = resolve_base(tmp_path, cwd=cwd, **PULL_REQUEST, GITHUB_BASE_REF="main")
    if is_this_repository:
        assert base == "refs/remotes/origin/main"
    else:
        assert base == ""
        assert f"trusted base: none (origin is not {REPO}, so its branches are not this repository's)" in log


def test_base_step_logs_what_it_chose_and_why(tmp_path):
    _, log = resolve_base(tmp_path, GITHUB_REF_NAME="feature")
    assert "trusted base: refs/remotes/origin/main (the default branch; feature is not a trusted branch)" in log
    _, log = resolve_base(tmp_path, cwd=tmp_path / "checkout", **PULL_REQUEST, GITHUB_BASE_REF="stack/1")
    assert (
        "trusted base: refs/remotes/origin/main "
        "(the default branch; the pull request's target stack/1 is not a trusted branch)"
    ) in log
    _, log = resolve_base(tmp_path, cwd=tmp_path / "checkout", GITHUB_EVENT_NAME="schedule")
    assert "trusted base: none (both parents of a merge must be attested)" in log
    _, log = resolve_base(tmp_path, cwd=tmp_path / "checkout")
    assert f"trusted base: {BEFORE} (the tip of main before this push)" in log
    _, log = resolve_base(tmp_path, cwd=tmp_path / "checkout", GITHUB_REF_TYPE="tag", GITHUB_REF_NAME="v1")
    assert "trusted base: refs/remotes/origin/main (the default branch; v1 is a tag)" in log
    _, log = resolve_base(
        tmp_path, cwd=tmp_path / "checkout", GITHUB_REF_NAME="release/2", TRUSTED_BRANCHES="release/*", PUSH_BEFORE="0" * 40
    )
    assert "trusted base: refs/remotes/origin/main (the default branch; release/2 did not exist before this push)" in log
    _, log = resolve_base(tmp_path, cwd=tmp_path / "checkout", **MERGE_GROUP)
    assert "trusted base: refs/remotes/origin/main (main, which the merge group is queued for)" in log
    assert "shallow" not in log


def test_base_reaches_the_verifier_through_env_never_spliced_into_the_script():
    text = _action()
    assert "BASE: ${{ steps.base.outputs.base }}" in text
    assert '${BASE:+--base "$BASE"}' in text
    step = step_script("verify/action.yml", BASE_STEP)
    assert "${{" not in step, "event values reach the shell as environment variables, not as script text"


def test_base_step_reads_the_event_through_these_expressions():
    """The step sees the event only through its env block, and a misspelled
    expression is an empty string there, not an error: the step would quietly
    choose another base. None of this runs on GitHub from here, so the names
    are pinned to the fields of the webhook payloads."""
    text = _action()
    start = text.index(f"    - name: {BASE_STEP}\n")
    block = text[start : text.index("      run: |", start)]
    env = dict(line.strip().split(": ", 1) for line in block.splitlines() if "${{" in line)
    assert env == {
        "BASE_INPUT": "${{ inputs.base }}",
        "TRUSTED_BRANCHES": "${{ inputs.trusted-branches }}",
        "MODE": "${{ steps.resolve.outputs.mode }}",
        "TARGET": "${{ steps.resolve.outputs.target }}",
        "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
        "PUSH_BEFORE": "${{ github.event.before }}",
        "PR_HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
        "MERGE_GROUP_BASE": "${{ github.event.merge_group.base_sha }}",
        "MERGE_GROUP_BASE_REF": "${{ github.event.merge_group.base_ref }}",
    }


def _signoff(repo, reviewed):
    tree = git(repo, "rev-parse", f"{reviewed}^{{tree}}").stdout.strip()
    return (
        f"[SIGNOFF {reviewed[:7]}]: human comprehension and risk attestation\n\n"
        "Signoff-Spec-Version: 1.0\nSignoff-Status: VERIFIED_BY_HUMAN\n"
        f"Signoff-Reviewed-Commit-SHA: {reviewed}\nSignoff-Reviewed-Tree-SHA: {tree}\n"
        "Signoff-Transcript-Digest: sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n"
        "Signoff-Verified-By: tester@example.com\n"
    )


def _origin_and_builder(tmp_path):
    """A bare origin at .../org/project.git and a repository that pushes to it."""
    builder = init_repo(tmp_path / "builder")
    commit_file(builder, "a.txt", "hello", "initial commit")
    origin = tmp_path / "remotes" / f"{REPO}.git"
    origin.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(builder, "remote", "add", "origin", str(origin))
    git(builder, "push", "-q", "origin", "main")
    return origin, builder


def _pull_request_head(builder, name, attested):
    """Branch `name` cut from main with one commit, attested or not. Returns its tip."""
    git(builder, "checkout", "-q", "-b", name, "main")
    tip = commit_file(builder, f"{name}.txt", "work", f"work on {name}")
    if attested:
        git(builder, "commit", "-q", "--allow-empty", "-m", _signoff(builder, tip))
        tip = git(builder, "rev-parse", "HEAD").stdout.strip()
    git(builder, "checkout", "-q", "main")
    return tip


def _checkout_with_an_updated_branch(tmp_path, attested):
    """A runner's checkout (a clone of origin) of a repository where another
    pull request, attested, merged into main and `feature` then took GitHub's
    "Update branch" merge. Returns (checkout, feature tip, head)."""
    origin, builder = _origin_and_builder(tmp_path)
    tip = _pull_request_head(builder, "feature", attested)
    _pull_request_head(builder, "other", attested=True)
    git(builder, "merge", "-q", "--no-ff", "-m", "Merge pull request #1", "other")
    main_tip = git(builder, "rev-parse", "HEAD").stdout.strip()
    git(builder, "checkout", "-q", "feature")
    git(builder, "merge", "-q", "--no-ff", "-m", "Merge branch 'main' into feature", "main")
    head = git(builder, "rev-parse", "HEAD").stdout.strip()
    assert git(builder, "log", "-1", "--format=%P").stdout.split() == [tip, main_tip]
    git(builder, "push", "-q", "origin", "main", "feature")
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    return work, tip, head


def test_pull_request_base_fails_an_unreviewed_branch_updated_from_main(tmp_path, capsys):
    """The step and the verifier together, on the checkout a runner has. The
    pull request's head is the "Update branch" merge on a branch nobody
    attested, and main's tip, its second parent, is the merge of an attested
    pull request: the shape every pin from verify-v1.2 to verify-v1.7 passed,
    because they judged the second parent alone."""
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


def test_pull_request_base_is_the_target_as_github_merged_it(tmp_path, capsys):
    """GITHUB_SHA on a pull_request event is GitHub's test merge of the target
    branch and the head. Its first parent is the target branch as that event
    saw it, by commit ID: it needs no origin, and a run started again after
    the pull request merged still sees the tip from before the merge, where
    the branch as fetched by then contains the head and can vouch for nothing."""
    origin, builder = _origin_and_builder(tmp_path)
    attestation = _pull_request_head(builder, "feature", attested=True)
    target_tip = commit_file(builder, "main.txt", "moved", "main advances")
    git(builder, "checkout", "-q", "feature")
    git(builder, "merge", "-q", "--no-ff", "-m", "Merge branch 'main' into feature", "main")  # "Update branch"
    head = git(builder, "rev-parse", "HEAD").stdout.strip()
    git(builder, "checkout", "-q", "--detach", "main")
    git(builder, "merge", "-q", "--no-ff", "-m", "Merge feature into main", head)  # GitHub's test merge
    test_merge = git(builder, "rev-parse", "HEAD").stdout.strip()
    git(builder, "push", "-q", "origin", "main", "feature", f"{test_merge}:refs/pull/7/merge")
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    git(work, "fetch", "-q", "origin", "+refs/pull/7/merge:refs/remotes/pull/7/merge")
    event = {**PULL_REQUEST, "GITHUB_BASE_REF": "main", "GITHUB_SHA": test_merge, "PR_HEAD_SHA": head}

    base, log = resolve_base(tmp_path, cwd=work, **event)
    assert base == target_tip
    assert f"trusted base: {target_tip} (main as GitHub merged the pull request for this event)" in log
    assert verify_signoff.main(["--repo", str(work), "--target", head, "--base", base]) == 0
    assert f"is a clean merge of {attestation[:7]} (attested) and {target_tip[:7]} (in base {target_tip[:7]})" in capsys.readouterr().out

    # The pull request merges; the same run is started again.
    git(builder, "checkout", "-q", "main")
    git(builder, "merge", "-q", "--no-ff", "-m", "Merge pull request #7", head)
    git(builder, "push", "-q", "origin", "main")
    git(work, "fetch", "-q", "origin")
    base, _ = resolve_base(tmp_path, cwd=work, **event)
    assert base == target_tip
    assert verify_signoff.main(["--repo", str(work), "--target", head, "--base", base]) == 0
    capsys.readouterr()
    # Without the test merge the branch as fetched is all there is, and it now holds the head.
    base, _ = resolve_base(tmp_path, cwd=work, **{**event, "GITHUB_SHA": ""})
    assert base == "refs/remotes/origin/main"
    assert verify_signoff.main(["--repo", str(work), "--target", head, "--base", base]) == 1
    assert "already contains" in capsys.readouterr().out

    # A merge commit that is not this pull request's test merge says nothing about its target.
    other = {**event, "PR_HEAD_SHA": attestation}
    assert resolve_base(tmp_path, cwd=work, **other)[0] == "refs/remotes/origin/main"
    # ...and the target still has to be a trusted branch.
    untrusted = {**event, "GITHUB_BASE_REF": "someones-feature"}
    assert resolve_base(tmp_path, cwd=work, **untrusted)[0] == "refs/remotes/origin/main"


@pytest.mark.parametrize("ahead_attested", [False, True])
def test_merge_group_is_judged_against_the_branch_not_the_group_ahead(tmp_path, capsys, ahead_attested):
    """A merge group's base_sha is its parent commit. For the second group in
    the queue that is the first group, which is not on the branch yet. Taking
    it as the base would pass the second group over an unattested pull request
    ahead of it, and a queue set to require only its newest group would then
    merge both."""
    origin, builder = _origin_and_builder(tmp_path)
    ahead = _pull_request_head(builder, "ahead", attested=ahead_attested)
    _pull_request_head(builder, "behind", attested=True)
    git(builder, "checkout", "-q", "--detach", "main")
    git(builder, "merge", "-q", "--no-ff", "-m", "Merge pull request #1", "ahead")
    group_ahead = git(builder, "rev-parse", "HEAD").stdout.strip()
    git(builder, "merge", "-q", "--no-ff", "-m", "Merge pull request #2", "behind")
    group = git(builder, "rev-parse", "HEAD").stdout.strip()
    git(builder, "push", "-q", "origin", f"{group}:refs/heads/gh-readonly-queue/main/pr-2")
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", "-b", "gh-readonly-queue/main/pr-2", str(origin), str(work)], check=True)
    event = {**MERGE_GROUP, "MERGE_GROUP_BASE": group_ahead}

    base, _ = resolve_base(tmp_path, cwd=work, **event)
    assert base == "refs/remotes/origin/main"
    passed = verify_signoff.main(["--repo", str(work), "--target", "HEAD", "--base", base]) == 0
    out = capsys.readouterr().out
    assert passed is ahead_attested, out
    if not ahead_attested:
        assert f"parent {ahead[:7]} is neither attested nor part of base refs/remotes/origin/main" in out

    # Once the branch has taken the group in, the group's parent is what still tells the two sides apart.
    git(builder, "push", "-q", "origin", f"{group}:refs/heads/main")
    git(work, "fetch", "-q", "origin")
    base, log = resolve_base(tmp_path, cwd=work, **event)
    assert base == group_ahead
    assert f"trusted base: {group_ahead} (the merge group's parent commit; main already holds the group)" in log


def test_base_step_warns_about_a_shallow_checkout(tmp_path):
    """actions/checkout fetches one commit unless told otherwise, and head mode
    reads merge parents and the base from history."""
    origin, builder = _origin_and_builder(tmp_path)
    commit_file(builder, "b.txt", "more", "second commit")
    git(builder, "push", "-q", "origin", "main")
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", "--depth", "1", origin.as_uri(), str(work)], check=True)
    assert git(work, "rev-list", "--count", "HEAD").stdout.strip() == "1"
    _, log = resolve_base(tmp_path, cwd=work)
    assert "::warning::shallow checkout" in log and "fetch-depth: 0" in log
    _, log = resolve_base(tmp_path, cwd=work, MODE="history")
    assert "shallow" not in log



# --- the interview input (verify-v1.8) -----------------------------------------

VERIFY_STEP = "Verify attestations"


def _skip_record(repo, reviewed):
    tree = git(repo, "rev-parse", f"{reviewed}^{{tree}}").stdout.strip()
    return (
        f"[SIGNOFF {reviewed[:7]}]: interview skipped, human accountability recorded\n\n"
        "Signoff-Spec-Version: 1.0\nSignoff-Status: INTERVIEW_SKIPPED_BY_HUMAN\n"
        f"Signoff-Reviewed-Commit-SHA: {reviewed}\nSignoff-Reviewed-Tree-SHA: {tree}\n"
        "Signoff-Transcript-Digest: sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n"
        "Signoff-Verified-By: tester@example.com\n"
    )


def _run_verify_step(work, **env):
    """The action's last step as the runner runs it: its own script, its inputs in the environment."""
    full_env = {
        **os.environ,
        "GITHUB_ACTION_PATH": os.path.join(ROOT, "verify"),
        "MODE": "head",
        "TARGET": "HEAD",
        "REQUIRE": "1",
        "BASE": "",
        "SCAN": "",
        **env,
    }
    script = step_script("verify/action.yml", VERIFY_STEP)
    return subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=work, env=full_env, capture_output=True, text=True)


def test_interview_input_defaults_to_optional():
    """The action accepts both interviews and recorded skips by default;
    a workflow that requires an interview sets `interview: required`."""
    text = _action()
    start = text.index("\n  interview:\n")
    block = text[start : text.index("\nruns:", start)]
    assert "default: 'optional'" in block
    assert "required" in block


def test_verify_step_reads_its_inputs_from_env_never_from_script_text():
    text = _action()
    start = text.index(f"    - name: {VERIFY_STEP}\n")
    block = text[start : text.index("      run: |", start)]
    env = dict(line.strip().split(": ", 1) for line in block.splitlines() if "${{" in line)
    assert env == {
        "MODE": "${{ steps.resolve.outputs.mode }}",
        "TARGET": "${{ steps.resolve.outputs.target }}",
        "REQUIRE": "${{ inputs.require }}",
        "INTERVIEW": "${{ inputs.interview }}",
        "BASE": "${{ steps.base.outputs.base }}",
        "SCAN": "${{ steps.eligible.outputs.scan }}",
    }
    step = step_script("verify/action.yml", VERIFY_STEP)
    assert "${{" not in step, "inputs reach the shell as environment variables, not as script text"
    assert '--interview "$INTERVIEW"' in step and '--require "$REQUIRE"' in step


def test_the_interview_input_decides_whether_a_skip_record_passes(tmp_path):
    repo = init_repo(tmp_path / "repo")
    work = commit_file(repo, "a.txt", "hello", "initial commit")
    git(repo, "commit", "-q", "--allow-empty", "-m", _skip_record(repo, work))
    skip = git(repo, "rev-parse", "HEAD").stdout.strip()

    required = _run_verify_step(repo, INTERVIEW="required")
    assert required.returncode == 1, required.stdout + required.stderr
    assert f"FAIL: {skip[:7]} records that the interview was skipped for {work[:7]}; this check requires an interview" in required.stdout

    optional = _run_verify_step(repo, INTERVIEW="optional")
    assert optional.returncode == 0, optional.stdout + optional.stderr
    assert f"PASS: {skip[:7]} records that the interview was skipped for its parent {work[:7]}" in optional.stdout

    counted = _run_verify_step(repo, INTERVIEW="optional", MODE="history")
    assert counted.returncode == 0, counted.stdout + counted.stderr
    not_counted = _run_verify_step(repo, INTERVIEW="required", MODE="history")
    assert not_counted.returncode == 1
    assert "skip record(s) not counted: this check requires an interview" in not_counted.stdout


@pytest.mark.parametrize("value", ["", "Optional", "true", "optional required"])
def test_an_interview_value_the_verifier_does_not_know_fails_the_check(tmp_path, value):
    """An unset variable, a capital letter, a boolean: none of them is the word
    that accepts skip records, and none is read as the default either. The
    check stops with the two words it knows."""
    repo = init_repo(tmp_path / "repo")
    work = commit_file(repo, "a.txt", "hello", "initial commit")
    git(repo, "commit", "-q", "--allow-empty", "-m", _skip_record(repo, work))
    proc = _run_verify_step(repo, INTERVIEW=value)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "--interview" in proc.stderr and re.search(r"choose from '?required'?, '?optional'?", proc.stderr)
    assert "PASS" not in proc.stdout
