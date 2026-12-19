# Bounded self-healing (references/self-healing.md)

Load this when a round fails. The cap, hypothesis rule, and circuit-breakers stay in [SKILL.md](../SKILL.md) Procedure step 4.

## Rules

1. **Max 3 rounds.**
2. **Stop when the same failure signature appears twice** (same failing check/file + error type, anchored on immutable acceptance).
3. **Stop when 2 consecutive rounds get worse** (stage drops or the set of failing checks grows).
