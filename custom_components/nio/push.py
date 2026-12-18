"""MQTT push client for real-time vehicle status (incl. navigation destination).

The REST status endpoint never returns ``navi_info``; the official app receives
it over an MQTT push channel. This module registers a dedicated push clientId
for HA (so it never fights the phone app over the same clientId), keeps a
read-only subscription to the vehicle inbox, and overlays pushed status
sections onto the polling coordinator.
"""

from __future__ import annotations

import json
import logging
import secrets
import ssl
import string
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import paho.mqtt.client as mqtt

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .capture import app_ver_from_query
from .const import CONF_PUSH_CLIENT_ID, CONF_QUERY, CONF_SIGN_SECRET, CONF_TOKEN, DEFAULT_APP_VER, PUSH_ACCOUNT_ID
from .coordinator import NioConfigEntry, NioDataUpdateCoordinator
from .nio_core.push import (
    PUSH_HOST,
    PUSH_PORT,
    build_bind_request,
    build_register_request,
    decode_nextev_message,
    extract_navi,
    merge_push_status,
    vehicle_status_from_message,
)

_LOGGER = logging.getLogger(__name__)


def _nonce() -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))


def _device_model(entry: NioConfigEntry) -> str:
    profile = entry.data.get("account_profile") or {}
    terminal = (profile.get("form") or {}).get("terminal")
    if isinstance(terminal, str):
        try:
            terminal = json.loads(terminal)
        except ValueError:
            terminal = None
    if isinstance(terminal, dict) and terminal.get("model"):
        return str(terminal["model"])
    return "V2309A"


