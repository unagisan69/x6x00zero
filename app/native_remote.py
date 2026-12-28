"""OpenX6X00 panel protocol. No host audio or PTT in digital mode."""

import contextlib
import json
import os
import re
import select
import tempfile
import threading
import time
from collections import deque
from types import SimpleNamespace

from digital import protocol
from ft8 import Message
from models import PROFILES
from radio import connect
from runtime import config_directory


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


class RemoteDigital:
    """One worker owns Remote. The two interfaces share this live session."""

    native = True
    recovering = tuning = tx_enabled = False
    automation_action = current_partner = saved_qso = scope = None
    qso_revision = session_revision = 0
    clock_status = "Radio clock"
    sequence = SimpleNamespace(enabled=False)

    def __init__(self, mode, book=None):
        self.spec = protocol(mode)
        self.book = book
        self.proto = int(mode == "FT8")
        self.status = "Connecting Remote"
        self.panel = {}
        self.ft = {}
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
        self.owned = self.opened = False
        self.retuned = self.claimed = self.offset_sent = False
        self.changes = 0
        self.tone_start = None
        self.last_ping = 0
        self.ready_at = float("inf")
        self.target = None
        self.waiting = None
        self.auto_active = False

    def start(self, settings):
        host, _, port, model = settings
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
            or self.ft.get("tx")
            or self.ft.get("sending")
            or self.ft.get("cq")
        )

    @property
    def ready(self):
        return (
            self.ft.get("open") == 1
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

    def snapshot(self):
        with self.lock:
            rows = [m for m, _, _ in self.rows]
        return (
            rows,
            self.spec.name + " · " + str(self.ft.get("txf", "—")) + " Hz",
            (time.time() % self.spec.period / self.spec.period),
        )

    def row(self, r, now):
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
        )
        if not any(i == r["id"] for _, i, _ in self.rows):
            self.rows.append((msg, r["id"], now))
            self.last_row = now

    def receive(self, msg):
        import struct

        now = time.monotonic()
        if isinstance(msg, bytes):
            if len(msg) >= 8 and msg[:2] == b"\xfd\xff":
                _, n, lo, hi = struct.unpack_from("<4H", msg)
                if 0 < n <= 2048 and len(msg) == n + 8 and lo < hi and self.ready:
                    self.waterfall.append((now, lo, hi, msg[8:]))
            return
        k, _, value = msg.partition(" ")
        if k == "role":
            role, tx, *_ = value.split()
            self.authorized = role in ("operate", "admin")
            self.may_tx = self.authorized and tx == "1"
        elif k == "ctl":
            self.control = value.startswith("browser ") and value.endswith(" 1")
            if self.owned and not self.control:
                self.fault("Control lost. Stop on radio")
        elif k == "state":
            p = json.loads(value)
            if self.frequency != p["freq"] or self.panel.get("app") != p["app"]:
                self.activate(clear=True)
                self.session_revision += 1
            self.panel = p
            self.frequency = p["freq"]
            self.radio_state.update(
                mode=1 if p["mode"] == 3 else -1,
                data_mode=int(p["mode"] == 3),
                ptt=bool(p["tx"]),
                power=p["pwr"],
            )
        elif k == "tx":
            self.radio_state["ptt"] = value == "1"
        elif k in ("m", "t"):
            import math

            numbers = list(map(float, value.split()))
            if not all(map(math.isfinite, numbers)) or len(numbers) != (
                3 if k == "t" else 1
            ):
                raise ValueError("Invalid meter")
            self.meter = now
            if k == "t":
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
            if self.owned and f["sending"] and not self.ft.get("sending"):
                self.tone_start = now
            if self.owned and not f["sending"] and self.tone_start is not None:
                if now - self.tone_start < self.spec.duration - 1 and not self.stop_due:
                    self.fault("Short TX. Check radio audio")
                self.tone_start = None
            self.ft = f
            if self.owned and (f["sending"] or f["cq"] or f["tx"]):
                self.started = now
            if not (f["sending"] or f["tx"] or f["cq"]):
                if self.started or self.stop_due:
                    self.owned = False
                    self.started = self.stop_due = None
            self.auto_active = bool(f.get("auto") and f.get("tx"))
        elif k == "ft8r":
            self.row(json.loads(value), now)
        elif k == "err":
            self.fault("Pair again" if "session" in value else value[:90])

    def fault(self, reason):
        self.radio_state["tx_fault"] = reason
        self.status = reason
        self.stop_tx()

    def stop_tx(self):
        with self.lock:
            self.pending = None
            if self.control and (self.owned or self.active):
                self.stop_due = time.monotonic()

    def command(self, name, value=None):
        if name == "force_rx":
            self.stop_tx()
        elif name == "clear_fault":
            self.action(name)

    def tune(self, hz):
        if hz in dict(self.spec.bands).values() and not self.active and self.control:
            self.target = hz

    def action(self, name, value=None, dial=None):
        if name == "stop":
            return self.stop_tx()
        if name == "clear_fault":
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
        if name not in ("cq", "reply", "call_selected"):
            return
        from ft8log import load_settings

        settings = load_settings()
        hz = settings.get("tx_hz", "Auto")
        with self.lock:
            if self.stop.is_set() or self.radio_state.get("tx_fault"):
                self.status = "Check radio before TX"
                return
            if self.active or self.stop_due:
                self.status = "Stop active TX first"
                return
            self.offset_sent = False
            self.pending = (
                name,
                value,
                dial,
                int(settings["tx_power_w"]),
                None if str(hz).lower() == "auto" else int(hz),
                time.monotonic() + 3,
            )

    def transmit(self, ws, now):
        name, msg, dial, power, hz, deadline = self.pending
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
            or any(
                f.get(key, 1)
                for key in ("cq", "tx", "sending", "hound", "nocall", "qso")
            )
            or f.get("gatherer")
            or f.get("next")
            or not 1 <= power <= 10
        ):
            return self.fault("Check Remote control, RX, call and band")
        if not 0 < p["pwr"] <= power:
            return self.fault("Radio exceeds app power limit")
        if hz is not None and not 200 <= hz <= 2800:
            return self.fault("Invalid TX frequency")
        if hz is not None and f.get("txf") != hz:
            if not self.offset_sent:
                ws.send(f"ft8 txfreq {hz}")
                self.offset_sent = True
            return
        cmd = "ft8 cq"
        if name != "cq":
            row_id = next(
                (
                    i
                    for m, i, when in self.rows
                    if m is msg and not m.local_tx and now - when < 60
                ),
                None,
            )
            if not row_id:
                return self.fault("Select a recent received row")
            cmd = f"ft8 reply {row_id}"
        self.limit = power
        self.owned = True
        self.tone_start = None
        self.armed_at = now
        self.armed_dial = dial
        self.pending = None
        ws.send(cmd)

    def close(self):
        self.stop_tx()

    def tick(self, ws, now):
        p, f = self.panel, self.ft
        if now - self.last_ping > 5:
            ws.send("ping")
            self.last_ping = now
        if self.stop_due is not None:
            if self.control and now >= self.stop_due:
                ws.send("ft8 stop")
                self.stop_due = now + 1
                self.status = "Stop requested · check radio"
            return
        if self.owned:
            if (
                not 0 < p.get("pwr", 0) <= self.limit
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
        if self.pending:
            return self.transmit(ws, now)
        if not p or not f:
            return
        if not self.authorized:
            self.status = "View only · pair Remote"
            return
        if self.waiting:
            what, old, deadline = self.waiting
            current = dict(
                control=self.control,
                open=f["open"],
                mode=f["proto"],
                band=p["freq"],
                close=f["open"],
                freq=p["freq"],
            )[what]
            if current == old:
                if now > deadline:
                    self.waiting = None
                    self.target = None
                    self.fault("Remote did not confirm " + what)
                return
            self.waiting = None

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
            if self.target and p["freq"] != self.target:
                return request("freq", p["freq"], f"set freq {self.target}")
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
        if self.target and p["freq"] != self.target:
            if self.retuned:
                self.target = None
                return self.fault("Select band on radio")
            self.retuned = True
            self.opened = False
            return request("close", 1, "ft8 close")
        self.target = None
        self.retuned = False
        info = f.get("logged") if 0 <= f.get("logged_s", -1) < 30 else ""
        self.status = (
            "Radio logged " + info
            if info
            else "Remote RX" if self.ready else "Waiting for radio"
        )

    def run(self, host, port):
        try:
            with contextlib.closing(connect(host, port)) as ws:
                subscribe(ws, host, port)
                self.ready_at = time.monotonic() + 2.5
                last = time.monotonic()
                try:
                    while not self.stop.is_set():
                        if select.select([ws.sock], [], [], 0.05)[0]:
                            msg = ws.recv()
                            if not msg:
                                raise ConnectionError()
                            last = time.monotonic()
                            with self.lock:
                                self.receive(msg)
                        now = time.monotonic()
                        if now - last > 5:
                            raise TimeoutError()
                        with self.lock:
                            self.tick(ws, now)
                finally:
                    if self.control:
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
                            self.opened
                            and self.control
                            and not self.active
                            and not self.radio_state.get("ptt")
                            and self.ft.get("open")
                            and self.ft.get("proto") == self.proto
                        ):
                            ws.send("ft8 close")
                        ws.send("control release")
        except Exception as exc:
            self.status = "Connection failed · " + type(exc).__name__
        finally:
            if self.active or self.radio_state.get("ptt"):
                self.radio_state["tx_fault"] = "Check radio now. Stop not confirmed"
            self.control = False
            self.stop.set()

    def strip(self, width, height):
        import numpy as np
        from PIL import Image, ImageDraw

        with self.lock:
            rows = list(self.waterfall)[-height:]
        if not rows or time.monotonic() - rows[-1][0] > 3:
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

    modes = {0: 0, 1: 2, 2: 6, 3: 4, 5: 7, 7: 5}
    try:
        with contextlib.closing(connect(host, port)) as ws:
            ws.send("screen 0")
            token = token_path(host, port).read_text().strip()
            if not re.fullmatch("[a-fA-F0-9]{32}", token):
                raise ValueError("Invalid pairing")
            ws.send("auth " + token)
            ws.send("panel 1")
            control = claimed = permitted = False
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
                        elif key == "ctl":
                            control = value.startswith("browser ") and value.endswith(
                                " 1"
                            )
                        elif key == "state":
                            p = json.loads(value)
                            frequency(p["freq"])
                            state("ptt", bool(p["tx"]))
                            state("remote_app", p["app"])
                        elif key == "cw":
                            cw = (cw + json.loads(value))[-4096:]
                            state("remote_cw", cw)
                        elif key == "err":
                            state("remote_error", value[:80])
                now = time.monotonic()
                if now - ping > 5:
                    ws.send("ping")
                    ping = now
                if not p or p["tx"] or p["tune"]:
                    continue
                if not claimed and permitted and not p["app"]:
                    claimed = True
                    ws.send("control take")
                if not control or not permitted or p["app"]:
                    if p["app"] or claimed and not control:
                        take_tune()
                        take_commands()
                    continue
                hz = take_tune()
                if hz is not None and not p["lock"] and MIN_HZ <= hz <= MAX_HZ:
                    ws.send(f"set freq {int(hz)}")
                for name, val in take_commands():
                    if name == "mode" and val in modes:
                        ws.send(f"set mode {modes[val]}")
            if control:
                ws.send("control release")
    except LINK_ERRORS + (ValueError, KeyError, TypeError):
        state("remote_error", "Remote unavailable · reconnect")
