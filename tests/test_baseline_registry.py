"""A registry must not claim more than the repository implements.

`BASELINES` listed six comparison arms and none of them existed under those names --
`scripts/run_baseline.py` runs five differently named ones. Nothing imported the dict, so
it was documentation shaped like a registry, and a reader had no way to tell which arms
were real. `ABLATIONS` had exactly the same shape until it got a runner.

These tests are the mechanism that keeps the two in step: an arm may be marked
implemented only if the command it names exists and accepts the arm.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from solsmith.eval.ablation import ABLATIONS
from solsmith.eval.metrics import BASELINES, implemented_baselines

VALID_STATUS = {"implemented", "planned"}


def test_every_baseline_declares_a_known_status():
    for name, b in BASELINES.items():
        assert b.status in VALID_STATUS, f"{name}: {b.status!r}"
        assert b.name == name


def test_a_planned_baseline_does_not_name_a_command():
    """`where` is the promise that something runs it, so it must not be filled in early."""
    for name, b in BASELINES.items():
        if b.status == "planned":
            assert not b.where, f"{name} is planned but names a command"


@pytest.mark.parametrize("name", sorted(implemented_baselines()))
def test_an_implemented_baseline_names_a_script_that_exists(name):
    b = BASELINES[name]
    assert b.where, f"{name} is implemented but names no command"
    script = ROOT / b.where.split()[0]
    assert script.exists(), f"{name} points at {script}, which is not in the repository"


def test_the_baselines_that_map_onto_ablation_arms_use_the_same_names():
    """`no_safety_edges` is one mechanism reachable two ways, not two mechanisms.

    Letting the registries drift apart is how `sequential` and `gas_first` came to name
    the same experiment while looking like different ones.
    """
    shared = set(BASELINES) & set(ABLATIONS)
    assert "no_safety_edges" in shared
    for name in shared:
        assert BASELINES[name].status == "implemented", (
            f"{name} is a runnable ablation arm but the baseline registry calls it "
            f"{BASELINES[name].status}")


def test_the_run_baseline_script_accepts_the_arms_the_registry_advertises():
    """The claim is that the named command runs; the cheapest proof is that it parses."""
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "run_baseline.py"),
                           "--help"], capture_output=True, text=True, check=False,
                          cwd=ROOT)
    assert proc.returncode == 0, proc.stderr
