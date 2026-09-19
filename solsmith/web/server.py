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
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from ..optimise import optimise

STATIC = Path(__file__).parent / "static"
# Anchored to the repo, not the working directory. `Path("fixtures")` resolves against
# the cwd, so `solsmith serve` started from anywhere else served an empty example list
# and said nothing about why.
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"

app = FastAPI(title="SolSmith")


class OptimiseRequest(BaseModel):
    source: str
    patcher: str = "deterministic"
    alpha: float = 0.5
    beta: float = 0.5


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


def open_graph(emit) -> object | None:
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
    events: queue.Queue = queue.Queue()

    def work():
        tmp = Path(tempfile.mkdtemp(prefix="solsmith-web-"))
        target = tmp / "Input.sol"
        target.write_text(req.source)
        store = open_graph(events.put)
        try:
            report = optimise(
                target, patcher_kind=req.patcher, alpha=req.alpha, beta=req.beta,
                index_path=Path(".kgindex"), priors_path=Path(".ess-priors.json"),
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
