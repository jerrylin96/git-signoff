"""The citations must say the same thing wherever they appear.

There are two things to cite: the paper (on arXiv) and the software (archived
on Zenodo). `CITATION.cff` is the source for both: its top-level fields
describe the software, and its `preferred-citation` block names the paper.
The README's "Citing" section and the site's "Cite" section each show both,
as BibTeX and as one plain-text line. These tests fail when one copy is
edited and another is not. Standard library only, so `CITATION.cff` is read
with regular expressions, as in `test_release_metadata.py`.
"""

import html
import os
import re

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

NAMES = ("paper-bibtex", "paper-text", "software-bibtex", "software-text")
ZENODO_DOI = re.compile(r"10\.5281/zenodo\.\d+")


def _read(name):
    with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as fh:
        return fh.read()


def _cff_software(name):
    match = re.search(rf"^{re.escape(name)}:\s*(.+?)\s*$", _read("CITATION.cff"), re.M)
    assert match, f"CITATION.cff has no top-level '{name}'"
    return match.group(1).strip('"')


def _cff_paper():
    """The scalar fields of CITATION.cff's `preferred-citation` block."""
    block = re.search(r"^preferred-citation:\n((?: +.*\n?)+)", _read("CITATION.cff"), re.M)
    assert block, "CITATION.cff has no preferred-citation block"
    fields = dict(re.findall(r"^  ([a-z-]+): +(.+?)\s*$", block.group(1), re.M))
    return {key: value.strip('"') for key, value in fields.items()}


def _readme_citations():
    section = re.search(r"^## Citing\n(.*?)(?=^## )", _read("README.md"), re.M | re.S)
    assert section, "README.md has no '## Citing' section"
    blocks = re.findall(r"^```(bibtex|text)\n(.*?)\n```$", section.group(1), re.M | re.S)
    assert [kind for kind, _ in blocks] == ["bibtex", "text", "bibtex", "text"], (
        "README's Citing section must hold, in order: the paper as BibTeX and as text, "
        "then the software as BibTeX and as text"
    )
    return dict(zip(NAMES, (body for _, body in blocks), strict=True))


def _site_citations():
    blocks = re.findall(
        r'<pre class="cmd[^"]*" data-cite="([a-z-]+)"><code>(.*?)</code></pre>',
        _read("site/index.html"),
        re.S,
    )
    assert blocks, "site/index.html has no data-cite blocks"
    return {name: html.unescape(body) for name, body in blocks}


def _bib(entry, name):
    match = re.search(rf"^\s*{name}\s*=\s*\{{(.*)\}},?\s*$", entry, re.M)
    assert match, f"BibTeX entry has no '{name}' field:\n{entry}"
    return match.group(1)


def test_site_shows_the_readme_citations():
    """The site repeats the README's four citation blocks, character for
    character, so a reader gets the same citation from either."""
    assert _site_citations() == _readme_citations()


def test_software_citations_use_the_concept_doi():
    """The software is cited by the DOI in CITATION.cff, and no other Zenodo
    DOI appears in the citation file, the README or the site: a version DOI
    printed here would be stale after the next release."""
    doi = _cff_software("doi")
    cited = _readme_citations()
    assert _bib(cited["software-bibtex"], "doi") == doi
    assert cited["software-text"].endswith(f" https://doi.org/{doi}")
    for name in ("CITATION.cff", "README.md", "site/index.html"):
        other = set(ZENODO_DOI.findall(_read(name))) - {doi}
        assert not other, f"{name} shows a Zenodo DOI other than the concept DOI {doi}: {sorted(other)}"


def test_software_citations_name_no_version():
    """The concept DOI represents every version and resolves to the newest,
    so a version number beside it would name one release and link another."""
    cited = _readme_citations()
    for name in ("software-bibtex", "software-text"):
        assert not re.search(r"\bversion\b|\bv?\d+\.\d+\.\d+\b", cited[name], re.I), (
            f"{name} names a version:\n{cited[name]}"
        )


def test_software_citation_year_is_the_release_year():
    year = _cff_software("date-released")[:4]
    cited = _readme_citations()
    assert _bib(cited["software-bibtex"], "year") == year
    assert f"({year})" in cited["software-text"]
    assert _cff_software("title") in cited["software-text"]


def test_paper_citations_match_citation_file():
    paper = _cff_paper()
    cited = _readme_citations()
    bib = cited["paper-bibtex"]
    assert _bib(bib, "title").replace("{", "").replace("}", "") == paper["title"]
    assert _bib(bib, "year") == paper["year"]
    assert _bib(bib, "doi") == paper["doi"]
    assert _bib(bib, "url") == paper["url"]
    assert paper["url"].endswith("/" + _bib(bib, "eprint"))
    text = cited["paper-text"]
    assert paper["title"] in text
    assert f"({paper['year']})" in text
    assert text.endswith(f" https://doi.org/{paper['doi']}")


def test_software_bibtex_matches_the_entry_the_paper_uses():
    """The paper cites the software too. Its entry and the README's agree on
    everything but the year: the paper's bibliography is fixed at
    publication, while the README's year follows the newest release."""
    entry = re.search(r"^@misc\{gitSignoff2026,\n.*?^\}$", _read("paper/references.bib"), re.M | re.S)
    assert entry, "paper/references.bib has no gitSignoff2026 entry"

    def without_year(bibtex):
        return re.sub(r"^\s*year\s*=.*\n", "", bibtex, flags=re.M)

    assert without_year(entry.group(0)) == without_year(_readme_citations()["software-bibtex"])
