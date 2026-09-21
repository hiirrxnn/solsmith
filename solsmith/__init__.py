"""SolSmith: KG-guided, dual-loop verified joint gas optimization and security repair."""
import os
import pathlib

__version__ = "0.1.0"

# Slither shells out to `solc` *by name*, so `.venv/bin` has to be on PATH even when the
# interpreter was named explicitly. `.venv/bin/python -m solsmith.cli frontier ...` looks
# self-sufficient and is not: in a shell with the venv unactivated it dies with
# `[Errno 2] No such file or directory: 'solc'` from inside Slither, which reads as a
# broken contract rather than a broken environment.
#
# Three places had fixed this separately and none of them covered the others:
# `tests/conftest.py` at collection, `scripts/demo_preflight.sh` with an export, and
# `docs/DEMO.md` by telling the reader. The pre-flight exporting it *itself* was the
# trap -- it passed its own `frontier` and `retrieve` checks, printed thirteen green
# lines, and the same commands typed by hand still failed. Doing it here means every
# entry point (CLI, web server, corpus runner, test suite) gets it from one place.
#
# Prepended, not appended: a system `solc` of the wrong version is worse than none,
# because it compiles and produces different bytecode.
def _put_venv_on_path() -> None:
    venv_bin = pathlib.Path(__file__).resolve().parent.parent / ".venv" / "bin"
    if not venv_bin.is_dir():
        return                      # installed rather than run from a checkout
    current = os.environ.get("PATH", "")
    if str(venv_bin) in current.split(os.pathsep):
        return
    os.environ["PATH"] = f"{venv_bin}{os.pathsep}{current}" if current else str(venv_bin)


_put_venv_on_path()
