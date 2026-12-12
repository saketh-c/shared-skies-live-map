"""EPA AirNow hourly PM2.5: the rolling monitor store, its refresh, and the 24-hour means the map calibration uses."""

import asyncio
from datetime import datetime, timezone

from backend import config, snapshots
from backend.config import AIRNOW_REFRESH_TIMEOUT_S


# EPA AirNow hourly PM2.5 (backend/airnow.py): a rolling store of hourly files,
# refreshed before each Texas compute; its 24-hour monitor means drive the map
# calibration. Replaced by the snapshot hydrate at startup.
_airnow_store = None


def hydrate(now: datetime) -> None:
    """The AirNow hourly store from the last snapshot."""
    global _airnow_store
    # AirNow hourly store: hours past the 30-hour window are ignored and then
    # pruned, so an old snapshot only saves re-downloading the sites file.
    from backend.airnow import AirNowStore
    airnow_snap = snapshots.load(config.AIRNOW_SNAPSHOT_PATH)
    if airnow_snap:
        _airnow_store = AirNowStore.from_snapshot(airnow_snap)
        print(f"Loaded AirNow snapshot ({len(_airnow_store.sites)} sites, "
              f"{len(_airnow_store.hours)} hours)")


def get_airnow_store():
    global _airnow_store
    if _airnow_store is None:
        from backend.airnow import AirNowStore
        _airnow_store = AirNowStore()
    return _airnow_store


def current_airnow_means(now: datetime) -> dict | None:
    """This cycle's AirNow 24-hour monitor means, or None when the store has no
    usable window (too few monitors, or the newest full window is too old).
    Only regulatory monitors (numeric AQS ids) are kept: the calibration was
    backtested on AQS data, which never includes the temporary US Forest
    Service smoke monitors (ids like MMFS...) that AirNow lists during fires."""
    m = get_airnow_store().latest_means(now)
    if not m.get("usable"):
        if m.get("reason"):
            print(f"[airnow] no usable 24-hour window: {m['reason']}")
        return None
    return {**m, "monitors": [mon for mon in m.get("monitors") or []
                              if str(mon.get("id", "")).isdigit()]}


async def refresh_airnow() -> None:
    """Bring the AirNow hourly store up to date (bounded by
    AIRNOW_REFRESH_TIMEOUT_S; never raises) and snapshot it when it changed."""
    store = get_airnow_store()
    try:
        summary = await asyncio.wait_for(store.refresh(datetime.now(timezone.utc)),
                                         timeout=AIRNOW_REFRESH_TIMEOUT_S)
    except asyncio.TimeoutError:
        print(f"[airnow] refresh timed out after {AIRNOW_REFRESH_TIMEOUT_S} s; "
              f"computing with {len(store.hours)} stored hours")
        return
    except Exception as e:
        print(f"[airnow] refresh raised: {type(e).__name__}: {e}")
        return
    fetched = len(summary.get("fetched", [])) + len(summary.get("refetched", []))
    print(f"[airnow] refresh: {fetched} hourly files, {summary.get('bytes', 0)/1e6:.1f} MB, "
          f"{summary.get('hours_stored', 0)} hours stored, {summary.get('seconds', 0)} s"
          + (f"; errors: {summary['errors'][:3]}" if summary.get("errors") else ""))
    if summary.get("changed"):
        await snapshots.save_async(config.AIRNOW_SNAPSHOT_PATH, store.to_snapshot())
