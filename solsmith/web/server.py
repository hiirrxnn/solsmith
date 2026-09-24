"""HTTP front end for `solsmith optimise`.

    python -m solsmith.cli serve

A run takes tens of seconds -- scaffold, baseline measure, then a compile and a fuzz
campaign per round -- so the work happens on a worker thread and stages are streamed to
the browser over Server-Sent Events. A spinner over that much silence tells the user
nothing about a pipeline whose whole argument is *what it checked*.

Localhost only, and deliberately: the endpoint compiles and executes contract code the
caller supplies, inside a Foundry project this process creates. That is the tool doing
exactly its job, and it is also arbitrary code execution, so it must not be exposed to a
network. `uvicorn` is bound to 127.0.0.1 with no option to change it.
"""
from __future__ import annotations

import json
import queue
import shutil
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import paths
from ..optimise import optimise

if TYPE_CHECKING:
    from ..kg.store import GraphStore

STATIC = Path(__file__).parent / "static"
# Anchored to the repo, not the working directory. `Path("fixtures")` resolves against
# the cwd, so `solsmith serve` started from anywhere else served an empty example list
# and said nothing about why.
FIXTURES = paths.FIXTURES

app = FastAPI(title="SolSmith")


# The largest of 5,369 real verified contracts in the corpus is 192 KB. A megabyte is
# five times that, and bounds what one request can make this process write to disk and
# hand to solc, Slither and a fuzzer.
MAX_SOURCE_BYTES = 1_000_000


class OptimiseRequest(BaseModel):
    # Validated here rather than discovered inside the pipeline. An unknown patcher used
    # to reach `optimise`, scaffold a Foundry project, measure a baseline, and only then
    # fail; an alpha of 7 was accepted and quietly weighted gas seven times over.
    source: str = Field(min_length=1, max_length=MAX_SOURCE_BYTES)
    patcher: Literal["deterministic", "llm"] = "deterministic"
    alpha: float = Field(0.5, ge=0.0, le=1.0)
    beta: float = Field(0.5, ge=0.0, le=1.0)


# One optimisation at a time. Each run is a compile, a Slither pass and a fuzz campaign
# per round, and two concurrent runs do not finish in twice the time -- they contend for
# the same cores and the same forge build cache, and a run that crosses a per-round
# timeout under contention reports a *verdict* that it would not report alone. A second
# click while one is running gets a 409 saying so, rather than a silently slower and
# possibly different answer.
_RUNNING = threading.Lock()


@app.get("/")
def index() -> FileResponse:
    # Never cached. The page is a single file that carries all the markup *and* all the
    # JavaScript, so a stale copy silently runs old front-end code against a current
    # server: the "knowledge graph connected" line was added, served correctly, and did
    # not appear in the browser twice, because the tab was still running yesterday's
    # script. Nothing errors -- an event with no `case` is simply dropped -- so the only
    # symptom is a panel that quietly says less than it should, in a demo.
    return FileResponse(STATIC / "index.html", headers={
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Pragma": "no-cache",
    })


@app.get("/api/examples")
def examples() -> dict:
    """Contracts shipped with the repo, so the page is useful with an empty clipboard."""
    out = []
    for path in sorted(FIXTURES.rglob("*.sol")):
        # `optimise` writes its result next to its input, so a previous run leaves
        # `Staking.optimised.sol` in the fixture directory. Offering it as an example
        # invites optimising an already-optimised contract and reporting no improvement.
        if path.name.endswith(".optimised.sol"):
            continue
        out.append({"name": path.stem, "path": str(path.relative_to(FIXTURES.parent)),
                    "source": path.read_text()})
    return {"examples": out}


def open_graph(emit) -> GraphStore | None:
    """The knowledge graph, when one is reachable, and `None` when it is not.

    The demo ran without this for its whole life: `optimise` was called with no `store`,
    so retrieval fell back to the on-disk `.kgindex` and three graph-gated mechanisms were
    silently inert -- measured ESS evidence from `Instance` nodes, the contextual
    blacklist, and the code-layer context that turns a retrieved exemplar from a bare
    function body into one carrying its guards and state. The panel still filled, which is
    exactly why nobody noticed.

    Degrades rather than fails. A missing database is the normal state on a laptop and
    must not turn a working demo into a stack trace -- but it is *announced*, because the
    difference between "retrieved from the knowledge graph" and "retrieved from a local
    index" is the difference between two different claims about the system.
    """
    busy = paths.graph_experiment_running()
    if busy:
        emit({"stage": "graph", "connected": False,
              "detail": f"{busy} is measuring the graph; this run uses the local index "
                        f"so that it cannot become part of that measurement"})
        return None
    try:
        from ..kg.store import GraphStore

        store = GraphStore()
        nodes, _ = store.counts()
        code = sum(nodes.get(k, 0) for k in ("Contract", "Function", "StateVar", "Modifier"))
        emit({"stage": "graph", "connected": True, "code_layer_nodes": code,
              "nodes": sum(nodes.values())})
        return store
    except Exception as exc:                              # noqa: BLE001
        emit({"stage": "graph", "connected": False,
              "detail": f"{type(exc).__name__}: {exc}"[:200]})
        return None


@app.post("/api/optimise")
def run(req: OptimiseRequest) -> StreamingResponse:
    if not _RUNNING.acquire(blocking=False):
        raise HTTPException(status_code=409, detail=(
            "an optimisation is already running; this server runs one at a time so "
            "that concurrent runs cannot change each other's timeouts and verdicts"))
    events: queue.Queue = queue.Queue()

    def work():
        tmp = Path(tempfile.mkdtemp(prefix="solsmith-web-"))
        store = None
        try:
            target = tmp / "Input.sol"
            target.write_text(req.source)
            store = open_graph(events.put)
            report = optimise(
                target, patcher_kind=req.patcher, alpha=req.alpha, beta=req.beta,
                index_path=paths.KG_INDEX, priors_path=paths.ESS_PRIORS,
                store=store, on_event=events.put,
            )
            events.put({"stage": "report", "report": {
                **{k: v for k, v in asdict(report).items() if k != "rounds"},
                "rounds": [asdict(r) for r in report.rounds],
                "summary": report.summary(),
                "changed": report.changed,
                # Properties, so `asdict` does not carry them. `usd_cost` is `null` for
                # a model with no entry in the price table -- the front end must render
                # that as unknown rather than as free.
                "usd_cost": report.usd_cost,
                "verification_broken": report.verification_broken,
            }})
        except Exception as exc:                          # noqa: BLE001
            # Surfaced rather than swallowed: "your contract does not compile" is the
            # single most common thing a user hits, and it is useful information.
            events.put({"stage": "error", "message": f"{type(exc).__name__}: {exc}"})
        finally:
            if store is not None:
                store.close()
            # `optimise` removes its own Foundry project; the directory holding the
            # pasted input and the `.optimised.sol` written beside it was never removed.
            shutil.rmtree(tmp, ignore_errors=True)
            _RUNNING.release()
            events.put(None)

    threading.Thread(target=work, daemon=True).start()

    def stream():
        while True:
            item = events.get()
            if item is None:
                break
            yield f"data: {json.dumps(item, default=str)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


def serve(port: int = 8000) -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
