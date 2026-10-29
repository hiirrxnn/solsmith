"""Throwaway Foundry projects for contracts that arrive without one.

The pipeline so far has assumed a Foundry project with an author-written test suite,
because that is what a benchmark repo looks like. A user pasting a single `.sol` file has
neither, and that is the normal case: `docs/EXPERIMENTS.md` lists test-suite availability
as the first threat to validity, since requiring one biases any eval set toward
well-engineered repos that are already gas-conscious.

So the scaffold is built for them, and the differential harness becomes the test suite.
Correctness is then established against *the user's own original contract* rather than
against tests they never wrote -- which is a stronger relation anyway: passing the tests
the author happened to write is much weaker than behaving identically to the code that
was already there.

`forge init` clones forge-std over the network, so the result is cached once under
`~/.solsmith/scaffold` and copied per run.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .config import CONFIG

CACHE = Path.home() / ".solsmith" / "scaffold"

# `gas_limit` is a real block's worth (30M), not forge's default of 2**30. With the
# default, a fuzzed loop bound -- `getTokens(uint num, ...)` iterating `num` external
# calls -- ran each fuzz case for over a billion gas, and two SmartBugs contracts timed
# out at 600s before any patch was planned. A chain would have reverted those calls out
# of gas; the harness now does too, identically for the original and the patch.
FOUNDRY_TOML = """[profile.default]
src = "src"
out = "out"
libs = ["lib"]
gas_limit = 30000000
"""


def _forge_std_source() -> Path | None:
    """An existing forge-std checkout to copy, so a scaffold needs no network."""
    for candidate in (CACHE / "lib" / "forge-std",
                      *Path.cwd().glob("bench/*/lib/forge-std")):
        if (candidate / "src" / "Test.sol").exists():
            return candidate
    return None


def ensure_cache(force: bool = False) -> Path:
    """Populate the cached scaffold once. Returns its path."""
    if force:
        shutil.rmtree(CACHE, ignore_errors=True)
    if (CACHE / "lib" / "forge-std" / "src" / "Test.sol").exists():
        return CACHE

    CACHE.mkdir(parents=True, exist_ok=True)
    (CACHE / "foundry.toml").write_text(FOUNDRY_TOML)
    (CACHE / "src").mkdir(exist_ok=True)
    (CACHE / "test").mkdir(exist_ok=True)
    (CACHE / "lib").mkdir(exist_ok=True)

    local = _forge_std_source()
    if local is not None:
        shutil.copytree(local, CACHE / "lib" / "forge-std", dirs_exist_ok=True)
        return CACHE

    proc = subprocess.run(
        [CONFIG.tools.forge, "init", "--no-git", "--force", str(CACHE)],
        capture_output=True, check=False, text=True, timeout=600,
    )
    if not (CACHE / "lib" / "forge-std" / "src" / "Test.sol").exists():
        raise RuntimeError(f"could not provision forge-std: {(proc.stderr or proc.stdout)[-400:]}")
    for stray in ("src/Counter.sol", "test/Counter.t.sol", "script/Counter.s.sol"):
        (CACHE / stray).unlink(missing_ok=True)
    (CACHE / "foundry.toml").write_text(FOUNDRY_TOML)
    return CACHE


def make_project(dest: Path, contract_source: str, contract_file: str) -> Path:
    """Materialise a compilable Foundry project around one contract. Returns its root."""
    ensure_cache()
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    # Copied without timestamps. `copytree` copies them by default, so every project's
    # forge-std carried the cache's own (August) dates -- and macOS purges files in
    # `$TMPDIR` that look days unused. A corpus run crossing the overnight cleanup lost
    # forge-std from each project in flight, and their rounds read "patched contract
    # does not compile" (2026-10-29: 19 rounds on three contracts).
    shutil.copytree(CACHE / "lib", dest / "lib", dirs_exist_ok=True,
                    copy_function=shutil.copy)
    (dest / "foundry.toml").write_text(FOUNDRY_TOML)
    (dest / "src").mkdir(exist_ok=True)
    (dest / "test").mkdir(exist_ok=True)
    (dest / "src" / contract_file).write_text(contract_source)
    return dest
