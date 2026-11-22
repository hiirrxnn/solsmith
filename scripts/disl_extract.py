#!/usr/bin/env python3
"""Select modern, self-contained Solidity files from one DISL shard into a corpus directory.

DISL (Morello et al., ASSERT-KTH, MIT licence) is 514,506 deduplicated Solidity files
deployed to Ethereum mainnet, published as Parquet on Hugging Face (`ASSERT-KTH/DISL`,
config `decomposed`). The thesis corpus is 99.2% Solidity 0.4/0.5, so the gas patterns
that only exist on 0.8 had almost no real examples: `gas.unchecked_increment` applied to
44 functions. This keeps the rows that

  * are Solidity, compiled with a 0.8.x compiler on Etherscan (`compiler_version`), and
  * import nothing -- a decomposed file that imports a sibling cannot be compiled alone,
    and the sibling may have been deduplicated away.

Needs pyarrow, which the project does not depend on; run it with a Python that has it:

    workdir/tools-venv/bin/python -I scripts/disl_extract.py \\
        workdir/disl-download/part.0.parquet workdir/kg-modern/corpus/disl

Writes one `.sol` per row as `<address>_<file name>`, and `<out>.manifest.json` *beside*
the directory recording where each came from -- inside it, crytic-compile mistakes the JSON
for a solc-json build and warns on every file. Files are written verbatim: no pragma is
rewritten to suit a compiler.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

IMPORT = re.compile(r"^\s*import\s", re.MULTILINE)
SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def keep(row: dict) -> str | None:
    """Why a row is skipped, or None to keep it."""
    if row.get("language") != "Solidity":
        return "not Solidity"
    if not re.match(r"v?0\.8\.\d+", row.get("compiler_version") or ""):
        return "not compiled with 0.8"
    if IMPORT.search(row.get("source_code") or ""):
        return "imports another file"
    if not (row.get("source_code") or "").strip():
        return "empty"
    return None


def main(argv: list[str]) -> int:
    import pyarrow.parquet as pq

    if len(argv) != 2:
        print(__doc__)
        return 2
    shard, out = Path(argv[0]), Path(argv[1])
    out.mkdir(parents=True, exist_ok=True)
    cols = ["contract_address", "contract_name", "file_path", "language", "compiler_version",
            "license_type", "source_code"]
    rows = pq.read_table(shard, columns=cols).to_pylist()
    why: Counter = Counter()
    manifest = []
    for row in rows:
        reason = keep(row)
        if reason:
            why[reason] += 1
            continue
        name = SAFE.sub("_", Path(row["file_path"] or row["contract_name"] or "x").name)
        if not name.endswith(".sol"):
            name += ".sol"
        dest = out / f"{row['contract_address']}_{name}"
        if dest.exists():
            why["duplicate address and file name"] += 1
            continue
        dest.write_text(row["source_code"])
        why["kept"] += 1
        manifest.append({"file": dest.name, "address": row["contract_address"],
                         "contract": row["contract_name"], "path": row["file_path"],
                         "compiler": row["compiler_version"], "license": row["license_type"]})
    out.with_name(out.name + ".manifest.json").write_text(json.dumps(
        {"source": "huggingface.co/datasets/ASSERT-KTH/DISL (decomposed, MIT)",
         "shard": shard.name, "rows": len(rows), "counts": dict(why), "files": manifest},
        indent=1))
    for k, v in why.most_common():
        print(f"  {k:32s} {v:>6,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
