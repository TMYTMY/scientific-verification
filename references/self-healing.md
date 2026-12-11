# Bounded self-healing (references/self-healing.md)

Load this when a round fails: round scoring and the stall rules. The cap, hypothesis rule, and circuit-breaker list stay in [SKILL.md](../SKILL.md) Procedure step 4.

## Round scoring

- Track lexicographic `V_t = (S_t, −E_t)` across `S_t` (`1=static/compile`, `2=Gate 0/unit`, `3=oracle/invariant`, `4=regression`, `5=Gate 0B/replay/check`) vs high-water `V* = max` of earlier rounds (round 1 has no `V*`: it only sets it), with `Sig_t = (target check/file, error type, digest)` anchored on immutable acceptance at `S ∈ {2,3}` and failing rule/test/mutant/scan at `S ∈ {1,4,5}`; `seen_sigs` holds the sigs of earlier rounds that ended at stage `S*`.
- Per round, first match wins: (a) strictly beats `V*` (`S_t > S*`, or `S_t == S*` & `E_t < E*`) → `stall = 0`; (b) `S_t == S*` and `Sig_t ∈ seen_sigs` → circuit-breaker (1); (c) `S_t == S*`, `E_t == E*` and `Sig_t ∉ seen_sigs` (same stage and count, different error) → `stall = 0`; (d) anything else, including every stage drop `S_t < S*` and every return to `S*` with `E_t > E*`, whatever its sig → `stall += 1`.
