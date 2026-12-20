"""Read gridded model output (CMAQ or anything CF-like) and turn it into the
same thing the rest of this repo works with: one PM2.5 value per place per
UTC day.

    from pipeline.cmaq_adapter import GridSeries
    g = GridSeries.open(["ACONC_20250601.nc", "ACONC_20250602.nc"], var="PM25_TOT")
    print(g.report())                              # projection, units, missing hours
    pts = g.sample_points(lat, lon, ids=site_ids)  # one row per point and day
    tr = g.sample_tracts("backend/static/texas_all_tracts.geojson")

    python pipeline/cmaq_adapter.py FILE.nc [FILE2.nc ...] --var PM25_TOT --report

Nothing here has been run on real CMAQ output yet: this repo has none. The
tests (tests/test_cmaq_adapter.py) use small synthetic grids only.

What it understands
    Projection  1. IOAPI global attributes, the native CMAQ format (GDTYP,
                   P_ALP, P_BET, P_GAM, XCENT, YCENT, XORIG, YORIG, XCELL,
                   YCELL): lat-lon, Lambert conformal, UTM, polar stereographic,
                   equatorial Mercator and Albers. The Earth is the IOAPI/WRF
                   sphere of radius 6,370,000 m unless the file says otherwise.
                2. CF metadata: a grid_mapping variable (read with pyproj, so
                   any CF projection or a crs_wkt) with 1-D x/y coordinates.
                3. 1-D latitude/longitude coordinates (a regular lat-lon grid).
                4. 2-D latitude/longitude arrays (WRF style): sampled by the
                   nearest cell centre.
                A crs= argument overrides the metadata.
    Grid size   any; 1 km and 200 m grids are read one day at a time, so a
                1,000 x 1,000 grid needs about 100 MB per day, not per file.
    Time        IOAPI TFLAG (UTC), or a CF time coordinate (taken as UTC).
                time_label says what a time stamp means for an hourly value:
                "start" (the hour beginning then: CMAQ ACONC, EPA AQS) or
                "end" (the hour ending then). Files that are already daily are
                passed through.
    Days        day="utc" (default, the convention of the live map, the
                training table and the calibration backtest) or day="local"
                with a fixed utc_offset_hours (default -6, Central STANDARD
                time, which is how EPA defines a monitor's day; no daylight
                saving).
    Missing     a day needs at least min_hours valid hours at a cell (default
                18, the rule the EPA truth uses), otherwise it is missing
                there. report() lists hours present per day.
    Units       ug/m3 in any common spelling passes through; kg/m3, g/m3 and
                mg/m3 are converted; anything else is reported as unrecognised
                and left alone.
    Layers      the first (surface) layer unless layer= says otherwise.

Requires netCDF4 and pyproj (pipeline/requirements-research.txt), neither of
which the live server needs.
"""
from __future__ import annotations

import argparse
import glob as _glob
import json
import os
import re
import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

IOAPI_SPHERE_M = 6370000.0
PM_NAMES = ["PM25_TOT", "PM25", "PM2_5", "PM2P5", "pm25", "pm2_5", "PM25_AVG", "PM25_FRM", "PM25_TOT_AVG",
            "PM2.5", "pm25_tot", "DS_PM_pred", "GWRPM25"]
UNIT_FACTORS = {  # to ug/m3, keyed by the normalised spelling (see unit_factor)
    "ugm-3": 1.0, "ug/m3": 1.0, "ugm3": 1.0, "microgramsm-3": 1.0, "micrograms/m3": 1.0,
    "microgramm-3": 1.0, "microgram/m3": 1.0,
    "kgm-3": 1e9, "kg/m3": 1e9, "gm-3": 1e6, "g/m3": 1e6, "mgm-3": 1e3, "mg/m3": 1e3,
    "ngm-3": 1e-3, "ng/m3": 1e-3,
}


class GridError(ValueError):
    pass


