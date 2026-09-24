"""`solsmith doctor` and the fail-fast toolchain check.

A missing `forge` used to surface as `FileNotFoundError: 'forge'` from inside
`subprocess`, several frames below anything that said "Foundry"; in a corpus sweep it
became 143 identical error rows that read as a property of the contracts. These pin that
it is now named, once, with the fix.
"""
from __future__ import annotations

import pytest

from solsmith import doctor
from solsmith.config import CONFIG


@pytest.fixture
def forge_at():
    """Point the configured forge somewhere for one test, then put it back."""
    tools = CONFIG.tools
    original = tools.forge

    def _set(path: str) -> None:
        object.__setattr__(tools, "forge", path)

    yield _set
    object.__setattr__(tools, "forge", original)


def test_a_missing_forge_is_a_named_failure_with_a_fix(forge_at):
    forge_at("/nonexistent/forge")
    by_name = {c.name: c for c in doctor.checks()}
    assert by_name["forge"].status == doctor.FAIL
    assert "getfoundry.sh" in by_name["forge"].fix


def test_require_toolchain_names_the_tool_and_points_at_doctor(forge_at):
    forge_at("/nonexistent/forge")
    with pytest.raises(RuntimeError) as exc:
        doctor.require_toolchain()
    assert "forge" in str(exc.value) and "solsmith doctor" in str(exc.value)


def test_the_cli_exits_nonzero_when_a_required_check_fails(forge_at, capsys):
    from solsmith.cli import app

    forge_at("/nonexistent/forge")
    assert app(["doctor"]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_optional_gaps_warn_but_do_not_fail(monkeypatch):
    """No graph, no key: the pipeline still runs, so doctor must not call it broken."""
    monkeypatch.setattr(doctor, "_graph",
                        lambda: doctor.Check("neo4j", doctor.WARN, "unreachable"))
    monkeypatch.setattr(doctor, "_llm",
                        lambda: doctor.Check("llm", doctor.WARN, "no key"))
    results = doctor.checks()
    optional = {c.name: c.status for c in results if c.name in ("neo4j", "llm")}
    assert optional == {"neo4j": doctor.WARN, "llm": doctor.WARN}


def test_optimise_refuses_before_scaffolding_when_the_toolchain_is_missing(forge_at, tmp_path):
    from solsmith.optimise import optimise

    forge_at("/nonexistent/forge")
    with pytest.raises(RuntimeError, match="toolchain incomplete"):
        optimise(tmp_path / "absent.sol", patcher_kind="deterministic")


def test_rosetta_translation_is_named_rather_than_left_as_an_import_error(monkeypatch):
    """Under an Intel Homebrew bash the failure used to be `ImportError: ... incompatible
    architecture` from cbor2 or numpy, naming neither Rosetta nor bash."""
    import subprocess

    class _Translated:
        stdout = "1\n"

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Translated())
    check = doctor._rosetta()
    assert check.status == doctor.FAIL
    assert "Rosetta" in check.detail and "/bin/bash" in check.fix
    with pytest.raises(RuntimeError, match="Rosetta"):
        doctor.require_toolchain()


def test_native_execution_passes_the_architecture_check(monkeypatch):
    import subprocess

    class _Native:
        stdout = "0\n"

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Native())
    assert doctor._rosetta().status == doctor.OK
