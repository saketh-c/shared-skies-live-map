"""Turn a training table into the arrays the harness works on.

A Dataset holds, for S sensors and T days:
    DK        S x S great-circle distances in km, -1 on the diagonal
    Y, Y2, M  T x S same-day PM2.5, its square and a 0/1 "has a reading" mask,
              for sensors that passed screening (the neighbour pool). Rows above
              the training cap stay in here: production keeps them as neighbours.
    si, di, y one entry per candidate target row (PM2.5 at or below the cap)
    trainable one flag per target row: may a model be fitted to it. Normally
              every target row; with cap=None and a train_cap, the rows above
              the train cap are scored but never trained on (the "every day
              scored" sensitivity).
    X0        the model inputs that do not depend on the fold. The neighbour
              columns and dist_to_nearest_sensor are filled per fold by
              features.assemble(), and missing values are filled per fold too.
"""
from __future__ import annotations

import importlib.util
import os
import sys

import numpy as np
import pandas as pd

from . import config as C

R_EARTH_KM = 6371.0
FOLD_FEATURES = set(C.NEIGHBOR_FEATURES) | {"dist_to_nearest_sensor", "idw_pm25"}   # built per fold by features.py


def haversine_km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2.0) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2.0) ** 2
    return 2.0 * R_EARTH_KM * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def dist_to_coast(lat, lon):
    out = np.full(len(lat), np.inf)
    for plat, plon in C.TX_COAST_POINTS:
        out = np.minimum(out, haversine_km(lat, lon, plat, plon))
    return out


def check_features(features, allow=()):
    bad = [f for f in features if f in C.FORBIDDEN_FEATURES and f not in allow]
    if bad:
        raise ValueError("these columns must never be model inputs: %s" % bad)


