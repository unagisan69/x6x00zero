"""Read the station data embedded in OpenX6X00's own digital page."""

from contextlib import closing
from http.client import HTTPConnection, HTTPException
import json
import re
import threading

_stations = {}
_lock = threading.Lock()
_pending = set()


def read(host):
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,253}", host):
        raise ValueError("Invalid radio host")
    with closing(HTTPConnection(host, timeout=4)) as client:
        client.request("GET", "/ft8", headers={"Cache-Control": "no-cache"})
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("Radio identity unavailable")
        page = response.read(262144).decode("utf8")
    station = {}
    for key, field, pattern in (
        ("MYCALL", "callsign", r"[A-Z0-9/]{3,15}"),
        ("MYGRID", "grid", r"[A-R]{2}\d{2}(?:[A-X]{2})?"),
    ):
        match = re.search(r"\b" + key + r'\s*=\s*("[^"]*")', page)
        value = json.loads(match[1]).upper().strip() if match else ""
        if not re.fullmatch(pattern, value):
            raise ValueError("Check station on radio")
        station[field] = value
    return station


def current():
    from profiles import ProfileStore

    try:
        return _stations.get(ProfileStore().config()["Host"], {})
    except (ValueError, OSError):
        return {}


def refresh(host=None):
    if host is None:
        from profiles import ProfileStore

        host = ProfileStore().config()["Host"]
    with _lock:
        if host in _pending:
            return
        _pending.add(host)
        _stations.pop(host, None)

    def worker():
        try:
            _stations[host] = read(host)
        except (HTTPException, OSError, ValueError):
            pass
        finally:
            with _lock:
                _pending.discard(host)

    threading.Thread(target=worker, daemon=True).start()


def station_for(host):
    return _stations.get(host, {})


def remember(host, station):
    """Use the verified readback immediately after saving a station change."""
    with _lock:
        _stations[host] = dict(station)
