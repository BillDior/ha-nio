"""Pure helpers for the NIO vehicle-status WebSocket channel.

The official app keeps a signed, mutually-authenticated WebSocket open at
``icar.nio.com:4430`` and receives incremental ``vehl_status`` events from it.
This module contains the wire-format helpers without Home Assistant imports so
they can be unit tested independently.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping
from copy import deepcopy
from typing import Any
from urllib.parse import parse_qsl, urlencode

from .signing import compute_signature

WS_HOST = "icar.nio.com"
WS_PORT = 4430
WS_CONNECT_PATH = "/api/2/ws/vehicle/connect"
WS_STATUS_ACTION = "vehicle_status"
WS_STATUS_SCENARIO = "http_request"
WS_DEFAULT_APP_ID = "10001"

# The order mirrors the official app's StatusField enum. The fields in the
# request are server-side section filters; response object names can differ
# (for example request ``key`` -> response ``key_status``).
WS_STATUS_FIELDS = (
    "hvac",
    "door",
    "connection",
    "soc",
    "light",
    "window",
    "position",
    "exterior",
    "special",
    "fota",
    "maintain",
    "heating",
    "offcar_mode_status",
    "mix_auth",
    "tyre",
    "remote_operate_status",
    "frdg",
    "nearby_car_ctrl",
    "key",
    "trip_share_status",
    "offcar_power_swap_status",
    "charge_status_order",
    "power_swap_order",
    "lv_batt",
    "box",
    "device_status",
)

# Serialized top-level status objects from the app's SummarizedStatus model.
KNOWN_STATUS_SECTIONS = frozenset(
    {
        "door_status",
        "window_status",
        "hvac_status",
        "ac_status",
        "position_status",
        "connection_status",
        "soc_status",
        "exterior_status",
        "tyre_status",
        "mix_auth_resource",
        "maintain_status",
        "special_status",
        "fota_status",
        "heating_status",
        "key_status",
        "offcar_mode_status",
        "remote_operate_status",
        "frdg_status",
        "nearby_car_ctrl",
        "trip_share_status",
        "offcar_power_swap_status",
        "charge_status_order",
        "power_swap_order",
        "lv_batt_status",
        "box_status",
        "device_status",
        "dance_status",
        "media_status",
        "permission_status",
        "mix_perm",
        "tide_nap_status",
        "navi_info",
        "auth_conn",
        "light_status",
        "seat_status",
        "cabin_info",
    }
)

_CONNECT_EXCLUDED_QUERY_KEYS = frozenset(
    {"field", "sign", "timestamp", "vehicle_id"}
)
_PRIVATE_METADATA_KEYS = (
    "_nio_push_at",
    "_nio_ws_last_event_at",
    "_nio_ws_last_event_type",
)


def _query_items(query: str) -> list[tuple[str, str]]:
    return parse_qsl(query or "", keep_blank_values=True)


def app_id_from_query(query: str) -> str:
    """Return the app id carried by the captured status query."""
    return dict(_query_items(query)).get("app_id") or WS_DEFAULT_APP_ID


def device_id_from_query(query: str) -> str:
    """Return the device id carried by the captured status query."""
    return dict(_query_items(query)).get("device_id", "")


def build_ws_connect_url(
    *,
    vehicle_id: str,
    query: str,
    sign_secret: str,
    token: str,
    timestamp: float | int | None = None,
) -> str:
    """Build the signed mTLS WebSocket URL used by the official app.

    The app puts ``vehicle_id`` first, appends its common client parameters,
    appends the current Unix timestamp in seconds, then signs the canonical
    sorted query with the bearer authorization header.
    """
    if not vehicle_id:
        raise ValueError("vehicle_id is required")
    if not sign_secret:
        raise ValueError("sign_secret is required for WebSocket signing")
    if not token:
        raise ValueError("token is required for WebSocket authorization")

    ts = int(time.time() if timestamp is None else timestamp)
    authorization = f"Bearer {token}"
    items = [("vehicle_id", vehicle_id)]
    items.extend(
        (key, value)
        for key, value in _query_items(query)
        if key not in _CONNECT_EXCLUDED_QUERY_KEYS
    )
    items.append(("timestamp", str(ts)))
    signature = compute_signature(
        "GET", WS_CONNECT_PATH, items, sign_secret, authorization
    )

    # aiohttp uses https:// for WebSocket when given an https URL; keep the
    # public wire spelling identical to the Android client.
    return (
        f"wss://{WS_HOST}:{WS_PORT}{WS_CONNECT_PATH}?"
        + urlencode([*items, ("sign", signature)])
    )


def build_ws_headers(
    *, token: str, query: str, user_agent: str = "", user_guid: str = ""
) -> dict[str, str]:
    """Build the authenticated WebSocket handshake headers."""
    headers = {"Authorization": f"Bearer {token}"}
    if user_agent:
        headers["User-Agent"] = user_agent
    guid = user_guid or device_id_from_query(query)
    if guid:
        headers["User-Guid"] = guid
    return headers


def build_status_request(
    *,
    vehicle_id: str,
    session_key: str,
    app_id: str = WS_DEFAULT_APP_ID,
    request_id: str | None = None,
    timestamp_ms: int | None = None,
) -> dict[str, Any]:
    """Build the first ``vehicle_status`` request sent after WS open."""
    if not session_key:
        raise ValueError("session_key is required")
    return {
        "request_id": request_id or str(uuid.uuid4()),
        "timestamp": int(time.time() * 1000)
        if timestamp_ms is None
        else int(timestamp_ms),
        "app_id": app_id or WS_DEFAULT_APP_ID,
        "params": {
            "action": WS_STATUS_ACTION,
            "field": list(WS_STATUS_FIELDS),
        },
        "command_type": WS_STATUS_ACTION,
        "action": WS_STATUS_ACTION,
        "scenario": WS_STATUS_SCENARIO,
        "vehicle_id": vehicle_id,
        "session_key": session_key,
    }


def encode_json(payload: Mapping[str, Any]) -> str:
    """Serialize a WebSocket payload compactly, like Gson in the app."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def parse_ws_event(raw: str) -> dict[str, Any] | None:
    """Parse a text frame into an object, returning None when malformed."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _merge_value(current: Any, incoming: Any) -> Any:
    if isinstance(incoming, Mapping):
        base = current if isinstance(current, Mapping) else {}
        merged: dict[str, Any] = {
            key: deepcopy(value) for key, value in base.items()
        }
        for key, value in incoming.items():
            if value is None:
                # Gson omits nulls; keeping the previous value mirrors the
                # official client's field-level status merge.
                continue
            merged[key] = _merge_value(merged.get(key), value)
        return merged
    return deepcopy(incoming)


def merge_status_payloads(
    current: Mapping[str, Any] | None, incoming: Mapping[str, Any]
) -> dict[str, Any]:
    """Deep-merge status sections while preserving unrelated sections.

    The official app receives partial bodies such as ``{door_status: {...}}``
    and merges each nested object over the cached full status. Top-level
    transport metadata and private ``_nio_*`` keys are never copied from the
    wire.
    """
    merged = deepcopy(dict(current or {}))
    for key, value in incoming.items():
        if key == "vehicle_id" or key.startswith("_nio_") or value is None:
            continue
        merged[key] = _merge_value(merged.get(key), value)
    return merged


def merge_ws_status(
    current: Mapping[str, Any] | None,
    incoming: Mapping[str, Any],
    *,
    push_at_ms: int,
    event_type: str = "vehl_status",
) -> dict[str, Any]:
    """Merge one WS status payload into the coordinator snapshot."""
    merged = merge_status_payloads(current, incoming)
    merged["_nio_push_at"] = int(push_at_ms)
    merged["_nio_ws_last_event_at"] = int(push_at_ms)
    merged["_nio_ws_last_event_type"] = event_type
    return merged


def extract_status_event(
    event: Mapping[str, Any], *, expected_vehicle_id: str = ""
) -> dict[str, Any] | None:
    """Extract a ``vehl_status`` payload, rejecting another vehicle's data."""
    if event.get("event_type") != "vehl_status":
        return None
    event_data = event.get("event_data")
    if not isinstance(event_data, Mapping):
        return None
    vehicle_id = event_data.get("vehicle_id")
    if expected_vehicle_id and vehicle_id not in (None, expected_vehicle_id):
        return None
    payload = merge_status_payloads({}, event_data)
    return payload or None


