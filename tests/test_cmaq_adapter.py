"""pipeline/cmaq_adapter.py on SYNTHETIC grids.

Every file here is made up by this module (written to a temporary folder and
stamped "synthetic" in its metadata). None of it is model output: the repo has
no CMAQ data yet. The grids are tiny but use real cell sizes (1 km and 200 m)
and the metadata conventions the adapter has to understand.
"""
import json
import math

import numpy as np
import pandas as pd
import pytest

netCDF4 = pytest.importorskip("netCDF4")
pyproj = pytest.importorskip("pyproj")

from pipeline.cmaq_adapter import GridError, GridSeries, ioapi_crs, unit_factor  # noqa: E402

SYNTHETIC = "SYNTHETIC test grid written by tests/test_cmaq_adapter.py. Not model output."
R = 6370000.0
# a 1 km Lambert grid over Dallas-Fort Worth, described the IOAPI way
LCC = dict(GDTYP=2, P_ALP=33.0, P_BET=45.0, P_GAM=-97.0, XCENT=-97.0, YCENT=40.0,
           XORIG=-30000.0, YORIG=-820000.0, XCELL=1000.0, YCELL=1000.0, NCOLS=40, NROWS=30)


def lcc_by_hand(lat, lon, lat1=33.0, lat2=45.0, lon0=-97.0, lat0=40.0):
    """Spherical Lambert conformal conic, written out from the textbook
    formulas (Snyder 1987, eq. 15-1 to 15-3) so the adapter is not checked
    against the same library it uses."""
    p, l, p1, p2, l0, p0 = map(math.radians, (lat, lon, lat1, lat2, lon0, lat0))
    n = math.log(math.cos(p1) / math.cos(p2)) / math.log(math.tan(math.pi / 4 + p2 / 2) / math.tan(math.pi / 4 + p1 / 2))
    F = math.cos(p1) * math.tan(math.pi / 4 + p1 / 2) ** n / n
    rho = R * F / math.tan(math.pi / 4 + p / 2) ** n
    rho0 = R * F / math.tan(math.pi / 4 + p0 / 2) ** n
    return rho * math.sin(n * (l - l0)), rho0 - rho * math.cos(n * (l - l0))


def write_ioapi(path, day="2025152", hours=range(24), value=None, attrs=LCC, var="PM25_TOT",
                units="ug m-3          ", layers=2, bad=None):
    """One IOAPI-style file. value(hour, row, col) gives the surface field."""
    ny, nx = attrs["NROWS"], attrs["NCOLS"]
    hours = list(hours)
    with netCDF4.Dataset(path, "w", format="NETCDF4_CLASSIC") as nc:
        for k, v in attrs.items():
            nc.setncattr(k, v)
        nc.setncattr("SDATE", int(day))
        nc.setncattr("STIME", hours[0] * 10000)
        nc.setncattr("TSTEP", 10000)
        nc.setncattr("NLAYS", layers)
        nc.setncattr("history", SYNTHETIC)
        nc.createDimension("TSTEP", None)
        nc.createDimension("DATE-TIME", 2)
        nc.createDimension("LAY", layers)
        nc.createDimension("VAR", 1)
        nc.createDimension("ROW", ny)
        nc.createDimension("COL", nx)
        tf = nc.createVariable("TFLAG", "i4", ("TSTEP", "VAR", "DATE-TIME"))
        v = nc.createVariable(var, "f4", ("TSTEP", "LAY", "ROW", "COL"))
        v.units, v.long_name, v.var_desc = units, var.ljust(16), SYNTHETIC
        rr, cc = np.meshgrid(np.arange(ny), np.arange(nx), indexing="ij")
        for i, h in enumerate(hours):
            tf[i, 0, :] = [int(day), h * 10000]
            field = (value or (lambda hh, r, c: 5.0 + 0.1 * c + 0.01 * r + hh))(h, rr, cc).astype("f4")
            if bad is not None:
                field = np.where(bad(h, rr, cc), -9.999e36, field)
            v[i, 0] = field
            v[i, 1] = field + 100.0          # an upper layer that must not be read by default


