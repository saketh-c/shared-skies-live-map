"""Candidate models. Every one takes fit(X, y, groups) and predict(X); groups
are the sensor of each training row, so anything a model tunes for itself
(early stopping, blend weights) is tuned on held-out SENSORS inside the
training fold, never on row order and never on the test fold.

Hyperparameters are the production ones (pipeline/03_train_enhanced.py
train_ensemble) unless the name says otherwise.

    rf80, rf300          random forest, 80 or 300 trees (300 is production)
    lgbm                 LightGBM, Huber loss, early stopping on held-out sensors, then refit
    lgbm_l2              the same with squared-error loss
    lgbm_rowstop         LightGBM as production coded it: stops on the last 10% of ROWS (defect D6)
    xgb, cat             XGBoost (pseudo-Huber) and CatBoost, early stopping on held-out sensors
    blend4               rf300 + lgbm + xgb + cat, convex weights fitted on inner
                         held-out-sensor predictions inside the training fold
    <booster>_datestop   stopped on the LATEST 10% of training rows by date (at most
                         50,000) and not refitted: how models/ensemble.joblib was trained
                         (03_train_enhanced.py at 604ae25 sorted the rows by date first)
    blend4_rowstop       blend4 with the boosters stopped on the last 10% of rows in TABLE
                         order (not what production did; see <booster>_datestop)
    blend4_deployed      the deployed recipe: rf300 + the three _datestop boosters,
                         convex weights (defect D6 included on purpose)
    <name>+resid         any model fitted to (PM2.5 - 50 km neighbour mean) instead of PM2.5
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import minimize
from sklearn.ensemble import RandomForestRegressor
from sklearn.model_selection import GroupKFold, GroupShuffleSplit

SEED = 42


class RF:
    def __init__(self, n_estimators=80, n_jobs=-1):
        self.m = RandomForestRegressor(n_estimators=n_estimators, max_features="sqrt", max_depth=12,
                                       min_samples_leaf=12, n_jobs=n_jobs, random_state=SEED)
        self.info = {"n_estimators": n_estimators}

    def fit(self, X, y, groups=None, days=None):
        self.m.fit(X, y)
        return self

    def predict(self, X):
        return self.m.predict(X)


def _holdout_sensors(groups, frac=0.1):
    """Training rows split by SENSOR: (fit rows, early-stopping rows)."""
    gss = GroupShuffleSplit(n_splits=1, test_size=frac, random_state=SEED)
    a, b = next(gss.split(np.zeros(len(groups)), groups=groups))
    return a, b


class Booster:
    """LightGBM / XGBoost / CatBoost with production settings.

    stop = "groups": early stopping on 10% of the training SENSORS, then (refit)
                     a fresh fit on every training row with that many trees.
    stop = "rows":   the last 10% of rows in the order given (at most 50,000)
                     are the stopping set and the model is not refitted.
    stop = "date":   as "rows" after a stable sort by day: the latest 10% of
                     days' rows. This is what the deployed trainer did (it sorted
                     by date before training). Needs fit(..., days=).
    """

    def __init__(self, kind="lgbm", loss=None, stop="groups", refit=True, n_jobs=-1, max_rounds=2000):
        self.kind, self.loss, self.stop, self.refit, self.n_jobs = kind, loss, stop, refit, n_jobs
        self.max_rounds = max_rounds
        self.info = {}

    def _new(self, n_estimators, early):
        if self.kind == "lgbm":
            import lightgbm as lgb
            return lgb.LGBMRegressor(objective=self.loss or "huber", n_estimators=n_estimators,
                                     learning_rate=0.02, num_leaves=48, max_depth=6, min_child_samples=120,
                                     subsample=0.7, colsample_bytree=0.7, reg_alpha=0.5, reg_lambda=3.0,
                                     n_jobs=self.n_jobs, random_state=SEED, verbose=-1)
        if self.kind == "xgb":
            import xgboost as xgb
            return xgb.XGBRegressor(objective=self.loss or "reg:pseudohubererror", n_estimators=n_estimators,
                                    learning_rate=0.02, max_depth=5, min_child_weight=30, gamma=0.1,
                                    subsample=0.7, colsample_bytree=0.7, reg_alpha=0.5, reg_lambda=3.0,
                                    tree_method="hist", n_jobs=self.n_jobs, random_state=SEED, verbosity=0,
                                    early_stopping_rounds=50 if early else None)
        if self.kind == "cat":
            from catboost import CatBoostRegressor
            kw = dict(iterations=n_estimators, depth=6, learning_rate=0.02, l2_leaf_reg=9.0,
                      bootstrap_type="Bernoulli", subsample=0.7, random_seed=SEED,
                      allow_writing_files=False, verbose=False, thread_count=self.n_jobs)
            if self.loss:
                kw["loss_function"] = self.loss
            if early:
                kw["early_stopping_rounds"] = 50
            return CatBoostRegressor(**kw)
        raise KeyError(self.kind)

    def _fit_early(self, Xa, ya, Xb, yb):
        m = self._new(self.max_rounds, True)
        if self.kind == "lgbm":
            import lightgbm as lgb
            m.fit(Xa, ya, eval_set=[(Xb, yb)], callbacks=[lgb.early_stopping(50, verbose=False)])
            best = int(m.best_iteration_ or self.max_rounds)
        elif self.kind == "xgb":
            m.fit(Xa, ya, eval_set=[(Xb, yb)], verbose=False)
            best = int(m.best_iteration) + 1
        else:
            m.fit(Xa, ya, eval_set=(Xb, yb), verbose=False)
            best = int(m.get_best_iteration() or self.max_rounds - 1) + 1
        return m, best

    def fit(self, X, y, groups=None, days=None):
        n = len(X)
        if self.stop == "date":
            if days is None:
                raise ValueError("stop='date' needs the day of every training row")
            o = np.argsort(np.asarray(days), kind="stable")
            X, y = X[o], y[o]
        if self.stop in ("rows", "date"):
            cut = max(int(n * 0.9), n - 50000)
            self.m, best = self._fit_early(X[:cut], y[:cut], X[cut:], y[cut:])
            self.info = {"trees": best, "stop": "last rows" if self.stop == "rows" else "latest days",
                         "hit_cap": best >= self.max_rounds}
            return self
        a, b = _holdout_sensors(groups)
        m, best = self._fit_early(X[a], y[a], X[b], y[b])
        self.info = {"trees": best, "stop": "held-out sensors", "hit_cap": best >= self.max_rounds}
        if self.refit:
            m = self._new(best, False)
            m.fit(X, y)
        self.m = m
        return self

    def predict(self, X):
        return self.m.predict(X)


def simplex_weights(P, y):
    """Convex weights (>= 0, sum 1) that minimise squared error, as production's
    optimize_ensemble_weights does."""
    k = P.shape[1]
    res = minimize(lambda w: float(np.mean((P @ w - y) ** 2)), x0=np.full(k, 1.0 / k), method="SLSQP",
                   bounds=[(0.0, 1.0)] * k,
                   constraints={"type": "eq", "fun": lambda w: float(np.sum(w) - 1.0)},
                   options={"maxiter": 1000, "ftol": 1e-12})
    w = np.clip(res.x, 0.0, None)
    return w / w.sum() if w.sum() > 0 else np.full(k, 1.0 / k)


class Blend:
    """Weighted average of several models. The weights come from predictions
    on inner held-out sensors of the TRAINING fold (inner_k grouped folds), so
    no test-fold information reaches them."""

    def __init__(self, parts, inner_k=3):
        self.parts, self.inner_k = parts, inner_k
        self.info = {}

    def fit(self, X, y, groups=None, days=None):
        names = list(self.parts)
        P = np.full((len(y), len(names)), np.nan)
        k = min(self.inner_k, len(np.unique(groups)))
        for tr, te in GroupKFold(n_splits=k).split(X, y, groups):
            for j, nm in enumerate(names):
                P[te, j] = make(self.parts[nm]).fit(X[tr], y[tr], groups[tr],
                                                    days=None if days is None else days[tr]).predict(X[te])
        self.w = simplex_weights(P, y)
        self.models = [make(self.parts[nm]).fit(X, y, groups, days=days) for nm in names]
        self.info = {"weights": {nm: float(w) for nm, w in zip(names, self.w)},
                     "trees": {nm: m.info.get("trees") for nm, m in zip(names, self.models)}}
        return self

    def predict(self, X):
        return sum(w * m.predict(X) for w, m in zip(self.w, self.models))


class Residual:
    """Fit the difference from a reference column of X (the 50 km neighbour
    mean) and add the reference back at prediction time."""

    def __init__(self, base, col):
        self.base, self.col = base, col
        self.info = {}

    def fit(self, X, y, groups=None, days=None):
        self.base.fit(X, y - X[:, self.col], groups, days=days)
        self.info = dict(getattr(self.base, "info", {}), target="pm25 minus 50 km neighbour mean")
        return self

    def predict(self, X):
        return X[:, self.col] + self.base.predict(X)


SPECS = {
    "rf80": lambda: RF(80),
    "rf300": lambda: RF(300),
    "lgbm": lambda: Booster("lgbm"),
    "lgbm_l2": lambda: Booster("lgbm", loss="regression"),
    "lgbm_rowstop": lambda: Booster("lgbm", stop="rows"),
    "lgbm_l2_rowstop": lambda: Booster("lgbm", loss="regression", stop="rows"),
    "xgb": lambda: Booster("xgb"),
    "xgb_l2": lambda: Booster("xgb", loss="reg:squarederror"),
    "xgb_rowstop": lambda: Booster("xgb", stop="rows"),
    "cat": lambda: Booster("cat"),
    "cat_rowstop": lambda: Booster("cat", stop="rows"),
    "blend4": lambda: Blend({"rf": "rf300", "lgbm": "lgbm", "xgb": "xgb", "cat": "cat"}),
    "blend4_l2": lambda: Blend({"rf": "rf300", "lgbm": "lgbm_l2", "xgb": "xgb_l2", "cat": "cat"}),
    "blend4_rowstop": lambda: Blend({"rf": "rf300", "lgbm": "lgbm_rowstop", "xgb": "xgb_rowstop",
                                     "cat": "cat_rowstop"}),
    "lgbm_datestop": lambda: Booster("lgbm", stop="date"),
    "xgb_datestop": lambda: Booster("xgb", stop="date"),
    "cat_datestop": lambda: Booster("cat", stop="date"),
    "blend4_deployed": lambda: Blend({"rf": "rf300", "lgbm": "lgbm_datestop", "xgb": "xgb_datestop",
                                      "cat": "cat_datestop"}),
}


def describe(name, features=None) -> str:
    """The settings of a model as text. It is part of the key of the
    prediction cache, so a cached prediction is never reused after a setting
    changed."""
    import json

    def d(m):
        if isinstance(m, RF):
            return {"rf": {k: v for k, v in sorted(m.m.get_params().items()) if k != "n_jobs"}}
        if isinstance(m, Booster):
            params = m._new(m.max_rounds, True).get_params()
            params = {k: params[k] for k in sorted(params)
                      if k not in ("n_jobs", "thread_count", "nthread") and params[k] is not None}
            return {"booster": m.kind, "loss": m.loss, "stop": m.stop, "refit": m.refit,
                    "max_rounds": m.max_rounds, "holdout_frac": 0.1, "params": params}
        if isinstance(m, Blend):
            return {"blend": {nm: d(make(spec)) for nm, spec in m.parts.items()}, "inner_k": m.inner_k}
        if isinstance(m, Residual):
            return {"residual_on_column": m.col, "base": d(m.base)}
        raise TypeError(type(m))
    return json.dumps(d(make(name, features)), sort_keys=True, default=str)


def make(name, features=None):
    if name.endswith("+resid"):
        if features is None or "nbr_pm25_50km" not in features:
            raise ValueError("+resid needs nbr_pm25_50km among the features")
        return Residual(make(name[:-6]), features.index("nbr_pm25_50km"))
    return SPECS[name]()
