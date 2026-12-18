from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import NioApiError, NioAuthError, NioRateLimitError
from .nio_core.history import (
    MAX_JOURNEYS, MAX_POINTS, append_point, daily_history, driving_segments, history_summary,
    merge_journey, normalize_journey, telemetry_point,
)

_LOGGER = logging.getLogger(__name__)


class NioHistoryCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass, entry, status):
        self.status = status
        self._points: list[dict] = []
        self._journeys: list[dict] = []
        self._last_journey_fetch: float | None = None
        self._journey_error: str | None = None
        self._capacity = entry.options.get("battery_capacity_kwh") or None
        self._enabled = bool(entry.options.get("journeys_enabled", False))
        self._store = Store(hass, 1, f"nio_history_{entry.entry_id}")
        super().__init__(hass, _LOGGER, config_entry=entry, name="nio_history",
                         update_interval=timedelta(hours=1))

    async def async_setup(self) -> None:
        stored = await self._store.async_load()
        if stored:
            self._points = (stored.get("points") or [])[-MAX_POINTS:]
            self._journeys = (stored.get("journeys") or [])[-MAX_JOURNEYS:]
            self._last_journey_fetch = stored.get("last_journey_fetch")
        if self._record_status():
            self._store.async_delay_save(self._storage_data, 10)
        self.async_set_updated_data(self._summary())
        remove = self.status.async_add_listener(self._status_changed)
        self.config_entry.async_on_unload(remove)
        self.config_entry.async_on_unload(self.async_add_listener(lambda: None))
        if self._enabled and self._last_journey_fetch is None:
            await self.async_refresh()

    def _record_status(self) -> bool:
        if not self.status.last_update_success:
            return False
        return append_point(self._points, telemetry_point(self.status.data or {}))

    def _status_changed(self) -> None:
        if self._record_status():
            self._store.async_delay_save(self._storage_data, 10)
            self.async_set_updated_data(self._summary())

    def _storage_data(self) -> dict:
        return {"points": self._points, "journeys": self._journeys,
                "last_journey_fetch": self._last_journey_fetch}

    def _summary(self) -> dict:
        return history_summary(self._points, self._journeys, self._capacity,
                               dt_util.utcnow(), dt_util.DEFAULT_TIME_ZONE)

    async def _async_update_data(self) -> dict[str, Any]:
        self._record_status()
        if self._enabled and self.status.last_update_success:
            try:
                data = await self.status.client.async_get_journey()
            except NioRateLimitError as err:
                self.update_interval = timedelta(seconds=err.retry_after)
                self._journey_error = "rate_limited"
                raise UpdateFailed("Journey collection paused after rate limiting") from err
            except NioAuthError as err:
                self.update_interval = timedelta(days=1)
                self._journey_error = "authentication"
                raise UpdateFailed("Journey authentication rejected") from err
            except NioApiError as err:
                self.update_interval = timedelta(days=1)
                self._journey_error = "api_error"
                raise UpdateFailed("Journey query failed; collection paused for a day") from err
            raw = data.get("journey")
            merge_journey(self._journeys, normalize_journey(raw) if isinstance(raw, dict) else None)
            self._last_journey_fetch = dt_util.utcnow().timestamp()
            self._journey_error = None
            self.update_interval = timedelta(hours=1)
        await self._store.async_save(self._storage_data())
        return self._summary()

    def history_response(self) -> dict:
        summary = self._summary()
        summary.pop("latest_journey_time", None)
        return {"summary": summary, "points": self._points, "journeys": self._journeys,
                "segments": driving_segments(self._points, self._capacity),
                "journeys_enabled": self._enabled, "battery_capacity_kwh": self._capacity,
                "last_journey_fetch": self._last_journey_fetch, "journey_error": self._journey_error,
                "daily": daily_history(self._points, self._capacity, dt_util.DEFAULT_TIME_ZONE),
                "coverage": "observed_only"}

    def diagnostics(self) -> dict:
        return {"point_count": len(self._points), "journey_count": len(self._journeys),
                "journeys_enabled": self._enabled, "capacity_configured": self._capacity is not None,
                "last_journey_fetch": self._last_journey_fetch, "journey_error": self._journey_error}
