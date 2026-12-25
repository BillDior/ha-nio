"""Integration services.

``nio.get_service_orders`` is a response-only service: it returns the vehicle's
full service-order (billing) history on demand, so the data never has to live in
the state machine / recorder. The custom card calls it when its billing popup
opens and does all month/order navigation client-side.
"""

from __future__ import annotations

import asyncio
import logging

import voluptuous as vol

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv, device_registry as dr

from .api import NioApiError
from .const import (
    CHECKIN_ENABLED,
    CONTROL_ACTIONS_ENABLED,
    DOMAIN,
    READ_ONLY_MODE,
    VEHICLE_STATE_PARKED,
)
from .coordinator import NioRuntimeData
from .nio_core.models import sample_datetime  # noqa: F401  (kept for callers/tests)
from homeassistant.util import dt as dt_util
from .debug_samples import DEBUG_SAMPLES

SERVICE_GET_HISTORY = "get_vehicle_history"
SERVICE_GET_MAINTENANCE = "get_maintenance"
SERVICE_GET_ORDERS = "get_service_orders"
SERVICE_INJECT_DEBUG_ORDER = "inject_debug_order"
SERVICE_CLEAR_DEBUG_ORDERS = "clear_debug_orders"

_LOGGER = logging.getLogger(__name__)
_CONFIRM_DELAYS = (6.0, 9.0)  # let realtime WS deliver; REST is only a fallback


async def _ensure_admin_context(
    hass: HomeAssistant | None,
    context,
    *,
    entity_id: str | None = None,
) -> None:
    """Reject user-initiated actions unless the caller is an active HA admin.

    System/automation calls carry ``context.user_id is None`` and are allowed;
    any user-scoped call fails closed if auth is unavailable or the user is not admin.
    """
    user_id = getattr(context, "user_id", None)
    if user_id is None:
        return
    auth = getattr(hass, "auth", None) if hass is not None else None
    user = await auth.async_get_user(user_id) if auth is not None else None
    if user is None or not getattr(user, "is_admin", False):
        raise Unauthorized(
            context=context,
            user_id=user_id,
            entity_id=entity_id,
            permission="admin",
        )


async def _ensure_admin(hass: HomeAssistant | None, call: ServiceCall) -> None:
    """Reject service calls initiated by non-admin users."""
    await _ensure_admin_context(hass, getattr(call, "context", None))


def _control_target_reached(data: dict, action: str) -> bool:
    """Return True once read-only telemetry reflects the requested state."""
    if action in ("lock", "unlock", "unlock_start"):
        lock = (data.get("door_status") or {}).get("vehicle_lock_status")
        return lock == (1 if action == "lock" else 0)
    if action in ("climate_on", "climate_off"):
        value = (data.get("hvac_status") or {}).get("air_conditioner_on")
        if value is None:
            return False
        truthy = value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "on")
        return truthy if action == "climate_on" else not truthy
    return False


def _schedule_control_confirmation(hass: HomeAssistant, runtime: NioRuntimeData, action: str) -> None:
    """Confirm an accepted command from telemetry without polling hard.

    The dedicated vehicle WebSocket normally delivers ``cmd_result`` and the
    changed status section immediately. Give it up to two checks first; if the
    WS is disconnected or silent, perform at most one bounded REST verification.
    """
    if action not in ("lock", "unlock", "unlock_start"):
        return

    async def _confirm() -> None:
        rest_checked = False
        for delay in _CONFIRM_DELAYS:
            await asyncio.sleep(delay)
            if runtime.status.last_update_success and _control_target_reached(
                runtime.status.data or {}, action
            ):
                return
            realtime = getattr(runtime, "realtime", None)
            if realtime is not None and realtime.connected:
                continue
            if rest_checked:
                continue
            rest_checked = True
            await _verify_once()
            if runtime.status.last_update_success and _control_target_reached(
                runtime.status.data or {}, action
            ):
                return

        # The WS stayed connected for both checks but did not deliver a state
        # change; fall back once in case the server suppressed a duplicate.
        if not rest_checked:
            await _verify_once()

    async def _verify_once() -> None:
        try:
            await runtime.status.async_refresh()
        except Exception:  # noqa: BLE001 - command was already accepted
            _LOGGER.debug("NIO post-control telemetry refresh failed", exc_info=True)

    hass.async_create_task(_confirm(), name=f"nio_confirm_{action}")

