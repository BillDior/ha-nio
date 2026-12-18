"""Read-only vehicle-status WebSocket client for Home Assistant.

This mirrors the official Android app's dedicated vehicle message channel:
signed ``wss://icar.nio.com:4430/api/2/ws/vehicle/connect`` with the
vehicle-bound mTLS identity, followed by a ``vehicle_status`` subscription.
Incoming ``vehl_status`` frames are partial and are merged field-by-field into
the existing polling coordinator.
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .capture import app_ver_from_query
from .const import (
    CONF_QUERY,
    CONF_SIGN_SECRET,
    CONF_TOKEN,
    CONF_USER_AGENT,
    CONF_USER_GUID,
    CONF_VEHICLE_ID,
    DEFAULT_APP_VER,
    USER_AGENT,
)
from .coordinator import NioConfigEntry, NioDataUpdateCoordinator
from .nio_core.ws import (
    WS_STATUS_FIELDS,
    app_id_from_query,
    build_status_request,
    build_ws_connect_url,
    build_ws_headers,
    encode_json,
    extract_command_result,
    extract_status_event,
    merge_status_payloads,
    parse_ws_event,
)

_LOGGER = logging.getLogger(__name__)

WS_CONNECT_TIMEOUT_SECONDS = 15.0
WS_HEARTBEAT_SECONDS = 7.0
WS_BATCH_SECONDS = 1.0
WS_RECONNECT_INITIAL_SECONDS = 3.0
WS_RECONNECT_MAX_SECONDS = 60.0


def _safe_error(error: BaseException) -> str:
    """Return a credential-free error label suitable for logs/diagnostics."""
    if isinstance(error, aiohttp.WSServerHandshakeError):
        return f"handshake HTTP {error.status}"
    if isinstance(error, TimeoutError):
        return "connect timeout"
    return type(error).__name__


class NioRealtimeClient:
    """Maintain the read-only vehicle WebSocket and batch status merges."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NioConfigEntry,
        coordinator: NioDataUpdateCoordinator,
        *,
        ssl_context: ssl.SSLContext,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self._ssl_context = ssl_context
        self._session = async_get_clientsession(hass)
        self._task: asyncio.Task[None] | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._stopping = False
        self._connected = False
        self._connected_at_ms: int | None = None
        self._last_message_at_ms: int | None = None
        self._last_status_at_ms: int | None = None
        self._last_event_type: str | None = None
        self._last_error: str | None = None
        self._attempt_count = 0
        self._connect_count = 0
        self._status_frames = 0
        self._command_results = 0
        self._other_events = 0
        self._last_command_result: dict[str, Any] | None = None
        self._pending: dict[str, Any] = {}
        self._pending_event_type = "vehl_status"
        self._flush_handle: asyncio.TimerHandle | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    def diagnostics(self) -> dict[str, Any]:
        """Return credential-free realtime transport diagnostics."""
        return {
            "connected": self._connected,
            "connected_at_ms": self._connected_at_ms,
            "last_message_at_ms": self._last_message_at_ms,
            "last_status_at_ms": self._last_status_at_ms,
            "last_event_type": self._last_event_type,
            "last_error": self._last_error,
            "attempt_count": self._attempt_count,
            "connect_count": self._connect_count,
            "status_frames": self._status_frames,
            "command_results": self._command_results,
            "other_events": self._other_events,
            "pending_status_sections": sorted(self._pending),
            "last_command_result": deepcopy(self._last_command_result),
        }

    def _append_event(self, kind: str, **fields: Any) -> None:
        """Append privacy-preserving WS delivery metadata for verification."""
        try:
            target = Path(self.hass.config.path("nio_ws_events.jsonl"))
            with target.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(
                        {"time": int(time.time() * 1000), "kind": kind, **fields},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except Exception:  # noqa: BLE001 - diagnostics must never stop delivery
            _LOGGER.debug("Unable to append NIO WS diagnostic", exc_info=True)

    async def async_start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        if not self.entry.data.get(CONF_TOKEN):
            raise RuntimeError("NIO token unavailable for realtime WebSocket")
        if not self.entry.data.get(CONF_SIGN_SECRET):
            raise RuntimeError("NIO sign secret unavailable for realtime WebSocket")
        if not self.entry.data.get(CONF_VEHICLE_ID):
            raise RuntimeError("NIO vehicle id unavailable for realtime WebSocket")
        self._stopping = False
        # Long-running socket loop must be a background task; a regular task
        # makes Home Assistant bootstrap wait for the WebSocket to finish.
        self._task = self.hass.async_create_background_task(
            self._run_forever(), name="nio_realtime_ws"
        )

    async def async_stop(self) -> None:
        self._stopping = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._flush_pending()
        self._connected = False
        ws = self._ws
        self._ws = None
        if ws is not None:
            self._abort_ws(ws)

    def _abort_ws(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Close promptly; NIO's WS endpoint does not always answer close frames."""
        try:
            response = getattr(ws, "_response", None)
            connection = getattr(response, "connection", None)
            transport = getattr(connection, "transport", None)
            if transport is not None and not transport.is_closing():
                transport.close()
            elif response is not None:
                response.close()
        except Exception:  # noqa: BLE001 - best-effort teardown
            _LOGGER.debug("Unable to close NIO WS transport", exc_info=True)

    async def _run_forever(self) -> None:
        delay = WS_RECONNECT_INITIAL_SECONDS
        while not self._stopping:
            self._attempt_count += 1
            previous_connects = self._connect_count
            connected = False
            try:
                await self._run_connection()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - reconnect on transport errors
                connected = self._connect_count > previous_connects
                if connected:
                    delay = WS_RECONNECT_INITIAL_SECONDS
                self._last_error = _safe_error(err)
                self._append_event("connection_error", error=self._last_error)
                _LOGGER.warning(
                    "NIO realtime WebSocket %s; reconnecting in %.0fs",
                    self._last_error,
                    delay,
                )
            else:
                connected = self._connect_count > previous_connects
                if connected:
                    delay = WS_RECONNECT_INITIAL_SECONDS
            finally:
                self._connected = False
                self._ws = None
            if self._stopping:
                break
            await asyncio.sleep(delay)
            if not connected:
                delay = min(delay * 2, WS_RECONNECT_MAX_SECONDS)

    async def _run_connection(self) -> None:
        data = self.entry.data
        token = data[CONF_TOKEN]
        query = data[CONF_QUERY]
        vehicle_id = data[CONF_VEHICLE_ID]
        url = build_ws_connect_url(
            vehicle_id=vehicle_id,
            query=query,
            sign_secret=data[CONF_SIGN_SECRET],
            token=token,
            timestamp=time.time(),
        )
        app_ver = app_ver_from_query(query) or DEFAULT_APP_VER
        user_agent = data.get(CONF_USER_AGENT) or USER_AGENT.format(app_ver=app_ver)
        headers = build_ws_headers(
            token=token,
            query=query,
            user_agent=user_agent,
            user_guid=data.get(CONF_USER_GUID, ""),
        )

        # aiohttp accepts the app's wss:// URL directly. Convert only the
        # transport spelling because aiohttp applies SSL to https:// URLs.
        aiohttp_url = "https://" + url.removeprefix("wss://")
        async with asyncio.timeout(WS_CONNECT_TIMEOUT_SECONDS):
            ws = await self._session.ws_connect(
                aiohttp_url,
                headers=headers,
                ssl=self._ssl_context,
                autoping=True,
                heartbeat=WS_HEARTBEAT_SECONDS,
            )
        self._ws = ws
        try:
            session_key = ws._response.headers.get("session-key")
            if not session_key:
                raise RuntimeError("websocket handshake omitted session-key")

            now_ms = int(time.time() * 1000)
            self._connected = True
            self._connect_count += 1
            self._connected_at_ms = now_ms
            self._last_error = None
            self._append_event(
                "connect",
                status_field_count=len(WS_STATUS_FIELDS),
                session_key_present=True,
            )
            _LOGGER.info(
                "NIO realtime WebSocket connected for vehicle ...%s",
                vehicle_id[-4:],
            )

            request = build_status_request(
                vehicle_id=vehicle_id,
                session_key=session_key,
                app_id=app_id_from_query(query),
            )
            await ws.send_str(encode_json(request))
            self._append_event(
                "status_subscribe",
                action="vehicle_status",
                field_count=len(WS_STATUS_FIELDS),
            )

            while not self._stopping:
                message = await ws.receive()
                if message.type == aiohttp.WSMsgType.TEXT:
                    self._handle_text(message.data)
                elif message.type == aiohttp.WSMsgType.BINARY:
                    self._other_events += 1
                elif message.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSING,
                    aiohttp.WSMsgType.CLOSED,
                ):
                    self._append_event("disconnect", code=ws.close_code)
                    return
                elif message.type == aiohttp.WSMsgType.ERROR:
                    raise RuntimeError("websocket receive error")
                # PING/PONG frames are handled by aiohttp autoping.
        finally:
            self._connected = False
            self._flush_pending()
            self._ws = None
            self._abort_ws(ws)

    def _handle_text(self, raw: str) -> None:
        event = parse_ws_event(raw)
        now_ms = int(time.time() * 1000)
        self._last_message_at_ms = now_ms
        if event is None:
            self._last_error = "invalid JSON event"
            _LOGGER.warning("NIO realtime WebSocket sent malformed JSON (%d bytes)", len(raw))
            return

        event_type = str(event.get("event_type") or "")
        self._last_event_type = event_type or None
        if event_type == "vehl_status":
            payload = extract_status_event(
                event, expected_vehicle_id=self.entry.data[CONF_VEHICLE_ID]
            )
            if payload is None:
                self._other_events += 1
                _LOGGER.debug("Ignoring empty or foreign NIO vehl_status event")
                return
            self._status_frames += 1
            self._last_status_at_ms = now_ms
            self._append_event(
                "status",
                sections=sorted(payload),
                bytes=len(raw),
            )
            self._queue_status(payload, "vehl_status")
            return

        if event_type == "cmd_result":
            result = extract_command_result(event)
            if result is None:
                self._other_events += 1
                return
            self._command_results += 1
            status_payload = result.pop("status_payload")
            self._last_command_result = {**result, "received_at_ms": now_ms}
            if result["ok"]:
                _LOGGER.info(
                    "NIO command result over WebSocket: %s succeeded",
                    result["command_type"] or "unknown",
                )
            else:
                _LOGGER.warning(
                    "NIO command result over WebSocket: %s reported failure (%s); "
                    "awaiting telemetry confirmation",
                    result["command_type"] or "unknown",
                    result["fail_reason"] or result["status"] or "unknown reason",
                )
            self._append_event(
                "cmd_result",
                command_type=result["command_type"],
                ok=result["ok"],
                status=result["status"],
                fail_reason=result["fail_reason"],
                status_sections=sorted(status_payload),
            )
            if status_payload:
                self._queue_status(status_payload, "cmd_result")
            return

        if event_type == "action_http_response":
            self._other_events += 1
            event_data = event.get("event_data") or {}
            result_code = event_data.get("result_code")
            action = event.get("action") or event_data.get("action")
            if action == "vehicle_status":
                if result_code == "success":
                    self._append_event("status_ack", result_code=result_code)
                    _LOGGER.debug("NIO vehicle_status subscription acknowledged")
                else:
                    _LOGGER.warning(
                        "NIO vehicle_status subscription rejected: %s", result_code
                    )
            return

        self._other_events += 1
        _LOGGER.debug("NIO realtime WebSocket event ignored: %s", event_type or "<none>")

    def _queue_status(self, payload: dict[str, Any], event_type: str) -> None:
        self._pending = merge_status_payloads(self._pending, payload)
        self._pending_event_type = event_type
        if self._flush_handle is None:
            self._flush_handle = self.hass.loop.call_later(
                WS_BATCH_SECONDS, self._flush_pending
            )

    def _flush_pending(self) -> None:
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        if not self._pending:
            return
        pending = self._pending
        event_type = self._pending_event_type
        self._pending = {}
        self._pending_event_type = "vehl_status"
        self.coordinator.async_apply_live_status(
            pending,
            push_at_ms=int(time.time() * 1000),
            event_type=event_type,
        )
