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
    global _FROZEN
    _FROZEN = _compute_pipeline_digest()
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


def stamp(script: str, **params) -> dict:
    """The provenance block: what ran, against what, when, at which revision.

    `pipeline_digest` is the field comparisons should use; `git_commit` stays because it
    is what a human looks up.
    """
    return {"script": script,
            "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git_commit": git_commit(),
            "pipeline_digest": pipeline_digest(),
            **params}


def rows_of(payload) -> list[dict]:
    """The rows of an artefact, whichever shape it is written in.

    A bare list is the legacy form; `{"run": ..., "rows": ...}` is current.
    """
    return payload["rows"] if isinstance(payload, dict) else payload
