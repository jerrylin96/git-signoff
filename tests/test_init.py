"""Tests for standalone repo initializer (init.py)."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import init

SKILL_SRC = Path(__file__).parent.parent / "skills" / "git-signoff"
INTERVIEW_LINE = (
    "          interview: {value}   # optional: a recorded skip of the interview also passes. required: only an interview does\n"
)


@pytest.fixture
def temp_git_repo(tmp_path):
    """Creates a temporary git repository configured with a default commit and origin remote."""
    repo_dir = tmp_path / "test_repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    
    readme = repo_dir / "README.md"
    readme.write_text("# Test Project\n\nA test repository.\n", encoding="utf-8")
    
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo_dir, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example-org/test-project.git"], cwd=repo_dir, check=True)
    return repo_dir


# --- T1.1: Git Context & Remote Slug Detection ---

@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://github.com/jerrylin96/git-signoff.git", "jerrylin96/git-signoff"),
        ("https://github.com/jerrylin96/git-signoff", "jerrylin96/git-signoff"),
        ("https://x-access-token:ghp_123@github.com/org/repo.git", "org/repo"),
        ("git@github.com:jerrylin96/git-signoff.git", "jerrylin96/git-signoff"),
        ("git@github.com:jerrylin96/git-signoff", "jerrylin96/git-signoff"),
        ("ssh://git@github.com/org/custom-repo.git", "org/custom-repo"),
        ("ssh://git@github.com:22/org/custom-repo.git", "org/custom-repo"),
    ],
)
def test_parse_github_slug_valid(url, expected):
    assert init.parse_github_slug(url) == expected


@pytest.mark.parametrize(
    "invalid_url",
    [
        "https://gitlab.com/owner/repo.git",
        "https://github.com/invalid_slug_with_semi;rm -rf /",
        "https://github.com/owner/../repo",
        "not-a-url",
        "",
    ],
)
def test_parse_github_slug_invalid(invalid_url):
    assert init.parse_github_slug(invalid_url) is None


def test_validate_slug():
    assert init.is_valid_slug("owner/repo") is True
    assert init.is_valid_slug("org.name/repo-123_4") is True
    assert init.is_valid_slug("owner/repo;echo bad") is False
    assert init.is_valid_slug("owner/../repo") is False
    assert init.is_valid_slug("") is False


def test_detect_git_context(temp_git_repo):
    ctx = init.detect_git_context(temp_git_repo)
    assert ctx.root == temp_git_repo
    assert ctx.default_branch == "main"
    assert ctx.slug == "example-org/test-project"


def test_detect_git_context_from_subdirectory(temp_git_repo):
    subdir = temp_git_repo / "src" / "nested"
    subdir.mkdir(parents=True)
    ctx = init.detect_git_context(subdir)
    assert ctx.root == temp_git_repo


def test_detect_git_context_unborn_head(tmp_path):
    repo = tmp_path / "unborn_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example-org/unborn-project.git"], cwd=repo, check=True)
    ctx = init.detect_git_context(repo)
    assert ctx.root == repo
    assert ctx.default_branch == "main"
    assert ctx.slug == "example-org/unborn-project"
    assert ctx.is_unborn is True


def test_detect_git_context_detached_head(temp_git_repo):
    subprocess.run(["git", "checkout", "--detach", "HEAD"], cwd=temp_git_repo, check=True, capture_output=True)
    ctx = init.detect_git_context(temp_git_repo)
    assert ctx.root == temp_git_repo
    assert ctx.default_branch == "main"


def test_detect_git_context_no_remote(tmp_path):
    repo = tmp_path / "no_remote_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    ctx = init.detect_git_context(repo)
    assert ctx.root == repo
    assert ctx.slug is None


# --- T1.2: Stack Detection Engine ---

def test_detect_stack_domain_science(tmp_path):
    repo = tmp_path / "science_repo"
    repo.mkdir()
    (repo / "requirements.txt").write_text("torch==2.1.0\nxarray\nnumpy\n", encoding="utf-8")
    assert init.detect_recommended_profile(repo) == "domain-science"


def test_detect_stack_domain_science_ipynb(tmp_path):
    repo = tmp_path / "notebook_repo"
    repo.mkdir()
    (repo / "analysis.ipynb").write_text('{"cells": []}', encoding="utf-8")
    assert init.detect_recommended_profile(repo) == "domain-science"


def test_detect_stack_software_general(tmp_path):
    repo = tmp_path / "web_repo"
    repo.mkdir()
    (repo / "package.json").write_text('{"name": "express-app"}', encoding="utf-8")
    assert init.detect_recommended_profile(repo) == "software-general"


# --- T1.3: Scaffolding, Merging & Templating ---

def test_scaffold_workflow_file(temp_git_repo):
    init.scaffold_workflow(temp_git_repo, default_branch="master")
    workflow = temp_git_repo / ".github" / "workflows" / "git-signoff.yml"
    assert workflow.is_file()
    content = workflow.read_text(encoding="utf-8")
    assert 'branches: [ "master" ]' in content
    assert "fetch-depth: 0" in content
    assert "jerrylin96/git-signoff/verify@verify-v1.8" in content
    # GitHub's restricted default token (the default for repositories created
    # since 2023) has no pull-requests scope; without it the action's
    # scan-refs: auto lookup gets a 403 and scans nothing.
    assert "permissions:\n  contents: read\n  pull-requests: read" in content
    assert content.index("permissions:") < content.index("jobs:")


def test_scaffold_notes_workflow_file(temp_git_repo):
    init.scaffold_notes_workflow(temp_git_repo, default_branch="dev")
    workflow = temp_git_repo / ".github" / "workflows" / "git-signoff-notes.yml"
    content = workflow.read_text(encoding="utf-8")
    assert 'branches: [ "dev" ]' in content and 'branch: "dev"' in content
    assert "jerrylin96/git-signoff/recover@verify-v1.8" in content
    assert "contents: write" in content and "pull-requests: read" in content


def test_scaffold_profile_file(temp_git_repo):
    init.scaffold_profile(temp_git_repo, profile_id="domain-science")
    profile = temp_git_repo / ".git-signoff" / "profile.md"
    assert profile.is_file()
    content = profile.read_text(encoding="utf-8")
    assert "Profile-ID: domain-science" in content
    assert "<!-- INTERVIEW-PROFILE:BEGIN" in content
    assert "<!-- INTERVIEW-PROFILE:END -->" in content


def test_vendor_skill_from_local_source(temp_git_repo):
    init.vendor_skill(temp_git_repo, source=SKILL_SRC)
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    assert (dest / "SKILL.md").is_file()
    head = (dest / "SKILL.md").read_text(encoding="utf-8")[:2048]
    assert "name: git-signoff" in head
    # Self-contained copy: relative links into specs/ and profiles/ must resolve
    assert (dest / "specs" / "gsa-core.md").is_file()
    assert (dest / "profiles" / "domain-science.md").is_file()
    assert (dest / "HARNESSES.md").is_file()
    # Every vendored copy is self-describing: local installs stamp too
    stamp = (dest / init.VENDOR_STAMP_FILENAME).read_text(encoding="utf-8")
    assert "ref: local (--skill-source)" in stamp
    assert str(SKILL_SRC.resolve()) in stamp
    assert "commit: " in stamp


def test_vendor_skill_clones_pinned_ref(temp_git_repo):
    """The default vendor path clones at SKILL_SOURCE_REF, never the default
    branch, and stamps the source commit — the v0.4.0 'unpinned vendor
    payload' caveat closed."""
    import shutil as _shutil

    clone_cmds = []
    fake_sha = "d" * 40

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["git", "clone"]:
            clone_cmds.append(cmd)
            _shutil.copytree(SKILL_SRC, Path(cmd[-1]) / "skills" / "git-signoff")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:2] == ["git", "-C"] and "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=fake_sha + "\n", stderr="")
        if cmd[:2] == ["git", "check-ignore"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
        if cmd[:2] == ["git", "ls-files"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess call: {cmd}")

    with patch.object(init.subprocess, "run", side_effect=fake_run):
        init.vendor_skill(temp_git_repo)

    (clone_cmd,) = clone_cmds
    ref_idx = clone_cmd.index("--branch") + 1
    assert clone_cmd[ref_idx] == init.SKILL_SOURCE_REF
    stamp = (
        temp_git_repo / ".claude" / "skills" / "git-signoff" / init.VENDOR_STAMP_FILENAME
    ).read_text(encoding="utf-8")
    assert f"ref: {init.SKILL_SOURCE_REF}" in stamp
    assert f"commit: {fake_sha}" in stamp
    assert f"source: {init.SKILL_SOURCE_REPO}" in stamp


def test_skill_source_ref_pin_consistency():
    """SKILL_SOURCE_REF must be a tag tag.yml actually creates, and the tag
    every install snippet serves init.py from — one moving part, bumped
    together, or pinned-script runs vendor a payload that doesn't exist or
    doesn't match."""
    import re

    repo_root = Path(__file__).parent.parent
    assert init.SKILL_SOURCE_REF == "init-v11", f"Expected init-v11, got {init.SKILL_SOURCE_REF}"
    ref = init.SKILL_SOURCE_REF


    tag_wf = (repo_root / ".github" / "workflows" / "tag.yml").read_text(encoding="utf-8")
    m = re.search(r"^\s*PINS:\s*(.+?)\s*$", tag_wf, re.MULTILINE)
    assert m, "PINS not declared in tag.yml"
    assert ref in m.group(1).split(), (
        f"SKILL_SOURCE_REF {ref!r} missing from tag.yml PINS — the pin tag would never be created"
    )

    snippet_re = re.compile(r"jerrylin96/git-signoff/(init-v[\w.]+)/init\.py")
    must_have = {"README.md", "verify/README.md", "site/index.html"}
    seen = set()
    # Every tracked doc or page that serves a snippet must serve the same pin —
    # a hand-kept list once let two profile docs drift a pin behind.
    tracked = subprocess.run(["git", "ls-files"], cwd=repo_root, capture_output=True, text=True).stdout.split()
    for rel in tracked:
        if not rel.endswith((".md", ".html", ".yml")):
            continue
        text = (repo_root / rel).read_text(encoding="utf-8")
        served = snippet_re.findall(text)
        if not served:
            continue
        seen.add(rel)
        assert set(served) == {ref}, (
            f"{rel} serves init.py at {sorted(set(served))}, but SKILL_SOURCE_REF is {ref!r}"
        )
    assert must_have <= seen, f"missing pinned init.py install snippet in {sorted(must_have - seen)}"


def test_vendor_skill_replaces_existing(temp_git_repo):
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text("# existing skill", encoding="utf-8")
    (dest / "stale.md").write_text("old copy", encoding="utf-8")
    init.vendor_skill(temp_git_repo, source=SKILL_SRC)
    assert not (dest / "stale.md").exists()
    assert (dest / "SKILL.md").is_file()


def test_vendor_skill_invalid_source_fails(temp_git_repo, tmp_path):
    empty_src = tmp_path / "not-a-skill"
    empty_src.mkdir()
    with pytest.raises(RuntimeError, match="does not contain SKILL.md"):
        init.vendor_skill(temp_git_repo, source=empty_src)


def test_inject_readme_badge_under_h1(temp_git_repo):
    init.inject_readme_badge(temp_git_repo, slug="org/my-project")
    content = (temp_git_repo / "README.md").read_text(encoding="utf-8")
    assert content.startswith("# Test Project\n\n[![git-signoff](https://github.com/org/my-project/actions/workflows/git-signoff.yml/badge.svg)](https://github.com/org/my-project/actions/workflows/git-signoff.yml)\n")


def test_inject_readme_badge_idempotent(temp_git_repo):
    init.inject_readme_badge(temp_git_repo, slug="org/my-project")
    init.inject_readme_badge(temp_git_repo, slug="org/my-project")
    content = (temp_git_repo / "README.md").read_text(encoding="utf-8")
    assert content.count("actions/workflows/git-signoff.yml/badge.svg") == 1


def test_inject_readme_badge_crlf(tmp_path):
    repo = tmp_path / "crlf_repo"
    repo.mkdir()
    readme = repo / "README.md"
    readme.write_bytes(b"# Windows Repo\r\n\r\nSome info.\r\n")
    init.inject_readme_badge(repo, slug="org/win-project")
    content = readme.read_bytes()
    assert b"\r\n" in content
    assert b"actions/workflows/git-signoff.yml/badge.svg" in content


def test_inject_readme_badge_code_fence(tmp_path):
    repo = tmp_path / "fence_repo"
    repo.mkdir()
    readme = repo / "README.md"
    readme.write_text("```bash\n# install curl\ncurl -O x\n```\n\n# Actual Title\n\nSome body.\n", encoding="utf-8")
    init.inject_readme_badge(repo, slug="org/fenced-project")
    content = readme.read_text(encoding="utf-8")
    assert "# Actual Title\n\n[![git-signoff]" in content


# --- T1.4: Working Tree Safety & Branch Management ---

def test_dirty_working_tree_guard(temp_git_repo):
    dirty_file = temp_git_repo / "unrelated.txt"
    dirty_file.write_text("unstaged change", encoding="utf-8")
    
    with pytest.raises(RuntimeError, match="Working tree has uncommitted changes"):
        init.ensure_clean_working_tree(temp_git_repo, allow_dirty=False)
        
    init.ensure_clean_working_tree(temp_git_repo, allow_dirty=True)


def test_dirty_working_tree_unstaged_readme(temp_git_repo):
    readme = temp_git_repo / "README.md"
    readme.write_text("# Modified Header\n\nBody text\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Working tree has uncommitted changes"):
        init.ensure_clean_working_tree(temp_git_repo, allow_dirty=False)


def test_mutation_boundary_rejects_dirty_readme_with_allow_dirty(temp_git_repo):
    readme = temp_git_repo / "README.md"
    readme.write_text("# User work that must not be overwritten\n", encoding="utf-8")
    paths = [readme, temp_git_repo / ".claude" / "skills" / "git-signoff"]

    with pytest.raises(RuntimeError, match="Managed scaffold paths contain uncommitted"):
        init.ensure_mutation_boundary_clean(temp_git_repo, paths)


def test_mutation_boundary_rejects_prestaged_unrelated_change(temp_git_repo):
    unrelated = temp_git_repo / "unrelated.txt"
    unrelated.write_text("staged user work\n", encoding="utf-8")
    subprocess.run(["git", "add", "unrelated.txt"], cwd=temp_git_repo, check=True)

    with pytest.raises(RuntimeError, match="index contains staged changes"):
        init.ensure_mutation_boundary_clean(temp_git_repo, [temp_git_repo / "README.md"])


def test_only_scaffold_paths_staged_rejects_unrelated_path(temp_git_repo):
    unrelated = temp_git_repo / "unrelated.txt"
    unrelated.write_text("staged concurrently\n", encoding="utf-8")
    subprocess.run(["git", "add", "unrelated.txt"], cwd=temp_git_repo, check=True)

    with pytest.raises(RuntimeError, match="unrelated paths became staged"):
        init.ensure_only_scaffold_paths_staged(temp_git_repo, [temp_git_repo / "README.md"])


def test_scaffold_workflow_names_the_integration_branch_as_trusted(temp_git_repo):
    """The verify action trusts the default branch's history on its own. An
    integration branch that is not the default has to be named, or pushes to
    it and pull requests into it are judged against the default branch. init
    cannot always tell which branch the hosted repository calls its default (a
    working copy without origin/HEAD leaves it guessing), so the scaffold names
    the integration branch every time; naming the default branch changes nothing."""
    workflow = temp_git_repo / ".github" / "workflows" / "git-signoff.yml"
    for branch in ("main", "develop"):
        init.scaffold_workflow(temp_git_repo, default_branch=branch)
        content = workflow.read_text(encoding="utf-8")
        assert f'branches: [ "{branch}" ]' in content
        assert content.endswith(
            "      - uses: jerrylin96/git-signoff/verify@verify-v1.8\n"
            "        with:\n"
            f'          trusted-branches: "{branch}"   # pull requests merge into {branch}\n'
            + INTERVIEW_LINE.format(value="optional")
        )


@pytest.mark.parametrize("branch", ["1.10", "2.0", "2024.10", "007", "0x1F", "True", "null", "release/1.10"])
def test_scaffolded_workflows_quote_the_branch_name(temp_git_repo, branch):
    """A plain YAML scalar is typed by its looks: 1.10 is the number 1.1, True
    a boolean, null nothing. A release branch can be called any of these, and
    unquoted the workflow would name a different branch or none."""
    init.scaffold_workflow(temp_git_repo, default_branch=branch)
    init.scaffold_notes_workflow(temp_git_repo, default_branch=branch)
    gate = (temp_git_repo / ".github" / "workflows" / "git-signoff.yml").read_text(encoding="utf-8")
    notes = (temp_git_repo / ".github" / "workflows" / "git-signoff-notes.yml").read_text(encoding="utf-8")
    assert f'    branches: [ "{branch}" ]\n' in gate
    assert f'          trusted-branches: "{branch}"   # pull requests merge into {branch}\n' in gate
    assert f'    branches: [ "{branch}" ]\n' in notes
    assert f'          branch: "{branch}"\n' in notes
    for text in (gate, notes):
        assert f"[ {branch} ]" not in text and f": {branch} " not in text and f": {branch}\n" not in text


def test_selective_staging(temp_git_repo):
    unrelated = temp_git_repo / "unrelated.txt"
    unrelated.write_text("must not be staged", encoding="utf-8")
    
    init.scaffold_workflow(temp_git_repo, default_branch="main")
    init.scaffold_profile(temp_git_repo, profile_id="domain-science")
    init.vendor_skill(temp_git_repo, source=SKILL_SRC)
    init.inject_readme_badge(temp_git_repo, slug="example-org/test-project")

    init.stage_signoff_files(temp_git_repo)

    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert "?? unrelated.txt" in status
    assert "A  .github/workflows/git-signoff.yml" in status or "M  .github/workflows/git-signoff.yml" in status
    assert "A  .git-signoff/profile.md" in status
    assert "A  .claude/skills/git-signoff/SKILL.md" in status
    assert "M  README.md" in status


def test_branch_collision_handling(temp_git_repo):
    subprocess.run(["git", "branch", "git-signoff/init"], cwd=temp_git_repo, check=True)
    resolved = init.resolve_branch_name(temp_git_repo, "git-signoff/init")
    assert resolved != "git-signoff/init"
    assert resolved.startswith("git-signoff/init-")


# --- T1.5: GitHub Ruleset Automation & Degradation ---

def test_setup_ruleset_gh_already_exists(temp_git_repo):
    """The listing omits conditions, so the ruleset is fetched by id; it targets
    refs/heads/main explicitly and main is the integration branch: a match."""
    with patch("shutil.which", return_value="/usr/local/bin/gh"), \
         patch("subprocess.run") as mock_run:
        mock_auth = MagicMock(returncode=0, stdout="", stderr="")
        mock_list = MagicMock(
            returncode=0,
            stdout=json.dumps([{"id": 123, "name": "Signoff Enforcement"}]),
            stderr="",
        )
        mock_show = MagicMock(
            returncode=0,
            stdout=json.dumps({"id": 123, "name": "Signoff Enforcement",
                               "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}}),
            stderr="",
        )
        mock_run.side_effect = [mock_auth, mock_list, mock_show]

        result = init.setup_ruleset(temp_git_repo, slug="org/repo", integration_branch="main")
        assert result.status == "already_exists" and "refs/heads/main" in result.detail
        rendered = json.loads((temp_git_repo / ".git-signoff" / "ruleset.json").read_text())
        assert rendered["conditions"]["ref_name"]["include"] == ["refs/heads/main"]


def test_setup_ruleset_default_branch_target_matches_when_it_is_the_integration_branch(temp_git_repo):
    with patch("shutil.which", return_value="/usr/local/bin/gh"), \
         patch("subprocess.run") as mock_run:
        mock_auth = MagicMock(returncode=0, stdout="", stderr="")
        mock_list = MagicMock(
            returncode=0,
            stdout=json.dumps([{"id": 7, "name": "Signoff Enforcement",
                                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}}}]),
            stderr="",
        )
        mock_default = MagicMock(returncode=0, stdout="dev\n", stderr="")
        mock_run.side_effect = [mock_auth, mock_list, mock_default]
        result = init.setup_ruleset(temp_git_repo, slug="org/repo", integration_branch="dev")
        assert result.status == "already_exists" and "~DEFAULT_BRANCH" in result.detail


def test_setup_ruleset_reports_a_mismatching_installed_ruleset_and_does_not_edit_it(temp_git_repo, capsys):
    """docs/attest-any-target.md §2.3: re-running to choose dev while GitHub
    still protects main is reported with the manual step, never reconciled."""
    with patch("shutil.which", return_value="/usr/local/bin/gh"), \
         patch("subprocess.run") as mock_run, patch("webbrowser.open") as mock_browser:
        mock_auth = MagicMock(returncode=0, stdout="", stderr="")
        mock_list = MagicMock(
            returncode=0,
            stdout=json.dumps([{"id": 7, "name": "Signoff Enforcement",
                                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}}}]),
            stderr="",
        )
        mock_default = MagicMock(returncode=0, stdout="main\n", stderr="")
        mock_run.side_effect = [mock_auth, mock_list, mock_default]
        result = init.setup_ruleset(temp_git_repo, slug="org/repo", integration_branch="dev", open_browser=True)
        assert result.status == "mismatch"
        assert "~DEFAULT_BRANCH (main)" in result.detail and "'dev'" in result.detail
        assert result.rules_url == "https://github.com/org/repo/settings/rules"
        mock_browser.assert_called_once()
        # no PUT/PATCH/POST was attempted: three calls, all reads
        assert mock_run.call_count == 3
        assert all("--method" not in " ".join(c.args[0]) for c in mock_run.call_args_list)
        err = capsys.readouterr().err
        assert "Not edited" in err and "refs/heads/dev" in err
        rendered = json.loads((temp_git_repo / ".git-signoff" / "ruleset.json").read_text())
        assert rendered["conditions"]["ref_name"]["include"] == ["refs/heads/dev"]


