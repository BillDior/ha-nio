"""The NIO integration."""

from __future__ import annotations

import logging
import ssl
from pathlib import Path

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import NioApiClient, NioOrdersClient
from .capture import missing_critical_fields, reconstruct_query_v1
from .const import (
    CONF_MODEL,
    CONF_QUERY,
    CONF_SIGN_SECRET,
    CONF_TOKEN,
    CONF_USER_AGENT,
    CONF_USER_GUID,
    CONF_VEHICLE_ID,
    DEFAULT_MODEL,
    DOMAIN,
    PUSH_ENABLED,
    REALTIME_ENABLED,
    READ_ONLY_MODE,
)
from .frontend import async_register_card, async_unregister_card
from .coordinator import NioConfigEntry, NioDataUpdateCoordinator, NioRuntimeData
from .orders_coordinator import NioOrdersCoordinator
from .history_coordinator import NioHistoryCoordinator
from .checkin_coordinator import NioCheckinCoordinator
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.SENSOR,
]


def _check_capture_completeness(hass: HomeAssistant, entry: NioConfigEntry) -> None:
    """Raise/clear a repair issue if the capture omits critical field sections.

    A narrow ``field=`` set is the usual cause of sensors stuck at "unknown":
    the server only returns the sections the (sign-locked) query requested, so
    the missing ones can never populate. Re-evaluated on every setup, so the
    issue clears itself once a fuller capture is pasted.
    """
    issue_id = f"incomplete_capture_{entry.entry_id}"
    missing = missing_critical_fields(entry.data.get(CONF_QUERY, ""))
    if missing:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="incomplete_capture",
            translation_placeholders={"fields": ", ".join(missing)},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def _load_security_material(hass: HomeAssistant):
    """Load PIN mTLS, command mTLS, and the E2E signer from the private cert dir."""
    from .e2e import E2eSigner

    certs = Path(hass.config.path("nio-certs"))
    ca = certs / "nio-ca-bundle.pem"

    def context_for(cert_name: str, key_name: str) -> ssl.SSLContext | None:
        cert, key = certs / cert_name, certs / key_name
        if not (cert.is_file() and key.is_file() and ca.is_file()):
            return None
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(str(ca))
        context.load_cert_chain(str(cert), str(key))
        return context

    pin_ssl = context_for("client-cert.pem", "client-key.pem")
    control_ssl = context_for("device-tls-cert.pem", "device-tls-private.pem")
    signer = None
    dk_cert, dk_key = certs / "device-virtualkey-cert.pem", certs / "device-virtualkey-private.pem"
    if dk_cert.is_file() and dk_key.is_file():
        signer = E2eSigner(dk_cert.read_text(encoding="ascii"), dk_key.read_text(encoding="ascii"))
    return pin_ssl, control_ssl, signer


def _load_realtime_ssl_context(hass: HomeAssistant) -> ssl.SSLContext | None:
    """Load the vehicle-bound TLS identity required by the status WebSocket."""
    certs = Path(hass.config.path("nio-certs"))
    ca = certs / "nio-ca-bundle.pem"
    cert = certs / "device-tls-cert.pem"
    key = certs / "device-tls-private.pem"
    if not (ca.is_file() and cert.is_file() and key.is_file()):
        return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(str(ca))
    context.load_cert_chain(str(cert), str(key))
    return context


