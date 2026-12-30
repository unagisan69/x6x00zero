"""OpenX6X00 panel protocol. No host audio or PTT in digital mode."""

import contextlib
import math
import radio_identity
from ft8qso import call_fields
from native_auto import Rounds, directed_fields
import json
import os
import re
import select
import socket
import struct
import sys
import tempfile
import threading
import time
from collections import deque
from types import SimpleNamespace

from digital import protocol
from ft8 import Message
from models import PROFILES
from radio import connect
from websocket import WebSocketTimeoutException
from runtime import config_directory


def read_remote_frame(ws):
    """Yield to safety checks while websocket-client buffers a partial frame."""
    previous = ws.gettimeout()
    try:
        ws.settimeout(0.1)
        try:
            message = ws.recv()
        except WebSocketTimeoutException:
            return None
        if not message:
            raise ConnectionError("Remote closed")
        return message
    finally:
        ws.settimeout(previous)


def tcp_status(ws):
    """Linux TCP_INFO, from the stable first 104 bytes of struct tcp_info."""
    if not sys.platform.startswith("linux") or not hasattr(socket, "TCP_INFO"):
        return {}
    try:
        raw = ws.sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 104)
        if not isinstance(raw, bytes) or len(raw) < 104:
            return {}
        return {
            name: struct.unpack_from("=I", raw, offset)[0]
            for name, offset in (
                ("unacked", 24),
                ("lost", 32),
                ("last_data_ms", 52),
                ("last_ack_ms", 56),
                ("rtt_us", 68),
                ("total_retrans", 100),
            )
        }
    except (AttributeError, OSError, TypeError):
        return {}


def save_auto_stop(data):
    """Keep disk I/O off the Remote worker while it requests Stop."""
    save_diagnostic("last-auto-stop.json", data)


def save_diagnostic(filename, data):
    temp = None
    try:
        folder = config_directory()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as out:
            temp = out.name
            json.dump(data, out, allow_nan=False)
        os.replace(temp, folder / filename)
    except (OSError, ValueError, TypeError):
        if temp:
            with contextlib.suppress(OSError):
                os.unlink(temp)


def save_disconnect(data):
    save_diagnostic("last-remote-disconnect.json", data)


def token_path(host, port):
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,253}", host):
        raise ValueError("Invalid radio host")
    return config_directory() / f"remote-{host.lower()}-{int(port)}.token"


def save_token(host, port, token):
    if not re.fullmatch(r"[0-9a-fA-F]{32}", token):
        raise ValueError("Unexpected session format")
    path = token_path(host, port)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(token.encode("ascii"))
    os.replace(f.name, path)


def pair(host, port, ask):
    def wait(prefix):
        until = time.monotonic() + 8
        while time.monotonic() < until:
            frame = ws.recv()
            if isinstance(frame, str):
                if frame.startswith("err "):
                    raise ValueError(frame[4:])
                if frame.startswith(prefix):
                    return frame.split()
        raise ValueError("Radio did not answer")

    with contextlib.closing(connect(host, port)) as ws:
        ws.send("screen 0")
        ws.send("pair?")
        wait("pairing ")
        code = ask()
        if not code:
            return False
        if not re.fullmatch("[0-9]{6}", code):
            raise ValueError("Expected six digits")
        ws.send("pair " + code + " x6x00zero")
        reply = wait("paired ")
        save_token(host, port, reply[1])
        return True


def desktop_pair(host, port, root):
    from tkinter.simpledialog import askstring

    return pair(
        host,
        port,
        lambda: askstring(
            "Pair x6x00zero",
            "Enter the six digits shown on " + host,
            show="*",
            parent=root,
        ),
    )


def subscribe(ws, host, port):
    ws.send("screen 0")
    path = token_path(host, port)
    if path.exists():
        token = path.read_text().strip()
        if re.fullmatch(r"[0-9a-fA-F]{32}", token):
            ws.send("auth " + token)
    ws.send("panel 1")
    ws.send("ft8 wf 1")


class PanelVolume:
    """Coalesce keypad presses while a Remote panel update is in flight."""

    def __init__(self):
        self.maximum = self.level = self.target = None
        self.previous = 1
        self.until = 0
        self.dirty = False
        self.lock = threading.Lock()

    def observe(self, level):
        with self.lock:
            self.level = level
            if level == self.target and not self.dirty:
                self.target = None

    def adjust(self, step):
        with self.lock:
            if (
                type(self.level) is not int
                or not self.maximum
                or not 0 <= self.level <= self.maximum <= 100
            ):
                return "Waiting for radio volume"
            now = time.monotonic()
            level = (
                self.target
                if self.target is not None and now < self.until
                else self.level
            )
            if step:
                level = max(0, min(self.maximum, level + step))
            elif level:
                self.previous, level = level, 0
            else:
                level = min(self.previous, self.maximum)
            self.target = level
            self.until = now + 1
            self.dirty = True
            return f"Radio volume {level}/{self.maximum}" if level else "Radio muted"

    def flush(self, ws, permitted):
        with self.lock:
            if not self.dirty:
                return
            self.dirty = False
            if not permitted or time.monotonic() >= self.until:
                self.target = None
                return
            level = self.target
        ws.send(f"set vol {level}")


class AntennaTune:
    """One internal ATU press. The Remote 'tune' lease is for external tuners."""

    def __init__(self, dial, now):
        self.dial = dial
        self.phase = "settle"
        self.after = now + 0.6
        self.deadline = now + 4
        self.held = False
        self.cancelled = self.finished = False
        self.status = "ATU pending · transmits RF"

    def release(self, ws):
        if self.held:
            ws.send("key ATU 0")
            self.held = False

    def step(self, ws, now, p, permitted, disarm=False):
        """Return a terminal status or None while waiting for panel feedback."""
        if self.cancelled and self.phase in ("settle", "disarm", "enable"):
            return "ATU cancelled"
        if (
            self.cancelled
            or not permitted
            or p.get("freq") != self.dial
            or p.get("tune") != 0
            or p.get("atu") not in (0, 1)
            or p.get("tx") not in (0, 1)
            or now > self.deadline
        ):
            self.release(ws)
            return "ATU interrupted · check radio"
        if self.phase in ("press", "wait", "carrier"):
            if disarm:
                self.release(ws)
                return "ATU interrupted · check TX"
            if p["tx"]:
                self.release(ws)
                if self.phase != "carrier":
                    self.phase = "carrier"
                    self.deadline = now + 30
                    self.status = "ATU tuning · monitor radio"
            elif self.phase == "carrier":
                self.finished = bool(p["atu"])
                return (
                    "ATU back in RX · check SWR"
                    if p["atu"]
                    else "ATU off · check radio"
                )
            elif self.held and now >= self.after:
                self.release(ws)
                self.phase = "wait"
            return None
        if p["tx"] or (disarm and self.phase == "enable"):
            return "ATU skipped · TX busy"
        if disarm:
            if self.phase != "disarm":
                ws.send("ft8 stop")
                self.phase = "disarm"
            return None
        if now < self.after:
            return None
        if not p["atu"]:
            if self.phase != "enable":
                ws.send("set atu 1")
                self.phase = "enable"
            return None
        # A long press runs the radio's own cycle. Release cannot abort a
        # cycle already underway. Never retry a missing acknowledgement.
        self.held = True
        self.phase = "press"
        self.after = now + 1.6
        self.deadline = now + 6
        self.status = "ATU starting · monitor radio"
        ws.send("key ATU 1")
        return None