def extract_command_result(event: Mapping[str, Any]) -> dict[str, Any] | None:
    """Normalize a ``cmd_result`` frame and any embedded status sections."""
    if event.get("event_type") != "cmd_result":
        return None
    event_data = event.get("event_data")
    if not isinstance(event_data, Mapping):
        return None

    status_payload: dict[str, Any] = {}
    additional = event_data.get("additional_info")
    if isinstance(additional, Mapping):
        for key, value in additional.items():
            if key in KNOWN_STATUS_SECTIONS and isinstance(value, Mapping):
                status_payload[key] = deepcopy(dict(value))

    status = str(event_data.get("status") or "")
    result_code = str(event_data.get("result_code") or "")
    fail_reason = str(event_data.get("fail_reason") or "")
    command_type = str(event_data.get("command_type") or "")
    ok = not fail_reason.strip() and status.strip().lower() in {
        "success",
        "succeeded",
        "ok",
        "completed",
        "done",
    }
    return {
        "command_type": command_type,
        "status": status,
        "result_code": result_code,
        "fail_reason": fail_reason,
        "ok": ok,
        "status_payload": status_payload,
    }


def preserve_live_on_poll(
    fetched: Mapping[str, Any],
    current: Mapping[str, Any] | None,
    *,
    live_section_times: Mapping[str, int],
    request_started_ms: int,
) -> dict[str, Any]:
    """Prevent a slow REST response from overwriting a newer WS update.

    A poll started at ``request_started_ms`` carries a server snapshot that may
    predate WS frames received while the request was in flight. Keep those
    live sections and the push metadata; all other sections use REST.
    """
    result = deepcopy(dict(fetched))
    existing = current or {}
    for section, live_at in live_section_times.items():
        if live_at < request_started_ms:
            continue
        if section not in existing:
            continue
        live_value = existing.get(section)
        if isinstance(live_value, Mapping):
            result[section] = _merge_value(result.get(section), live_value)
        else:
            result[section] = deepcopy(live_value)

    for key in _PRIVATE_METADATA_KEYS:
        if key in existing:
            result[key] = deepcopy(existing[key])
    return result