def unit_factor(units: str):
    """(factor to ug/m3, recognised?). Spaces and case are ignored, and the
    usual spellings of a power are one: m-3, m**-3, m^-3, m⁻³; /m3, /m**3,
    /m^3, /m³; µ, μ and u for micro."""
    key = re.sub(r"\s+", "", str(units or "")).lower()
    key = key.replace("µ", "u").replace("μ", "u").replace("⁻³", "-3").replace("³", "3")
    key = key.replace("**", "").replace("^", "")
    if key in UNIT_FACTORS:
        return UNIT_FACTORS[key], True
    return 1.0, False


EARTH_SHAPE_ATTRS = ("earth_radius", "semi_major_axis", "semi_minor_axis", "inverse_flattening",
                     "reference_ellipsoid_name", "horizontal_datum_name", "geographic_crs_name",
                     "crs_wkt", "spatial_ref")


# ── grids ────────────────────────────────────────────────────────────────────
@dataclass
class ProjectedGrid:
    """A regular grid in a projected (or lat-lon) coordinate system. x0, y0
    are the OUTER edge of the first cell along each axis; dy may be negative
    when rows run north to south."""
    crs: object
    x0: float
    y0: float
    dx: float
    dy: float
    nx: int
    ny: int
    source: str = ""
    _to_grid: object = field(default=None, repr=False)
    _to_lonlat: object = field(default=None, repr=False)

    def __post_init__(self):
        from pyproj import CRS, Transformer
        self.crs = CRS.from_user_input(self.crs)
        geo = self.crs.geodetic_crs
        self._to_grid = Transformer.from_crs(geo, self.crs, always_xy=True)
        self._to_lonlat = Transformer.from_crs(self.crs, geo, always_xy=True)

    def cell_of(self, lat, lon):
        """(row, col, inside) of the cell that contains each point."""
        x, y = self._to_grid.transform(np.asarray(lon, float), np.asarray(lat, float))
        fx, fy = (np.asarray(x) - self.x0) / self.dx, (np.asarray(y) - self.y0) / self.dy
        with np.errstate(invalid="ignore"):
            col, row = np.floor(fx), np.floor(fy)
            inside = np.isfinite(fx) & np.isfinite(fy) & (col >= 0) & (col < self.nx) & (row >= 0) & (row < self.ny)
        return (np.where(inside, row, 0).astype(int), np.where(inside, col, 0).astype(int), inside)

    def fractional(self, lat, lon):
        """Position in units of cells measured from the first cell CENTRE."""
        x, y = self._to_grid.transform(np.asarray(lon, float), np.asarray(lat, float))
        return (np.asarray(y) - self.y0) / self.dy - 0.5, (np.asarray(x) - self.x0) / self.dx - 0.5

    def centers_lonlat(self):
        xc = self.x0 + (np.arange(self.nx) + 0.5) * self.dx
        yc = self.y0 + (np.arange(self.ny) + 0.5) * self.dy
        X, Y = np.meshgrid(xc, yc)
        lon, lat = self._to_lonlat.transform(X, Y)
        return np.asarray(lon), np.asarray(lat)

    def describe(self):
        lon, lat = self.centers_lonlat()
        unit = "degree" if self.crs.is_geographic else "m"
        with warnings.catch_warnings():      # a PROJ string is for reading; the CRS object keeps everything
            warnings.simplefilter("ignore")
            text = self.crs.to_proj4() or self.crs.to_wkt()
        return {"kind": "regular", "from": self.source, "crs": text,
                "nx": int(self.nx), "ny": int(self.ny), "cell_size": [abs(float(self.dx)), abs(float(self.dy))],
                "cell_size_unit": unit, "rows_run": "south to north" if self.dy > 0 else "north to south",
                "lon_range": [float(np.nanmin(lon)), float(np.nanmax(lon))],
                "lat_range": [float(np.nanmin(lat)), float(np.nanmax(lat))]}


