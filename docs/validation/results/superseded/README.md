# Superseded results

Kept, not deleted. Each file here was replaced by a later run; the reason is below.

| File | Why it was replaced |
|---|---|
| `v4_seed2_same_layout_as_seed0.json`, `v4_seed3_...`, `v4_seed4_...` | K-means (10 restarts) returned the same block partition for random states 0, 2, 3 and 4, so these three runs repeat the seed 0 layout. Replaced by runs on distinct layouts (`protocols.block_layout_state`). |
| `block_seed_robustness_v4_main_two_layouts.json` | Summarised the five files above and `v4_main`/`v4_seed1`: two distinct layouts, not five. |
| `v4_seed1_old_rule.json` | A real second layout (39 of 273 sensors in other blocks than layout 0), replaced so that layouts 1 to 4 all follow one rule: each puts at least 10% of the target sensors in a different block from every earlier layout (`protocols.block_layout_state`). |
| `hotspot_power_whole_record_offset.json` | Measured the noise of a hotspot test as the spread of W-week means around each sensor pair's whole-record offset, which keeps slow drift that a swap halfway or a fresh co-location cancels: it overstated both designs' error. It also compared that noise with map disagreements averaged over each pair's whole record instead of over a test-length window, and scored EPA monitor pairs at any distance with the PurpleAirs beside the monitors as inputs. Replaced by a run that simulates each design window by window (`hotspot_power.design_errors`). |
| `epa_formula_recheck_constant_gap_only.json` | The D5 recheck with three humidity inputs. Its three variants are reproduced exactly by the later run, which adds two more (missing onboard humidity filled with the fitted line instead of a constant gap). Kept so the earlier file stays traceable. |
| `phase4_configurations_with_earlier_layouts.json` | Identical to the re-run in every value the re-run writes. Kept because it also holds `other_block_layouts_superseded`: the idw_input results on the earlier, nearly identical block layouts, which a run from scratch does not write. |
| `audit_reproduction_variogram_on_every_day.json` | Written by harness code older than its first commit (0595eb7). In the three protocols that hold out 2025 on (`year`, `block_b50_year`, `block_b100_year`), its kriging variogram was fitted on every day, the held-out ones included; the committed code fits it on the training days only (`baselines.fit_variogram`). `docs/validation/logs/regen/variogram_days_check.json` refits both ways and reproduces both files. Every other value agrees with the re-run to floating-point noise. |
