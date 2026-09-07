"""The pipeline must work on the contract the file is about.

`optimise` took the first `contract` declaration in the file and used it for everything
-- facts, plan, harness, gas probe, measurement. On **19 of the 143** SmartBugs files that
is not the subject, and the misses are not marginal:

    0x627fa62c...   analysed `Ownable`      instead of `TokenBank`
    smart_billions  analysed `ERC20Basic`   instead of `SmartBillions`
    BECToken        analysed `ERC20Basic`   instead of `PausableToken`

`Ownable` is a three-function ownership mixin; `ERC20Basic` is an abstract interface with
no bodies at all. Those rounds could only ever no-op, and the funnel recorded them as
`patcher no-op` -- a claim about the patcher standing in for a contract nobody examined.

`scripts/validate_attackers.py` has always selected by entrypoint count, which is part of
why its reach measurement and the pipeline's undecided rate disagreed so widely: the two
were not looking at the same contracts.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.optimise import _contract_name, select_target


class _Fn:
    """Enough of a Slither function for `harness_gen.entrypoints` to rank it."""

    def __init__(self, name, visibility="public"):
        self.name = name
        self.full_name = f"{name}()"
        self.visibility = visibility
        self.is_constructor = False
        self.is_fallback = False
        self.is_receive = False
        self.view = False
        self.pure = False
        self.payable = False
        self.parameters = []
        self.return_type = []
        # `entrypoints` reads the body text to decide whether a function sends value.
        self.source_mapping = type("_SM", (), {"content": ""})()


class _Contract:
    def __init__(self, name, n_fns, is_interface=False, is_library=False):
        self.name = name
        self.is_interface = is_interface
        self.is_library = is_library
        self.functions_entry_points = [_Fn(f"f{i}") for i in range(n_fns)]
        self.functions = self.functions_entry_points


class _Slither:
    def __init__(self, *contracts):
        self.contracts = list(contracts)


def _finding(contract, impact="High"):
    return {"impact": impact,
            "elements": [{"type_specific_fields": {"parent": {"name": contract}}}]}


def test_a_findings_free_file_still_ranks_by_surface():
    """The selector runs before Slither in `solsmith analyse`, and must work there."""
    sl = _Slither(_Contract("Ownable", 3), _Contract("TokenBank", 12))
    assert select_target(sl, "Ownable") == "TokenBank"


def test_the_victim_is_chosen_over_a_larger_attacker_poc():
    """`modifier_reentrancy.sol` ships an `attack` contract with the bigger surface.

    Entrypoint count alone selects the attacker. Slither's findings land on the victim,
    which is what settles it -- and this is the case that made findings the primary key.
    """
    sl = _Slither(_Contract("ModifierEntrancy", 1), _Contract("Bank", 1),
                  _Contract("attack", 2))
    assert select_target(sl, "ModifierEntrancy",
                         [_finding("ModifierEntrancy")]) == "ModifierEntrancy"


def test_surface_breaks_ties_among_contracts_that_all_have_findings():
    """On `0x627fa62c` the findings are spread over `TokenBank` (1) and `Token` (2).

    Ranking on *most findings* would pick the token; ranking on has-a-finding then
    surface picks the bank, which is the contract the file is about.
    """
    sl = _Slither(_Contract("Ownable", 2), _Contract("Token", 3),
                  _Contract("TokenBank", 7))
    findings = [_finding("Token"), _finding("Token"), _finding("TokenBank")]
    assert select_target(sl, "Ownable", findings) == "TokenBank"


def test_a_low_severity_finding_does_not_promote_a_contract():
    """Informational noise is on almost everything; only high/medium marks a subject."""
    sl = _Slither(_Contract("Helper", 1), _Contract("Vault", 6))
    assert select_target(sl, "Helper", [_finding("Helper", "Informational")]) == "Vault"


def test_the_subject_is_chosen_over_a_mixin_declared_first():
    """The `Ownable` / `TokenBank` shape, which is four files in this corpus."""
    sl = _Slither(_Contract("Ownable", 3), _Contract("TokenBank", 12))
    assert select_target(sl, "Ownable") == "TokenBank"


def test_an_abstract_interface_is_never_the_target():
    """`ERC20Basic` has no bodies, so every round against it can only no-op."""
    sl = _Slither(_Contract("ERC20Basic", 6, is_interface=True),
                  _Contract("SmartBillions", 9))
    assert select_target(sl, "ERC20Basic") == "SmartBillions"


def test_a_file_whose_subject_is_first_is_unchanged():
    """The fix must not move any of the 124 files that were already right."""
    sl = _Slither(_Contract("SimpleDAO", 5), _Contract("Mallory", 2))
    assert select_target(sl, "SimpleDAO") == "SimpleDAO"


def test_a_tie_keeps_the_first_declaration():
    """Declaration order is `slither.contracts` order, so ties preserve old behaviour."""
    sl = _Slither(_Contract("First", 4), _Contract("Second", 4))
    assert select_target(sl, "First") == "First"


def test_a_library_is_never_the_target():
    """Slither's `is_interface` is False for a library, so the interface rule misses it.

    `spank_chain_payment.sol` selected `ECTools`, a signature-recovery library with a
    large public surface, over `LedgerChannel` -- the contract the SpankChain hack was
    about. A library has no storage and is not the subject of a vulnerability report.
    """
    sl = _Slither(_Contract("ECTools", 9, is_library=True),
                  _Contract("LedgerChannel", 6))
    assert select_target(sl, "Token") == "LedgerChannel"


def test_a_library_is_skipped_even_when_it_carries_the_findings():
    """Findings rank first, so the exclusion has to happen before the ranking."""
    sl = _Slither(_Contract("ECTools", 9, is_library=True),
                  _Contract("LedgerChannel", 6))
    assert select_target(sl, "Token", [_finding("ECTools")]) == "LedgerChannel"


def test_a_file_of_nothing_but_interfaces_falls_back():
    """A worse target is better than no contract at all."""
    sl = _Slither(_Contract("IERC20", 6, is_interface=True))
    assert select_target(sl, "IERC20") == "IERC20"


def test_a_contract_with_no_entrypoints_is_not_selected():
    """A library of internal helpers has no surface to fuzz or repair through."""
    sl = _Slither(_Contract("Helpers", 0), _Contract("Vault", 2))
    assert select_target(sl, "Helpers") == "Vault"


def test_the_filename_still_comes_from_the_first_declaration():
    """The two are deliberately separate: the file is named, the target is chosen."""
    src = "pragma solidity ^0.4.24;\ncontract Ownable { }\ncontract TokenBank { }\n"
    assert _contract_name(src, "fallback") == "Ownable"


# ------------------------------------------------------------------ the file, not the name

def test_nothing_derives_a_path_from_the_contract_name():
    """The scaffolded file is named after the *first* declaration and the target is
    chosen by `select_target`, so the two differ on 19 of the 143 corpus files.

    Deriving `src/{contract}.sol` looked right for as long as they were always equal and
    raises on exactly those nineteen -- which is how the first version of this fix broke
    the contracts it was written to repair. The scaffold writes one source file, so
    globbing it is both correct and shorter.
    """
    import inspect

    from solsmith import optimise as mod

    src = inspect.getsource(mod)
    assert 'f"{contract}.sol"' not in src, (
        "a path is still built from the contract name; it must come from the scaffolded "
        "file, which is named after the first declaration")


def test_the_scaffold_writes_exactly_one_source_file():
    """Which is what makes globbing for it unambiguous."""
    import tempfile

    from solsmith.scaffold import make_project

    with tempfile.TemporaryDirectory() as d:
        work = Path(d) / "p"
        make_project(work, "pragma solidity ^0.8.20;\ncontract A {}\n", "A.sol")
        assert [p.name for p in (work / "src").glob("*.sol")] == ["A.sol"]
