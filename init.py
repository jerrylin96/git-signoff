"""Zero-touch repository initializer for /git-signoff (Git Signoff Attestation).

Scaffolds CI workflows, domain interview profiles, the vendored /git-signoff
skill (SKILL.md, attest.py, verify_signoff.py, escrow.py), README badges, and
GitHub ruleset enforcement.

Run it with python3 (3.10 or newer). Python 2 is not guarded: the file uses
f-strings, which Python 2 rejects at compile time before any guard could run,
so the install snippets say `python3` and the message below covers 3.x only.
"""

import sys

if sys.version_info < (3, 10):  # loud, before anything that only runs on newer Pythons
    sys.exit(
        "git-signoff init.py needs Python 3.10 or newer; this is Python %d.%d. "
        "Run it with a newer interpreter, e.g. `python3.10 /tmp/signoff-init.py`." % sys.version_info[:2]
    )

import argparse  # noqa: E402
import copy  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
import webbrowser  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Optional  # noqa: E402

SKILL_DEST_CANDIDATES: tuple[str, ...] = (
    ".claude/skills/git-signoff",
    ".agents/skills/git-signoff",
)

PROFILES: dict[str, str] = {
    "domain-science": """<!-- INTERVIEW-PROFILE:BEGIN (sole customization point — replace only this block) -->
### Interview Profile: domain-science
Profile-ID: domain-science

Domain emphases — weight probes within the universal axes; never remove axes
or lower pass criteria:
- **Unit & dimensional validity:** units, coordinate conventions, and
  physical-constant provenance for every computed quantity the diff touches
  (e.g. hPa vs. Pa, mixing ratio vs. specific humidity, model-level vs.
  pressure-level coordinates).
- **Surrogate vs. ground truth:** where approximations knowingly violate
  exact domain laws (e.g. an ML parameterization that leaks energy or
  moisture); the parameter regimes where the surrogate is valid and what
  detects drift outside them.
- **Numerical stability:** conditioning of the chosen formulation,
  catastrophic cancellation, tolerance and convergence-criterion choices,
  and the regimes (e.g. CFL-limited timesteps, near-saturation moist
  thermodynamics) where the algorithm degrades before it visibly fails.
- **Statistical validity:** sampling assumptions, leakage between
  train/validation/test splits (e.g. temporally or spatially overlapping
  reanalysis periods), and multiple-comparison risks behind any reported
  improvement.
- **Uncertainty quantification:** how uncertainty is estimated and
  propagated into every reported quantity; which error sources the reported
  intervals (e.g. ensemble spread) include and which they silently exclude.
- **Reproducibility:** seeds, environment pinning, and data provenance
  required to regenerate the results the diff claims.
<!-- INTERVIEW-PROFILE:END -->
""",
    "software-general": """<!-- INTERVIEW-PROFILE:BEGIN (sole customization point — replace only this block) -->
### Interview Profile: software-general
Profile-ID: software-general

Domain emphases — weight probes within the universal axes; never remove axes
or lower pass criteria:
- **Efficiency:** algorithmic complexity and hot-path cost of the chosen
  design; what input scale breaks the current approach.
- **Data structures:** invariants of the chosen structures, which operations
  can corrupt them, and why this representation over alternatives.
- **API contracts:** caller-visible behavior changes, error contracts, and
  backward compatibility of interfaces the diff touches.
<!-- INTERVIEW-PROFILE:END -->
""",
}

# The workflow's name is what its badge says. One name serves both interview
# settings (`optional` and `required`) without claiming more than the check
# establishes. Earlier versions used "attested by humans" (through init-v10)
# and "signed off by humans".
BADGE_NAME = "git-signoff"
LEGACY_BADGE_NAMES = ("signed off by humans", "attested by humans")
# The alt text of a badge an earlier init wrote: an earlier name on an image of
# this workflow's badge. Bytes, so a rewrite leaves line endings alone.
_LEGACY_BADGE_ALT = re.compile(
    rb"\[!\[(?:" + b"|".join(re.escape(n.encode("ascii")) for n in LEGACY_BADGE_NAMES) + rb")\]\("
    rb"(?=https://github\.com/[^\s)]+/actions/workflows/git-signoff\.yml/badge\.svg\))"
)

WORKFLOW_TEMPLATE = """name: git-signoff

on:
  pull_request:
  push:
    branches: [ "{default_branch}" ]

permissions:
  contents: read
  pull-requests: read   # scan-refs: auto asks which merged pull request produced the pushed merge

jobs:
  verify-signoff:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0   # full history — attestations live in it
      - uses: jerrylin96/git-signoff/verify@verify-v1.8
        with:
          trusted-branches: "{default_branch}"   # pull requests merge into {default_branch}
          interview: {interview}   # optional: a recorded skip of the interview also passes. required: only an interview does
"""
# trusted-branches: the action takes the default branch's history as needing no
# attestation of its own, and any other branch's only when the workflow names
# it (verify/README.md, "Trusted base"). The integration branch is named every
# time: init cannot always tell which branch the hosted repository calls its
# default, and naming the default branch changes nothing.
# The branch name is quoted wherever it is written: a plain YAML scalar such as
# 1.10, 007 or True is a number or a boolean, not that branch.
# interview: the choice made at setup (`optional` by default, or `required`) is
# written out explicitly in both the workflow and .git-signoff/config.json:
# this line is what the check accepts, and the config key is what attest.py
# offers the person signing off.

INTERVIEW_SETTINGS = ("optional", "required")
INTERVIEW_DEFAULT = "optional"  # a first install; an existing one keeps what its workflow does

NOTES_WORKFLOW_TEMPLATE = """name: git-signoff notes

# Rebuilds refs/notes/signoff from attestation commits — in {default_branch}'s
# history and in the heads of merged pull requests from this repository — and
# pushes it. Interviews run in cloud sessions cannot push notes themselves; this
# is what lets a squash- or rebase-merged branch's attestation survive.

on:
  push:
    branches: [ "{default_branch}" ]
  workflow_dispatch: {{}}

permissions:
  contents: write
  pull-requests: read

jobs:
  recover-notes:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: jerrylin96/git-signoff/recover@verify-v1.8
        with:
          branch: "{default_branch}"
"""

RULESET_PAYLOAD = {
    "name": "Signoff Enforcement",
    "target": "branch",
    "enforcement": "active",
    "conditions": {
        "ref_name": {
            "exclude": [],
            "include": [
                "~DEFAULT_BRANCH",
            ],
        },
    },
    "rules": [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {
            "type": "pull_request",
            "parameters": {
                "required_approving_review_count": 0,
                "dismiss_stale_reviews_on_push": False,
                "required_reviewers": [],
                "require_code_owner_review": False,
                "require_last_push_approval": False,
                "required_review_thread_resolution": False,
                "allowed_merge_methods": ["merge", "squash", "rebase"],
            },
        },
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "do_not_enforce_on_create": False,
                "required_status_checks": [
                    {
                        "context": "verify-signoff",
                        "integration_id": 15368,
                    },
                ],
            },
        },
    ],
    "bypass_actors": [],
}


CONFIG_RELPATH = Path(".git-signoff") / "config.json"


def ruleset_payload(integration_branch: str) -> dict:
    """RULESET_PAYLOAD (the portable template kept in verify/ruleset.json, which
    targets GitHub's default branch) rendered for one explicit integration
    branch, so the ruleset protects the branch the workflow and the producer
    use even when it is not the repository's default branch."""
    payload = copy.deepcopy(RULESET_PAYLOAD)
    payload["conditions"]["ref_name"]["include"] = [f"refs/heads/{integration_branch}"]
    return payload


def scaffold_config(repo_root: Path, integration_branch: str, interview: str = INTERVIEW_DEFAULT) -> Path:
    """.git-signoff/config.json: the one place the integration branch is chosen.
    Read by attest.py (fallback reference, direct-push detection) and rendered
    into the workflow's push filter and the ruleset's target branch.
    `interview` is the word the workflow carries too: attest.py reads it here
    to refuse a skip early where the check would reject it anyway."""
    config_file = repo_root / CONFIG_RELPATH
    ensure_no_symlink_in_path(repo_root, config_file)
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config = {"integration_branch": integration_branch, "interview": interview}
    config_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return config_file


WORKFLOW_RELPATH = ".github/workflows/git-signoff.yml"

# What a step that runs the check `uses`, up to the pin. GitHub reads the owner
# and the repository without regard to case.
VERIFY_ACTION = "jerrylin96/git-signoff/verify@"

# init has no YAML parser to hand (it is one file and imports nothing beyond
# the standard library), and it needs one fact from a workflow: what the step
# that runs the verify action gives the `interview` input. The functions below
# read block-style YAML by indentation, which is how workflows are written and
# how init writes its own. Any construct inside a verify step or its `with:`
# mapping that they cannot read (flow style such as `with: {interview: ...}`,
# merge keys/aliases, quoted keys, or tab indentation) is flagged as unreadable
# so existing_interview_setting fails closed to "required" instead of mistaking
# an unread mapping for an omitted input.

