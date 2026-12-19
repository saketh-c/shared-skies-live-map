"""Reference distance-buffered CV. Run from the shared-skies-live-map repo root."""
import importlib.util, json, sys
import numpy as np, pandas as pd
from sklearn.cluster import KMeans
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import r2_score

sys.path.insert(0, "pipeline")
spec = importlib.util.spec_from_file_location("t3", "pipeline/03_train_enhanced.py")
t3 = importlib.util.module_from_spec(spec); spec.loader.exec_module(t3)
F = t3.FEATURES
D = t3.load_data()                                   # repo loader, unmodified
sid = pd.Categorical(D.sensor_id); si = sid.codes.astype(int); S = len(sid.categories)
di, days = pd.factorize(D.date, sort=True); T = len(days)
g = D.groupby(si)[["latitude", "longitude", "in_tx"]].first()
la, lo = np.radians(g.latitude.values), np.radians(g.longitude.values)
intx = g.in_tx.values.astype(bool)
a = np.sin((la[:, None]-la)/2)**2 + np.cos(la[:, None])*np.cos(la)*np.sin((lo[:, None]-lo)/2)**2
DK = 2*6371*np.arcsin(np.sqrt(a)); np.fill_diagonal(DK, -1)      # -1 = self, always excluded
Y = np.zeros((T, S)); M = np.zeros((T, S)); Y[di, si] = D.pm25.values; M[di, si] = 1
keep = (D.pm25 <= t3.PM25_TRAIN_CAP).values          # >75 stays in the neighbour pool, not a target
D = D[keep].reset_index(drop=True); si, di = si[keep], di[keep]
y = D.pm25.values; yr = D.date.dt.year.values; X0 = D[F].values.astype(np.float32)
NB = ["nbr_pm25_25km", "nbr_count_25km", "nbr_pm25_50km", "nbr_count_50km",
      "nbr_std_50km", "nbr_pm25_100km", "nbr_count_100km"]
iN = [F.index(c) for c in NB]; iD = F.index("dist_to_nearest_sensor")

def feats(rows, pool, b):
    """Features for rows, using only pool sensors that are more than b km away."""
    ok = (DK > b if b > 0 else DK >= 0) & pool[None, :]
    r, s = di[rows], si[rows]; mu, ct = {}, {}
    with np.errstate(all="ignore"):
        for R in (25, 50, 100):
            W = (ok & (DK <= R)).astype(float)
            ct[R] = (M @ W.T)[r, s]; mu[R] = (Y @ W.T)[r, s] / ct[R]
            if R == 50:
                sd = np.sqrt(np.maximum((Y**2 @ W.T)[r, s]/ct[R] - mu[R]**2, 0))
        W = ok.astype(float); c = (M @ W.T)[r, s]; day = (Y @ W.T)[r, s] / c
    day = np.where(c > 0, day, Y[:, pool].sum()/M[:, pool].sum())
    m50 = np.where(ct[50] > 0, mu[50], day)
    m25 = np.where(ct[25] > 0, mu[25], m50); m100 = np.where(ct[100] > 0, mu[100], m50)
    dn = np.where(ok, DK, np.inf).min(1)[s]; dn[~np.isfinite(dn)] = 999
    X = X0[rows].copy()
    X[:, iN] = np.c_[m25, ct[25], m50, ct[50], np.where(ct[50] > 1, sd, 0), m100, ct[100]]
    X[:, iD] = dn
    return X, m50, day                               # m50 and day are the two baselines

def rf():
    return RandomForestRegressor(n_estimators=80, max_features="sqrt", max_depth=12,
                                 min_samples_leaf=12, n_jobs=-1, random_state=42)

def run(name, fold, b, tr_max=None, te_min=None, train_buffer=None):
    ALL = np.ones(S, bool); p = np.full(len(D), np.nan); nb, dm = p.copy(), p.copy()
    tb = b if train_buffer is None else train_buffer
    for k in range(fold.max()+1):
        te_s = fold == k
        near = te_s | ((DK[:, te_s] <= tb).any(1) if tb > 0 else te_s)
        tr, te = (intx & ~near)[si], te_s[si]
        if tr_max: tr = tr & (yr <= tr_max)
        if te_min: te = te & (yr >= te_min)
        tr, te = np.where(tr)[0], np.where(te)[0]
        if not len(tr) or not len(te): continue
        Xtr, _, _ = feats(tr, ALL & ~te_s, b)        # held-out sensors leave the training pool
        Xte, nb[te], dm[te] = feats(te, ALL, b)
        p[te] = rf().fit(Xtr, y[tr]).predict(Xte)
    v = np.isfinite(p)
    print(f"{name:34s} n={v.sum():6d} R2={r2_score(y[v],p[v]):.3f} RMSE={np.sqrt(np.mean((y[v]-p[v])**2)):.2f} "
          f"| neighbour-mean R2={r2_score(y[v],nb[v]):.3f} | statewide-day-mean R2={r2_score(y[v],dm[v]):.3f}", flush=True)

TX = np.where(intx)[0]
site = np.full(S, -1); site[np.random.RandomState(0).permutation(TX)] = np.arange(len(TX)) % 10
xy = np.c_[np.degrees(la)*111.2, np.degrees(lo)*111.2*np.cos(np.radians(31))]
block = np.full(S, -1); block[TX] = KMeans(10, n_init=10, random_state=0).fit_predict(xy[TX])
dfw_km = 2*6371*np.arcsin(np.sqrt(np.sin((la-np.radians(32.80))/2)**2 +
         np.cos(la)*np.cos(np.radians(32.80))*np.sin((lo-np.radians(-97.0))/2)**2))
dfw = np.where(intx & (dfw_km <= 90), 0, -1)

if __name__ == "__main__":
    want = sys.argv[1:]
    jobs = {"loso": lambda: run("LOSO-like, no buffer", site, 0),
            "b100": lambda: run("buffer 100 km", block, 100),
            "dfw": lambda: run("DFW held out, live neighbours", dfw, 0, train_buffer=100),
            "b25": lambda: run("buffer 25 km", block, 25), "b50": lambda: run("buffer 50 km", block, 50),
            "y50": lambda: run("buffer 50 km + new year", block, 50, 2024, 2025),
            "y100": lambda: run("buffer 100 km + new year", block, 100, 2024, 2025)}
    for j in (want or jobs): jobs[j]()
