"""Every path and subcommand the docs tell you to run must exist.

The quickstart is the first five minutes of anyone reproducing this -- an examiner, or
the person running the demo -- and it is the part of the repository nothing executes. A
renamed script or a dropped fixture breaks it silently: the file still reads correctly,
and the failure surfaces as `No such file or directory` in front of whoever was asked to
trust the results.

This is the same defect class as the stale figures in docs/RESULTS.md, one level down.
There the prose disagreed with the artefacts; here it disagrees with the tree. Both were
kept true by convention, and convention is what `scripts/results_table.py --check` exists
to replace.

Not a smoke test: nothing here runs a pipeline. It asserts only that what the docs name
is present, which is cheap enough to run on every commit.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ("README.md", "docs/DEMO.md")

# Tokens that look like repository paths inside a ```bash block.
PATH_TOKEN = re.compile(
    r"\b((?:scripts|fixtures|bench|tools|patterns|docs|corpus)/[A-Za-z0-9_./-]+)")
SUBCOMMAND = re.compile(r"solsmith(?:\.cli)? ([a-z]+)")

# Paths a reader is told to *create*, so their absence is correct in a fresh checkout.
CREATED_BY_THE_READER = {
    "corpus/",          # scripts/fetch_corpus.sh writes this
}


def bash_blocks(doc: str) -> list[str]:
    return re.findall(r"```bash\n(.*?)```", (ROOT / doc).read_text(), re.DOTALL)


@pytest.mark.parametrize("doc", DOCS)
def test_every_path_the_docs_tell_you_to_run_exists(doc):
    missing = []
    for block in bash_blocks(doc):
        for token in PATH_TOKEN.findall(block):
            token = token.rstrip(".,;:")
            # Placeholders (`--corpus <dir>`), globs and shell expansions are not paths.
            if any(c in token for c in "<>*$"):
                continue
            if any(token.startswith(p) for p in CREATED_BY_THE_READER):
                continue
            if not (ROOT / token).exists():
                missing.append(token)
    assert not missing, (
        f"{doc} tells the reader to use paths that are not in the tree: {sorted(set(missing))}")


@pytest.mark.parametrize("doc", DOCS)
def test_every_cli_subcommand_the_docs_name_is_real(doc):
    from solsmith.cli import build_parser

    action = next(a for a in build_parser()._actions if a.choices and "analyse" in a.choices)
    known = set(action.choices)

    named = {c for block in bash_blocks(doc) for c in SUBCOMMAND.findall(block)}
    assert named, f"no `solsmith <cmd>` invocations found in {doc}; has the format changed?"
    unknown = named - known
    assert not unknown, (
        f"{doc} documents subcommands the CLI does not have: {sorted(unknown)} "
        f"(known: {sorted(known)})")
