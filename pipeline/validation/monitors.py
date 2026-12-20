"""EPA reference monitors as an independent test of the map.

Monitors never enter training. A model is trained on PurpleAir sensors only and
then asked for a value at each monitor's coordinates, from what the live server
would have there:

    neighbours   the PurpleAir sensors that reported that day, minus every
                 sensor within the buffer of the monitor
    weather      copied from the nearest sensor with a row that day (the
                 calibration backtest does the same)
    smoke        NOAA HMS tier at the monitor's own coordinates
    aerosol      the CAMS cell the monitor falls in
    calendar     from the UTC day

A PurpleAir reads higher than a reference monitor, so two scores are kept apart
here and a third comes from the calibration backtest:

    raw          the value against the monitor, unchanged
    rescaled     after ONE straight line (monitor = a + b x value) fitted on
                 monitor-days through TRAIN_LAST_YEAR and applied to later
                 days. It changes the scale and nothing else: no same-day
                 monitor information is used.
    calibrated   the map's own daily calibration to the monitors, scored by
                 pipeline/calibration_backtest (see monitor_backtest.py)

Every reference method gets the same treatment, so "does the model add
anything over interpolating the sensors" is answered on the monitors' scale.
The monitors-only reference interpolates the OTHER monitors and needs no rescale.

Scores are for Texas monitors after TRAIN_LAST_YEAR; the model is trained on
PurpleAir rows through TRAIN_LAST_YEAR by default, so place and time are both new.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

import numpy as np
import pandas as pd

from . import baselines, config as C, metrics, models
from .data import dist_to_coast, haversine_km
from .features import apply_fill, assemble, block_at, fit_fill, usable_at

DATA = os.path.join(C.PIPE, "validation", "data")
TRUTH = os.path.join(DATA, "monitor_truth.parquet")
HMS_MON = os.path.join(C.PIPE, "hms_smoke_by_monitors.parquet")
AQ = os.path.join(C.PIPE, "airquality_by_cell_v4.parquet")
WEATHER = ["humidity", "temperature", "pressure", "wind_speed", "precipitation"]
GRID_DEG = 0.5
MON_BUFFERS = (0, 25, 50)
REFERENCES = ["day_mean", "nearest", "nbr50", "idw", "kriging", "epa_idw"]


def calendar(dates: pd.DatetimeIndex) -> dict:
    """The production calendar columns (pipeline/03_train_enhanced.py)."""
    month, dow, doy = dates.month.to_numpy(), dates.dayofweek.to_numpy(), dates.dayofyear.to_numpy()
    return {"month": month, "dow": dow, "day_of_year": doy,
            "month_sin": np.sin(2 * np.pi * month / 12), "month_cos": np.cos(2 * np.pi * month / 12),
            "dow_sin": np.sin(2 * np.pi * dow / 7), "dow_cos": np.cos(2 * np.pi * dow / 7),
            "doy_sin": np.sin(2 * np.pi * doy / 365), "doy_cos": np.cos(2 * np.pi * doy / 365)}


class Monitors:
    """Monitor-days aligned to a Dataset's days and sensors."""

    def __init__(self, ds, frame, truth=None, pool="all", hms=None, aq=None, site_features=None):
        """frame   the table the Dataset was built from (sensor_id, date, pm25, weather)
        pool    "all": every sensor that reported, as the live server pools them
                (no historical screening); "screened": the Dataset's own pool
        site_features  optional frame indexed by site_id with extra static inputs
        """
        t = (pd.read_parquet(TRUTH) if truth is None else truth).copy()
        t["date"] = pd.to_datetime(t["date"]).dt.normalize()
        t = t[t["date"].isin(ds.days) & np.isfinite(t["truth"])]
        t = t.sort_values(["site_id", "date"]).reset_index(drop=True)
        sites = t.drop_duplicates("site_id").reset_index(drop=True)
        code = {s: i for i, s in enumerate(sites["site_id"])}
        self.sites = sites[[c for c in ("site_id", "lat", "lon", "state", "name", "city", "county")
                            if c in sites.columns]].copy()
        self.Q, self.n = len(sites), len(t)
        self.q = t["site_id"].map(code).to_numpy()
        self.r = ds.days.get_indexer(t["date"])
        self.y = t["truth"].to_numpy(float)
        self.date = pd.DatetimeIndex(t["date"])
        self.year = self.date.year.to_numpy()
        self.site_id = t["site_id"].to_numpy()
        self.lat, self.lon = sites["lat"].to_numpy(float), sites["lon"].to_numpy(float)
        self.tx = (sites["state"].eq("Texas").to_numpy() if "state" in sites.columns
                   else np.ones(self.Q, bool))
        self.D = haversine_km(self.lat[:, None], self.lon[:, None], ds.lat[None, :], ds.lon[None, :])
        Dmm = haversine_km(self.lat[:, None], self.lon[:, None], self.lat[None, :], self.lon[None, :])
        np.fill_diagonal(Dmm, -1.0)
        self.Dmm = Dmm
        self.V = np.zeros((ds.T, self.Q))
        self.H = np.zeros((ds.T, self.Q))
        self.V[self.r, self.q] = self.y
        self.H[self.r, self.q] = 1.0

        f = frame[np.isfinite(frame["pm25"].to_numpy(float))]
        si = pd.Categorical(f["sensor_id"], categories=ds.sensors["sensor_id"]).codes.astype(np.int64)
        di = ds.days.get_indexer(pd.to_datetime(f["date"]).dt.normalize())
        ok = (si >= 0) & (di >= 0)
        f, si, di = f[ok], si[ok], di[ok]
        if pool == "all":
            Y = np.zeros((ds.T, ds.S))
            M = np.zeros((ds.T, ds.S))
            Y[di, si] = f["pm25"].to_numpy(float)
            M[di, si] = 1.0
            self.pv = SimpleNamespace(Y=Y, M=M, Y2=Y ** 2, DK=ds.DK)
            self.pool = np.ones(ds.S, bool)
        elif pool == "screened":
            self.pv, self.pool = ds, ds.pool_ok
        else:
            raise ValueError(pool)
        self.pool_name = pool
        self.n_pool = self.pv.M.sum(1)[self.r]

        # weather: the nearest sensor with a row that day
        has = np.zeros((ds.T, ds.S), bool)
        has[di, si] = True
        W = {}
        for c in WEATHER:
            a = np.full((ds.T, ds.S), np.nan)
            a[di, si] = pd.to_numeric(f[c], errors="coerce").to_numpy(float)
            W[c] = a
        self.cols = {c: np.full(self.n, np.nan) for c in WEATHER}
        self.weather_km = np.full(self.n, np.nan)
        self.weather_sensor = np.full(self.n, -1)
        for q in range(self.Q):
            m = np.where(self.q == q)[0]
            order = np.argsort(self.D[q])
            hq = has[np.ix_(self.r[m], order)]
            good = hq.any(1)
            j = order[hq.argmax(1)]
            for c in WEATHER:
                self.cols[c][m] = np.where(good, W[c][self.r[m], j], np.nan)
            self.weather_km[m] = np.where(good, self.D[q, j], np.nan)
            self.weather_sensor[m] = np.where(good, j, -1)
        self.cols["temp_x_humidity"] = self.cols["temperature"] * self.cols["humidity"] / 100.0
        self.cols["wind_x_temp"] = self.cols["wind_speed"] * self.cols["temperature"] / 100.0
        self.cols.update(calendar(self.date))
        self.cols["latitude"], self.cols["longitude"] = self.lat[self.q], self.lon[self.q]
        self.cols["dist_to_coast"] = dist_to_coast(self.lat, self.lon)[self.q]

        key = pd.DataFrame({"site_id": self.site_id, "date": self.date})
        hms = pd.read_parquet(HMS_MON) if hms is None and os.path.exists(HMS_MON) else hms
        if hms is not None:
            h = hms.rename(columns={"point_id": "site_id"}).copy()
            h["date"] = pd.to_datetime(h["date"]).dt.normalize()
            h["site_id"] = h["site_id"].astype(str)
            self.cols["hms_smoke"] = key.assign(site_id=key["site_id"].astype(str)).merge(
                h, on=["site_id", "date"], how="left")["hms_smoke"].fillna(0).to_numpy(float)
        aq = pd.read_parquet(AQ) if aq is None and os.path.exists(AQ) else aq
        if aq is not None:
            a = aq.copy()
            a["date"] = pd.to_datetime(a["date"]).dt.normalize()
            cell = pd.DataFrame({"cell_lat": (pd.Series(self.lat[self.q]) / GRID_DEG).round() * GRID_DEG,
                                 "cell_lon": (pd.Series(self.lon[self.q]) / GRID_DEG).round() * GRID_DEG,
                                 "date": self.date})
            got = cell.merge(a, on=["cell_lat", "cell_lon", "date"], how="left")
            self.cols["aod"], self.cols["cams_pm25"] = got["aod"].to_numpy(float), got["cams_pm25"].to_numpy(float)
        if site_features is not None:
            sf = site_features.reindex(sites["site_id"])
            for c in sf.columns:
                self.cols[c] = pd.to_numeric(sf[c], errors="coerce").to_numpy(float)[self.q]

        # the same-day mean of the OTHER Texas monitors: the "what kind of day" baseline
        Vt, Ht = self.V[:, self.tx], self.H[:, self.tx]
        tot, cnt = Vt.sum(1)[self.r], Ht.sum(1)[self.r]
        own = self.tx[self.q].astype(float)
        with np.errstate(all="ignore"):
            self.day = (tot - own * self.y) / (cnt - own)
        self.day[~np.isfinite(self.day)] = np.nan

    # ── inputs and reference methods ─────────────────────────────────────────
    def inputs(self, ds, b, grand):
        """Model input matrix (ds.features order) for every monitor-day."""
        ok = usable_at(self.D, self.pool, b)
        nb = block_at(self.pv, self.D, ok, self.r, self.q, self.pool, grand, with_idw="idw_pm25" in ds.features)
        X = np.full((self.n, len(ds.features)), np.nan, np.float32)
        for j, f in enumerate(ds.features):
            if f in nb and f not in ("grand", "day_mean"):
                X[:, j] = nb[f]
            elif f in self.cols:
                X[:, j] = self.cols[f]
            else:
                raise KeyError("no value for feature %r at the monitor sites" % f)
        return X, nb

    def loo_idw(self, b, power=2.0):
        """Monitors only: inverse-distance average of the other monitors more
        than b km away (b = 0: every other monitor)."""
        ok = (self.Dmm > b) if b > 0 else (self.Dmm >= 0)
        d = np.maximum(self.Dmm, baselines.IDW_MIN_KM)
        Wt = np.where(ok & (self.Dmm <= baselines.IDW_MAX_KM), d ** -power, 0.0)
        with np.errstate(all="ignore"):
            den = (self.H @ Wt.T)[self.r, self.q]
            est = (self.V @ Wt.T)[self.r, self.q] / den
        return np.where(den > 0, est, np.nan)

    def references(self, ds, b, nb, with_kriging=True, train_through=None):
        """train_through: the kriging variogram is fitted on days up to and
        including that year only (None: all days), like everything else that is
        fitted for the monitor test."""
        ok = usable_at(self.D, self.pool, b)
        day = nb["day_mean"]
        out = {"day_mean": day, "nbr50": nb["nbr_pm25_50km"]}
        e, good = baselines.nearest_at(self.pv, self.D, ok, self.r, self.q)
        out["nearest"] = np.where(good, e, day)
        e, good = baselines.idw_at(self.pv, self.D, ok, self.r, self.q)
        out["idw"] = np.where(good, e, day)
        if with_kriging:
            days = None if train_through is None else np.where(ds.days.year <= train_through)[0]
            params = baselines.fit_variogram(ds, ds.target_ok, days)
            e, good = baselines.kriging_at(self.pv, self.D, ok, self.r, self.q, params)
            out["kriging"] = np.where(good, e, day)
            out["_variogram"] = params
        out["epa_idw"] = self.loo_idw(b)
        return out


