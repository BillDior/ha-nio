"""Read-only NIO API clients."""

from __future__ import annotations

import logging
import json
import secrets
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode

import aiohttp
from yarl import URL

from .capture import app_ver_from_query
from .const import (
    API_HOST,
    API_HOST_HEADER,
    API_STATUS_PATH,
    CHECKIN_ENABLED,
    CONTROL_ACTIONS_ENABLED,
    CONTROL_HOST,
    DEFAULT_APP_VER,
    ORDERS_API_URL,
    ORDERS_PAGE_SIZE,
    ORDERS_RECENT_LIMIT,
    READ_ONLY_MODE,
    USER_AGENT,
)
from .nio_core.identity import ClientIdentity
from .nio_core.account import account_request, token_data
from .nio_core.controls import E2E_OPERATIONS, PIN_REQUIRED_ACTIONS, control_request, control_response, e2e_sign_data
from .nio_core.checkin import checkin_data
from .nio_core.signing import compute_signature
from .nio_core.signing import resign_query
from .orders import build_orders_query, classify_orders_result, extract_orders

_LOGGER = logging.getLogger(__name__)


class NioApiError(Exception):
    """Generic API failure (network, 5xx, malformed payload)."""


class NioRateLimitError(NioApiError):
    def __init__(self, retry_after: int) -> None:
        super().__init__("NIO requests paused after rate limiting")
        self.retry_after = retry_after


class NioAuthError(NioApiError):
    """Token rejected — needs re-auth (re-sniff a fresh token)."""


class NioSignError(NioApiError):
    """Signature rejected — the captured request no longer matches.

    Distinct from NioAuthError: the token may be perfectly valid. This means the
    replayed ``sign`` doesn't validate against the query the server received —
    almost always because the NIO app updated (new field / new app_ver) and a
    *fresh* status request must be re-captured. Mislabelling this as a token
    failure is exactly what sent earlier users chasing the wrong problem.
    """


