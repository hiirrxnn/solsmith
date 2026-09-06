
## RQ5 -- the gas/security frontier

11 weightings, alpha on gas and beta = 1 - alpha on security. Each row is a full pipeline run at that weighting, not a predicted plan.

| alpha | runtime gas | deploy gas | repairs (ORR) | no regression | JOR |
|---:|---:|---:|---:|---:|---:|
| 0.0 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.1 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.2 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.3 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.4 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.5 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.6 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.7 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.8 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 0.9 | +0.0655% | -0.1403% | 0% | 100% | 100% |
| 1.0 | +0.0655% | -0.1403% | 0% | 100% | 100% |

    gas      ----------------------  (flat)   alpha 0 -> 1
    repairs  ----------------------  (flat)

**Flat.** Every weighting produced the same measured outcome. Two different things produce that, they are not distinguishable from these rows, and this script does not have the evidence to choose between them:

1. **The plan never changed.** Where only one pattern is applicable to a function, or where a contract's gas candidate and its repair sit on different functions and never compete for a slot, the planner selects the same set at every alpha. `bench/vault` is that shape by design -- it is RQ2's control, chosen because nothing interacts on it.
2. **The plan changed and the patcher could not act on the difference.** A weighting that drops a pattern changes nothing measurable if that pattern was a no-op on this contract anyway. This is the live case on `bench/vault`: `solsmith frontier` shows `Vault.withdraw` dropping `vuln.access_control_modifier` at alpha=1.0, and the rule-based patcher declines that pattern here regardless, because Vault declares no owner-like state variable for the guard to reference.

The second is a statement about the *patcher*, not about the contracts, and it is the one that bites: a frontier cannot appear until the weighting moves a pattern the patcher will actually apply. Run `solsmith frontier <file>` to see which case holds -- it prints the plan per alpha and costs no Foundry time. Reporting the flat line is honest; asserting a cause this data cannot show would not be.
