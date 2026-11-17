"""The HTTP front end.

Untested until now, which is a gap of a particular kind: the browser interface is the
only surface a reader of the thesis is likely to *see*, and it is also the one place the
pipeline is driven by attacker-controlled input -- the endpoint compiles and runs
Solidity the caller supplies. These are cheap in-process checks that it serves, that it
streams the stages the UI keys its progress off, and that it stays bound to localhost.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from solsmith.web.server import app


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def test_the_index_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert b"<" in r.content and len(r.content) > 1000


def test_examples_carry_their_source(client):
    """The UI populates its editor from this, so a path without source is a blank page."""
    r = client.get("/api/examples")
    assert r.status_code == 200
    examples = r.json()["examples"]
    assert examples, "no examples offered"
    for e in examples:
        assert e["name"] and e["path"]
        assert e["source"].strip(), f"{e['name']} has no source"


def test_examples_are_found_regardless_of_working_directory(client, tmp_path, monkeypatch):
    """The list was globbed from `Path("fixtures")`, which resolves against the cwd.

    Started from anywhere but the repo root, `solsmith serve` offered an empty list and
    gave no indication why.
    """
    monkeypatch.chdir(tmp_path)
    r = client.get("/api/examples")
    assert r.status_code == 200
    assert r.json()["examples"], "no examples found when cwd is not the repo root"


def test_generated_outputs_are_not_offered_as_examples(client):
    """`optimise` writes `X.optimised.sol` beside its input, in the fixture directory.

    Offering one back invites optimising an already-optimised contract and reporting no
    improvement, which looks like a broken tool.
    """
    names = [e["path"] for e in client.get("/api/examples").json()["examples"]]
    assert not [n for n in names if n.endswith(".optimised.sol")], names


def test_the_server_binds_only_to_loopback():
    """The endpoint compiles and executes caller-supplied contract code.

    That is the tool doing its job, and it is also arbitrary code execution, so the bind
    address is a security property rather than a default worth making configurable.
    """
    import inspect

    from solsmith.web import server

    src = inspect.getsource(server)
    assert "127.0.0.1" in src
    assert "0.0.0.0" not in src


# ───────────────────────────────────────────── request bounds

@pytest.mark.parametrize("body, why", [
    ({"source": ""}, "an empty contract"),
    ({"source": "x" * 1_000_001}, "a source over the 1 MB cap"),
    ({"source": "contract C {}", "patcher": "determinstic"}, "a misspelt patcher"),
    ({"source": "contract C {}", "alpha": 7}, "an alpha outside [0, 1]"),
    ({"source": "contract C {}", "beta": -0.1}, "a beta outside [0, 1]"),
])
def test_bad_requests_are_rejected_before_any_work(client, body, why):
    """Each of these used to reach `optimise`. A misspelt patcher scaffolded a Foundry
    project and measured a baseline before failing; an alpha of 7 was accepted and
    weighted gas seven times over."""
    r = client.post("/api/optimise", json=body)
    assert r.status_code == 422, f"{why} was accepted"


def test_a_second_run_is_refused_while_one_is_in_flight(client):
    """Concurrent runs contend for cores and the forge cache, and a round that crosses a
    timeout under contention reports a verdict it would not report alone."""
    from solsmith.web import server

    assert server._RUNNING.acquire(blocking=False), "lock held before the test began"
    try:
        r = client.post("/api/optimise", json={"source": "contract C {}"})
        assert r.status_code == 409
        assert "already running" in r.json()["detail"]
    finally:
        server._RUNNING.release()


def test_the_lock_and_the_scratch_directory_are_released_when_a_run_fails(
        client, monkeypatch):
    """A run that raises must not leave the server permanently busy, nor its input on
    disk -- the handler's scratch directory was never removed, on success or failure."""
    import tempfile

    from solsmith.web import server

    made: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def tracking_mkdtemp(*a, **kw):
        path = real_mkdtemp(*a, **kw)
        made.append(Path(path))
        return path

    def boom(*_a, **_kw):
        raise RuntimeError("input contract does not compile")

    monkeypatch.setattr(server.tempfile, "mkdtemp", tracking_mkdtemp)
    monkeypatch.setattr(server, "optimise", boom)
    monkeypatch.setattr(server, "open_graph", lambda emit: None)

    r = client.post("/api/optimise", json={"source": "contract C {}"})
    assert r.status_code == 200
    assert "does not compile" in r.text, "the failure was not streamed to the client"
    assert server._RUNNING.acquire(blocking=False), "the lock was left held"
    server._RUNNING.release()
    assert made and not made[0].exists(), "the scratch directory was left behind"