class RemoteDigital:
    """One worker owns Remote. The two interfaces share this live session."""

    native = True
    recovering = tx_enabled = False
    saved_qso = scope = None
    qso_revision = session_revision = 0
    clock_status = "Radio clock"
    sequence = SimpleNamespace(enabled=False)

    def __init__(self, mode, book=None):
        self.spec = protocol(mode)
        self.book = book
        self.proto = int(mode == "FT8")
        self.sync_since = None
        self.sync_id = self.sync_at = None
        self.monitor_only = False
        self.stage = "connect"
        self.status = "Connecting Remote"
        self.panel = {}
        self.ft = {}
        self.volume = PanelVolume()
        self.radio_state = {}
        self.frequency = None
        self.control = self.authorized = self.may_tx = False
        self.rows = deque(maxlen=400)
        self.waterfall = deque(maxlen=120)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.thread = None
        self.meter = self.last_row = -float("inf")
        self.started = self.stop_due = self.pending = None
        self.selection_error = None
        self.owned = self.opened = False
        self.band_steps = 0
        self.band_pause = 0
        self.claimed = False
        self.changes = 0
        self.tone_start = self.slot_due = self.last_rf = None
        self.last_ping = 0
        self.last_frame = self.last_tick = None
        self.loop_gap = 0
        self.probe_at = self.probe_rtt = None
        self.probe_id = 0
        self.ready_at = float("inf")
        self.target = None
        self.waiting = None
        self.rounds = None
        self.host = None
        self.max_power = 10
        self.offset = None
        self.latest_id = 0
        self.last_log_event = None
        self.last_directed_tx = None
        self.tone_message = self.tone_repeats = None
        self.worked = set()
        from radio_log import RadioLog
        self.filter_log = RadioLog()
        self.logged_times = {}
        self.recent_filter = (None, frozenset())
        self.atu = None
        self.atu_startup = self.atu_band = False
        self.atu_notice = 0

    @property
    def tuning(self):
        return self.atu is not None

    def request_atu(self, dial):
        if (
            not self.ready
            or not self.control
            or not self.may_tx
            or self.sending
            or self.active
            or self.auto_active
            or self.tuning
            or self.stop_due
            or self.stop.is_set()
            or self.waiting
            or self.frequency != dial
            or not self.valid_power()
            or self.radio_state.get("tx_fault")
            or self.ft.get("next")
            or self.panel.get("atu") not in (0, 1)
        ):
            self.status = "ATU unavailable · check RX and control"
            return False
        self.atu_startup = False
        self.offset = None
        self.atu = AntennaTune(dial, time.monotonic())
        self.radio_state["tuner"] = 2
        self.status = self.atu.status
        return True

    @property
    def current_partner(self):
        """Use the radio's armed destination, never a disarmed suggestion."""
        f = self.ft
        if not (f.get("tx") or f.get("sending")) or self.stop_due:
            return ""
        parts = f.get("next", "").split()
        if parts:
            return parts[0].strip("<>") if len(parts) >= 2 and parts[0] != "CQ" else ""
        rounds = self.rounds
        return rounds.partner if rounds and f.get("qso") else ""

    def short_tx(self, now, elapsed, frame):
        # Save timing evidence without recording the message or either callsign.
        due = self.slot_due
        end = (
            due + self.spec.tx_offset + self.spec.duration if due is not None else None
        )

        def delta(a, b):
            return (
                round(a - b, 3)
                if a is not None and b is not None and math.isfinite(a - b)
                else None
            )

        detail = dict(
            utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            mode=self.spec.name,
            duration_s=round(elapsed, 3),
            start_after_slot_s=delta(self.tone_start, due),
            stop_vs_expected_end_s=delta(now, end),
            last_rf_vs_expected_end_s=delta(self.last_rf, end),
            rf_age_s=delta(now, self.last_rf),
            meter_age_s=delta(now, self.meter),
            max_loop_gap_s=round(self.loop_gap, 3),
            armed=bool(frame.get("tx")),
            automatic=self.rounds is not None,
            control=self.control,
            may_tx=self.may_tx,
        )
        why = (
            "no RF confirmed"
            if self.last_rf is None
            else (
                "slot unverified"
                if due is None
                else (
                    "RF not confirmed at end"
                    if self.last_rf < end - 0.5
                    else "check radio"
                )
            )
        )
        self.fault(f"Short TX {elapsed:.1f}s · {why}")
        if self.host:
            threading.Thread(
                target=save_diagnostic, args=("last-short-tx.json", detail), daemon=True
            ).start()

    @property
    def auto_active(self):
        return self.rounds is not None

    @property
    def automation_action(self):
        return "auto_cq" if self.auto_active else None

    @property
    def sending(self):
        return bool(
            self.ft.get("sending")
            or self.radio_state.get("ptt")
            or self.panel.get("tx")
            or self.panel.get("tune")
        )

    def valid_power(self):
        power = self.panel.get("pwr")
        return (
            type(power) in (float, int)
            and math.isfinite(power)
            and 0 < power <= self.max_power
        )

    def offset_ok(self):
        return (
            self.ready
            and self.control
            and self.may_tx
            and not self.sending
            and not self.tuning
            and not self.pending
            and not self.stop_due
            and not self.target
            and not self.radio_state.get("tx_fault")
            and self.waterfall
            and time.monotonic() - self.waterfall[-1][0] < 3
        )

    def set_offset(self, fraction=None, step=0):
        with self.lock:
            if self.offset is not None or not self.offset_ok():
                return False
            _, lo, hi, _ = self.waterfall[-1]
            hz = (
                round(lo + fraction * (hi - lo))
                if fraction is not None
                else self.ft["txf"] + step
            )
            if max(200, lo) <= hz <= min(2800, hi):
                self.offset = hz
                self.offset_phase = None
                self.offset_deadline = time.monotonic() + 3
                return True
            return False

    def start(self, settings):
        host, _, port, model = settings
        self.host = host
        self.atu_startup = True
        radio_identity.refresh(host)
        self.radio_state["profile"] = PROFILES[model]
        self.thread = threading.Thread(target=self.run, args=(host, port), daemon=True)
        self.thread.start()

    def busy(self):
        return bool(self.thread and self.thread.is_alive() and not self.stop.is_set())

    def displayed_frequency(self):
        return self.frequency

    @property
    def active(self):
        return bool(
            self.pending
            or self.owned
            or (self.ft.get("tx") and self.ft.get("next"))
            or self.ft.get("sending")
            or self.ft.get("cq")
        )

    @property
    def ready(self):
        return (
            self.sync_since is None
            and self.target is None
            and self.ft.get("open") == 1
            and self.ft.get("proto") == self.proto
            and self.ft.get("slot") == self.spec.period * 1000
            and self.panel.get("mode") == 3
            and self.panel.get("app") == self.spec.name
            and self.frequency in dict(self.spec.bands).values()
            and time.monotonic() - self.meter < 2
        )

    def activate(self, active=True, clear=False):
        if clear:
            with self.lock:
                self.rows.clear()
                self.waterfall.clear()
                self.offset = None
                self.latest_id = 0
                self.worked.clear()

    def visible_worked(self, band, settings, local):
        """Called on the display thread. The Remote worker never fetches a log."""
        from ft8history import DAY

        if not (settings.get("hide_worked") and settings.get("worked_24h") and band):
            return local
        own = settings.get("callsign", "").upper()
        if self.host and not self.sending and not self.tuning:
            self.filter_log.refresh(host=self.host)
        now = time.time()
        logged = self.filter_log.recent_calls(band, self.spec.name, own, now)
        with self.lock:
            live = {call for (b, station, call), stamp in self.logged_times.items()
                    if b == band and station == own and 0 <= now - stamp < DAY}
        calls = logged.union(local, live)
        self.recent_filter = (self.frequency, calls)
        return calls

    def snapshot(self):
        with self.lock:
            rows = [m for m, _, _ in self.rows]
        return (
            rows,
            self.spec.name
            + " · "
            + str(self.ft.get("txf", "—"))
            + " Hz · Set "
            + str(self.panel.get("pwr", "—"))
            + " W · "
            + radio_identity.station_for(self.host).get("callsign", "—"),
            (time.time() % self.spec.period / self.spec.period),
        )

    def row(self, r, now):
        if isinstance(r.get("id"), int):
            self.latest_id = max(self.latest_id, r["id"])
        if not self.ready or now < self.ready_at or r.get("t") not in (2, 3, 4, 5):
            return
        match = re.fullmatch(r"(\d\d):(\d\d):(\d\d)\s+(.+)", r["x"])
        if not match or not isinstance(r.get("id"), int) or r["id"] <= 0:
            return
        h, m, s = map(int, match.groups()[:3])
        wall = time.time()
        stamp = wall // 86400 * 86400 + h * 3600 + m * 60 + s
        if stamp > wall + 43200:
            stamp -= 86400
        if not -2 <= wall - stamp < 90:
            return
        msg = Message(
            round(stamp / self.spec.period),
            int(r["f"]),
            match[4].strip(),
            int(r["snr"]),
            r["t"] == 5,
            to_me=r["t"] == 4,
        )
        if not any(i == r["id"] for _, i, _ in self.rows):
            self.rows.append((msg, r["id"], now))
            self.last_row = now
            if r.get("w"):
                self.worked.add(call_fields(msg)[0])
            if self.rounds:
                self.rounds.hear(msg)

    def receive(self, msg):
        now = time.monotonic()
        self.last_frame = now
        if isinstance(msg, bytes):
            if len(msg) >= 8 and msg[:2] == b"\xfd\xff":
                _, n, lo, hi = struct.unpack_from("<4H", msg)
                if 0 < n <= 2048 and len(msg) == n + 8 and lo < hi and self.ready:
                    self.waterfall.append((now, lo, hi, msg[8:]))
            return
        k, _, value = msg.partition(" ")
        if k == "pong" and self.probe_at is not None and value == str(self.probe_id):
            self.probe_rtt = now - self.probe_at
        elif k == "role":
            role, tx, *_ = value.split()
            self.authorized = role in ("operate", "admin")
            self.may_tx = self.authorized and tx == "1"
        elif k == "volmax":
            self.volume.maximum = int(value)
        elif k == "pwrmax":
            maximum = float(value) / 10
            self.max_power = min(10, maximum) if math.isfinite(maximum) else 0
        elif k == "ctl":
            self.control = value.startswith("browser ") and value.endswith(" 1")
            if self.owned and not self.control:
                if self.rounds:
                    return self.stop_auto("Control lost. Stop on radio", now)
                self.fault("Control lost. Stop on radio")
        elif k == "state":
            p = json.loads(value)
            if self.frequency != p["freq"] or self.panel.get("app") != p["app"]:
                self.activate(clear=True)
                self.session_revision += 1
            self.volume.observe(p.get("vol"))
            self.panel = p
            self.frequency = p["freq"]
            self.radio_state.update(
                mode=1 if p["mode"] == 3 else -1,
                data_mode=int(p["mode"] == 3),
                ptt=bool(p["tx"]),
                power=p.get("pwr"),
            )
        elif k == "tx":
            self.radio_state["ptt"] = value == "1"
        elif k in ("m", "t"):
            numbers = list(map(float, value.split()))
            if not all(map(math.isfinite, numbers)) or len(numbers) != (
                3 if k == "t" else 1
            ):
                raise ValueError("Invalid meter")
            self.meter = now
            self.loop_gap = 0
            self.probe_at = self.probe_rtt = None
            if k == "t":
                if self.owned and self.tone_start is not None and numbers[0] > 0:
                    self.last_rf = now
                for name, number in zip(("watts", "swr", "alc"), numbers):
                    self.radio_state[name] = number
                    self.radio_state[name + "_at"] = now
                if self.owned and (numbers[0] > self.limit or numbers[1] > 2):
                    self.fault("Power or SWR limit")
        elif k == "ft8":
            f = json.loads(value)
            if (self.ft.get("open"), self.ft.get("proto")) != (f["open"], f["proto"]):
                self.activate(clear=True)
                self.session_revision += 1
            # logged_s ticks on every panel update. Only signal new saves,
            # never replay the most recent contact when attaching to a radio.
            call, age = f.get("logged"), f.get("logged_s", -1)
            if call and 0 <= age < 30:
                last = self.last_log_event
                if not last or last[0] != call or now - age > last[1] + 2:
                    self.last_log_event = call, now - age
                    if (
                        self.ft.get("open")
                        and f["open"]
                        and self.ft.get("proto") == f["proto"]
                        and age < 8
                    ):
                        band = next(
                            (b for b, hz in self.spec.bands if hz == self.frequency), ""
                        )
                        self.saved_qso = dict(
                            call=call, source="radio", mode=self.spec.name, band=band
                        )
                        self.qso_revision += 1
                        self.worked.add(call)
                        own = radio_identity.station_for(self.host).get("callsign", "")
                        self.logged_times[band, own, call] = time.time() - age
                        self.filter_log.next_read = 0
                        # Do not upload observer notifications or a prior session's log.
                        if (
                            self.book
                            and self.host
                            and self.control
                            and not self.monitor_only
                            and own
                            and band
                            and self.last_directed_tx
                        ):
                            partner, dial, when = self.last_directed_tx
                            if (
                                dial == self.frequency
                                and call.strip("<>") == partner
                                and 0 <= now - when <= 3 * self.spec.period
                            ):
                                self.book.radio_saved(
                                    self.host,
                                    own,
                                    partner,
                                    band,
                                    self.spec.name,
                                    dial,
                                    time.time() - age,
                                )
                                self.last_directed_tx = None
            complete = False
            # Remote's "in" is milliseconds to the upcoming slot. Zero can
            # also mean the slot is underway. Keep the least delayed positive
            # countdown for this exact message, never the host's wall clock.
            if self.owned and not f["sending"] and self.tone_start is None:
                if not f["tx"] or not f.get("next") or f["next"] != self.ft.get("next"):
                    self.slot_due = None
                remaining = f.get("in", -1)
                if f["tx"] and f.get("next") and 0 < remaining <= 3000:
                    # A delayed final panel frame must not push a known slot later.
                    due = now + remaining / 1000
                    if self.slot_due is None or abs(self.slot_due - due) > 0.5:
                        self.slot_due = due
                    else:
                        self.slot_due = min(self.slot_due, due)
            if self.owned and f["sending"] and not self.ft.get("sending"):
                self.tone_start = now
                self.last_rf = None
                parts = f.get("next", "").split()
                if len(parts) >= 2 and parts[0] != "CQ":
                    self.last_directed_tx = (parts[0].strip("<>"), self.frequency, now)
                self.tone_message = f.get("next")
                self.tone_repeats = f.get("rep")
                if f.get("next") != self.ft.get("next"):
                    self.slot_due = None
            if self.owned and not f["sending"] and self.tone_start is not None:
                elapsed = now - self.tone_start
                complete = elapsed >= self.spec.duration - 1
                # An immediate response may start after the boundary, with
                # only in=0 reported. A confirmed repeat of the same message
                # fixes the previous slot exactly two periods earlier.
                remaining = f.get("in", -1)
                if (
                    not complete
                    and self.slot_due is None
                    and f["tx"]
                    and self.tone_message
                    and f.get("next") == self.tone_message
                    and isinstance(self.tone_repeats, int)
                    and self.tone_repeats > 1
                    and f.get("rep") == self.tone_repeats - 1
                    and f.get("slot") == round(self.spec.period * 1000)
                    and 0 < remaining < 2000 * self.spec.period
                ):
                    self.slot_due = now + remaining / 1000 - 2 * self.spec.period
                # Native tx_worker can trim up to one fifth from the front
                # of a late slot. Accept only with RF through the expected end.
                if (
                    not complete
                    and self.slot_due is not None
                    and self.last_rf is not None
                ):
                    start = self.slot_due + self.spec.tx_offset
                    end = start + self.spec.duration
                    complete = (
                        self.spec.duration * 0.8 <= elapsed
                        and start < self.tone_start <= start + self.spec.duration * 0.2
                        and end - 0.5 <= self.last_rf <= now <= end + 1
                        and now - self.last_rf <= 0.5
                        and f["tx"]
                        and self.control
                        and self.may_tx
                        and not self.radio_state.get("tx_fault")
                    )
                if not complete and not self.stop_due:
                    self.short_tx(now, elapsed, f)
                self.tone_start = self.slot_due = self.last_rf = None
            if self.rounds and self.rounds.resume is not None:
                self.rounds.observe(f)
            if self.rounds and self.owned and self.rounds.resume is None:
                a = self.rounds
                # A panel frame for the old target may still be in flight.
                # Only the new destination confirms a manual-style handoff.
                if a.redirect:
                    if f["tx"] and f.get("next", "").startswith(
                        f"{a.redirect} {a.own} "
                    ):
                        a.redirect = None
                    elif not f["tx"] or f["sending"]:
                        self.ft = f
                        return self.fault("Caller switch unconfirmed. Check radio")
                    else:
                        self.ft = f
                        return
                limit = complete and a.sent()
                a.observe(f)
                if self.started and not f["tx"] and not f["sending"]:
                    self.rounds = None
                elif not f["sending"] and (
                    limit
                    or (self.started and not f.get("next") and f["tx"] and not f["cq"])
                ):
                    # Cancel repeats before waiting for the final RX period.
                    a.after_id = self.latest_id
                    a.resume = now + 2 * self.spec.period - self.spec.duration + 3
                    self.stop_due = now
            self.ft = f
            if self.owned and (f["sending"] or f["cq"] or (f["tx"] and f.get("next"))):
                self.started = now
            if not (f["sending"] or f["tx"] or f["cq"]):
                if self.started or self.stop_due:
                    self.owned = False
                    self.started = self.stop_due = None
            elif (
                self.started
                and not (f["sending"] or f["cq"] or f.get("next"))
                and not self.stop_due
            ):
                self.owned = False
                self.started = None
        elif k == "ft8r":
            self.row(json.loads(value), now)
        elif k == "err":
            self.fault("Pair again" if "session" in value else value[:90])

    def fault(self, reason):
        self.target = self.waiting = None
        self.radio_state["tx_fault"] = reason
        self.status = reason
        self.stop_tx()

    def stop_tx(self):
        with self.lock:
            self.atu_startup = self.atu_band = False
            if self.atu:
                self.atu.cancelled = True
            self.rounds = self.offset = self.pending = None
            if self.control and (self.owned or self.active):
                self.stop_due = time.monotonic()

    def command(self, name, value=None):
        if name == "force_rx":
            self.stop_tx()
        elif name == "clear_fault":
            self.action(name)

    def tune(self, hz):
        with self.lock:
            if (
                self.sync_since is not None
                or hz not in dict(self.spec.bands).values()
                or not self.control
                or self.tuning
                or self.sending
                or self.active
                or self.auto_active
                or self.waiting
                or self.target
                or self.stop_due
                or self.radio_state.get("tx_fault")
                or self.stop.is_set()
                or time.monotonic() - self.meter > 2
            ):
                return False
            if hz == self.frequency:
                return True
            self.atu_startup = False
            self.atu_band = True
            self.target = hz
            self.band_steps = 0
            self.band_pause = 0
            self.status = f"Changing band · {hz/1e6:g} MHz"
            self.activate(clear=True)
            return True

    @property
    def tx_block_reason(self):
        if self.offset is not None:
            return "Waiting for radio TX offset"
        if self.monitor_only:
            return "Monitor only · verify RX and clear warning"
        if self.radio_state.get("tx_fault"):
            return self.radio_state["tx_fault"]
        if self.stop.is_set() or self.recovering or self.sync_since is not None:
            return "Waiting for Remote connection"
        if self.target:
            return "Waiting for band change"
        if self.atu:
            return self.atu.status
        if self.atu_startup:
            return "Preparing ATU · TX controls paused"
        return ""

    def action(self, name, value=None, dial=None):
        if name == "tuner":
            with self.lock:
                return self.request_atu(dial)
        if name == "stop":
            return self.stop_tx()
        if name == "clear_fault":
            with self.lock:
                if self.sync_since is not None:
                    return False
                if self.monitor_only:
                    if not self.confirmed_rx():
                        self.status = "Check radio · waiting for disarmed RX"
                        return False
                    self.monitor_only = False
                    self.status = "Remote RX"
                if not self.active and not self.radio_state.get("ptt"):
                    self.radio_state.pop("tx_fault", None)
            return
        if name == "record_qso":
            from ft8qso import finalize_contact

            qso = finalize_contact(value)
            qso["manual"] = True
            if self.book.add(qso) is not False:
                self.saved_qso = qso
                self.qso_revision += 1
            return
        if name not in ("cq", "reply", "call_selected", "auto_cq"):
            return
        with self.lock:
            blocked = self.tx_block_reason
            if blocked:
                self.status = blocked
                return False
            manual = name == "reply"
            if name in ("call_selected", "reply"):
                try:
                    chosen = self.selected_row(value, time.monotonic())
                except ValueError as exc:
                    self.status = str(exc)
                    return False
                # Only an addressed Reply may take over an Auto CQ exchange.
                if chosen.text.startswith("CQ "):
                    manual = False
                    name = "call_selected"
                value = chosen
            replace_cq = (
                name in ("reply", "call_selected")
                and (self.ft.get("cq") or manual)
                and self.owned
                and not self.pending
            )
            if (
                (self.active and not replace_cq)
                or self.stop_due
                or self.sending
                or (self.rounds and not manual)
            ):
                self.status = "Stop active TX first"
                return False
            if manual:
                # Explicit operator takeover cancels further automatic rounds.
                self.rounds = None
            if name == "auto_cq":
                from ft8log import load_settings

                own = radio_identity.station_for(self.host).get("callsign")
                if not own or not self.ft.get("auto"):
                    self.fault("Check radio identity and enable Auto on radio")
                    return False
                try:
                    self.rounds = Rounds(load_settings(), own, dial, self.ft)
                    self.rounds.after_id = self.latest_id
                except ValueError as exc:
                    self.fault(str(exc))
                    return False
                name = "cq"
            if value is not None and name in ("call_selected", "reply"):
                self.selection_error = None
            self.queue_action(name, value, dial)
            return True

    def selected_row(self, msg, now):
        """Prefer the actual highlighted row, even if its station called again."""
        if msg is None or msg.local_tx or not any(m is msg for m, _, _ in self.rows):
            raise ValueError("Select a received line from this band")
        call = call_fields(msg)[0]
        own = radio_identity.station_for(self.host).get("callsign")
        cq = msg.text.startswith("CQ ")
        if not call or call == "..." or call == own:
            raise ValueError("No other station on this line")
        if not cq:
            if not own:
                raise ValueError("Radio callsign unavailable · reconnect Remote")
            if not directed_fields(msg, own)[0] or msg.text.endswith(" 73"):
                raise ValueError("Select a CQ or an unfinished message to " + own)
        live = self.live_rows(now)
        if any(m is msg and age < 90 for m, age in live):
            return msg
        if cq:
            # An expired CQ may only be refreshed by a newer CQ from that call.
            for m, age in live:
                if not m.local_tx and call_fields(m)[0] == call:
                    if m.slot >= msg.slot and age < 90 and m.text.startswith("CQ "):
                        return m
                    break
        raise ValueError(call + " · line expired, select a newer decode")

    def queue_action(self, name, value, dial):
        # Let the radio apply Hold Freq to every reply, including fallback CQs.
        self.pending = name, value, dial, time.monotonic() + 3

    def confirm_offset(self, ws, now):
        # Hold is a toggle. Never repeat it while waiting for a radio echo.
        hold = self.ft.get("hold")
        if (now >= self.offset_deadline or not self.offset_ok()
                or hold not in (0, 1) or now - self.meter >= 2):
            return self.fault("TX offset unconfirmed · check radio")
        if not hold:
            if self.offset_phase == "frequency":
                return self.fault("Hold Freq lost · check radio")
            if self.offset_phase is None:
                ws.send("ft8 hold")
                self.offset_phase = "hold"
        elif self.ft.get("txf") == self.offset:
            self.offset = None
        elif self.offset_phase != "frequency":
            ws.send(f"ft8 txfreq {self.offset}")
            self.offset_phase = "frequency"

    def live_rows(self, now):
        return [
            (m, max(now - when, time.time() - m.slot * self.spec.period))
            for m, i, when in reversed(self.rows)
            if self.latest_id - i < 48
        ]

    def transmit(self, ws, now):
        name, msg, dial, deadline = self.pending
        p, f = self.panel, self.ft
        if (
            not self.control
            or not self.may_tx
            or not self.ready
            or self.waiting
            or self.target
            or now > deadline
            or now - self.meter > 1
            or self.radio_state.get("tx_fault")
            or self.radio_state.get("ptt")
            or dial != self.frequency
            or p.get("tune") != 0
            or p.get("tx") != 0
            or any(f.get(key, 1) for key in ("sending", "hound", "nocall"))
            or f.get("gatherer")
            or (
                ((f.get("tx", 1) and f.get("next")) or f.get("cq", 1))
                and not (
                    name != "cq"
                    and self.owned
                    and (
                        (
                            name == "caller"
                            and self.rounds
                            and self.rounds.interruptible(f)
                        )
                        or (name == "reply" and not self.rounds)
                        or (f.get("cq") and f.get("next", "").startswith("CQ "))
                    )
                )
            )
        ):
            return self.fault("Check Remote control, RX, call and band")
        if not self.valid_power():
            return self.fault("Check radio power (maximum 10 W)")
        if name != "cq" and not self.rounds:
            # A row can roll out between the UI click and this worker tick.
            # A selection error must not latch a hardware fault.
            try:
                msg = self.selected_row(msg, now)
            except ValueError as exc:
                self.status = self.selection_error = str(exc)
                self.pending = None
                return
        elif name != "cq":
            live = self.live_rows(now)
            if (
                msg is None
                or msg.local_tx
                or not any(m is msg for m, _, _ in self.rows)
            ):
                return self.fault("Select a recent received row")
            # Remote keeps just 48 rows. Refresh an older CQ for the same station.
            if msg.text.startswith("CQ "):
                call = call_fields(msg)[0]
                msg = next(
                    (
                        m
                        for m, age in live
                        if not m.local_tx and call and call_fields(m)[0] == call
                    ),
                    None,
                )
                if not msg or not msg.text.startswith("CQ "):
                    return self.fault("Select a fresh CQ")
            if not any(
                m is msg and age < (120 if self.rounds else 90) for m, age in live
            ):
                return self.fault("Select a recent received row")
        cmd = "ft8 cq"
        if name != "cq":
            row_id = next(
                (i for m, i, when in self.rows if m is msg),
                None,
            )
            if not row_id:
                return self.fault("Select a recent received row")
            cmd = f"ft8 reply {row_id}"
            if name == "caller":
                a = self.rounds
                caller = call_fields(msg)[0]
                a.queue.pop(caller, None)
                a.begin("exchange", caller)
                a.redirect = caller
                a.after_id = self.latest_id
        self.limit = p["pwr"]
        self.owned = True
        self.tone_start = self.slot_due = self.last_rf = None
        self.started = None
        self.armed_at = now
        self.armed_dial = dial
        self.pending = None
        ws.send(cmd)

    def close(self):
        self.stop_tx()

    def fresh_answers(self, a, now):
        return [
            (m, i, max(now - when, time.time() - m.slot * self.spec.period))
            for m, i, when in reversed(self.rows)
            if self.latest_id - i < 48 and i > a.after_id
        ]

    def auto_stop_reason(self, a):
        p, f = self.panel, self.ft
        if not self.control:
            return "Remote control lost"
        if not self.may_tx:
            return "TX permission lost"
        if self.target or self.frequency != a.dial:
            return "Dial changed"
        if not f.get("open") or p.get("app") != self.spec.name:
            return f"{self.spec.name} closed or switched"
        if f.get("proto") != self.proto or f.get("slot") != self.spec.period * 1000:
            return "Protocol or slot changed"
        if p.get("mode") != 3:
            return "Radio left DIGU"
        if not f.get("auto"):
            return "Radio Auto is off"
        if f.get("hound"):
            return "Hound mode enabled"
        if f.get("nocall"):
            return "Radio callsign missing"
        if not self.valid_power():
            return f"Power invalid (max {self.max_power:g} W)"
        if p.get("tune") != 0:
            return "Check radio tuner"
        own = radio_identity.station_for(self.host).get("callsign")
        if not own:
            return "Station identity unavailable"
        if own != a.own:
            return "Station callsign changed"
        return None

    def stop_auto(self, reason, now, ws=None):
        # Retain only the latest guard failure. No tokens, calls or messages.
        diagnostic = {
            "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "reason": reason,
            "mode": self.spec.name,
            "phase": self.rounds.phase,
            "frame_age_s": (
                round(now - self.last_frame, 3) if self.last_frame is not None else None
            ),
            "max_loop_gap_s": round(self.loop_gap, 3),
            "probe_sent": self.probe_at is not None,
            "probe_rtt_s": (
                round(self.probe_rtt, 3) if self.probe_rtt is not None else None
            ),
            "meter_age_s": (
                round(now - self.meter, 2) if math.isfinite(self.meter) else None
            ),
            "control": self.control,
            "may_tx": self.may_tx,
            "dial": self.frequency,
            "power_w": self.panel.get("pwr"),
            "tx": self.panel.get("tx"),
            "armed": self.ft.get("tx"),
            "sending": self.ft.get("sending"),
        }
        if ws is not None:
            diagnostic["tcp"] = tcp_status(ws)
        self.fault("Auto CQ stopped · " + reason)
        if self.host:
            threading.Thread(
                target=save_auto_stop, args=(diagnostic,), daemon=True
            ).start()

    def confirmed_rx(self):
        return (
            self.ready
            and not self.recovering
            and not self.stop.is_set()
            and self.panel.get("tx") == self.panel.get("tune") == 0
            and self.ft.get("tx") == self.ft.get("sending") == self.ft.get("cq") == 0
            and not self.ft.get("next")
            and not self.active
            and not self.sending
        )

    def tick(self, ws, now):
        p, f = self.panel, self.ft
        if self.last_tick is not None:
            self.loop_gap = max(self.loop_gap, now - self.last_tick)
        self.last_tick = now
        # One numbered Remote ping per meter gap. A pong proves the path
        # is responding but can never refresh RF telemetry or extend TX.
        if (
            self.stop_due is None
            and not self.stop.is_set()
            and self.probe_at is None
            and 0.45 <= now - self.meter < 1.25
        ):
            self.probe_id += 1
            self.probe_at = self.last_ping = now
            ws.send(f"ping {self.probe_id}")
        # Never put a heartbeat ahead of a pending Stop.
        elif (
            now - self.last_ping >= 5
            and self.stop_due is None
            and not self.stop.is_set()
            and not (self.needs_rx_check() and now - self.meter >= 2)
        ):
            ws.send("ping")
            self.last_ping = now
        if self.monitor_only:
            if self.recovering or now - self.meter >= 2:
                self.status = "Monitor only · check radio"
            elif self.sending:
                self.status = "Radio transmitting · Stop on radio"
            elif self.active or f.get("tx"):
                self.status = "Radio armed · Stop on radio"
            elif self.confirmed_rx():
                self.status = "RX restored · Clear warning"
            else:
                self.status = "Monitor only · verify RX"
            return
        volume_ok = self.control and self.authorized and now - self.meter < 2
        self.radio_state["panel_volume"] = self.volume if volume_ok else None
        self.volume.flush(ws, volume_ok)
        if self.atu_startup and (
            self.sending or self.active or self.recovering or now > self.ready_at + 6
        ):
            self.atu_startup = False
        if self.atu:
            allowed = (
                self.ready
                and self.control
                and self.may_tx
                and self.valid_power()
                and not self.active
                and not self.auto_active
                and not f.get("next")
                and not self.radio_state.get("tx_fault")
                and not self.stop.is_set()
                and not (
                    self.sending
                    and not p.get("tx")
                    and self.atu.phase in ("settle", "enable", "disarm")
                )
            )
            result = self.atu.step(ws, now, p, allowed, f.get("tx") != 0)
            self.status = result or self.atu.status
            if result:
                failed = not self.atu.finished and not self.atu.cancelled
                self.atu = None
                self.radio_state["tuner"] = p.get("atu", 0)
                self.atu_notice = now + 4
                if failed and not self.radio_state.get("tx_fault"):
                    self.fault(result)
            return
        a = self.rounds
        if a:
            reason = self.auto_stop_reason(a)
            if reason:
                return self.stop_auto(reason, now)
            # Do not select a caller or start a new round until the meter
            # is fresh enough for transmit(). Only wait in confirmed idle RX.
            age = now - self.meter
            if (
                age > 1
                and age < 5
                and a.resume is not None
                and self.stop_due is None
                and not self.active
                and not self.sending
                and f.get("tx") == 0
                and p.get("tx") == 0
                and not self.stop.is_set()
            ):
                self.status = f"Auto CQ · waiting for meter ({age:.1f}s)"
                return
            if age >= 2:
                self.stop_auto(f"No meter for {age:.1f}s", now, ws)
                # Request Stop on this tick, before another blocking read.
                if self.stop_due is not None and self.control:
                    ws.send("ft8 stop")
                    self.stop_due = now + 1
                return
        if self.stop_due is not None:
            if a and a.resume and now >= a.resume:
                return self.fault("Stop not confirmed · check radio")
            if self.control and now >= self.stop_due:
                ws.send("ft8 stop")
                self.stop_due = now + 1
                self.status = "Stop requested · check radio"
            return
        if self.offset is not None:
            self.confirm_offset(ws, now)
            if self.offset is not None or self.radio_state.get("tx_fault"):
                return
        if a and a.resume is not None:
            if self.active or self.sending or f.get("tx"):
                return self.fault("Unexpected TX during Auto CQ")
            # Process an incoming answer as soon as it decodes. Waiting for
            # the fallback deadline can miss the next eligible transmit slot.
            queued = f.get("next", "")
            # A late decode can recreate the logged partner's 73 after
            # Stop. It is disarmed. Do not repeat it or hide a new caller.
            if a.finished_signoff(queued):
                queued = ""
            msg = a.response(self.fresh_answers(a, now), self.spec.period, queued)
            if msg:
                call = call_fields(msg)[0]
                a.queue.pop(call, None)
                a.begin("logged" if call in a.completed else "exchange", call)
            elif now < a.resume:
                self.status = "Auto CQ · listening"
                return
            elif queued:
                self.stop_auto("Check radio reply", now)
                self.status = self.radio_state["tx_fault"] = (
                    "Check radio reply: " + queued[:32]
                )
                return
            else:
                worked = self.worked
                if a.cfg.get("worked_24h"):
                    # The firmware worked flag is undated and can span years.
                    dial, calls = self.recent_filter
                    worked = calls if dial == a.dial else ()
                msg = a.choose(self.live_rows(now), worked)
            if msg is False:
                self.rounds = None
                return
            self.queue_action("reply" if msg else "cq", msg, a.dial)
        if self.owned:
            if not self.sending and self.valid_power():
                self.limit = p["pwr"]
            if (
                not self.valid_power()
                or p.get("pwr") > self.limit
                or not self.may_tx
                or p.get("tune") != 0
                or not self.control
                or now - self.meter > 2
                or self.frequency != self.armed_dial
                or not f.get("open")
                or f.get("proto") != self.proto
                or (not self.started and now - self.armed_at > 3)
            ):
                return self.fault("TX not confirmed. Stop on radio")
        if self.radio_state.get("tx_fault"):
            return
        # Give a direct answer priority over a pending fallback call.
        if (
            a
            and a.phase == "target"
            and self.pending
            and not self.owned
            and not self.sending
            and self.pending[0] == "reply"
        ):
            msg = a.response(self.fresh_answers(a, now), self.spec.period)
            if msg:
                call = call_fields(msg)[0]
                a.queue.pop(call, None)
                a.begin("exchange", call)
                self.queue_action("reply", msg, a.dial)
        # Incoming calls outrank another CQ or unanswered fallback call.
        # The firmware can replace the queued message directly while in RX.
        if (
            a
            and self.owned
            and self.started
            and not self.pending
            and not self.sending
            and a.interruptible(f)
            and now - self.meter <= 1
        ):
            msg = a.response(self.fresh_answers(a, now), self.spec.period)
            if msg:
                self.queue_action("caller", msg, a.dial)
        if self.pending:
            return self.transmit(ws, now)
        if not p or not f:
            return
        if self.target and not self.authorized:
            return self.fault("Remote permission lost")
        if not self.authorized:
            self.status = "View only · pair Remote"
            return
        if self.target and (
            not self.control or self.sending or self.active or now - self.meter > 2
        ):
            return self.fault("Band change interrupted · check RX")
        if self.waiting:
            what, old, deadline = self.waiting
            current = dict(
                control=self.control,
                open=f["open"],
                mode=f["proto"],
                band=p["freq"],
                disarm=f["tx"],
            )[what]
            if current == old:
                if now > deadline:
                    self.waiting = None
                    self.target = None
                    self.fault("Remote did not confirm " + what)
                return
            self.waiting = None
            if what == "band":
                if (current - old) * (self.target - current) < 0:
                    return self.fault("Requested preset unavailable")
                self.band_pause = now + 0.35

        def request(what, old, cmd):
            self.waiting = what, old, now + 4
            ws.send(cmd)

        if self.active or p["tx"] or p["tune"]:
            self.status = ("TX " if f["sending"] else "Armed ") + f.get("next", "")
            return
        if not self.control:
            if self.claimed:
                self.status = "Control lost · reconnect"
                return
            self.claimed = True
            return request("control", False, "control take")
        if not f["open"]:
            if p["app"]:
                self.status = "Exit " + p["app"] + " on radio"
                return
            if self.target:
                return self.fault("Digital mode closed · reconnect")
            if self.opened:
                self.status = "Closed on radio · reconnect"
                return
            self.opened = True
            request("open", 0, "ft8 open")
            ws.send("ft8 stop")
            return
        if f["proto"] != self.proto:
            if self.changes >= 2:
                return self.fault("Select " + self.spec.name + " on radio")
            self.changes += 1
            request("mode", f["proto"], "ft8 mode")
            ws.send("ft8 stop")
            return
        if self.target:
            if now < self.band_pause:
                return
            if p["app"] != self.spec.name:
                return self.fault("Check digital mode on radio")
            if f["tx"]:
                return request("disarm", 1, "ft8 stop")
            if self.target != p["freq"]:
                # Ordinary set freq/set band are locked in the digital app.
                # Its BAND keys select the digital presets and restart RX.
                if self.band_steps >= 32:
                    return self.fault("Band change limit · check radio")
                key = "BAND_UP" if self.target > p["freq"] else "BAND_DOWN"
                self.band_steps += 1
                request("band", p["freq"], f"key {key} 1")
                ws.send(f"key {key} 0")
                return
            self.target = None
            self.ready_at = now
            if self.atu_band:
                self.atu_band = False
                self.request_atu(self.frequency)
                return
        if self.atu_startup and self.ready and now >= self.ready_at:
            self.atu_startup = False
            self.request_atu(self.frequency)
            return
        if now < self.atu_notice:
            return
        info = f.get("logged") if 0 <= f.get("logged_s", -1) < 30 else ""
        self.status = (
            "Radio logged " + info
            if info
            else "Remote RX" if self.ready else "Waiting for radio"
        )

    def needs_rx_check(self):
        return bool(
            self.tuning
            or self.active
            or self.auto_active
            or self.sending
            or self.stop_due is not None
            or self.radio_state.get("tx_fault")
        )

    def run(self, host, port):
        delay = 1
        while not self.stop.is_set():
            try:
                self.stage = "connect"
                self.session(host, port)
                break
            except Exception as exc:
                with self.lock:
                    self.volume = PanelVolume()
                    self.radio_state["panel_volume"] = None
                    self.atu_startup = self.atu_band = False
                    unsafe = self.monitor_only or self.needs_rx_check()
                    if not self.recovering:
                        delay = 1
                        age = time.monotonic() - self.meter
                        diagnostic = dict(
                            time=int(time.time()),
                            stage=self.stage,
                            error=type(exc).__name__,
                            meter_age=round(age, 2) if math.isfinite(age) else None,
                            locked=bool(unsafe),
                            active=self.active,
                            sending=self.sending,
                            automatic=self.auto_active,
                            tuning=self.tuning,
                        )
                    else:
                        diagnostic = None
                    self.atu = None
                    self.control = self.authorized = self.may_tx = False
                    self.target = self.waiting = self.offset = None
                    self.meter = -float("inf")
                    self.activate(clear=True)
                    self.session_revision += 1
                    if unsafe:
                        # Reattach as an observer only. Never replay a pending
                        # command, assume ownership, or stop another operator.
                        self.monitor_only = True
                        self.rounds = self.pending = self.stop_due = None
                        self.owned = self.opened = False
                        self.last_directed_tx = None
                        self.started = self.tone_start = None
                        self.slot_due = self.last_rf = None
                        self.radio_state["tx_fault"] = (
                            "Control lost · use Stop on radio"
                        )
                    self.recovering = True
                    self.status = "Reconnecting · " + type(exc).__name__
                    self.panel, self.ft, self.frequency = {}, {}, None
                    self.claimed = False
                    self.changes = 0
                if diagnostic:
                    save_disconnect(diagnostic)
                if self.stop.wait(delay):
                    break
                delay = min(8, delay * 2)
        if self.active or self.sending:
            self.radio_state["tx_fault"] = "Check radio now. Stop not confirmed"
        self.rounds = None
        self.control = self.recovering = False
        self.stop.set()

    def service_gap(self, ws, now, last, msg):
        """Keep Stop available while waiting for the stream to catch up."""
        if self.sync_since is None:
            if now - last < 2:
                return False
            self.sync_since = last
            self.sync_id = self.sync_at = None
            self.atu_startup = self.atu_band = False
            self.target = self.waiting = self.offset = None
            self.volume = PanelVolume()
            self.radio_state["panel_volume"] = None
            if self.atu:
                self.atu.release(ws)
                self.atu = None
                self.radio_state["tuner"] = None
                self.fault("ATU interrupted · check radio")
            if self.rounds:
                self.stop_auto(f"No meter for {now - self.meter:.1f}s", now, ws)
            elif self.owned or self.pending:
                self.fault("Remote stalled · verify TX stopped on radio")
            if self.stop_due is not None:
                self.stop_due = now
        if now - self.sync_since >= 15:
            self.stage = "stream silence" if now - last >= 5 else "sync timeout"
            raise TimeoutError()
        sent_stop = (
            self.stop_due is not None
            and self.control
            and not self.monitor_only
            and now >= self.stop_due
        )
        if sent_stop:
            ws.send("ft8 stop")
            self.stop_due = now + 1
        self.status = (
            "Stop requested · check radio"
            if self.stop_due is not None
            else "Remote stalled · waiting for live data"
        )
        # Give Stop the first write on a silent link. Probe on the next
        # worker pass even if the radio has sent nothing in the meantime.
        if msg is None and sent_stop:
            return True
        # Both the echo and the following meter must arrive within one
        # freshness window. A delayed backlog can contain both together.
        if self.sync_at is None or now - self.sync_at >= 2:
            self.probe_id += 1
            self.sync_id = self.probe_id
            self.sync_at = self.last_ping = now
            ws.send(f"ping {self.sync_id}")
        if msg is None:
            return True
        if self.sync_id and msg == f"pong {self.sync_id}":
            self.sync_id = 0
            self.meter = -float("inf")
            self.status = "Waiting for fresh radio meter"
            return True
        self.receive(msg)
        if self.sync_id == 0 and isinstance(msg, str) and msg.startswith(("m ", "t ")):
            if self.host:
                detail = dict(
                    utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    recovery_s=round(now - self.sync_since, 3),
                    probe_to_meter_s=round(now - self.sync_at, 3),
                    mode=self.spec.name,
                    warning=bool(self.radio_state.get("tx_fault")),
                )
                threading.Thread(
                    target=save_diagnostic, args=("last-remote-gap.json", detail), daemon=True
                ).start()
            self.sync_since = self.sync_at = self.sync_id = None
            self.status = self.radio_state.get("tx_fault") or "Remote RX"
        return True

    def session(self, host, port):
        with contextlib.closing(connect(host, port)) as ws:
            self.sync_since = self.sync_id = self.sync_at = None
            self.last_frame = self.last_tick = None
            self.probe_at = self.probe_rtt = None
            self.loop_gap = 0
            self.stage = "subscribe"
            subscribe(ws, host, port)
            self.ready_at = time.monotonic() + 2.5
            last = time.monotonic()
            lost_armed = False
            try:
                while not self.stop.is_set():
                    self.stage = "read"
                    msg = None
                    if select.select([ws.sock], [], [], 0.05)[0]:
                        msg = read_remote_frame(ws)
                    now = time.monotonic()
                    with self.lock:
                        self.stage = "sync"
                        syncing = self.service_gap(ws, now, last, msg)
                        if msg is not None:
                            last = now
                        if syncing:
                            continue
                        if msg is not None:
                            self.stage = "decode"
                            self.receive(msg)
                        if now - self.ready_at > 5 and now - self.meter > 5:
                            self.stage = "meter silence"
                            raise TimeoutError()
                        self.stage = "tick"
                        if (
                            self.recovering
                            and self.panel
                            and self.ft
                            and now - self.meter < 2
                        ):
                            self.recovering = False
                            radio_identity.refresh(host)
                        self.tick(ws, now)
            except Exception:
                # Remember risk even if cleanup below gets a Stop acknowledgement.
                with self.lock:
                    lost_armed = self.needs_rx_check()
                raise
            finally:
                if self.atu:
                    self.atu.release(ws)
                observer = self.monitor_only
                self.monitor_only |= lost_armed
                if (
                    not observer
                    and self.control
                    and (self.stop.is_set() or self.active or self.stop_due)
                ):
                    if self.active or self.stop_due:
                        ws.send("ft8 stop")
                        end = time.monotonic() + 2
                        while (
                            time.monotonic() < end
                            and select.select([ws.sock], [], [], 0.4)[0]
                        ):
                            self.receive(ws.recv())
                            if not self.active and not self.radio_state.get("ptt"):
                                break
                    if (
                        self.stop.is_set()
                        and not self.tuning
                        and self.opened
                        and self.control
                        and not self.active
                        and not self.radio_state.get("ptt")
                        and self.ft.get("open")
                        and self.ft.get("proto") == self.proto
                    ):
                        ws.send("ft8 close")
                    ws.send("control release")

    def strip(self, width, height):
        import numpy as np
        from PIL import Image, ImageDraw

        with self.lock:
            rows = list(self.waterfall)[-height:]
        if not rows or (not self.sending and time.monotonic() - rows[-1][0] > 3):
            return None
        _, lo, hi, data = rows[-1]
        key = rows[-1][0], width, height, self.ft.get("txf")
        if key == getattr(self, "_strip_key", None):
            return self._strip_image
        raw = b"".join(
            b
            for _, a, z, b in reversed(rows)
            if a == lo and z == hi and len(b) == len(data)
        )
        db = np.frombuffer(raw, "i1").reshape(-1, len(data))
        colors = np.array(
            [
                [7, 18, 34],
                [18, 55, 100],
                [12, 154, 175],
                [123, 231, 205],
                [255, 214, 110],
                [255, 108, 67],
            ]
        )
        rgb = np.stack(
            [np.interp(db, [0, 5, 10, 16, 22, 32], c) for c in colors.T], axis=-1
        )
        image = Image.new("RGB", (width, height), "#071222")
        image.paste(Image.fromarray(rgb.astype("uint8")).resize((width, len(db))))
        draw = ImageDraw.Draw(image)
        x = round((self.ft.get("txf", 0) - lo) * width / (hi - lo))
        draw.line((x, 0, x, height - 1), fill="#ff7164")
        for hz in range(500, 3000, 500):
            if lo < hz < hi:
                draw.text(
                    ((hz - lo) * width / (hi - lo), height - 13),
                    str(hz),
                    fill="white",
                    stroke_width=1,
                    stroke_fill="#071222",
                )
        self._strip_key, self._strip_image = key, image
        return image


