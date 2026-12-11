"""Release metadata must agree with itself.

The tree a release tag points at is what Zenodo archives, so the version
in `CITATION.cff` has to match `pyproject.toml` at every commit, and the
top `CHANGELOG.md` heading has to be either an "Unreleased" section or the
current version — never a stale earlier one. Standard library only (no
tomllib on Python 3.10): both files are read with regular expressions.
"""

import datetime
import os
import re

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _read(name):
    with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as fh:
        return fh.read()


def _pyproject_version():
    match = re.search(r'^version\s*=\s*"([^"]+)"\s*$', _read("pyproject.toml"), re.M)
    assert match, "pyproject.toml has no version"
    return match.group(1)


def _cff_field(name):
    match = re.search(rf"^{re.escape(name)}:\s*(.+?)\s*$", _read("CITATION.cff"), re.M)
    assert match, f"CITATION.cff has no top-level '{name}'"
    return match.group(1).strip().strip('"')


def test_citation_version_matches_pyproject():
    assert _cff_field("version") == _pyproject_version()


def test_helper_version_matches_pyproject():
    """`attest.py --version` is what a user can ask the vendored folder, and
    that folder is copied without pyproject.toml. The two are bumped together."""
    match = re.search(r'^VERSION = "([^"]+)"$', _read("skills/git-signoff/attest.py"), re.M)
    assert match, "attest.py has no VERSION"
    assert match.group(1) == _pyproject_version()


def test_citation_date_released_is_a_calendar_date():
    datetime.date.fromisoformat(_cff_field("date-released"))


def test_citation_license_is_one_spdx_identifier():
    """Zenodo builds each release's record from CITATION.cff and accepts one
    license there. A list, which the citation file format allows, makes
    Zenodo reject the whole release, and nothing in CI shows it: v0.6.0 was
    not archived for this reason. The value is the software's license, as in
    pyproject.toml; the specifications' Apache-2.0 license is stated in the
    README and in skills/git-signoff/specs/LICENSE."""
    match = re.search(r"^license:[ \t]*(\S.*?)[ \t]*$", _read("CITATION.cff"), re.M)
    assert match, "CITATION.cff's license must be one value on the 'license:' line, not a list"
    value = match.group(1).strip('"')
    assert re.fullmatch(r"[A-Za-z0-9.+-]+", value), f"CITATION.cff license {value!r} is not one SPDX identifier"
    project = re.search(r'^license\s*=\s*\{\s*text\s*=\s*"([^"]+)"\s*\}', _read("pyproject.toml"), re.M)
    assert project, "pyproject.toml has no license text"
    assert value == project.group(1)


def test_citation_points_at_this_repository():
    assert _cff_field("repository-code") == "https://github.com/jerrylin96/git-signoff"


def test_changelog_top_heading_is_unreleased_or_current_version():
    headings = re.findall(r"^## (.+)$", _read("CHANGELOG.md"), re.M)
    assert headings, "CHANGELOG.md has no '## ' headings"
    top = headings[0]
    version = _pyproject_version()
    assert top.startswith("Unreleased") or top.startswith(f"v{version} "), (
        f"top CHANGELOG heading {top!r} names neither 'Unreleased' nor v{version}"
    )


def test_readme_status_names_current_version():
    """The status paragraph says which release it describes."""
    status = re.search(r"^## Status & roadmap\n\n\*\*v([0-9.]+)\*\* ships", _read("README.md"), re.M)
    assert status, "README.md's status paragraph no longer starts with the version it describes"
    assert status.group(1) == _pyproject_version()


def test_readme_carries_the_citation_doi():
    doi = _cff_field("doi")
    assert re.fullmatch(r"10\.\d{4,9}/\S+", doi), f"CITATION.cff doi {doi!r} is not a DOI"
    assert f"https://doi.org/{doi}" in _read("README.md")


def test_citation_doi_is_the_badge_doi():
    """CITATION.cff's doi must be the concept DOI: the one the badge links to.
    A release cannot know its own version DOI (Zenodo mints it afterwards),
    so a tagged tree may only claim the DOI that represents all versions."""
    doi = _cff_field("doi")
    readme = _read("README.md")
    assert f"[![DOI](https://img.shields.io/badge/DOI-{doi.replace('/', '%2F')}-blue)](https://doi.org/{doi})" in readme


def test_citation_date_matches_changelog_release_date():
    """Once CHANGELOG.md carries a dated heading for the current version (the
    release-ready tree), CITATION.cff's date-released must be that date; a
    version bump that forgets the date would otherwise archive a wrong date
    on Zenodo. Before the heading is dated ("Unreleased"), there is nothing to
    compare against and the heading test above governs."""
    version = _pyproject_version()
    match = re.search(
        rf"^## v{re.escape(version)} — (\d{{4}}-\d{{2}}-\d{{2}})", _read("CHANGELOG.md"), re.M
    )
    if not match:
        return
    assert _cff_field("date-released") == match.group(1), (
        f"CITATION.cff date-released {_cff_field('date-released')} != CHANGELOG date {match.group(1)} for v{version}"
    )


def test_citation_file_shape_is_yaml_safe():
    """Not a YAML parser (none in the standard library): a narrow guard for
    the edits a regex test would otherwise let through and that Zenodo would
    reject only after the release, visibly on its own page and nowhere in CI.
    Tabs are invalid YAML indentation; indentation must step by two spaces;
    every unindented line must be a top-level `key:` entry."""
    text = _read("CITATION.cff")
    assert "\t" not in text, "CITATION.cff contains a tab; YAML indentation must be spaces"
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        assert indent % 2 == 0, f"CITATION.cff line {number}: indentation of {indent} is not a multiple of two"
        if indent == 0:
            assert re.match(r"^[a-z][a-z-]*:( |$)", line), f"CITATION.cff line {number}: not a top-level key: {line!r}"


def test_vendored_license_texts():
    """The skill folder is what adopters copy, so it carries its own license
    texts. The MIT copy must stay byte-identical to the root LICENSE (a name
    or year edit in one place only would ship two different notices), and
    the specification license must be the canonical Apache-2.0 text as
    published at https://www.apache.org/licenses/LICENSE-2.0.txt."""
    import hashlib

    assert _read("skills/git-signoff/LICENSE") == _read("LICENSE")
    digest = hashlib.sha256(_read("skills/git-signoff/specs/LICENSE").encode("utf-8")).hexdigest()
    assert digest == "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