def test_units():
    for u in ("ug m-3          ", "ug/m3", "UG/M**3", "micrograms/m**3", "µg/m³"):
        assert unit_factor(u) == (1.0, True)
    assert unit_factor("kg m-3") == (1e9, True)
    for u in ("kg m**-3", "kg m^-3", "kg/m^3", "kg/m**3", "KG M-3"):      # CAMS and ADS spellings
        assert unit_factor(u) == (1e9, True)
    assert unit_factor("ng/m3") == (1e-3, True) and unit_factor("ng m-3") == (1e-3, True)
    assert unit_factor("mg/m3") == (1e3, True)
    assert unit_factor("ppbV") == (1.0, False)


def test_ioapi_lambert_matches_the_formula_written_by_hand(tmp_path):
    f = tmp_path / "synthetic_lcc_1km.nc"
    write_ioapi(f)
    g = GridSeries(f)
    assert g.var == "PM25_TOT" and g.units_known and g.factor == 1.0
    rng = np.random.default_rng(0)
    lat, lon = rng.uniform(32.62, 32.86, 200), rng.uniform(-97.30, -96.92, 200)
    row, col, inside = g.grid.cell_of(lat, lon)
    assert inside.sum() > 150
    for la, lo, r, c, ok in zip(lat, lon, row, col, inside):
        x, y = lcc_by_hand(la, lo)
        er, ec = math.floor((y - LCC["YORIG"]) / 1000.0), math.floor((x - LCC["XORIG"]) / 1000.0)
        if ok:
            assert (r, c) == (er, ec)
        else:
            assert not (0 <= er < 30 and 0 <= ec < 40)
    # the origin of the grid coordinates is (XCENT, YCENT)
    crs, xs, ys = ioapi_crs(LCC)
    assert abs(xs) < 1e-6 and abs(ys) < 1e-6
    d = g.grid.describe()
    assert d["cell_size"] == [1000.0, 1000.0] and d["cell_size_unit"] == "m" and (d["nx"], d["ny"]) == (40, 30)
    assert 32.5 < d["lat_range"][0] < d["lat_range"][1] < 33.0


def test_origin_away_from_the_central_meridian(tmp_path):
    """XCENT need not equal P_GAM: the grid origin is then off the projection's own."""
    attrs = dict(LCC, XCENT=-96.0, YCENT=32.0, XORIG=-20000.0, YORIG=-15000.0)
    f = tmp_path / "synthetic_shifted_origin.nc"
    write_ioapi(f, attrs=attrs, hours=range(2))
    g = GridSeries(f)
    x0, y0 = lcc_by_hand(32.0, -96.0, lat0=32.0)
    for la, lo in ((32.0, -96.0), (32.05, -96.1), (31.95, -95.9)):
        x, y = lcc_by_hand(la, lo, lat0=32.0)
        r, c, ok = g.grid.cell_of([la], [lo])
        assert ok[0]
        assert (r[0], c[0]) == (math.floor((y - y0 + 15000.0) / 1000.0), math.floor((x - x0 + 20000.0) / 1000.0))


def test_utc_day_means_and_the_surface_layer(tmp_path):
    f1, f2 = tmp_path / "synthetic_d1.nc", tmp_path / "synthetic_d2.nc"
    write_ioapi(f1, day="2025152")                                  # 1 June 2025
    write_ioapi(f2, day="2025153", value=lambda h, r, c: 50.0 + 0 * r + h)
    g = GridSeries([f2, f1])                                        # order must not matter
    dates, mean, nval = g.daily()
    assert list(dates) == [pd.Timestamp("2025-06-01"), pd.Timestamp("2025-06-02")]
    assert (nval == 24).all()
    assert mean[0, 3, 7] == pytest.approx(5.0 + 0.7 + 0.03 + 11.5, abs=1e-4)   # hours 0..23 average 11.5
    assert mean[1, 3, 7] == pytest.approx(61.5, abs=1e-4)
    assert np.nanmax(mean) < 100                                    # the upper layer (+100) was not read
    assert GridSeries(f1, layer=1).daily()[1][0, 3, 7] == pytest.approx(mean[0, 3, 7] + 100.0, abs=1e-3)
    with pytest.raises(GridError):
        GridSeries(f1, layer=5)