class Dataset:
    def __init__(self, df: pd.DataFrame, name: str, features=None, apply_qc: bool = True,
                 cap: float = C.PM25_TRAIN_CAP, allow_features=(), keep_missing=(),
                 train_cap="same", qc_through_year=None):
        """df needs sensor_id, date, pm25, latitude, longitude, in_tx and every
        feature that is not built per fold. Row order is kept as given.

        apply_qc      screen sensors with the production rule (False when the
                      frame was already screened, e.g. by the production loader)
        cap           rows above it are not target rows at all (None: every row is)
        train_cap     rows above it are never trained on. "same" = cap. With
                      cap=None, train_cap=75 every day is scored and the model
                      is still trained the production way.
        keep_missing  features whose missing values are NOT filled (the model
                      must handle NaN); everything else gets the training fold's
                      median
        qc_through_year  screen each sensor on its readings up to and including
                      this year only (for time splits: the screening then uses
                      nothing from the test years)
        """
        features = list(features or C.FEATURES)
        check_features(features, allow_features)
        self.name, self.features, self.cap = name, features, cap
        self.train_cap = cap if train_cap == "same" else train_cap
        self.qc_through_year = qc_through_year
        self.keep_missing = set(keep_missing)
        df = df.reset_index(drop=True)
        df = df[np.isfinite(df["pm25"].to_numpy(float))].reset_index(drop=True)
        date = pd.to_datetime(df["date"]).dt.normalize()
        sid = pd.Categorical(df["sensor_id"])
        si_all = sid.codes.astype(np.int64)
        di_all, days = pd.factorize(date, sort=True)
        S, T = len(sid.categories), len(days)
        pm = df["pm25"].to_numpy(float)

        g = df.groupby(si_all)
        first = g[["latitude", "longitude", "in_tx"]].first()
        if qc_through_year is None:
            st = g["pm25"].agg(["std", "median", "count"])
        else:
            early = (date.dt.year <= qc_through_year).to_numpy()
            st = (df[early].groupby(si_all[early])["pm25"].agg(["std", "median", "count"])
                  .reindex(np.arange(S)))
            st["count"] = st["count"].fillna(0).astype(int)
        # a sensor with no rows in the screening window has count 0 and fails on that
        bad = (st["std"] < C.QC_MIN_STD) | (st["median"] > C.QC_MAX_MEDIAN) | (st["count"] < C.QC_MIN_DAYS)
        pool_ok = ~bad.to_numpy() if apply_qc else np.ones(S, bool)
        self.sensors = pd.DataFrame({
            "sensor_id": np.asarray(sid.categories), "latitude": first["latitude"].to_numpy(float),
            "longitude": first["longitude"].to_numpy(float), "in_tx": first["in_tx"].to_numpy(bool),
            "pool_ok": pool_ok, "n_days": st["count"].to_numpy(), "median": st["median"].to_numpy(),
            "std": st["std"].to_numpy()})
        self.S, self.T, self.days = S, T, pd.DatetimeIndex(days)
        self.pool_ok = pool_ok
        self.in_tx = self.sensors["in_tx"].to_numpy()
        self.target_ok = pool_ok & self.in_tx          # sensors that may be trained on and scored
        la, lo = self.sensors["latitude"].to_numpy(), self.sensors["longitude"].to_numpy()
        self.lat, self.lon = la, lo
        DK = haversine_km(la[:, None], lo[:, None], la[None, :], lo[None, :])
        np.fill_diagonal(DK, -1.0)                     # -1 = self, always excluded
        self.DK = DK
        self.xy = np.c_[la * 111.2, lo * 111.2 * np.cos(np.radians(31.0))]

        inpool = pool_ok[si_all]
        self.Y = np.zeros((T, S)); self.M = np.zeros((T, S))
        self.Y[di_all[inpool], si_all[inpool]] = pm[inpool]
        self.M[di_all[inpool], si_all[inpool]] = 1.0
        self.Y2 = self.Y ** 2

        keep = pm <= cap if cap is not None else np.ones(len(df), bool)
        self.si, self.di, self.y = si_all[keep], di_all[keep], pm[keep]
        self.trainable = (self.y <= self.train_cap) if self.train_cap is not None else np.ones(int(keep.sum()), bool)
        d = date[keep]
        self.date = d.to_numpy()
        self.year = d.dt.year.to_numpy()
        self.month = d.dt.month.to_numpy()
        self.n = int(keep.sum())
        X0 = np.full((self.n, len(features)), np.nan, np.float32)
        for j, f in enumerate(features):
            if f in FOLD_FEATURES:
                continue
            if f == "dist_to_coast" and f not in df.columns:
                X0[:, j] = dist_to_coast(la, lo)[self.si]
            elif f in df.columns:
                X0[:, j] = pd.to_numeric(df[f], errors="coerce").to_numpy(np.float32)[keep]
            else:
                raise KeyError("feature %r is not in the table" % f)
        self.X0 = X0
        self.iN = [features.index(c) for c in C.NEIGHBOR_FEATURES if c in features]
        self.has_neighbors = len(self.iN) == len(C.NEIGHBOR_FEATURES)
        self.iD = features.index("dist_to_nearest_sensor") if "dist_to_nearest_sensor" in features else None
        self.row_frame = None     # set by callers that need extra per-row columns

    # ── summaries ────────────────────────────────────────────────────────────
    def describe(self) -> dict:
        tgt = self.target_ok[self.si]
        nn = np.where(self.DK >= 0, self.DK, np.inf)[np.ix_(self.target_ok, self.pool_ok)].min(1)
        return {"name": self.name, "sensors_in_table": int(self.S),
                "sensors_passing_screen": int(self.pool_ok.sum()),
                "sensors_failing_screen": int((~self.pool_ok).sum()),
                "target_sensors_in_texas": int(self.target_ok.sum()),
                "neighbour_only_sensors_outside_texas": int((self.pool_ok & ~self.in_tx).sum()),
                "target_rows": int(tgt.sum()), "days": int(self.T),
                "first_day": str(self.days.min().date()), "last_day": str(self.days.max().date()),
                "median_km_to_nearest_other_sensor": float(np.median(nn)),
                "n_features": len(self.features)}


def load_v4(path: str = C.TABLE_V4, **kw) -> Dataset:
    df = pd.read_parquet(path)
    return Dataset(df, kw.pop("name", "v4"), **kw)


def load_production_frame() -> pd.DataFrame:
    """The frame pipeline/03_train_enhanced.load_data() returns, unmodified
    (the production table, screened and median-filled the production way)."""
    pipe = C.PIPE
    if pipe not in sys.path:
        sys.path.insert(0, pipe)
    spec = importlib.util.spec_from_file_location("t3", os.path.join(pipe, "03_train_enhanced.py"))
    t3 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(t3)
    cwd = os.getcwd()
    os.chdir(C.ROOT)
    try:
        df = t3.load_data()
    finally:
        os.chdir(cwd)
    if list(t3.FEATURES) != list(C.FEATURES):
        raise RuntimeError("config.FEATURES no longer matches the production trainer")
    return df


def load_production(**kw) -> Dataset:
    """The production table as the production loader builds it: already
    screened, already filled with whole-table medians. Used to reproduce the
    published numbers and the audit, not as the honest protocol."""
    return Dataset(load_production_frame(), kw.pop("name", "production_v2"), apply_qc=False, **kw)