def test_ruleset_payload_renders_the_integration_branch_and_leaves_the_template_alone():
    rendered = init.ruleset_payload("dev")
    assert rendered["conditions"]["ref_name"]["include"] == ["refs/heads/dev"]
    assert init.RULESET_PAYLOAD["conditions"]["ref_name"]["include"] == ["~DEFAULT_BRANCH"]
    assert rendered["rules"] == init.RULESET_PAYLOAD["rules"]


def test_scaffold_config_writes_the_integration_branch(temp_git_repo):
    path = init.scaffold_config(temp_git_repo, "dev")
    assert path == temp_git_repo / ".git-signoff" / "config.json"
    assert json.loads(path.read_text()) == {"integration_branch": "dev", "interview": "optional"}


@pytest.mark.parametrize("value", ["optional", "required"])
def test_scaffold_writes_the_interview_setting_to_the_workflow_and_the_config(temp_git_repo, value):
    """One choice, two readers: the workflow is what the check accepts, the
    config is what attest.py offers. They are written together so they agree."""
    init.scaffold_workflow(temp_git_repo, default_branch="main", interview=value)
    workflow = (temp_git_repo / ".github" / "workflows" / "git-signoff.yml").read_text(encoding="utf-8")
    assert workflow.endswith(
        '          trusted-branches: "main"   # pull requests merge into main\n' + INTERVIEW_LINE.format(value=value)
    )
    config = init.scaffold_config(temp_git_repo, "main", interview=value)
    assert json.loads(config.read_text()) == {"integration_branch": "main", "interview": value}
    assert init.existing_interview_setting(temp_git_repo) == value


@pytest.mark.parametrize(
    "with_block,expected",
    [
        (None, None),  # no workflow at all: a first install
        ('          trusted-branches: "main"\n', "optional"),  # says nothing, and the action defaults to optional
        ("          interview: optional\n", "optional"),
        ('          interview: "optional"   # a comment\n', "optional"),
        ("          interview: 'optional'\n", "optional"),
        ("          interview: required\n", "required"),
        ('          interview: "required"   # a comment\n', "required"),
        ("          interview: 'required'\n", "required"),
        ("          # interview: required\n", "optional"),  # commented out: step omits interview
        ("          interview: optional-for-now\n", "required"),  # invalid value fails closed
        ("          interview: Optional\n", "required"),  # the action rejects it; it is not the word
    ],
)
def test_existing_interview_setting_reads_what_the_installed_workflow_does(temp_git_repo, with_block, expected):
    if with_block is not None:
        workflow = temp_git_repo / ".github" / "workflows" / "git-signoff.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(
            "jobs:\n  verify-signoff:\n    steps:\n      - uses: jerrylin96/git-signoff/verify@verify-v1.7\n        with:\n"
            + with_block,
            encoding="utf-8",
        )
    assert init.existing_interview_setting(temp_git_repo) == expected


def test_existing_interview_setting_of_an_unreadable_workflow_is_required(temp_git_repo):
    workflow = temp_git_repo / ".github" / "workflows" / "git-signoff.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_bytes(b"\xff\xfe interview: optional\n")
    assert init.existing_interview_setting(temp_git_repo) == "required"


# The setting is the `interview` input of the step that runs the verify action.
# The same words in another step, in a script, or elsewhere in that step are
# not it: another step saying `interview: optional` must not weaken a verify
# step that says `interview: required`, and another step saying `interview:
# required` must not override a verify step that omits `interview` or says
# `interview: optional`.

_JOB = "name: git-signoff\non:\n  pull_request:\njobs:\n  verify-signoff:\n    runs-on: ubuntu-latest\n"
_STEPS = _JOB + "    steps:\n"
_CHECKOUT = "      - uses: actions/checkout@v4\n        with:\n          fetch-depth: 0\n"
_VERIFY = "      - uses: jerrylin96/git-signoff/verify@verify-v1.8\n"
_OPTIONAL = "        with:\n          interview: optional\n"
_REQUIRED = "        with:\n          interview: required\n"
_ANOTHER_ACTION = "      - uses: example-org/ask-the-author@v2\n" + _OPTIONAL
_ANOTHER_ACTION_REQUIRED = "      - uses: example-org/ask-the-author@v2\n" + _REQUIRED


def _setting_of(repo, workflow_text, newline="\n"):
    workflow = repo / ".github" / "workflows" / "git-signoff.yml"
    workflow.parent.mkdir(parents=True, exist_ok=True)
    workflow.write_bytes(workflow_text.replace("\n", newline).encode("utf-8"))
    return init.existing_interview_setting(repo)


@pytest.mark.parametrize(
    "workflow",
    [
        pytest.param(_STEPS + _CHECKOUT + _ANOTHER_ACTION + _VERIFY + _REQUIRED, id="another-step-before"),
        pytest.param(
            _STEPS + _VERIFY + '        with:\n          trusted-branches: "main"\n          interview: required\n' + _ANOTHER_ACTION,
            id="another-step-after",
        ),
        pytest.param(
            _STEPS + _VERIFY + _REQUIRED + "      - run: |\n          cat > inputs.yml <<EOF\n          interview: optional\n          EOF\n",
            id="a-script",
        ),
        pytest.param(
            _STEPS + _CHECKOUT + "      - name: write a workflow out\n        run: |\n"
            "          cat > other.yml <<EOF\n"
            "\n"  # a script goes on after an empty line
            "          - uses: jerrylin96/git-signoff/verify@verify-v1.8\n"
            "            with:\n"
            "              interview: optional\n"
            "          EOF\n"
            + _VERIFY + _REQUIRED,
            id="a-script-that-spells-out-a-verify-step",
        ),
        pytest.param(
            _STEPS + _CHECKOUT + "      - name: say what the gate would be\n        run: >-   # folded into one line\n"
            "          - uses: jerrylin96/git-signoff/verify@verify-v1.8\n"
            "            with:\n"
            "              interview: optional\n"
            + _VERIFY + _REQUIRED,
            id="a-folded-script-that-spells-out-a-verify-step",
        ),
        pytest.param(
            _STEPS + "      - |  \n        - uses: jerrylin96/git-signoff/verify@verify-v1.8\n          with:\n"
            "            interview: optional\n",
            id="a-block-scalar-that-is-a-list-item",
        ),
        pytest.param(
            _STEPS + "      - uses: example-org/run-an-action@v1\n        with:\n"
            "          uses: jerrylin96/git-signoff/verify@verify-v1.8\n          interview: optional\n",
            id="an-input-named-uses",
        ),
        pytest.param(
            _STEPS + "      - uses: ./third_party/jerrylin96/git-signoff/verify@verify-v1.8\n" + _OPTIONAL, id="a-path-that-ends-like-it"
        ),
        pytest.param(
            _STEPS + _VERIFY + "        env:\n          interview: optional\n        with:\n          mode: head\n          interview: required\n",
            id="the-verify-steps-env",
        ),
        pytest.param(
            _STEPS + _VERIFY + "        with:\n          interview: required\n          trusted-branches: |\n            main\n            interview: optional\n",
            id="text-of-another-input",
        ),
        pytest.param(
            _STEPS + _VERIFY + "        with:\n          interview: required\n          mode: head\n            interview: optional\n",
            id="deeper-than-the-inputs",
        ),
        pytest.param(_JOB + "    env:\n      interview: optional\n    steps:\n" + _VERIFY + _REQUIRED, id="the-jobs-env"),
        pytest.param(_STEPS + _VERIFY + _OPTIONAL + _CHECKOUT + _VERIFY + _REQUIRED, id="one-verify-step-of-two"),
        pytest.param(_STEPS + _VERIFY + _OPTIONAL + "          interview: required\n", id="said-twice-and-differently"),
        pytest.param(_STEPS + _VERIFY + "        with: {interview: optional}\n", id="flow-style-is-not-read"),
        pytest.param(_STEPS + _VERIFY + "        with: {interview: required}\n", id="flow-style-required-fails-closed"),
        pytest.param(_STEPS + _VERIFY + "        with:\n          {interview: required}\n", id="next-line-flow-style-fails-closed"),
        pytest.param(_STEPS + _VERIFY + '        with:\n          "interview": required\n', id="quoted-interview-key-fails-closed"),
        pytest.param(_STEPS + _VERIFY + '        "with":\n          interview: required\n', id="quoted-with-key-fails-closed"),
        pytest.param(_STEPS + _VERIFY + "        with:\n          <<: *defaults\n", id="merge-key-in-with-fails-closed"),
        pytest.param(_STEPS + _VERIFY + "\t        with:\n          interview: required\n", id="tab-indented-with-fails-closed"),
        pytest.param(_STEPS + _VERIFY + "        \twith:\n          interview: required\n", id="space-tab-with-fails-closed"),
        pytest.param(
            _STEPS + "      - uses: example-org/git-signoff/verify@verify-v1.8\n" + _OPTIONAL, id="another-repositorys-action"
        ),
        pytest.param(
            _STEPS + "      - uses: jerrylin96/git-signoff/verify-something-else@v1\n" + _OPTIONAL, id="another-action-of-this-repository"
        ),
        pytest.param(
            _STEPS + "      # - uses: jerrylin96/git-signoff/verify@verify-v1.8\n      #   with:\n      #     interview: optional\n"
            + _VERIFY + _REQUIRED,
            id="a-step-commented-out",
        ),
        pytest.param(_STEPS + _VERIFY + "        with:\n          interview: optional#for-now\n", id="no-comment-without-a-space"),
        pytest.param(_STEPS + _VERIFY + "        with:\n          interview: 'optional' for now\n", id="text-after-the-quote"),
        pytest.param(_STEPS + _VERIFY + "        with:\n          interview: # optional\n", id="only-a-comment-says-it"),
        # ten characters, as the other inputs have, the first of them a tab: YAML does not indent with tabs
        pytest.param(_STEPS + _VERIFY + "        with:\n\t         interview: optional\n", id="indented-with-a-tab"),
        pytest.param(_STEPS + "      - name: jerrylin96/git-signoff/verify@verify-v1.8\n" + _OPTIONAL, id="a-step-only-named-so"),
        pytest.param(_STEPS + _CHECKOUT, id="no-verify-step-at-all"),
    ],
)
def test_existing_interview_setting_is_the_verify_steps_own_input(temp_git_repo, workflow):
    assert _setting_of(temp_git_repo, workflow) == "required"


