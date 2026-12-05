"""Contract tests for the project website (Phase 5 Gate 1).

The site is a self-contained static page: no external requests (fonts,
scripts, styles), and its load-bearing content — the per-repo install
channel, spec, badge — must stay in sync with the README's claims.
"""

import os
import re

SITE = os.path.join(os.path.dirname(__file__), "..", "..", "site", "index.html")


def _html():
    with open(SITE, encoding="utf-8") as f:
        return f.read()


def test_site_exists_and_is_single_page():
    assert os.path.exists(SITE)


def test_site_is_self_contained():
    html = _html()
    # No external stylesheets, scripts, fonts, or images: resource tags may
    # only use inline content or data: URIs (the favicon's SVG namespace URL
    # inside its data: URI is not a network fetch).
    for tag in re.findall(r"<(?:link|script|img)\b[^>]*>", html):
        assert not re.search(r"(?:src|href)\s*=\s*[\"']https?://", tag), (
            f"external resource: {tag}"
        )


def test_site_covers_install_channel_and_links():
    html = _html()
    # Candidate distribution channels: skill folders vendored into target repo.
    assert ".claude/skills/git-signoff/" in html
    assert "raw.githubusercontent.com/jerrylin96/git-signoff/init-v11/init.py" in html
    assert ".agents/skills/git-signoff" in html
    assert "skills/git-signoff/specs/gsa-core.md" in html
    assert "HARNESSES.md" in html
    # Retired account-scoped channels must not resurface as install paths.
    assert "signoff.zip" not in html
    assert "/plugin install" not in html


def test_site_covers_audit_walkthrough():
    html = _html()
    assert 'id="audit"' in html
    assert 'href="#audit"' in html
    assert "--audit" in html
    assert "--export" in html


def test_site_advertises_badge_and_verifier():
    html = _html()
    assert 'aria-label="Badge reading: git-signoff, passing"' in html
    assert '<span class="l">git-signoff</span><span class="r">passing</span>' in html
    assert "name: git-signoff\n" in html
    for legacy in ("attested by humans", "signed off by humans"):
        assert legacy not in html, f"the badge is named 'git-signoff'; the site must not show {legacy!r}"
    assert "jerrylin96/git-signoff/verify@verify-v1.8" in html
    assert "verify@main" not in html, "site must show the pinned verifier tag, like README and the scaffold"


# What a pass means is said in three places: the site's badge note, the
# README of the action, and the specification. They have to say the same, and
# none may say more than the check establishes.

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..", "..")


def _doc(name):
    with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as f:
        return " ".join(f.read().split())  # one line: a claim must not hide in a line break


def _plain(fragment):
    return " ".join(re.sub(r"<[^>]+>", "", fragment).split())


def test_site_and_readme_say_what_a_green_badge_is_evidence_of():
    """One badge serves both interview settings. It is evidence of a record:
    a completed interview, or under `interview: optional` a completed
    interview or a recorded skip, with a named human's declared
    accountability. It is not proof that anyone understands the code."""
    note = re.search(r'<span class="badge-note">(.*?)</span>', _html(), re.S)
    assert note, "the site's badge note is gone"
    readme = _doc("verify/README.md")
    section = re.search(r"## What a green badge means — and doesn't (.*?) A pass is a statement about one commit", readme)
    assert section, "verify/README.md no longer has the section on what a green badge means"
    for where, text in (("site/index.html", _plain(note.group(1))), ("verify/README.md", section.group(1))):
        assert "interview: required" in text and "interview: optional" in text, where
        assert "accountability" in text and "skip" in text, where
        assert re.search(r"not proof that (the code is understood|this person understands the code)", text), where
        for claim in ("understood this code", "a named human understands it", "no more, no less", "exactly the claim"):
            assert claim not in text, f"{where} claims understanding outright: {claim!r}"


def test_docs_say_that_the_base_is_recorded_and_not_what_coverage_is_bound_to():
    """Signoff-Base-SHA is a mandatory trailer, so an attestation does name a
    base. What the check does not do is bind a tree match to it."""
    for name in ("verify/README.md", "skills/git-signoff/specs/gsa-core.md", "CHANGELOG.md"):
        text = _doc(name)
        for wrong in ("names a commit and a tree, not a base", "names a commit and a tree but no base"):
            assert wrong not in text, f"{name}: {wrong!r}"
        consequence = re.search(r"restores (a tree attested earlier|an earlier attested tree)", text)
        assert consequence, f"{name} no longer says what follows from it"
        reason = text[max(0, consequence.start() - 600):consequence.start()]
        for trailer in ("`Signoff-Base-SHA`", "`Signoff-Reviewed-Commit-SHA`", "`Signoff-Reviewed-Tree-SHA`"):
            assert trailer in reason, f"{name}: the reason given does not name {trailer}"


def test_site_section_numbers_are_sequential():
    html = _html()
    nums = re.findall(r'<span class="num">(\d+)</span>', html)
    assert nums, "No section numbers found"
    expected = [f"{i:02d}" for i in range(1, len(nums) + 1)]
    assert nums == expected
    assert len(nums) == len(set(nums)), "Duplicate section numbers detected"


def test_site_has_no_unrendered_latex():
    html = _html()
    # Unrendered LaTeX math ($...$) must not appear on the website since no math renderer is loaded.
    assert not re.search(r"\$[^$\n]+\$", html), "Unrendered LaTeX math syntax found in site HTML"


def test_pages_workflow_deploys_site_dir():
    wf = os.path.join(
        os.path.dirname(__file__), "..", "..", ".github", "workflows", "pages.yml"
    )
    with open(wf, encoding="utf-8") as f:
        content = f.read()
    assert "actions/deploy-pages" in content
    assert "path: site" in content
