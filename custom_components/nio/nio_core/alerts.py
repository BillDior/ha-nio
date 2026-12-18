from .models import number


def tyre_alert(data: dict, minimum: float, maximum: float) -> bool | None:
    if not 0 < minimum < maximum:
        return None
    section = data.get("tyre_status") or {}
    pressures = [number(section.get(corner + "_wheel_press_bar")) for corner in
                 ("front_left", "front_right", "rear_left", "rear_right")]
    if any(value is not None and not minimum <= value <= maximum for value in pressures):
        return True
    return False if all(value is not None for value in pressures) else None