def train_rows(ds, train_through=C.TRAIN_LAST_YEAR):
    keep = ds.target_ok[ds.si] & ds.trainable
    if train_through is not None:
        keep = keep & (ds.year <= train_through)
    return np.where(keep)[0]


def predict(ds, mon, model_name, b, train_through=C.TRAIN_LAST_YEAR):
    """Train on PurpleAir rows built with buffer b, predict at every monitor-day."""
    tr = train_rows(ds, train_through)
    Xtr, nb_tr = assemble(ds, tr, ds.pool_ok, b)
    med = fit_fill(ds, Xtr)
    mdl = models.make(model_name, ds.features).fit(apply_fill(Xtr, med), ds.y[tr], ds.si[tr], days=ds.di[tr])
    Xm, nb = mon.inputs(ds, b, nb_tr["grand"])
    return np.maximum(0.0, mdl.predict(apply_fill(Xm, med))), nb, getattr(mdl, "info", {})


def site_stats(mon, est, test_from=C.TRAIN_LAST_YEAR + 1, rescale=True, rows=None):
    """Per-site sums for the raw value and for the rescaled value, on Texas
    monitor-days from test_from on (optionally only `rows`). Returns (sums, line)."""
    tx = mon.tx[mon.q]
    ok = np.isfinite(est) & tx
    te = ok & (mon.year >= test_from)
    if rows is not None:
        te = te & rows
    if not te.any():
        return {}, None
    day = np.where(np.isfinite(mon.day), mon.day, np.nanmean(mon.y[te]))
    sums = {"raw": metrics.site_sums(mon.y[te], est[te], mon.q[te], day[te], mon.Q)}
    line = None
    fit = ok & (mon.year < test_from)
    if rescale and fit.sum() > 100:
        A = np.c_[np.ones(fit.sum()), est[fit]]
        coef, *_ = np.linalg.lstsq(A, mon.y[fit], rcond=None)
        adj = np.maximum(0.0, coef[0] + coef[1] * est)
        sums["rescaled"] = metrics.site_sums(mon.y[te], adj[te], mon.q[te], day[te], mon.Q)
        line = {"intercept": float(coef[0]), "slope": float(coef[1]), "fitted_on_monitor_days": int(fit.sum())}
    return sums, line