@pytest.mark.parametrize(
    "workflow",
    [
        pytest.param(_STEPS + _CHECKOUT + _VERIFY, id="bare-verify-step-defaults-to-optional"),
        pytest.param(_STEPS + _CHECKOUT + _ANOTHER_ACTION_REQUIRED + _VERIFY, id="unrelated-required-step-before-bare-verify"),
        pytest.param(_STEPS + _CHECKOUT + _VERIFY + _OPTIONAL, id="as-scaffolded"),
        pytest.param(_STEPS + _VERIFY + _OPTIONAL + _CHECKOUT + _ANOTHER_ACTION_REQUIRED, id="steps-after-it"),
        pytest.param(
            _STEPS + "      - name: Verify the signoff\n        id: gate\n        uses: jerrylin96/git-signoff/verify@verify-v1.8\n"
            + _OPTIONAL,
            id="named-first",
        ),
        pytest.param(_STEPS + "      - with:\n          interview: optional\n        uses: jerrylin96/git-signoff/verify@verify-v1.8\n", id="inputs-first"),
        pytest.param(_STEPS + '      - uses: "jerrylin96/git-signoff/verify@verify-v1.8"\n' + _OPTIONAL, id="action-in-double-quotes"),
        pytest.param(_STEPS + "      - uses: 'jerrylin96/git-signoff/verify@verify-v1.8'  # the gate\n" + _OPTIONAL, id="action-in-single-quotes"),
        pytest.param(
            _STEPS + "      - uses: jerrylin96/git-signoff/verify@0123456789abcdef0123456789abcdef01234567 # verify-v1.8\n" + _OPTIONAL,
            id="pinned-by-commit",
        ),
        pytest.param(_STEPS + "      - uses: JerryLin96/Git-Signoff/verify@verify-v1.8\n" + _OPTIONAL, id="owner-in-another-case"),
        pytest.param(
            _JOB + "    steps:\n    - uses: actions/checkout@v4\n    - uses: jerrylin96/git-signoff/verify@verify-v1.8\n"
            "      with:\n        interview: optional\n",
            id="list-not-indented",
        ),
        pytest.param(
            _STEPS + "      -\n        uses: jerrylin96/git-signoff/verify@verify-v1.8\n" + _OPTIONAL, id="dash-on-its-own-line"
        ),
        pytest.param(
            "jobs:\n    verify-signoff:\n        steps:\n            -   uses: jerrylin96/git-signoff/verify@verify-v1.8\n"
            "                with:\n                    interview: optional\n",
            id="four-spaces",
        ),
        pytest.param(
            _STEPS + _VERIFY + "        with:\n          trusted-branches: |\n            main\n            release/*\n"
            "          interview: optional\n",
            id="after-an-input-of-several-lines",
        ),
        pytest.param(
            _STEPS + "      - run: |\n          echo one\n\n          echo two\n" + _VERIFY + _OPTIONAL, id="after-a-script"
        ),
        pytest.param(_STEPS + _VERIFY + "        with:\n\n          interview : optional\n", id="space-before-the-colon"),
        pytest.param(
            _STEPS + _VERIFY + "        with:\n              # what the check accepts\n# and a line someone switched off\n"
            "          interview: optional\n",
            id="comments-in-other-columns",
        ),
        pytest.param(_STEPS + _VERIFY + _OPTIONAL + _CHECKOUT + _VERIFY + _OPTIONAL, id="both-verify-steps"),
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_existing_interview_setting_reads_the_verify_step_however_it_is_written(temp_git_repo, workflow, newline):
    assert _setting_of(temp_git_repo, workflow, newline) == "optional"


def test_rerun_does_not_take_another_steps_input_for_the_checks_setting(temp_git_repo):
    """The verify step explicitly requires the interview. A step of some other
    action that happens to pass `interview: optional` must not turn that around
    on a re-run."""
    _install_a_workflow_from_before_the_option(temp_git_repo, extra=_REQUIRED + _ANOTHER_ACTION)
    committed = subprocess.check_output(["git", "show", "HEAD:.github/workflows/git-signoff.yml"], cwd=temp_git_repo, text=True)
    assert "          interview: optional\n" in committed and committed.count("jerrylin96/git-signoff/verify@") == 1
    result = _init(temp_git_repo)
    assert result.interview == "required"
    assert _interview_written(temp_git_repo) == ("required", "required")


def test_setup_ruleset_gh_create_success(temp_git_repo):
    with patch("shutil.which", return_value="/usr/local/bin/gh"), \
         patch("subprocess.run") as mock_run:
        mock_auth = MagicMock(returncode=0, stdout="", stderr="")
        mock_list = MagicMock(returncode=0, stdout="[]", stderr="")
        mock_create = MagicMock(
            returncode=0,
            stdout=json.dumps({"id": 456, "name": "Signoff Enforcement"}),
            stderr="",
        )
        mock_run.side_effect = [mock_auth, mock_list, mock_create]
        
        result = init.setup_ruleset(temp_git_repo, slug="org/repo")
        assert result.status == "created"


def test_setup_ruleset_gh_missing_fallback(temp_git_repo):
    with patch("shutil.which", return_value=None), \
         patch("webbrowser.open") as mock_browser:
        result = init.setup_ruleset(temp_git_repo, slug="org/repo", open_browser=True)
        assert result.status == "fallback_manual"
        assert result.rules_url == "https://github.com/org/repo/settings/rules"
        assert (temp_git_repo / ".git-signoff" / "ruleset.json").is_file()
        mock_browser.assert_called_once_with("https://github.com/org/repo/settings/rules")


def test_setup_ruleset_gh_unauthenticated(temp_git_repo):
    with patch("shutil.which", return_value="/usr/local/bin/gh"), \
         patch("subprocess.run") as mock_run:
        mock_auth = MagicMock(returncode=1, stdout="", stderr="not logged in")
        mock_run.return_value = mock_auth
        
        result = init.setup_ruleset(temp_git_repo, slug="org/repo")
        assert result.status == "fallback_manual"
        assert (temp_git_repo / ".git-signoff" / "ruleset.json").is_file()


def test_setup_ruleset_gh_permission_denied(temp_git_repo):
    with patch("shutil.which", return_value="/usr/local/bin/gh"), \
         patch("subprocess.run") as mock_run:
        mock_auth = MagicMock(returncode=0, stdout="", stderr="")
        mock_list = MagicMock(returncode=1, stdout="", stderr="HTTP 403: Resource not accessible by integration")
        mock_run.side_effect = [mock_auth, mock_list]
        
        result = init.setup_ruleset(temp_git_repo, slug="org/repo")
        assert result.status == "fallback_manual"


def test_setup_ruleset_skip_flag(temp_git_repo):
    with patch("shutil.which") as mock_which:
        result = init.setup_ruleset(temp_git_repo, slug="org/repo", skip_ruleset=True)
        assert result.status == "skipped"
        mock_which.assert_not_called()


# --- T1.6: CLI Arguments & TTY Handling ---

def test_parse_cli_arguments():
    args = init.parse_args(["--non-interactive", "--profile", "domain-science", "--branch", "custom/init", "--skip-ruleset", "--skip-badge", "--allow-dirty", "--integration-branch", "dev"])
    assert args.non_interactive is True
    assert args.integration_branch == "dev"
    assert init.parse_args([]).integration_branch is None
    assert init.parse_args([]).interview is None, "no flag means: ask, or keep what the repository does"
    assert init.parse_args(["--interview", "required"]).interview == "required"
    assert init.parse_args(["--interview", "optional"]).interview == "optional"
    with pytest.raises(SystemExit):
        init.parse_args(["--interview", "sometimes"])
    assert args.profile == "domain-science"
    assert args.branch == "custom/init"
    assert args.skip_ruleset is True
    assert args.skip_badge is True
    assert args.allow_dirty is True


def test_non_tty_stdin_fallback(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with patch("builtins.open", side_effect=OSError("No TTY")):
        val = init.prompt_user("Choose option", default="default_val", non_interactive=True)
        assert val == "default_val"


# --- T1.7: End-to-End Execution Tests & Honest Attestation ---

def test_end_to_end_init(temp_git_repo):
    result = init.run_init(
        repo_root=temp_git_repo,
        profile_id="domain-science",
        branch="git-signoff/init",
        slug="example-org/test-project",
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
    )
    assert result.success is True
    assert result.branch == "git-signoff/init"
    assert result.pr_url == "https://github.com/example-org/test-project/compare/main...git-signoff/init?expand=1"
    
    # Verify current branch is git-signoff/init
    current_branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=temp_git_repo, text=True).strip()
    assert current_branch == "git-signoff/init"
    
    # Verify scaffold commit exists at HEAD and NO fake attestation was created
    head_msg = subprocess.check_output(["git", "log", "-1", "--format=%B"], cwd=temp_git_repo, text=True)
    assert "chore: scaffold git signoff attestation" in head_msg
    assert "[SIGNOFF " not in head_msg

    # Verify setup branch has no upstream tracking set
    up = subprocess.run(["git", "rev-parse", "--abbrev-ref", "git-signoff/init@{upstream}"], cwd=temp_git_repo, capture_output=True, text=True)
    assert up.returncode != 0

    # Both workflows are committed: the gate and the notes recovery adopters lacked before init-v8
    committed_files = subprocess.check_output(["git", "show", "--name-only", "--format=", "HEAD"], cwd=temp_git_repo, text=True).split()
    assert ".github/workflows/git-signoff.yml" in committed_files and ".github/workflows/git-signoff-notes.yml" in committed_files
    # The integration branch is chosen once and committed with the scaffold
    config = json.loads((temp_git_repo / ".git-signoff" / "config.json").read_text())
    # A first install lets a signoff skip the interview unless told otherwise,
    # and says so in both places that read the choice.
    assert config == {"integration_branch": "main", "interview": "optional"}
    assert result.interview == "optional"
    # ...and named to the verify step as the branch whose history is the trusted base
    assert (
        '          trusted-branches: "main"   # pull requests merge into main\n' + INTERVIEW_LINE.format(value="optional")
    ) in (temp_git_repo / ".github" / "workflows" / "git-signoff.yml").read_text()
    committed = subprocess.check_output(["git", "show", "HEAD:.git-signoff/config.json"], cwd=temp_git_repo, text=True)
    assert json.loads(committed) == config


def test_explicit_integration_branch_drives_workflow_config_ruleset_and_base(temp_git_repo):
    """--integration-branch dev on a repo whose detected default is main: the
    setup branch is based on dev, and every consumer reads dev."""
    subprocess.run(["git", "branch", "dev"], cwd=temp_git_repo, check=True)
    result = init.run_init(
        repo_root=temp_git_repo,
        profile_id="software-general",
        slug="example-org/test-project",
        skip_ruleset=False,  # writes the rendered ruleset; gh is absent so it falls back to manual
        non_interactive=True,
        skill_source=SKILL_SRC,
        integration_branch="dev",
    )
    assert result.success
    assert result.pr_url == "https://github.com/example-org/test-project/compare/dev...git-signoff/init?expand=1"
    assert json.loads((temp_git_repo / ".git-signoff" / "config.json").read_text()) == {
        "integration_branch": "dev",
        "interview": "optional",
    }
    workflow = (temp_git_repo / ".github" / "workflows" / "git-signoff.yml").read_text()
    assert 'branches: [ "dev" ]' in workflow
    # dev is not the default branch, so the verify step has to be told its history is the trusted base
    assert '          trusted-branches: "dev"   # pull requests merge into dev\n' in workflow
    ruleset = json.loads((temp_git_repo / ".git-signoff" / "ruleset.json").read_text())
    assert ruleset["conditions"]["ref_name"]["include"] == ["refs/heads/dev"]
    # based on dev: dev is the parent of the scaffold commit
    parent = subprocess.check_output(["git", "rev-parse", "HEAD~1"], cwd=temp_git_repo, text=True).strip()
    assert parent == subprocess.check_output(["git", "rev-parse", "dev"], cwd=temp_git_repo, text=True).strip()


def test_invalid_integration_branch_name_is_refused_before_any_mutation(temp_git_repo):
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=temp_git_repo, text=True).strip()
    with pytest.raises(RuntimeError, match="Invalid integration branch"):
        init.run_init(repo_root=temp_git_repo, profile_id="software-general", skip_ruleset=True,
                      non_interactive=True, skill_source=SKILL_SRC, integration_branch="bad name!")
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=temp_git_repo, text=True).strip() == head
    assert not (temp_git_repo / ".git-signoff").exists()
    assert subprocess.check_output(["git", "branch", "--show-current"], cwd=temp_git_repo, text=True).strip() == "main"


def _init(repo, **kwargs):
    return init.run_init(
        repo_root=repo, profile_id="software-general", slug="example-org/test-project", skip_ruleset=True,
        skill_source=SKILL_SRC, integration_branch="main", **{"non_interactive": True, **kwargs},
    )


def _interview_written(repo):
    """(workflow's setting, config's setting) as scaffolded."""
    workflow = (repo / ".github" / "workflows" / "git-signoff.yml").read_text()
    lines = [line.split("#")[0].split(":", 1)[1].strip() for line in workflow.splitlines() if line.strip().startswith("interview:")]
    assert len(lines) == 1, workflow
    return lines[0], json.loads((repo / ".git-signoff" / "config.json").read_text()).get("interview")


def test_interview_flag_is_written_to_the_workflow_and_the_config(temp_git_repo):
    result = _init(temp_git_repo, interview="required")
    assert result.interview == "required"
    assert _interview_written(temp_git_repo) == ("required", "required")
    committed = subprocess.check_output(["git", "show", "HEAD:.github/workflows/git-signoff.yml"], cwd=temp_git_repo, text=True)
    assert INTERVIEW_LINE.format(value="required") in committed


def _install_a_workflow_from_before_the_option(repo, extra=""):
    workflow = repo / ".github" / "workflows" / "git-signoff.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(
        "name: attested by humans\non:\n  pull_request:\njobs:\n  verify-signoff:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: actions/checkout@v4\n      - uses: jerrylin96/git-signoff/verify@verify-v1.7\n" + extra,
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "ci: git-signoff as installed earlier"], cwd=repo, check=True)


def test_rerun_over_an_install_that_omitted_interview_adopts_the_optional_default(temp_git_repo):
    """A verify step that omits `interview:` uses the action's default (`optional`)."""
    _install_a_workflow_from_before_the_option(temp_git_repo)
    result = _init(temp_git_repo)
    assert result.interview == "optional"
    assert _interview_written(temp_git_repo) == ("optional", "optional")


def test_rerun_keeps_an_installed_setting_and_the_flag_overrides_either_way(tmp_path, temp_git_repo):
    _install_a_workflow_from_before_the_option(temp_git_repo, extra="        with:\n          interview: required\n")
    assert _init(temp_git_repo).interview == "required"
    assert _interview_written(temp_git_repo) == ("required", "required")

    other = tmp_path / "other"
    shutil.copytree(temp_git_repo, other)
    subprocess.run(["git", "checkout", "-q", "main"], cwd=other, check=True)
    assert _init(other, branch="git-signoff/again", interview="optional").interview == "optional"
    assert _interview_written(other) == ("optional", "optional")


# The setup branch starts from the integration branch, whatever is checked out
# when init runs. The installed setting has to be read from that same commit:
# read from the checkout, a branch cut before the install looks like a first
# install, and the re-run would lose an explicit `interview: required` policy.

def _checkout_a_branch_from_before_the_install(repo, name="cut-before-the-install"):
    subprocess.run(["git", "branch", "-q", name], cwd=repo, check=True)
    return name


def test_rerun_from_a_branch_cut_before_the_install_keeps_the_interview_required(temp_git_repo):
    older = _checkout_a_branch_from_before_the_install(temp_git_repo)
    _install_a_workflow_from_before_the_install_required = "        with:\n          interview: required\n"
    _install_a_workflow_from_before_the_option(temp_git_repo, extra=_install_a_workflow_from_before_the_install_required)  # on main
    subprocess.run(["git", "checkout", "-q", older], cwd=temp_git_repo, check=True)
    assert not (temp_git_repo / ".github").exists(), "the checked-out branch must not carry the workflow"
    result = _init(temp_git_repo)
    assert result.interview == "required"
    assert _interview_written(temp_git_repo) == ("required", "required")
    # and the setup commit sits on main, where the setting was read
    on_main = subprocess.run(["git", "merge-base", "--is-ancestor", "main", "HEAD"], cwd=temp_git_repo)
    assert on_main.returncode == 0


def test_rerun_follows_the_integration_branch_not_the_checked_out_one(temp_git_repo):
    """Both branches carry a workflow and they disagree; main is where the
    setup branch starts, so main's word is the one kept."""
    older = _checkout_a_branch_from_before_the_install(temp_git_repo, "says-required")
    _install_a_workflow_from_before_the_option(temp_git_repo, extra="        with:\n          interview: optional\n")  # main
    subprocess.run(["git", "checkout", "-q", older], cwd=temp_git_repo, check=True)
    _install_a_workflow_from_before_the_option(temp_git_repo, extra="        with:\n          interview: required\n")  # checked-out branch
    result = _init(temp_git_repo)
    assert result.interview == "optional"
    assert _interview_written(temp_git_repo) == ("optional", "optional")


def test_existing_interview_setting_reads_the_commit_it_is_given(temp_git_repo):
    older = _checkout_a_branch_from_before_the_install(temp_git_repo)
    _install_a_workflow_from_before_the_option(temp_git_repo, extra="        with:\n          interview: optional\n")
    assert init.existing_interview_setting(temp_git_repo, "main") == "optional"
    assert init.existing_interview_setting(temp_git_repo, older) is None  # no workflow there: a first install
    # ... whatever the checkout holds meanwhile
    workflow = temp_git_repo / ".github" / "workflows" / "git-signoff.yml"
    workflow.write_text(workflow.read_text(encoding="utf-8").replace("interview: optional", "interview: required"), encoding="utf-8")
    assert init.existing_interview_setting(temp_git_repo, "main") == "optional"
    assert init.existing_interview_setting(temp_git_repo) == "required"  # no commit named: the checkout
    workflow.unlink()
    assert init.existing_interview_setting(temp_git_repo, "main") == "optional"
    assert init.existing_interview_setting(temp_git_repo, older) is None


def test_existing_interview_setting_requires_the_interview_when_the_commit_cannot_be_read(temp_git_repo):
    """Not knowing is not the same as a first install."""
    _install_a_workflow_from_before_the_option(temp_git_repo, extra="        with:\n          interview: optional\n")
    assert init.existing_interview_setting(temp_git_repo, "no-such-revision") == "required"


def test_the_setup_branch_and_the_installed_setting_use_one_base(temp_git_repo):
    """Local integration branch first, origin's when this clone has none, the
    checkout (None) when neither exists."""
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=temp_git_repo, text=True).strip()
    subprocess.run(["git", "update-ref", "refs/remotes/origin/main", head], cwd=temp_git_repo, check=True)
    assert init.setup_base(temp_git_repo, "main") == "main"  # this clone's own, though origin has one too
    assert init.setup_base(temp_git_repo, "develop") is None
    subprocess.run(["git", "update-ref", "refs/remotes/origin/develop", head], cwd=temp_git_repo, check=True)
    assert init.setup_base(temp_git_repo, "develop") == "origin/develop"