@dataclass
class CurvilinearGrid:
    """Cell centres given as 2-D latitude and longitude arrays. Sampled by the
    nearest centre; a point farther than max_km from every centre is outside."""
    lat: np.ndarray
    lon: np.ndarray
    source: str = ""
    max_km: float = None
    _tree: object = field(default=None, repr=False)

    def __post_init__(self):
        from scipy.spatial import cKDTree
        self.ny, self.nx = self.lat.shape
        self._tree = cKDTree(self._xyz(self.lat.ravel(), self.lon.ravel()))
        if self.max_km is None:   # about one cell diagonal
            step = np.hypot(np.diff(self.lat, axis=0).mean() * 111.2,
                            np.diff(self.lon, axis=1).mean() * 111.2 * np.cos(np.radians(np.nanmean(self.lat))))
            self.max_km = float(abs(step)) * 1.5

    @staticmethod
    def _xyz(lat, lon):
        la, lo = np.radians(lat), np.radians(lon)
        return np.c_[np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)] * 6371.0

    def cell_of(self, lat, lon):
        d, i = self._tree.query(self._xyz(np.asarray(lat, float), np.asarray(lon, float)))
        inside = d <= self.max_km
        row, col = np.unravel_index(np.where(inside, i, 0), (self.ny, self.nx))
        return row, col, inside

    def centers_lonlat(self):
        return self.lon, self.lat

    def describe(self):
        return {"kind": "curvilinear (2-D latitude/longitude)", "from": self.source, "nx": int(self.nx),
                "ny": int(self.ny), "nearest_centre_limit_km": self.max_km,
                "lon_range": [float(np.nanmin(self.lon)), float(np.nanmax(self.lon))],
                "lat_range": [float(np.nanmin(self.lat)), float(np.nanmax(self.lat))]}


def ioapi_crs(a: dict):
    """A pyproj CRS and the projected coordinates of the IOAPI origin, from
    IOAPI global attributes. Returns (crs, x_shift, y_shift)."""
    from pyproj import CRS, Transformer
    gd = int(a["GDTYP"])
    sphere = "+a=%.1f +b=%.1f +units=m +no_defs" % (IOAPI_SPHERE_M, IOAPI_SPHERE_M)
    alp, bet, gam = float(a["P_ALP"]), float(a["P_BET"]), float(a["P_GAM"])
    xc, yc = float(a["XCENT"]), float(a["YCENT"])
    if gd == 1:      # LATGRD3
        return CRS.from_proj4("+proj=longlat +a=%.1f +b=%.1f +no_defs" % (IOAPI_SPHERE_M, IOAPI_SPHERE_M)), 0.0, 0.0
    if gd == 2:      # LAMGRD3: two standard parallels, central meridian
        crs = CRS.from_proj4("+proj=lcc +lat_1=%r +lat_2=%r +lon_0=%r +lat_0=%r %s" % (alp, bet, gam, yc, sphere))
    elif gd == 5:    # UTMGRD3: P_ALP is the zone, XCENT/YCENT are offsets in metres
        crs = CRS.from_proj4("+proj=utm +zone=%d %s" % (int(alp), sphere))
        return crs, xc, yc
    elif gd == 6:    # POLGRD3: P_ALP +1 north / -1 south, P_BET latitude of true scale
        crs = CRS.from_proj4("+proj=stere +lat_0=%r +lat_ts=%r +lon_0=%r %s" % (90.0 * np.sign(alp or 1.0), bet, gam, sphere))
    elif gd == 7:    # EQMGRD3: P_ALP latitude of true scale
        crs = CRS.from_proj4("+proj=merc +lat_ts=%r +lon_0=%r %s" % (alp, gam, sphere))
    elif gd == 9:    # ALBGRD3
        crs = CRS.from_proj4("+proj=aea +lat_1=%r +lat_2=%r +lon_0=%r +lat_0=%r %s" % (alp, bet, gam, yc, sphere))
    else:
        raise GridError("IOAPI grid type GDTYP=%d is not handled here; pass crs= with the projection" % gd)
    # grid coordinates are measured from (XCENT, YCENT), which need not be the projection's own origin
    x_shift, y_shift = Transformer.from_crs(crs.geodetic_crs, crs, always_xy=True).transform(xc, yc)
    return crs, float(x_shift), float(y_shift)


def _first(names, pool):
    for n in names:
        if n in pool:
            return n
    return None


