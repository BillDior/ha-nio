import hashlib
from collections.abc import Iterable
from urllib.parse import parse_qsl, urlencode


def compute_signature(
    method: str,
    path: str,
    items: Iterable[tuple[str, str]],
    secret: str,
    authorization: str,
) -> str:
    canonical = "&".join(sorted(f"{key}={value}" for key, value in items if key != "sign"))
    target = f"{method}{path}?{canonical}{secret}{authorization}"
    return hashlib.md5(target.encode("utf-8")).hexdigest()


def resign_query(
    method: str,
    path: str,
    query: str,
    secret: str,
    authorization: str,
    *,
    timestamp: float,
) -> str:
    items = parse_qsl(query, keep_blank_values=True)
    original_timestamps = [value for key, value in items if key == "timestamp"]
    if len(original_timestamps) != 1:
        raise ValueError("A signed request requires exactly one timestamp")
    old_timestamp = original_timestamps[0]
    scale = 1000 if len(old_timestamp) == 13 and old_timestamp.isdigit() else 1
    new_timestamp = str(int(timestamp * scale))
    items = [
        (key, new_timestamp if key == "timestamp" else value)
        for key, value in items
        if key != "sign"
    ]
    signature = compute_signature(method, path, items, secret, authorization)
    return urlencode([*items, ("sign", signature)])
