from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import NioApiError
from .const import CHECKIN_ENABLED, READ_ONLY_MODE

_LOGGER = logging.getLogger(__name__)


class NioCheckinCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass, entry, client):
        super().__init__(hass, _LOGGER, name="nio_checkin", config_entry=entry,
                         update_interval=timedelta(hours=1))
        self.client = client
        self.enabled = CHECKIN_ENABLED and not READ_ONLY_MODE and bool(entry.options.get("checkin_enabled", False))
        self._store = Store(hass, 1, f"nio_checkin_{entry.entry_id}")
        self._attempt_day = None
        self._last = {}
        self._lock = asyncio.Lock()

    async def async_setup(self):
        stored = await self._store.async_load()
        if stored:
            self._attempt_day = stored.get("attempt_day")
            self._last = stored.get("last") or {}
        self.async_set_updated_data(self._snapshot())
        self.config_entry.async_on_unload(self.async_add_listener(lambda: None))

    def _snapshot(self):
        today = dt_util.now().date().isoformat()
        return {**self._last, "checkin_enabled": self.enabled, "checkin_attempt_day": self._attempt_day,
                "checked_in_today": self._last.get("checked_in") if self._attempt_day == today else None}

    async def async_checkin_once(self):
        if READ_ONLY_MODE or not CHECKIN_ENABLED:
            raise NioApiError("Check-in is disabled in this deployment")
        if not self.enabled:
            raise NioApiError("Checkin is disabled")
        async with self._lock:
            today = dt_util.now().date().isoformat()
            if self._attempt_day == today:
                return self._snapshot()
            self._attempt_day = today
            await self._store.async_save({"attempt_day": today, "last": self._last})
            try:
                self._last = await self.client.async_checkin()
                self._last["checkin_status"] = "confirmed" if self._last.get("checked_in") else "unknown"
            except NioApiError:
                self._last = {"checkin_status": "failed", "checked_in": None}
                await self._store.async_save({"attempt_day": today, "last": self._last})
                self.async_set_updated_data(self._snapshot())
                raise
            await self._store.async_save({"attempt_day": today, "last": self._last})
            self.async_set_updated_data(self._snapshot())
            return self._snapshot()

    async def _async_update_data(self):
        if self.enabled and dt_util.now().hour >= 9:
            try:
                return await self.async_checkin_once()
            except NioApiError as err:
                raise UpdateFailed("Daily checkin failed; no automatic retry today") from err
        return self._snapshot()