def test_local_day_and_min_hours(tmp_path):
    f1, f2 = tmp_path / "synthetic_d1.nc", tmp_path / "synthetic_d2.nc"
    k = lambda base: (lambda h, r, c: base + h + 0.0 * r)           # noqa: E731  value = hours since 1 June 00 UTC
    write_ioapi(f1, day="2025152", value=k(0.0))
    write_ioapi(f2, day="2025153", value=k(24.0))
    g = GridSeries([f1, f2])
    dates, mean, nval = g.daily(day="local", utc_offset_hours=-6.0, min_hours=18)
    # Central standard time: local 31 May holds UTC hours 0-5, local 1 June UTC 6-29, local 2 June UTC 30-47
    assert [str(d.date()) for d in dates] == ["2025-05-31", "2025-06-01", "2025-06-02"]
    assert [int(n) for n in nval[:, 0, 0]] == [6, 24, 18]
    assert np.isnan(mean[0, 0, 0])                                  # 6 hours is not a day
    assert mean[1, 0, 0] == pytest.approx(np.mean(np.arange(6, 30)), abs=1e-4)
    assert mean[2, 0, 0] == pytest.approx(np.mean(np.arange(30, 48)), abs=1e-4)
    assert np.isnan(g.daily(day="local", min_hours=19)[1][2, 0, 0])
    rep = g.report(day="local", utc_offset_hours=-6.0)
    assert "UTC-6" in rep["day"]["convention"]
    assert rep["day"]["days_short_of_min_hours"] == ["2025-05-31"]
    # an hour stamped at its END belongs one hour earlier
    e = GridSeries([f1, f2], time_label="end").daily()
    assert [str(d.date()) for d in e[0]] == ["2025-05-31", "2025-06-01", "2025-06-02"]
    assert e[1][1, 0, 0] == pytest.approx(np.mean(np.arange(1, 25)), abs=1e-4)


def test_missing_hours_are_reported_and_respected(tmp_path):
    f = tmp_path / "synthetic_gappy.nc"
    hours = [h for h in range(24) if h not in (3, 4, 5, 6)]         # four hours absent from the file
    write_ioapi(f, hours=hours, value=lambda h, r, c: 10.0 + 0.0 * r,
                bad=lambda h, r, c: (r == 2) & (c == 2) & (h >= 20))  # one cell loses 4 more to the fill value
    g = GridSeries(f)
    rep = g.report()
    assert rep["day"]["days"] == [{"date": "2025-06-01", "steps_present": 20, "steps_expected": 24, "missing": 4}]
    assert rep["day"]["missing_steps_total"] == 4
    dates, mean, nval = g.daily(min_hours=18)
    assert nval[0, 0, 0] == 20 and mean[0, 0, 0] == pytest.approx(10.0)
    assert nval[0, 2, 2] == 16 and np.isnan(mean[0, 2, 2])
    assert g.daily(min_hours=16)[1][0, 2, 2] == pytest.approx(10.0)  # never averaged a fill value in


def test_sampling_points(tmp_path):
    f = tmp_path / "synthetic_lcc_1km.nc"
    write_ioapi(f, value=lambda h, r, c: 5.0 + 0.1 * c + 0.01 * r)
    g = GridSeries(f)
    lon, lat = g.grid.centers_lonlat()
    pts = g.sample_points([lat[4, 9], lat[20, 30], 29.76], [lon[4, 9], lon[20, 30], -95.37], ids=["a", "b", "houston"])
    assert list(pts["id"]) == ["a", "b", "houston"] and list(pts["inside_grid"]) == [True, True, False]
    assert pts["value"][0] == pytest.approx(5.0 + 0.9 + 0.04, abs=1e-4)
    assert pts["value"][1] == pytest.approx(5.0 + 3.0 + 0.20, abs=1e-4)
    assert np.isnan(pts["value"][2]) and pts["valid_hours"][2] == 0
    # halfway between two cell centres, bilinear gives the average and "cell" gives one of them
    la, lo = (lat[4, 9] + lat[4, 10]) / 2, (lon[4, 9] + lon[4, 10]) / 2
    assert g.sample_points([la], [lo], method="bilinear")["value"][0] == pytest.approx(5.0 + 0.95 + 0.04, abs=1e-3)
    assert g.sample_points([la], [lo])["value"][0] in (pytest.approx(5.94, abs=1e-4), pytest.approx(6.04, abs=1e-4))