def test_the_demo_stays_off_the_graph_while_a_feedback_sweep_holds_it(monkeypatch):
    """A demo run writes FAILED_IN edges; during a feedback ablation those edges would
    become part of the measurement."""
    import os

    from solsmith import paths
    from solsmith.web import server

    lock = paths.GRAPH_EXPERIMENT_LOCK
    lock.parent.mkdir(parents=True, exist_ok=True)
    had = lock.read_text() if lock.exists() else None
    events: list[dict] = []
    try:
        lock.write_text(f"{os.getpid()} run_ablation --out-dir rq4-feedback")
        assert server.open_graph(events.append) is None
        assert events[-1]["connected"] is False and "measuring the graph" in events[-1]["detail"]

        lock.write_text("999999 a sweep that crashed")          # dead pid: ignored
        assert paths.graph_experiment_running() is None
    finally:
        if had is None:
            lock.unlink(missing_ok=True)
        else:
            lock.write_text(had)


# ------------------------------------------------------------------ the page itself
#
# The page is one static file with no build step and, until now, no test. Three defects
# sat in it through every rehearsal, each of them a field or an event the server sends
# correctly and the page mishandles -- the "declared but unwired" class, one layer up.

PAGE = Path(__file__).resolve().parents[1] / "solsmith" / "web" / "static" / "index.html"


@pytest.mark.parametrize("field, why", [
    ("usd_cost", "an LLM run showed neither its tokens nor its cost"),
    ("tokens", "an LLM run showed neither its tokens nor its cost"),
    ("verification_broken", "a verifier that never ran read as 'no verified improvement found'"),
    ("notes", "notes exist so failures are not absorbed silently; nobody could see them"),
    ("changed", "the page decides between a diff and 'left untouched' on it"),
])
def test_the_page_reads_what_the_report_carries_for_it(field, why):
    """`usd_cost` and `verification_broken` are properties, so `asdict` drops them and
    `server.run` adds them to the report by hand -- for the page, which read neither."""
    assert f"r.{field}" in PAGE.read_text(), why


def test_the_server_still_sends_the_fields_the_page_reads():
    """The other half of the test above: the names have to agree on both sides."""
    src = (PAGE.parents[1] / "server.py").read_text()
    for field in ("usd_cost", "verification_broken", "changed", "summary"):
        assert f'"{field}"' in src, f"server.run no longer adds {field!r} to the report"


def test_round_cards_are_keyed_on_the_round_not_the_function():
    """A function is often planned twice: the repair, then a gas rewrite. Cards were
    looked up by function name, so the second round's references and verdict were
    appended to the first round's card -- EtherLotto showed tier 3's refutation of the
    gas rewrite under the security repair, and an empty card for the round it belonged to."""
    page = PAGE.read_text()
    assert "getElementById(idFor(" not in page, "cards are looked up by function name again"
    assert "openRound[d.function]" in page


def test_a_compile_error_is_shown_the_way_solc_laid_it_out():
    """The pipeline reports solc's messages as a Python list repr. Shown raw, the error a
    visitor is most likely to meet was one line of escaped newlines. Runs the page's own
    function under node, on the message the server really sends."""
    import json
    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed; the page's script cannot be run here")
    fn = re.search(r"^function prettyError\(msg\) \{.*?^\}", PAGE.read_text(),
                   re.DOTALL | re.MULTILINE)
    assert fn, "prettyError is gone from the page"
    messages = {
        "one": ("RuntimeError: input contract does not compile: "
                + repr(["ParserError: Expected identifier but got ','\n --> src/A.sol:1:6:\n  |\n"])),
        "two": ("RuntimeError: input contract does not compile: "
                + repr(["ParserError: Expected type name\n --> src/A.sol:2:26:\n",
                        "Warning: SPDX license identifier not provided\n"])),
        "plain": "RuntimeError: nothing to optimise: the source declares no contract with code",
        "refused": "409: an optimisation is already running",
    }
    script = (fn.group(0) + "\nconst m = " + json.dumps(messages) + ";\n"
              "console.log(JSON.stringify(Object.fromEntries("
              "Object.entries(m).map(([k, v]) => [k, prettyError(v)]))));")
    out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True,
                                    check=True, timeout=30).stdout)
    assert out["one"]["head"] == "input contract does not compile"
    # solc's own lines, each on its own line, and the quoted comma intact: a naive split
    # on `', '` cuts the message in half at "got ','".
    assert out["one"]["body"].splitlines()[0] == "ParserError: Expected identifier but got ','"
    assert " --> src/A.sol:1:6:" in out["one"]["body"].splitlines()
    assert "\\n" not in out["one"]["body"]
    assert [ln for ln in out["two"]["body"].splitlines() if ln.startswith(("ParserError", "Warning"))] \
        == ["ParserError: Expected type name", "Warning: SPDX license identifier not provided"]
    assert out["plain"] == {"head": "nothing to optimise: the source declares no contract with code",
                            "body": ""}
    assert out["refused"]["head"].startswith("409:")