def test_rerun_flag_can_open_an_install_that_required_the_interview(temp_git_repo):
    _install_a_workflow_from_before_the_option(temp_git_repo, extra="        with:\n          interview: required\n")
    assert _init(temp_git_repo, interview="optional").interview == "optional"
    assert _interview_written(temp_git_repo) == ("optional", "optional")


def test_rerun_flag_can_tighten_an_optional_install_to_required(temp_git_repo):
    _install_a_workflow_from_before_the_option(temp_git_repo, extra="        with:\n          interview: optional\n")
    assert _init(temp_git_repo, interview="required").interview == "required"
    assert _interview_written(temp_git_repo) == ("required", "required")


def _answers(monkeypatch, interview_answer):
    """Stand in for the person at the prompt: answer the interview question
    (None presses Enter), take every other default."""
    asked = []

    def fake(prompt_text, default="", non_interactive=False):
        asked.append((prompt_text, default))
        return interview_answer if interview_answer is not None and prompt_text.startswith("Interview") else default

    monkeypatch.setattr(init, "prompt_user", fake)
    return asked


def test_interview_is_asked_with_the_default_a_first_install_gets(temp_git_repo, monkeypatch):
    asked = _answers(monkeypatch, "required")
    result = _init(temp_git_repo, non_interactive=False)
    assert [default for prompt, default in asked if prompt.startswith("Interview")] == ["optional"]
    assert result.interview == "required"
    assert _interview_written(temp_git_repo) == ("required", "required")


def test_interview_prompt_offers_what_the_installed_workflow_does(temp_git_repo, monkeypatch):
    _install_a_workflow_from_before_the_option(temp_git_repo, extra="        with:\n          interview: required\n")
    asked = _answers(monkeypatch, None)
    result = _init(temp_git_repo, non_interactive=False)
    assert [default for prompt, default in asked if prompt.startswith("Interview")] == ["required"]
    assert result.interview == "required"


def test_interview_is_not_asked_when_the_flag_says_it(temp_git_repo, monkeypatch):
    asked = _answers(monkeypatch, "required")
    assert _init(temp_git_repo, non_interactive=False, interview="optional").interview == "optional"
    assert not [prompt for prompt, _ in asked if prompt.startswith("Interview")]


@pytest.mark.parametrize("answer", ["Required", " OPTIONAL "])
def test_interview_answer_is_read_without_regard_to_case_or_spaces(temp_git_repo, monkeypatch, answer):
    _answers(monkeypatch, answer)
    assert _init(temp_git_repo, non_interactive=False).interview == answer.strip().lower()


@pytest.mark.parametrize("answer", ["yes", "skip", "1", "optional required"])
def test_an_interview_answer_that_is_neither_word_is_refused_before_any_mutation(temp_git_repo, monkeypatch, answer):
    """Not read as the default: the default lets a signoff skip the interview,
    and that is never chosen by a typing mistake."""
    _answers(monkeypatch, answer)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=temp_git_repo, text=True).strip()
    with pytest.raises(RuntimeError, match="Invalid interview setting"):
        _init(temp_git_repo, non_interactive=False)
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=temp_git_repo, text=True).strip() == head
    assert not (temp_git_repo / ".git-signoff").exists()
    assert subprocess.check_output(["git", "branch", "--show-current"], cwd=temp_git_repo, text=True).strip() == "main"


def test_run_init_refuses_an_interview_value_it_does_not_know(temp_git_repo):
    with pytest.raises(RuntimeError, match="Invalid interview setting"):
        _init(temp_git_repo, interview="sometimes")
    assert not (temp_git_repo / ".git-signoff").exists()


def test_scaffolded_config_is_one_the_producer_accepts(temp_git_repo):
    """init writes the key and attest.py reads it: the two files ship from the
    same folder but only this pins that they agree on the words."""
    sys.path.insert(0, str(Path(__file__).parent.parent / "scripts" / "tests"))
    from _attest_loader import attest

    for value in ("optional", "required"):
        init.scaffold_config(temp_git_repo, "main", interview=value)
        assert attest.read_config(str(temp_git_repo)) == {"integration_branch": "main", "interview": value}
    assert set(init.INTERVIEW_SETTINGS) == set(attest.INTERVIEW_SETTINGS)


def test_base_branch_safety(temp_git_repo):
    # Switch to a feature branch and create unmerged commit
    subprocess.run(["git", "checkout", "-b", "feature-wip"], cwd=temp_git_repo, check=True)
    (temp_git_repo / "wip.txt").write_text("unmerged work", encoding="utf-8")
    subprocess.run(["git", "add", "wip.txt"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "WIP commit"], cwd=temp_git_repo, check=True)
    
    # Run init while on feature-wip
    result = init.run_init(
        repo_root=temp_git_repo,
        profile_id="domain-science",
        branch="git-signoff/init",
        slug="example-org/test-project",
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
    )
    assert result.branch == "git-signoff/init"
    
    # Verify git-signoff/init was branched from main, so wip.txt is NOT in git-signoff/init
    assert not (temp_git_repo / "wip.txt").exists()
    log = subprocess.check_output(["git", "log", "--oneline"], cwd=temp_git_repo, text=True)
    assert "WIP commit" not in log


def test_base_branch_develop_only(tmp_path):
    repo = tmp_path / "dev_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "develop"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev User"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True)
    (repo / "README.md").write_text("# Dev Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo, check=True)

    result = init.run_init(
        repo_root=repo,
        profile_id="software-general",
        branch="git-signoff/init",
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
    )
    assert result.success is True
    assert result.branch == "git-signoff/init"
    current_branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=repo, text=True).strip()
    assert current_branch == "git-signoff/init"


def test_base_branch_custom_unlisted_name(tmp_path):
    repo = tmp_path / "custom_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "my-custom-base-branch"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Custom User"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "custom@example.com"], cwd=repo, check=True)
    (repo / "README.md").write_text("# Custom Base\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo, check=True)

    result = init.run_init(
        repo_root=repo,
        profile_id="software-general",
        branch="git-signoff/init",
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
    )
    assert result.success is True
    assert result.branch == "git-signoff/init"


def test_checkout_failure_leaves_tree_clean(temp_git_repo):
    # Pass an invalid branch name that git checkout rejects
    with pytest.raises(RuntimeError, match="Failed to create branch"):
        init.run_init(
            repo_root=temp_git_repo,
            branch="bad..branch/name..",
            skip_ruleset=True,
            non_interactive=True,
            skill_source=SKILL_SRC,
        )

    # Verify no scaffold files were created / left stranded
    assert not (temp_git_repo / ".claude").exists()
    assert not (temp_git_repo / ".github").exists()
    assert not (temp_git_repo / ".git-signoff").exists()
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status.strip() == ""


def test_vendor_failure_rolls_back_scaffold(temp_git_repo):
    # A post-branch failure (here: an invalid skill source, standing in for an
    # offline vendor clone) must leave the repo exactly as it was found — not
    # stranded on the setup branch with half-written files.
    empty_src = temp_git_repo.parent / "not-a-skill"
    empty_src.mkdir()

    with pytest.raises(RuntimeError, match="does not contain SKILL.md"):
        init.run_init(
            repo_root=temp_git_repo,
            branch="git-signoff/init",
            skip_ruleset=True,
            non_interactive=True,
            skill_source=empty_src,
        )

    # Back on the original branch, setup branch gone.
    current = subprocess.check_output(["git", "branch", "--show-current"], cwd=temp_git_repo, text=True).strip()
    assert current == "main"
    branches = subprocess.check_output(["git", "branch"], cwd=temp_git_repo, text=True)
    assert "git-signoff/init" not in branches

    # No scaffold artifacts left behind, working tree clean.
    assert not (temp_git_repo / ".github").exists()
    assert not (temp_git_repo / ".git-signoff").exists()
    assert not (temp_git_repo / ".claude").exists()
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status.strip() == ""


def test_rollback_preserves_unrelated_dir_content(temp_git_repo):
    # Rollback prunes only what init created: a pre-existing .github/ with an
    # unrelated workflow must survive a failed run untouched.
    other_wf = temp_git_repo / ".github" / "workflows" / "ci.yml"
    other_wf.parent.mkdir(parents=True)
    other_wf.write_text("name: ci\n", encoding="utf-8")
    subprocess.run(["git", "add", ".github/workflows/ci.yml"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "add ci"], cwd=temp_git_repo, check=True)

    empty_src = temp_git_repo.parent / "not-a-skill-2"
    empty_src.mkdir()
    with pytest.raises(RuntimeError, match="does not contain SKILL.md"):
        init.run_init(
            repo_root=temp_git_repo,
            branch="git-signoff/init",
            skip_ruleset=True,
            non_interactive=True,
            skill_source=empty_src,
        )

    # init's workflow is gone; the unrelated one and its dir remain.
    assert not (temp_git_repo / ".github" / "workflows" / "git-signoff.yml").exists()
    assert other_wf.exists()
    assert other_wf.read_text(encoding="utf-8") == "name: ci\n"
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status.strip() == ""


def test_rollback_reverts_readme_badge(temp_git_repo):
    # A failure after the README badge is injected must restore the committed
    # README, not leave the badge stranded as an uncommitted modification.
    original = (temp_git_repo / "README.md").read_text(encoding="utf-8")
    with patch.object(init, "stage_signoff_files", side_effect=RuntimeError("boom after badge")):
        with pytest.raises(RuntimeError, match="boom after badge"):
            init.run_init(
                repo_root=temp_git_repo,
                slug="org/proj",
                branch="git-signoff/init",
                skip_ruleset=True,
                non_interactive=True,
                skill_source=SKILL_SRC,
            )
    assert (temp_git_repo / "README.md").read_text(encoding="utf-8") == original
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status.strip() == ""


def test_rollback_warns_when_remote_ruleset_remains(temp_git_repo, capsys):
    with (
        patch.object(init, "setup_ruleset", return_value=init.RulesetResult("created")),
        patch.object(init, "stage_signoff_files", side_effect=RuntimeError("fail after ruleset creation")),
    ):
        with pytest.raises(RuntimeError, match="fail after ruleset creation"):
            init.run_init(
                repo_root=temp_git_repo,
                branch="git-signoff/init",
                non_interactive=True,
                skill_source=SKILL_SRC,
            )

    err = capsys.readouterr().err
    assert "local Git state restored" in err
    assert "GitHub ruleset 'Signoff Enforcement' remains configured" in err
    assert "rollback only restores local Git state" in err


def test_rollback_unborn_head(tmp_path):
    # A repo with no commits yet must return to its unborn branch on failure.
    repo = tmp_path / "unborn"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=repo, check=True)

    empty_src = tmp_path / "not-a-skill-unborn"
    empty_src.mkdir()
    with pytest.raises(RuntimeError, match="does not contain SKILL.md"):
        init.run_init(
            repo_root=repo,
            branch="git-signoff/init",
            skip_ruleset=True,
            non_interactive=True,
            skill_source=empty_src,
        )

    current = subprocess.check_output(["git", "branch", "--show-current"], cwd=repo, text=True).strip()
    assert current == "main"
    assert not (repo / ".github").exists()
    assert not (repo / ".git-signoff").exists()


def test_base_branch_origin_fallback(tmp_path):
    # Setup upstream remote with main branch
    origin_dir = tmp_path / "origin.git"
    origin_dir.mkdir()
    subprocess.run(["git", "init", "--bare", "-b", "main"], cwd=origin_dir, check=True, capture_output=True)

    # Setup local clone
    local_dir = tmp_path / "clone"
    subprocess.run(["git", "clone", str(origin_dir), str(local_dir)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=local_dir, check=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=local_dir, check=True)

    # Initial commit on main and push
    (local_dir / "README.md").write_text("# Origin Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=local_dir, check=True)
    subprocess.run(["git", "commit", "-m", "Base commit"], cwd=local_dir, check=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=local_dir, check=True)

    # Create feature branch with unmerged commit, then delete local main
    subprocess.run(["git", "checkout", "-b", "feature-x"], cwd=local_dir, check=True)
    (local_dir / "feature.txt").write_text("unmerged feature commit", encoding="utf-8")
    subprocess.run(["git", "add", "feature.txt"], cwd=local_dir, check=True)
    subprocess.run(["git", "commit", "-m", "Unmerged feature work"], cwd=local_dir, check=True)
    subprocess.run(["git", "branch", "-D", "main"], cwd=local_dir, check=True)

    # Run init while on feature-x
    result = init.run_init(
        repo_root=local_dir,
        profile_id="software-general",
        branch="git-signoff/init",
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
    )
    assert result.success is True
    assert result.branch == "git-signoff/init"

    # Verify git-signoff/init branched from origin/main, so feature.txt is NOT in git-signoff/init
    assert not (local_dir / "feature.txt").exists()
    log = subprocess.check_output(["git", "log", "--oneline"], cwd=local_dir, text=True)
    assert "Unmerged feature work" not in log

    # Verify setup branch does NOT track origin/main
    up = subprocess.run(["git", "rev-parse", "--abbrev-ref", "git-signoff/init@{upstream}"], cwd=local_dir, capture_output=True, text=True)
    assert up.returncode != 0, "setup branch must not track origin/main or any default branch"



def _load_attest():
    import importlib.util

    path = Path(__file__).parent.parent / "skills" / "git-signoff" / "attest.py"
    spec = importlib.util.spec_from_file_location("attest_for_init_tests", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_profile_text_byte_parity():
    profile_block_digest = _load_attest().profile_block_digest

    repo_root = Path(__file__).parent.parent
    for pid in ("domain-science", "software-general"):
        profile_file = repo_root / "skills" / "git-signoff" / "profiles" / f"{pid}.md"
        assert profile_file.is_file()
        file_lines = profile_file.read_text(encoding="utf-8").splitlines(keepends=True)
        block_lines = []
        recording = False
        for line in file_lines:
            if "INTERVIEW-PROFILE:BEGIN (sole customization point" in line:
                recording = True
            if recording:
                block_lines.append(line)
            if "INTERVIEW-PROFILE:END" in line and recording:
                break
        shipped_block = "".join(block_lines)
        embedded_block = init.PROFILES[pid]
        assert shipped_block == embedded_block
        assert profile_block_digest(shipped_block.encode("utf-8")) == profile_block_digest(
            embedded_block.encode("utf-8")
        )


def test_initializer_is_not_duplicated_into_the_package():
    """init.py lives once, at the repository root, where the install snippet
    serves it. The former package copy (kept byte-identical by a test) existed
    only for a console-script `init` subcommand that no longer exists."""
    repo_root = Path(__file__).parent.parent
    assert not (repo_root / "git_signoff" / "init.py").exists()
    assert not (repo_root / "git_signoff" / "init_cli.py").exists()
    pyproject = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project.scripts]" not in pyproject, "nothing is installed by name; the adoption path is curl-run init.py"
    assert "Private :: Do Not Upload" in pyproject


def test_pyproject_builds_no_package():
    """Nothing is pip-installable from this repository: no build-system, no
    packages, no modules — pyproject.toml carries the version (for release.yml)
    and the ruff configuration only."""
    repo_root = Path(__file__).parent.parent
    pyproject_content = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    assert "[build-system]" not in pyproject_content
    assert "packages" not in pyproject_content
    # py-modules = [] keeps an accidental `pip install -e .` from tripping
    # setuptools' flat-layout discovery; it declares nothing to install.
    assert "py-modules = []" in pyproject_content
    assert not (repo_root / "git_signoff").exists(), "the git_signoff package was removed in 0.5.0"


def test_versions_are_synchronized():
    """pyproject.toml and attest.py agree on the version (release.yml derives tags from pyproject)."""
    import re

    repo_root = Path(__file__).parent.parent
    pyproject_content = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version = "([^"]+)"$', pyproject_content, re.MULTILINE)
    assert m, "pyproject.toml must declare a project version"
    assert m.group(1) == _load_attest().VERSION


# --- Slice 2: Multi-Harness Architecture & Policy A Tests ---

# 1. Policy A Symlink, Parent-Path, Conflict & Git-Ignore Refusal
def test_policy_a_refuses_destination_symlink(temp_git_repo, tmp_path):
    target = tmp_path / "external_target"
    target.mkdir()
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.symlink_to(target)
    with pytest.raises(RuntimeError, match=r"Destination .claude/skills/git-signoff is a symbolic link"):
        init.validate_policy_a(dest, temp_git_repo)
    assert target.exists()


def test_policy_a_refuses_parent_symlink(temp_git_repo, tmp_path):
    target = tmp_path / "external_parent"
    target.mkdir()
    parent = temp_git_repo / ".agents"
    parent.symlink_to(target)
    dest = temp_git_repo / ".agents" / "skills" / "git-signoff"
    with pytest.raises(RuntimeError, match=r"Destination .agents is a symbolic link"):
        init.validate_policy_a(dest, temp_git_repo)
    assert target.exists()


def test_policy_a_refuses_ordinary_file_parent(temp_git_repo):
    parent = temp_git_repo / ".agents"
    parent.write_text("not a directory", encoding="utf-8")
    dest = temp_git_repo / ".agents" / "skills" / "git-signoff"
    with pytest.raises(RuntimeError, match=r"Parent path .agents exists as an ordinary file"):
        init.validate_policy_a(dest, temp_git_repo)


