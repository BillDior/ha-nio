from .models import number


def checkin_data(payload) -> dict:
    if not isinstance(payload, dict) or payload.get("result_code") != "success":
        raise ValueError("Checkin was not accepted by the official API")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("Missing official checkin data")
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    checked = data.get("checked_in")
    if checked in (0, 1) or isinstance(checked, bool):
        checked = bool(checked)
    else:
        checked = None
    days = number(stats.get("continuous_checkin_days"))
    if days is None:
        days = number(stats.get("continuous_days"))
    return {"checked_in": checked, "continuous_days": int(days) if days is not None and days >= 0 else None,
            "checkin_credit": number(data.get("credit")), "server_time": data.get("server_time")}
