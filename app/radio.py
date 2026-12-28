"""OpenX6X00 LAN transport. TCI and Remote use independent WebSockets."""

import contextlib
import select
import socket
import os
import json
from pathlib import Path
import struct
import threading
import time

import numpy as np
import websocket

from tci_tx import DigitalTX
from models import PROFILES, MIN_HZ, MAX_HZ

RATE = 48000
FT8_RATE = RATE
START = (
    "audio_samplerate:24000;audio_stream_sample_type:int16;"
    "audio_stream_channels:1;audio_stream_samples:512;audio_start:0;"
)
MODES = {
    "lsb": 0,
    "usb": 1,
    "am": 2,
    "cw": 3,
    "nfm": 5,
    "cwr": 7,
    "digl": 0,
    "digu": 1,
    "sam": 2,
    "wfm": 5,
}
VOICE_MODES = {0: "lsb", 1: "usb", 2: "am", 3: "cw", 5: "nfm", 7: "cwr"}
LINK_ERRORS = (websocket.WebSocketException, OSError)


class RadioError(Exception):
    pass


class ConnectionLost(RadioError):
    pass


def connection_diagnostic(reason, phase):
    """Bounded private setup errors, excluding credentials and packet payloads."""
    try:
        root = (
            Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
            / "x6x00zero"
        )
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = root / "connection-diagnostics.jsonl"
        if path.exists() and path.stat().st_size > 131072:
            path.replace(root / "connection-diagnostics.previous.jsonl")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(
                json.dumps(
                    {
                        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "phase": phase,
                        "error": str(reason),
                    }
                )
                + "\n"
            )
    except OSError:
        pass


def pcm(frame, previous=None):
    if len(frame) < 64:
        return
    rx, rate, fmt, _, _, count, kind, channels = struct.unpack_from("<8I", frame)
    if rx or kind != 1:
        return
    if (
        rate not in (24000, RATE)
        or fmt not in (0, 3)
        or channels not in (1, 2)
        or not 0 < count <= 16384
        or count % channels
        or len(frame) != 64 + count * (4 if fmt == 3 else 2)
    ):
        raise RadioError("Unexpected TCI audio format")
    samples = np.frombuffer(frame, dtype="<f4" if fmt == 3 else "<i2", offset=64)[
        ::channels
    ]
    if fmt == 3:
        samples = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    if rate == 24000:
        # Keep the radio's native 24 kHz on the wire. Interpolate across
        # packet boundaries for the existing 48 kHz playback and DSP paths.
        out = np.empty(len(samples) * 2, dtype="<i2")
        out[1::2] = samples
        out[0] = (
            (int(samples[0]) if previous is None else previous) + int(samples[0])
        ) // 2
        out[2::2] = (samples[:-1].astype(np.int32) + samples[1:]) // 2
        return out.tobytes()
    return samples.tobytes()


def spectrum(frame):
    if len(frame) < 16:
        return
    tag, count, center, width, _ = struct.unpack_from("<HHIII", frame)
    if (
        tag != 0xFFFF
        or not count
        or not width
        or not center
        or len(frame) != 16 + count
    ):
        return
    db = np.frombuffer(frame, dtype="i1", offset=16).astype(np.int16)
    levels = np.clip((db - int(np.percentile(db, 15)) + 4) * 3, 0, 160)
    return center - width // 2, center + width // 2, levels.astype("u1").tobytes()


def connect(host, port):
    # Explicit LAN socket keeps proxy settings and redirects out of radio sessions.
    sock = socket.create_connection((host, port), timeout=2)
    try:
        return websocket.create_connection(
            f"ws://{host}:{port}/",
            socket=sock,
            timeout=2,
            header=["User-Agent: x6x00zero"],
            suppress_origin=True,
            redirect_limit=0,
        )
    except Exception:
        sock.close()
        raise


def panel(host, port, done, scope, events=None):
    while not done.is_set():
        try:
            with contextlib.closing(connect(host, port)) as ws:
                ws.send("screen 0")
                ws.send("panel 1")
                last = time.monotonic()
                while not done.is_set() and time.monotonic() - last < 6:
                    if not select.select([ws.sock], [], [], 0.2)[0]:
                        continue
                    frame = ws.recv()
                    if not frame:
                        break
                    if (
                        isinstance(frame, str)
                        and events is not None
                        and frame.startswith(("state ", "pwrmax ", "t ", "m "))
                    ):
                        events.put((frame, time.monotonic()))
                        if frame.startswith("t "):
                            last = time.monotonic()
                    if isinstance(frame, bytes):
                        data = spectrum(frame)
                        if data and not done.is_set():
                            scope(*data)
                            last = time.monotonic()
        except LINK_ERRORS:
            pass
        finally:
            if events is not None:
                events.put(("offline", time.monotonic()))
        done.wait(4)


