"""Corpus ingestion for the code layer of the knowledge graph.

Follows SCPatcher (Li et al., 2026) sec 3.1: walk a corpus of verified contracts with
Slither, extract function-level entities, and enrich them with code clones and usage
frequency. Their corpus is 5,000 contracts scraped from Etherscan; ours is any local
directory of `.sol` files, because an Etherscan scrape is a network dependency and not
the interesting part of the method.

Two things this module computes that `extract.py` does not, both needed by retrieval:

  * **Function source text.** `extract.py` records structural properties for
    precondition evaluation. RAG needs the code itself -- the retrieved exemplar is what
    gets pasted into the patcher prompt.

  * **Clone groups and Global Usage Frequency.** SCPatcher's trust signal is GUF, the
    premise being that a construction repeated across many independent contracts is
    community-validated and therefore safer to imitate. GUF and the clone group are two
    readings of one computation: normalise each function to a token stream, hash it, and
    the size of the resulting bucket *is* the frequency.

Note the division of labour with the pattern layer. GUF ranks **code exemplars**, where
popularity is the only available evidence. It does not rank **patterns** -- those are
ranked by measured gas deltas from `Instance` nodes, which is the substitution
`kg/schema.py` describes. Prior-art trust and measured evidence answer different
questions, so both live in the graph.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ..workers import worker_pool

try:
    from slither import Slither
except ImportError:      # keeps the module importable without the toolchain
    Slither = None


# --------------------------------------------------------------------------------------
# Normalisation for Type-2 clone detection
# --------------------------------------------------------------------------------------

# Preserved verbatim: these carry the semantics a clone group is supposed to share.
# Everything else -- user identifiers, literals -- is abstracted away, which is what
# makes `transfer(address to, uint256 amt)` and `send(address dst, uint256 value)`
# land in the same bucket.
SOLIDITY_KEYWORDS: frozenset[str] = frozenset({
    "abstract", "address", "anonymous", "as", "assembly", "bool", "break", "bytes",
    "bytes1", "bytes2", "bytes4", "bytes8", "bytes16", "bytes32", "calldata", "catch",
    "constant", "constructor", "continue", "contract", "delete", "do", "else", "emit",
    "enum", "error", "event", "external", "fallback", "false", "for", "function", "if",
    "immutable", "import", "indexed", "int", "int8", "int16", "int32", "int64",
    "int128", "int256", "interface", "internal", "is", "library", "mapping", "memory",
    "modifier", "new", "override", "payable", "pragma", "private", "public", "pure",
    "receive", "return", "returns", "revert", "storage", "string", "struct", "super",
    "this", "throw", "true", "try", "type", "uint", "uint8", "uint16", "uint32",
    "uint64", "uint128", "uint256", "unchecked", "using", "var", "view", "virtual",
    "while",
})

_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_TOKEN = re.compile(
    r"""(?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
      | (?P<num>\b0[xX][0-9a-fA-F]+\b|\b\d+(?:_\d+)*(?:\.\d+)?(?:[eE][+-]?\d+)?\b)
      | (?P<id>[A-Za-z_$][A-Za-z0-9_$]*)
      | (?P<op>[^\s])""",
    re.VERBOSE,
)


def strip_comments(src: str) -> str:
    return _COMMENT.sub(" ", src)


def tokenize(src: str) -> list[str]:
    """Token stream with literals and user identifiers abstracted.

    Keywords and elementary types survive; identifiers become `ID`, numbers `NUM`,
    strings `STR`. Operators are kept because control-flow shape is exactly what
    distinguishes a checks-effects-interactions body from a vulnerable one.
    """
    out: list[str] = []
    for m in _TOKEN.finditer(strip_comments(src)):
        kind = m.lastgroup
        text = m.group()
        if kind == "id":
            out.append(text if text in SOLIDITY_KEYWORDS else "ID")
        elif kind == "num":
            out.append("NUM")
        elif kind == "str":
            out.append("STR")
        else:
            out.append(text)
    return out


def normalize(src: str) -> str:
    return " ".join(tokenize(src))


def clone_id(src: str) -> str:
    return hashlib.sha1(normalize(src).encode()).hexdigest()[:16]


# --------------------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------------------

@dataclass
class FunctionDoc:
    """One retrievable unit: a single implemented function, with its trust metadata."""

    id: str
    file: str
    contract: str
    name: str
    signature: str                  # e.g. "transfer(address,uint256)"
    visibility: str
    source: str                     # verbatim text; this is what reaches the prompt
    solc: str | None = None
    modifiers: list[str] = field(default_factory=list)
    is_payable: bool = False
    n_external_calls: int = 0
    has_loop: bool = False
    n_state_reads: int = 0
    n_state_writes: int = 0
    state_write_after_call: bool = False

    # vulnerability class, when the corpus is labelled (e.g. SmartBugs directory name).
    # Empty for unlabelled corpora such as OpenZeppelin.
    label: str = ""

    # Code-layer relations. Carried on the document so the graph can be assembled after
    # a parallel ingest without re-parsing: these are the `DECLARES`, `READS`, `WRITES`
    # and `CALLS` edges of `schema.RELATIONSHIPS`. Without them the code layer is a bag
    # of nodes and retrieval is k-NN over properties -- there is no graph to traverse.
    contract_id: str = ""
    reads: list[str] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)

    # assigned by a corpus-wide pass, not at extraction time
    clone: str = ""
    guf: int = 1

    @property
    def param_types(self) -> tuple[str, ...]:
        """Parameter type list parsed out of the signature.

        SCPatcher Algorithm 1 stage 1 filters candidates on signature compatibility;
        this is the field that check reads.
        """
        inner = self.signature[self.signature.find("(") + 1: self.signature.rfind(")")]
        return tuple(p.strip() for p in inner.split(",") if p.strip())

    @property
    def n_tokens(self) -> int:
        return len(tokenize(self.source))

    def to_node(self) -> dict:
        """Shape expected by GraphStore.upsert_code_graph."""
        return {
            "__label": "Function", "id": self.id, "signature": self.signature,
            "name": self.name, "visibility": self.visibility, "contract": self.contract,
            "file": self.file, "solc": self.solc, "modifiers": self.modifiers,
            "is_payable": self.is_payable, "n_external_calls": self.n_external_calls,
            "has_loop": self.has_loop, "n_state_reads": self.n_state_reads,
            "n_state_writes": self.n_state_writes,
            "state_write_after_call": self.state_write_after_call,
            "clone": self.clone, "guf": self.guf, "n_tokens": self.n_tokens,
            "label": self.label,
        }

    # `source` is deliberately absent. The graph holds the structure; the text lives in
    # the vector index (`docs.jsonl`), keyed by the same id. Carrying 100k function
    # bodies as node properties put ~100 MB of string into the write transactions and
    # bought nothing -- `store.function_context` reads signatures and types, never
    # bodies -- and it was enough to take the database down mid-load.


@dataclass
class ContractDoc:
    """One contract, with the state it owns. The other half of the code layer."""

    id: str
    name: str
    file: str
    solc: str | None = None
    is_library: bool = False
    state_vars: list[dict] = field(default_factory=list)

    # Ids of the contracts this one inherits from, nearest first (Slither's C3 order).
    # Needed to resolve `CALLS`: roughly half of all internal calls in modern Solidity
    # go to a base -- `_msgSender()`, `_update()` -- and resolving only within the
    # declaring contract silently drops every one of them.
    bases: list[str] = field(default_factory=list)

    def to_node(self) -> dict:
        return {"__label": "Contract", "id": self.id, "name": self.name,
                "file": self.file, "solc": self.solc, "kind":
                "library" if self.is_library else "contract"}


def _fid(*parts: str) -> str:
    return hashlib.sha1("::".join(parts).encode()).hexdigest()[:16]


SOLC_ARTIFACTS = Path.home() / ".solc-select" / "artifacts"
_PRAGMA = re.compile(r"pragma\s+solidity\s+([^;]+);")


def installed_solc() -> dict[tuple[int, int, int], Path]:
    """Every solc binary solc-select has provisioned, keyed by parsed version."""
    out: dict[tuple[int, int, int], Path] = {}
    if not SOLC_ARTIFACTS.is_dir():
        return out
    for d in SOLC_ARTIFACTS.iterdir():
        binary = d / d.name
        if not binary.exists():
            continue
        try:
            parts = tuple(int(x) for x in d.name.replace("solc-", "").split("."))
        except ValueError:
            continue
        if len(parts) == 3:
            out[parts] = binary
    return out


def solc_for_pragma(source: str) -> Path | None:
    """Pick an installed compiler satisfying the file's pragma.

    `tools/README.md` records single-version pinning as a known limitation, and it is a
    corpus-shaping one rather than a cosmetic one: every real vulnerability dataset is
    dominated by 0.4.x contracts, so a 0.8-only toolchain silently ingests almost none of
    them and the corpus ends up made entirely of modern, already-audited library code.

    The pragma is evaluated as the constraint it is, and among the installed compilers
    that satisfy it the newest patch of the lowest release line is taken. This used to match only the major/minor line and treat
    every pragma as a lower bound, so an exact pin -- `pragma solidity 0.4.25;` -- was
    handed 0.4.26 and refused to compile, and the contract was lost before any patch was
    planned. Three SmartBugs contracts were lost that way in the October re-measurement.

    When nothing installed satisfies the pragma, the old line-based choice is kept as a
    fallback: a caret-free legacy pragma often compiles on a later patch release, and a
    compile error later says more than refusing here would.
    """
    m = _PRAGMA.search(source)
    if not m:
        return None
    versions = re.findall(r"(\d+)\.(\d+)\.(\d+)", m.group(1))
    if not versions:
        return None
    installed = installed_solc()
    satisfying = [v for v in installed if pragma_allows(m.group(1), v)]
    if satisfying:
        # The lowest release line the pragma allows, newest patch within it: a range such
        # as `>=0.4.22 <0.6.0` was written for 0.4 and only tolerates 0.5, whose breaking
        # changes old code rarely survives.
        lowest_line = min(satisfying)[:2]
        return installed[max(v for v in satisfying if v[:2] == lowest_line)]
    want = tuple(int(x) for x in versions[0])
    line = [v for v in installed if v[:2] == want[:2] and v[2] >= want[2]]
    if line:
        return installed[max(line)]
    same_minor = [v for v in installed if v[:2] == want[:2]]
    return installed[max(same_minor)] if same_minor else None


_COMPARATOR = re.compile(r"(\^|~|>=|<=|>|<|=)?\s*v?(\d+)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?")


def pragma_allows(constraint: str, version: tuple[int, int, int]) -> bool:
    """Whether `version` satisfies a Solidity version pragma such as `^0.4.24`.

    Supports what real contracts write: a bare or `=` version (exact), `^` and `~`
    (both confined to the same minor line for 0.x releases, which is every release that
    matters here), the four inequalities, space-separated conjunctions, and `||`.
    Wildcard or missing components count as zero for comparison.
    """
    def comparators(group: str) -> list[tuple[str, tuple[int, int, int]]]:
        out = []
        for m in _COMPARATOR.finditer(group):
            if not m.group(2):
                continue
            op = m.group(1) or "="
            major, minor, patch = (int(p) if p and p.isdigit() else 0
                                   for p in (m.group(2), m.group(3), m.group(4)))
            out.append((op, (major, minor, patch)))
        return out

    def holds(op: str, bound: tuple[int, int, int]) -> bool:
        if op == "=":
            return version == bound
        if op == ">=":
            return version >= bound
        if op == ">":
            return version > bound
        if op == "<=":
            return version <= bound
        if op == "<":
            return version < bound
        # ^ and ~ : at least `bound`, within the same release line. For 0.x, ^0.4.24 is
        # <0.5.0; for 1.x and later it would be <2.0.0 -- Solidity has none, but the
        # rule costs one branch to state correctly.
        if version < bound:
            return False
        if op == "^" and bound[0] > 0:
            return version[0] == bound[0]
        return version[:2] == bound[:2]

    for group in constraint.split("||"):
        cs = comparators(group)
        if cs and all(holds(op, b) for op, b in cs):
            return True
    return False


def compiler_version(sl) -> str | None:
    """Solc version behind a Slither run, across crytic-compile layouts.

    crytic-compile moved `compiler_version` from the top-level object onto each
    compilation unit; reading the old location raises AttributeError on >= 0.4.
    """
    cc = getattr(sl, "crytic_compile", None)
    if cc is None:
        return None
    for unit in (getattr(cc, "compilation_units", None) or {}).values():
        version = getattr(getattr(unit, "compiler_version", None), "version", None)
        if version:
            return str(version)
    version = getattr(getattr(cc, "compiler_version", None), "version", None)
    return str(version) if version else None


# Re-exported, not reimplemented. This module used to carry a byte-identical copy whose
# docstring promised it matched `kg/facts.py`; the two then disagreed about whether a call
# inside a modifier counts, and only one of them was fixed. See the canonical definition.
from .facts import count_external_calls


def _writes_after_call(fn) -> bool:
    """Whether any state write follows an external call in CFG order.

    The reentrancy shape. Slither's reentrancy detectors report at contract granularity;
    retrieval needs it per function, so walk the nodes directly.

    Writes are tested *before* the current node is marked as a caller, so a single node
    that both calls out and writes -- `balance = target.call(...)` -- is not counted:
    that write is part of the call statement, not a state change left exposed after it.
    """
    seen_call = False
    for node in fn.nodes:
        if seen_call and node.state_variables_written:
            return True
        if node.low_level_calls or node.high_level_calls:
            seen_call = True
    return False


def ingest_file(path: Path | str, solc_version: str | None = None,
                label: str = "") -> tuple[list[FunctionDoc], list[ContractDoc]]:
    """Extract one file's implemented functions and the contracts that declare them.

    Interfaces and bodiless declarations are skipped: an unimplemented signature is not
    a repair exemplar.
    """
    if Slither is None:
        raise RuntimeError("slither-analyzer is not installed")

    path = Path(path)
    source_text = path.read_text(errors="replace")
    chosen = solc_version
    if chosen is None:
        auto = solc_for_pragma(source_text)
        chosen = str(auto) if auto else None
    sl = Slither(str(path), solc=chosen) if chosen else Slither(str(path))
    compiler = compiler_version(sl)

    # Slither returns every contract in the compilation unit, imports included. Without
    # this filter a widely-imported base like `Context` is re-ingested once per importing
    # file, which both multiplies the corpus and destroys GUF: the frequency signal would
    # be measuring import fan-out rather than independent reuse across contracts.
    here = path.resolve()

    docs: list[FunctionDoc] = []
    contracts: list[ContractDoc] = []
    for contract in sl.contracts:
        if contract.is_interface:
            continue
        declared_in = getattr(contract.source_mapping, "filename", None)
        if declared_in and Path(declared_in.absolute).resolve() != here:
            continue

        # Ids are derived from the *resolved* path, not the string the caller happened
        # to pass. A base contract is identified from the importing file, where Slither
        # reports it by absolute path, while its own ingest sees a corpus-relative one;
        # keying on anything but the resolved path makes those two names for the same
        # contract hash differently and inheritance can never be joined up.
        cid = _fid(str(here), contract.name)
        contracts.append(ContractDoc(
            id=cid, name=contract.name, file=str(path), solc=compiler,
            is_library=bool(contract.is_library),
            bases=[b for b in (_contract_id(x) for x in contract.inheritance) if b],
            state_vars=[{"name": v.name, "type": str(v.type),
                         "visibility": v.visibility,
                         "is_constant": bool(v.is_constant),
                         "is_immutable": bool(getattr(v, "is_immutable", False))}
                        for v in contract.state_variables],
        ))

        for fn in contract.functions_declared:
            # Slither synthesises `slitherConstructorVariables` and its constant twin to
            # hold state-variable initialisers. They are not Solidity anyone wrote, so
            # they are not repair exemplars -- and at 7,713 of 104,726 functions they
            # were 7.4% of the corpus, distorting clone groups and GUF and surfacing in
            # retrieval as an exemplar no reader could act on.
            if fn.is_constructor_variables:
                continue
            src = getattr(fn.source_mapping, "content", None)
            if not src or not fn.nodes:
                continue                      # declaration only, no body to learn from
            docs.append(FunctionDoc(
                id=_fid(str(here), contract.name, fn.full_name),
                file=str(path),
                contract=contract.name,
                name=fn.name,
                signature=fn.full_name,
                visibility=fn.visibility,
                source=src,
                solc=compiler,
                modifiers=[m.name for m in fn.modifiers],
                is_payable=bool(fn.payable),
                n_external_calls=count_external_calls(fn),
                has_loop=any("LOOP" in n.type.name for n in fn.nodes),
                n_state_reads=len(fn.state_variables_read),
                n_state_writes=len(fn.state_variables_written),
                state_write_after_call=_writes_after_call(fn),
                label=label,
                contract_id=cid,
                reads=sorted({v.name for v in fn.state_variables_read}),
                writes=sorted({v.name for v in fn.state_variables_written}),
                calls=internal_callees(fn),
            ))
    return docs, contracts


def _contract_id(contract) -> str:
    """The corpus id of a Slither contract, from wherever it is referenced."""
    fname = getattr(contract.source_mapping, "filename", None)
    if not fname:
        return ""
    return _fid(str(Path(fname.absolute).resolve()), contract.name)


def internal_callees(fn) -> list[str]:
    """Signatures of the user-defined functions `fn` calls internally.

    Slither 0.11 changed the shape of `internal_calls`: it used to yield the callee
    `Function` objects and now yields the *call operations*, which carry the callee on
    `.function`. The previous code read `c.full_name` behind a `hasattr` guard, so on
    this version every call silently vanished and the corpus produced zero `CALLS`
    edges -- the same failure mode as `external_calls_as_expressions`, and just as quiet.
    Both shapes are accepted here so an upgrade cannot re-break it, and this is covered
    by a test that asserts a known call is found rather than that the list is a list.

    `SolidityCall` operations are excluded: `require` and `keccak256` are builtins, not
    nodes in the graph, and an edge to a `Function` that does not exist is not an edge.
    """
    from slither.core.declarations import SolidityFunction

    out: set[str] = set()
    for call in fn.internal_calls:
        callee = getattr(call, "function", call)      # 0.11 operation, or a bare Function
        if isinstance(callee, SolidityFunction):
            continue
        name = getattr(callee, "full_name", None)
        if name:
            out.add(name)
    return sorted(out)


def assign_trust(docs: list[FunctionDoc]) -> list[FunctionDoc]:
    """Populate `clone` and `guf` across the whole corpus.

    Must run over the complete corpus, not per file -- frequency is *global* usage
    frequency, and a construction appearing once per file in fifty files is precisely
    the high-trust case the signal is meant to reward.
    """
    ids = [clone_id(d.source) for d in docs]
    freq = Counter(ids)
    for doc, cid in zip(docs, ids):
        doc.clone = cid
        doc.guf = freq[cid]
    return docs


LABEL_MARKER = ".labels"


def label_for(path: Path) -> str:
    """Vulnerability class of a corpus file, or "" when the corpus is unlabelled.

    A corpus opts in by placing an empty `.labels` file at its root, which declares that
    its immediate subdirectories are class names. Labelling every corpus by directory
    instead looks equivalent and is not: run over a mixed corpus it turns OpenZeppelin's
    module names -- `ERC721`, `governance`, `proxy` -- into "vulnerability classes", and
    the labelled retrieval evaluation then reports a precision figure computed over
    categories that do not mean anything. The marker keeps the opt-in explicit and local
    to the corpus that actually has labels.
    """
    for ancestor in path.parents:
        if (ancestor / LABEL_MARKER).exists():
            rel = path.relative_to(ancestor).parts
            return rel[0] if len(rel) >= 2 else ""
    return ""


def walk_corpus(root: Path | str, limit: int = 0) -> list[Path]:
    files = sorted(Path(root).rglob("*.sol"))
    return files[:limit] if limit else files


# A Slither run costs roughly a second, so a serial walk over a real Etherscan scrape is
# hours. Beyond that, one pathological file should not be able to stall the whole corpus.
MAX_SOURCE_BYTES = 400_000


def _ingest_one(args: tuple[str, str | None, str]) -> tuple[list[dict], list[dict], str | None]:
    """Worker body. Returns plain dicts because dataclasses cross process boundaries
    by pickle and the docs are large; a tuple of primitives is cheaper and safer."""
    path_str, solc_version, label = args
    try:
        docs, contracts = ingest_file(Path(path_str), solc_version, label=label)
        return [d.__dict__ for d in docs], [c.__dict__ for c in contracts], None
    except Exception as exc:                                   # noqa: BLE001
        return [], [], f"{type(exc).__name__}: {exc}"[:200]


def ingest_corpus(root: Path | str, solc_version: str | None = None, limit: int = 0,
                  on_error: str = "skip", jobs: int = 1, progress=None,
                  contracts_out: list | None = None,
                  ) -> tuple[list[FunctionDoc], list[tuple[Path, str]]]:
    """Ingest every `.sol` under `root`.

    Returns the documents and the list of (file, error) pairs that failed to compile.
    Failures are expected and reported rather than raised: a real corpus always contains
    files that need a solc version or a remapping we do not have, and losing the whole
    run to one of them is useless.

    Pass a list as `contracts_out` to also collect `ContractDoc`s; they are what the
    `DECLARES` and `OWNS` edges hang off, and without them the code layer has no graph
    structure at all.

    `jobs > 1` fans the walk out across processes. Each file is compiled independently
    and nothing is shared, so this is embarrassingly parallel; the only global step is
    `assign_trust`, which is deliberately left until every file is in, because frequency
    is *global* usage frequency and a per-worker count would be meaningless.
    """
    root = Path(root)
    paths = [p for p in walk_corpus(root, limit)
             if p.stat().st_size <= MAX_SOURCE_BYTES]
    work = [(str(p), solc_version, label_for(p)) for p in paths]

    docs: list[FunctionDoc] = []
    failures: list[tuple[Path, str]] = []

    def absorb(i, rows, crows, err):
        docs.extend(FunctionDoc(**r) for r in rows)
        if contracts_out is not None:
            contracts_out.extend(ContractDoc(**c) for c in crows)
        if err:
            failures.append((Path(work[i - 1][0]), err))
        if progress:
            progress(i, len(work), len(docs))

    if jobs <= 1:
        for i, item in enumerate(work, 1):
            rows, crows, err = _ingest_one(item)
            if err and on_error == "raise":
                raise RuntimeError(f"{item[0]}: {err}")
            absorb(i, rows, crows, err)
        return assign_trust(docs), failures


    with worker_pool(jobs) as pool:
        for i, (rows, crows, err) in enumerate(
                pool.map(_ingest_one, work, chunksize=8), 1):
            absorb(i, rows, crows, err)
    return assign_trust(docs), failures


def graph_elements(funcs: list[FunctionDoc],
                   contracts: list[ContractDoc]) -> tuple[list[dict], list[dict]]:
    """Assemble the code layer as nodes and edges for `GraphStore.upsert_code_graph`.

    This is what turns 100k `Function` nodes into a graph. The vocabulary is the one
    `schema.RELATIONSHIPS` already declares:

        Contract -DECLARES->  Function        Function -READS->  StateVar
        Contract -OWNS->      StateVar        Function -WRITES-> StateVar
        Function -CALLS->     Function        Function -GUARDED_BY-> Modifier

    `CALLS` is resolved against the declaring contract and then its bases, in C3 order
    -- the same lookup Solidity itself performs. It is *not* resolved by name across the
    corpus: a cross-contract call is an external call with different semantics, already
    recorded as `n_external_calls`, and an edge to whichever of the 21,562 contracts
    happened to share a name would be worse than no edge at all.

    Also emits `INHERITS`, which is what makes the base lookup auditable rather than an
    invisible step inside this function.
    """
    nodes: list[dict] = []
    edges: list[dict] = []

    var_id: dict[tuple[str, str], str] = {}
    known = {c.id for c in contracts}
    bases: dict[str, list[str]] = {}
    for c in contracts:
        nodes.append(c.to_node())
        bases[c.id] = c.bases
        for b in c.bases:
            if b in known:
                edges.append({"rel": "INHERITS", "src": c.id, "dst": b})
        for v in c.state_vars:
            vid = _fid(c.id, "var", v["name"])
            var_id[(c.id, v["name"])] = vid
            nodes.append({"__label": "StateVar", "id": vid, "name": v["name"],
                          "type": v["type"], "visibility": v["visibility"],
                          "is_constant": v["is_constant"],
                          "is_immutable": v["is_immutable"]})
            edges.append({"rel": "OWNS", "src": c.id, "dst": vid})

    by_sig: dict[tuple[str, str], str] = {}
    for f in funcs:
        nodes.append(f.to_node())
        if f.contract_id:
            edges.append({"rel": "DECLARES", "src": f.contract_id, "dst": f.id})
            by_sig[(f.contract_id, f.signature)] = f.id

    seen_mod: set[str] = set()
    for f in funcs:
        for name in f.reads:
            target = var_id.get((f.contract_id, name))
            if target:
                edges.append({"rel": "READS", "src": f.id, "dst": target})
        for name in f.writes:
            target = var_id.get((f.contract_id, name))
            if target:
                edges.append({"rel": "WRITES", "src": f.id, "dst": target})
        for callee in f.calls:
            for owner in (f.contract_id, *bases.get(f.contract_id, ())):
                target = by_sig.get((owner, callee))
                if target:
                    if target != f.id:
                        edges.append({"rel": "CALLS", "src": f.id, "dst": target})
                    break        # first match wins, as Solidity's own C3 lookup does
        for name in f.modifiers:
            mid = _fid(f.contract_id, "mod", name)
            if mid not in seen_mod:
                seen_mod.add(mid)
                nodes.append({"__label": "Modifier", "id": mid, "name": name})
            edges.append({"rel": "GUARDED_BY", "src": f.id, "dst": mid})

    return nodes, edges


def iter_batches(docs: list[FunctionDoc], size: int) -> Iterator[list[FunctionDoc]]:
    for i in range(0, len(docs), size):
        yield docs[i:i + size]