def write_cf_200m(path, n_hours=24, units="kg m-3", descending=True):
    """A 200 m grid the CF way: UTM zone 14N, x/y coordinates, a grid_mapping
    variable, a decoded time axis, rows running north to south."""
    nx, ny = 50, 40
    x = 705000.0 + 200.0 * np.arange(nx)
    y = 3630000.0 + 200.0 * np.arange(ny)
    if descending:
        y = y[::-1]
    with netCDF4.Dataset(path, "w") as nc:
        nc.setncattr("title", SYNTHETIC)
        nc.createDimension("time", None)
        nc.createDimension("y", ny)
        nc.createDimension("x", nx)
        t = nc.createVariable("time", "f8", ("time",))
        t.units, t.calendar = "hours since 2025-06-01 00:00:00", "standard"
        t[:] = np.arange(n_hours)
        xv, yv = nc.createVariable("x", "f8", ("x",)), nc.createVariable("y", "f8", ("y",))
        xv.units = yv.units = "m"
        xv[:], yv[:] = x, y
        crs = nc.createVariable("crs", "i4")
        for k, v in pyproj.CRS.from_epsg(32614).to_cf().items():
            crs.setncattr(k, v)
        v = nc.createVariable("pm25", "f4", ("time", "y", "x"), fill_value=-999.0)
        v.units, v.grid_mapping, v.long_name = units, "crs", SYNTHETIC
        X, Y = np.meshgrid(x, y)
        for h in range(n_hours):
            v[h] = (8.0 + (X - x.min()) / 1000.0 + (Y - y.min()) / 10000.0) * (1e-9 if units == "kg m-3" else 1.0)
    return x, y


def test_cf_200m_grid_with_unit_conversion_and_descending_rows(tmp_path):
    f = tmp_path / "synthetic_utm_200m.nc"
    x, y = write_cf_200m(f)
    g = GridSeries(f)
    assert g.var == "pm25" and g.factor == 1e9
    rep = g.report()
    assert rep["grid"]["cell_size"] == [200.0, 200.0] and rep["grid"]["rows_run"] == "north to south"
    assert rep["units_in_file"] == "kg m-3" and rep["units_out"] == "ug/m3" and "grid_mapping" in rep["grid"]["from"]
    assert rep["time"]["step_hours"] == 1.0 and rep["time"]["stamp_means"] == "start of the hour"
    to_ll = pyproj.Transformer.from_crs(32614, 4326, always_xy=True)
    # a point 60 m east and 70 m north of a cell centre is still in that cell
    for r, c in ((0, 0), (7, 31), (39, 49)):
        lo, la = to_ll.transform(x[c] + 60.0, y[r] + 70.0)
        got = g.sample_points([la], [lo])
        assert got["inside_grid"][0]
        assert got["value"][0] == pytest.approx(8.0 + (x[c] - x.min()) / 1000.0 + (y[r] - y.min()) / 10000.0, rel=1e-5)
    lo, la = to_ll.transform(x[-1] + 150.0, y[0])                  # 150 m past the last centre: outside
    assert not g.sample_points([la], [lo])["inside_grid"][0]