# A block scalar's header, `|` or `>`: all a key has for a value, or a list item by itself.
_BLOCK_SCALAR = re.compile(r"(?:(?P<key>[^:]+):[ \t]+)?[|>][-+0-9]*(?:[ \t]+#.*)?")
_YAML_KEY = re.compile(r"(?P<key>[A-Za-z_][\w-]*)[ \t]*:(?:[ \t]+(?P<value>.*))?")
_QUOTED = re.compile(r"""(["'])(?P<text>[^"']*)\1(?:[ \t]+#.*)?""")


def _yaml_entries(text: str) -> list[tuple[int, str]]:
    """Block-style YAML as (column, content) entries, in order: each list dash
    by itself, as "-", and each key with what follows it on its line. A step
    written `- uses: x` is thus a dash and, two columns on, a key like the
    step's other keys.

    Left out: blank lines, comment lines, and the lines of a block scalar,
    which is where a workflow keeps its scripts (`run: |`). A script may say
    anything, a step with inputs included."""
    entries = []
    scalar_owner = None  # the column of what owns the block scalar being passed over
    for line in text.splitlines():
        content = line.lstrip(" ")
        column = len(line) - len(content)
        content = content.rstrip()
        if not content:
            continue
        if scalar_owner is not None:
            if column > scalar_owner:
                continue
            scalar_owner = None
        dash = None
        while content.startswith("- "):
            entries.append((column, "-"))
            dash = column
            rest = content[1:].lstrip(" ")
            column += len(content) - len(rest)
            content = rest
        if content.startswith("#"):
            continue
        entries.append((column, content))  # a dash alone on its line is its own entry already
        header = _BLOCK_SCALAR.fullmatch(content)
        if header:
            scalar_owner = column if header["key"] else dash
    return entries


def _yaml_scalar(written: Optional[str]) -> str:
    """What a key's value says, as written after the colon: without the quotes
    around it and without the comment behind it. A quoted value that holds a
    quote, or has anything but a comment behind it, comes back as written,
    which is no value init compares against."""
    written = (written or "").strip()
    quoted = _QUOTED.fullmatch(written)
    if quoted:
        return quoted["text"]
    return re.split(r"(?:^|[ \t]+)#", written, maxsplit=1)[0]


def _keys_under(entries: list[tuple[int, str]], parent: int) -> list[tuple[str, Optional[str], int]]:
    """(key, value as written, index) for each key of the block mapping under
    entry `parent`. Under it are the entries after it that stand further right,
    up to the first that does not; the mapping's keys are those in the column
    of the first of them. Anything further right belongs to one of the keys."""
    under = []
    for index in range(parent + 1, len(entries)):
        if entries[index][0] <= entries[parent][0]:
            break
        under.append(index)
    keys = []
    for index in under:
        column, content = entries[index]
        pair = _YAML_KEY.fullmatch(content) if column == entries[under[0]][0] else None
        if pair:
            keys.append((pair["key"], pair["value"], index))
    return keys


def _unreadable_block(entries: list[tuple[int, str]], parent: int) -> bool:
    """True when the block mapping under `parent` contains a construct
    `_keys_under` cannot inspect cleanly: tab indentation, outdented entries,
    quoted keys, flow mappings, or merge keys."""
    first_col = None
    for idx in range(parent + 1, len(entries)):
        col, content = entries[idx]
        if content.startswith("\t"):
            return True
        if col <= entries[parent][0]:
            break
        if first_col is None:
            first_col = col
        if col < first_col or (col == first_col and not _YAML_KEY.fullmatch(content)):
            return True
    return False


def verify_step_interview_inputs(workflow: str) -> list[list[str]]:
    """For each step of `workflow` (its text) that runs the verify action, the
    values its `with:` block gives the `interview` input: none when the step
    leaves the input out, more than one only in a file GitHub would refuse.
    A verify step or `with:` mapping this block reader cannot inspect (flow
    style, quoted keys, merge keys, or tab indentation) is recorded as `[""]`
    so callers fail closed instead of treating it as omitting the input."""
    entries = _yaml_entries(workflow)
    steps = []
    for index, (_, content) in enumerate(entries):
        if content != "-":
            continue
        keys = _keys_under(entries, index)
        if not any(key == "uses" and _yaml_scalar(value).lower().startswith(VERIFY_ACTION) for key, value, _ in keys):
            continue
        if _unreadable_block(entries, index):
            steps.append([""])
            continue
        given: list[str] = []
        for key, with_value, at in keys:
            if key != "with":
                continue
            if _yaml_scalar(with_value) or _unreadable_block(entries, at):
                given.append("")
                continue
            for name, value, _ in _keys_under(entries, at):
                if name == "interview":
                    given.append(_yaml_scalar(value))
        steps.append(given)
    return steps


def setup_base(repo_root: Path, integration_branch: str) -> Optional[str]:
    """The revision the setup branch starts from: the integration branch as
    this clone has it, else origin's. None when neither exists (an unborn
    repository, a branch name nobody has yet); the setup branch then starts
    from HEAD."""
    for rev in (integration_branch, f"origin/{integration_branch}"):
        known = subprocess.run(
            ["git", "rev-parse", "--verify", f"{rev}^{{commit}}"], cwd=repo_root, capture_output=True, text=True
        )
        if known.returncode == 0:
            return rev
    return None


def existing_interview_setting(repo_root: Path, base: Optional[str] = None) -> Optional[str]:
    """What the check already installed here does with a skip record: None when
    there is no workflow (a first install), "optional" when every verify step
    either omits `interview` (using the action's `optional` default) or sets
    `interview: optional`, and "required" otherwise (explicit `required`,
    unreadable/flow-style `with:`, invalid values, or no verify step).

    The setting is read strictly from the `with:` block of steps that run the
    verify action (verify_step_interview_inputs). The same words anywhere else
    are not the check's setting: another step's input, a script, a comment.

    `base` is the revision the setup branch starts from (setup_base), and the
    workflow is read from that commit. The checkout may be on any branch: one
    cut before the install has no workflow and would pass for a first install,
    losing an explicit `interview: required` policy. Without `base` the
    checkout is all there is to read. A workflow that cannot be read fails
    closed to "required"; not knowing is not a first install."""
    if base:
        listed = subprocess.run(["git", "ls-tree", base, "--", WORKFLOW_RELPATH], cwd=repo_root, capture_output=True)
        if listed.returncode != 0:
            return "required"
        if not listed.stdout.strip():
            return None
        shown = subprocess.run(["git", "show", f"{base}:{WORKFLOW_RELPATH}"], cwd=repo_root, capture_output=True)
        if shown.returncode != 0:
            return "required"
        raw = shown.stdout
    else:
        wf_file = repo_root / WORKFLOW_RELPATH
        if not wf_file.is_file():
            return None
        try:
            raw = wf_file.read_bytes()
        except OSError:
            return "required"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "required"
    steps = verify_step_interview_inputs(text)
    if not steps:
        return "required"
    return "optional" if all(not given or given == ["optional"] for given in steps) else "required"


@dataclass
class GitContext:
    root: Path
    default_branch: str
    slug: Optional[str] = None
    current_branch: Optional[str] = None
    is_unborn: bool = False


@dataclass
class RulesetResult:
    status: str
    rules_url: Optional[str] = None
    detail: Optional[str] = None


@dataclass
class InitResult:
    success: bool
    branch: str
    ruleset: RulesetResult
    pr_url: Optional[str] = None
    destinations: list[Path] = field(default_factory=list)
    interview: str = INTERVIEW_DEFAULT


