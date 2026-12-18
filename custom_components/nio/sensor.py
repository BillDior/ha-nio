"""Sensors for the NIO integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfLength,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import NioConfigEntry, NioDataUpdateCoordinator
from .const import VEHICLE_STATES
from .entity import NioEntity, NioOrdersEntity
from .nio_core.models import sample_datetime
from .nio_core.push import extract_navi


def _section(data: dict[str, Any], section: str, key: str) -> Any:
    value = (data.get(section) or {}).get(key)
    return value


def _achievement_rate(data: dict[str, Any]) -> float | None:
    soc = data.get("soc_status") or {}
    cltc = soc.get("remaining_range")
    actual = soc.get("remaining_actual_range")
    if not cltc or actual is None:
        return None
    return round(actual / cltc * 100, 1)


@dataclass(frozen=True, kw_only=True)
class NioSensorDescription(SensorEntityDescription):
    """Sensor description with a value extractor."""

    value_fn: Callable[[dict[str, Any]], Any]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None


SENSORS: tuple[NioSensorDescription, ...] = (
    # --- parity with the old YAML setup ---
    NioSensorDescription(
        key="battery",
        translation_key="battery",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda d: _section(d, "soc_status", "soc"),
    ),
    NioSensorDescription(
        key="remaining_range",
        translation_key="remaining_range",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        icon="mdi:map-marker-distance",
        value_fn=lambda d: _section(d, "soc_status", "remaining_range"),
    ),
    NioSensorDescription(
        key="remaining_actual_range",
        translation_key="remaining_actual_range",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        icon="mdi:map-marker-distance",
        value_fn=lambda d: _section(d, "soc_status", "remaining_actual_range"),
    ),
    NioSensorDescription(
        key="range_achievement_rate",
        translation_key="range_achievement_rate",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        icon="mdi:percent-circle",
        value_fn=_achievement_rate,
    ),
    NioSensorDescription(
        key="vehicle_state",
        translation_key="vehicle_state",
        device_class=SensorDeviceClass.ENUM,
        options=["driving", "parked", "drive_present", "updating", "unknown"],
        value_fn=lambda d: VEHICLE_STATES.get(
            _section(d, "exterior_status", "vehicle_state"), "unknown"
        ),
    ),
    # --- extended: energy / charging ---
    NioSensorDescription(
        key="charging_power",
        translation_key="charging_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        value_fn=lambda d: _section(d, "soc_status", "charging_power"),
    ),
    # --- extended: climate ---
    NioSensorDescription(
        key="inside_temperature",
        translation_key="inside_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _section(d, "hvac_status", "temperature"),
    ),
    NioSensorDescription(
        key="outside_temperature",
        translation_key="outside_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _section(d, "hvac_status", "outside_temperature"),
    ),
    # --- extended: odometer ---
    NioSensorDescription(
        key="mileage",
        translation_key="mileage",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        icon="mdi:counter",
        value_fn=lambda d: _section(d, "exterior_status", "mileage"),
    ),
    # --- extended: tyres (diagnostic) ---
    *(
        NioSensorDescription(
            key=f"tyre_pressure_{corner}",
            translation_key=f"tyre_pressure_{corner}",
            device_class=SensorDeviceClass.PRESSURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPressure.BAR,
            entity_category=EntityCategory.DIAGNOSTIC,
            icon="mdi:car-tire-alert",
            value_fn=(
                lambda field: lambda d: _section(d, "tyre_status", field)
            )(f"{corner}_wheel_press_bar"),
        )
        for corner in ("front_left", "front_right", "rear_left", "rear_right")
    ),
    # --- extended: firmware (diagnostic) ---
    NioSensorDescription(
        key="fota_version",
        translation_key="fota_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:cellphone-arrow-down",
        value_fn=lambda d: _section(d, "fota_status", "current_version"),
    ),
    *(
        NioSensorDescription(
            key=f"tyre_temperature_{corner}",
            translation_key=f"tyre_temperature_{corner}",
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            value_fn=(lambda field: lambda d: _section(d, "tyre_status", field))(
                f"{corner}_wheel_temp"
            ),
        )
        for corner in ("front_left", "front_right", "rear_left", "rear_right")
    ),
    *(
        NioSensorDescription(
            key=key,
            translation_key=key,
            native_unit_of_measurement=unit,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=(lambda field: lambda d: _section(d, "soc_status", field))(field),
        )
        for key, field, unit in (
            ("charging_current", "charging_current", "A"),
            ("charging_voltage", "charging_voltage", "V"),
            ("charging_limit", "max_soc", PERCENTAGE),
        )
    ),
    *(
        NioSensorDescription(
            key=key,
            translation_key=key,
            icon="mdi:car-seat-heater",
            value_fn=(lambda field: lambda d: _section(d, "heating_status", field))(field),
        )
        for key, field in (
            ("seat_heat_front_left", "seat_heat_frnt_le_sts"),
            ("seat_heat_front_right", "seat_heat_frnt_ri_sts"),
            ("seat_heat_rear_left", "seat_heat_re_le_sts"),
            ("seat_heat_rear_right", "seat_heat_re_ri_sts"),
            ("steering_wheel_heat", "steer_wheel_heat_sts"),
        )
    ),
    *(
        NioSensorDescription(
            key=f"{name}_sample_time",
            translation_key=f"{name}_sample_time",
            device_class=SensorDeviceClass.TIMESTAMP,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=(lambda section: lambda d: sample_datetime(
                _section(d, section, "sample_time")
            ))(section),
        )
        for name, section in (
            ("soc", "soc_status"),
            ("tyre", "tyre_status"),
            ("door", "door_status"),
            ("window", "window_status"),
            ("hvac", "hvac_status"),
            ("exterior", "exterior_status"),
            ("position", "position_status"),
            ("heating", "heating_status"),
        )
    ),
    *(
        NioSensorDescription(
            key=f"window_position_{corner}",
            translation_key=f"window_position_{corner}",
            native_unit_of_measurement=PERCENTAGE,
            value_fn=(lambda field: lambda d: _section(d, "window_status", field))(
                f"win_{corner}_posn"
            ),
        )
        for corner in ("front_left", "front_right", "rear_left", "rear_right")
    ),
    NioSensorDescription(
        key="sunroof_position",
        translation_key="sunroof_position",
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda d: _section(d, "window_status", "sun_roof_posn"),
    ),
    *(
        NioSensorDescription(
            key=key,
            translation_key=key,
            value_fn=(lambda section, field: lambda d: _section(d, section, field))(section, field),
        )
        for key, section, field in (
            ("driving_mode", "exterior_status", "vehl_mode"),
            ("gear", "exterior_status", "gear"),
            ("speed", "exterior_status", "speed"),
            ("parking_active_feature", "exterior_status", "prkg_actv_feature"),
            ("mirror_front_left", "window_status", "mirr_frnt_le_sts"),
            ("mirror_front_right", "window_status", "mirr_frnt_ri_sts"),
            ("sunroof_shade_position", "window_status", "sun_roof_shade_posn"),
            ("cabin_pm25", "hvac_status", "pm_2p5_cabin"),
            ("cabin_filter_active", "hvac_status", "pm_2p5_filter_active"),
            ("overheat_protection_state", "hvac_status", "cbn_ovr_ht_act_sts"),
            ("defrost_state", "hvac_status", "ccu_max_defrst_sts"),
            ("remote_park_mode", "exterior_status", "remote_park_mode"),
            ("air_conditioner_state", "hvac_status", "air_conditioner_on"),
            ("battery_preheat_state", "heating_status", "hv_batt_pre_sts"),
            ("battery_warmup_state", "heating_status", "btry_warm_up_sts"),
            ("seat_vent_front_left", "heating_status", "seat_vent_frnt_le_sts"),
            ("seat_vent_front_right", "heating_status", "seat_vent_frnt_ri_sts"),
            ("seat_vent_rear_left", "heating_status", "seat_vent_re_le_sts"),
            ("seat_vent_rear_right", "heating_status", "seat_vent_re_ri_sts"),
        )
    ),
    *(
        NioSensorDescription(key=key, translation_key=key, native_unit_of_measurement=unit,
            value_fn=(lambda section, field: lambda data: _section(data, section, field))(section, field))
        for key, section, field, unit in (
            ("pet_mode", "offcar_mode_status", "pet_mode", None),
            ("camping_mode", "offcar_mode_status", "camping_mode", None),
            ("power_hold_mode", "offcar_mode_status", "power_hold_mode", None),
            ("defender_mode", "offcar_mode_status", "defender_mode", None),
            ("remote_video_state", "offcar_mode_status", "remote_video", None),
            ("child_presence_state", "offcar_mode_status", "cpd_mode", None),
            ("head_light_state", "light_status", "head_light_on", None),
            ("parking_light_left_state", "light_status", "parking_light_le_on", None),
            ("parking_light_right_state", "light_status", "parking_light_ri_on", None),
            ("day_running_light_state", "light_status", "day_ti_runng_li_sts", None),
            ("low_voltage_battery_soc", "lv_batt_status", "lv_batt_soc", "%"),
            ("low_voltage_battery_voltage", "lv_batt_status", "lv_batt_volt", "V"),
            ("fridge_temperature", "frdg_status", "frdg_cur_t", "°C"),
            ("fridge_state", "frdg_status", "frdg_pwr_sts", None),
        )
    ),
    *(
        NioSensorDescription(key=key, translation_key=key, device_class=SensorDeviceClass.TIMESTAMP,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=(lambda field: lambda data: sample_datetime(data.get(field)))(field))
        for key, field in (("access_token_expiry", "_nio_access_expires_at"),
                           ("refresh_token_expiry", "_nio_refresh_expires_at"))
    ),
    NioSensorDescription(key="response_time", translation_key="response_time", native_unit_of_measurement="ms",
                         value_fn=lambda data: data.get("_nio_response_time_ms")),
    NioSensorDescription(key="controls_enabled", translation_key="controls_enabled",
                         value_fn=lambda data: data.get("_nio_controls_enabled")),
    NioSensorDescription(
        key="maintenance_state", translation_key="maintenance_state",
        value_fn=lambda data: _section(data, "maintain_status", "maintain_status"),
    ),
    NioSensorDescription(
        key="maintenance_item_count", translation_key="maintenance_item_count",
        value_fn=lambda data: len(_section(data, "maintain_status", "current_maintenance_list"))
            if isinstance(_section(data, "maintain_status", "current_maintenance_list"), list) else None,
    ),
    NioSensorDescription(
        key="charger_type", translation_key="charger_type",
        value_fn=lambda data: _section(data, "soc_status", "charger_type"),
    ),
    NioSensorDescription(
        key="v2l_power", translation_key="v2l_power", native_unit_of_measurement="kW",
        value_fn=lambda data: _section(data, "soc_status", "v2l_dischrg_pwr"),
    ),
    NioSensorDescription(
        key="last_fetch_time",
        translation_key="last_fetch_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: sample_datetime(d.get("_nio_fetched_at")),
    ),
    NioSensorDescription(
        key="navi_destination",
        translation_key="navi_destination",
        icon="mdi:navigation-variant-outline",
        value_fn=lambda d: (extract_navi(d) or {}).get("name"),
        attrs_fn=extract_navi,
    ),
    NioSensorDescription(
        key="last_push_time",
        translation_key="last_push_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: sample_datetime(d.get("_nio_push_at")),
    ),
)


def _ms_to_dt(value: Any) -> datetime | None:
    """Epoch-ms (order createTime) → tz-aware datetime for timestamp sensors."""
    if not value:
        return None
    return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)


# Service-order snapshot sensors. They read the orders coordinator's flat
# aggregate (orders.aggregate) rather than the vehicle status payload, and carry
# no state_class — the long-term history is the external `nio:*` statistics, so a
# state_class here would only duplicate it.
ORDERS_SENSORS: tuple[NioSensorDescription, ...] = (
    NioSensorDescription(key="swap_top_station", translation_key="swap_top_station",
                         value_fn=lambda data: data.get("swap_top_station")),
    NioSensorDescription(key="orders_backfill_stalled", translation_key="orders_backfill_stalled",
                         value_fn=lambda data: data.get("backfill_stalled")),
    NioSensorDescription(
        key="orders_coverage",
        translation_key="orders_coverage",
        device_class=SensorDeviceClass.ENUM,
        options=["unknown", "recent", "complete"],
        value_fn=lambda d: d.get("orders_coverage"),
    ),
    NioSensorDescription(
        key="order_total",
        translation_key="order_total",
        value_fn=lambda d: d.get("order_total"),
    ),
    NioSensorDescription(
        key="orders_last_sync",
        translation_key="orders_last_sync",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: sample_datetime(d.get("orders_last_sync")),
    ),
    NioSensorDescription(
        key="swap_total_cost",
        translation_key="swap_total_cost",
        native_unit_of_measurement="CNY",
        icon="mdi:cash-multiple",
        value_fn=lambda d: d.get("swap_total_cost"),
    ),
    NioSensorDescription(
        key="swap_count",
        translation_key="swap_count",
        icon="mdi:battery-sync",
        value_fn=lambda d: d.get("swap_count"),
    ),
    NioSensorDescription(
        key="swap_last_time",
        translation_key="swap_last_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-check-outline",
        value_fn=lambda d: _ms_to_dt(d.get("swap_last_time")),
    ),
    NioSensorDescription(
        key="swap_last_cost",
        translation_key="swap_last_cost",
        native_unit_of_measurement="CNY",
        icon="mdi:cash",
        value_fn=lambda d: d.get("swap_last_cost"),
    ),
    NioSensorDescription(
        key="swap_last_station",
        translation_key="swap_last_station",
        icon="mdi:map-marker",
        value_fn=lambda d: d.get("swap_last_station"),
    ),
    NioSensorDescription(
        key="swap_month_count",
        translation_key="swap_month_count",
        icon="mdi:calendar-sync",
        value_fn=lambda d: d.get("swap_month_count"),
    ),
    NioSensorDescription(
        key="swap_month_cost",
        translation_key="swap_month_cost",
        native_unit_of_measurement="CNY",
        icon="mdi:calendar-month",
        value_fn=lambda d: d.get("swap_month_cost"),
    ),
    NioSensorDescription(
        key="maintenance_count",
        translation_key="maintenance_count",
        icon="mdi:wrench-clock",
        value_fn=lambda d: d.get("maintenance_count"),
    ),
    NioSensorDescription(
        key="maintenance_last_time",
        translation_key="maintenance_last_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:wrench-check",
        value_fn=lambda d: _ms_to_dt(d.get("maintenance_last_time")),
    ),
    NioSensorDescription(
        key="orders_sync",
        translation_key="orders_sync",
        device_class=SensorDeviceClass.ENUM,
        options=["idle", "backfilling", "up_to_date"],
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:database-sync",
        value_fn=lambda d: d.get("sync_status"),
    ),
)


CHECKIN_SENSORS: tuple[NioSensorDescription, ...] = tuple(
    NioSensorDescription(key=key, translation_key=key,
                         value_fn=(lambda name: lambda data: data.get(name))(key))
    for key in ("continuous_days", "checkin_credit", "checkin_status", "checkin_attempt_day", "checked_in_today")
)


HISTORY_SENSORS: tuple[NioSensorDescription, ...] = tuple(
    NioSensorDescription(key=key, translation_key=key, native_unit_of_measurement=unit,
                         value_fn=(lambda name: lambda data: data.get(name))(key))
    for key, unit in (
        ("observed_daily_distance", "km"), ("measured_consumption", "kWh/100km"),
        ("consumption_segment_count", None), ("model_sample_count", None),
        ("predicted_consumption", "kWh/100km"), ("model_training_error", "kWh/100km"),
        ("model_status", None), ("journey_count", None), ("latest_journey_distance", "km"),
        ("history_point_count", None), ("model_validation_mae", "kWh/100km"),
        ("model_validation_count", None), ("model_empirical_90_error", "kWh/100km"),
        ("model_validation_status", None),
    )
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NioConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime = entry.runtime_data
    async_add_entities(
        NioSensor(runtime.status, description) for description in SENSORS
    )
    async_add_entities(
        NioOrdersSensor(runtime.orders, description) for description in ORDERS_SENSORS
    )
    async_add_entities(NioOrdersSensor(runtime.history, description) for description in HISTORY_SENSORS)
    async_add_entities(NioOrdersSensor(runtime.checkin, description) for description in CHECKIN_SENSORS)


class NioSensor(NioEntity, SensorEntity):
    """A coordinator-backed NIO sensor."""

    entity_description: NioSensorDescription

    def __init__(
        self,
        coordinator: NioDataUpdateCoordinator,
        description: NioSensorDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)


class NioOrdersSensor(NioOrdersEntity, SensorEntity):
    """A sensor backed by the orders coordinator's aggregate snapshot."""

    entity_description: NioSensorDescription

    def __init__(self, coordinator, description: NioSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data or {})