def radio_panel(host, port, done, scope, frequency, state, take_tune, take_commands):
    """Paired Radio/CW controls, independent of the TCI speaker stream."""
    from radio import MIN_HZ, MAX_HZ, spectrum, LINK_ERRORS

    radio_identity.refresh(host)
    modes = {0: 0, 1: 2, 2: 6, 3: 4, 5: 7, 7: 5}
    try:
        with contextlib.closing(connect(host, port)) as ws:
            ws.send("screen 0")
            token = token_path(host, port).read_text().strip()
            if not re.fullmatch("[a-fA-F0-9]{32}", token):
                raise ValueError("Invalid pairing")
            ws.send("auth " + token)
            ws.send("panel 1")
            control = claimed = permitted = may_tx = False
            meter = -float("inf")
            atu = None
            volume = PanelVolume()
            p = {}
            cw = ""
            ping = 0
            while not done.is_set():
                if select.select([ws.sock], [], [], 0.05)[0]:
                    msg = ws.recv()
                    if not msg:
                        break
                    if isinstance(msg, bytes):
                        data = spectrum(msg)
                        if data:
                            scope(*data)
                    else:
                        key, _, value = msg.partition(" ")
                        if key == "role":
                            permitted = value.split()[0] in ("operate", "admin")
                            may_tx = permitted and value.split()[1] == "1"
                        elif key in ("m", "t"):
                            meter = time.monotonic()
                        elif key == "ctl":
                            control = value.startswith("browser ") and value.endswith(
                                " 1"
                            )
                        elif key == "volmax":
                            volume.maximum = int(value)
                        elif key == "state":
                            p = json.loads(value)
                            volume.observe(p.get("vol"))
                            frequency(p["freq"])
                            state("ptt", bool(p["tx"]))
                            state("remote_app", p["app"])
                        elif key == "cw":
                            cw = (cw + json.loads(value))[-4096:]
                            state("remote_cw", cw)
                        elif key == "err":
                            state("remote_error", value[:80])
                            if atu:
                                atu.cancelled = True
                now = time.monotonic()
                if now - ping > 5:
                    ws.send("ping")
                    ping = now
                volume_ok = control and permitted and now - meter < 2
                state("panel_volume", volume if volume_ok else None)
                volume.flush(ws, volume_ok)
                allowed = (
                    control
                    and may_tx
                    and not p.get("app")
                    and now - meter < 2
                    and 0 < (p.get("pwr") or 0) <= 10
                )
                if atu:
                    take_tune()
                    if any(
                        name in ("tuner_stop", "cw_stop") for name, _ in take_commands()
                    ):
                        atu.cancelled = True
                    result = atu.step(ws, now, p, allowed)
                    state("atu_status", result or atu.status)
                    if result:
                        state("tuner", p.get("atu", 0))
                        atu = None
                    continue
                if not p or p["tx"] or p["tune"]:
                    take_commands()
                    continue
                if not claimed and permitted and not p["app"]:
                    claimed = True
                    ws.send("control take")
                if not control or not permitted or p["app"]:
                    take_tune()
                    take_commands()
                    continue
                hz = take_tune()
                if hz is not None:
                    state("atu_status", "")
                    if not p["lock"] and MIN_HZ <= hz <= MAX_HZ:
                        ws.send(f"set freq {int(hz)}")
                commands = take_commands()
                stopped = any(name in ("cw_stop", "tuner_stop") for name, _ in commands)
                for name, val in commands:
                    if name == "mode" and val in modes:
                        ws.send(f"set mode {modes[val]}")
                    elif name == "tuner" and not stopped and hz is None and not atu:
                        dial, requested = val
                        if not allowed or dial != p["freq"] or now - requested > 1:
                            state("atu_status", "ATU skipped · check control and dial")
                        else:
                            atu = AntennaTune(dial, now)
                            state("tuner", 2)
                            state("atu_status", atu.status)
            if atu:
                atu.release(ws)
            if control:
                ws.send("control release")
    except LINK_ERRORS + (ValueError, KeyError, TypeError):
        state("remote_error", "Remote unavailable · reconnect")
    finally:
        state("panel_volume", None)