def test_policy_a_refuses_gitignore_match(temp_git_repo):
    gitignore = temp_git_repo / ".gitignore"
    gitignore.write_text(".claude/skills/git-signoff\n", encoding="utf-8")
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    with pytest.raises(RuntimeError, match=r"Destination .claude/skills/git-signoff is ignored by git"):
        init.validate_policy_a(dest, temp_git_repo)


def test_policy_a_accepts_negated_gitignore(temp_git_repo):
    gitignore = temp_git_repo / ".gitignore"
    gitignore.write_text(".claude/*\n!.claude/skills/\n", encoding="utf-8")
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    # Should not raise
    init.validate_policy_a(dest, temp_git_repo)


def test_policy_a_refuses_preexisting_ignored_untracked_files(temp_git_repo):
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "SKILL.md").write_text("# existing skill", encoding="utf-8")
    gitignore = temp_git_repo / ".gitignore"
    gitignore.write_text("*.tmp\n", encoding="utf-8")
    (dest / "scratch.tmp").write_text("ignored untracked", encoding="utf-8")

    with pytest.raises(RuntimeError, match=r"contains ignored untracked files"):
        init.validate_policy_a(dest, temp_git_repo, allow_dirty=False)


def test_policy_a_refuses_preexisting_ignored_untracked_files_with_allow_dirty(temp_git_repo):
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "SKILL.md").write_text("# existing skill", encoding="utf-8")
    gitignore = temp_git_repo / ".gitignore"
    gitignore.write_text("*.tmp\n", encoding="utf-8")
    (dest / "scratch.tmp").write_text("ignored untracked", encoding="utf-8")

    with pytest.raises(RuntimeError, match=r"contains ignored untracked files"):
        init.validate_policy_a(dest, temp_git_repo, allow_dirty=True)


def test_policy_a_refuses_destination_ordinary_file(temp_git_repo):
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("regular file collision", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"Destination .claude/skills/git-signoff exists as an ordinary file"):
        init.validate_policy_a(dest, temp_git_repo)


def test_policy_a_refuses_unrelated_nonempty_directory(temp_git_repo):
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "other.txt").write_text("unrelated data", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"is a non-empty directory not recognized as a /git-signoff skill"):
        init.validate_policy_a(dest, temp_git_repo)


