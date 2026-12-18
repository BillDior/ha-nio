import math
from collections.abc import Mapping
from datetime import datetime, timezone, tzinfo
from typing import Any

from .models import number, sample_datetime

MAX_POINTS = 3000
MAX_JOURNEYS = 200


def telemetry_point(data: Mapping[str, Any]) -> dict[str, Any] | None:
    soc = data.get("soc_status") or {}
    exterior = data.get("exterior_status") or {}
    hvac = data.get("hvac_status") or {}
    special = data.get("special_status") or {}
    sampled = sample_datetime(soc.get("sample_time"))
    mileage_sampled = sample_datetime(exterior.get("sample_time"))
    value = number(soc.get("soc"))
    mileage = number(exterior.get("mileage"))
    if sampled is None or mileage_sampled is None or value is None or mileage is None:
        return None
    if not 0 <= value <= 100 or mileage < 0:
        return None
    return {
        "time": sampled.timestamp(), "mileage_time": mileage_sampled.timestamp(),
        "received_time": sample_datetime(data.get("_nio_fetched_at")).timestamp()
            if sample_datetime(data.get("_nio_fetched_at")) else None,
        "soc": value, "mileage": mileage, "state": exterior.get("vehicle_state"),
        "charge_state": soc.get("charge_state"), "swapping": special.get("swapping"),
        "temperature": number(hvac.get("outside_temperature")),
    }


def append_point(points: list[dict], point: dict | None) -> bool:
    if point is None:
        return False
    if points:
        last = points[-1]
        if point["time"] < last["time"]:
            return False
        if point["time"] == last["time"]:
            # A charging/swap event must break a segment even if SOC is cached.
            if point["charge_state"] != last["charge_state"] or point["swapping"] != last["swapping"]:
                points.append(dict(point))
            else:
                return False
        else:
            points.append(dict(point))
    else:
        points.append(dict(point))
    del points[:-MAX_POINTS]
    return True


def driving_segments(points: list[dict], capacity_kwh: float | None) -> list[dict]:
    capacity = number(capacity_kwh)
    result = []
    for before, after in zip(points, points[1:]):
        duration = after["time"] - before["time"]
        distance = after["mileage"] - before["mileage"]
        drop = before["soc"] - after["soc"]
        if not 0 < duration <= 1800 or distance < 1 or drop < 0.2:
            continue
        if any(point.get("received_time") is None or not 0 <= point["received_time"] - point["time"] <= 1800
               for point in (before, after)):
            continue
        if any(abs(point["time"] - point["mileage_time"]) > 120 for point in (before, after)):
            continue
        if any(point["charge_state"] != 0 or point["swapping"] not in (0, False) for point in (before, after)):
            continue
        if not any(point["state"] == 1 for point in (before, after)):
            continue
        speed = distance / duration * 3600
        if not 5 <= speed <= 160:
            continue
        energy = capacity * drop / 100 if capacity is not None and capacity > 0 else None
        consumption = energy / distance * 100 if energy is not None else None
        if consumption is not None and not 2 <= consumption <= 80:
            continue
        temperatures = [point["temperature"] for point in (before, after) if point["temperature"] is not None]
        result.append({
            "start_time": before["time"], "end_time": after["time"],
            "distance_km": distance, "soc_drop": drop, "speed_kmh": speed,
            "temperature_c": sum(temperatures) / len(temperatures) if temperatures else None,
            "energy_kwh": energy, "consumption_kwh_100km": consumption,
        })
    return result


def normalize_journey(raw: Mapping[str, Any]) -> dict | None:
    trip_id = raw.get("trip_id")
    start = sample_datetime(raw.get("start_time"))
    end = sample_datetime(raw.get("end_time"))
    distance = number(raw.get("trip_odometer"))
    if not isinstance(trip_id, str) or not trip_id or start is None or end is None or end <= start:
        return None
    if distance is None or distance < 0:
        return None
    locations = {}
    for key in ("start_location", "end_location"):
        location = raw.get(key)
        if isinstance(location, Mapping):
            locations[key] = {name: location[name] for name in ("latitude", "longitude", "name", "address") if name in location}
    return {
        "trip_id": trip_id, "start_time": start.timestamp(), "end_time": end.timestamp(),
        "distance_km": distance, "duration_minutes": (end - start).total_seconds() / 60,
        "average_speed_kmh": number(raw.get("avg_speed")), "maximum_speed_kmh": number(raw.get("max_speed")),
        **locations,
    }


