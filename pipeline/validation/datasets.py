"""Named datasets the harness can score.

    production    the table the deployed model was trained on, loaded by the
                  production loader (screened and median-filled its way)
    v3_asis       the August table as it is: legacy rows in, two weather sources
    v3_nolegacy   the August table without the legacy rows (repair D3 only)
    v4            the repaired table: no legacy rows, one weather source (D3 + D4)
    v4_allrows    v4 with EVERY day scored. Training is unchanged (days above
                  75 ug/m3 are still not trained on); only the scoring changes.
    v4_qc2024     v4 with each sensor screened on its readings through 2024
                  only, so a train-through-2024 split uses nothing later

The three v3/v4 tables go through the same code (pipeline/build_training_table.py)
and the same in-fold screening and filling, so differences between them are the
repairs and nothing else. "production" differs in more ways (fewer sensors, its
own loader) and is there to reproduce published numbers.
"""
from __future__ import annotations

import importlib.util
import os

import pandas as pd

from . import config as C
from .data import Dataset, load_production, load_production_frame

NAMES = ["production", "v3_asis", "v3_nolegacy", "v4", "v4_allrows", "v4_qc2024"]
VARIANTS = {"v4_allrows": ("v4", {"cap": None, "train_cap": C.PM25_TRAIN_CAP}),
            "v4_qc2024": ("v4", {"qc_through_year": C.TRAIN_LAST_YEAR})}


def _builder():
    spec = importlib.util.spec_from_file_location("build_training_table",
                                                  os.path.join(C.PIPE, "build_training_table.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def frame(name: str) -> pd.DataFrame:
    if name == "v4":
        return pd.read_parquet(C.TABLE_V4)
    if name == "v3_asis":
        return _builder().build(drop_legacy=False, unify_weather=False)[0]
    if name == "v3_nolegacy":
        return _builder().build(drop_legacy=True, unify_weather=False)[0]
    raise KeyError(name)


def get(name: str, **kw) -> Dataset:
    return get_with_frame(name, **kw)[0]


def get_with_frame(name: str, **kw):
    """(Dataset, the frame it was built from). The frame is needed where rows
    other than the targets matter (weather at monitor sites, provenance)."""
    if name == "production":
        df = load_production_frame()
        return Dataset(df, kw.pop("name", "production_v2"), apply_qc=False, **kw), df
    base, extra = VARIANTS.get(name, (name, {}))
    df = frame(base)
    return Dataset(df, name, **dict(extra, **kw)), df
