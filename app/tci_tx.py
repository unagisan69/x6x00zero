"""One digital transmission at a time, paced by OpenX6X00 TX_CHRONO."""

import json
import math
import queue
import struct
import time

import numpy as np

from digital import FT8, FT4

HEADER = struct.Struct("<8I32x")
AUDIO = HEADER.pack(0, 24000, 0, 0, 0, 512, 2, 1)
CHRONO = HEADER.pack(0, 24000, 0, 0, 0, 512, 3, 1)
BLOCK = 512 / 24000


class DigitalTX:
    def __init__(self, ws, session, take, model):
        self.ws, self.radio, self.take, self.model = ws, session, take, model
        self.state = session.state
        self.events = queue.SimpleQueue()
        self.panel = {}
        self.limit = self.power = self.target = None
        self.last_meter = self.rf = -math.inf
        self.fault = self.job = self.key = self.release = None
        self.ready = False
        self.requested = False
        self.flags = {}

    def text(self, message):
        for part in message.lower().split(";"):
            name, _, value = part.strip().partition(":")
            if name in (
                "receive_only",
                "tx_enable",
                "split_enable",
                "rit_offset",
                "rit_enable",
            ):
                self.flags[name] = value
            if name == "trx" and value == "0,false" and self.key is not None:
                if self.release is None:
                    self.fail(
                        "PTT dropped during audio. Check radio."
                        if self.job.started.is_set()
                        else "TX refused. If prompted on radio, choose Allow once within 20 s. Stay connected, clear warning and retry."
                    )
                else:
                    self.rx_confirmed = True

    def remote(self, line, stamp):
        try:
            name, _, value = line.partition(" ")
            if name == "state":
                panel = json.loads(value)
                if not isinstance(panel, dict):
                    raise ValueError
                self.panel = panel
            elif name == "pwrmax":
                self.limit = int(value)
                if not 1 < self.limit <= 1000:
                    raise ValueError
            elif name == "m":
                if not math.isfinite(float(value)):
                    raise ValueError
                self.last_meter = stamp
            elif name == "t":
                watts, swr, alc = map(float, value.split())
                if not all(math.isfinite(x) and x >= 0 for x in (watts, swr, alc)):
                    raise ValueError
                self.last_meter = stamp
                if self.key is None or stamp < self.key:
                    return
                for field, val in (("watts", watts), ("swr", swr), ("alc", alc)):
                    self.state(field, val)
                    self.state(field + "_at", stamp)
                if swr > 2 or watts > self.power or (self.model == "X6100" and alc > 3):
                    phase = (
                        "before audio"
                        if self.job and not self.job.started.is_set()
                        else "after audio start"
                    )
                    self.fail(
                        f"RF limit {phase}: {watts:g} W, SWR {swr:g}, ALC {alc:g}"
                    )
                elif watts > 0 and swr >= 1 and self.job.started.is_set():
                    self.rf = stamp
            elif name == "offline":
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            self.panel = {}
            self.limit = None
            self.last_meter = -math.inf
            if self.requested:
                self.fail("Remote disconnected or invalid telemetry")

    def command(self, name, value):
        if name == "tx_fault":
            self.fail(value)
        elif (
            name == "clear_fault"
            and not self.job
            and self.radio.tx is False
            and self.panel.get("tx") == 0
        ):
            self.fault = None
            self.state("tx_fault", None)
        elif name == "disarm":
            self.requested = False
            self.set_ready(False)
            if self.job:
                self.cancel()
        elif name == "ft8_power":
            self.power = value
            self.target = None
            self.set_ready(False)
        elif name == "ft8_prepare" and not self.fault and not self.job:
            self.requested = True
            self.target = None

    def set_ready(self, ready):
        self.ready = ready
        self.state("power_ready", ready)
        self.state("tx_ready", ready)

    def finish(self, error):
        job = self.job
        self.job = self.key = self.release = None
        if job:
            job.error = error
            job.success = not error
            job.done.set()

    def cancel(self, reason="Cancelled"):
        try:
            if self.key is not None:
                self.ws.send("trx:0,false;")
        finally:
            self.finish(reason)

    def fail(self, reason):
        self.fault = reason
        self.requested = False
        self.set_ready(False)
        self.state("tx_fault", reason)
        self.cancel(reason)

    def check(self, now):
        p = self.panel
        if now - self.last_meter > 0.65 or not p or not self.limit:
            return "Check Remote panel and meters"
        if p.get("app") != "" or p.get("tune") != 0 or p.get("lock") != 0:
            return "Close radio apps, unlock and stop tuning"
        if self.key is None and (self.radio.tx is not False or p.get("tx") != 0):
            return "Radio busy"
        if (
            self.radio.mode != "digu"
            or p.get("freq") != self.radio.hz
            or p.get("mode") != 3
        ):
            return "Wait for DIGU and dial confirmation"
        expected = dict(
            receive_only="false",
            tx_enable="0,true",
            split_enable="0,false",
            rit_offset="0,0",
            rit_enable="0,false",
        )
        if self.flags != expected:
            return "Check TX permission, split and RIT"
        if type(self.power) is not int or not 1 <= self.power <= min(
            10, self.limit / 10
        ):
            return "Power exceeds radio limit"
        if self.target is None:
            drive = (10 * self.power - 1) * 100 // (self.limit - 1)
            self.target = (1 + drive * (self.limit - 1) / 100) / 10
            if p.get("pwr") != self.power:
                self.ws.send(f"drive:0,{drive};")
        measured = p.get("pwr")
        if (
            type(measured) not in (int, float)
            or not self.target - 0.06 <= measured <= self.power
        ):
            return "Waiting for radio power readback"
        return ""

    def tick(self, now=None, wall=None):
        now = time.monotonic() if now is None else now
        wall = time.time() if wall is None else wall
        while not self.events.empty():
            self.remote(*self.events.get())
        if self.job is None:
            self.job = self.take()
            if self.job:
                self.start = now + (self.job.start - wall)
                self.pos = 0
                self.rf = -math.inf
        job = self.job
        if job and (job.cancel.is_set() or not self.requested):
            self.cancel()
            return
        if not self.requested:
            return
        error = self.check(now)
        if error:
            if self.ready or job or not error.startswith("Waiting"):
                self.fail(error)
            return
        if not self.ready:
            self.set_ready(True)
        if not job:
            return
        if (
            abs((job.start - wall) - (self.start - now)) > 0.1
            or self.radio.hz != job.dial
        ):
            self.fail("Clock or dial changed")
        elif self.release is not None:
            if (
                self.rx_confirmed
                and self.radio.tx is False
                and self.panel.get("tx") == 0
                and self.last_meter > self.release
            ):
                self.finish("")
            elif now - self.release > 0.8:
                self.fail("RX not confirmed. Check radio")
        elif self.key is None:
            if not any(
                job.dial in dict(s.bands).values()
                and job.dial <= 55000000
                and len(job.pcm) == round(s.duration * 48000) * 2
                for s in (FT8, FT4)
            ):
                self.fail("Invalid digital job")
            elif now >= self.start:
                self.fail("Missed TX slot")
            elif now >= self.start - 0.24:
                self.data = np.frombuffer(job.pcm, "<i2")[::2].tobytes()
                self.key = self.last_packet = now
                self.ws.send("trx:0,true,tci;")
        elif (
            now - self.last_packet > 0.3
            or now - self.start > len(self.data) / 48000 + 0.45
        ):
            self.fail("TX audio timing lost")
        elif now - self.start > 1 and now - self.rf > 0.65:
            self.fail("No fresh RF power and SWR")
        elif (
            self.pos >= len(self.data)
            and now >= self.start + len(self.data) / 48000 + 0.2
        ):
            self.rx_confirmed = False
            self.release = now
            self.ws.send("trx:0,false;trx:0;")

    def chrono(self, frame, now=None):
        if self.key is None or self.release is not None:
            return
        now = time.monotonic() if now is None else now
        if frame != CHRONO or self.job.cancel.is_set():
            self.fail("TX pacing interrupted")
            return
        self.last_packet = now
        block = b""
        if now >= self.start and self.pos < len(self.data):
            if not self.radio.tx or abs(now - self.start - self.pos / 48000) > 0.16:
                self.fail("TX timing or PTT not confirmed")
                return
            self.job.started.set()
            block = self.data[self.pos : self.pos + 1024]
            self.pos += len(block)
        self.ws.send_binary(AUDIO + block.ljust(1024, b"\0"))