async def async_setup_entry(hass: HomeAssistant, entry: NioConfigEntry) -> bool:
    """Set up NIO from a config entry."""
    await async_register_card(hass)
    async_register_services(hass)  # idempotent (self-guards on has_service)
    session = async_get_clientsession(hass)
    if READ_ONLY_MODE:
        # Do not load control certificates or the E2E signer into the client.
        # Read-only status requests use the ordinary HTTPS session below.
        pin_ssl = control_ssl = e2e_signer = None
    else:
        pin_ssl, control_ssl, e2e_signer = await hass.async_add_executor_job(_load_security_material, hass)
    realtime_ssl = control_ssl
    if REALTIME_ENABLED and realtime_ssl is None:
        # Read-only WebSocket still needs the vehicle-bound mTLS identity even
        # when control certificates are intentionally not loaded.
        realtime_ssl = await hass.async_add_executor_job(_load_realtime_ssl_context, hass)
    if pin_ssl is None and not READ_ONLY_MODE:
        _LOGGER.info("NIO control certificate not configured; vehicle commands and PIN verification are unavailable")
    client = NioApiClient(
        session,
        token=entry.data[CONF_TOKEN],
        vehicle_id=entry.data[CONF_VEHICLE_ID],
        query=entry.data[CONF_QUERY],
        sign_secret=entry.data.get(CONF_SIGN_SECRET, ""),
        user_agent=entry.data.get(CONF_USER_AGENT, ""),
        user_guid=entry.data.get(CONF_USER_GUID, ""),
        ssl_context=pin_ssl,
        control_ssl_context=control_ssl,
        e2e_signer=e2e_signer,
    )
    coordinator = NioDataUpdateCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    orders_coordinator = NioOrdersCoordinator(
        hass, entry, NioOrdersClient(
            session, token=entry.data[CONF_TOKEN], query=entry.data[CONF_QUERY],
            user_agent=entry.data.get(CONF_USER_AGENT, ""),
            user_guid=entry.data.get(CONF_USER_GUID, ""),
        )
    )
    try:
        await orders_coordinator.async_setup()
    except Exception:  # noqa: BLE001 - orders are non-critical; never block setup
        _LOGGER.exception("NIO orders setup failed; continuing without orders")

    history_coordinator = NioHistoryCoordinator(hass, entry, coordinator)
    await history_coordinator.async_setup()
    checkin_coordinator = NioCheckinCoordinator(hass, entry, client)
    await checkin_coordinator.async_setup()
    realtime = None
    if REALTIME_ENABLED:
        if realtime_ssl is None:
            _LOGGER.warning(
                "NIO realtime WebSocket skipped: vehicle TLS certificate is not configured"
            )
        else:
            from .realtime import NioRealtimeClient

            realtime = NioRealtimeClient(
                hass, entry, coordinator, ssl_context=realtime_ssl
            )
    entry.runtime_data = NioRuntimeData(status=coordinator, orders=orders_coordinator,
                                        history=history_coordinator, checkin=checkin_coordinator,
                                        realtime=realtime)

    if realtime is not None:
        try:
            await realtime.async_start()
            entry.async_on_unload(realtime.async_stop)
        except Exception:  # noqa: BLE001 - realtime is non-critical; polling remains available
            _LOGGER.exception(
                "NIO realtime WebSocket setup failed; adaptive polling remains available"
            )

    if not PUSH_ENABLED:
        # Never call register_client/bind_client or open the legacy MQTT channel.
        _LOGGER.info("NIO legacy MQTT push is disabled")
    else:
        push = None
        try:
            from .push import NioPushClient

            push = NioPushClient(hass, entry, coordinator)
            await push.async_start()
        except Exception:  # noqa: BLE001 - push is non-critical; polling still works
            _LOGGER.exception("NIO push setup failed; continuing without real-time push")
        if push is not None:
            entry.async_on_unload(push.async_stop)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    _check_capture_completeness(hass, entry)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: NioConfigEntry) -> bool:
    """Migrate v1 (per-field) entries to v2 (verbatim query).

    v1 stored device_id/sign/timestamp/app_ver/region separately and the client
    rebuilt the query from them. v2 stores the query string itself. We rebuild
    the *exact* string the v1 client used to send, so an existing, still-valid
    sign keeps validating — the upgrade is seamless and requires no re-sniff.
    """
    if entry.version == 1:
        old = entry.data
        new = {
            CONF_TOKEN: old[CONF_TOKEN],
            CONF_VEHICLE_ID: old[CONF_VEHICLE_ID],
            CONF_QUERY: reconstruct_query_v1(old),
            CONF_MODEL: old.get(CONF_MODEL, DEFAULT_MODEL),
        }
        hass.config_entries.async_update_entry(entry, data=new, version=2)
    return True


async def _async_update_listener(hass: HomeAssistant, entry: NioConfigEntry) -> None:
    """Reload on options change so new intervals apply."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: NioConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: NioConfigEntry) -> None:
    """Remove the card resource once the last NIO entry is deleted."""
    if not hass.config_entries.async_entries(DOMAIN):
        await async_unregister_card(hass)
