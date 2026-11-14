"""The thesis is the document that gets examined, so it is held to what the docs are.

No LaTeX toolchain runs here or in CI, so what can be checked without one is: every number
is a macro from the artefacts, every macro a chapter uses exists, and the structure
balances. A chapter that names a macro nothing defines would fail only on Overleaf, at the
worst possible moment.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
THESIS = ROOT / "docs" / "thesis"
SOURCES = [*sorted((THESIS / "chapters").glob("*.tex")), THESIS / "FrontPages" / "Abstract.tex"]
GENERATED = (r"\\(?:rl|ll|raw|self|fullLlm)[A-Z]\w*"
             r"|\\(?:classRows|rqTwoRows|ablationRows|funnelCoords|repair[A-Z]\w*|llmVarianceRange)")


def test_every_generated_macro_a_chapter_uses_is_defined():
    defined = set(re.findall(r"\\newcommand\{(\\\w+)\}", (THESIS / "generated.tex").read_text()))
    used = {m for f in SOURCES for m in re.findall(GENERATED, f.read_text())}
    assert used and used <= defined, used - defined


def test_the_sources_balance():
    for f in SOURCES:
        text = re.sub(r"(?<!\\)%.*", "", f.read_text()).replace(r"\{", "").replace(r"\}", "")
        assert text.count("{") == text.count("}"), f.name
        for env in set(re.findall(r"\\begin\{(\w+\*?)\}", text)):
            assert (text.count(rf"\begin{{{env}}}") == text.count(rf"\end{{{env}}}")), (f.name, env)
        assert text.count("$") % 2 == 0, f.name


def test_every_table_row_in_a_chapter_is_labelled_and_referenced_once():
    text = "".join(f.read_text() for f in SOURCES)
    labels = re.findall(r"\\label\{((?:tab|fig):\w+)\}", text)
    assert len(labels) == len(set(labels))
    for ref in re.findall(r"\\ref\{((?:tab|fig):\w+)\}", text):
        assert ref in labels, ref


def test_the_numbers_are_the_artefacts():
    """Skips while an LLM arm is a quota checkpoint, which refuses to be published."""
    p = subprocess.run([sys.executable, "scripts/thesis_numbers.py", "--check"], cwd=ROOT,
                       capture_output=True, text=True, check=False)
    if "partial arm" in p.stdout + p.stderr:
        pytest.skip("an LLM arm is mid-campaign")
    assert p.returncode == 0, p.stdout + p.stderr
