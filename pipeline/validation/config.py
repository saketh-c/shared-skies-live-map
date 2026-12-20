"""Constants shared by the validation harness. Nothing here is fitted to data."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PIPE = os.path.join(ROOT, "pipeline")
TABLE_V4 = os.path.join(PIPE, "training_table_v4.parquet")
RESULTS = os.path.join(ROOT, "docs", "validation", "results")
PRED_CACHE = os.path.join(PIPE, "data_pull_cache", "validation_preds")   # not committed

PM25_TRAIN_CAP = 75.0        # production: rows above this are not targets, but stay neighbours
RADII_KM = (25, 50, 100)     # production neighbour radii
BUFFERS_KM = (0, 5, 10, 25, 50, 100, 150)
N_BLOCKS = 10                # spatial blocks (k-means on sensor coordinates)
N_SITE_FOLDS = 10            # random sensor folds for the leave-sensors-out diagnostic
TRAIN_LAST_YEAR = 2024       # year split: train through this year, test after it
N_BOOT = 1000
HIGH_DAY = (17.0, 35.0)      # the map's top band, and the EPA 24-hour standard (ug/m3)
MIN_SITE_DAYS = 30           # a site needs this many scored days to enter the site-mean ranking

# Sensor screening, the production rule (pipeline/03_train_enhanced.py). Each
# sensor is judged on its own readings against these fixed numbers, so nothing
# about one sensor's screening depends on another sensor or on a fold.
QC_MIN_STD = 1.0
QC_MAX_MEDIAN = 15.0
QC_MIN_DAYS = 200

# City transfer: sensors within radius_km of the centre are held out together.
# DFW is the audit's definition; Austin and San Antonio are 120 km apart, so
# they get a smaller radius to stay disjoint.
CITIES = {
    "DFW": (32.80, -97.00, 90.0),
    "Houston": (29.76, -95.37, 90.0),
    "Austin": (30.27, -97.74, 50.0),
    "San Antonio": (29.42, -98.49, 50.0),
}
CITY_TRAIN_BUFFER_KM = 100.0

# Same five points as backend/model.py TX_COAST_POINTS (a test checks they match).
TX_COAST_POINTS = [(25.97, -97.50), (27.80, -97.40), (28.93, -95.97), (29.30, -94.79), (29.70, -93.90)]

NEIGHBOR_FEATURES = ["nbr_pm25_25km", "nbr_count_25km", "nbr_pm25_50km", "nbr_count_50km",
                     "nbr_std_50km", "nbr_pm25_100km", "nbr_count_100km"]
# The production model's 30 inputs, in production order.
FEATURES = [
    "humidity", "temperature", "pressure", "wind_speed", "precipitation",
    "latitude", "longitude", "dist_to_nearest_sensor", "dist_to_coast",
    *NEIGHBOR_FEATURES,
    "hms_smoke", "aod", "cams_pm25",
    "month", "dow", "day_of_year", "month_sin", "month_cos", "dow_sin", "dow_cos",
    "doy_sin", "doy_cos", "temp_x_humidity", "wind_x_temp",
]
# Never model inputs. The harness refuses a feature list that contains one.
FORBIDDEN_FEATURES = {
    "ejf_score", "pct_people_of_color", "pct_low_income", "pct_ling_isolated",
    "traffic_proximity", "superfund_proximity", "rmp_proximity", "diesel_pm_proximity",
    "POPULATION", "population", "GEOID", "sensor_id", "pm25",
}
# Allowed only in the labelled, information-only ablation of Phase 3.
EJ_PHYSICAL = ["traffic_proximity", "superfund_proximity", "rmp_proximity", "diesel_pm_proximity"]
