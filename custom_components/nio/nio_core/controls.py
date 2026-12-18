import re
from urllib.parse import parse_qsl, urlencode

from .signing import compute_signature

COMMANDS = {
    "findme": "findme", "lock": "lock_doors", "unlock": "unlock_all_doors",
    "unlock_start": "unlock_immo",
    "climate_on": "turn_on_air_conditioner", "climate_off": "turn_off_air_conditioner",
}

# Commands guarded by the E2E signature layer: action -> (operation, value).
# The door-lock processor signs value 1 for lock and 0 for unlock.
E2E_OPERATIONS = {
    "lock": ("rvs_set_doorlock", 1),
    "unlock": ("rvs_set_doorlock", 0),
    # The official DoorLockE2eProcessor uses the same E2E tuple for
    # unlock_all_doors and unlock_immo (remote unlock + start).
    "unlock_start": ("rvs_set_doorlock", 0),
}

# Commands the server additionally guards with a service PIN (key_id + pin_code).
PIN_REQUIRED_ACTIONS = {"unlock", "unlock_start"}


def e2e_sign_data(action: str, vehicle_id: str, start_time_ms: str) -> str | None:
    operation = E2E_OPERATIONS.get(action)
    if operation is None:
        return None
    name, value = operation
    return f"{vehicle_id}:{name}|{value}|{start_time_ms}"


def control_request(action: str, vehicle_id: str, status_query: str, secret: str,
                    authorization: str, *, timestamp: float, temperature: float | None = None,
                    key_id: str | None = None, encrypted_pin: str | None = None,
                    e2e_fields: dict | None = None) -> tuple[str, str, str]:
    if action not in COMMANDS or not re.fullmatch(r"[A-Za-z0-9_-]+", vehicle_id):
        raise ValueError("Unsupported control action or vehicle ID")
    if not secret or not authorization.startswith("Bearer "):
        raise ValueError("Control requires signed account credentials")
    path = f"/api/1/vehicle/{vehicle_id}/command/{COMMANDS[action]}"
    query = [(key, value) for key, value in parse_qsl(status_query, keep_blank_values=True)
             if key not in ("field", "sign", "timestamp", "vehicle_id", "device_id")]
    query.append(("timestamp", str(int(timestamp))))
    identity = dict(parse_qsl(status_query, keep_blank_values=True))
    form = {"device_id": identity["device_id"]} if identity.get("device_id") else {}
    if action in ("lock", "unlock", "unlock_start", "climate_on"):
        form["operation_confirmed"] = "true"
    if action == "climate_on":
        if temperature is None or not 18 <= temperature <= 30:
            raise ValueError("Climate temperature must be 18–30 Celsius")
        form["temperature"] = str(temperature)
    elif temperature is not None:
        raise ValueError("Temperature applies only to climate_on")
    if key_id is not None:
        # Official app: unlock_all_doors sends key_id, while unlock_immo
        # sends the PIN-bound identifier as pin_code_key_id only.
        form["pin_code_key_id" if action == "unlock_start" else "key_id"] = key_id
    if encrypted_pin is not None:
        if not key_id:
            raise ValueError("PIN verification requires a key ID")
        form["pin_code"] = encrypted_pin
    if e2e_fields:
        form.update(e2e_fields)
    sign = compute_signature("POST", path, [*query, *form.items()], secret, authorization)
    return path, urlencode([*query, ("sign", sign)]), urlencode(form)


def control_response(payload, http_status: int) -> dict:
    if not isinstance(payload, dict):
        return {"status": "unknown", "message": "Malformed command response"}
    code = str(payload.get("result_code", ""))
    if http_status == 429 or any(word in code.lower() for word in ("risk", "captcha", "rate_limit", "too_many")):
        return {"status": "blocked", "message": "Official verification or rate limiting is required"}
    if http_status == 428 or any(word in code.lower() for word in ("pin", "key_id", "key_not", "cert")):
        return {"status": "authorization_required", "message": "Official PIN/key/certificate authorization is required"}
    if http_status != 200 or code != "success":
        return {"status": "rejected", "message": f"Command rejected (HTTP {http_status}, result_code={code})"}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    command_id = data.get("command_id")
    result = str(data.get("result_status", ""))
    if result == "success":
        return {"status": "succeeded", "command_id": command_id}
    if result in ("failed", "error"):
        return {"status": "failed", "command_id": command_id}
    if data.get("status") == "running":
        return {"status": "accepted", "command_id": command_id, "vehicle_status": "running",
                "message": "Dispatched to the vehicle; confirm execution via telemetry"}
    return {"status": "accepted", "command_id": command_id,
            "message": "Accepted by server; vehicle execution has not been confirmed"}
