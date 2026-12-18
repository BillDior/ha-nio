"""Slow, separate coordinator for NIO service orders (billing).

Deliberately apart from the status coordinator: different gateway, far lower
cadence (orders change ~weekly), and a one-time throttled backfill of the full
history. The ledger (keyed by ``orderNo``) is persisted to ``.storage`` so the
backfill resumes across restarts and steady-state only refetches the most
recent few — which doubles as catching *changed* old orders (e.g. unpaid →
paid, or → cancelled), since orders are upserted, not appended.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import orders as orders_logic
from .api import NioApiError, NioAuthError, NioOrdersClient, NioRateLimitError
from .const import (
    BACKFILL_PAGE_GAP,
    CONF_VEHICLE_ID,
    DEFAULT_DEBUG,
    DEFAULT_INTERVAL_ORDERS,
    DOMAIN,
    OPT_DEBUG,
    OPT_INTERVAL_ORDERS,
    ORDERS_PAGE_SIZE,
    ORDERS_STORAGE_VERSION,
)
from .coordinator import NioConfigEntry
from .orders_statistics import async_import_swap_statistics

_LOGGER = logging.getLogger(__name__)

SYNC_IDLE = "idle"
SYNC_BACKFILLING = "backfilling"
SYNC_UP_TO_DATE = "up_to_date"


class NioOrdersCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches service orders, persists a ledger, and backfills statistics."""

    config_entry: NioConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NioConfigEntry,
        client: NioOrdersClient,
    ) -> None:
        hours = int(entry.options.get(OPT_INTERVAL_ORDERS, DEFAULT_INTERVAL_ORDERS))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_orders",
            update_interval=timedelta(hours=hours),
        )
        self.client = client
        self._enabled = bool(entry.options.get("orders_enabled", False))
        self._backfill_enabled = bool(entry.options.get("orders_backfill", False))
        self._last_sync_time: int | None = None
        self._last_page_fetch: int | None = None
        self._vehicle_id = entry.data[CONF_VEHICLE_ID]
        # Re-read on every reload; an options change reloads the entry.
        self._debug = bool(entry.options.get(OPT_DEBUG, DEFAULT_DEBUG))
        self._store: Store = Store(
            hass, ORDERS_STORAGE_VERSION, f"{DOMAIN}_orders_{entry.entry_id}"
        )
        self._ledger: dict[str, dict] = {}
        self._backfill_complete = False
        self._backfill_offset = 0
        self._backfill_cursor: dict | None = None
        self._backfill_stalled = False
        self._last_page_ids: list[str] = []
        self._backfill_task: asyncio.Task | None = None
        self.sync_status = SYNC_IDLE

    async def async_setup(self) -> None:
        """Load the persisted ledger and kick off backfill if needed.

        Never blocks on the network: the steady-state/backfill fetches run
        afterwards, so a flaky orders gateway can't hold up the integration.
        """
        if not self._enabled:
            self.update_interval = None
            self.async_set_updated_data(self._snapshot())
            return
        stored = await self._store.async_load()
        if stored:
            self._ledger = stored.get("ledger") or {}
            self._backfill_complete = bool(stored.get("backfill_complete"))
            self._backfill_offset = int(stored.get("backfill_offset") or 0)
            self._last_sync_time = stored.get("last_sync_time")
            self._last_page_fetch = stored.get("last_page_fetch") or (_now_ms() if self._backfill_offset else None)
            self._backfill_cursor = stored.get("backfill_cursor")
            self._backfill_stalled = bool(stored.get("backfill_stalled"))
            self._last_page_ids = stored.get("last_page_ids") or []
            if self._backfill_offset and not self._backfill_cursor:
                self._backfill_offset = 0
        if self._backfill_complete or self._last_sync_time is not None:
            self.sync_status = SYNC_UP_TO_DATE
        self.async_set_updated_data(self._snapshot())
        if self._backfill_enabled and not self._backfill_complete:
            self._start_backfill()
        elif self._last_sync_time is None:
            await self.async_refresh()

    def _snapshot(self) -> dict[str, Any]:
        if not self._enabled or (not self._ledger and self._last_sync_time is None):
            return {"sync_status": SYNC_IDLE, "orders_enabled": self._enabled,
                    "orders_coverage": "unknown", "order_total": None, "orders_last_sync": None}
        snap = orders_logic.aggregate(
            self._ledger, now_ms=_now_ms(), include_debug=self._debug
        )
        snap["sync_status"] = self.sync_status
        snap["order_total"] = len(self._ledger)
        snap["orders_enabled"] = self._enabled
        snap["orders_coverage"] = "complete" if self._backfill_complete else "recent"
        snap["orders_last_sync"] = self._last_sync_time
        snap["backfill_stalled"] = self._backfill_stalled
        return snap

    def orders_response(self, include_cancelled: bool = True) -> dict[str, Any]:
        """Full ledger + summary for the get_service_orders service / card popup."""
        result = orders_logic.build_orders_response(
            self._ledger, _now_ms(), include_cancelled=include_cancelled,
            include_debug=self._debug,
        )
        result["coverage"] = "complete" if self._backfill_complete else "recent"
        result["enabled"] = self._enabled
        result["last_sync_time"] = self._last_sync_time
        return result

    async def async_inject_debug_order(self, raw: dict) -> dict:
        """Inject a debug order (developer-only): normalize, flag, persist.

        Flagged ``debug`` so it is hidden + uncounted unless debug mode is on,
        and never enters long-term statistics. createTime defaults to now so the
        sample lands in the current month.
        """
        order = orders_logic.normalize_order(raw)
        order["debug"] = True
        if not order.get("createTime"):
            order["createTime"] = _now_ms()
        if not order.get("orderNo"):
            order["orderNo"] = f"DEBUG{_now_ms()}"
        self._ledger[order["orderNo"]] = order
        await self._persist()
        self.async_set_updated_data(self._snapshot())
        return order

    async def async_clear_debug_orders(self) -> int:
        """Remove every debug-flagged order. Returns how many were removed."""
        removed = [k for k, o in self._ledger.items() if orders_logic.is_debug(o)]
        for key in removed:
            del self._ledger[key]
        if removed:
            await self._persist()
            self.async_set_updated_data(self._snapshot())
        return len(removed)

    def diagnostics(self) -> dict[str, Any]:
        """Raw state for the config-entry diagnostics download (redacted there)."""
        return {
            "debug": self._debug,
            "sync_status": self.sync_status,
            "backfill_complete": self._backfill_complete,
            "backfill_offset": self._backfill_offset,
            "ledger_size": len(self._ledger),
            "backfill_stalled": self._backfill_stalled,
            "cursor_present": self._backfill_cursor is not None,
            "last_response": self.client.last_response,
            "ledger": list(self._ledger.values()),
        }

    async def _persist(self) -> None:
        await self._store.async_save(
            {
                "ledger": self._ledger,
                "backfill_complete": self._backfill_complete,
                "backfill_offset": self._backfill_offset,
                "last_sync_time": self._last_sync_time,
                "last_page_fetch": self._last_page_fetch,
                "backfill_cursor": self._backfill_cursor,
                "backfill_stalled": self._backfill_stalled,
                "last_page_ids": self._last_page_ids,
            }
        )

    def _import_statistics(self, since_ms: int | None = None) -> None:
        points = orders_logic.build_stat_points(self._ledger, since_ms=since_ms)
        async_import_swap_statistics(self.hass, self._vehicle_id, points)

    def _start_backfill(self) -> None:
        if self._backfill_stalled:
            return
        if self._backfill_task and not self._backfill_task.done():
            return
        self.sync_status = SYNC_BACKFILLING
        self._backfill_task = self.config_entry.async_create_background_task(
            self.hass, self._run_backfill(), name=f"{DOMAIN}_orders_backfill"
        )

    async def _run_backfill(self) -> None:
        """Page through *all* history (50/page, a gap between pages).

        Resumable: the offset is persisted after each page, so a restart resumes
        from there. Statistics are imported only on completion — the cumulative
        sums need the oldest orders, which arrive on the last pages.
        """
        try:
            while True:
                if self._last_page_fetch is not None:
                    delay = BACKFILL_PAGE_GAP - (_now_ms() - self._last_page_fetch) / 1000
                    if delay > 0:
                        await asyncio.sleep(delay)
                orders, has_more = await self.client.async_fetch_page(
                    offset=self._backfill_offset, limit=ORDERS_PAGE_SIZE, cursor=self._backfill_cursor
                )
                self._last_page_fetch = _now_ms()
                page_ids = sorted(str(order.get("orderNo")) for order in orders)
                next_cursor = self.client.last_cursor
                if has_more and (not next_cursor or next_cursor == self._backfill_cursor or page_ids == self._last_page_ids):
                    self._backfill_stalled = True
                    self.sync_status = SYNC_IDLE
                    await self._persist()
                    self.async_set_updated_data(self._snapshot())
                    return
                self._backfill_cursor = next_cursor
                self._last_page_ids = page_ids
                if orders:
                    self._ledger, _ = orders_logic.merge_into_ledger(
                        self._ledger, [order for order in orders
                                       if order.get("vehicleId") == self._vehicle_id]
                    )
                    self._backfill_offset += len(orders)
                    await self._persist()
                    self.async_set_updated_data(self._snapshot())
                if not has_more or not orders:
                    break
        except (NioAuthError, NioApiError) as err:
            # Non-fatal: pause and leave backfill incomplete. The shared token is
            # also used by the status coordinator, which raises the reauth; on
            # entry reload async_setup re-kicks this from the persisted offset.
            self.sync_status = SYNC_IDLE
            _LOGGER.warning("NIO orders backfill paused: %s", err)
            return

        self._backfill_complete = True
        self._last_sync_time = _now_ms()
        self.sync_status = SYNC_UP_TO_DATE
        await self._persist()
        self._import_statistics()  # full series now that history is complete
        self.async_set_updated_data(self._snapshot())
        _LOGGER.info("NIO orders backfill complete: %d orders", len(self._ledger))

    async def _async_update_data(self) -> dict[str, Any]:
        """Steady-state tick (12h / manual button): refresh the recent window."""
        if not self._enabled:
            return self._snapshot()
        if self._backfill_enabled and not self._backfill_complete:
            # Backfill owns fetching until history is in, so don't double up — but
            # resume it if a transient (non-auth) error stalled it. _start_backfill
            # is idempotent (a no-op while the task is still running); this also
            # lets the manual "refresh orders" button un-stick a paused backfill.
            self._start_backfill()
            return self._snapshot()
        try:
            recent = await self.client.async_fetch_recent()
        except NioRateLimitError as err:
            self.update_interval = timedelta(seconds=err.retry_after)
            raise UpdateFailed("NIO orders paused after rate limiting") from err
        except NioAuthError as err:
            raise ConfigEntryAuthFailed("NIO token rejected (orders)") from err
        except NioApiError as err:
            raise UpdateFailed(str(err)) from err

        self._ledger, dirty_since = orders_logic.merge_into_ledger(
            self._ledger, [order for order in recent if order.get("vehicleId") == self._vehicle_id]
        )
        self.sync_status = SYNC_UP_TO_DATE
        self._last_sync_time = _now_ms()
        await self._persist()
        if dirty_since is not None and self._backfill_complete:
            self._import_statistics(since_ms=dirty_since)
        return self._snapshot()


def _now_ms() -> int:
    return int(dt_util.utcnow().timestamp() * 1000)
