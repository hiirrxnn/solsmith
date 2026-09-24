"""The declared Python floor must be the floor the code actually runs on.

`pyproject.toml` said `requires-python = ">=3.10"` while `solsmith/cli.py` used a line
break inside an f-string replacement field -- PEP 701, new in 3.12. On 3.10 and 3.11 that
is a SyntaxError at import time, so `pip install solsmith` succeeded and the CLI, the
entry point of the whole tool, then failed with an error naming neither the version nor
the feature. Nothing caught it because ruff was checking against its own default target.

The check that matters is `ruff check --target-version`, which runs over the whole tree.
This test only guarantees ruff is *aimed* at the version the package claims to support --
the two drifting apart is what made the syntax invisible.
"""
import subprocess
import sys
from pathlib import Path

# `tomllib` is 3.11+, and `requires-python` promises 3.10 -- the one test that checks the
# two agree was itself unimportable on the oldest version it protects.
if sys.version_info >= (3, 11):
    import tomllib
else:                                                     # pragma: no cover
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())


def test_ruff_targets_the_version_the_package_claims_to_support():
    requires = PYPROJECT["project"]["requires-python"]
    target = PYPROJECT["tool"]["ruff"]["target-version"]
    floor = requires.removeprefix(">=").strip()
    assert target == "py" + floor.replace(".", ""), (
        f"requires-python is {requires!r} but ruff targets {target!r}; version-specific "
        f"syntax for the gap between them would pass review and fail at import"
    )


def test_no_syntax_newer_than_the_declared_floor():
    """The real check. Skips cleanly where ruff is not installed."""
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "ruff", "check", "--quiet",
             "solsmith", "scripts", "tests"],
            cwd=ROOT, capture_output=True, text=True, check=False)
    except FileNotFoundError:                      # pragma: no cover - ruff optional
        import pytest
        pytest.skip("ruff not installed")
    bad = [ln for ln in (proc.stdout + proc.stderr).splitlines()
           if "invalid-syntax" in ln]
    assert not bad, "\n".join(bad)