def test_tract_means(tmp_path):
    f = tmp_path / "synthetic_utm_200m.nc"
    x, y = write_cf_200m(f, units="ug/m3")
    g = GridSeries(f)
    to_ll = pyproj.Transformer.from_crs(32614, 4326, always_xy=True)

    def box(x0, y0, x1, y1):
        ring = [to_ll.transform(a, b) for a, b in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))]
        return {"type": "Polygon", "coordinates": [[list(p) for p in ring]]}
    ys = np.sort(y)
    big = box(x[10] - 100, ys[5] - 100, x[14] + 100, ys[9] + 100)          # exactly 5 x 5 cells
    tiny = box(x[20] + 20, ys[20] + 20, x[20] + 60, ys[20] + 60)           # smaller than a cell, off its centre
    away = box(x[0] - 9000, ys[0] - 9000, x[0] - 8000, ys[0] - 8000)       # outside the grid
    gj = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"GEOID": k}, "geometry": geom}
        for k, geom in (("big", big), ("tiny", tiny), ("away", away))]}
    p = tmp_path / "synthetic_tracts.geojson"
    p.write_text(json.dumps(gj))
    t = g.sample_tracts(str(p)).set_index("GEOID")
    assert set(t.index) == {"big", "tiny"}
    assert t.loc["big", "n_cells"] == 25 and t.loc["big", "method"] == "cells_inside"
    want = np.mean([8.0 + (x[c] - x.min()) / 1000.0 + (ys[r] - ys.min()) / 10000.0 for r in range(5, 10) for c in range(10, 15)])
    assert t.loc["big", "value"] == pytest.approx(want, rel=1e-5)
    assert t.loc["tiny", "method"] == "cell_at_representative_point"
    assert t.loc["tiny", "value"] == pytest.approx(8.0 + (x[20] - x.min()) / 1000.0 + (ys[20] - ys.min()) / 10000.0, rel=1e-5)


def test_plain_latlon_and_curvilinear_grids(tmp_path):
    f = tmp_path / "synthetic_latlon_daily.nc"
    lat, lon = np.linspace(32.0, 33.0, 11), np.linspace(-97.5, -96.5, 21)
    with netCDF4.Dataset(f, "w") as nc:
        nc.setncattr("title", SYNTHETIC)
        for d, n in (("time", None), ("lat", 11), ("lon", 21)):
            nc.createDimension(d, n)
        t = nc.createVariable("time", "f8", ("time",))
        t.units = "days since 2025-06-01"
        t[:] = [0, 1, 2]
        la, lo = nc.createVariable("lat", "f8", ("lat",)), nc.createVariable("lon", "f8", ("lon",))
        la.units, lo.units = "degrees_north", "degrees_east"
        la[:], lo[:] = lat, lon
        v = nc.createVariable("PM25", "f4", ("time", "lat", "lon"))
        v.units = "ug/m3"
        for i in range(3):
            v[i] = i + np.add.outer(lat, lon * 0.0)
    g = GridSeries(f)
    assert g.is_daily and g.report()["time"]["stamp_means"] == "already daily"
    out = g.sample_points([32.52], [-97.01])
    assert list(out["value"]) == pytest.approx([32.5, 33.5, 34.5], abs=1e-4)
    assert list(out["date"].dt.strftime("%Y-%m-%d")) == ["2025-06-01", "2025-06-02", "2025-06-03"]

    f2 = tmp_path / "synthetic_curvilinear.nc"
    LON, LAT = np.meshgrid(lon, lat)
    with netCDF4.Dataset(f2, "w") as nc:
        nc.setncattr("title", SYNTHETIC)
        for d, n in (("Time", None), ("south_north", 11), ("west_east", 21)):
            nc.createDimension(d, n)
        t = nc.createVariable("Time", "f8", ("Time",))
        t.units = "hours since 2025-06-01 00:00:00"
        t[:] = np.arange(24)
        for name, arr in (("XLAT", LAT), ("XLONG", LON)):
            nc.createVariable(name, "f4", ("south_north", "west_east"))[:] = arr
        v = nc.createVariable("PM2_5", "f4", ("Time", "south_north", "west_east"))
        v.units = "ug m^-3"
        for h in range(24):
            v[h] = LAT
    g2 = GridSeries(f2)
    assert g2.report()["grid"]["kind"].startswith("curvilinear")
    out = g2.sample_points([32.52, 40.0], [-97.01, -97.0])
    assert out["value"][0] == pytest.approx(32.5, abs=1e-4) and not out["inside_grid"][1]


def test_clear_errors(tmp_path):
    f = tmp_path / "synthetic_lcc_1km.nc"
    write_ioapi(f, hours=range(2), var="O3", units="ppmV")
    with pytest.raises(GridError, match="no PM2.5 variable"):
        GridSeries(f)
    with pytest.raises(GridError, match="units 'ppmV'"):      # refused unless asked for
        GridSeries(f, var="O3")
    g = GridSeries(f, var="O3", allow_unknown_units=True)
    assert not g.units_known and "not converted" in g.report()["units_out"]
    f2 = tmp_path / "synthetic_unknown_projection.nc"
    write_ioapi(f2, hours=range(2), attrs=dict(LCC, GDTYP=4))
    with pytest.raises(GridError, match="GDTYP=4"):
        GridSeries(f2)
    assert GridSeries(f2, crs="+proj=lcc +lat_1=33 +lat_2=45 +lon_0=-97 +lat_0=40 +a=6370000 +b=6370000").grid.nx == 40