def merge_journey(journeys: list[dict], journey: dict | None) -> bool:
    if journey is None:
        return False
    previous = next((item for item in journeys if item["trip_id"] == journey["trip_id"]), None)
    if previous == journey:
        return False
    journeys[:] = [item for item in journeys if item["trip_id"] != journey["trip_id"]]
    journeys.append(dict(journey))
    journeys.sort(key=lambda item: item["start_time"])
    del journeys[:-MAX_JOURNEYS]
    return True


def observed_daily_distance(points: list[dict], now: datetime, time_zone: tzinfo) -> float | None:
    local_date = now.astimezone(time_zone).date()
    total = 0.0
    observed = False
    for before, after in zip(points, points[1:]):
        dates = [datetime.fromtimestamp(p["mileage_time"], timezone.utc).astimezone(time_zone).date()
                 for p in (before, after)]
        if any(date != local_date for date in dates):
            continue
        duration = after["mileage_time"] - before["mileage_time"]
        distance = after["mileage"] - before["mileage"]
        if 0 < duration <= 1800 and 0 <= distance <= duration / 3600 * 160:
            observed = True
            total += distance
    return round(total, 2) if observed else None


def daily_history(points: list[dict], capacity: float | None, time_zone: tzinfo) -> list[dict]:
    days: dict[str, dict] = {}
    for point in points:
        date = datetime.fromtimestamp(point["mileage_time"], timezone.utc).astimezone(time_zone).date().isoformat()
        row = days.setdefault(date, {"date": date, "distance_km": None, "energy_kwh": None, "samples": 0})
        row["samples"] += 1
    for before, after in zip(points, points[1:]):
        date_before = datetime.fromtimestamp(before["mileage_time"], timezone.utc).astimezone(time_zone).date().isoformat()
        date_after = datetime.fromtimestamp(after["mileage_time"], timezone.utc).astimezone(time_zone).date().isoformat()
        duration = after["mileage_time"] - before["mileage_time"]
        distance = after["mileage"] - before["mileage"]
        if date_before == date_after and 0 < duration <= 1800 and 0 <= distance <= duration / 3600 * 160:
            row = days[date_after]
            row["distance_km"] = round((row["distance_km"] or 0) + distance, 2)
    for segment in driving_segments(points, capacity):
        date_before = datetime.fromtimestamp(segment["start_time"], timezone.utc).astimezone(time_zone).date().isoformat()
        date_after = datetime.fromtimestamp(segment["end_time"], timezone.utc).astimezone(time_zone).date().isoformat()
        if date_before == date_after and segment["energy_kwh"] is not None:
            row = days[date_after]
            row["energy_kwh"] = round((row["energy_kwh"] or 0) + segment["energy_kwh"], 3)
    return sorted(days.values(), key=lambda row: row["date"])


def fit_consumption_model(segments: list[dict]) -> dict | None:
    samples = [s for s in segments if s["consumption_kwh_100km"] is not None and s["temperature_c"] is not None]
    if len(samples) < 12:
        return None
    rows = [[1.0, s["speed_kmh"] / 100, (s["temperature_c"] - 20) / 20] for s in samples]
    targets = [s["consumption_kwh_100km"] for s in samples]
    matrix = [[sum(row[i] * row[j] for row in rows) + (0.5 if i == j and i > 0 else 0)
               for j in range(3)] for i in range(3)]
    vector = [sum(row[i] * target for row, target in zip(rows, targets)) for i in range(3)]
    augmented = [row + [target] for row, target in zip(matrix, vector)]
    for column in range(3):
        pivot = max(range(column, 3), key=lambda index: abs(augmented[index][column]))
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        if abs(divisor) < 1e-10:
            return None
        augmented[column] = [value / divisor for value in augmented[column]]
        for index in range(3):
            if index == column:
                continue
            factor = augmented[index][column]
            augmented[index] = [value - factor * base for value, base in zip(augmented[index], augmented[column])]
    weights = [augmented[index][3] for index in range(3)]
    error = math.sqrt(sum((sum(w * x for w, x in zip(weights, row)) - target) ** 2
                          for row, target in zip(rows, targets)) / len(rows))
    return {
        "version": 1, "algorithm": "ridge", "features": ["bias", "speed_kmh/100", "(temperature_c-20)/20"],
        "weights": weights, "sample_count": len(samples), "training_rmse": error,
        "speed_bounds": [min(s["speed_kmh"] for s in samples), max(s["speed_kmh"] for s in samples)],
        "temperature_bounds": [min(s["temperature_c"] for s in samples), max(s["temperature_c"] for s in samples)],
    }


