# Superseded results

Kept, not deleted. Each file here was replaced by a later run; the reason is below.

| File | Why it was replaced |
|---|---|
| `v4_seed2_same_layout_as_seed0.json`, `v4_seed3_...`, `v4_seed4_...` | K-means (10 restarts) returned the same block partition for random states 0, 2, 3 and 4, so these three runs repeat the seed 0 layout. Replaced by runs on distinct layouts (`protocols.block_layout_state`). |
| `block_seed_robustness_v4_main_two_layouts.json` | Summarised the five files above and `v4_main`/`v4_seed1`: two distinct layouts, not five. |
| `v4_seed1_old_rule.json` | A real second layout (39 of 273 sensors in other blocks than layout 0), replaced so that layouts 1 to 4 all follow one rule: each puts at least 10% of the target sensors in a different block from every earlier layout (`protocols.block_layout_state`). |