def score(mon, est, n_boot=C.N_BOOT, seed=0, test_from=C.TRAIN_LAST_YEAR + 1, rescale=True):
    """Raw and rescaled scores at Texas monitors from test_from on."""
    sums, line = site_stats(mon, est, test_from, rescale)
    out = {k: metrics.summarize(v, n_boot, seed) for k, v in sums.items()}
    if line:
        out["line"] = line
    return out, sums


def run(ds, frame, model_names, buffers=MON_BUFFERS, train_through=C.TRAIN_LAST_YEAR, with_kriging=True,
        n_boot=C.N_BOOT, seed=0, reference=None, pool="all", verbose=True, mon=None, keep_predictions=None):
    """The EPA-monitor block of a results file."""
    mon = mon or Monitors(ds, frame, pool=pool)
    res = {"protocol": "epa_monitors", "dataset": ds.name, "pool": mon.pool_name,
           "monitor_sites": int(mon.Q), "texas_sites": int(mon.tx.sum()),
           "monitor_days": int(mon.n), "train_through": train_through,
           "scored": "Texas monitors, %d on" % (C.TRAIN_LAST_YEAR + 1),
           "median_km_to_nearest_sensor_texas_sites": float(np.median(np.where(
               mon.D >= 0, mon.D, np.inf)[mon.tx].min(1))),
           "buffers": {}}
    ref = reference or (model_names[0] if model_names else None)
    for b in buffers:
        est, info = {}, {}
        nb = None
        for m in model_names:
            est[m], nb, info[m] = predict(ds, mon, m, b, train_through)
        if nb is None:
            tr = train_rows(ds, train_through)
            _, nb_tr = assemble(ds, tr, ds.pool_ok, b)
            _, nb = mon.inputs(ds, b, nb_tr["grand"])
        refs = mon.references(ds, b, nb, with_kriging, train_through)
        variogram = refs.pop("_variogram", None)
        for k, v in refs.items():
            est["baseline:" + k] = v
        block = {"methods": {}, "paired_vs": ref, "paired": {}}
        if variogram is not None:
            block["kriging_variogram"] = dict(zip(("nugget", "partial_sill", "range_km"), map(float, variogram)))
        # one table on identical rows: the monitor-days every method can score
        common = np.ones(mon.n, bool)
        for e in est.values():
            common &= np.isfinite(e)
        block["methods_on_common_rows"] = {}
        for name, e in est.items():
            sm, _ = site_stats(mon, e, rescale=name != "baseline:epa_idw", rows=common)
            if sm:
                block["methods_on_common_rows"][name] = {k: metrics.summarize(v, n_boot, seed) for k, v in sm.items()}
        sums = {}
        for name, e in est.items():
            sc, sm = score(mon, e, n_boot, seed, rescale=name != "baseline:epa_idw")
            if not sc:
                continue
            block["methods"][name] = sc
            sums[name] = sm
            if info.get(name):
                block["methods"][name]["fit_info"] = info[name]
        if ref in est:
            for name, e in est.items():
                if name == ref:
                    continue
                both = np.isfinite(e) & np.isfinite(est[ref])
                sa, _ = site_stats(mon, e, rescale=name != "baseline:epa_idw", rows=both)
                sb, _ = site_stats(mon, est[ref], rows=both)
                if not sa or not sb:
                    continue
                # a method that needs no rescale is compared as it is against both forms of the model
                block["paired"][name] = {kind: metrics.paired(sa.get(kind, sa["raw"]), sb[kind], n_boot, seed)
                                         for kind in sb}
        res["buffers"][str(b)] = block
        if keep_predictions is not None:
            keep_predictions[b] = est
        if verbose:
            print("\nEPA monitors, sensors within %d km removed (%s)" % (b, ds.name))
            print("  %-22s %7s %8s %8s %8s %8s %8s | rescaled %8s %8s %8s" % (
                "method", "rows", "r2", "rmse", "mae", "bias", "rank_r", "r2", "mae", "rank_r"))
            for title, tab in (("each method on the rows it can score", block["methods"]),
                               ("every method on the same rows", block["methods_on_common_rows"])):
                print("  -- %s" % title)
                for name, sc in tab.items():
                    a, r = sc["raw"], sc.get("rescaled", {})
                    print("  %-22s %7d %8.3f %8.3f %8.3f %8.3f %8.3f |          %8s %8s %8s" % (
                        name, a["n_rows"], a["r2"], a["rmse"], a["mae"], a["bias"], a["site_rank_r"],
                        *("%.3f" % r[k] if r else "-" for k in ("r2", "mae", "site_rank_r"))))
    return res
