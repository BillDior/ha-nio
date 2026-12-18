"""DataUpdateCoordinator with NIO-friendly adaptive polling.

Replaces the old "NIO: 车辆数据动态刷新" automation: poll fast while driving,
slower in the daytime, slowest overnight. The private API rate-limits (and may
even invalidate the token) if hammered, so the cadence is deliberately gentle.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import NioApiClient, NioApiError, NioAuthError, NioRateLimitError, NioSignError
from .nio_core.models import VehicleSnapshot
from .nio_core.ws import merge_status_payloads, merge_ws_status, preserve_live_on_poll
from .const import (
    DEFAULT_DAY_END,
    DEFAULT_DAY_START,
    DEFAULT_INTERVAL_DAY,
    DEFAULT_INTERVAL_DRIVING,
    DEFAULT_INTERVAL_NIGHT,
    DOMAIN,
    OPT_DAY_END,
    OPT_DAY_START,
    OPT_INTERVAL_DAY,
    OPT_INTERVAL_DRIVING,
    OPT_INTERVAL_NIGHT,
    READ_ONLY_MODE,
    VEHICLE_STATE_DRIVING,
)

if TYPE_CHECKING:
    from .orders_coordinator import NioOrdersCoordinator
    from .history_coordinator import NioHistoryCoordinator
    from .checkin_coordinator import NioCheckinCoordinator
    from .realtime import NioRealtimeClient

_LOGGER = logging.getLogger(__name__)

type NioConfigEntry = ConfigEntry[NioRuntimeData]


class NioDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls vehicle status and adapts the interval to vehicle state."""

    config_entry: NioConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NioConfigEntry,
        client: NioApiClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=self._opt(entry, OPT_INTERVAL_DAY, DEFAULT_INTERVAL_DAY)),
        )
        self.client = client
        self._expiry_notified = False
        # Wall-clock receipt/update times of sections delivered over the
        # realtime WebSocket. Used to keep an in-flight REST response from
        # overwriting a newer pushed change.
        self._live_section_times: dict[str, int] = {}
        self._live_updated_at: int = 0

    @staticmethod
    def _opt(entry: ConfigEntry, key: str, default: int) -> int:
        return int(entry.options.get(key, default))

    async def _async_update_data(self) -> dict[str, Any]:
        request_started_ms = int(time.time() * 1000)
        try:
            data = await self.client.async_get_status()
        except NioRateLimitError as err:
            self.update_interval = timedelta(seconds=err.retry_after)
            raise UpdateFailed("NIO requests paused after rate limiting") from err
        except NioSignError as err:
            # Not a token problem — the captured request stopped matching (app
            # likely updated). Surface a reauth so the user re-pastes a fresh
            # capture rather than chasing a phantom "token rejected".
            raise ConfigEntryAuthFailed(
                "NIO signature rejected — re-sniff a current status request "
                "(the app's app_ver/fields may have changed)"
            ) from err
        except NioAuthError as err:
            raise ConfigEntryAuthFailed(
                "NIO token rejected — re-sniff a fresh token from the app"
            ) from err
        except NioApiError as err:
            self.update_interval = min(
                timedelta(hours=4),
                max(timedelta(minutes=30), self.update_interval * 2),
            )
            raise UpdateFailed(str(err)) from err

        snapshot = VehicleSnapshot.from_data(data, received_at=dt_util.utcnow())
        combined = preserve_live_on_poll(
            snapshot.data,
            self.data,
            live_section_times=self._live_section_times,
            request_started_ms=request_started_ms,
        )
        self.update_interval = self._next_interval(data)
        self._check_token_expiry()
        _LOGGER.debug("Next NIO poll in %s", self.update_interval)
        result = {**combined, "_nio_fetched_at": int(snapshot.received_at.timestamp() * 1000),
                "_nio_response_time_ms": self.client.last_response_time_ms,
                "_nio_controls_enabled": False if READ_ONLY_MODE else bool(self.config_entry.options.get("controls_enabled", False)),
                "_nio_tyre_min": self.config_entry.options.get("tyre_min_bar", 0),
                "_nio_tyre_max": self.config_entry.options.get("tyre_max_bar", 0),
                "_nio_access_expires_at": self.config_entry.data.get("access_expires_at"),
                "_nio_refresh_expires_at": self.config_entry.data.get("refresh_expires_at")}
        if self._live_updated_at:
            result["_nio_push_at"] = self._live_updated_at
        return result

    @callback
    def async_apply_live_status(
        self,
        status: Mapping[str, Any],
        *,
        push_at_ms: int,
        event_type: str = "vehl_status",
    ) -> None:
        """Merge a pushed/partial status snapshot and notify HA listeners."""
        payload = merge_status_payloads({}, status)
        if not payload:
            return
        for section in payload:
            self._live_section_times[section] = push_at_ms
        self._live_updated_at = max(self._live_updated_at, push_at_ms)
        self.async_set_updated_data(
            merge_ws_status(
                self.data or {},
                payload,
                push_at_ms=push_at_ms,
                event_type=event_type,
            )
        )

    def _check_token_expiry(self) -> None:
        """Warn ahead of access-token expiry so the user can reauthenticate in time.

        NIO's consumer API has no silent refresh: the access token lives ~30 days
        and renewal is an SMS re-login. Surface a repair issue + one notification
        when expiry is within 3 days; the existing reauth flow handles the rest.
        """
        expires = self.config_entry.data.get("access_expires_at")
        issue_id = f"token_expiring_{self.config_entry.entry_id}"
        if not expires:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ts = expires / 1000 if expires > 1e12 else expires
        days_left = (ts - time.time()) / 86400
        if days_left > 3:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            self._expiry_notified = False
            return
        days = max(0, int(days_left))
        ir.async_create_issue(
            self.hass, DOMAIN, issue_id,
            is_fixable=False, severity=ir.IssueSeverity.WARNING,
            translation_key="token_expiring",
            translation_placeholders={"days": str(days)},
        )
        if not self._expiry_notified:
            self._expiry_notified = True
            self.hass.components.persistent_notification.async_create(
                self.hass,
                f"NIO access token expires in {days} day(s). Reauthenticate the NIO "
                "integration (Settings → Devices & services → NIO → ⋮ → Reauthenticate) "
                "to renew via SMS before polling stops.",
                title="NIO token expiring", notification_id=issue_id,
            )

    def _next_interval(self, data: dict[str, Any]) -> timedelta:
        entry = self.config_entry
        vehicle_state = (data.get("exterior_status") or {}).get("vehicle_state")
        if vehicle_state == VEHICLE_STATE_DRIVING:
            minutes = self._opt(entry, OPT_INTERVAL_DRIVING, DEFAULT_INTERVAL_DRIVING)
        else:
            now = dt_util.now()
            day_start = self._opt(entry, OPT_DAY_START, DEFAULT_DAY_START)
            day_end = self._opt(entry, OPT_DAY_END, DEFAULT_DAY_END)
            if day_start <= now.hour < day_end:
                minutes = self._opt(entry, OPT_INTERVAL_DAY, DEFAULT_INTERVAL_DAY)
            else:
                minutes = self._opt(entry, OPT_INTERVAL_NIGHT, DEFAULT_INTERVAL_NIGHT)
        return timedelta(minutes=minutes)


@dataclass
class NioRuntimeData:
    """The per-vehicle coordinators stored on the config entry.

    ``status`` is the fast adaptive vehicle-status poller; ``orders`` is the slow
    service-order (billing) coordinator with its own ledger and backfill.
    """

    status: NioDataUpdateCoordinator
    orders: NioOrdersCoordinator
    history: NioHistoryCoordinator
    checkin: NioCheckinCoordinator
    realtime: NioRealtimeClient | None = None
