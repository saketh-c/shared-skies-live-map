"""Shared Skies Alerts: hourly PM2.5 alerts by ZIP code for Dallas County.

The package is split so the web service stays light: `alerts.api` (mounted by
backend/main.py) imports only the database, crypto and email modules. Model
code (`alerts.features`, `alerts.train`, `alerts.run_hourly`) runs offline and
in the GitHub Actions job, never inside the Render web service.
"""
