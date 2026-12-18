import math
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def sample_datetime(value: Any) -> datetime | None:
    seconds = number(value)
    if seconds is None or seconds <= 0:
        return None
    if seconds > 100_000_000_000:
        seconds /= 1000
    try:
        return datetime.fromtimestamp(seconds, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class TyreReading:
    corner: str
    pressure_bar: float | None
    temperature_c: float | None
    sampled_at: datetime | None

    def age_seconds(self, now: datetime) -> float | None:
        if self.sampled_at is None:
            return None
        return (now - self.sampled_at).total_seconds()


@dataclass(frozen=True, slots=True)
class VehicleSnapshot:
    data: Mapping[str, Any] = field(repr=False)
    received_at: datetime

    @classmethod
    def from_data(
        cls, data: Mapping[str, Any], *, received_at: datetime
    ) -> "VehicleSnapshot":
        if not isinstance(data, Mapping):
            raise ValueError("Vehicle telemetry must be an object")
        if received_at.utcoffset() is None:
            raise ValueError("Receive time must include a timezone")
        return cls(data=deepcopy(dict(data)), received_at=received_at)

    def section(self, name: str) -> Mapping[str, Any]:
        value = self.data.get(name)
        return value if isinstance(value, Mapping) else {}

    def section_sample_time(self, name: str) -> datetime | None:
        return sample_datetime(self.section(name).get("sample_time"))

    def tyres(self) -> tuple[TyreReading, ...]:
        section = self.section("tyre_status")
        sampled_at = self.section_sample_time("tyre_status")
        return tuple(
            TyreReading(
                corner=corner,
                pressure_bar=number(section.get(f"{corner}_wheel_press_bar")),
                temperature_c=number(section.get(f"{corner}_wheel_temp")),
                sampled_at=sampled_at,
            )
            for corner in ("front_left", "front_right", "rear_left", "rear_right")
        )