def calibration_report(segments: list[dict]) -> dict:
    samples = [segment for segment in segments if segment["consumption_kwh_100km"] is not None
               and segment["temperature_c"] is not None]
    if len(samples) < 40:
        return {"status": "insufficient_samples", "validation_count": 0, "validation_mae": None,
                "empirical_90_error": None}
    split = int(len(samples) * 0.75)
    model = fit_consumption_model(samples[:split])
    if model is None:
        return {"status": "insufficient_samples", "validation_count": 0, "validation_mae": None,
                "empirical_90_error": None}
    errors = []
    for sample in samples[split:]:
        predicted = predict_consumption(model, sample["speed_kmh"], sample["temperature_c"])
        if predicted is not None:
            errors.append(abs(predicted - sample["consumption_kwh_100km"]))
    if len(errors) < 10:
        return {"status": "outside_training_range", "validation_count": len(errors), "validation_mae": None,
                "empirical_90_error": None}
    errors.sort()
    return {"status": "chronological_holdout", "validation_count": len(errors),
            "validation_mae": round(sum(errors) / len(errors), 2),
            "empirical_90_error": round(errors[min(len(errors)-1, math.ceil(0.9*(len(errors)+1))-1)], 2)}


def predict_consumption(model: dict | None, speed: float | None, temperature: float | None) -> float | None:
    speed = number(speed)
    temperature = number(temperature)
    if model is None or speed is None or temperature is None:
        return None
    if not model["speed_bounds"][0] <= speed <= model["speed_bounds"][1]:
        return None
    if not model["temperature_bounds"][0] <= temperature <= model["temperature_bounds"][1]:
        return None
    value = sum(w * x for w, x in zip(model["weights"], [1, speed / 100, (temperature - 20) / 20]))
    return round(value, 2) if 2 <= value <= 80 else None


def history_summary(points: list[dict], journeys: list[dict], capacity: float | None,
                    now: datetime, time_zone: tzinfo) -> dict:
    segments = driving_segments(points, capacity)
    energetic = [s for s in segments if s["energy_kwh"] is not None]
    distance = sum(s["distance_km"] for s in energetic)
    measured = sum(s["energy_kwh"] for s in energetic) / distance * 100 if distance else None
    model = fit_consumption_model(segments)
    calibration = calibration_report(segments)
    last = segments[-1] if segments else None
    prediction = predict_consumption(model, last["speed_kmh"], last["temperature_c"]) if last else None
    return {
        "observed_daily_distance": observed_daily_distance(points, now, time_zone),
        "measured_consumption": round(measured, 2) if measured is not None else None,
        "consumption_segment_count": len(energetic), "model_sample_count": model["sample_count"] if model else len([
            s for s in energetic if s["temperature_c"] is not None]),
        "predicted_consumption": prediction, "model_training_error": round(model["training_rmse"], 2) if model else None,
        "model_status": "experimental" if prediction is not None else "collecting",
        "journey_count": len(journeys), "latest_journey_distance": journeys[-1]["distance_km"] if journeys else None,
        "latest_journey_time": datetime.fromtimestamp(journeys[-1]["end_time"], timezone.utc) if journeys else None,
        "history_point_count": len(points), "model": model,
        "model_validation_mae": calibration["validation_mae"],
        "model_validation_count": calibration["validation_count"],
        "model_empirical_90_error": calibration["empirical_90_error"],
        "model_validation_status": calibration["status"],
    }