# 2. Detection & Resolution Tests
def test_detect_skill_destinations_scenarios(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    claude = repo / ".claude" / "skills" / "git-signoff"
    agents = repo / ".agents" / "skills" / "git-signoff"

    # Tier 3: Greenfield -> None
    assert init.detect_skill_destinations(repo) is None

    # Tier 2: claude signals only
    (repo / "CLAUDE.md").write_text("instructions", encoding="utf-8")
    assert init.detect_skill_destinations(repo) == [claude]
    (repo / "CLAUDE.md").unlink()

    # Tier 2: agents signals only
    (repo / "AGENTS.md").write_text("instructions", encoding="utf-8")
    assert init.detect_skill_destinations(repo) == [agents]
    (repo / "AGENTS.md").unlink()

    # Tier 2: mixed signals -> both
    (repo / ".claude").mkdir()
    (repo / ".cursor").mkdir()
    assert init.detect_skill_destinations(repo) == [claude, agents]
    shutil.rmtree(repo / ".claude")
    shutil.rmtree(repo / ".cursor")

    # Tier 1: existing installs take precedence
    claude.mkdir(parents=True)
    (claude / "SKILL.md").write_text("# manual install", encoding="utf-8")
    assert init.detect_skill_destinations(repo) == [claude]

    agents.mkdir(parents=True)
    (agents / "SKILL.md").write_text("# agents install", encoding="utf-8")
    assert init.detect_skill_destinations(repo) == [claude, agents]


def test_resolve_skill_destinations_expansion_union(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    claude = repo / ".claude" / "skills" / "git-signoff"
    agents = repo / ".agents" / "skills" / "git-signoff"

    # Greenfield with explicit targets
    assert init.resolve_skill_destinations(repo, skill_target="claude") == [claude]
    assert init.resolve_skill_destinations(repo, skill_target="agents") == [agents]
    assert init.resolve_skill_destinations(repo, skill_target="both") == [claude, agents]

    # Expansion guarantee: existing claude install + skill_target="agents" -> [claude, agents]
    claude.mkdir(parents=True)
    (claude / "SKILL.md").write_text("# claude skill", encoding="utf-8")
    assert init.resolve_skill_destinations(repo, skill_target="agents") == [claude, agents]


def test_resolve_skill_destinations_invalid_target(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(ValueError, match="Invalid skill_target"):
        init.resolve_skill_destinations(repo, skill_target="invalid")


def test_resolve_skill_destinations_interactive_prompt(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    claude = repo / ".claude" / "skills" / "git-signoff"
    agents = repo / ".agents" / "skills" / "git-signoff"

    # Greenfield non-interactive -> [claude, agents]
    assert init.resolve_skill_destinations(repo, skill_target="auto", non_interactive=True) == [claude, agents]

    # Greenfield interactive choice 2 -> [claude]
    monkeypatch.setattr(init, "prompt_user", lambda *args, **kwargs: "2")
    assert init.resolve_skill_destinations(repo, skill_target="auto", non_interactive=False) == [claude]

    # Greenfield interactive choice 3 -> [agents]
    monkeypatch.setattr(init, "prompt_user", lambda *args, **kwargs: "3")
    assert init.resolve_skill_destinations(repo, skill_target="auto", non_interactive=False) == [agents]

    # Greenfield interactive choice 1 (or default) -> [claude, agents]
    monkeypatch.setattr(init, "prompt_user", lambda *args, **kwargs: "1")
    assert init.resolve_skill_destinations(repo, skill_target="auto", non_interactive=False) == [claude, agents]


# 3. Clean-Tree Boundary & Working Tree Isolation
def test_clean_tree_dirty_skill_destination_aborts(temp_git_repo):
    # Tracked skill destination modified in working tree must abort when allow_dirty=False
    claude_skill = temp_git_repo / ".claude" / "skills" / "git-signoff"
    claude_skill.mkdir(parents=True)
    (claude_skill / "SKILL.md").write_text("# initial skill", encoding="utf-8")
    subprocess.run(["git", "add", ".claude/skills/git-signoff"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Commit skill"], cwd=temp_git_repo, check=True)

    # Now make it dirty by modifying the tracked skill file
    (claude_skill / "SKILL.md").write_text("# dirty modified skill", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Working tree has uncommitted changes"):
        init.ensure_clean_working_tree(temp_git_repo, allow_dirty=False)


def test_clean_tree_tracked_skill_destination_accepted(temp_git_repo):
    claude_skill = temp_git_repo / ".claude" / "skills" / "git-signoff"
    claude_skill.mkdir(parents=True)
    (claude_skill / "SKILL.md").write_text("# tracked skill", encoding="utf-8")
    subprocess.run(["git", "add", ".claude/skills/git-signoff"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Commit skill"], cwd=temp_git_repo, check=True)

    # Clean working tree with tracked skill should not raise
    init.ensure_clean_working_tree(temp_git_repo, allow_dirty=False)


def test_clean_tree_boundary_prefix_check(temp_git_repo):
    # .signoff-old must never match .git-signoff, and .agents/skills/git-signoff-old must never match .agents/skills/git-signoff
    diff_dir = temp_git_repo / ".signoff-old"
    diff_dir.mkdir(parents=True)
    (diff_dir / "file.txt").write_text("unrelated change", encoding="utf-8")
    subprocess.run(["git", "add", ".signoff-old"], cwd=temp_git_repo, check=True)

    with pytest.raises(RuntimeError, match="Working tree has uncommitted changes"):
        init.ensure_clean_working_tree(temp_git_repo, allow_dirty=False)


def test_clean_tree_allow_dirty_bypasses(temp_git_repo):
    claude_skill = temp_git_repo / ".claude" / "skills" / "git-signoff"
    claude_skill.mkdir(parents=True)
    (claude_skill / "SKILL.md").write_text("# initial skill", encoding="utf-8")
    subprocess.run(["git", "add", ".claude/skills/git-signoff"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Commit skill"], cwd=temp_git_repo, check=True)
    (claude_skill / "SKILL.md").write_text("# dirty modified skill", encoding="utf-8")

    # Bypassed via allow_dirty=True
    init.ensure_clean_working_tree(temp_git_repo, allow_dirty=True)


# 4. Normalization, Signatures & Return Types
def test_normalize_skill_destinations(tmp_path):
    repo = tmp_path / "repo"
    claude = repo / ".claude" / "skills" / "git-signoff"
    agents = repo / ".agents" / "skills" / "git-signoff"

    # Default None -> [claude]
    assert init._normalize_skill_destinations(repo) == [claude]
    assert init._normalize_skill_destinations(repo, destinations=None) == [claude]

    # Valid candidates deduplicated and sorted in canonical order
    assert init._normalize_skill_destinations(repo, [agents, claude, agents]) == [claude, agents]

    # Empty list raises ValueError
    with pytest.raises(ValueError, match="cannot be empty"):
        init._normalize_skill_destinations(repo, [])

    # Path outside SKILL_DEST_CANDIDATES raises ValueError
    with pytest.raises(ValueError, match="not a valid candidate"):
        init._normalize_skill_destinations(repo, [repo / ".custom" / "skills"])


def test_vendor_skill_callable_compatibility_and_return(temp_git_repo):
    # Calling vendor_skill without keywords succeeds and returns Path
    ret = init.vendor_skill(temp_git_repo, source=SKILL_SRC)
    assert isinstance(ret, Path)
    assert ret == temp_git_repo / ".claude" / "skills" / "git-signoff"
    assert (ret / "SKILL.md").is_file()

    # Multi-target returns dests[0] as Path
    agents = temp_git_repo / ".agents" / "skills" / "git-signoff"
    ret_multi = init.vendor_skill(temp_git_repo, source=SKILL_SRC, destinations=[agents, ret])
    assert isinstance(ret_multi, Path)
    assert ret_multi == ret
    assert (agents / "SKILL.md").is_file()


def test_init_result_destinations_dataclass():
    # 4 positional arguments map 4th arg to pr_url and defaults destinations to []
    res = init.InitResult(True, "branch-1", init.RulesetResult("created"), "https://pr.url")
    assert res.pr_url == "https://pr.url"
    assert res.destinations == []


def test_parse_args_skill_target_flag():
    args = init.parse_args(["--skill-target", "agents"])
    assert args.skill_target == "agents"
    args_def = init.parse_args([])
    assert args_def.skill_target == "auto"


# 5. Multi-Destination Vendoring, Staging Force-Add & Rollback
def test_multi_target_vendoring_single_clone(temp_git_repo):
    claude = temp_git_repo / ".claude" / "skills" / "git-signoff"
    agents = temp_git_repo / ".agents" / "skills" / "git-signoff"
    init.vendor_skill(temp_git_repo, source=SKILL_SRC, destinations=[claude, agents])

    assert (claude / "SKILL.md").is_file()
    assert (agents / "SKILL.md").is_file()
    claude_stamp = (claude / init.VENDOR_STAMP_FILENAME).read_text(encoding="utf-8")
    agents_stamp = (agents / init.VENDOR_STAMP_FILENAME).read_text(encoding="utf-8")
    assert claude_stamp == agents_stamp


def test_stage_signoff_files_force_adds_ignored_payload(temp_git_repo):
    gitignore = temp_git_repo / ".gitignore"
    gitignore.write_text("*.jsonl\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "ignore jsonl"], cwd=temp_git_repo, check=True)

    claude = temp_git_repo / ".claude" / "skills" / "git-signoff"
    init.vendor_skill(temp_git_repo, source=SKILL_SRC, destinations=[claude])
    (claude / "payload.jsonl").write_bytes(b'{"test":1}\n')

    init.stage_signoff_files(temp_git_repo, destinations=[claude])

    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert "A  .claude/skills/git-signoff/payload.jsonl" in status


def test_rollback_prunes_empty_parents(temp_git_repo):
    claude = temp_git_repo / ".claude" / "skills" / "git-signoff"
    agents = temp_git_repo / ".agents" / "skills" / "git-signoff"
    scaffold_paths = [claude, agents]
    preexisting = set()

    claude.mkdir(parents=True)
    (claude / "SKILL.md").write_text("skill", encoding="utf-8")
    agents.mkdir(parents=True)
    (agents / "SKILL.md").write_text("skill", encoding="utf-8")

    init._rollback_scaffold(
        temp_git_repo,
        original_branch="main",
        target_branch="git-signoff/init",
        scaffold_paths=scaffold_paths,
        preexisting=preexisting,
    )

    assert not (temp_git_repo / ".claude").exists()
    assert not (temp_git_repo / ".agents").exists()


def test_rollback_preserves_nonempty_parents(temp_git_repo):
    claude = temp_git_repo / ".claude" / "skills" / "git-signoff"
    agents = temp_git_repo / ".agents" / "skills" / "git-signoff"
    scaffold_paths = [claude, agents]
    preexisting = set()

    claude.mkdir(parents=True)
    (claude / "SKILL.md").write_text("skill", encoding="utf-8")
    agents.mkdir(parents=True)
    (agents / "SKILL.md").write_text("skill", encoding="utf-8")
    # Pre-existing user content in .agents
    (temp_git_repo / ".agents" / "custom.txt").write_text("user content", encoding="utf-8")

    init._rollback_scaffold(
        temp_git_repo,
        original_branch="main",
        target_branch="git-signoff/init",
        scaffold_paths=scaffold_paths,
        preexisting=preexisting,
    )

    assert not (temp_git_repo / ".claude").exists()
    assert not claude.exists()
    assert not agents.exists()
    assert (temp_git_repo / ".agents" / "custom.txt").exists()


def test_end_to_end_multi_target_greenfield(temp_git_repo):
    result = init.run_init(
        repo_root=temp_git_repo,
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
        skill_target="auto",
    )
    assert result.success is True
    claude = temp_git_repo / ".claude" / "skills" / "git-signoff"
    agents = temp_git_repo / ".agents" / "skills" / "git-signoff"
    assert (claude / "SKILL.md").is_file()
    assert (agents / "SKILL.md").is_file()
    assert result.destinations == [claude, agents]


def test_end_to_end_explicit_target(temp_git_repo):
    result = init.run_init(
        repo_root=temp_git_repo,
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
        skill_target="agents",
    )
    assert result.success is True
    claude = temp_git_repo / ".claude" / "skills" / "git-signoff"
    agents = temp_git_repo / ".agents" / "skills" / "git-signoff"
    assert not claude.exists()
    assert (agents / "SKILL.md").is_file()
    assert result.destinations == [agents]


def test_allow_dirty_preserves_unrelated_unstaged_work(temp_git_repo):
    unrelated = temp_git_repo / "unrelated.txt"
    unrelated.write_text("committed\n", encoding="utf-8")
    subprocess.run(["git", "add", "unrelated.txt"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "add unrelated file"], cwd=temp_git_repo, check=True)
    unrelated.write_text("user work\n", encoding="utf-8")

    init.run_init(
        repo_root=temp_git_repo,
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
        skill_target="agents",
        allow_dirty=True,
    )

    assert unrelated.read_text(encoding="utf-8") == "user work\n"
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert " M unrelated.txt" in status
    committed = subprocess.check_output(["git", "show", "--format=", "--name-only", "HEAD"], cwd=temp_git_repo, text=True)
    assert "unrelated.txt" not in committed.splitlines()


def _dir_snapshot(dir_path: Path) -> dict[str, str | None]:
    import hashlib
    snapshot = {}
    for p in sorted(dir_path.rglob("*")):
        rel = p.relative_to(dir_path).as_posix()
        if p.is_dir():
            snapshot[rel] = None
        elif p.is_file() or p.is_symlink():
            snapshot[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snapshot


def test_rollback_preserves_preexisting_empty_ancestor_dirs_claude_to_agents(temp_git_repo):
    """Empty pre-existing .agents/ or .agents/skills/ is NOT pruned on a claude-only run failure."""
    empty_agents_skills = temp_git_repo / ".agents" / "skills"
    empty_agents_skills.mkdir(parents=True)

    with patch.object(init, "stage_signoff_files", side_effect=RuntimeError("forced post-scaffold failure")):
        with pytest.raises(RuntimeError, match="forced post-scaffold failure"):
            init.run_init(
                repo_root=temp_git_repo,
                skip_ruleset=True,
                non_interactive=True,
                skill_source=SKILL_SRC,
                skill_target="claude",
            )

    assert empty_agents_skills.is_dir()
    assert (temp_git_repo / ".agents").is_dir()
    assert not (temp_git_repo / ".claude").exists()


def test_rollback_preserves_preexisting_empty_ancestor_dirs_agents_to_claude(temp_git_repo):
    """Empty pre-existing .claude/ is NOT pruned on an agents-only run failure."""
    empty_claude_skills = temp_git_repo / ".claude" / "skills"
    empty_claude_skills.mkdir(parents=True)

    with patch.object(init, "stage_signoff_files", side_effect=RuntimeError("forced post-scaffold failure")):
        with pytest.raises(RuntimeError, match="forced post-scaffold failure"):
            init.run_init(
                repo_root=temp_git_repo,
                skip_ruleset=True,
                non_interactive=True,
                skill_source=SKILL_SRC,
                skill_target="agents",
            )

    assert empty_claude_skills.is_dir()
    assert (temp_git_repo / ".claude").is_dir()
    assert not (temp_git_repo / ".agents").exists()


def test_rollback_preexisting_skill_destination_unstamped_install(temp_git_repo):
    """Commit an unstamped install, force failure after vendor_skill(), verify pristine restore including empty dirs."""
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    shutil.copytree(SKILL_SRC, dest)
    (dest / init.VENDOR_STAMP_FILENAME).unlink(missing_ok=True)
    subprocess.run(["git", "add", ".claude/skills/git-signoff"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Commit unstamped skill"], cwd=temp_git_repo, check=True)

    # Add empty nested directory inside dest (invisible to git, but pre-existing on disk)
    nested_empty = dest / "nested" / "local-empty"
    nested_empty.mkdir(parents=True)

    before_snapshot = _dir_snapshot(dest)
    assert "nested/local-empty" in before_snapshot

    with patch.object(init, "stage_signoff_files", side_effect=RuntimeError("forced failure after vendoring")):
        with pytest.raises(RuntimeError, match="forced failure after vendoring"):
            init.run_init(
                repo_root=temp_git_repo,
                skip_ruleset=True,
                non_interactive=True,
                skill_source=SKILL_SRC,
                skill_target="claude",
            )

    after_snapshot = _dir_snapshot(dest)
    assert after_snapshot == before_snapshot
    assert nested_empty.is_dir()
    status = subprocess.check_output(
        ["git", "status", "--porcelain", "--ignored", "--untracked-files=all", "--", ".claude/skills/git-signoff"],
        cwd=temp_git_repo,
        text=True,
    )
    assert status.strip() == ""


def test_rollback_preexisting_skill_destination_ignored_files(temp_git_repo, tmp_path):
    """Custom skill source with payload.jsonl, .gitignore with *.jsonl, verify rollback clears ignored files."""
    custom_src = tmp_path / "custom_skill"
    shutil.copytree(SKILL_SRC, custom_src)
    (custom_src / "payload.jsonl").write_bytes(b'{"key": "value"}\n')

    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text("# prior install\n", encoding="utf-8")
    gitignore = temp_git_repo / ".gitignore"
    gitignore.write_text("*.jsonl\n", encoding="utf-8")
    subprocess.run(["git", "add", ".claude/skills/git-signoff", ".gitignore"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Commit prior install and gitignore"], cwd=temp_git_repo, check=True)

    empty_sub = dest / "empty_dir"
    empty_sub.mkdir()

    before_snapshot = _dir_snapshot(dest)
    assert "empty_dir" in before_snapshot

    with patch.object(init, "stage_signoff_files", side_effect=RuntimeError("forced failure after vendoring")):
        with pytest.raises(RuntimeError, match="forced failure after vendoring"):
            init.run_init(
                repo_root=temp_git_repo,
                skip_ruleset=True,
                non_interactive=True,
                skill_source=custom_src,
                skill_target="claude",
            )

    after_snapshot = _dir_snapshot(dest)
    assert after_snapshot == before_snapshot
    assert empty_sub.is_dir()
    status = subprocess.check_output(
        ["git", "status", "--porcelain", "--ignored", "--untracked-files=all", "--", ".claude/skills/git-signoff"],
        cwd=temp_git_repo,
        text=True,
    )
    assert status.strip() == ""


def test_normalize_skill_destinations_symlink_cross_candidate(temp_git_repo):
    """With .agents/skills/git-signoff symlinked to .claude/skills/git-signoff,
    vendor_skill(destinations=[agents]) must raise the Policy A symlink refusal
    and .claude/skills/git-signoff must be byte-for-byte untouched."""
    claude = temp_git_repo / ".claude" / "skills" / "git-signoff"
    claude.mkdir(parents=True)
    (claude / "SKILL.md").write_text("# original claude skill", encoding="utf-8")
    (claude / "extra.txt").write_text("original content", encoding="utf-8")
    claude_snapshot = _dir_snapshot(claude)

    agents = temp_git_repo / ".agents" / "skills" / "git-signoff"
    agents.parent.mkdir(parents=True, exist_ok=True)
    agents.symlink_to(claude)

    with pytest.raises(RuntimeError, match=r"Destination .agents/skills/git-signoff is a symbolic link"):
        init.vendor_skill(temp_git_repo, source=SKILL_SRC, destinations=[agents])

    assert _dir_snapshot(claude) == claude_snapshot


def test_vendor_skill_clones_pinned_ref_multi_destination_single_clone(temp_git_repo):
    """Multi-destination vendor_skill executes exactly one git clone call."""
    import shutil as _shutil

    clone_cmds = []
    fake_sha = "e" * 40

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["git", "clone"]:
            clone_cmds.append(cmd)
            _shutil.copytree(SKILL_SRC, Path(cmd[-1]) / "skills" / "git-signoff")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:2] == ["git", "-C"] and "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=fake_sha + "\n", stderr="")
        if cmd[:2] == ["git", "check-ignore"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
        if cmd[:2] == ["git", "ls-files"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected subprocess call: {cmd}")

    claude = temp_git_repo / ".claude" / "skills" / "git-signoff"
    agents = temp_git_repo / ".agents" / "skills" / "git-signoff"

    with patch.object(init.subprocess, "run", side_effect=fake_run):
        ret = init.vendor_skill(temp_git_repo, destinations=[claude, agents])

    assert ret == claude
    assert len(clone_cmds) == 1
    for dest in (claude, agents):
        stamp = (dest / init.VENDOR_STAMP_FILENAME).read_text(encoding="utf-8")
        assert f"ref: {init.SKILL_SOURCE_REF}" in stamp
        assert f"commit: {fake_sha}" in stamp
        assert f"source: {init.SKILL_SOURCE_REPO}" in stamp


def test_rollback_when_snapshotting_raises_permission_error(temp_git_repo):
    """If preexisting_skill_dirs snapshot raises PermissionError, rollback cleans up setup branch."""
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    shutil.copytree(SKILL_SRC, dest)
    subprocess.run(["git", "add", ".claude/skills/git-signoff"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Commit tracked skill"], cwd=temp_git_repo, check=True)

    # Untracked empty directory inside pre-existing destination
    (dest / "preexisting-empty").mkdir()

    orig_branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=temp_git_repo, text=True).strip()
    before_snapshot = _dir_snapshot(dest)
    assert "preexisting-empty" in before_snapshot

    orig_rglob = Path.rglob

    def guarded_rglob(self, pattern, *args, **kwargs):
        if ".claude" in self.parts and "git-signoff" in self.parts:
            raise PermissionError("Simulated permission error scanning directory")
        return orig_rglob(self, pattern, *args, **kwargs)

    with patch.object(Path, "rglob", side_effect=guarded_rglob, autospec=True):
        with pytest.raises(PermissionError, match="Simulated permission error scanning directory"):
            init.run_init(
                repo_root=temp_git_repo,
                skip_ruleset=True,
                non_interactive=True,
                skill_source=SKILL_SRC,
                skill_target="claude",
            )

    curr_branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=temp_git_repo, text=True).strip()
    assert curr_branch == orig_branch

    branches = subprocess.check_output(["git", "branch"], cwd=temp_git_repo, text=True)
    assert "git-signoff/init" not in branches

    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status.strip() == ""
    assert _dir_snapshot(dest) == before_snapshot


def test_rollback_returns_and_reports_incomplete_recovery(temp_git_repo, capsys):
    empty_src = temp_git_repo.parent / "not-a-skill-rollback-report"
    empty_src.mkdir()

    with patch.object(init, "_rollback_scaffold", return_value=["sentinel restore failure"]):
        with pytest.raises(RuntimeError, match="does not contain SKILL.md"):
            init.run_init(
                repo_root=temp_git_repo,
                skip_ruleset=True,
                non_interactive=True,
                skill_source=empty_src,
                skill_target="claude",
            )

    err = capsys.readouterr().err
    assert "Rollback incomplete" in err
    assert "sentinel restore failure" in err
    assert "repository restored" not in err


def test_rollback_collects_git_invocation_errors(temp_git_repo):
    subprocess.run(["git", "checkout", "-b", "git-signoff/init"], cwd=temp_git_repo, check=True)
    original_run = init.subprocess.run

    def fail_restore(cmd, *args, **kwargs):
        if cmd == ["git", "checkout", "main"]:
            raise OSError("simulated git execution failure")
        return original_run(cmd, *args, **kwargs)

    with patch.object(init.subprocess, "run", side_effect=fail_restore):
        failures = init._rollback_scaffold(
            temp_git_repo,
            original_branch="main",
            target_branch="git-signoff/init",
            scaffold_paths=[temp_git_repo / "README.md"],
            preexisting={temp_git_repo / "README.md"},
            scaffold_started=False,
        )

    assert any("restore branch main: simulated git execution failure" in failure for failure in failures)
    assert any("delete abandoned branch git-signoff/init" in failure for failure in failures)

    subprocess.run(["git", "checkout", "main"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "branch", "-D", "git-signoff/init"], cwd=temp_git_repo, check=True)


def test_allow_dirty_untracked_destination_is_rejected_before_mutation(temp_git_repo):
    """--allow-dirty never admits untracked state under a managed destination."""
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text("# untracked skill\n", encoding="utf-8")
    (dest / "specs").mkdir()
    (dest / "specs" / "gsa-core.md").write_text("# spec\n", encoding="utf-8")
    (dest / "profiles").mkdir()
    (dest / "profiles" / "custom.md").write_text("# profile\n", encoding="utf-8")

    orig_branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=temp_git_repo, text=True).strip()

    before_snapshot = _dir_snapshot(dest)
    with pytest.raises(RuntimeError, match="Managed scaffold paths contain uncommitted"):
        init.run_init(
            repo_root=temp_git_repo,
            skip_ruleset=True,
            non_interactive=True,
            skill_source=SKILL_SRC,
            skill_target="claude",
            allow_dirty=True,
        )

    curr_branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=temp_git_repo, text=True).strip()
    assert curr_branch == orig_branch

    branches = subprocess.check_output(["git", "branch"], cwd=temp_git_repo, text=True)
    assert "git-signoff/init" not in branches

    assert _dir_snapshot(dest) == before_snapshot


def test_normalize_skill_destinations_rejects_relative_path(temp_git_repo):
    """_normalize_skill_destinations enforces that destinations are absolute candidate paths rooted at repo_root."""
    rel_path = Path(".claude/skills/git-signoff")
    with pytest.raises(ValueError, match="is not a valid candidate within"):
        init._normalize_skill_destinations(temp_git_repo, [rel_path])


def test_rollback_pre_scaffold_failure_preserves_destination_and_restores_branch(temp_git_repo):
    """Failure before scaffolding begins (e.g. profile detection) skips scaffold rollback and restores branch."""
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    shutil.copytree(SKILL_SRC, dest)
    subprocess.run(["git", "add", ".claude/skills/git-signoff"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Commit tracked skill"], cwd=temp_git_repo, check=True)

    # Add untracked empty subdirectory
    (dest / "nested-empty").mkdir()

    orig_branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=temp_git_repo, text=True).strip()
    before_snapshot = _dir_snapshot(dest)
    assert "nested-empty" in before_snapshot

    with patch.object(init, "detect_recommended_profile", side_effect=RuntimeError("sentinel profile error")):
        with pytest.raises(RuntimeError, match="sentinel profile error"):
            init.run_init(
                repo_root=temp_git_repo,
                skip_ruleset=True,
                non_interactive=True,
                skill_source=SKILL_SRC,
                skill_target="claude",
            )

    curr_branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=temp_git_repo, text=True).strip()
    assert curr_branch == orig_branch

    branches = subprocess.check_output(["git", "branch"], cwd=temp_git_repo, text=True)
    assert "git-signoff/init" not in branches

    # Destination snapshot, including untracked empty directory, is completely unchanged
    assert _dir_snapshot(dest) == before_snapshot

    # No scaffold files or directories created
    assert not (temp_git_repo / ".github" / "workflows" / "git-signoff.yml").exists()
    assert not (temp_git_repo / ".git-signoff" / "profile.md").exists()

    # Scoped and repository-wide git status are clean
    status_scoped = subprocess.check_output(
        ["git", "status", "--porcelain", "--ignored", "--untracked-files=all", "--", ".claude/skills/git-signoff"],
        cwd=temp_git_repo,
        text=True,
    )
    assert status_scoped.strip() == ""

    status_repo = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status_repo.strip() == ""

# 6. Single-destination auto-detection hint
def test_single_destination_hint_auto_claude_only(tmp_path):
    claude = tmp_path / ".claude" / "skills" / "git-signoff"
    hint = init.single_destination_hint(tmp_path, [claude], "auto")
    assert hint is not None
    assert ".claude/skills/git-signoff" in hint
    assert ".agents/skills/git-signoff" in hint
    assert "--skill-target agents" in hint


def test_single_destination_hint_auto_agents_only(tmp_path):
    agents = tmp_path / ".agents" / "skills" / "git-signoff"
    hint = init.single_destination_hint(tmp_path, [agents], "auto")
    assert hint is not None
    assert "--skill-target claude" in hint


def test_single_destination_hint_silent_when_both_or_explicit(tmp_path):
    claude = tmp_path / ".claude" / "skills" / "git-signoff"
    agents = tmp_path / ".agents" / "skills" / "git-signoff"
    assert init.single_destination_hint(tmp_path, [claude, agents], "auto") is None
    # An explicit choice is the user's decision; no hint second-guesses it.
    assert init.single_destination_hint(tmp_path, [claude], "claude") is None
    assert init.single_destination_hint(tmp_path, [agents], "agents") is None


# --- Greenfield Onboarding & Policy A Hardening Tests ---

def test_unborn_repo_auto_commit(tmp_path):
    repo_dir = tmp_path / "unborn_auto_commit"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Configured Author"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "author@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example-org/unborn-test.git"], cwd=repo_dir, check=True)

    res = init.run_init(
        repo_root=repo_dir,
        non_interactive=True,
        skill_source=SKILL_SRC,
        skip_ruleset=True,
    )
    assert res.success is True
    assert res.branch == "git-signoff/init"

    # Main branch should now have the initial empty commit with configured author preserved
    main_commits = subprocess.check_output(["git", "log", "main", "--oneline"], cwd=repo_dir, text=True).splitlines()
    assert len(main_commits) == 1
    assert "chore: initialize main" in main_commits[0]
    main_author = subprocess.check_output(["git", "log", "main", "-1", "--format=%an <%ae>"], cwd=repo_dir, text=True).strip()
    assert main_author == "Configured Author <author@example.com>"

    # git-signoff/init should have 2 commits: initial commit + scaffold commit with configured author
    branch_commits = subprocess.check_output(["git", "log", "git-signoff/init", "--oneline"], cwd=repo_dir, text=True).splitlines()
    assert len(branch_commits) == 2
    assert "chore: scaffold git signoff attestation" in branch_commits[0]
    branch_author = subprocess.check_output(["git", "log", "git-signoff/init", "-1", "--format=%an <%ae>"], cwd=repo_dir, text=True).strip()
    assert branch_author == "Configured Author <author@example.com>"


def test_unborn_repo_fallback_to_signoff_bot_when_identity_unset(tmp_path, monkeypatch):
    repo_dir = tmp_path / "unborn_unset_identity"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example-org/unborn-fallback.git"], cwd=repo_dir, check=True)

    # Clean git identity env to simulate unconfigured container/CI
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
    monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
    monkeypatch.delenv("GIT_COMMITTER_NAME", raising=False)
    monkeypatch.delenv("GIT_COMMITTER_EMAIL", raising=False)

    res = init.run_init(
        repo_root=repo_dir,
        non_interactive=True,
        skill_source=SKILL_SRC,
        skip_ruleset=True,
    )
    assert res.success is True

    main_author = subprocess.check_output(["git", "log", "main", "-1", "--format=%an <%ae>"], cwd=repo_dir, text=True).strip()
    assert main_author == "Signoff Bot <signoff@example.com>"

    branch_author = subprocess.check_output(["git", "log", "git-signoff/init", "-1", "--format=%an <%ae>"], cwd=repo_dir, text=True).strip()
    assert branch_author == "Signoff Bot <signoff@example.com>"


@pytest.mark.parametrize("allow_dirty", [False, True])
def test_unborn_repo_with_staged_changes_fails(tmp_path, allow_dirty):
    repo_dir = tmp_path / f"unborn_staged_{allow_dirty}"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    (repo_dir / "unreviewed.txt").write_text("unreviewed")
    subprocess.run(["git", "add", "unreviewed.txt"], cwd=repo_dir, check=True)

    with pytest.raises(RuntimeError, match="staged changes"):
        init.run_init(
            repo_root=repo_dir,
            non_interactive=True,
            skill_source=SKILL_SRC,
            skip_ruleset=True,
            allow_dirty=allow_dirty,
        )


def test_unborn_repo_rollback_on_failure(tmp_path):
    repo_dir = tmp_path / "unborn_rollback"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    bad_skill_src = tmp_path / "nonexistent_skills_dir"

    with pytest.raises(RuntimeError):
        init.run_init(
            repo_root=repo_dir,
            non_interactive=True,
            skill_source=bad_skill_src,
            skip_ruleset=True,
        )

    # Branch git-signoff/init should be cleaned up
    branches = subprocess.check_output(["git", "branch", "--list"], cwd=repo_dir, text=True)
    assert "git-signoff/init" not in branches

    # A failed run leaves the repository exactly as found: still unborn on main,
    # with init's bootstrap commit undone rather than left behind.
    head_branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=repo_dir, text=True).strip()
    assert head_branch == "main"
    assert subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=repo_dir, capture_output=True).returncode != 0
    assert branches.strip() == ""
    assert not (repo_dir / ".github").exists()
    assert not (repo_dir / ".git-signoff").exists()
    assert not (repo_dir / ".claude").exists()
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo_dir, text=True)
    assert status.strip() == ""


@pytest.mark.parametrize("benign_name", [".DS_Store", "Thumbs.db", "desktop.ini"])
def test_policy_a_ignores_benign_metadata(temp_git_repo, benign_name):
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / benign_name).write_bytes(b"\x00\x00\x00\x01")
    (temp_git_repo / ".gitignore").write_text(f"{benign_name}\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", f"ignore {benign_name}"], cwd=temp_git_repo, check=True)

    # Should not raise Policy A error
    init.validate_policy_a(dest, temp_git_repo, allow_dirty=False)


def test_policy_a_benign_metadata_with_real_ignored_file_fails(temp_git_repo):
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / ".DS_Store").write_bytes(b"\x00\x00\x00\x01")
    (dest / "secret.key").write_text("secret")
    (temp_git_repo / ".gitignore").write_text(".DS_Store\n*.key\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "ignore files"], cwd=temp_git_repo, check=True)

    with pytest.raises(RuntimeError) as exc_info:
        init.validate_policy_a(dest, temp_git_repo, allow_dirty=False)
    err = str(exc_info.value)
    assert 'rm -f ".claude/skills/git-signoff/secret.key"' in err
    assert ".DS_Store" not in err


def test_policy_a_diagnostic_exact_path(temp_git_repo):
    dest = temp_git_repo / ".claude" / "skills" / "git-signoff"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "ignored_file.log").write_text("log content")
    (temp_git_repo / ".gitignore").write_text("*.log\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "ignore logs"], cwd=temp_git_repo, check=True)

    with pytest.raises(RuntimeError) as exc_info:
        init.validate_policy_a(dest, temp_git_repo, allow_dirty=False)
    err = str(exc_info.value)
    assert 'rm -f ".claude/skills/git-signoff/ignored_file.log"' in err
    assert "--allow-dirty" not in err


@pytest.mark.parametrize("marker", [".gemini", ".codex", ".opencode"])
def test_tier2_markers_gemini_codex_opencode(tmp_path, marker):
    repo = tmp_path / f"repo_{marker.strip('.')}"
    repo.mkdir()
    (repo / marker).mkdir()
    dest = init.detect_skill_destinations(repo)
    assert dest == [repo / ".agents" / "skills" / "git-signoff"]


def test_tier2_marker_gemini_md(tmp_path):
    repo = tmp_path / "repo_gemini_md"
    repo.mkdir()
    (repo / "GEMINI.md").write_text("# Gemini Guide\n")
    dest = init.detect_skill_destinations(repo)
    assert dest == [repo / ".agents" / "skills" / "git-signoff"]


def test_no_remote_next_steps(tmp_path, monkeypatch, capsys):
    repo_dir = tmp_path / "local_only"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Local\n")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo_dir, check=True)

    monkeypatch.chdir(repo_dir)
    with patch.object(sys, "argv", ["init.py", "--non-interactive", "--skill-source", str(SKILL_SRC), "--skip-ruleset"]):
        init.main()

    out = capsys.readouterr().out
    assert "git remote add origin" in out


def test_with_remote_next_steps(tmp_path, monkeypatch, capsys):
    repo_dir = tmp_path / "with_remote"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example-org/with-remote.git"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Remote\n")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo_dir, check=True)

    monkeypatch.chdir(repo_dir)
    with patch.object(sys, "argv", ["init.py", "--non-interactive", "--skill-source", str(SKILL_SRC), "--skip-ruleset"]):
        init.main()

    out = capsys.readouterr().out
    assert "git push -u origin git-signoff/init" in out
    assert "git remote add origin" not in out




# --- Regression: detached-HEAD rollback restores the exact original commit ---

def test_rollback_detached_head_restores_original_commit(temp_git_repo):
    """A run started from a detached HEAD that fails after branch creation must
    re-detach at the user's original commit, not at the base branch's tip."""
    first = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=temp_git_repo, text=True).strip()
    (temp_git_repo / "second.txt").write_text("second\n", encoding="utf-8")
    subprocess.run(["git", "add", "second.txt"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "second"], cwd=temp_git_repo, check=True, capture_output=True)
    second = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=temp_git_repo, text=True).strip()
    assert first != second

    subprocess.run(["git", "checkout", "--detach", first], cwd=temp_git_repo, check=True, capture_output=True)
    assert subprocess.check_output(["git", "branch", "--show-current"], cwd=temp_git_repo, text=True).strip() == ""

    empty_src = temp_git_repo.parent / "not-a-skill-detached"
    empty_src.mkdir()
    with pytest.raises(RuntimeError, match="does not contain SKILL.md"):
        init.run_init(
            repo_root=temp_git_repo,
            branch="git-signoff/init",
            skip_ruleset=True,
            non_interactive=True,
            skill_source=empty_src,
        )

    # Still detached, at exactly the original commit; setup branch gone.
    assert subprocess.check_output(["git", "branch", "--show-current"], cwd=temp_git_repo, text=True).strip() == ""
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=temp_git_repo, text=True).strip()
    assert head == first
    branches = subprocess.check_output(["git", "branch"], cwd=temp_git_repo, text=True)
    assert "git-signoff/init" not in branches
    assert not (temp_git_repo / "second.txt").exists()
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status.strip() == ""


# --- Regression: unborn repository must stay unborn when init fails ---

def _is_unborn(repo_dir: Path) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=repo_dir, capture_output=True).returncode != 0


def test_unborn_repo_guard_failure_leaves_repo_unborn(tmp_path):
    """The clean-tree guard must run before any bootstrap commit is created, so a
    guard failure on an unborn repo with files leaves the repo exactly as found."""
    repo_dir = tmp_path / "unborn_guard"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    (repo_dir / "notes.txt").write_text("unreviewed\n", encoding="utf-8")
    assert _is_unborn(repo_dir)

    with pytest.raises(RuntimeError, match="uncommitted changes"):
        init.run_init(
            repo_root=repo_dir,
            non_interactive=True,
            skill_source=SKILL_SRC,
            skip_ruleset=True,
        )

    assert _is_unborn(repo_dir), "guard failure must not leave a bootstrap commit behind"
    assert subprocess.check_output(["git", "branch", "--show-current"], cwd=repo_dir, text=True).strip() == "main"
    assert subprocess.check_output(["git", "branch", "--list"], cwd=repo_dir, text=True).strip() == ""
    assert (repo_dir / "notes.txt").read_text(encoding="utf-8") == "unreviewed\n"
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo_dir, text=True)
    assert status.strip() == "?? notes.txt"


# --- Regression: writers must never follow symlinks out of the repository ---

def test_inject_readme_badge_refuses_symlinked_readme(temp_git_repo, tmp_path):
    external = tmp_path / "external_readme.md"
    external.write_text("# External\n", encoding="utf-8")
    readme = temp_git_repo / "README.md"
    readme.unlink()
    readme.symlink_to(external)

    with pytest.raises(RuntimeError, match=r"README.md is a symbolic link"):
        init.inject_readme_badge(temp_git_repo, "org/proj")
    assert external.read_text(encoding="utf-8") == "# External\n"
    assert readme.is_symlink()


def test_inject_readme_badge_refuses_dangling_symlinked_readme(temp_git_repo, tmp_path):
    external = tmp_path / "does_not_exist_yet.md"
    readme = temp_git_repo / "README.md"
    readme.unlink()
    readme.symlink_to(external)

    with pytest.raises(RuntimeError, match=r"README.md is a symbolic link"):
        init.inject_readme_badge(temp_git_repo, "org/proj")
    assert not external.exists(), "must not create a file outside the repository"


def test_scaffold_workflow_refuses_symlinked_parent(temp_git_repo, tmp_path):
    external = tmp_path / "external_workflows"
    external.mkdir()
    (temp_git_repo / ".github").mkdir()
    (temp_git_repo / ".github" / "workflows").symlink_to(external)

    with pytest.raises(RuntimeError, match=r"\.github/workflows is a symbolic link"):
        init.scaffold_workflow(temp_git_repo, default_branch="main")
    assert list(external.iterdir()) == []


def test_scaffold_profile_and_ruleset_refuse_symlinked_signoff_dir(temp_git_repo, tmp_path):
    external = tmp_path / "external_signoff"
    external.mkdir()
    (temp_git_repo / ".git-signoff").symlink_to(external)

    with pytest.raises(RuntimeError, match=r"\.git-signoff is a symbolic link"):
        init.scaffold_profile(temp_git_repo, profile_id="software-general")
    with pytest.raises(RuntimeError, match=r"\.git-signoff is a symbolic link"):
        init.setup_ruleset(temp_git_repo, slug=None)
    assert list(external.iterdir()) == []


def test_run_init_refuses_symlinked_readme_before_mutation(temp_git_repo, tmp_path):
    """A committed symlink README.md must abort before any branch or write, and
    the symlink target outside the repo must be untouched."""
    external = tmp_path / "external_readme.md"
    external.write_text("# External\n", encoding="utf-8")
    readme = temp_git_repo / "README.md"
    readme.unlink()
    readme.symlink_to(external)
    subprocess.run(["git", "add", "README.md"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "symlink readme"], cwd=temp_git_repo, check=True, capture_output=True)

    with pytest.raises(RuntimeError, match=r"README.md is a symbolic link"):
        init.run_init(
            repo_root=temp_git_repo,
            slug="org/proj",
            branch="git-signoff/init",
            skip_ruleset=True,
            non_interactive=True,
            skill_source=SKILL_SRC,
        )

    assert external.read_text(encoding="utf-8") == "# External\n"
    assert readme.is_symlink()
    assert subprocess.check_output(["git", "branch", "--show-current"], cwd=temp_git_repo, text=True).strip() == "main"
    assert "git-signoff/init" not in subprocess.check_output(["git", "branch"], cwd=temp_git_repo, text=True)
    assert not (temp_git_repo / ".github").exists()
    assert not (temp_git_repo / ".git-signoff").exists()
    assert not (temp_git_repo / ".claude").exists()
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status.strip() == ""


def test_rollback_prune_does_not_follow_symlinked_dir(temp_git_repo, tmp_path):
    """Rollback pruning must leave a user-made symlinked directory (and its
    external target) alone instead of traversing or reporting it."""
    external = tmp_path / "external_signoff_dir"
    external.mkdir()
    link = temp_git_repo / ".git-signoff"
    link.symlink_to(external)
    subprocess.run(["git", "branch", "git-signoff/init"], cwd=temp_git_repo, check=True)

    failures = init._rollback_scaffold(
        temp_git_repo,
        original_branch="main",
        target_branch="git-signoff/init",
        scaffold_paths=[temp_git_repo / ".git-signoff" / "profile.md"],
        preexisting=set(),
        preexisting_dirs=set(),
        scaffold_started=True,
    )

    assert external.is_dir()
    assert link.is_symlink()
    assert not any(failure.startswith("prune") for failure in failures), failures


# --- Regression: benign metadata allowance must hold in the real flow ---

def _commit_prior_skill_install(repo_dir: Path, benign_name: str, *, ignore: bool) -> Path:
    dest = repo_dir / ".claude" / "skills" / "git-signoff"
    shutil.copytree(SKILL_SRC, dest)
    subprocess.run(["git", "add", ".claude/skills/git-signoff"], cwd=repo_dir, check=True)
    if ignore:
        (repo_dir / ".gitignore").write_text(f"{benign_name}\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "prior install"], cwd=repo_dir, check=True, capture_output=True)
    (dest / benign_name).write_bytes(b"\x00\x00\x00\x01")
    return dest


@pytest.mark.parametrize("benign_name", sorted(init.BENIGN_METADATA_FILES))
def test_end_to_end_tolerates_ignored_benign_metadata_in_skill_destination(temp_git_repo, benign_name):
    """A git-ignored .DS_Store (etc.) inside an existing skill destination must
    not abort init: the benign allowance applies to the whole pre-flight, not
    only to validate_policy_a."""
    dest = _commit_prior_skill_install(temp_git_repo, benign_name, ignore=True)

    res = init.run_init(
        repo_root=temp_git_repo,
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
        skill_target="claude",
    )
    assert res.success is True
    assert res.branch == "git-signoff/init"
    assert (dest / "SKILL.md").is_file()
    assert (dest / init.VENDOR_STAMP_FILENAME).is_file()
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True)
    assert status.strip() == ""


def test_end_to_end_tolerates_untracked_benign_metadata_with_allow_dirty(temp_git_repo):
    dest = _commit_prior_skill_install(temp_git_repo, ".DS_Store", ignore=False)

    res = init.run_init(
        repo_root=temp_git_repo,
        skip_ruleset=True,
        non_interactive=True,
        skill_source=SKILL_SRC,
        skill_target="claude",
        allow_dirty=True,
    )
    assert res.success is True
    assert (dest / "SKILL.md").is_file()


def test_mutation_boundary_still_rejects_non_benign_ignored_file(temp_git_repo):
    dest = _commit_prior_skill_install(temp_git_repo, ".DS_Store", ignore=True)
    (dest / "secret.key").write_text("secret", encoding="utf-8")
    (temp_git_repo / ".gitignore").write_text(".DS_Store\n*.key\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "ignore keys"], cwd=temp_git_repo, check=True, capture_output=True)

    with pytest.raises(RuntimeError) as exc_info:
        init.ensure_mutation_boundary_clean(temp_git_repo, [dest])
    err = str(exc_info.value)
    assert "secret.key" in err
    assert ".DS_Store" not in err


def test_rollback_after_staging_leaves_index_clean(temp_git_repo):
    """A failure after `git add` (the staged-paths check or the commit itself)
    must not leave index entries pointing at files rollback deleted; the
    repository must read as clean, on its original branch."""
    with patch.object(init, "ensure_only_scaffold_paths_staged", side_effect=RuntimeError("boom after add")):
        with pytest.raises(RuntimeError, match="boom after add"):
            init.run_init(
                repo_root=temp_git_repo,
                branch="git-signoff/init",
                skip_ruleset=True,
                non_interactive=True,
                skill_source=SKILL_SRC,
            )

    current = subprocess.check_output(["git", "branch", "--show-current"], cwd=temp_git_repo, text=True).strip()
    assert current == "main"
    staged = subprocess.check_output(["git", "diff", "--cached", "--name-only"], cwd=temp_git_repo, text=True)
    assert staged.strip() == "", staged
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"], cwd=temp_git_repo, text=True
    )
    assert status.strip() == "", status
    assert not (temp_git_repo / ".claude").exists()
    assert not (temp_git_repo / ".git-signoff").exists()


def test_init_exits_loudly_below_python_floor(tmp_path):
    """The initializer is curl-run under whatever python3 a machine has; below
    the documented floor it must say so, not die on a syntax or type error."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import runpy, sys\n"
        "sys.version_info = (3, 9, 18, 'final', 0)\n"
        "sys.argv = ['init.py', '--help']\n"
        f"runpy.run_path({str(Path(init.__file__).resolve())!r}, run_name='__main__')\n"
    )
    proc = subprocess.run([sys.executable, str(probe)], capture_output=True, text=True)
    assert proc.returncode == 1
    assert "needs Python 3.10 or newer" in proc.stderr
    assert "3.9" in proc.stderr


# --- 2026-09-09 follow-ups: benign metadata in the repo-wide guard, unborn
# non-candidate branch, --verbose ------------------------------------------


def test_clean_tree_guard_tolerates_untracked_os_metadata(temp_git_repo):
    """A non-ignored, untracked .DS_Store at the repository root is not a dirty
    tree: the initializer stages paths by name and can never sweep it into the
    scaffold commit, mirroring the allowance inside skill destinations."""
    (temp_git_repo / ".DS_Store").write_bytes(b"\x00junk")
    (temp_git_repo / "sub").mkdir()
    (temp_git_repo / "sub" / "Thumbs.db").write_bytes(b"\x00junk")
    init.ensure_clean_working_tree(temp_git_repo)  # no raise
    res = init.run_init(repo_root=temp_git_repo, non_interactive=True, skill_source=SKILL_SRC, skip_ruleset=True)
    assert res.success
    staged = subprocess.check_output(["git", "show", "--name-only", "--format=", "HEAD"], cwd=temp_git_repo, text=True)
    assert ".DS_Store" not in staged and "Thumbs.db" not in staged
    assert (temp_git_repo / ".DS_Store").exists()  # left alone


def test_clean_tree_guard_still_refuses_real_untracked_and_modified_files(temp_git_repo):
    (temp_git_repo / "notes.txt").write_text("work in progress\n")
    with pytest.raises(RuntimeError, match=r"uncommitted changes[\s\S]*notes\.txt"):
        init.ensure_clean_working_tree(temp_git_repo)
    (temp_git_repo / "notes.txt").unlink()
    # a *modified* tracked file named like OS metadata is never benign
    (temp_git_repo / ".DS_Store").write_bytes(b"tracked")
    subprocess.run(["git", "add", ".DS_Store"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-qm", "track metadata"], cwd=temp_git_repo, check=True)
    (temp_git_repo / ".DS_Store").write_bytes(b"changed")
    with pytest.raises(RuntimeError, match=r"uncommitted changes[\s\S]*\.DS_Store"):
        init.ensure_clean_working_tree(temp_git_repo)


def test_unborn_repo_on_non_candidate_branch_bootstraps_that_branch(tmp_path):
    """An unborn repository whose HEAD names a branch that is not a default-branch
    candidate (not main/master/trunk/...) is bootstrapped on that branch: the
    empty initial commit lands there and the setup branch is cut from it."""
    repo_dir = tmp_path / "unborn_custom"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "feature-x"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Author"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "author@example.com"], cwd=repo_dir, check=True)

    ctx = init.detect_git_context(repo_dir)
    assert ctx.is_unborn and ctx.current_branch == "feature-x" and ctx.default_branch == "feature-x"

    res = init.run_init(repo_root=repo_dir, non_interactive=True, skill_source=SKILL_SRC, skip_ruleset=True)
    assert res.success and res.branch == "git-signoff/init"
    base_commits = subprocess.check_output(["git", "log", "feature-x", "--oneline"], cwd=repo_dir, text=True).splitlines()
    assert len(base_commits) == 1 and "chore: initialize feature-x" in base_commits[0]
    branch_commits = subprocess.check_output(["git", "log", "git-signoff/init", "--oneline"], cwd=repo_dir, text=True).splitlines()
    assert len(branch_commits) == 2
    assert not subprocess.run(["git", "rev-parse", "-q", "--verify", "main"], cwd=repo_dir, capture_output=True).returncode == 0
    workflow = (repo_dir / ".github" / "workflows" / "git-signoff.yml").read_text(encoding="utf-8")
    assert 'branches: [ "feature-x" ]' in workflow


def test_unborn_repo_on_non_candidate_branch_rolls_back_to_unborn(tmp_path, monkeypatch):
    repo_dir = tmp_path / "unborn_custom_rollback"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "feature-x"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Author"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "author@example.com"], cwd=repo_dir, check=True)

    def boom(*args, **kwargs):
        raise RuntimeError("simulated vendor failure")

    monkeypatch.setattr(init, "vendor_skill", boom)
    with pytest.raises(RuntimeError, match="simulated vendor failure"):
        init.run_init(repo_root=repo_dir, non_interactive=True, skill_source=SKILL_SRC, skip_ruleset=True)
    assert subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=repo_dir, capture_output=True).returncode != 0
    assert subprocess.check_output(["git", "symbolic-ref", "--short", "HEAD"], cwd=repo_dir, text=True).strip() == "feature-x"
    assert not (repo_dir / ".git-signoff").exists()


def test_main_verbose_prints_exception_type_and_traceback(temp_git_repo, monkeypatch, capsys):
    (temp_git_repo / "dirty.txt").write_text("x\n")
    monkeypatch.chdir(temp_git_repo)
    monkeypatch.setattr(sys, "argv", ["init.py", "--non-interactive", "--skip-ruleset", "--skill-source", str(SKILL_SRC)])
    assert init.main() == 1
    err = capsys.readouterr().err
    assert "Error during initialization" in err and "dirty.txt" in err
    assert "Re-run with --verbose" in err and "Traceback" not in err

    monkeypatch.setattr(sys, "argv", ["init.py", "--verbose", "--non-interactive", "--skip-ruleset", "--skill-source", str(SKILL_SRC)])
    assert init.main() == 1
    err = capsys.readouterr().err
    assert "builtins.RuntimeError" in err and "Traceback (most recent call last)" in err


def test_setup_ruleset_reports_why_it_fell_back(temp_git_repo, monkeypatch, capsys):
    monkeypatch.setattr(init.shutil, "which", lambda name: None)
    res = init.setup_ruleset(temp_git_repo, slug="org/repo")
    assert res.status == "fallback_manual" and res.rules_url == "https://github.com/org/repo/settings/rules"
    assert "gh CLI is not installed" in capsys.readouterr().err
    res = init.setup_ruleset(temp_git_repo, slug=None)
    assert res.status == "fallback_manual"
    assert "not a GitHub remote" in capsys.readouterr().err
    assert (temp_git_repo / ".git-signoff" / "ruleset.json").is_file()


def test_inject_readme_badge_migrates_legacy_signoff_workflow_url(temp_git_repo):
    """A README badge from an install before the git-signoff rename points at
    workflows/signoff.yml; re-running init rewrites it to git-signoff.yml
    instead of leaving a badge for a workflow file the scaffold no longer writes.
    Its alt text is brought up to the name that workflow now carries."""
    readme = temp_git_repo / "README.md"
    legacy = (
        "# Test Project\r\n\r\n"
        "[![attested by humans](https://github.com/org/my-project/actions/workflows/signoff.yml/badge.svg)]"
        "(https://github.com/org/my-project/actions/workflows/signoff.yml)\r\n\r\nA test repository.\r\n"
    )
    readme.write_bytes(legacy.encode("utf-8"))
    init.inject_readme_badge(temp_git_repo, "org/my-project")
    content = readme.read_bytes()
    assert content == (
        legacy.replace("actions/workflows/signoff.yml", "actions/workflows/git-signoff.yml")
        .replace("[![attested by humans]", "[![git-signoff]")
        .encode("utf-8")
    )
    assert content.count(b"badge.svg") == 1
    assert b"\r\n" in content  # line endings preserved


@pytest.mark.parametrize("name", ["signed off by humans", "attested by humans"])
def test_inject_readme_badge_does_not_duplicate_a_hand_written_legacy_mention(temp_git_repo, name):
    """Under either earlier badge phrase (through init-v10 and early init-v11)."""
    readme = temp_git_repo / "README.md"
    before = f"# Test Project\n\nThis repo is {name} (see CI).\n"
    readme.write_text(before, encoding="utf-8")
    init.inject_readme_badge(temp_git_repo, "org/my-project")
    assert readme.read_text(encoding="utf-8") == before


def test_inject_readme_badge_does_not_duplicate_a_custom_badge_with_current_alt(temp_git_repo):
    readme = temp_git_repo / "README.md"
    before = "# Test Project\n\n[![git-signoff](https://img.shields.io/badge/git--signoff-passing-green)](https://example.org)\n"
    readme.write_text(before, encoding="utf-8")
    init.inject_readme_badge(temp_git_repo, "org/my-project")
    assert readme.read_text(encoding="utf-8") == before


def test_inject_readme_badge_still_injects_when_readme_mentions_git_signoff_in_prose(temp_git_repo):
    """Adopters who mention `/git-signoff` or `git-signoff` in prose still get the badge."""
    readme = temp_git_repo / "README.md"
    readme.write_text("# Test Project\n\nRun `/git-signoff` before merging.\n", encoding="utf-8")
    init.inject_readme_badge(temp_git_repo, "org/my-project")
    content = readme.read_text(encoding="utf-8")
    assert content.startswith("# Test Project\n\n[![git-signoff](https://github.com/org/my-project/actions/workflows/git-signoff.yml/badge.svg)]")


# --- the name of the badge ("git-signoff", init-v11) ---------------------------
#
# The badge image is GitHub's rendering of the workflow's `name:`. One name
# serves both interview settings (`optional` and `required`) without claiming
# more than the check establishes.

OLD_BADGE = (
    "[![attested by humans](https://github.com/org/my-project/actions/workflows/git-signoff.yml/badge.svg)]"
    "(https://github.com/org/my-project/actions/workflows/git-signoff.yml)"
)
PRIOR_BADGE = OLD_BADGE.replace("[![attested by humans]", "[![signed off by humans]")
NEW_BADGE = OLD_BADGE.replace("[![attested by humans]", "[![git-signoff]")


def test_the_workflow_and_the_badge_carry_one_name(temp_git_repo):
    """The image shows the workflow's name; the alt text is what a screen
    reader says in its place. They have to say the same thing."""
    workflow = init.scaffold_workflow(temp_git_repo).read_text(encoding="utf-8")
    assert workflow.splitlines()[0] == f"name: {init.BADGE_NAME}"
    init.inject_readme_badge(temp_git_repo, slug="org/my-project")
    assert f"[![{init.BADGE_NAME}](" in (temp_git_repo / "README.md").read_text(encoding="utf-8")
    assert init.BADGE_NAME == "git-signoff"


def test_this_repository_uses_the_name_it_scaffolds():
    """A rename that reaches the template and not this repository's own
    workflow (or the other way round) leaves two names in circulation."""
    root = Path(init.__file__).resolve().parent
    own_workflow = (root / ".github" / "workflows" / "git-signoff.yml").read_text(encoding="utf-8")
    assert own_workflow.splitlines()[0] == f"name: {init.BADGE_NAME}"
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert f"[![{init.BADGE_NAME}](https://github.com/jerrylin96/git-signoff/actions/workflows/git-signoff.yml/badge.svg)" in readme
    for path in ("README.md", "verify/README.md", "verify/action.yml", "site/index.html"):
        text = (root / path).read_text(encoding="utf-8")
        for legacy in init.LEGACY_BADGE_NAMES:
            assert legacy not in text, (path, legacy)


@pytest.mark.parametrize("prior", [OLD_BADGE, PRIOR_BADGE])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_rerun_renames_the_badge_init_wrote_under_an_earlier_name(temp_git_repo, prior, newline):
    readme = temp_git_repo / "README.md"
    before = newline.join(["# Test Project", "", prior, "", "A test repository.", ""])
    readme.write_bytes(before.encode("utf-8"))
    init.inject_readme_badge(temp_git_repo, "org/my-project")
    after = readme.read_bytes()
    assert after == before.replace(prior, NEW_BADGE).encode("utf-8")  # the alt text and nothing else
    init.inject_readme_badge(temp_git_repo, "org/my-project")
    assert readme.read_bytes() == after


def test_a_rerun_renames_the_badge_of_a_repository_that_has_since_moved(temp_git_repo):
    """The badge still points at the old owner; the workflow file in the URL
    is what makes it this check's badge."""
    readme = temp_git_repo / "README.md"
    readme.write_text(f"# Test Project\n\n{OLD_BADGE}\n", encoding="utf-8")
    init.inject_readme_badge(temp_git_repo, "new-owner/renamed")
    assert readme.read_text(encoding="utf-8") == f"# Test Project\n\n{NEW_BADGE}\n"


@pytest.mark.parametrize(
    "line",
    [
        # someone's own alt text on this check's badge
        "[![CI gate](https://github.com/org/my-project/actions/workflows/git-signoff.yml/badge.svg)](https://example.org)",
        # the old words as the alt text of some other image, beside this check's badge
        "[![gate](https://github.com/org/my-project/actions/workflows/git-signoff.yml/badge.svg)](https://example.org) "
        "[![attested by humans](https://example.org/their-own-badge.svg)](https://example.org)",
        "[![gate](https://github.com/org/my-project/actions/workflows/git-signoff.yml/badge.svg)](https://example.org) "
        "[![signed off by humans](https://example.org/their-own-badge.svg)](https://example.org)",
        # the old words in prose, next to this check's badge under another alt text
        "[![gate](https://github.com/org/my-project/actions/workflows/git-signoff.yml/badge.svg)](https://example.org) attested by humans",
    ],
)
def test_a_rerun_rewrites_only_the_alt_text_init_wrote(temp_git_repo, line):
    readme = temp_git_repo / "README.md"
    before = f"# Test Project\n\n{line}\n"
    readme.write_text(before, encoding="utf-8")
    init.inject_readme_badge(temp_git_repo, "org/my-project")
    assert readme.read_text(encoding="utf-8") == before


def test_a_rerun_of_init_renames_the_workflow_and_the_badge_together(temp_git_repo):
    """End to end: an install made under an earlier name, then init run again."""
    _install_a_workflow_from_before_the_option(temp_git_repo)
    readme = temp_git_repo / "README.md"
    readme.write_text(f"# Test Project\n\n{OLD_BADGE}\n\nA test repository.\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=temp_git_repo, check=True)
    subprocess.run(["git", "commit", "-qm", "badge from an earlier init"], cwd=temp_git_repo, check=True)
    _init(temp_git_repo)
    workflow = (temp_git_repo / ".github" / "workflows" / "git-signoff.yml").read_text(encoding="utf-8")
    assert workflow.splitlines()[0] == "name: git-signoff"
    committed = subprocess.check_output(["git", "show", "HEAD:README.md"], cwd=temp_git_repo, text=True)
    assert committed == f"# Test Project\n\n{NEW_BADGE}\n\nA test repository.\n"
    assert subprocess.check_output(["git", "status", "--porcelain"], cwd=temp_git_repo, text=True) == ""


def test_unborn_repo_fallback_ignores_gits_auto_detected_identity(tmp_path, monkeypatch):
    """On a host whose hostname has a domain, git synthesizes `<user>@<host>` and
    `git var GIT_AUTHOR_IDENT` succeeds, so a probe based on it never falls back
    and the bootstrap author depended on the machine. The EMAIL-free auto-detect
    case cannot be forced portably, so this pins the probe itself: with no
    user.name / user.email / GIT_* / EMAIL configured, the fallback fires even
    when `git var` would have reported an identity."""
    repo_dir = tmp_path / "unborn_autodetect"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(var, raising=False)
    env = init._get_commit_env(repo_dir)
    assert env["GIT_AUTHOR_NAME"] == "Signoff Bot" and env["GIT_COMMITTER_EMAIL"] == "signoff@example.com"


def test_commit_env_honors_explicit_identity_sources(tmp_path, monkeypatch):
    repo_dir = tmp_path / "identity_sources"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(var, raising=False)

    # git config: no fallback injected
    subprocess.run(["git", "config", "user.name", "Configured"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "configured@example.com"], cwd=repo_dir, check=True)
    env = init._get_commit_env(repo_dir)
    assert "GIT_AUTHOR_NAME" not in env and "GIT_COMMITTER_EMAIL" not in env

    # name configured but no email anywhere: fallback fills both halves consistently
    subprocess.run(["git", "config", "--unset", "user.email"], cwd=repo_dir, check=True)
    env = init._get_commit_env(repo_dir)
    assert env["GIT_AUTHOR_EMAIL"] == "signoff@example.com" and env["GIT_AUTHOR_NAME"] == "Signoff Bot"

    # EMAIL is an explicit choice git honors; it must not be overridden
    monkeypatch.setenv("EMAIL", "chosen@example.com")
    env = init._get_commit_env(repo_dir)
    assert "GIT_AUTHOR_EMAIL" not in env and "GIT_AUTHOR_NAME" not in env

    # GIT_* variables count as explicit too
    subprocess.run(["git", "config", "--unset", "user.name"], cwd=repo_dir, check=True)
    monkeypatch.delenv("EMAIL")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Env Author")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "env@example.com")
    env = init._get_commit_env(repo_dir)
    assert env["GIT_AUTHOR_NAME"] == "Env Author" and env["GIT_AUTHOR_EMAIL"] == "env@example.com"
    assert env["GIT_COMMITTER_NAME"] == "Signoff Bot"  # committer half had no explicit source


# --- the scaffolded workflow against the action it calls ------------------------


def _action_inputs():
    """Input names and defaults declared by verify/action.yml (read as text: CI installs no YAML parser)."""
    text = (Path(__file__).parent.parent / "verify" / "action.yml").read_text(encoding="utf-8")
    block = text[text.index("\ninputs:\n") : text.index("\nruns:\n")]
    inputs, name = {}, None
    for line in block.splitlines():
        if line.startswith("  ") and not line.startswith("   ") and line.rstrip().endswith(":"):
            name = line.strip()[:-1]
            inputs[name] = None
        elif name and line.strip().startswith("default:"):
            inputs[name] = line.split("default:", 1)[1].strip().strip("'\"")
    return inputs


def test_scaffolded_workflow_passes_only_inputs_the_action_declares(temp_git_repo):
    """GitHub drops an input the action does not declare with a warning nobody
    reads, and the action then runs on its default. For `interview` a renamed
    input would silently ignore `interview: required` and accept skip records;
    for `trusted-branches` it would quietly trust less."""
    init.scaffold_workflow(temp_git_repo, default_branch="main", interview="optional")
    lines = (temp_git_repo / ".github" / "workflows" / "git-signoff.yml").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if "jerrylin96/git-signoff/verify@" in line)
    assert lines[start + 1].strip() == "with:"
    passed = [line.split(":", 1)[0].strip() for line in lines[start + 2 :] if line.startswith(" " * 10)]
    assert passed == ["trusted-branches", "interview"]
    declared = _action_inputs()
    assert set(passed) <= set(declared), declared
    assert declared["interview"] == "optional", "the action defaults to optional"
