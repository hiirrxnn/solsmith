"""Slither -> code-layer graph extraction.

Produces the function dependency graph (control flow + data flow) that serves three
purposes:
  1. context batching for large projects, following Heimdallr (Hu et al., 2026) sec 4.1
     -- cluster coupled functions so a batch keeps its business logic intact;
  2. precondition evaluation (retrieval/constraints.py reads these node properties);
  3. `HOLDS` edges recording which security properties a function currently satisfies,
     which is what makes `MAY_VIOLATE` filtering meaningful.
"""
from __future__ import annotations

import hashlib
from typing import Any

try:
    from slither import Slither
    from slither.core.declarations import Contract, Function
except ImportError:  # keeps the module importable without the toolchain installed
    Slither = None  # type: ignore
    Contract = Function = Any  # type: ignore

from .corpus import compiler_version, count_external_calls
from .schema import RELATIONSHIPS  # noqa: F401  (vocabulary reference)

W_CALL = 1.0    # explicit control-flow coupling
W_DATA = 0.6    # shared state-variable coupling (Heimdallr weights these lower)


def _nid(*parts: str) -> str:
    return hashlib.sha1("::".join(parts).encode()).hexdigest()[:16]


def extract_project(target: str, solc_version: str | None = None) -> tuple[list[dict], list[dict]]:
    """Parse a Solidity project into (nodes, edges) ready for GraphStore.upsert_code_graph.

    `target` may be a file, a directory, or a Foundry/Hardhat project root.
    """
    if Slither is None:
        raise RuntimeError("slither-analyzer is not installed")

    sl = Slither(target, solc=solc_version) if solc_version else Slither(target)
    nodes: list[dict] = []
    edges: list[dict] = []

    for contract in sl.contracts:
        if contract.is_interface:
            continue
        cid = _nid(target, contract.name)
        nodes.append({
            "__label": "Contract", "id": cid, "name": contract.name,
            "kind": "library" if contract.is_library else "contract",
            "is_abstract": contract.is_abstract, "source": target,
        })

        for var in contract.state_variables:
            vid = _nid(cid, "var", var.name)
            nodes.append({
                "__label": "StateVar", "id": vid, "name": var.name,
                "type": str(var.type), "is_constant": var.is_constant,
                "is_immutable": getattr(var, "is_immutable", False),
                "visibility": var.visibility,
            })
            edges.append({"rel": "OWNS", "src": cid, "dst": vid})

        for fn in contract.functions_declared:
            fid = _nid(cid, "fn", fn.full_name)
            has_loop = any(n.type.name.startswith("IF_LOOP") or "LOOP" in n.type.name
                           for n in fn.nodes)
            nodes.append({
                "__label": "Function", "id": fid, "signature": fn.full_name,
                "name": fn.name, "visibility": fn.visibility,
                "mutability": fn.view or fn.pure,
                "is_payable": fn.payable,
                "modifiers": [m.name for m in fn.modifiers],
                "n_external_calls": count_external_calls(fn),
                "has_loop": has_loop,
                "n_state_writes": len(fn.state_variables_written),
                "n_state_reads": len(fn.state_variables_read),
                "solc": compiler_version(sl),
            })
            edges.append({"rel": "DECLARES", "src": cid, "dst": fid})

            for callee in fn.internal_calls:
                if isinstance(callee, Function):
                    edges.append({
                        "rel": "CALLS", "src": fid,
                        "dst": _nid(cid, "fn", callee.full_name),
                        "props": {"weight": W_CALL},
                    })
            for var in fn.state_variables_read:
                edges.append({"rel": "READS", "src": fid,
                              "dst": _nid(cid, "var", var.name),
                              "props": {"weight": W_DATA}})
            for var in fn.state_variables_written:
                edges.append({"rel": "WRITES", "src": fid,
                              "dst": _nid(cid, "var", var.name),
                              "props": {"weight": W_DATA}})
            for mod in fn.modifiers:
                mid = _nid(cid, "mod", mod.name)
                nodes.append({"__label": "Modifier", "id": mid, "name": mod.name})
                edges.append({"rel": "GUARDED_BY", "src": fid, "dst": mid})

    return nodes, edges


def function_dependency_graph(nodes: list[dict], edges: list[dict]):
    """Weighted undirected view used for context batching.

    Two functions are coupled by an explicit call (weight 1.0) or by touching a shared
    state variable (weight 0.6). Louvain / spectral clustering over this graph yields
    batches that fit an LLM context window without severing business logic -- the
    problem Heimdallr solves at sec 4.1.
    """
    import networkx as nx

    g = nx.Graph()
    fn_ids = {n["id"] for n in nodes if n["__label"] == "Function"} if nodes and "__label" in nodes[0] else set()
    g.add_nodes_from(fn_ids)

    var_touchers: dict[str, set[str]] = {}
    for e in edges:
        if e["rel"] == "CALLS" and e["src"] in fn_ids and e["dst"] in fn_ids:
            g.add_edge(e["src"], e["dst"], weight=W_CALL)
        elif e["rel"] in ("READS", "WRITES"):
            var_touchers.setdefault(e["dst"], set()).add(e["src"])

    for touchers in var_touchers.values():
        ts = sorted(touchers)
        for i in range(len(ts)):
            for j in range(i + 1, len(ts)):
                if g.has_edge(ts[i], ts[j]):
                    g[ts[i]][ts[j]]["weight"] += W_DATA
                else:
                    g.add_edge(ts[i], ts[j], weight=W_DATA)
    return g


def batch_functions(graph, max_batch: int = 12) -> list[list[str]]:
    """Partition the dependency graph into context-preserving batches."""
    import networkx as nx

    try:
        communities = nx.community.louvain_communities(graph, weight="weight", seed=7)
    except Exception:                                            # noqa: BLE001
        # Louvain needs a non-empty weighted graph and moved modules across networkx
        # releases; connected components is the coarser partition that always exists.
        communities = [set(c) for c in nx.connected_components(graph)]

    batches: list[list[str]] = []
    for comm in communities:
        members = sorted(comm)
        for i in range(0, len(members), max_batch):
            batches.append(members[i:i + max_batch])
    return batches
