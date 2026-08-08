# Experiment plan

## RQ1 — Effectiveness
Does SolSmith reduce gas and eliminate findings simultaneously?
Headline metric **JOR** (gas fell ∧ findings did not rise ∧ equivalence held).
Report deployment *and* runtime ratios; GasAgent reports deployment only, and the packing
family diverges between the two.

## RQ2 — Is the joint formulation necessary?
**The decisive experiment.** Compare against `sequential` (GasAgent-repro → SCPatcher-repro).
Measure specifically: how often does the repair pass undo an optimization, and how often
does the optimization pass reintroduce a resolved finding? If sequential composition is
lossless, the thesis has no subject. Expect losses concentrated in the
reentrancy/storage-caching and initializer/immutable pairs.

## RQ3 — Does correctness verification change the conclusions?
Re-score the baselines under our equivalence oracle. GasAgent reports 82/100 contracts
optimized; the question is how many of those survive differential fuzzing. Any gap here
is a result in itself and is the strongest possible motivation for the outer loop.

## RQ4 — Component necessity (ablations)
`no_kg`, `no_constraints`, `no_safety_edges`, `no_planner`, `no_outer_loop`,
`no_symbolic`, `no_feedback`. Each isolates one claimed contribution.

## RQ5 — The gas/security frontier
Sweep α ∈ [0,1] in `PatchPlanner.pareto_frontier`. Plot gas saved against high/medium
findings resolved. No prior system can produce this curve because none optimises both.

## RQ6 — Cost
Tokens and USD per contract, rounds to convergence, wall clock. Run the primary
configuration on an open-weight model; Heimdallr's result on GPT-oss-120B is the
precedent for claiming proprietary models are not required.

## Threats to validity — write these down now

1. **Test-suite availability** biases the eval set toward well-engineered repos, which
   are already gas-conscious. Expect *lower* headline savings than GasAgent's 9.97% on
   arbitrary Etherscan contracts. Say so, and report the two populations separately.
2. **Fuzzing is sampling.** T2 passing is evidence, not proof. Report the T3 share
   honestly; it will be small.
3. **Attribution.** Multi-pattern rounds yield a joint delta. Default attribution is
   biased; `--attribution=loo` is the unbiased-but-expensive alternative. Report both on
   a subset.
4. **Adversarial harness completeness.** `testAdv` proves the specific modelled exploit
   is closed, not that the class is eliminated.
5. **Detector-defined security.** Slither findings are a proxy for vulnerability, the
   same proxy SCPatcher relies on. Manual review of a sample is the mitigation.
