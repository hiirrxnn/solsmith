"""`solsmith doctor`: is this machine able to run the pipeline, and if not, what to do.

Every external dependency here used to announce itself only by failing, and the failures
did not name the dependency. A missing `forge` surfaced as `FileNotFoundError: 'forge'`
from deep inside `subprocess`, several frames below anything that said "Foundry". A
missing `solc` on PATH surfaced inside Slither as `Invalid compilation` -- which reads as
a broken *contract*. An unreachable Neo4j silently switched retrieval to the local index.
Each was diagnosed, eventually, by someone reading a traceback.

So the checks are split by consequence, because the fixes are:

* **required** -- without it no contract can be optimised at all. `doctor` exits 1.
* **optional** -- the pipeline runs, but one named capability is off, and the line says
  which: the symbolic tier, the live graph, the LLM patcher, the experiments.

`require_toolchain()` is the same required set, raised as one readable error at the top
of `optimise` rather than as a traceback from the middle of it.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass

from .config import CONFIG
from .paths import ESS_PRIORS, KG_INDEX, REPO

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def _binary(path_or_name: str) -> str | None:
    """The resolved executable, or None. Accepts a bare name or an absolute path."""
    if os.path.sep in path_or_name:
        return path_or_name if os.access(path_or_name, os.X_OK) else None
    return shutil.which(path_or_name)


def _version(binary: str, *args: str) -> str:
    try:
        proc = subprocess.run([binary, *args], capture_output=True, check=False,
                              text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"(did not run: {type(exc).__name__})"
    line = (proc.stdout or proc.stderr).strip().splitlines()
    return line[0][:80] if line else "(no version output)"


def _rosetta() -> Check:
    """Apple silicon running this interpreter under x86_64 translation.

    An Intel-only Homebrew bash first on PATH turns every `bash script.sh` into an x86_64
    process, and its Python children then cannot load the venv's arm64 wheels -- the
    failure surfaces as `ImportError: ... incompatible architecture` from whichever
    compiled dependency happens to load first (cbor2, numpy), naming neither Rosetta nor
    bash. It has cost this project an afternoon more than once.
    """
    import platform

    try:
        translated = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"],
                                    capture_output=True, check=False, text=True,
                                    timeout=5).stdout.strip() == "1"
    except (OSError, subprocess.TimeoutExpired):
        translated = False
    if translated:
        return Check("arch", FAIL, f"running as {platform.machine()} under Rosetta: the "
                     f"venv's arm64 wheels cannot load",
                     "start it from /bin/bash or prefix with `arch -arm64`; an Intel "
                     "Homebrew bash is probably first on PATH")
    return Check("arch", OK, platform.machine())


def _forge() -> Check:
    found = _binary(CONFIG.tools.forge)
    if not found:
        return Check("forge", FAIL, f"{CONFIG.tools.forge!r} is not on PATH",
                     "install Foundry (https://getfoundry.sh), or set SOLSMITH_FOUNDRY_BIN")
    return Check("forge", OK, f"{found}  {_version(found, '--version')}")


def _solc() -> Check:
    # Slither shells out to `solc` by name, so what matters is what PATH resolves --
    # `solsmith/__init__.py` prepends the venv's bin for exactly this.
    found = shutil.which("solc")
    if not found:
        return Check("solc", FAIL, "`solc` is not on PATH",
                     "pip install -e . (brings solc-select), then `solc-select install 0.8.20`")
    try:
        out = subprocess.run([found, "--version"], capture_output=True, check=False,
                             text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Check("solc", FAIL, f"{found} did not run: {type(exc).__name__}",
                     "solc-select install 0.8.20 && solc-select use 0.8.20")
    version = next((ln.split("Version:", 1)[1].strip() for ln in out.splitlines()
                    if "Version:" in ln), "(version not reported)")
    return Check("solc", OK, f"{found}  {version}")


def _slither() -> Check:
    try:
        from importlib.metadata import version

        import slither  # noqa: F401
        return Check("slither", OK, f"slither-analyzer {version('slither-analyzer')}")
    except Exception as exc:                                          # noqa: BLE001
        return Check("slither", FAIL, f"cannot import: {type(exc).__name__}: {exc}",
                     "pip install -e .   (see rosetta note in README if on Apple silicon)")


def _python() -> Check:
    v = sys.version_info
    if v < (3, 10):
        return Check("python", FAIL, f"{v.major}.{v.minor}", "Python 3.10 or newer")
    return Check("python", OK, f"{v.major}.{v.minor}.{v.micro}  {sys.executable}")


def _forge_std() -> Check:
    from .scaffold import CACHE

    if (CACHE / "lib" / "forge-std" / "src" / "Test.sol").exists():
        return Check("forge-std", OK, str(CACHE))
    return Check("forge-std", WARN, f"not yet provisioned at {CACHE}",
                 "the first run downloads it with `forge init`, which needs network access")


def _halmos() -> Check:
    found = _binary(CONFIG.tools.halmos)
    if not found:
        return Check("halmos", WARN, "not installed: the T3 symbolic tier is off, so every "
                     "verdict is at most T2_FUZZ", "pip install -e '.[symbolic]'")
    return Check("halmos", OK, found)


def _graph() -> Check:
    try:
        from .kg.store import GraphStore

        store = GraphStore()
        try:
            nodes, _ = store.counts()
        finally:
            store.close()
    except Exception as exc:                                          # noqa: BLE001
        return Check("neo4j", WARN,
                     f"unreachable at {CONFIG.neo4j.uri} ({type(exc).__name__}): retrieval "
                     f"falls back to the local index and graph feedback is off",
                     "start Neo4j and run scripts/build_kg.py; see docs/DEMO.md")
    code = sum(nodes.get(k, 0) for k in ("Contract", "Function", "StateVar", "Modifier"))
    patterns = nodes.get("Pattern", 0)
    if not patterns:
        return Check("neo4j", WARN, "reachable but holds no Pattern nodes",
                     "python scripts/build_kg.py")
    return Check("neo4j", OK, f"{sum(nodes.values()):,} nodes, {code:,} in the code layer, "
                 f"{patterns} patterns")


def _llm() -> Check:
    if not CONFIG.llm.api_key:
        return Check("llm", WARN, "no SOLSMITH_LLM_API_KEY: only --patcher deterministic runs",
                     "copy .env.example to .env and set the key")
    return Check("llm", OK, f"{CONFIG.llm.model} via {CONFIG.llm.base_url}  (key set; "
                 f"quota not probed -- scripts/demo_preflight.sh does)")


def _data() -> list[Check]:
    out = [Check("ess-priors", OK, str(ESS_PRIORS)) if ESS_PRIORS.exists() else
           Check("ess-priors", WARN, f"missing at {ESS_PRIORS}: gas patterns score 0 without "
                 f"a graph", "python scripts/calibrate_ess.py")]
    out.append(Check("kg-index", OK, str(KG_INDEX)) if KG_INDEX.exists() else
               Check("kg-index", WARN, f"missing at {KG_INDEX}: code retrieval is off",
                     "solsmith index <corpus>"))
    corpus = REPO / "corpus" / "smartbugs"
    out.append(Check("corpus", OK, f"{sum(1 for _ in corpus.rglob('*.sol'))} SmartBugs files")
               if corpus.exists() else
               Check("corpus", WARN, "not fetched: experiments cannot be reproduced",
                     "bash scripts/fetch_corpus.sh"))
    return out


REQUIRED = (_python, _rosetta, _forge, _solc, _slither)


def checks() -> list[Check]:
    return ([f() for f in REQUIRED] + [_forge_std(), _halmos(), _graph(), _llm()]
            + _data())


def require_toolchain() -> None:
    """Raise one readable error naming every missing required tool, or return.

    Existence only -- no `--version` subprocesses -- because it runs once per contract
    in a corpus sweep. `doctor` is where versions are reported.
    """
    missing = []
    arch = _rosetta()
    if arch.status == FAIL:
        missing.append(f"arch ({arch.detail}; {arch.fix})")
    if not _binary(CONFIG.tools.forge):
        missing.append(f"forge ({CONFIG.tools.forge!r} not on PATH; install Foundry from "
                       f"https://getfoundry.sh or set SOLSMITH_FOUNDRY_BIN)")
    if not shutil.which("solc"):
        missing.append("solc (not on PATH; `pip install -e .` brings solc-select)")
    try:
        import slither  # noqa: F401
    except Exception as exc:                                          # noqa: BLE001
        missing.append(f"slither ({type(exc).__name__}: {exc})")
    if missing:
        raise RuntimeError(f"toolchain incomplete: {'; '.join(missing)}. "
                           f"Run `solsmith doctor` for the full picture.")
