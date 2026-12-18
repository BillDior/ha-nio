import re
import secrets
from collections.abc import Mapping
from urllib.parse import parse_qsl, urlencode

from .signing import compute_signature

SMS_PATH = "/n/a/user/encryption/access/verification_code"
LOGIN_PATH = "/n/a/user/encryption/access/app/login"


def account_request(profile: Mapping, status_query: str, secret: str, *, timestamp: float,
                    verification_code: str | None = None) -> tuple[str, str, str]:
    query = profile.get("query")
    form = profile.get("form")
    if not isinstance(query, dict) or not isinstance(form, dict):
        raise ValueError("Missing captured account request profile")
    current = dict(parse_qsl(status_query, keep_blank_values=True))
    for key in ("app_id", "app_ver", "device_id"):
        if not current.get(key) or query.get(key) != current[key]:
            raise ValueError("Account and vehicle client identities differ")
    if not secret or not all(isinstance(value, str) for value in (*query.values(), *form.values())):
        raise ValueError("Invalid captured account profile")
    if not all(form.get(key) for key in ("mobile", "client_id", "device_id", "terminal", "country_code")):
        raise ValueError("Incomplete captured account profile")
    if form["device_id"] != current["device_id"]:
        raise ValueError("Account and vehicle device identities differ")
    items = [(key, value) for key, value in query.items() if key not in ("sign", "timestamp", "nonce")]
    items.extend([("timestamp", str(int(timestamp))), ("nonce", secrets.token_hex(16))])
    body = {key: value for key, value in form.items() if key not in ("verification_code", "classifier")}
    if verification_code is not None:
        if not re.fullmatch(r"[0-9]{6}", verification_code):
            raise ValueError("A six-digit verification code is required")
        body["verification_code"] = verification_code
        path = LOGIN_PATH
    else:
        if not form.get("classifier"):
            raise ValueError("Missing SMS classifier")
        body["classifier"] = form["classifier"]
        path = SMS_PATH
    signature = compute_signature("POST", path, [*items, *body.items()], secret, "")
    return path, urlencode([*items, ("sign", signature)]), urlencode(body)


def token_data(payload: Mapping) -> dict:
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("access_token"), str) or not data["access_token"]:
        raise ValueError("Login response is missing access token")
    result = {"token": data["access_token"]}
    for key in ("refresh_token", "access_expires_at", "refresh_expires_at"):
        if key in data:
            result[key] = data[key]
    return result