class NioApiClient:
    """Minimal read-only client for icar.nio.com vehicle status."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        token: str,
        vehicle_id: str,
        query: str,
        sign_secret: str = "",
        user_agent: str = "",
        user_guid: str = "",
        ssl_context=None,
        control_ssl_context=None,
        e2e_signer=None,
    ) -> None:
        self._session = session
        self._ssl = ssl_context
        self._control_ssl = control_ssl_context if control_ssl_context is not None else ssl_context
        self._e2e = e2e_signer
        self._vehicle_id = vehicle_id
        self._query = query
        self._sign_secret = sign_secret
        self._rate_limit_until = 0.0
        self.last_response: Any = None
        self.last_journey_response: Any = None
        self.last_response_time_ms: float | None = None
        self._control_last_attempt = 0.0
        self.last_control_response = None
        self.last_pin_response = None
        self._pin_attempted = False
        # Replay verbatim — encoded=True stops yarl from re-encoding the query
        # (which would change the bytes the sign was computed over).
        self._url = URL(
            f"https://{API_HOST}{API_STATUS_PATH.format(vehicle_id=vehicle_id)}?{query}",
            encoded=True,
        )
        # Match the User-Agent's app_ver to the captured request's.
        app_ver = app_ver_from_query(query) or DEFAULT_APP_VER
        identity = ClientIdentity.from_query(
            query,
            user_agent=user_agent or USER_AGENT.format(app_ver=app_ver),
            user_guid=user_guid,
        )
        self._headers = {
            "Host": API_HOST if sign_secret else API_HOST_HEADER,
            "Accept": "application/json,text/json,text/plain",
            "Accept-Language": "zh-CN,zh-Hans;q=0.9",
            **identity.request_headers(f"Bearer {token}"),
        }

    async def async_get_status(self) -> dict[str, Any]:
        """Fetch full vehicle status; return the ``data`` payload."""
        remaining = self._rate_limit_until - time.time()
        if remaining > 0:
            raise NioRateLimitError(int(remaining) + 1)
        if self._sign_secret:
            path = API_STATUS_PATH.format(vehicle_id=self._vehicle_id)
            query = resign_query(
                "GET", path, self._query, self._sign_secret,
                self._headers["Authorization"], timestamp=time.time(),
            )
            self._url = URL(f"https://{API_HOST}{path}?{query}", encoded=True)
        started = time.monotonic()
        try:
            async with self._session.get(self._url, headers=self._headers) as resp:
                status = resp.status
                retry_after = resp.headers.get("Retry-After", "")
                try:
                    payload = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError):
                    payload = None
        except aiohttp.ClientError as err:
            raise NioApiError(f"Connection error: {type(err).__name__}") from err

        self.last_response_time_ms = round((time.monotonic() - started) * 1000, 1)
        self.last_response = payload
        if payload is not None and not isinstance(payload, dict):
            raise NioApiError("Malformed response: expected object")
        code = (payload or {}).get("result_code")
        if status == 429 or any(marker in str(code).lower() for marker in ("rate_limit", "too_many", "risk", "captcha")):
            delay = max(86400, int(retry_after) if retry_after.isdigit() else 0)
            self._rate_limit_until = time.time() + delay
            raise NioRateLimitError(delay)
        if status == 200 and code == "success":
            data = payload.get("data")
            if not isinstance(data, dict):
                raise NioApiError("Malformed response: missing data object")
            if data.get("vehicle_id") != self._vehicle_id:
                raise NioApiError("Vehicle identifier mismatch")
            return data

        # Classify the failure so the UI/coordinator can react correctly. Check
        # sign BEFORE the generic 401/403 branch: a bad sign returns HTTP 403
        # too, but it is NOT a token problem.
        codestr = str(code)
        if code == "sign_failed" or "sign" in codestr:
            raise NioSignError(
                f"NIO rejected the signature (result_code={code}). The captured "
                "request no longer matches the server — re-sniff a current "
                "status request from the app (its app_ver/fields may have changed)."
            )
        if status == 401 or "auth" in codestr or "token" in codestr:
            raise NioAuthError(
                f"Token rejected (HTTP {status}, result_code={code})"
            )
        raise NioApiError(f"NIO API error (HTTP {status}, result_code={code})")

    async def async_checkin(self) -> dict:
        if READ_ONLY_MODE or not CHECKIN_ENABLED:
            raise NioApiError("Check-in is disabled in this deployment")
        remaining = self._rate_limit_until - time.time()
        if remaining > 0:
            raise NioRateLimitError(int(remaining) + 1)
        if not self._sign_secret:
            raise NioApiError("Checkin requires dynamic signing")
        path = "/c/award_cn/checkin"
        query = [(key, value) for key, value in parse_qsl(self._query, keep_blank_values=True)
                 if key not in ("field", "sign", "timestamp", "vehicle_id")]
        query.append(("timestamp", str(int(time.time()))))
        form = {"event": "checkin", "report_time": str(int(time.time() * 1000))}
        sign = compute_signature("POST", path, [*query, *form.items()], self._sign_secret, self._headers["Authorization"])
        headers = {key: value for key, value in self._headers.items() if key != "Host"}
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            async with self._session.post(URL(f"https://app.nio.com{path}?{urlencode([*query, ('sign', sign)])}", encoded=True),
                                         headers=headers, data=urlencode(form)) as response:
                status = response.status
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as err:
            raise NioApiError("Checkin outcome unknown; do not retry automatically") from err
        code = payload.get("result_code") if isinstance(payload, dict) else None
        if status == 429 or any(marker in str(code).lower() for marker in ("risk", "captcha", "rate_limit", "too_many")):
            self._rate_limit_until = time.time() + 86400
            raise NioRateLimitError(86400)
        if status != 200:
            raise NioApiError(f"Checkin rejected (HTTP {status})")
        try:
            return checkin_data(payload)
        except ValueError as err:
            raise NioApiError("Official checkin was not confirmed") from err

    async def _async_encrypted_pin(self, pin: str) -> tuple[str, str]:
        """Fetch the server public key and return (key_id, OAEP-encrypted PIN)."""
        from .pin_crypto import encrypt_pin

        if len(pin) != 6 or not pin.isascii() or not pin.isdecimal():
            raise NioApiError("A six-digit ASCII service PIN is required")
        if not self._sign_secret:
            raise NioApiError("PIN operations require dynamic signing")
        remaining = self._rate_limit_until - time.time()
        if remaining > 0:
            raise NioRateLimitError(int(remaining) + 1)
        items = [(key, value) for key, value in parse_qsl(self._query, keep_blank_values=True)
                 if key not in ("field", "sign", "timestamp", "vehicle_id", "nonce")]
        items.extend((("timestamp", str(int(time.time()))), ("nonce", secrets.token_hex(16))))
        path = "/acc/2/get_encryption"
        sign = compute_signature("GET", path, items, self._sign_secret, self._headers["Authorization"])
        headers = {key: value for key, value in self._headers.items() if key != "Host"}
        try:
            async with self._session.get(URL(f"https://{CONTROL_HOST}{path}?{urlencode([*items, ('sign', sign)])}", encoded=True), headers=headers, ssl=self._ssl) as response:
                payload = await response.json(content_type=None)
                status = response.status
        except (aiohttp.ClientError, ValueError) as err:
            raise NioApiError("PIN public-key request failed") from err
        code = payload.get("result_code") if isinstance(payload, dict) else None
        if status == 429 or any(marker in str(code).lower() for marker in ("risk", "captcha", "rate_limit", "too_many")):
            self._rate_limit_until = time.time() + 86400
            raise NioRateLimitError(86400)
        if status != 200 or code != "success" or not isinstance(payload.get("data"), dict):
            raise NioApiError("PIN public-key request rejected")
        public = payload["data"]
        if not isinstance(public.get("key_id"), str) or not isinstance(public.get("key"), str):
            raise NioApiError("PIN public-key metadata is malformed")
        try:
            encrypted = encrypt_pin(pin, public["key"])
        except (ValueError, TypeError, UnicodeError) as err:
            raise NioApiError("Invalid service PIN or server public key") from err
        return public["key_id"], encrypted

    async def async_verify_pin(self, pin: str) -> dict:
        if READ_ONLY_MODE or "unlock" not in CONTROL_ACTIONS_ENABLED:
            raise NioApiError("PIN verification is disabled for the enabled control actions")
        if self._pin_attempted:
            raise NioApiError("PIN verification was already attempted; no automatic retry")
        key_id, encrypted = await self._async_encrypted_pin(pin)
        items = [(key, value) for key, value in parse_qsl(self._query, keep_blank_values=True)
                 if key not in ("field", "sign", "timestamp", "vehicle_id", "nonce")]
        items.append(("timestamp", str(int(time.time()))))
        path = "/api/1/poseidon/verify_pin"
        form = {"key_id": key_id, "pin_code": encrypted}
        sign = compute_signature("POST", path, [*items, *form.items()], self._sign_secret, self._headers["Authorization"])
        headers = {key: value for key, value in self._headers.items() if key != "Host"}
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        self._pin_attempted = True
        try:
            async with self._session.post(URL(f"https://{CONTROL_HOST}{path}?{urlencode([*items, ('sign', sign)])}", encoded=True), headers=headers, data=urlencode(form), ssl=self._ssl) as response:
                payload = await response.json(content_type=None)
                status = response.status
        except (aiohttp.ClientError, ValueError) as err:
            raise NioApiError("PIN outcome unknown; no automatic retry") from err
        self.last_pin_response = payload
        code = payload.get("result_code") if isinstance(payload, dict) else None
        if status == 429 or any(marker in str(code).lower() for marker in ("risk", "captcha", "rate_limit", "too_many")):
            self._rate_limit_until = time.time() + 86400
            raise NioRateLimitError(86400)
        if status != 200 or code != "success":
            raise NioAuthError(f"PIN verification rejected (HTTP {status}, result_code={code})")
        body = payload.get("data")
        return {"verified": True, "response_fields": list(body) if isinstance(body, dict) else []}

    async def async_send_control(self, action: str, temperature: float | None = None, pin: str | None = None) -> dict:
        if READ_ONLY_MODE:
            raise NioApiError("Vehicle controls are disabled in read-only mode")
        if action not in CONTROL_ACTIONS_ENABLED:
            raise NioApiError(f"Vehicle control action is not enabled: {action}")
        remaining = self._rate_limit_until - time.time()
        if remaining > 0:
            raise NioRateLimitError(int(remaining) + 1)
        if time.monotonic() - self._control_last_attempt < 30:
            raise NioApiError("Another command was just attempted; do not resend")
        e2e_fields = None
        if action in E2E_OPERATIONS:
            if self._e2e is None:
                raise NioApiError("The digital-key certificate is not configured; this command requires E2E signing")
            start_time = str(int(time.time() * 1000))
            e2e_fields = {
                "start_time": start_time,
                "cert_sid": self._e2e.cert_sid,
                "sig_val": self._e2e.sign(e2e_sign_data(action, self._vehicle_id, start_time)),
            }
        key_id = encrypted_pin = None
        if action in PIN_REQUIRED_ACTIONS:
            if not pin:
                raise NioApiError("This command requires the six-digit service PIN")
            key_id, encrypted_pin = await self._async_encrypted_pin(pin)
        path, query, body = control_request(action, self._vehicle_id, self._query, self._sign_secret,
            self._headers["Authorization"], timestamp=time.time(), temperature=temperature,
            e2e_fields=e2e_fields, key_id=key_id, encrypted_pin=encrypted_pin)
        headers = {key: value for key, value in self._headers.items() if key != "Host"}
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["X-Requested-Type"] = "RemoveDeviceId"
        if e2e_fields is not None:
            headers["X-E2e-Signature-Enable"] = "true"
        self._control_last_attempt = time.monotonic()
        try:
            async with self._session.post(URL(f"https://{CONTROL_HOST}{path}?{query}", encoded=True),
                                         headers=headers, data=body, ssl=self._control_ssl) as response:
                payload = await response.json(content_type=None)
                self.last_control_response = payload
                result = control_response(payload, response.status)
        except (aiohttp.ClientError, ValueError) as err:
            raise NioApiError("Command outcome unknown; do not retry automatically") from err
        if result["status"] == "blocked":
            self._rate_limit_until = time.time() + 86400
        elif result["status"] in ("rejected", "authorization_required"):
            # The server rejected the request before dispatching a vehicle
            # command (for example not_parked), so allow a retry once the car
            # reaches the required state instead of imposing the duplicate-cmd
            # cooldown meant for accepted/running commands.
            self._control_last_attempt = 0.0
        return result

    async def async_get_virtual_key_summary(self) -> dict:
        if not self._sign_secret:
            raise NioApiError("Virtual-key query requires dynamic signing")
        remaining = self._rate_limit_until - time.time()
        if remaining > 0:
            raise NioRateLimitError(int(remaining) + 1)
        path = "/api/1/vehicle/virtual_key/list_by_vehicle_v3"
        items = [(key, value) for key, value in parse_qsl(self._query, keep_blank_values=True)
                 if key not in ("field", "sign", "vehicle_id")]
        items.append(("vehicle_id", self._vehicle_id))
        query = resign_query("GET", path, urlencode(items), self._sign_secret,
                             self._headers["Authorization"], timestamp=time.time())
        headers = {key: value for key, value in self._headers.items() if key != "Host"}
        try:
            async with self._session.get(URL(f"https://tsp.nio.com{path}?{query}", encoded=True), headers=headers) as response:
                payload = await response.json(content_type=None)
                status = response.status
        except (aiohttp.ClientError, ValueError) as err:
            raise NioApiError(f"Virtual-key transport error: {type(err).__name__}") from err
        code = payload.get("result_code") if isinstance(payload, dict) else None
        if status == 429 or any(marker in str(code).lower() for marker in ("risk", "captcha", "rate_limit", "too_many")):
            self._rate_limit_until = time.time() + 86400
            raise NioRateLimitError(86400)
        if status != 200 or code != "success" or not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise NioApiError("Virtual-key query rejected")
        data = payload["data"]
        users = data.get("auth_users")
        return {"cloud_query_supported": True,
                "authorized_user_count": len(users) if isinstance(users, list) else None,
                "bluetooth_runtime": "requires_companion_adapter"}

    async def async_get_journey(self) -> dict[str, Any]:
        if not self._sign_secret:
            raise NioApiError("Journey query requires dynamic signing")
        remaining = self._rate_limit_until - time.time()
        if remaining > 0:
            raise NioRateLimitError(int(remaining) + 1)
        path = "/api/1/vehicle/journey_merge/status"
        items = [(key, value) for key, value in parse_qsl(self._query, keep_blank_values=True)
                 if key not in ("field", "sign", "vehicle_id")]
        items.append(("vehicle_id", self._vehicle_id))
        query = resign_query("GET", path, urlencode(items), self._sign_secret,
                             self._headers["Authorization"], timestamp=time.time())
        url = URL(f"https://{API_HOST}{path}?{query}", encoded=True)
        try:
            async with self._session.get(url, headers=self._headers) as response:
                status = response.status
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as err:
            raise NioApiError(f"Journey connection error: {type(err).__name__}") from err
        self.last_journey_response = payload
        if not isinstance(payload, dict):
            raise NioApiError("Malformed journey response")
        code = payload.get("result_code")
        if status == 429 or any(marker in str(code).lower() for marker in ("rate_limit", "too_many", "risk", "captcha")):
            self._rate_limit_until = time.time() + 86400
            raise NioRateLimitError(86400)
        if status == 401 or any(marker in str(code).lower() for marker in ("auth", "token")):
            raise NioAuthError("Journey authentication rejected")
        if status != 200 or code != "success" or not isinstance(payload.get("data"), dict):
            raise NioApiError(f"Journey API error (HTTP {status}, result_code={code})")
        return payload["data"]


class NioAccountClient:
    def __init__(self, session, *, profile: dict, query: str, sign_secret: str, user_agent: str) -> None:
        self._session = session
        self._profile = profile
        self._query = query
        self._secret = sign_secret
        self._headers = {"User-Agent": user_agent, "X-Requested-Type": "Account",
                         "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
        self._sms_requested = False

    async def async_authenticate(self, verification_code: str | None = None) -> dict:
        if verification_code is None and self._sms_requested:
            raise NioApiError("SMS already requested in this flow")
        if verification_code is not None and not self._sms_requested:
            raise NioApiError("Request an SMS first")
        try:
            path, query, body = account_request(self._profile, self._query, self._secret,
                timestamp=time.time(), verification_code=verification_code)
        except ValueError as err:
            raise NioApiError("Invalid captured account profile or code") from err
        if verification_code is None:
            self._sms_requested = True
        try:
            async with self._session.post(URL(f"https://app.nio.com{path}?{query}", encoded=True),
                                           headers=self._headers, data=body) as response:
                status = response.status
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as err:
            raise NioApiError(f"Account connection error: {type(err).__name__}") from err
        if not isinstance(payload, dict):
            raise NioApiError("Malformed account response")
        code = payload.get("result_code")
        if status == 429 or any(marker in str(code).lower() for marker in ("captcha", "risk", "rate_limit", "too_many")):
            raise NioRateLimitError(86400)
        if status != 200 or code != "success":
            raise NioAuthError("Account verification rejected")
        if verification_code is None:
            return {}
        try:
            return token_data(payload)
        except ValueError as err:
            raise NioApiError("Malformed login token response") from err


class NioOrdersClient:
    """Read-only service-order gateway client using the same account identity."""

    def __init__(
        self, session: aiohttp.ClientSession, *, token: str, query: str = "",
        user_agent: str = "", user_guid: str = "",
    ) -> None:
        self._session = session
        self._app_ver = app_ver_from_query(query) or DEFAULT_APP_VER
        self._rate_limit_until = 0.0
        self.last_response: Any = None
        self.last_cursor: dict | None = None
        identity = ClientIdentity.from_query(
            query, user_agent=user_agent or USER_AGENT.format(app_ver=self._app_ver),
            user_guid=user_guid,
        )
        self._headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            **identity.request_headers(f"Bearer {token}"),
        }

    async def async_fetch_page(
        self, *, offset: int = 0, limit: int = ORDERS_PAGE_SIZE, cursor: dict | None = None
    ) -> tuple[list[dict[str, Any]], bool]:
        """Fetch one page of orders; return ``(orders, has_more)``."""
        remaining = self._rate_limit_until - time.time()
        if remaining > 0:
            raise NioRateLimitError(int(remaining) + 1)
        items = [(key, self._app_ver if key in ("app_ver", "nioAppVersion") else
                  "cn" if key == "region" else value)
                 for key, value in parse_qsl(build_orders_query(offset, limit))]
        if cursor:
            items.extend((key, str(cursor[key])) for key in ("lastCursorCreateTime", "lastCursorId"))
        url = URL(f"{ORDERS_API_URL}?{urlencode(items)}", encoded=True)
        try:
            async with self._session.post(
                url, headers=self._headers, data=json.dumps(cursor or {})
            ) as resp:
                status = resp.status
                try:
                    payload = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError):
                    payload = None
        except aiohttp.ClientError as err:
            raise NioApiError(f"Connection error: {type(err).__name__}") from err

        self.last_response = payload
        if not isinstance(payload, dict):
            raise NioApiError("Malformed orders response")
        code = payload.get("resultCode", payload.get("result_code"))
        if status == 429 or any(marker in str(code).lower() for marker in ("rate_limit", "too_many", "risk", "captcha")):
            self._rate_limit_until = time.time() + 86400
            raise NioRateLimitError(86400)
        result = classify_orders_result(payload, status)
        if result == "ok":
            result_data = payload.get("resultData") or {}
            self.last_cursor = {key: result_data[key] for key in ("lastCursorCreateTime", "lastCursorId")
                                if result_data.get(key) is not None}
            if len(self.last_cursor) != 2:
                self.last_cursor = None
            return extract_orders(payload)
        if result == "auth":
            raise NioAuthError(f"Token rejected by orders gateway (HTTP {status})")
        code = (payload or {}).get("resultCode")
        raise NioApiError(f"Orders API error (HTTP {status}, resultCode={code})")

    async def async_fetch_recent(
        self, limit: int = ORDERS_RECENT_LIMIT
    ) -> list[dict[str, Any]]:
        """Steady-state fetch of the most recent orders (no pagination)."""
        orders, _ = await self.async_fetch_page(offset=0, limit=limit)
        return orders
