"""Read-only OpenX6X00 log view. Radio records never enter local upload queues."""

from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
import re
import threading
import time


def contact(item):
    stamp = item["qso_date"] + item["time_on"].ljust(6, "0")
    start = (
        datetime.strptime(stamp, "%Y%m%d%H%M%S")
        .replace(tzinfo=timezone.utc)
        .timestamp()
    )
    return dict(
        id="radio-" + str(item["file"]) + "-" + str(item["n"]),
        source="radio",
        start=start,
        end=start,
        call=item["call"],
        own_call=item.get("station_callsign") or item.get("operator", ""),
        grid=item.get("gridsquare", ""),
        own_grid=item.get("my_gridsquare", ""),
        band=item.get("band", ""),
        mode=item.get("submode") or item.get("mode", ""),
        dial=round(float(item.get("freq") or 0) * 1e6),
        sent=item.get("rst_sent", ""),
        received=item.get("rst_rcvd", ""),
        comment=item.get("comment", ""),
    )


def fetch(host):
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,253}", host):
        raise ValueError("Invalid host")
    with closing(HTTPConnection(host, timeout=8)) as client:
        client.request("GET", "/api/logs")
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("Radio log unavailable")
        records = json.loads(response.read(16 * 1024 * 1024))["qsos"]
    rows = []
    for item in records:
        try:
            rows.append(contact(item))
        except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
            continue
    return sorted(rows, key=lambda q: q["start"], reverse=True), len(records) - len(
        rows
    )


class RadioLog:
    def __init__(self):
        self.rows = []
        self.status = "OpenX6X00"
        self.host = None
        self.next_read = 0
        self.loading = False

        self._worked_key = None

    def recent_calls(self, band, mode, own, now):
        """Cache only matching, dated QSOs until the next 24-hour boundary."""
        from ft8history import DAY, normal_call

        rows = self.rows
        key = (band, mode, own)
        if (self._worked_key != key or self._worked_rows is not rows
                or not self._worked_at <= now < self._expires):
            calls = set()
            self._worked_at, self._expires = now, float("inf")
            for qso in rows:
                if (str(qso["band"]).lower() != band
                        or str(qso["mode"]).upper() != mode
                        or (own and qso["own_call"] and normal_call(qso["own_call"]) != own)):
                    continue
                stamp = qso["end"]
                if stamp > now:
                    self._expires = min(self._expires, stamp)
                elif now - stamp < DAY:
                    calls.add(normal_call(qso["call"]))
                    self._expires = min(self._expires, stamp + DAY)
            calls.discard("")
            self._worked_rows = rows
            self._worked_key = key
            self._calls = frozenset(calls)
        return self._calls

    def refresh(self, force=False, host=None):
        from profiles import ProfileStore

        now = time.monotonic()
        if not force and now < self.next_read and (host is None or host == self.host):
            return
        host = host or ProfileStore().config()["Host"]
        if host != self.host:
            self.host = host
            self.rows = []
            self.loading = False
        if self.loading:
            return
        self.next_read = now + 30
        self.loading = True
        self.status = "Reading radio log…"

        def run():
            try:
                rows, skipped = fetch(host)
                if host == self.host:
                    self.rows = rows
                    self.status = "OpenX6X00" + (
                        f" · {skipped} unreadable" if skipped else ""
                    )
            except (OSError, HTTPException, ValueError, TypeError, KeyError):
                if host == self.host:
                    self.status = (
                        "Radio offline · cached"
                        if self.rows
                        else "Radio log unavailable"
                    )
            finally:
                if host == self.host:
                    self.loading = False

        threading.Thread(target=run, daemon=True).start()

    def page(self, offset, limit, search):
        query = search.strip().upper()
        rows = self.rows
        if query:
            rows = [q for q in rows if query in q["call"].upper()]
        return rows[offset : offset + limit], len(rows)