def is_valid_slug(slug: str) -> bool:
    if not slug:
        return False
    if ".." in slug:
        return False
    return bool(re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", slug))


def parse_github_slug(url: str) -> Optional[str]:
    if not url:
        return None
    url = url.strip()
    
    # HTTPS patterns: https://github.com/owner/repo(.git) or https://token@github.com/owner/repo
    m = re.match(r"^https?://(?:[^@]+@)?github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if m:
        slug = f"{m.group(1)}/{m.group(2)}"
        return slug if is_valid_slug(slug) else None
        
    # SSH patterns: git@github.com:owner/repo(.git) or ssh://git@github.com(:port)?/owner/repo(.git)
    m = re.match(r"^(?:ssh://)?git@github\.com(?::\d+)?(?:/|:)([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if m:
        slug = f"{m.group(1)}/{m.group(2)}"
        return slug if is_valid_slug(slug) else None

    return None


def detect_git_context(start_dir: Optional[Path] = None) -> GitContext:
    target_dir = Path(start_dir or Path.cwd()).resolve()
    
    # 1. Resolve Git Root
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=target_dir,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Not a git repository: {target_dir}")
    root = Path(proc.stdout.strip()).resolve()

    # 2. Check Unborn HEAD
    is_unborn = False
    proc = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=root, capture_output=True, text=True)
    if proc.returncode != 0:
        is_unborn = True

    # 3. Current Branch
    current_branch = None
    b_proc = subprocess.run(["git", "branch", "--show-current"], cwd=root, capture_output=True, text=True)
    if b_proc.returncode == 0 and b_proc.stdout.strip():
        current_branch = b_proc.stdout.strip()

    # 4. Default Branch Detection
    default_branch = "main"
    origin_head_proc = subprocess.run(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if origin_head_proc.returncode == 0 and "/" in origin_head_proc.stdout.strip():
        default_branch = origin_head_proc.stdout.strip().split("/", 1)[1]
    else:
        found_candidate = False
        candidates = (
            "main", "master", "trunk", "dev", "develop", "development",
            "staging", "release", "production",
        )
        for candidate in candidates:
            check_local = subprocess.run(["git", "show-ref", "--verify", f"refs/heads/{candidate}"], cwd=root, capture_output=True)
            check_remote = subprocess.run(["git", "show-ref", "--verify", f"refs/remotes/origin/{candidate}"], cwd=root, capture_output=True)
            if check_local.returncode == 0 or check_remote.returncode == 0:
                default_branch = candidate
                found_candidate = True
                break
        if not found_candidate:
            default_branch = current_branch or "main"

    # 5. Remote Slug
    slug = None
    remote_proc = subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, capture_output=True, text=True)
    if remote_proc.returncode == 0:
        slug = parse_github_slug(remote_proc.stdout.strip())

    return GitContext(
        root=root,
        default_branch=default_branch,
        slug=slug,
        current_branch=current_branch,
        is_unborn=is_unborn,
    )


def detect_recommended_profile(repo_root: Path) -> str:
    science_keywords = {
        "torch", "numpy", "scipy", "xarray", "netcdf4", "jupyter", "cbottle",
        "astropy", "jax", "pandas", "polars", "matplotlib", "seaborn",
        "scikit-learn", "sklearn", "tensorflow", "keras", "earth2studio",
    }
    
    # Check manifests
    for manifest_name in ("pyproject.toml", "requirements.txt", "environment.yml", "setup.py", "Pipfile"):
        manifest = repo_root / manifest_name
        if manifest.is_file():
            try:
                content = manifest.read_text(encoding="utf-8", errors="ignore").lower()
                if any(kw in content for kw in science_keywords):
                    return "domain-science"
            except OSError:
                pass

    # Check for Jupyter Notebooks
    if list(repo_root.glob("*.ipynb")) or list((repo_root / "notebooks").glob("*.ipynb") if (repo_root / "notebooks").is_dir() else []):
        return "domain-science"

    return "software-general"


def ensure_no_symlink_in_path(repo_root: Path, target: Path) -> None:
    """Refuse to write through a symlink anywhere between repo_root and target.

    Scaffold writers create real files inside the repository. A symlinked
    README.md, ``.github/workflows``, or ``.git-signoff`` would otherwise redirect
    the write outside the repository while init reports success. The path is
    never resolved: every component from the target up to (but excluding)
    repo_root is inspected lexically with ``is_symlink``, so a dangling link is
    refused as well.
    """
    target = Path(target)
    try:
        target.relative_to(repo_root)
    except ValueError:
        raise RuntimeError(f"Refusing to write outside the repository: {target} is not under {repo_root}.") from None
    curr = target
    while curr != repo_root and curr != curr.parent:
        if curr.is_symlink():
            rel = curr.relative_to(repo_root)
            raise RuntimeError(
                f"Destination {rel} is a symbolic link. "
                "The signoff initializer writes real files inside the repository and "
                "does not write through symlinks. "
                "Remove the symlink or commit a real copy, then re-run."
            )
        curr = curr.parent


def scaffold_workflow(repo_root: Path, default_branch: str = "main", interview: str = INTERVIEW_DEFAULT) -> Path:
    """`default_branch` is the integration branch the workflow gates;
    `interview` is whether its check accepts a skip record."""
    wf_dir = repo_root / ".github" / "workflows"
    wf_file = wf_dir / "git-signoff.yml"
    ensure_no_symlink_in_path(repo_root, wf_file)
    wf_dir.mkdir(parents=True, exist_ok=True)
    wf_file.write_text(WORKFLOW_TEMPLATE.format(default_branch=default_branch, interview=interview), encoding="utf-8")
    return wf_file


def scaffold_notes_workflow(repo_root: Path, default_branch: str = "main") -> Path:
    """The recovery workflow adopters did not get before init-v8 (only this
    repository had one), so the notes path did not exist outside it."""
    wf_dir = repo_root / ".github" / "workflows"
    wf_file = wf_dir / "git-signoff-notes.yml"
    ensure_no_symlink_in_path(repo_root, wf_file)
    wf_dir.mkdir(parents=True, exist_ok=True)
    wf_file.write_text(NOTES_WORKFLOW_TEMPLATE.format(default_branch=default_branch), encoding="utf-8")
    return wf_file


def scaffold_profile(repo_root: Path, profile_id: str = "domain-science") -> Path:
    profile_dir = repo_root / ".git-signoff"
    profile_file = profile_dir / "profile.md"
    ensure_no_symlink_in_path(repo_root, profile_file)
    profile_dir.mkdir(parents=True, exist_ok=True)
    content = PROFILES.get(profile_id, PROFILES["software-general"])
    profile_file.write_text(content, encoding="utf-8")
    return profile_file


SKILL_SOURCE_REPO = "https://github.com/jerrylin96/git-signoff"
# Pin tag the default vendor clone fetches — the same tag the install
# snippets serve this script from, so the vendored payload matches the
# script version instead of silently tracking the default branch. Pin tags
# never move; bump this together with the install snippets (README,
# verify/README.md, site/index.html) and tag.yml's PINS list.
SKILL_SOURCE_REF = "init-v11"
VENDOR_STAMP_FILENAME = "VENDORED-FROM"
BENIGN_METADATA_FILES: set[str] = {".DS_Store", "Thumbs.db", "desktop.ini"}


def _git_head_commit(git_dir: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(git_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def _existing_skill_installs(repo_root: Path) -> list[Path]:
    """Return existing skill directories containing SKILL.md (following symlinks)."""
    return [
        repo_root / rel
        for rel in SKILL_DEST_CANDIDATES
        if (repo_root / rel / "SKILL.md").is_file()
    ]


def detect_skill_destinations(repo_root: Path) -> list[Path] | None:
    """Detect destination paths based on existing installations or repository signals.
    Returns None if the repository has no unambiguous signals (Tier 3).
    """
    claude_dest = repo_root / ".claude" / "skills" / "git-signoff"
    agents_dest = repo_root / ".agents" / "skills" / "git-signoff"

    # Tier 1: Existing Installation Detection
    existing = _existing_skill_installs(repo_root)
    if existing:
        return existing

    # Tier 2: Filesystem Signal Detection
    has_claude = (repo_root / ".claude").is_dir() or (repo_root / "CLAUDE.md").is_file()
    has_agents = (
        (repo_root / ".agents").is_dir()
        or (repo_root / ".cursor").is_dir()
        or (repo_root / ".gemini").is_dir()
        or (repo_root / ".codex").is_dir()
        or (repo_root / ".opencode").is_dir()
        or (repo_root / "AGENTS.md").is_file()
        or (repo_root / "GEMINI.md").is_file()
    )

    if has_claude and not has_agents:
        return [claude_dest]
    if has_agents and not has_claude:
        return [agents_dest]
    if has_claude and has_agents:
        return [claude_dest, agents_dest]

    # Tier 3: Greenfield / No Signals
    return None


def resolve_skill_destinations(
    repo_root: Path,
    skill_target: str = "auto",
    non_interactive: bool = False,
) -> list[Path]:
    allowed_targets = {"auto", "claude", "agents", "both"}
    if skill_target not in allowed_targets:
        raise ValueError(f"Invalid skill_target '{skill_target}'; must be one of {allowed_targets}")

    claude_dest = repo_root / ".claude" / "skills" / "git-signoff"
    agents_dest = repo_root / ".agents" / "skills" / "git-signoff"

    explicit_dests: list[Path] | None = None
    if skill_target == "claude":
        explicit_dests = [claude_dest]
    elif skill_target == "agents":
        explicit_dests = [agents_dest]
    elif skill_target == "both":
        explicit_dests = [claude_dest, agents_dest]

    existing = _existing_skill_installs(repo_root)

    # Expansion Guarantee: Union explicit targets with any existing installations.
    # Running `--skill-target agents` on a `.claude` install re-vendors `.claude`
    # to the new release pin while adding `.agents`, preventing version drift.
    if explicit_dests is not None:
        union_set = set(explicit_dests) | set(existing)
        return [repo_root / rel for rel in SKILL_DEST_CANDIDATES if (repo_root / rel) in union_set]

    # skill_target == "auto"
    detected = detect_skill_destinations(repo_root)
    if detected is not None:
        return detected

    # Tier 3 Greenfield (no signals detected)
    if non_interactive:
        return [claude_dest, agents_dest]

    print("\nNo existing agent configuration detected.")
    print("Which harness(es) should /git-signoff be installed for?")
    print("  1) Both Claude Code and open-standard agents (Antigravity, Codex, Cursor) [recommended]")
    print("  2) Claude Code only (.claude/skills/git-signoff)")
    print("  3) Open-standard agents only (.agents/skills/git-signoff)")
    choice = prompt_user("Select [1-3]", default="1", non_interactive=non_interactive)
    if choice == "2":
        return [claude_dest]
    if choice == "3":
        return [agents_dest]
    return [claude_dest, agents_dest]


def _normalize_skill_destinations(
    repo_root: Path,
    destinations: Optional[list[Path]] = None,
) -> list[Path]:
    """Normalize and validate skill destination paths against candidate set.

    Contract: destinations must be absolute candidate paths rooted at repo_root.
    Never resolves symlinks (lexical comparison only) so symlink targets are not followed.
    """
    if destinations is None:
        return [repo_root / ".claude" / "skills" / "git-signoff"]
    if not destinations:
        raise ValueError("destinations list cannot be empty")

    norm_set: set[str] = set()
    for d in destinations:
        matched_rel = None
        d_path = Path(d)
        for rel in SKILL_DEST_CANDIDATES:
            cand_path = repo_root / rel
            if d_path == cand_path:
                matched_rel = rel
                break
            try:
                if d_path.relative_to(repo_root).as_posix() == rel:
                    matched_rel = rel
                    break
            except ValueError:
                pass
        if matched_rel is None:
            raise ValueError(f"Destination {d} is not a valid candidate within {SKILL_DEST_CANDIDATES}")
        norm_set.add(matched_rel)

    return [repo_root / rel for rel in SKILL_DEST_CANDIDATES if rel in norm_set]


def validate_policy_a(dest: Path, repo_root: Path, *, allow_dirty: bool = False) -> None:
    """Validate destination and all parent path components under repo_root."""
    rel = dest.relative_to(repo_root)

    # 1. Check parent path components and dest for symlinks and ordinary-file collisions
    curr = dest
    components = []
    while curr != repo_root and curr != curr.parent:
        components.append(curr)
        curr = curr.parent

    for part in reversed(components):
        part_rel = part.relative_to(repo_root)
        if part.is_symlink():
            raise RuntimeError(
                f"Destination {part_rel} is a symbolic link. "
                "The signoff initializer vendors real directory copies and "
                "does not replace symlink-managed skill installations. "
                "Remove the symlink or commit a real copy, then re-run."
            )
        if part != dest and part.is_file():
            raise RuntimeError(
                f"Parent path {part_rel} exists as an ordinary file. "
                "Remove the file, then re-run."
            )

    # 2. Check if destination itself is git-ignored (intent-level check)
    proc = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", "--", str(rel)],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        raise RuntimeError(
            f"Destination {rel} is ignored by git (.gitignore). "
            "Remove the ignore pattern before running init."
        )
    elif proc.returncode != 1:
        raise RuntimeError(f"git check-ignore failed with exit code {proc.returncode}: {proc.stderr.strip()}")

    # 3. Check for pre-existing ignored untracked files inside destination.
    # Managed destinations must be pristine even under --allow-dirty: vendoring
    # replaces the whole directory, so ignored state cannot be preserved safely.
    if dest.is_dir():
        proc_ls = subprocess.run(
            ["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", str(rel)],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        if proc_ls.returncode != 0:
            raise RuntimeError(f"git ls-files failed with exit code {proc_ls.returncode}: {proc_ls.stderr.strip()}")
        if proc_ls.stdout:
            raw_ignored = [f for f in proc_ls.stdout.split("\0") if f]
            ignored_files = [f for f in raw_ignored if Path(f).name not in BENIGN_METADATA_FILES]
            if ignored_files:
                rm_cmds = " ".join(f'rm -f "{f}"' for f in ignored_files)
                raise RuntimeError(
                    f"Destination {rel} contains ignored untracked files: {', '.join(ignored_files)}. "
                    f"Remove them before running init: {rm_cmds}"
                )

    # 4. Check for ordinary file conflict at destination
    if dest.is_file():
        raise RuntimeError(
            f"Destination {rel} exists as an ordinary file. "
            "Remove the file, then re-run."
        )

    # 5. Check for unrelated non-empty directory
    if dest.is_dir() and not (dest / "SKILL.md").is_file():
        non_benign = [p for p in dest.iterdir() if p.name not in BENIGN_METADATA_FILES]
        if non_benign:
            raise RuntimeError(
                f"Destination {rel} is a non-empty directory not recognized as a /git-signoff skill. "
                "Aborting to prevent data loss."
            )



def vendor_skill(
    repo_root: Path,
    source: Optional[Path] = None,
    *,
    destinations: Optional[list[Path]] = None,
    allow_dirty: bool = False,
) -> Path:
    """Copy the self-contained skills/git-signoff folder into destination(s).

    Returns the first canonical destination as Path for backward compatibility.
    """
    dests = _normalize_skill_destinations(repo_root, destinations)
    for d in dests:
        validate_policy_a(d, repo_root, allow_dirty=allow_dirty)

    def _copy(src: Path, source_desc: str, ref: str, commit: str) -> Path:
        if not (src / "SKILL.md").is_file():
            raise RuntimeError(f"Skill source {src} does not contain SKILL.md")
        stamp = (
            "Vendored /git-signoff skill — provenance stamp written by init.py; do not edit.\n"
            f"source: {source_desc}\n"
            f"ref: {ref}\n"
            f"commit: {commit}\n"
        )
        for dest in dests:
            if dest.exists():
                shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "*.py[co]"))
            (dest / VENDOR_STAMP_FILENAME).write_text(stamp, encoding="utf-8")
        return dests[0]

    if source is not None:
        src = Path(source)
        return _copy(
            src,
            source_desc=str(src.resolve()),
            ref="local (--skill-source)",
            commit=_git_head_commit(src),
        )

    with tempfile.TemporaryDirectory(prefix="git-signoff-skill-") as tmp:
        clone_dir = Path(tmp) / "git-signoff"
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", SKILL_SOURCE_REF, SKILL_SOURCE_REPO, str(clone_dir)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Failed to fetch the signoff skill at pin {SKILL_SOURCE_REF}"
                f" (offline installs: --skill-source <path>): {proc.stderr.strip()}"
            )
        return _copy(
            clone_dir / "skills" / "git-signoff",
            source_desc=SKILL_SOURCE_REPO,
            ref=SKILL_SOURCE_REF,
            commit=_git_head_commit(clone_dir),
        )



def single_destination_hint(
    repo_root: Path,
    destinations: list[Path],
    skill_target: str,
) -> Optional[str]:
    """Return a one-line hint when auto-detection resolved to a single destination.

    Auto-detection infers the harness from repository markers, so a repo that
    carries a `.claude/` directory only for settings would receive a Claude-only
    install that Codex, Cursor, or Antigravity never load. The summary already
    prints where the skill landed; this names the destination that was *not*
    chosen and the flag that adds it, so the outcome is visible rather than
    discovered when `/git-signoff` fails to appear in another harness. Returns None
    when the user chose explicitly or when every candidate was installed.
    """
    if skill_target != "auto" or len(destinations) != 1:
        return None
    chosen = _normalize_skill_destinations(repo_root, destinations)[0]
    chosen_rel = chosen.relative_to(repo_root).as_posix()
    others = [rel for rel in SKILL_DEST_CANDIDATES if rel != chosen_rel]
    if not others:
        return None
    other_rel = others[0]
    other_flag = "agents" if other_rel.startswith(".agents/") else "claude"
    return (
        f"Auto-detected a single harness destination ({chosen_rel}); agents that read "
        f"{other_rel} will not see /git-signoff. Re-run with --skill-target {other_flag} "
        f"(or both) to add it."
    )


def _rename_legacy_badge(readme_bytes: bytes) -> bytes:
    """The README with the alt text of a badge init wrote under the old name
    brought up to BADGE_NAME. Nothing else is touched: not another alt text on
    this badge, not the old words anywhere else."""
    return _LEGACY_BADGE_ALT.sub(b"[![" + BADGE_NAME.encode("ascii") + b"](", readme_bytes)


def inject_readme_badge(repo_root: Path, slug: str) -> Path:
    readme = repo_root / "README.md"
    ensure_no_symlink_in_path(repo_root, readme)
    badge_md = f"[![{BADGE_NAME}](https://github.com/{slug}/actions/workflows/git-signoff.yml/badge.svg)](https://github.com/{slug}/actions/workflows/git-signoff.yml)"
    
    if not readme.is_file():
        readme.write_text(f"# {slug.split('/')[-1]}\n\n{badge_md}\n", encoding="utf-8")
        return readme

    raw_bytes = readme.read_bytes()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise RuntimeError(f"README.md is not valid UTF-8: {e}") from e
        
    if "actions/workflows/git-signoff.yml/badge.svg" in text:
        # Already present. init writes the workflow under BADGE_NAME, so that
        # is what the image says; the alt text init wrote has to follow it.
        renamed = _rename_legacy_badge(raw_bytes)
        if renamed != raw_bytes:
            readme.write_bytes(renamed)
        return readme
    if "actions/workflows/signoff.yml" in text:
        # A badge from an install predating the git-signoff rename (init-v6 and
        # earlier): point it at the renamed workflow, preserving line endings.
        repointed = raw_bytes.replace(b"actions/workflows/signoff.yml", b"actions/workflows/git-signoff.yml")
        readme.write_bytes(_rename_legacy_badge(repointed))
        return readme
    if f"![{BADGE_NAME}](" in text or any(legacy in text for legacy in LEGACY_BADGE_NAMES):
        return readme  # a hand-written badge or legacy mention; never inject a second one
        
    is_crlf = b"\r\n" in raw_bytes
    newline = "\r\n" if is_crlf else "\n"
    lines = text.splitlines()
    
    h1_idx = None
    in_code_fence = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code_fence = not in_code_fence
            continue
        if not in_code_fence and stripped.startswith("# ") and not stripped.startswith("##"):
            h1_idx = i
            break
            
    if h1_idx is not None:
        lines.insert(h1_idx + 1, "")
        lines.insert(h1_idx + 2, badge_md)
    else:
        lines.insert(0, badge_md)
        lines.insert(1, "")
        
    new_content = newline.join(lines)
    if not new_content.endswith(newline):
        new_content += newline
    readme.write_bytes(new_content.encode("utf-8"))
    return readme


def _is_benign_untracked(status_line: str) -> bool:
    """`?? .DS_Store`-style lines: untracked OS metadata the initializer never
    stages (it adds paths by name), so it is tolerated by the repo-wide guard
    exactly as validate_policy_a tolerates it inside skill destinations.
    Modified or staged entries are never benign, whatever their name."""
    return status_line[:2] == "??" and Path(status_line[3:].strip().strip('"')).name in BENIGN_METADATA_FILES


def ensure_clean_working_tree(repo_root: Path, allow_dirty: bool = False):
    if allow_dirty:
        return
    # --untracked-files=all lists every untracked file instead of collapsing a
    # directory to `?? dir/`, so the benign-metadata allowance sees file names.
    proc = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo_root, capture_output=True, text=True
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    offending = [line for line in proc.stdout.splitlines() if line.strip() and not _is_benign_untracked(line)]
    if offending:
        raise RuntimeError(
            "Working tree has uncommitted changes:\n" + "\n".join(offending) + "\n"
            "Commit or stash them, or use --allow-dirty for changes outside managed scaffold paths."
        )


def ensure_mutation_boundary_clean(repo_root: Path, scaffold_paths: list[Path]) -> None:
    """Reject state that the initializer could overwrite or commit accidentally.

    ``--allow-dirty`` permits unrelated unstaged/untracked work only. Any
    pre-staged change could be swept into the scaffold commit, while changes
    under a managed path could be overwritten by scaffolding or rollback.
    """
    staged = subprocess.run(
        ["git", "diff", "--cached", "--quiet"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if staged.returncode == 1:
        raise RuntimeError(
            "The index contains staged changes. Commit or unstage them before running init; "
            "--allow-dirty permits only unrelated unstaged/untracked work."
        )
    if staged.returncode != 0:
        raise RuntimeError(f"git diff --cached --quiet failed: {staged.stderr.strip()}")

    rels = sorted({path.relative_to(repo_root).as_posix() for path in scaffold_paths})
    managed = subprocess.run(
        [
            "git",
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--ignored=matching",
            "--",
            *rels,
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if managed.returncode != 0:
        raise RuntimeError(f"git status for managed scaffold paths failed: {managed.stderr.strip()}")
    # Untracked/ignored OS metadata (BENIGN_METADATA_FILES) is tolerated under
    # managed paths, mirroring validate_policy_a: vendoring replaces the
    # destination wholesale, so losing a .DS_Store is harmless, and refusing it
    # here would make Policy A's allowance unreachable in the real flow.
    offending = [
        line
        for line in managed.stdout.splitlines()
        if line.strip()
        and not (
            line[:2] in ("??", "!!")
            and Path(line[3:].strip().strip('"')).name in BENIGN_METADATA_FILES
        )
    ]
    if offending:
        raise RuntimeError(
            "Managed scaffold paths contain uncommitted or ignored state:\n"
            + "\n".join(offending)
            + "\n"
            "Commit, stash, or remove that state before running init; --allow-dirty does not override this boundary."
        )


def ensure_only_scaffold_paths_staged(repo_root: Path, scaffold_paths: list[Path]) -> None:
    """Fail before commit if anything outside the managed paths is staged."""
    proc = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "-z"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git diff --cached --name-only failed: {proc.stderr.strip()}")

    allowed = sorted({path.relative_to(repo_root).as_posix() for path in scaffold_paths})
    unexpected = []
    for changed in (name for name in proc.stdout.split("\0") if name):
        if not any(changed == path or changed.startswith(path.rstrip("/") + "/") for path in allowed):
            unexpected.append(changed)
    if unexpected:
        raise RuntimeError(
            "Refusing to create the scaffold commit because unrelated paths became staged: "
            + ", ".join(unexpected)
        )


def stage_signoff_files(
    repo_root: Path,
    *,
    destinations: Optional[list[Path]] = None,
) -> None:
    dests = _normalize_skill_destinations(repo_root, destinations)
    files = [
        ".github/workflows/git-signoff.yml",
        ".github/workflows/git-signoff-notes.yml",
        ".git-signoff/profile.md",
        CONFIG_RELPATH.as_posix(),
        ".git-signoff/ruleset.json",
        "README.md",
    ]
    for f in files:
        target = repo_root / f
        if target.exists():
            proc = subprocess.run(["git", "add", f], cwd=repo_root, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"git add {f} failed: {proc.stderr.strip()}")

    for dest in dests:
        if dest.exists():
            rel = dest.relative_to(repo_root).as_posix()
            proc = subprocess.run(["git", "add", "-f", "--", rel], cwd=repo_root, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"git add -f -- {rel} failed: {proc.stderr.strip()}")


def resolve_branch_name(repo_root: Path, desired_branch: str) -> str:
    check_local = subprocess.run(["git", "show-ref", "--verify", f"refs/heads/{desired_branch}"], cwd=repo_root, capture_output=True)
    check_remote = subprocess.run(["git", "show-ref", "--verify", f"refs/remotes/origin/{desired_branch}"], cwd=repo_root, capture_output=True)
    if check_local.returncode != 0 and check_remote.returncode != 0:
        return desired_branch
    timestamp = int(time.time())
    return f"{desired_branch}-{timestamp}"


def _log(message: str) -> None:
    """Diagnostics for steps that degrade instead of failing (ruleset automation)."""
    print(f"  ℹ️  {message}", file=sys.stderr)


def _open_settings(url: str, open_browser: bool) -> None:
    if not open_browser:
        return
    try:
        webbrowser.open(url)
    except Exception as exc:  # a missing browser is not a reason to fail init
        _log(f"could not open a browser for {url}: {exc}")


def _installed_ruleset_matches(slug: str, ruleset: dict, integration_branch: str) -> tuple[bool, str]:
    """(matches, detail) for an installed 'Signoff Enforcement' ruleset. It
    matches when it targets refs/heads/<integration_branch> explicitly, or
    targets ~DEFAULT_BRANCH and GitHub's default branch *is* the integration
    branch. Anything else is a mismatch the caller reports (never fixes)."""
    include = ruleset.get("conditions", {}).get("ref_name", {}).get("include", [])
    wanted = f"refs/heads/{integration_branch}"
    if include == [wanted]:
        return True, f"targets {wanted}"
    if include == ["~DEFAULT_BRANCH"]:
        probe = subprocess.run(["gh", "api", f"repos/{slug}", "--jq", ".default_branch"], capture_output=True, text=True)
        default = probe.stdout.strip() if probe.returncode == 0 else ""
        if default == integration_branch:
            return True, f"targets ~DEFAULT_BRANCH, which is '{default}'"
        return False, (
            f"targets ~DEFAULT_BRANCH ({default or 'unknown'}) but the integration branch is '{integration_branch}'"
        )
    return False, f"targets {include or 'nothing'} but the integration branch is '{integration_branch}'"


def setup_ruleset(
    repo_root: Path,
    slug: Optional[str],
    open_browser: bool = False,
    skip_ruleset: bool = False,
    integration_branch: str = "main",
) -> RulesetResult:
    """Write .git-signoff/ruleset.json (rendered for the integration branch) and
    try to create the GitHub ruleset via gh.

    Every path that cannot automate falls back to the manual settings URL and
    says why on stderr; nothing here is silently swallowed. An installed
    ruleset that targets a different branch is reported as `mismatch` with the
    manual step — it is never edited in place (docs/attest-any-target.md §2.3).
    """
    if skip_ruleset:
        return RulesetResult(status="skipped")

    ruleset_path = repo_root / ".git-signoff" / "ruleset.json"
    ensure_no_symlink_in_path(repo_root, ruleset_path)
    ruleset_path.parent.mkdir(parents=True, exist_ok=True)
    payload = ruleset_payload(integration_branch)
    ruleset_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    url = f"https://github.com/{slug}/settings/rules" if slug else "https://github.com"
    if not slug:
        _log("ruleset automation skipped: origin is not a GitHub remote (no owner/repo slug).")
        _open_settings(url, open_browser)
        return RulesetResult(status="fallback_manual", rules_url=url)
    if not shutil.which("gh"):
        _log("ruleset automation skipped: the gh CLI is not installed.")
        _open_settings(url, open_browser)
        return RulesetResult(status="fallback_manual", rules_url=url)

    auth_check = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True)
    if auth_check.returncode != 0:
        auth_lines = (auth_check.stderr or auth_check.stdout).strip().splitlines()
        _log(f"ruleset automation skipped: gh is not authenticated ({auth_lines[-1] if auth_lines else 'no detail'}).")
        _open_settings(url, open_browser)
        return RulesetResult(status="fallback_manual", rules_url=url)

    list_check = subprocess.run(["gh", "api", f"repos/{slug}/rulesets"], capture_output=True, text=True)
    if list_check.returncode == 0:
        try:
            existing = json.loads(list_check.stdout)
        except ValueError as exc:
            _log(f"could not parse the ruleset listing from gh ({exc}); attempting to create the ruleset anyway.")
            existing = []
        for r in existing:
            if isinstance(r, dict) and r.get("name") == "Signoff Enforcement":
                # The listing omits conditions; fetch the ruleset itself when it has an id.
                installed = r
                if r.get("id") is not None and "conditions" not in r:
                    show = subprocess.run(["gh", "api", f"repos/{slug}/rulesets/{r['id']}"], capture_output=True, text=True)
                    if show.returncode == 0:
                        try:
                            installed = json.loads(show.stdout)
                        except ValueError:
                            installed = r
                ok, detail = _installed_ruleset_matches(slug, installed, integration_branch)
                if ok:
                    return RulesetResult(status="already_exists", detail=detail)
                _log(
                    f"GitHub ruleset 'Signoff Enforcement' exists but {detail}. Not edited: open {url}, edit the "
                    f"ruleset's target branches to include refs/heads/{integration_branch} (or import the rendered "
                    f".git-signoff/ruleset.json), so the ruleset, the workflow, and the producer agree."
                )
                _open_settings(url, open_browser)
                return RulesetResult(status="mismatch", rules_url=url, detail=detail)
    else:
        detail = list_check.stderr.strip().splitlines()[-1] if list_check.stderr.strip() else f"exit {list_check.returncode}"
        if "HTTP 403" in list_check.stderr or "Resource not accessible" in list_check.stderr:
            _log(f"ruleset automation skipped: this token may not administer rulesets ({detail}).")
            _open_settings(url, open_browser)
            return RulesetResult(status="fallback_manual", rules_url=url)
        _log(f"could not list existing rulesets ({detail}); attempting to create the ruleset anyway.")

    create_check = subprocess.run(
        ["gh", "api", f"repos/{slug}/rulesets", "--method", "POST", "--input", "-"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
    )
    if create_check.returncode == 0:
        return RulesetResult(status="created")

    detail = create_check.stderr.strip().splitlines()[-1] if create_check.stderr.strip() else f"exit {create_check.returncode}"
    _log(f"ruleset creation via gh failed ({detail}); import .git-signoff/ruleset.json manually.")
    _open_settings(url, open_browser)
    return RulesetResult(status="fallback_manual", rules_url=url)


def prompt_user(prompt_text: str, default: str = "", non_interactive: bool = False) -> str:
    if non_interactive:
        return default
    if not sys.stdin.isatty():
        try:
            tty_dev = "CON" if sys.platform == "win32" else "/dev/tty"
            with open(tty_dev, "r") as tty:
                sys.stdout.write(f"{prompt_text} [{default}]: ")
                sys.stdout.flush()
                val = tty.readline().strip()
                return val or default
        except OSError:
            return default
    sys.stdout.write(f"{prompt_text} [{default}]: ")
    sys.stdout.flush()
    val = sys.stdin.readline().strip()
    return val or default


def _remove_scaffold_path(path: Path) -> str | None:
    """Remove a file, directory, or symlink init created. Never follows a
    symlink (so a user-made symlinked destination is unlinked, not cleared
    through)."""
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    except OSError as exc:
        return f"remove {path}: {exc}"
    return None


def _prune_empty_dir(path: Path) -> str | None:
    """Remove a directory only if it exists and is empty, so pruning never
    touches a directory that still holds unrelated user content (e.g. a
    pre-existing .github/ with other workflows). A symlink is never followed:
    init never creates symlinks, so one here is the user's and is left alone."""
    try:
        if path.is_symlink():
            return None
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    except OSError as exc:
        return f"prune {path}: {exc}"
    return None


def _get_commit_env(root: Path) -> dict[str, str]:
    """Return environment dict with a fallback author/committer identity when
    none is explicitly configured.

    "Explicitly configured" means `user.name` / `user.email` in git config, the
    GIT_AUTHOR_* / GIT_COMMITTER_* variables, or the EMAIL variable git honors.
    `git var GIT_AUTHOR_IDENT` is deliberately not used as the probe: on hosts
    whose hostname carries a domain (macOS `Powerhouse.local`), git synthesizes
    `<os-user>@<host>` from the password database, reports success, and the
    fallback would never fire — so the bootstrap commit's author depended on
    the machine it ran on. With explicit probes it is deterministic.
    """
    env = os.environ.copy()

    def configured(key: str) -> bool:
        proc = subprocess.run(["git", "config", "--get", key], cwd=root, capture_output=True, text=True, env=env)
        return proc.returncode == 0 and bool(proc.stdout.strip())

    has_name = configured("user.name")
    has_email = configured("user.email") or bool(env.get("EMAIL", "").strip())
    author_ok = bool(env.get("GIT_AUTHOR_NAME")) or has_name
    author_email_ok = bool(env.get("GIT_AUTHOR_EMAIL")) or has_email
    committer_ok = bool(env.get("GIT_COMMITTER_NAME")) or has_name
    committer_email_ok = bool(env.get("GIT_COMMITTER_EMAIL")) or has_email
    if not (author_ok and author_email_ok):
        env.setdefault("GIT_AUTHOR_NAME", "Signoff Bot")
        env.setdefault("GIT_AUTHOR_EMAIL", "signoff@example.com")
    if not (committer_ok and committer_email_ok):
        env.setdefault("GIT_COMMITTER_NAME", "Signoff Bot")
        env.setdefault("GIT_COMMITTER_EMAIL", "signoff@example.com")
    return env


def _rollback_scaffold(
    root: Path,
    original_branch: Optional[str],
    target_branch: str,
    scaffold_paths: list[Path],
    preexisting: set[Path],
    preexisting_dirs: Optional[set[Path]] = None,
    preexisting_skill_dirs: Optional[dict[Path, list[Path]]] = None,
    scaffold_started: bool = True,
    original_head: Optional[str] = None,
    bootstrap_branch: Optional[str] = None,
) -> list[str]:
    """Undo a partial init when a step after branch creation fails.

    Without this, an offline vendor clone (or any post-branch failure) strands
    the repository on the setup branch with half-written, unstaged scaffold
    files. This restores the repository to exactly the state init found it in:
    paths init created are removed, tracked files it overwrote (e.g. the README
    badge) are reverted to HEAD, and the original branch is restored with the
    abandoned setup branch dropped.

    When failure occurs before any scaffold mutations begin (scaffold_started=False),
    pre-scaffolding failures require only branch cleanup: file removal/restoration
    and directory pruning are skipped entirely so pre-existing untracked files and
    empty directories are never disturbed.

    ``original_head`` is the commit SHA HEAD pointed at when init started; it is
    required to restore a detached HEAD exactly (the setup branch was created
    from the base branch, whose tip may differ from the detached commit).
    ``bootstrap_branch`` names the branch whose first commit init itself created
    on an unborn repository; that ref is deleted so the repository is left
    unborn again, exactly as found.

    Local git state only — a GitHub ruleset already created via `gh` is idempotent
    and left in place. Best-effort: every step is attempted and failures are
    returned so the caller can report incomplete recovery without masking the
    original exception.
    """
    failures: list[str] = []

    def run_git(args: list[str], action: str) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        except OSError as exc:
            failures.append(f"{action}: {exc}")
            return subprocess.CompletedProcess(["git", *args], 127, "", str(exc))
        if proc.returncode != 0:
            detail = proc.stderr.strip() or f"exit code {proc.returncode}"
            failures.append(f"{action}: {detail}")
        return proc

    if scaffold_started:
        # 0. Unstage everything init may have `git add`ed. A failure after
        # stage_signoff_files (the staged-paths check or the commit itself)
        # otherwise leaves index entries for files the steps below delete,
        # and `git status` reports the repository as dirty after "rollback".
        # `git reset -q -- <paths>` restores the index for those paths from
        # HEAD (dropping entries HEAD does not have) and touches nothing else;
        # HEAD is still the setup branch's start commit here.
        staged_rels = sorted({p.relative_to(root).as_posix() for p in scaffold_paths})
        run_git(["reset", "-q", "--", *staged_rels], "unstage scaffold paths")
        # 1. Undo file scaffolding.
        for path in scaffold_paths:
            if path in preexisting:
                rel = path.relative_to(root).as_posix()
                if any(path == root / cand for cand in SKILL_DEST_CANDIDATES):
                    # Pre-existing skill destination: completely remove the destination
                    # directory so newly written untracked files (e.g. VENDORED-FROM)
                    # and newly vendored ignored files are cleared, then restore tracked
                    # content from HEAD.
                    # Policy A's Step 0 validation and vendor_skill's defensive post-checkout
                    # re-check prevent a symlink destination from being vendored. If either
                    # Policy A validation changes, re-audit this removal order so rmtree never
                    # attempts to traverse or silently ignore a symlink.
                    try:
                        if path.is_symlink() or path.is_file():
                            path.unlink(missing_ok=True)
                        elif path.is_dir():
                            shutil.rmtree(path)
                    except OSError as exc:
                        failures.append(f"remove managed destination {rel}: {exc}")
                    checkout_proc = run_git(
                        ["checkout", "HEAD", "--", rel],
                        f"restore managed destination {rel}",
                    )
                    if (
                        checkout_proc.returncode == 0
                        and preexisting_skill_dirs
                        and path in preexisting_skill_dirs
                    ):
                        for rel_dir in preexisting_skill_dirs[path]:
                            try:
                                (path / rel_dir).mkdir(parents=True, exist_ok=True)
                            except OSError as exc:
                                failures.append(f"restore empty directory {rel}/{rel_dir}: {exc}")
                else:
                    # Ordinary pre-existing files (e.g. README.md)
                    run_git(["checkout", "HEAD", "--", rel], f"restore {rel}")
            else:
                failure = _remove_scaffold_path(path)
                if failure:
                    failures.append(failure)
        # 2. Prune directories init may have created, leaving user content intact.
        for directory in (
            root / ".github" / "workflows",
            root / ".github",
            root / ".git-signoff",
            root / ".agents" / "skills" / "git-signoff",
            root / ".agents" / "skills",
            root / ".agents",
            root / ".claude" / "skills" / "git-signoff",
            root / ".claude" / "skills",
            root / ".claude",
        ):
            if preexisting_dirs is None or directory not in preexisting_dirs:
                failure = _prune_empty_dir(directory)
                if failure:
                    failures.append(failure)
    # 3. Restore the starting branch and drop the abandoned setup branch.
    if original_branch:
        run_git(["checkout", original_branch], f"restore branch {original_branch}")
        run_git(["branch", "-D", target_branch], f"delete abandoned branch {target_branch}")
        if bootstrap_branch:
            # Init created this branch's only commit on an unborn repository.
            # Dropping the ref (HEAD still points at it symbolically) returns
            # the repository to its unborn state.
            run_git(
                ["update-ref", "-d", f"refs/heads/{bootstrap_branch}"],
                f"undo bootstrap commit on {bootstrap_branch}",
            )
    else:
        # Detached HEAD at start: re-detach at the exact original commit. The
        # setup branch was cut from the base branch, so detaching at the
        # current commit would strand HEAD on the base branch's tip instead.
        detach = ["checkout", "--detach"] + ([original_head] if original_head else [])
        run_git(detach, "restore detached HEAD")
        run_git(["branch", "-D", target_branch], f"delete abandoned branch {target_branch}")

    rels = sorted({path.relative_to(root).as_posix() for path in scaffold_paths})
    try:
        status = subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all", "--ignored=matching", "--", *rels],
            cwd=root,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        failures.append(f"verify rollback state: {exc}")
    else:
        if status.returncode != 0:
            failures.append(f"verify rollback state: {status.stderr.strip() or f'exit code {status.returncode}'}")
        elif status.stdout.strip():
            failures.append(f"managed paths remain dirty after rollback: {status.stdout.strip()}")

    return failures


def run_init(
    repo_root: Optional[Path] = None,
    profile_id: Optional[str] = None,
    branch: str = "git-signoff/init",
    slug: Optional[str] = None,
    skip_ruleset: bool = False,
    skip_badge: bool = False,
    allow_dirty: bool = False,
    non_interactive: bool = False,
    open_browser: bool = False,
    skill_source: Optional[Path] = None,
    skill_target: str = "auto",
    integration_branch: Optional[str] = None,
    interview: Optional[str] = None,
) -> InitResult:
    ctx = detect_git_context(repo_root)
    root = ctx.root
    effective_slug = slug or ctx.slug
    # The integration branch (what pull requests merge into) is chosen once,
    # here, and written to .git-signoff/config.json; the workflow's push
    # filter, the ruleset's target, the setup branch's base, and attest.py's
    # fallback reference all read that one choice.
    if integration_branch:
        chosen_integration = integration_branch
    else:
        chosen_integration = prompt_user(
            "Integration branch (the branch pull requests merge into)",
            default=ctx.default_branch,
            non_interactive=non_interactive,
        )
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$", chosen_integration):
        raise RuntimeError(f"Invalid integration branch name: {chosen_integration!r}")
    ctx.default_branch = chosen_integration

    # Whether a signoff may skip the interview is chosen here as well, and
    # written to both places that read it (the workflow and the config). The
    # word offered is what the repository does today, on the commit the setup
    # branch will start from: a workflow already installed there keeps its
    # setting (`optional` when omitted, `required` when set so), and on a first
    # install the default is `optional`. An answer that is neither word stops
    # the run.
    if interview:
        chosen_interview = interview
    else:
        if not non_interactive:
            print("  May a signoff skip the interview? A skip is recorded in the attestation and the check reports it.")
            print("    optional: yes.   required: no, every signoff answers the interview.")
        chosen_interview = prompt_user(
            "Interview (optional or required)",
            default=existing_interview_setting(root, setup_base(root, ctx.default_branch)) or INTERVIEW_DEFAULT,
            non_interactive=non_interactive,
        )
    chosen_interview = chosen_interview.strip().lower()
    if chosen_interview not in INTERVIEW_SETTINGS:
        raise RuntimeError(f"Invalid interview setting: {chosen_interview!r} (expected 'optional' or 'required')")

    if ctx.is_unborn:
        staged = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if staged.returncode == 0 and staged.stdout.strip():
            raise RuntimeError(
                "Cannot initialize unborn repository with staged changes; unstage or commit them first."
            )

    # Step 0.1: Clean tree guard
    ensure_clean_working_tree(root, allow_dirty=allow_dirty)

    # Step 0.2: Resolve skill destinations
    resolved_dests = resolve_skill_destinations(
        root,
        skill_target=skill_target,
        non_interactive=non_interactive,
    )

    scaffold_paths = [
        root / ".github" / "workflows" / "git-signoff.yml",
        root / ".github" / "workflows" / "git-signoff-notes.yml",
        root / ".git-signoff" / "profile.md",
        root / CONFIG_RELPATH,
        root / ".git-signoff" / "ruleset.json",
        *resolved_dests,
        root / "README.md",
    ]

    # Step 0.3: Policy A verification before branch creation
    for dest in resolved_dests:
        validate_policy_a(dest, root, allow_dirty=allow_dirty)
    # Scaffold writers must not write through a symlink out of the repository;
    # refuse here so nothing (no branch, no bootstrap commit) is created first.
    symlink_checked = [
        root / ".github" / "workflows" / "git-signoff.yml",
        root / ".github" / "workflows" / "git-signoff-notes.yml",
        root / ".git-signoff" / "profile.md",
        root / CONFIG_RELPATH,
    ]
    if not skip_ruleset:
        symlink_checked.append(root / ".git-signoff" / "ruleset.json")
    if effective_slug and not skip_badge:
        symlink_checked.append(root / "README.md")
    for target in symlink_checked:
        ensure_no_symlink_in_path(root, target)

    # Step 0.4: Guard the mutation boundary even when --allow-dirty is set.
    ensure_mutation_boundary_clean(root, scaffold_paths)

    # Step 0.5: Unborn repository bootstrap. This is the first mutation and runs
    # only after every guard above has passed, so a guard failure leaves an
    # unborn repository exactly as found (no permanent commit).
    bootstrap_branch: Optional[str] = None
    if ctx.is_unborn:
        subprocess.run(
            ["git", "symbolic-ref", "HEAD", f"refs/heads/{ctx.default_branch}"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        c_proc = subprocess.run(
            ["git", "commit", "--allow-empty", "-m", f"chore: initialize {ctx.default_branch}"],
            cwd=root,
            capture_output=True,
            text=True,
            env=_get_commit_env(root),
        )
        if c_proc.returncode != 0:
            raise RuntimeError(f"Failed to create initial commit on {ctx.default_branch}: {c_proc.stderr.strip()}")
        ctx.current_branch = ctx.default_branch
        ctx.is_unborn = False
        bootstrap_branch = ctx.default_branch

    # Capture the concrete commit HEAD points at so a detached HEAD can be
    # restored exactly on rollback (a branch name alone cannot express it).
    head_proc = subprocess.run(["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=root, capture_output=True, text=True)
    original_head: Optional[str] = head_proc.stdout.strip() if head_proc.returncode == 0 else None

    # Step 0.6: Checkout target branch FIRST before scaffolding any files
    target_branch = resolve_branch_name(root, branch)
    base_ref = ctx.default_branch
    start = setup_base(root, base_ref)
    if start:
        proc = subprocess.run(["git", "checkout", "--no-track", "-b", target_branch, start], cwd=root, capture_output=True, text=True)
    else:
        print(f"  ℹ️  Notice: Base branch '{base_ref}' not found locally or on origin; branching '{target_branch}' from HEAD.")
        proc = subprocess.run(["git", "checkout", "--no-track", "-b", target_branch], cwd=root, capture_output=True, text=True)

    if proc.returncode != 0:
        raise RuntimeError(f"Failed to create branch '{target_branch}': {proc.stderr.strip()}")

    # The branch now exists and later steps write files onto it. If any of them
    # fails (most commonly an offline vendor clone), roll the whole thing back
    # so the run is atomic: either a complete setup commit or no trace at all.
    preexisting = {p for p in scaffold_paths if p.exists()}
    ancestor_candidates = [
        root / ".github",
        root / ".github" / "workflows",
        root / ".git-signoff",
        root / ".claude",
        root / ".claude" / "skills",
        root / ".claude" / "skills" / "git-signoff",
        root / ".agents",
        root / ".agents" / "skills",
        root / ".agents" / "skills" / "git-signoff",
    ]
    preexisting_dirs = {d for d in ancestor_candidates if d.is_dir()}
    preexisting_skill_dirs: dict[Path, list[Path]] = {}
    scaffold_started = False
    ruleset_res: RulesetResult | None = None
    try:
        preexisting_skill_dirs = {
            dest: [d.relative_to(dest) for d in sorted(dest.rglob("*")) if d.is_dir()]
            for dest in resolved_dests
            if dest.is_dir()
        }
        # Step 3: Profile selection
        rec_profile = detect_recommended_profile(root)
        effective_profile = profile_id or rec_profile
        print("\n[2/5] 📦 Selecting interview profile...")
        print(f"  Recommended profile: {rec_profile}")
        if not non_interactive and profile_id is None:
            print("  1) domain-science (research, physics, ML, climate, math)")
            print("  2) software-general (classic engineering, APIs, algorithms)")
            choice = prompt_user("Select profile number or name", default=rec_profile, non_interactive=non_interactive)
            if choice in ("1", "domain-science"):
                effective_profile = "domain-science"
            elif choice in ("2", "software-general"):
                effective_profile = "software-general"
        print(f"  Active profile: {effective_profile}")

        # Step 4: Scaffold files
        scaffold_started = True
        scaffold_workflow(root, default_branch=ctx.default_branch, interview=chosen_interview)
        scaffold_notes_workflow(root, default_branch=ctx.default_branch)
        scaffold_profile(root, profile_id=effective_profile)
        scaffold_config(root, integration_branch=ctx.default_branch, interview=chosen_interview)
        vendor_skill(root, source=skill_source, destinations=resolved_dests, allow_dirty=allow_dirty)
        if effective_slug and not skip_badge:
            inject_readme_badge(root, slug=effective_slug)

        # Step 5: Ruleset setup
        ruleset_res = setup_ruleset(
            root,
            slug=effective_slug,
            open_browser=open_browser,
            skip_ruleset=skip_ruleset,
            integration_branch=ctx.default_branch,
        )

        # Step 6: Stage and commit
        stage_signoff_files(root, destinations=resolved_dests)
        ensure_only_scaffold_paths_staged(root, scaffold_paths)
        commit_proc = subprocess.run(
            ["git", "commit", "-m", "chore: scaffold git signoff attestation"],
            cwd=root,
            capture_output=True,
            text=True,
            env=_get_commit_env(root),
        )
        if commit_proc.returncode != 0:
            raise RuntimeError(f"Git commit failed: {commit_proc.stderr.strip()}")
    except BaseException:
        rollback_failures = _rollback_scaffold(
            root,
            ctx.current_branch,
            target_branch,
            scaffold_paths,
            preexisting,
            preexisting_dirs=preexisting_dirs,
            preexisting_skill_dirs=preexisting_skill_dirs,
            scaffold_started=scaffold_started,
            original_head=original_head,
            bootstrap_branch=bootstrap_branch,
        )
        restored = ctx.current_branch or "the previous state"
        if rollback_failures:
            print("  ⚠️  Rollback incomplete; inspect the repository before continuing:", file=sys.stderr)
            for failure in rollback_failures:
                print(f"    - {failure}", file=sys.stderr)
        else:
            print(f"  ↩️  Rolled back partial setup; local Git state restored to '{restored}'.", file=sys.stderr)
        if ruleset_res is not None and ruleset_res.status == "created":
            print(
                "  ⚠️  GitHub ruleset 'Signoff Enforcement' remains configured; "
                "rollback only restores local Git state.",
                file=sys.stderr,
            )
        raise

    pr_url = f"https://github.com/{effective_slug}/compare/{ctx.default_branch}...{target_branch}?expand=1" if effective_slug else None

    return InitResult(
        success=True,
        branch=target_branch,
        ruleset=ruleset_res,
        pr_url=pr_url,
        destinations=resolved_dests,
        interview=chosen_interview,
    )


def parse_args(args: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Zero-touch repository initializer for /git-signoff.")
    parser.add_argument("--profile", choices=["domain-science", "software-general"], help="Interview profile ID")
    parser.add_argument("--branch", default="git-signoff/init", help="Feature branch name (default: git-signoff/init)")
    parser.add_argument(
        "--integration-branch",
        help="Branch pull requests merge into; written to .git-signoff/config.json and used by the workflow, "
        "the ruleset, and attest.py (default: detected, confirmed interactively)",
    )
    parser.add_argument(
        "--interview",
        choices=INTERVIEW_SETTINGS,
        help="Whether a signoff may skip the interview: 'optional' lets it, and the skip is recorded and reported by the "
        "check; 'required' does not. Written to the workflow and to .git-signoff/config.json (default: asked; "
        "without a prompt, what the installed workflow does, or 'optional' on a first install)",
    )
    parser.add_argument("--skip-ruleset", action="store_true", help="Skip GitHub Ruleset creation")
    parser.add_argument("--skip-badge", action="store_true", help="Skip README badge injection")
    parser.add_argument("--allow-dirty", action="store_true", help="Allow running on dirty working tree")
    parser.add_argument("--non-interactive", action="store_true", help="Run without interactive prompts")
    parser.add_argument("--open-browser", action="store_true", help="Open GitHub settings in browser if manual fallback is needed")
    parser.add_argument("--skill-source", type=Path, help="Local skills/git-signoff folder to vendor (offline installs; default: shallow clone)")
    parser.add_argument("--skill-target", choices=["auto", "claude", "agents", "both"], default="auto", help="Harness destination target (default: auto)")
    parser.add_argument("--verbose", action="store_true", help="On error, print the exception type and traceback")
    return parser.parse_args(args)


def main() -> int:
    args = parse_args(sys.argv[1:])
    print("=" * 60)
    print("🚀 signoff init — Git Signoff Attestation (GSA) Setup")
    print("=" * 60)
    
    try:
        print("\n[1/5] 🔍 Detecting repository context...")
        res = run_init(
            profile_id=args.profile,
            branch=args.branch,
            skip_ruleset=args.skip_ruleset,
            skip_badge=args.skip_badge,
            allow_dirty=args.allow_dirty,
            non_interactive=args.non_interactive,
            open_browser=args.open_browser,
            skill_source=args.skill_source,
            skill_target=args.skill_target,
            integration_branch=args.integration_branch,
            interview=args.interview,
        )
        print(f"\n[3/5] 🌿 Created feature branch '{res.branch}' with scaffold commit.")
        root_dir = Path.cwd()
        try:
            root_dir = detect_git_context().root
        except Exception:
            pass
        dests_str = ", ".join(str(d.relative_to(root_dir)) for d in res.destinations) or ".claude/skills/git-signoff"
        print(f"[4/5] 📝 Scaffolded the verify and notes-recovery workflows, the profile and config, and vendored the /git-signoff skill into {dests_str}.")
        hint = single_destination_hint(root_dir, res.destinations, args.skill_target)
        if hint:
            print(f"  ℹ️  {hint}")
        if res.interview == "optional":
            print(
                "  ℹ️  Interview: optional. A signoff may record that the interview was skipped, and the check accepts "
                "it and says so. Re-run with --interview required to turn that off."
            )
        else:
            print("  ℹ️  Interview: required. Only a signoff with an interview satisfies the check.")
        
        # Surfacing ruleset status
        if res.ruleset.status == "created":
            print("[5/5] 🛡️  Created GitHub ruleset 'Signoff Enforcement' via gh CLI.")
        elif res.ruleset.status == "already_exists":
            print("[5/5] 🛡️  GitHub ruleset 'Signoff Enforcement' already configured.")
        elif res.ruleset.status == "skipped":
            print("[5/5] 🛡️  GitHub ruleset setup skipped.")
        elif res.ruleset.status == "fallback_manual":
            print(f"[5/5] 🛡️  Manual Ruleset Setup Required: Open {res.ruleset.rules_url} to import .git-signoff/ruleset.json")
        elif res.ruleset.status == "mismatch":
            print(
                f"[5/5] 🛡️  GitHub ruleset 'Signoff Enforcement' {res.ruleset.detail}. Not edited — open "
                f"{res.ruleset.rules_url} and retarget it (or import .git-signoff/ruleset.json)."
            )

        print("\n" + "=" * 60)
        print("✅ Signoff initialization complete!")
        print("=" * 60)
        print(f"\nBranch created: {res.branch}")
        print("\nNext Steps:")
        remote_proc = subprocess.run(["git", "remote"], cwd=root_dir, capture_output=True, text=True)
        has_origin = "origin" in remote_proc.stdout.split()
        if has_origin:
            print(f"  1. Push branch: git push -u origin {res.branch}")
        else:
            print("  1. Configure remote and push:")
            print("     git remote add origin <url>")
            print(f"     git push -u origin {res.branch}")
        print("  2. Run /git-signoff on this branch to review and attest your setup before merging")
        if res.pr_url:
            print(f"  3. Open PR:     {res.pr_url}")
        return 0

    except Exception as e:
        print(f"\n❌ Error during initialization: {e}", file=sys.stderr)
        if args.verbose:
            print(f"   ({type(e).__module__}.{type(e).__qualname__})", file=sys.stderr)
            traceback.print_exc()
        else:
            print("   Re-run with --verbose for the exception type and traceback.", file=sys.stderr)
        return 1



if __name__ == "__main__":
    sys.exit(main())