class NioPushClient:
    """Read-only MQTT subscription overlaying pushed status on the coordinator."""

    def __init__(self, hass: HomeAssistant, entry: NioConfigEntry, coordinator: NioDataUpdateCoordinator) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self._client: mqtt.Client | None = None
        self._client_id: str | None = None

    def _append_event(self, kind: str, **fields: Any) -> None:
        """Write privacy-preserving delivery metadata for live push verification."""
        try:
            target = Path(self.hass.config.path("nio_push_events.jsonl"))
            with target.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"time": int(time.time() * 1000), "kind": kind, **fields}, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001 - diagnostics must never break MQTT delivery
            _LOGGER.debug("Unable to append NIO push diagnostic", exc_info=True)

    async def _async_register(self, account_id: str) -> str:
        """register_client + bind_client; returns the dedicated push clientId."""
        session = async_get_clientsession(self.hass)
        query = self.entry.data[CONF_QUERY]
        secret = self.entry.data.get(CONF_SIGN_SECRET, "")
        token = self.entry.data[CONF_TOKEN]
        device_id = dict(parse_qsl(query))["device_id"]
        app_ver = app_ver_from_query(query) or DEFAULT_APP_VER
        model = _device_model(self.entry)
        ts = int(time.time())

        url, _query, body = build_register_request(
            device_id=device_id, app_ver=app_ver, model=model, nonce=_nonce(), timestamp=ts, secret=secret,
        )
        async with session.post(url, data=body) as resp:
            payload = await resp.json(content_type=None)
        data = (payload or {}).get("data") or {}
        # NIO returns snake_case (client_id); accept both spellings across app builds.
        client_id = data.get("clientId") or data.get("client_id")
        if not client_id:
            raise RuntimeError(
                f"register_client returned no client id: result_code={(payload or {}).get('result_code')} "
                f"data_keys={sorted(data) if isinstance(data, dict) else []}"
            )

        url, _query, body, headers = build_bind_request(
            device_id=device_id, app_ver=app_ver, model=model, nonce=_nonce(), timestamp=int(time.time()),
            secret=secret, token=token, account_id=account_id, client_id=client_id,
        )
        async with session.post(url, data=body, headers=headers) as resp:
            payload = await resp.json(content_type=None)
        if (payload or {}).get("result_code") != "success":
            raise RuntimeError(
                f"bind_client failed: result_code={(payload or {}).get('result_code')} "
                f"debug_msg={(payload or {}).get('debug_msg')}"
            )
        return client_id

    def _ssl_context(self, certs: Path) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(str(certs / "nio-ca-bundle.pem"))
        # The push broker authenticates the TlsMobile identity; vehicle-bound
        # certs are rejected with "Client identifier not valid".
        context.load_cert_chain(str(certs / "client-cert.pem"), str(certs / "client-key.pem"))
        return context

    async def async_start(self) -> None:
        account_id = str(PUSH_ACCOUNT_ID or (self.coordinator.data or {}).get("maintain_status", {}).get("account_id") or "")
        bound_account_id = str(self.entry.data.get("push_bind_account_id") or "")
        client_id = self.entry.data.get(CONF_PUSH_CLIENT_ID) if bound_account_id == account_id else None
        if not client_id:
            if not account_id:
                raise RuntimeError("account_id unavailable from status; cannot register push client")
            client_id = await self._async_register(account_id)
            self.hass.config_entries.async_update_entry(self.entry, data={
                **self.entry.data, CONF_PUSH_CLIENT_ID: client_id, "push_bind_account_id": account_id,
            })
        self._client_id = client_id

        certs = Path(self.hass.config.path("nio-certs"))
        if not (certs / "client-cert.pem").is_file():
            raise RuntimeError("TlsMobile certificate not configured; push unavailable")
        context = await self.hass.async_add_executor_job(self._ssl_context, certs)

        token = self.entry.data[CONF_TOKEN]
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            clean_session=True,
            protocol=mqtt.MQTTv311,
            reconnect_on_failure=True,
        )
        client.username_pw_set(None, token)
        client.tls_set_context(context)
        client.on_connect = self._on_connect
        client.on_subscribe = self._on_subscribe
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        self._client = client
        await self.hass.async_add_executor_job(client.connect, PUSH_HOST, PUSH_PORT, 60)
        client.loop_start()
        _LOGGER.info("NIO push subscribed for client %s", client_id)

    async def async_stop(self) -> None:
        client = self._client
        self._client = None
        if client is None:
            return

        def _shutdown() -> None:
            client.loop_stop()
            client.disconnect()

        await self.hass.async_add_executor_job(_shutdown)

    def _on_connect(self, client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any) -> None:
        if reason_code == 0:
            result, mid = client.subscribe(f"/clients/{self._client_id}/inbox", qos=1)
            self._append_event("connect", connected=True, subscribe_result=str(result), subscribe_mid=mid)
        else:
            _LOGGER.warning("NIO push connect rejected: %s", reason_code)
            self._append_event("connect", connected=False, reason=str(reason_code))

    def _on_subscribe(self, _client: mqtt.Client, _userdata: Any, mid: int, reason_codes: Any, _properties: Any) -> None:
        self._append_event("subscribe_ack", mid=mid, reason_codes=[str(code) for code in reason_codes])

    def _on_disconnect(self, _client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any) -> None:
        self._append_event("disconnect", reason=str(reason_code))
        if reason_code != 0:
            _LOGGER.warning("NIO push disconnected unexpectedly: %s", reason_code)

    def _on_message(self, _client: mqtt.Client, _userdata: Any, message: mqtt.MQTTMessage) -> None:
        # Runs on paho's network thread; hop to the event loop for HA state.
        self._append_event("message_received", payload_len=len(message.payload), qos=message.qos)
        try:
            decoded = decode_nextev_message(message.payload)
            status = vehicle_status_from_message(decoded)
        except Exception:  # noqa: BLE001 - a malformed push must never kill the loop
            _LOGGER.exception("NIO push decode failed")
            return
        meta: dict[str, Any] = {
            "message_type": decoded.get("type"),
            "sub_type": decoded.get("sub_type"),
            "version": decoded.get("version"),
            "param_keys": sorted(decoded.get("params", {})),
        }
        if status is not None:
            navi = extract_navi(status)
            meta.update({
                "status_sections": sorted(status.keys()),
                "has_navi_info": isinstance(status.get("navi_info"), dict),
                "navi_destination_present": bool(navi and (navi.get("name") or navi.get("address"))),
                "navi_fields_present": sorted(k for k, v in (navi or {}).items() if v not in (None, "", [], {})),
            })
        self._append_event("message", **meta)
        if status is None:
            return
        push_at = int(time.time() * 1000)
        self.hass.loop.call_soon_threadsafe(self._apply_status, status, push_at)

    @callback
    def _apply_status(self, status: dict[str, Any], push_at_ms: int) -> None:
        current = self.coordinator.data or {}
        self.coordinator.async_set_updated_data(merge_push_status(current, status, push_at_ms=push_at_ms))