def grid_from_file(nc, var, crs=None):
    """Work out the grid of one open netCDF4 Dataset for variable `var`."""
    a = {k: nc.getncattr(k) for k in nc.ncattrs()}
    v = nc.variables[var]
    dims = v.dimensions
    if "GDTYP" in a and "XCELL" in a:
        if crs is not None:
            c, xs, ys = crs, 0.0, 0.0
        else:
            c, xs, ys = ioapi_crs(a)
        return ProjectedGrid(c, float(a["XORIG"]) + xs, float(a["YORIG"]) + ys, float(a["XCELL"]), float(a["YCELL"]),
                             int(a["NCOLS"]), int(a["NROWS"]), "IOAPI global attributes (GDTYP=%d)" % int(a["GDTYP"]))
    ydim, xdim = dims[-2], dims[-1]
    gm = getattr(v, "grid_mapping", None)
    xv, yv = nc.variables.get(xdim), nc.variables.get(ydim)
    if xv is not None and yv is not None and xv.ndim == 1 and yv.ndim == 1:
        x, y = np.asarray(xv[:], float), np.asarray(yv[:], float)
        geographic = False
        if crs is None and gm and gm.split(":")[0].strip() in nc.variables:
            from pyproj import CRS
            g = nc.variables[gm.split(":")[0].strip()]
            if not any(k in g.ncattrs() for k in EARTH_SHAPE_ATTRS):
                # pyproj would quietly read such a projection on the WGS84 ellipsoid;
                # WRF/CMAQ grids are on a 6,370,000 m sphere: ~1.5 km apart at Dallas.
                raise GridError("grid_mapping %r of %r states no earth shape (no earth_radius, "
                                "semi_major_axis or datum). Pass crs= with the sphere or ellipsoid the "
                                "model used, for example '+R=6370000' for WRF/CMAQ" % (gm, var))
            crs_use = CRS.from_cf({k: g.getncattr(k) for k in g.ncattrs()})
            src = "CF grid_mapping variable %r" % gm
        elif crs is not None:
            from pyproj import CRS
            crs_use, src = CRS.from_user_input(crs), "crs= argument"
        else:
            ux = str(getattr(xv, "units", "")).lower()
            if "degree" in ux or xdim.lower() in ("lon", "longitude", "x_lon"):
                crs_use, src = "EPSG:4326", "1-D latitude/longitude coordinates"
            else:
                raise GridError("variable %r has x/y coordinates but no grid_mapping; pass crs=" % var)
        from pyproj import CRS
        geographic = CRS.from_user_input(crs_use).is_geographic
        if not geographic:   # CF allows km
            for arr, cv in ((x, xv), (y, yv)):
                if str(getattr(cv, "units", "m")).lower() in ("km", "kilometer", "kilometers", "kilometre", "kilometres"):
                    arr *= 1000.0
        if len(x) < 2 or len(y) < 2:
            raise GridError("the grid needs at least 2 cells along each axis")
        dx, dy = float(np.median(np.diff(x))), float(np.median(np.diff(y)))
        if not (np.allclose(np.diff(x), dx, rtol=1e-3, atol=abs(dx) * 1e-3)
                and np.allclose(np.diff(y), dy, rtol=1e-3, atol=abs(dy) * 1e-3)):
            raise GridError("x/y coordinates are not evenly spaced")
        return ProjectedGrid(crs_use, float(x[0]) - dx / 2.0, float(y[0]) - dy / 2.0, dx, dy, len(x), len(y), src)
    lat = _first(["lat", "latitude", "LAT", "XLAT", "Latitude", "LATITUDE"], nc.variables)
    lon = _first(["lon", "longitude", "LON", "XLONG", "Longitude", "LONGITUDE"], nc.variables)
    if lat and lon and nc.variables[lat].ndim >= 2:
        la, lo = np.asarray(nc.variables[lat][:], float), np.asarray(nc.variables[lon][:], float)
        while la.ndim > 2:
            la, lo = la[0], lo[0]
        return CurvilinearGrid(la, lo, "2-D %s/%s arrays" % (lat, lon))
    raise GridError("could not find a projection for %r: no IOAPI attributes, no CF grid_mapping, no "
                    "latitude/longitude coordinates. Pass crs=." % var)