GET_ORDERS_SCHEMA = vol.Schema(
    {
        vol.Optional("device_id"): cv.string,
        vol.Optional("include_cancelled", default=True): cv.boolean,
    }
)

# Developer-only: inject a debug order (a built-in sample or a raw order dict).
INJECT_DEBUG_SCHEMA = vol.Schema(
    {
        vol.Optional("device_id"): cv.string,
        vol.Optional("sample"): vol.In(sorted(DEBUG_SAMPLES)),
        vol.Optional("order"): dict,
    }
)
CLEAR_DEBUG_SCHEMA = vol.Schema({vol.Optional("device_id"): cv.string})


def _runtime_for_device(hass: HomeAssistant, device_id: str | None) -> NioRuntimeData:
    """Resolve the orders runtime for a device_id (or the sole vehicle)."""
    candidates = []
    if device_id:
        device = dr.async_get(hass).async_get(device_id)
        if device is not None:
            for entry_id in device.config_entries:
                entry = hass.config_entries.async_get_entry(entry_id)
                if entry is not None and entry.domain == DOMAIN:
                    candidates.append(entry)
    else:
        candidates = list(hass.config_entries.async_entries(DOMAIN))

    runtimes = [
        e.runtime_data
        for e in candidates
        if isinstance(getattr(e, "runtime_data", None), NioRuntimeData)
    ]
    if not runtimes:
        raise ServiceValidationError(
            "No set-up NIO vehicle found for that device_id"
        )
    if len(runtimes) > 1:
        raise ServiceValidationError(
            "Multiple NIO vehicles configured — pass device_id to choose one"
        )
    return runtimes[0]


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register integration services once (idempotent across config entries)."""
    if hass.services.has_service(DOMAIN, SERVICE_GET_ORDERS):
        return

    async def _get_history(call: ServiceCall) -> ServiceResponse:
        await _ensure_admin(hass, call)
        runtime = _runtime_for_device(hass, call.data.get("device_id"))
        return runtime.history.history_response()

    async def _checkin(call: ServiceCall) -> ServiceResponse:
        await _ensure_admin(hass, call)
        if READ_ONLY_MODE or not CHECKIN_ENABLED:
            raise ServiceValidationError("Check-in is disabled in this deployment")
        runtime = _runtime_for_device(hass, call.data.get("device_id"))
        return await runtime.checkin.async_checkin_once()

    hass.services.async_register(DOMAIN, "checkin", _checkin,
        schema=vol.Schema({vol.Optional("device_id"): cv.string}), supports_response=SupportsResponse.ONLY)

    async def _control(call: ServiceCall) -> ServiceResponse:
        await _ensure_admin(hass, call)
        if READ_ONLY_MODE:
            raise ServiceValidationError("Vehicle controls are disabled in read-only mode")
        if call.data["action"] not in CONTROL_ACTIONS_ENABLED:
            raise ServiceValidationError("This vehicle control action is not enabled")
        runtime = _runtime_for_device(hass, call.data.get("device_id"))
        if not runtime.status.config_entry.options.get("controls_enabled", False):
            raise ServiceValidationError("Vehicle controls are disabled in NIO options")
        if not call.data["confirm"]:
            raise ServiceValidationError("Explicit confirmation is required for a vehicle command")
        if not runtime.status.last_update_success:
            raise ServiceValidationError("Fresh vehicle status is required")
        exterior = runtime.status.data.get("exterior_status") or {}
        # Parked-car commands are routinely issued while the car sleeps and its
        # exterior sample is hours old, so a fresh sample is not required. The
        # vehicle state is still the safety gate: NIO rejects remote commands
        # with ``not_parked`` while the car is resting after a drive, so only
        # the parked state (2) is accepted, not resting (3).
        state = exterior.get("vehicle_state")
        if state != VEHICLE_STATE_PARKED:
            raise ServiceValidationError(
                "Vehicle must be parked before a remote control command "
                "(wait for vehicle state to change from resting to parked)"
            )
        if call.data["action"] in ("unlock", "unlock_start") and not call.data.get("pin"):
            raise ServiceValidationError("Unlock requires the six-digit service PIN")
        try:
            result = await runtime.status.client.async_send_control(
                call.data["action"], call.data.get("temperature"), call.data.get("pin"))
        except NioApiError as err:
            raise ServiceValidationError(str(err)) from err
        if isinstance(result, dict) and result.get("status") in ("accepted", "succeeded"):
            _schedule_control_confirmation(hass, runtime, call.data["action"])
        return result

    hass.services.async_register(DOMAIN, "vehicle_control", _control, supports_response=SupportsResponse.ONLY,
        schema=vol.Schema({vol.Optional("device_id"): cv.string,
            vol.Required("action"): vol.In(["findme", "lock", "unlock", "unlock_start", "climate_on", "climate_off"]),
            vol.Required("confirm", default=False): cv.boolean,
            vol.Optional("temperature"): vol.All(vol.Coerce(float), vol.Range(min=18, max=30)),
            vol.Optional("pin"): cv.string}))

    async def _get_virtual_keys(call: ServiceCall) -> ServiceResponse:
        await _ensure_admin(hass, call)
        runtime = _runtime_for_device(hass, call.data.get("device_id"))
        return await runtime.status.client.async_get_virtual_key_summary()

    hass.services.async_register(DOMAIN, "get_virtual_key_summary", _get_virtual_keys,
        schema=vol.Schema({vol.Optional("device_id"): cv.string}), supports_response=SupportsResponse.ONLY)

    async def _get_maintenance(call: ServiceCall) -> ServiceResponse:
        await _ensure_admin(hass, call)
        runtime = _runtime_for_device(hass, call.data.get("device_id"))
        data = runtime.status.data.get("maintain_status") or {}
        return {"status": data.get("maintain_status"),
                "items": data.get("current_maintenance_list"),
                "sample_time": data.get("sample_time"), "coverage": "current_status"}

    for name, handler in ((SERVICE_GET_HISTORY, _get_history), (SERVICE_GET_MAINTENANCE, _get_maintenance)):
        hass.services.async_register(DOMAIN, name, handler,
            schema=vol.Schema({vol.Optional("device_id"): cv.string}), supports_response=SupportsResponse.ONLY)

    async def _get_service_orders(call: ServiceCall) -> ServiceResponse:
        await _ensure_admin(hass, call)
        runtime = _runtime_for_device(hass, call.data.get("device_id"))
        return runtime.orders.orders_response(
            include_cancelled=call.data["include_cancelled"]
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_ORDERS,
        _get_service_orders,
        schema=GET_ORDERS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    async def _inject_debug_order(call: ServiceCall) -> None:
        await _ensure_admin(hass, call)
        runtime = _runtime_for_device(hass, call.data.get("device_id"))
        sample = call.data.get("sample")
        order = call.data.get("order")
        if order is None and sample is None:
            raise ServiceValidationError(
                "Provide a built-in 'sample' name or a raw 'order' dict"
            )
        raw = dict(order) if order is not None else dict(DEBUG_SAMPLES[sample])
        await runtime.orders.async_inject_debug_order(raw)

    async def _clear_debug_orders(call: ServiceCall) -> None:
        await _ensure_admin(hass, call)
        runtime = _runtime_for_device(hass, call.data.get("device_id"))
        await runtime.orders.async_clear_debug_orders()

    hass.services.async_register(
        DOMAIN, SERVICE_INJECT_DEBUG_ORDER, _inject_debug_order, schema=INJECT_DEBUG_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_CLEAR_DEBUG_ORDERS, _clear_debug_orders, schema=CLEAR_DEBUG_SCHEMA
    )
