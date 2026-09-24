"""What produced an artefact, recorded alongside it.

`attackers.json`, `rq2.json` and the corpus artefacts were all bare lists of rows with
nothing saying which corpus, parallelism, patcher or revision made them. That is how the
RQ2b table drifted from `attackers.json` for months with no way to tell, from the file,
whether it was the run the prose described.

Every artefact writer calls `stamp()` and wraps its rows in the result. Readers accept
both shapes, because artefacts written before this exist and re-running them costs hours
of Foundry -- stranding a measurement to tidy a format would be the wrong trade.
"""
from __future__ import annotations

import hashlib
import subprocess
from datetime import datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def git_commit() -> str:
    """The revision that produced the artefact, or "" when it cannot be established."""
    try:
        p = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=_ROOT,
                           capture_output=True, text=True, timeout=10, check=False)
    except OSError:
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


_FROZEN: str | None = None
_FROZEN_DRIVERS: dict[str, str] | None = None


def freeze_pipeline_digest() -> str:
    """Pin the digest to the code as it is *now*, for the rest of this process.

    `stamp()` is called when an arm finishes writing, which is hours after it started, and
    `pipeline_digest()` reads the files from disk. So an edit landing mid-sweep makes the
    artefact record a digest for code that never produced it -- silently, and in the one
    field `results_table.py` uses to decide whether two arms may be compared side by side.
    The failure is worse than a missing stamp: it asserts comparability that was not
    checked.

    Long runs are the norm here (a corpus arm is about an hour, a sweep two to four), so
    "do not touch the tree while it runs" is a convention that will be broken. Calling
    this once at the top of a runner turns it into a mechanism.
    """
    global _FROZEN, _FROZEN_DRIVERS
    _FROZEN = _compute_pipeline_digest()
    _FROZEN_DRIVERS = {f.name: _hash_file(f) for f in (_ROOT / "scripts").glob("*.py")}
    return _FROZEN


def pipeline_digest() -> str:
    """The digest for this run: frozen at start if a runner asked for that, else current."""
    return _FROZEN if _FROZEN is not None else _compute_pipeline_digest()


def _compute_pipeline_digest() -> str:
    """A hash of the code that can change a measurement, ignoring everything else.

    The commit is the wrong thing to compare two artefacts on. A commit that only touches
    docs, tests or a reporting script produces a different hash for an identical pipeline,
    so comparing revisions flags arms that agree -- and a reader who sees a banner fire on
    a run that was fine learns to ignore the next one.

    So this covers exactly what a worker re-imports and what therefore decides a result:
    the package, plus the corpus runner. `run_ablation.py` is excluded on purpose -- it
    drives and reports, and its workers execute `run_corpus.run_one`.
    """
    h = hashlib.blake2b(digest_size=8)
    files = sorted((_ROOT / "solsmith").rglob("*.py"))
    files.append(_ROOT / "scripts" / "run_corpus.py")
    for f in files:
        try:
            body = f.read_bytes()
        except OSError:                                        # pragma: no cover
            continue
        h.update(str(f.relative_to(_ROOT)).encode())
        h.update(b"\x00")
        h.update(body)
        h.update(b"\x00")
    return h.hexdigest()


def _hash_file(path: Path) -> str:
    h = hashlib.blake2b(digest_size=8)
    h.update(path.read_bytes())
    return h.hexdigest()


def driver_digest(script: str) -> str:
    """A hash of the script that produced an artefact, as distinct from the pipeline.

    `pipeline_digest` leaves the driving scripts out on purpose, and for a good reason:
    it is what decides whether two *arms* may be compared, and a formatting edit to
    `run_ablation.py`'s report must not make every RQ1 arm look incomparable. But four
    scripts decide results of their own -- `run_ablation` wipes the graph between arms and
    sets the warm-up passes, `run_baseline` sequences RQ2's arms, `run_pipeline` sweeps
    RQ5, `validate_attackers` measures reach -- and an edit to any of them changed an
    artefact without changing anything the staleness check compared.

    So each artefact also records the hash of its own driver, and is stale when *that*
    script has moved. An edit to `run_ablation.py` now flags the ablation artefacts and
    nothing else. Frozen at the same moment as the pipeline digest, for the same reason.
    """
    if _FROZEN_DRIVERS is not None and script in _FROZEN_DRIVERS:
        return _FROZEN_DRIVERS[script]
    path = _ROOT / "scripts" / script
    return _hash_file(path) if path.exists() else ""


def stamp(script: str, **params) -> dict:
    """The provenance block: what ran, against what, when, at which revision.

    `pipeline_digest` is the field comparisons should use; `git_commit` stays because it
    is what a human looks up.
    """
    return {"script": script,
            "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git_commit": git_commit(),
            "pipeline_digest": pipeline_digest(),
            "driver_digest": driver_digest(script),
            "config": effective_config(),
            "toolchain": toolchain_versions(),
            **params}


# Never written to an artefact. Matched by field name so a new credential added to the
# config is excluded by the same rule rather than by someone remembering to.
_SECRET_FIELDS = {"api_key", "password"}


def effective_config() -> dict:
    """Every experiment knob in force for this run, as the pipeline actually read it.

    None of these reached an artefact. The LLM arm behind the thesis's central comparison
    did not record which model produced it; the feedback arms were run with
    `SOLSMITH_FAILURE_BLACKLIST_N=3` from the environment, so their registered
    regeneration command -- which sets nothing -- runs at threshold 0 and produces a
    different table with no exclusions in it. A result that depends on a setting it
    does not record cannot be reproduced from the artefact, only from memory.

    Taken from `CONFIG` generically rather than from a list, so a knob added later is
    recorded without anyone remembering to add it here. Secrets are dropped by name.
    """
    from dataclasses import asdict

    from ..config import CONFIG

    def scrub(d: dict) -> dict:
        return {k: (scrub(v) if isinstance(v, dict) else v)
                for k, v in d.items() if k not in _SECRET_FIELDS}

    cfg = scrub(asdict(CONFIG))
    # Resolved binary paths say where a tool was, not what it was; versions are below.
    cfg.pop("tools", None)
    return cfg


def toolchain_versions() -> dict:
    """The versions that decide a measured number: gas depends on solc and forge, and
    what the tier-1 delta can see depends on Slither's detector set."""
    from importlib.metadata import PackageNotFoundError, version

    from ..config import CONFIG

    out: dict[str, str] = {}
    for dist in ("slither-analyzer", "crytic-compile", "halmos", "solc-select"):
        try:
            out[dist] = version(dist)
        except PackageNotFoundError:
            out[dist] = ""
    try:
        proc = subprocess.run([CONFIG.tools.forge, "--version"], capture_output=True,
                              text=True, timeout=20, check=False)
        out["forge"] = (proc.stdout.strip().splitlines() or [""])[0]
    except (OSError, subprocess.TimeoutExpired):
        out["forge"] = ""
    return out


def rows_of(payload) -> list[dict]:
    """The rows of an artefact, whichever shape it is written in.

    A bare list is the legacy form; `{"run": ..., "rows": ...}` is current.
    """
    return payload["rows"] if isinstance(payload, dict) else payload
