"""Pure logic for the NIO MQTT push channel (no Home Assistant imports).

Protocol reverse-engineered from the official app (smali + runtime capture,
verified against live requests 2026-12-18):

* ``register_client`` / ``bind_client`` on ``app.nio.com/api/1/message`` yield a
  push ``clientId`` bound to the account. Common params + ``hash_type`` + ``sign``
  travel in the URL query; device params in the form body. The sign is
  ``SHA256("POST" + path + "?" + sorted(k=v&...) + secret [+ token for bind])``.
* MQTT ``ssl://msg.app.nio.com:20083`` with the TlsMobile client cert, password =
  raw access token, subscribe ``/clients/{clientId}/inbox`` (QoS 1).
* Payloads are ``NextEVMessage.Message`` protobuf; ``vehicle_status`` arrives as
  a JSON string param carrying the same sections as the REST status response,
  including ``navi_info`` (navigation destination) which REST never returns.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlencode

PUSH_HOST = "msg.app.nio.com"
PUSH_PORT = 20083
PUSH_BASE = "https://app.nio.com"
PUSH_PATH = "/api/1/message"
PUSH_APP_ID = "10001"

MESSAGE_TYPES = {
    0: "notification",
    1: "control_command",
    2: "command_result",
    3: "data_report",
    4: "client_status",
}


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def _parse_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    pos = 0
    out: list[tuple[int, int, Any]] = []
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        field, wire = tag >> 3, tag & 7
        if wire == 0:
            value, pos = _read_varint(buf, pos)
        elif wire == 2:
            length, pos = _read_varint(buf, pos)
            value = buf[pos:pos + length]
            pos += length
        elif wire == 5:
            value, pos = buf[pos:pos + 4], pos + 4
        elif wire == 1:
            value, pos = buf[pos:pos + 8], pos + 8
        else:
            raise ValueError(f"unsupported protobuf wire type {wire}")
        out.append((field, wire, value))
    return out


def decode_nextev_message(payload: bytes) -> dict[str, Any]:
    """Decode a NextEVMessage.Message into a flat dict with a params map."""
    msg: dict[str, Any] = {"params": {}}
    for field, _wire, value in _parse_fields(payload):
        if field == 1:
            msg["version"] = value
        elif field == 2:
            msg["id"] = value.decode("utf-8", "replace")
        elif field == 3:
            msg["publish_ts"] = value
        elif field == 4:
            msg["ttl"] = value
        elif field == 5:
            msg["type"] = MESSAGE_TYPES.get(value, value)
        elif field == 6:
            msg["sub_type"] = value
        elif field == 7:
            key = val = None
            for pf, _pw, pv in _parse_fields(value):
                if pf == 1:
                    key = pv.decode("utf-8", "replace")
                elif pf == 2:
                    val = pv.decode("utf-8", "replace")
            if key is not None:
                msg["params"][key] = val
    return msg


def push_sign(path: str, params: dict[str, str], secret: str, token: str = "") -> str:
    """SHA256 sign over sorted params; bind appends secret THEN token."""
    joined = "&".join(f"{k}={params[k]}" for k in sorted(params))
    return hashlib.sha256(f"POST{path}?{joined}{secret}{token}".encode("utf-8")).hexdigest()


def _common_params(app_ver: str, timestamp: int) -> dict[str, str]:
    return {
        "app_id": PUSH_APP_ID,
        "app_ver": app_ver,
        "lang": "zh",
        "language": "zh-CN",
        "region": "cn",
        "x_city": "",
        "timestamp": str(timestamp),
        "hash_type": "sha256",
    }


def _device_params(device_id: str, app_ver: str, model: str, nonce: str) -> dict[str, str]:
    return {
        "app_version": app_ver,
        "brand": "vivo",
        "model": model,
        "manufacturer": "vivo",
        "device_id": device_id,
        "os": "android",
        "os_version": "12",
        "device_type": "android",
        "nonce": nonce,
    }


def build_register_request(
    *, device_id: str, app_ver: str, model: str, nonce: str, timestamp: int, secret: str
) -> tuple[str, dict[str, str], dict[str, str]]:
    """Return (url, query_params, body_params) for register_client."""
    body = _device_params(device_id, app_ver, model, nonce)
    query = _common_params(app_ver, timestamp)
    path = f"{PUSH_PATH}/register_client"
    query["sign"] = push_sign(path, {**body, **query}, secret)
    return f"{PUSH_BASE}{path}?{urlencode(query)}", query, body


def build_bind_request(
    *, device_id: str, app_ver: str, model: str, nonce: str, timestamp: int,
    secret: str, token: str, account_id: str, client_id: str,
) -> tuple[str, dict[str, str], dict[str, str], dict[str, str]]:
    """Return (url, query_params, body_params, headers) for bind_client."""
    body = _device_params(device_id, app_ver, model, nonce)
    body.pop("app_version")
    body.update(account_id=account_id, client_id=client_id)
    query = _common_params(app_ver, timestamp)
    path = f"{PUSH_PATH}/bind_client"
    query["sign"] = push_sign(path, {**body, **query}, secret, token)
    # The push service reads the raw token (no "Bearer " prefix) from this
    # header and uses it to recompute the sign.
    headers = {"Authorization": token, "Content-Type": "application/x-www-form-urlencoded", "charset": "utf-8"}
    return f"{PUSH_BASE}{path}?{urlencode(query)}", query, body, headers


def extract_navi(data: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize navi_info into a flat destination dict, or None if absent."""
    navi = data.get("navi_info")
    if not isinstance(navi, dict):
        return None
    entries = navi.get("navi_data") or []
    if not entries or not isinstance(entries[0], dict):
        return None
    first = entries[0]
    return {
        "name": first.get("name"),
        "address": first.get("address"),
        "latitude": first.get("latitude"),
        "longitude": first.get("longitude"),
        "distance": first.get("distance"),
        "remain_time": first.get("remain_time"),
        "arrive_time": first.get("arrive_time"),
        "arrive_ts": first.get("arrive_ts"),
        "navi_state": navi.get("navi_state"),
    }


def merge_push_status(current: dict[str, Any], pushed: dict[str, Any], *, push_at_ms: int) -> dict[str, Any]:
    """Overlay pushed status sections onto the polled snapshot.

    Pushes carry whole sections (same shape as REST ``data``); only the sections
    present are replaced so a partial push never wipes unrelated telemetry.
    """
    merged = {**current, **pushed}
    merged["_nio_push_at"] = push_at_ms
    return merged


def vehicle_status_from_message(message: dict[str, Any]) -> dict[str, Any] | None:
    raw = message.get("params", {}).get("vehicle_status")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None