class Session:
    def __init__(self, frequency, state):
        self.frequency, self.state = frequency, state
        self.identified = self.ready = False
        self.tx = None
        self.hz = self.mode = None

    def receive(self, message):
        for part in message.lower().split(";"):
            name, _, body = part.strip().partition(":")
            args = body.split(",")
            if name == "device":
                if body != "openx6x00":
                    raise RadioError("Expected OpenX6X00 firmware")
                self.identified = True
            elif name == "ready":
                if not self.identified:
                    raise RadioError("Missing OpenX6X00 identification")
                self.ready = True
            elif (
                name == "vfo"
                and len(args) == 3
                and args[:2] == ["0", "0"]
                and args[2].isdigit()
                and len(args[2]) <= 9
            ):
                self.hz = int(args[2])
                self.frequency(self.hz)
            elif name == "modulation" and len(args) == 2 and args[0] == "0":
                self.mode = args[1]
                self.state("modulation", self.mode)
                self.state("data_mode", int(self.mode in ("digu", "digl")))
                self.state("mode", MODES.get(self.mode, -1))
            elif name == "trx" and body in ("0,true", "0,false"):
                self.tx = body == "0,true"
                self.state("ptt", self.tx)

    def controls(self, target, actions):
        if not self.ready or self.tx is not False:
            return
        changed = (
            target is not None and MIN_HZ <= target <= MAX_HZ and target != self.hz
        )
        if changed:
            yield f"vfo:0,0,{int(target)};"
        for action, value in actions:
            mode = None
            if action == "ft8_receive":
                mode = "digu"
            elif action == "mode":
                mode = VOICE_MODES.get(value)
            elif action == "restore_mode" and value in MODES:
                mode = value
            if mode and (changed or mode != self.mode):
                yield f"modulation:0,{mode};"


def listen(
    host,
    port,
    remote,
    model,
    stop,
    status,
    play,
    frequency,
    scope,
    take_tune,
    take_commands,
    state,
    on_audio_gap=None,
    connect_deadline=None,
    take_tx=None,
):
    session = Session(frequency, state)
    done = threading.Event()
    worker = None
    try:
        status("Connecting to TCI")
        with contextlib.ExitStack() as stack:
            ws = stack.enter_context(contextlib.closing(connect(host, port)))
            tx = DigitalTX(ws, session, take_tx, model) if take_tx else None
            if tx:
                stack.callback(tx.cancel, "Disconnected")
            streaming = False
            previous = None
            last = time.monotonic()
            while not stop.is_set():
                if (
                    not streaming
                    and connect_deadline is not None
                    and time.monotonic() >= connect_deadline
                ) or time.monotonic() - last > 5:
                    raise ConnectionLost("TCI audio timed out")
                if streaming:
                    target, actions = take_tune(), take_commands()
                    if tx:
                        for name, value in actions:
                            tx.command(name, value)
                        tx.tick()
                        if tx.key is not None:
                            last = time.monotonic()
                    if not tx or tx.key is None:
                        for command in session.controls(target, actions):
                            ws.send(command)
                if not select.select([ws.sock], [], [], 0.05)[0]:
                    continue
                msg = ws.recv()
                if not msg:
                    raise ConnectionLost("TCI disconnected")
                if isinstance(msg, str):
                    session.receive(msg)
                    if tx:
                        tx.text(msg)
                    if session.ready and not streaming:
                        state("model", model)
                        state("profile", PROFILES[model])
                        state("tx_ready", False)
                        status("Opening RX stream")
                        ws.send(START)
                        streaming = True
                        worker = threading.Thread(
                            target=panel,
                            args=(
                                ws.sock.getpeername()[0],
                                remote,
                                done,
                                scope,
                                tx.events if tx else None,
                            ),
                            daemon=True,
                        )
                        worker.start()
                elif streaming:
                    if tx and len(msg) == 64:
                        tx.chrono(msg)
                        continue
                    audio = pcm(msg, previous)
                    if audio:
                        last = time.monotonic()
                        previous = struct.unpack_from("<h", audio, len(audio) - 2)[0]
                        play(audio)
    except LINK_ERRORS as exc:
        raise ConnectionLost("Check TCI host and port") from exc
    finally:
        done.set()
        if worker and worker.is_alive():
            worker.join(0.35)
        if on_audio_gap:
            on_audio_gap()
