#!/bin/zsh
# Re-run every validation result that was written with uncommitted code, or
# that mixed predictions from such code, at ONE commit with nothing
# uncommitted, starting from an empty prediction cache (apart from the two
# blend4_deployed predictions of promotion_current_model.json, made at f5d8caa
# with nothing uncommitted). Two queues run side by side; Q-A starts only after
# v4_main has cached the shared reference predictions, and its production D6
# run waits for audit_reproduction, so no two runs write one cache file.
#   PY=/path/to/python zsh docs/validation/logs/regen/regen.sh
cd "${0:A:h}/../../../.."
PY=${PY:-.venv/bin/python}
L=docs/validation/logs/regen
Q=$L/queue.log
S=pipeline/calibration_backtest/scripts
BT=pipeline/data_pull_cache
uncommitted() { git status --porcelain --untracked-files=all -- pipeline tests | grep -c '\.py$' }
step() {   # step NAME command...
  local name=$1; shift
  echo "=== $(date '+%H:%M:%S') $name: ${(j: :)@}" >> $Q
  ( time "$@" ) > $L/$name.log 2>&1
  echo "exit $? $name ($(date '+%H:%M:%S'))" >> $Q
}
cli() { "$PY" -m pipeline.validation.cli "$@" }
exp() { "$PY" -m pipeline.validation.experiments "$@" }
backtest() {   # backtest BUNDLE_DIR OUT_DIR
  mkdir -p $2/results &&
  "$PY" -I $S/build_dataset.py . $BT/backtest/monitor_truth.parquet $2/monitor_days.parquet --bundle $1 &&
  "$PY" -I $S/evaluate.py $2/monitor_days.parquet $2/results model &&
  "$PY" -I $S/tune_slope.py $2/monitor_days.parquet $2/results/tune_slope_model.json model &&
  "$PY" -I $S/verify_shipped.py . $2/monitor_days.parquet $2/results $2/results/verify_shipped.json
}
candidate() {   # candidate OUT_DIR [--with-idw]
  local out=$1; shift
  mkdir -p $out &&
  "$PY" pipeline/03_train_enhanced.py --out-dir $out --table pipeline/training_table_v4.parquet \
      --models rf --rf-trees 80 --skip-loso "$@" &&
  "$PY" pipeline/14_export_training_sensors.py --source parquet --source-path pipeline/training_table_v4.parquet \
      --out $out/training_sensors.json
}

rm -f $L/*.done
echo "=== $(date '+%Y-%m-%d %H:%M:%S') regen start at $(git rev-parse HEAD) (uncommitted source files: $(uncommitted)); prediction cache holds $(ls $BT/validation_preds | wc -l | tr -d ' ') files: $(ls $BT/validation_preds | tr '\n' ' ')" >> $Q
SINGLE=(rf80 rf300 lgbm lgbm_l2 lgbm_rowstop xgb xgb_l2 cat)

qb() {
  step v4_main_rf80 cli run --dataset v4 --models rf80 --protocols all --out v4_main
  touch $L/v4_main.done
  step v4_monitors_rf80 cli monitors --dataset v4 --models rf80 --out v4_main
  step audit_reproduction cli run --dataset production --models rf80 --protocols random80_20 loso10 year \
      block_b25 block_b50 block_b100 block_b50_year block_b100_year city_DFW_live --out audit_reproduction --no-monitors
  touch $L/audit.done
  step v4_monitors_rf80_screened cli monitors --dataset v4 --models rf80 --pool screened --out v4_monitors_screened_pool
  step v4_allrows_rf80 cli run --dataset v4_allrows --models rf80 --protocols loso10 curve year block_b50_year --out v4_allrows
  step v4_qc2024_rf80 cli run --dataset v4_qc2024 --models rf80 --protocols year block_b25_year block_b50_year --out v4_qc2024
  step d3_v3_asis cli run --dataset v3_asis --models rf80 --protocols loso10 block_b25 block_b50 block_b100 year --out d3_v3_asis --no-monitors
  step d3_v3_nolegacy cli run --dataset v3_nolegacy --models rf80 --protocols loso10 block_b25 block_b50 block_b100 year --out d3_v3_nolegacy --no-monitors
  step d3_v3_nolegacy_monitors cli monitors --dataset v3_nolegacy --models rf80 --out d3_v3_nolegacy
  step ej exp ej --model rf80
  step phase4_configurations exp phase4 --model rf80
  local kept=$("$PY" -c "
import json
d = json.load(open('docs/validation/results/phase4_configurations.json'))
print(' '.join(n for n, c in d['configurations'].items() if c.get('decision', {}).get('kept')))")
  echo "=== $(date '+%H:%M:%S') passed the rule on the first layout: [$kept]" >> $Q
  [[ -n "$kept" ]] && step phase4_layouts exp layouts --model rf80 --names ${=kept}
  step data_checks "$PY" -m pipeline.validation.data_checks
  step population_v4 cli population --dataset v4
  step population_production cli population --dataset production
  step correlation_production cli correlation --dataset production
  step correlation_v4 cli correlation --dataset v4
  step correlation_v4_max75 cli correlation --dataset v4 --max-pm 75
  step candidate_rf80_v4 candidate models_candidate/rf80_v4
  step candidate_rf80_idw_v4 candidate models_candidate/rf80_idw_v4 --with-idw
  step backtest_deployed backtest models $BT/backtest
  step backtest_rf80_v4 backtest models_candidate/rf80_v4 $BT/backtest_rf80_v4
  step backtest_rf80_idw_v4 backtest models_candidate/rf80_idw_v4 $BT/backtest_rf80_idw_v4
  touch $L/qb.done
}

qa() {
  while [[ ! -e $L/v4_main.done ]]; do sleep 15; done
  step p3_models cli run --dataset v4 --models $SINGLE blend4 --protocols block_b50 block_b25 --out v4_models
  step p3_diag cli run --dataset v4 --models rf80 rf300 lgbm lgbm_l2 --protocols loso10 year block_b50_year --out v4_models
  step p3_monitors cli monitors --dataset v4 --models rf80 rf300 lgbm lgbm_l2 xgb cat blend4 --out v4_models
  step d6_date_stopping_v4 cli run --dataset v4 --models lgbm lgbm_rowstop lgbm_datestop --protocols block_b25 block_b50 \
      --out d6_date_stopping_v4 --no-monitors --no-kriging
  while [[ ! -e $L/audit.done ]]; do sleep 15; done
  step d6_early_stopping cli run --dataset production --models lgbm_rowstop lgbm lgbm_l2 --protocols loso10 block_b50 \
      --out d6_early_stopping --no-monitors --no-kriging
  touch $L/qa.done
}

qb &
qa &
wait
step compare_d3 cli compare --a v3_asis --b v3_nolegacy --model rf80
step compare_d4 cli compare --a v3_nolegacy --b v4 --model rf80
step seeds cli seeds --results v4_main v4_seed1 v4_seed2 v4_seed3 v4_seed4
step weighted cli weighted --results v4_main --dataset v4
step figures cli figures --results v4_main
step phase3_model_choice exp models
step tree_counts "$PY" -m pipeline.validation.tree_counts
echo "=== $(date '+%Y-%m-%d %H:%M:%S') regen done at $(git rev-parse HEAD) (uncommitted source files: $(uncommitted))" >> $Q