def _cf_lcc(path, grid_mapping_attrs, times, time_units="hours since 2025-06-01 00:00:00", units="ug m-3", ndim=3):
    with netCDF4.Dataset(path, "w") as nc:
        nc.setncattr("title", SYNTHETIC)
        nc.createDimension("y", 5)
        nc.createDimension("x", 6)
        xv, yv = nc.createVariable("x", "f8", ("x",)), nc.createVariable("y", "f8", ("y",))
        xv.units = yv.units = "m"
        xv[:], yv[:] = -30000.0 + 1000.0 * np.arange(6), -820000.0 + 1000.0 * np.arange(5)
        gm = nc.createVariable("lambert", "i4")
        for k, v in grid_mapping_attrs.items():
            gm.setncattr(k, v)
        if ndim == 3:
            nc.createDimension("time", None)
            t = nc.createVariable("time", "f8", ("time",))
            t.units = time_units
            t[:] = np.asarray(times, float)
            v = nc.createVariable("PM25", "f4", ("time", "y", "x"))
            for i in range(len(times)):
                v[i] = 7.0
        else:
            v = nc.createVariable("PM25", "f4", ("y", "x"))
            v[:] = 7.0
        v.units, v.grid_mapping, v.long_name = units, "lambert", SYNTHETIC


LCC_CF = {"grid_mapping_name": "lambert_conformal_conic", "standard_parallel": [33.0, 45.0],
          "longitude_of_central_meridian": -97.0, "latitude_of_projection_origin": 40.0}


def test_a_projection_without_an_earth_shape_is_refused(tmp_path):
    f = tmp_path / "synthetic_cf_lcc_no_earth.nc"
    _cf_lcc(f, LCC_CF, range(24))
    with pytest.raises(GridError, match="no earth shape"):
        GridSeries(f)
    g = GridSeries(f, crs="+proj=lcc +lat_1=33 +lat_2=45 +lon_0=-97 +lat_0=40 +R=6370000")
    assert g.grid.nx == 6
    f2 = tmp_path / "synthetic_cf_lcc_sphere.nc"
    _cf_lcc(f2, dict(LCC_CF, earth_radius=6370000.0), range(24))
    x, y = pyproj.Transformer.from_crs(4326, GridSeries(f2).grid.crs, always_xy=True).transform(-97.0, 33.0)
    assert (x, y) == pytest.approx(lcc_by_hand(33.0, -97.0), abs=0.5)        # read on the sphere


def test_monthly_steps_and_a_missing_time_axis_are_refused(tmp_path):
    f = tmp_path / "synthetic_monthly.nc"
    _cf_lcc(f, dict(LCC_CF, earth_radius=6370000.0), [0, 31, 59, 90], time_units="days since 2025-01-01")
    with pytest.raises(GridError, match="steps of 7.. hours"):
        GridSeries(f)
    f2 = tmp_path / "synthetic_no_time.nc"
    _cf_lcc(f2, dict(LCC_CF, earth_radius=6370000.0), [], ndim=2)
    with pytest.raises(GridError, match="no time axis"):
        GridSeries(f2)
    f3 = tmp_path / "synthetic_daily.nc"
    _cf_lcc(f3, dict(LCC_CF, earth_radius=6370000.0), [0, 1, 2], time_units="days since 2025-01-01")
    assert GridSeries(f3).is_daily


def test_files_with_different_units_are_refused(tmp_path):
    a, b = tmp_path / "synthetic_a.nc", tmp_path / "synthetic_b.nc"
    _cf_lcc(a, dict(LCC_CF, earth_radius=6370000.0), range(24))
    _cf_lcc(b, dict(LCC_CF, earth_radius=6370000.0), range(24, 48), units="kg m-3")
    with pytest.raises(GridError, match="has units"):
        GridSeries([a, b])