# ── time ─────────────────────────────────────────────────────────────────────
def times_from_file(nc, var):
    """UTC time stamp of every step, and where they came from."""
    if "TFLAG" in nc.variables:
        tf = np.asarray(nc.variables["TFLAG"][:])
        tf = tf[:, 0, :] if tf.ndim == 3 else tf
        date, hms = tf[:, 0].astype(int), tf[:, 1].astype(int)
        base = pd.to_datetime(["%07d" % d for d in date], format="%Y%j")
        t = base + pd.to_timedelta(hms // 10000, unit="h") + pd.to_timedelta((hms // 100) % 100, unit="m") \
            + pd.to_timedelta(hms % 100, unit="s")
        return pd.DatetimeIndex(t), "IOAPI TFLAG (UTC)"
    if nc.variables[var].ndim < 3:
        raise GridError("%r has no time axis (dimensions %s): this adapter compares daily or hourly "
                        "fields; a single period mean (monthly, annual) needs its own comparison"
                        % (var, nc.variables[var].dimensions))
    tdim = nc.variables[var].dimensions[0]
    if tdim in nc.variables and " since " in str(getattr(nc.variables[tdim], "units", "")):
        import netCDF4
        tv = nc.variables[tdim]
        raw = netCDF4.num2date(tv[:], tv.units, getattr(tv, "calendar", "standard"),
                               only_use_cftime_datetimes=False, only_use_python_datetimes=True)
        return pd.DatetimeIndex(pd.to_datetime(np.asarray(raw).astype("datetime64[ns]"))), \
            "CF time coordinate %r (taken as UTC)" % tdim
    a = {k: nc.getncattr(k) for k in nc.ncattrs()}
    if "SDATE" in a and "TSTEP" in a:
        n = nc.variables[var].shape[0]
        step = int(a["TSTEP"])
        start = pd.to_datetime("%07d" % int(a["SDATE"]), format="%Y%j") + pd.to_timedelta(int(a.get("STIME", 0)) // 10000, unit="h")
        return pd.DatetimeIndex([start + i * pd.to_timedelta(step // 10000, unit="h") for i in range(n)]), \
            "IOAPI SDATE/STIME/TSTEP (UTC)"
    raise GridError("no time information for %r (no TFLAG, no time coordinate with units)" % var)


# ── the series ───────────────────────────────────────────────────────────────
class GridSeries:
    """One variable on one grid across one or more files."""

    def __init__(self, paths, var=None, crs=None, layer=0, time_label="start", allow_unknown_units=False):
        import netCDF4
        if isinstance(paths, (str, os.PathLike)):
            paths = sorted(_glob.glob(str(paths))) or [str(paths)]
        self.paths = [str(p) for p in paths]
        if not self.paths:
            raise GridError("no files")
        if time_label not in ("start", "end"):
            raise GridError("time_label must be 'start' or 'end'")
        self.layer, self.time_label = layer, time_label
        idx, self.grid, self.var = [], None, var
        for fi, p in enumerate(self.paths):
            with netCDF4.Dataset(p) as nc:
                nc.set_auto_mask(True)
                if self.var is None:
                    self.var = _first(PM_NAMES, nc.variables)
                    if self.var is None:
                        raise GridError("no PM2.5 variable recognised in %s; pass var=. Variables: %s"
                                        % (os.path.basename(p), sorted(nc.variables)))
                if self.var not in nc.variables:
                    raise GridError("%s has no variable %r" % (os.path.basename(p), self.var))
                v = nc.variables[self.var]
                g = grid_from_file(nc, self.var, crs)
                if self.grid is None:
                    self.grid, self.dims = g, v.dimensions
                    self.units_in = str(getattr(v, "units", "")).strip()
                    self.long_name = str(getattr(v, "long_name", getattr(v, "var_desc", ""))).strip()
                    self.has_layer = v.ndim == 4
                    self.n_layers = v.shape[1] if self.has_layer else 1
                elif (g.nx, g.ny) != (self.grid.nx, self.grid.ny):
                    raise GridError("%s is on a different grid from the first file" % os.path.basename(p))
                elif str(getattr(v, "units", "")).strip() != self.units_in:
                    raise GridError("%s has units %r, the first file %r" % (
                        os.path.basename(p), str(getattr(v, "units", "")).strip(), self.units_in))
                t, self.time_source = times_from_file(nc, self.var)
                idx.extend((ti, fi, k) for k, ti in enumerate(t))
        if self.has_layer and not 0 <= layer < self.n_layers:
            raise GridError("layer %d does not exist (%d layers)" % (layer, self.n_layers))
        self.factor, self.units_known = unit_factor(self.units_in)
        if not self.units_known and not allow_unknown_units:
            raise GridError("units %r of %r are not a mass concentration this adapter knows; pass "
                            "allow_unknown_units=True to read the numbers as they are" % (self.units_in, self.var))
        ix = pd.DataFrame(idx, columns=["time", "file", "step"]).sort_values("time")
        self.duplicate_steps = int(ix.duplicated("time").sum())
        ix = ix.drop_duplicates("time", keep="last").reset_index(drop=True)   # a later file wins an overlap
        self.index = ix
        d = ix["time"].diff().dropna()
        self.step_hours = float(d.median() / pd.Timedelta(hours=1)) if len(d) else 24.0
        if self.step_hours > 25.0:
            raise GridError("steps of %.0f hours (%s): this adapter compares daily or hourly fields; a "
                            "monthly or annual product would be labelled with the first day of each "
                            "period" % (self.step_hours, self.time_source))
        self.is_daily = self.step_hours >= 23.5
        self._daily_cache = {}

    @classmethod
    def open(cls, paths, **kw):
        return cls(paths, **kw)

    # ── reading ──────────────────────────────────────────────────────────────
    def _read_steps(self, rows):
        """values[step, ny, nx] in ug/m3 with NaN for missing, for index rows."""
        import netCDF4
        out = np.full((len(rows), self.grid.ny, self.grid.nx), np.nan, np.float32)
        for fi, grp in rows.groupby("file"):
            with netCDF4.Dataset(self.paths[fi]) as nc:
                nc.set_auto_mask(True)
                v = nc.variables[self.var]
                steps = grp["step"].to_numpy()
                lo, hi = int(steps.min()), int(steps.max()) + 1
                block = v[lo:hi, self.layer] if self.has_layer else v[lo:hi]
                block = np.ma.filled(np.ma.masked_invalid(block).astype(np.float32), np.nan)
                # IOAPI marks missing data with large negative numbers (BADVAL3 = -9.999E36)
                block[block < -1e30] = np.nan
                out[np.searchsorted(rows.index.to_numpy(), grp.index.to_numpy())] = block[steps - lo]
        return out * np.float32(self.factor)

    def _day_of(self, day, utc_offset_hours):
        """The day each step belongs to, as a normalised Timestamp."""
        t = self.index["time"]
        if self.is_daily:
            return t.dt.normalize()
        start = t if self.time_label == "start" else t - pd.Timedelta(hours=self.step_hours)
        if day == "local":
            start = start + pd.Timedelta(hours=utc_offset_hours)
        elif day != "utc":
            raise GridError("day must be 'utc' or 'local'")
        return start.dt.normalize()

    def daily(self, day="utc", utc_offset_hours=-6.0, min_hours=18):
        """(dates, mean[d, ny, nx], valid_hours[d, ny, nx]). A cell-day with
        fewer than min_hours valid hours is NaN."""
        key = (day, float(utc_offset_hours), int(min_hours))
        if key in self._daily_cache:
            return self._daily_cache[key]
        dof = self._day_of(day, utc_offset_hours)
        dates = pd.DatetimeIndex(sorted(dof.unique()))
        mean = np.full((len(dates), self.grid.ny, self.grid.nx), np.nan, np.float32)
        nval = np.zeros((len(dates), self.grid.ny, self.grid.nx), np.int16)
        for i, d in enumerate(dates):
            rows = self.index[(dof == d).to_numpy()]
            vals = self._read_steps(rows)
            ok = np.isfinite(vals)
            n = ok.sum(0)
            with np.errstate(invalid="ignore", divide="ignore"):
                m = np.where(ok, vals, 0.0).sum(0) / n
            need = 1 if self.is_daily else min(min_hours, int(round(24.0 / self.step_hours)))
            mean[i] = np.where(n >= need, m, np.nan)
            nval[i] = n
        self._daily_cache[key] = (dates, mean, nval)
        return self._daily_cache[key]

    # ── sampling ─────────────────────────────────────────────────────────────
    def sample_points(self, lat, lon, ids=None, day="utc", utc_offset_hours=-6.0, min_hours=18, method="cell"):
        """One row per point and day: id, date, value, valid_hours, inside.

        method "cell": the value of the grid cell the point falls in (right for
        comparing with a monitor or sensor). "bilinear": interpolated between
        the four nearest cell centres (regular grids only)."""
        lat, lon = np.atleast_1d(np.asarray(lat, float)), np.atleast_1d(np.asarray(lon, float))
        ids = np.arange(len(lat)) if ids is None else np.asarray(ids)
        dates, mean, nval = self.daily(day, utc_offset_hours, min_hours)
        row, col, inside = self.grid.cell_of(lat, lon)
        vals = mean[:, row, col].astype(float)
        hours = nval[:, row, col].astype(float)
        if method == "bilinear":
            if not isinstance(self.grid, ProjectedGrid):
                raise GridError("bilinear sampling needs a regular grid")
            fr, fc = self.grid.fractional(lat, lon)
            r0 = np.clip(np.floor(fr).astype(int), 0, self.grid.ny - 2)
            c0 = np.clip(np.floor(fc).astype(int), 0, self.grid.nx - 2)
            wr, wc = np.clip(fr - r0, 0.0, 1.0), np.clip(fc - c0, 0.0, 1.0)
            vals = (mean[:, r0, c0] * (1 - wr) * (1 - wc) + mean[:, r0, c0 + 1] * (1 - wr) * wc
                    + mean[:, r0 + 1, c0] * wr * (1 - wc) + mean[:, r0 + 1, c0 + 1] * wr * wc).astype(float)
        elif method != "cell":
            raise GridError("method must be 'cell' or 'bilinear'")
        vals[:, ~inside] = np.nan
        hours[:, ~inside] = 0
        n = len(lat)
        return pd.DataFrame({"id": np.tile(ids, len(dates)), "date": np.repeat(dates, n),
                             "value": vals.ravel(), "valid_hours": hours.ravel().astype(int),
                             "inside_grid": np.tile(inside, len(dates))})

    def sample_tracts(self, geojson, id_field="GEOID", day="utc", utc_offset_hours=-6.0, min_hours=18):
        """One row per tract and day: the mean of the cells whose centres lie in
        the tract. A tract too small to hold a cell centre takes the cell at
        its representative point. Tracts outside the grid are left out."""
        import shapely
        from shapely.geometry import shape
        gj = json.load(open(geojson)) if isinstance(geojson, (str, os.PathLike)) else geojson
        dates, mean, _ = self.daily(day, utc_offset_hours, min_hours)
        lon, lat = self.grid.centers_lonlat()
        flat = mean.reshape(len(dates), -1)
        ids, how, ncell, vals = [], [], [], []
        for f in gj["features"]:
            geom = shape(f["geometry"])
            minx, miny, maxx, maxy = geom.bounds
            box = np.where(((lon >= minx) & (lon <= maxx) & (lat >= miny) & (lat <= maxy)).ravel())[0]
            cells = box[shapely.contains_xy(geom, lon.ravel()[box], lat.ravel()[box])] if len(box) else box
            if len(cells):
                with np.errstate(invalid="ignore"):
                    v = np.nanmean(flat[:, cells], axis=1) if np.isfinite(flat[:, cells]).any() else np.full(len(dates), np.nan)
                method = "cells_inside"
            else:
                p = geom.representative_point()
                r, c, inside = self.grid.cell_of([p.y], [p.x])
                if not inside[0]:
                    continue
                v, cells, method = mean[:, r[0], c[0]].astype(float), [0], "cell_at_representative_point"
            ids.append(f["properties"][id_field])
            how.append(method)
            ncell.append(len(cells))
            vals.append(np.asarray(v, float))
        if not ids:
            return pd.DataFrame(columns=[id_field, "date", "value", "n_cells", "method"])
        V = np.array(vals)
        return pd.DataFrame({id_field: np.repeat(ids, len(dates)), "date": np.tile(dates, len(ids)),
                             "value": V.ravel(), "n_cells": np.repeat(ncell, len(dates)),
                             "method": np.repeat(how, len(dates))})

    # ── what was read ────────────────────────────────────────────────────────
    def report(self, day="utc", utc_offset_hours=-6.0, min_hours=18):
        dof = self._day_of(day, utc_offset_hours)
        per = dof.value_counts().sort_index()
        expected = 1 if self.is_daily else int(round(24.0 / self.step_hours))
        t = self.index["time"]
        days = [{"date": str(d.date()), "steps_present": int(n), "steps_expected": expected,
                 "missing": int(max(expected - n, 0))} for d, n in per.items()]
        full = pd.date_range(per.index.min(), per.index.max(), freq="D")
        gaps = [str(d.date()) for d in full.difference(per.index)]
        need = 1 if self.is_daily else min(min_hours, expected)
        return {
            "files": [os.path.basename(p) for p in self.paths], "variable": self.var, "long_name": self.long_name,
            "units_in_file": self.units_in, "units_recognised": bool(self.units_known),
            "units_out": "ug/m3" if self.units_known else self.units_in + " (not converted)",
            "factor_applied": self.factor,
            "layer": ("%d of %d (0 = surface)" % (self.layer, self.n_layers)) if self.has_layer else "no layer dimension",
            "grid": self.grid.describe(),
            "time": {"source": self.time_source, "first": str(t.min()), "last": str(t.max()),
                     "step_hours": self.step_hours, "steps": int(len(t)),
                     "duplicate_steps_dropped": self.duplicate_steps,
                     "stamp_means": ("already daily" if self.is_daily else
                                     "start of the hour" if self.time_label == "start" else "end of the hour")},
            "day": {"convention": "UTC day" if day == "utc" else "local day at UTC%+g h (fixed, no daylight saving)" % utc_offset_hours,
                    "min_valid_hours": need, "days": days, "days_missing_entirely": gaps,
                    "days_short_of_min_hours": [d["date"] for d in days if d["steps_present"] < need],
                    "missing_steps_total": int(sum(d["missing"] for d in days))},
        }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Describe a gridded PM2.5 file and optionally sample it.")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--var")
    ap.add_argument("--crs", help="projection override (PROJ string, EPSG code or WKT)")
    ap.add_argument("--layer", type=int, default=0)
    ap.add_argument("--time-label", choices=["start", "end"], default="start")
    ap.add_argument("--day", choices=["utc", "local"], default="utc")
    ap.add_argument("--utc-offset-hours", type=float, default=-6.0)
    ap.add_argument("--min-hours", type=int, default=18)
    ap.add_argument("--points", help="parquet or csv with id, latitude, longitude")
    ap.add_argument("--tracts", help="GeoJSON of tracts (GEOID property)")
    ap.add_argument("--out", help="parquet to write the samples to")
    a = ap.parse_args(argv)
    g = GridSeries(a.files, var=a.var, crs=a.crs, layer=a.layer, time_label=a.time_label)
    print(json.dumps(g.report(a.day, a.utc_offset_hours, a.min_hours), indent=2))
    kw = dict(day=a.day, utc_offset_hours=a.utc_offset_hours, min_hours=a.min_hours)
    out = None
    if a.points:
        p = pd.read_parquet(a.points) if a.points.endswith(".parquet") else pd.read_csv(a.points)
        out = g.sample_points(p["latitude"], p["longitude"], ids=p["id"] if "id" in p else None, **kw)
    elif a.tracts:
        out = g.sample_tracts(a.tracts, **kw)
    if out is not None:
        if a.out:
            out.to_parquet(a.out, index=False)
            print("wrote", a.out, len(out), "rows")
        else:
            print(out.head(20).to_string())


if __name__ == "__main__":
    main()
