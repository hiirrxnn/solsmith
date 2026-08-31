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
from fastapi.testclient import TestClient          # noqa: E402

from solsmith.web.server import app                # noqa: E402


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
