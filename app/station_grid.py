"""Guarded QTH entry using OpenX6X00 0.3.14's 800x480 front panel."""

import contextlib
import io
import json
import re
import time
from PIL import Image
from native_remote import connect, subscribe
import radio_identity

# Compact luminance fingerprints of the fixed labels in the English UI.
APPS = ((20, 76, 73, 101), 0x393E3B7C1FEC3FEC00000000)
SETTINGS = ((55, 322, 159, 377), 0x7FC07FC020007FC07FC0004)
QTH = ((166, 261, 280, 296), 0x7FBE7FBFFFBF00BE00000000)
STATION = ((167, 126, 269, 156), 0x3EFB3EEA3FAB3FAE00000000)


def matches(im, label):
    box, bits = label
    pixels = im.convert("L").crop(box).resize((16, 8)).tobytes()
    mean = sum(pixels) / len(pixels)
    actual = sum((p > mean) << i for i, p in enumerate(pixels))
    return (actual ^ bits).bit_count() <= 8


def apps(im):
    return matches(im, APPS)


def station(im):
    return matches(im, STATION) and matches(im, QTH)


def highlighted(im, y):
    return any(
        r > 165 and g > 112 and b < 105
        for r, g, b in list(
            zip(*[c.tobytes() for c in im.crop((658, y, 760, y + 10)).split()])
        )
    )


# MFK selection order. The numeric layer replaces the letter rows.
ALPHA = "#QWERTYUIOP<^ASDFGHJKL!__ZXCVBNM_______*"
DIGITS = "1234567890<^"


def selected(im, layer, key):
    numeric = im.getpixel((23, 377))[0] > 240
    if numeric != (layer == DIGITS):
        return False
    i = layer.index(key)
    if layer == DIGITS:
        x, y = (11 + round(66.6 * i) if i < 10 else (677 if i == 10 else 11)), (
            251 if i < 11 else 308
        )
    elif key == "*":
        x, y = 684, 422
    elif i < 12:
        x, y = [11, 85, 146, 208, 269, 331, 392, 454, 515, 577, 639, 700][i], 251
    elif i < 22:
        x, y = [11, 122, 183, 244, 305, 366, 427, 488, 549, 611][i - 12], 308
    else:
        x, y = [142, 208, 274, 339, 405, 471, 537][i - 25], 365
    r, g, b = im.getpixel((x + 10, y + 10))
    return (
        r > g + 18
        and g < 65
        and any(im.getpixel((x + j, y + 18))[0] > 145 for j in range(4))
        and im.getpixel((380, 434))[0] > 185
    )


class Editor:
    def __init__(self, ws):
        self.ws = ws
        self.role = self.ctl = self.version = ""
        self.p, self.f = {}, {}
        self.meter = 0
        self.seq = 0
        self.taken = False
        self.cancel = None

    def idle(self):
        return (
            time.monotonic() - self.meter < 1.5
            and self.p.get("tx") == self.p.get("tune") == 0
            and not self.p.get("app")
            and self.f.get("open")
            == self.f.get("tx")
            == self.f.get("sending")
            == self.f.get("cq")
            == 0
        )

    def check(self):
        if not self.idle() or self.ctl != "1" or self.role not in ("operate", "admin"):
            raise ValueError("Grid update stopped. Check idle RX and Remote control.")

    def wait(self, test, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            m = self.ws.recv()
            if not m:
                raise ValueError("Radio disconnected")
            im = None
            if isinstance(m, str):
                k, _, v = m.partition(" ")
                if k == "state":
                    self.p = json.loads(v)
                elif k == "ft8":
                    self.f = json.loads(v)
                elif k == "hello":
                    self.version = v
                elif k == "role":
                    self.role = v.split()[0]
                elif k == "ctl":
                    self.ctl = v.split()[-1]
                elif k == "err":
                    raise ValueError("Radio refused Remote command")
                elif k in ("m", "t"):
                    self.meter = time.monotonic()
                elif k == "tx" and v == "1":
                    raise ValueError("Radio transmitting")
            elif m[8:10] == b"\xff\xd8":
                with Image.open(io.BytesIO(m[8:])) as jpg:
                    if jpg.size != (800, 480):
                        raise ValueError("Unsupported Remote screen size")
                    im = jpg.convert("RGB")
            if self.taken:
                self.check()
            if test(m, im):
                return im
        raise ValueError("Could not confirm the radio screen. Check QTH on radio.")

    def fresh(self):
        if self.cancel and self.cancel.is_set():
            raise ValueError("Cancelled. Check the open editor on the radio.")
        self.seq += 1
        start = time.monotonic()
        self.ws.send(f"ping {self.seq}")
        self.wait(lambda m, i: m == f"pong {self.seq}", 2)
        if time.monotonic() - start > 1.5:
            raise ValueError("Slow Remote link")
        self.check()

    def screen(self, test):
        self.fresh()
        return self.wait(lambda m, i: i is not None and test(i))

    def key(self, name="MFK"):
        self.fresh()
        self.ws.send("key " + name + " 1")
        time.sleep(0.105)
        self.ws.send("key " + name + " 0")
        time.sleep(0.14)

    def turn(self, n):
        if n:
            self.fresh()
            self.ws.send(f"knob mfk {n}")

    def open(self):
        self.wait(
            lambda m, i: self.p
            and self.f
            and self.meter
            and self.ctl
            and self.role in ("admin", "operate")
        )
        if not self.version.startswith("OpenX6X00 - v0.3.14 "):
            raise ValueError("Grid editor requires OpenX6X00 0.3.14")
        if not self.idle():
            raise ValueError("Exit FT8/FT4 and return to the radio home screen first")
        self.ws.send("control take")
        self.wait(lambda m, i: self.ctl == "1")
        self.taken = True
        self.ws.send("screen 1")
        im = self.screen(lambda im: True)
        if not station(im):
            if not apps(im):
                self.key("APP")
                self.screen(apps)
            self.turn(24)
            self.screen(
                lambda im: apps(im)
                and matches(im, SETTINGS)
                and im.getpixel((10, 350))[2] > 135
            )
            self.key()
            im = self.screen(station)
        if highlighted(im, 161):
            self.turn(2)
        elif highlighted(im, 209):
            self.turn(1)
        elif not highlighted(im, 257):
            raise ValueError("Select General → QTH locator on the radio")
        self.screen(lambda im: station(im) and highlighted(im, 257))
        self.key()
        self.screen(lambda im: selected(im, ALPHA, "#"))

    def enter(self, grid):
        layer, pos = ALPHA, 0
        for key in (
            "<" * 6
            + grid[:2]
            + "#"
            + grid[2:4]
            + ("^" + grid[4:] if len(grid) > 4 else "")
            + "*"
        ):
            if key == "*" and layer == DIGITS:
                self.turn(DIGITS.index("^") - pos)
                self.screen(lambda im: selected(im, DIGITS, "^"))
                self.key()
                layer, pos = ALPHA, 11
            index = layer.index(key)
            self.turn(index - pos)
            im = self.screen(lambda im: selected(im, layer, key))
            if key == "*":
                return im
            self.key()
            pos = index
            if key == "#":
                layer, pos = DIGITS, 0
            elif key == "^":
                layer, pos = ALPHA, 11
                self.turn(1)
                self.screen(lambda im: selected(im, ALPHA, "^"))
                self.key()
                pos = 12

    def commit(self, preview):
        im = self.screen(lambda im: selected(im, ALPHA, "*"))
        from PIL import ImageChops

        # Ignore JPEG noise and the blinking cursor after the text.
        def text(im):
            return (
                im.crop((117, 124, 310, 166))
                .convert("L")
                .point(lambda p: 255 if p > 212 else 0)
            )

        if sum(ImageChops.difference(text(preview), text(im)).tobytes()) > 255 * 120:
            raise ValueError("Radio entry changed. Verify the locator on the radio.")
        self.key()
        self.screen(station)


def update(host, port, grid, confirm, cancel=None):
    if not re.fullmatch(r"[A-R]{2}[0-9]{2}(?:[A-X]{2})?", grid):
        raise ValueError("Enter a four or six character locator")
    old = radio_identity.read(host)
    with contextlib.closing(connect(host, port)) as ws:
        editor = Editor(ws)
        editor.cancel = cancel
        try:
            subscribe(ws, host, port)
            editor.open()
            preview = editor.enter(grid)
            if not confirm(preview, editor):
                raise ValueError("Not saved. Cancel the open editor on the radio.")
            editor.commit(preview)
            editor.key("APP")
            editor.screen(apps)
            editor.key("APP")
        finally:
            if editor.taken:
                with contextlib.suppress(Exception):
                    ws.send("control release")
    for _ in range(4):
        time.sleep(0.6)
        station_data = radio_identity.read(host)
        if station_data == dict(old, grid=grid):
            radio_identity.remember(host, station_data)
            return
    raise ValueError(
        "Radio did not confirm the requested grid. Check Settings on the radio."
    )


def dialog(root, host, port, grid):
    import tkinter as tk
    from tkinter import ttk, messagebox
    from PIL import ImageTk
    import queue, threading

    if not messagebox.askokcancel(
        "Change radio grid",
        f"Set {host} to {grid}? Exit FT8/FT4 and leave the radio on its home screen. This takes Remote control. Leave the knobs and keys alone until finished.",
        parent=root,
    ):
        return False
    win = tk.Toplevel(root)
    win.title("Radio grid")
    win.transient(root)
    win.grab_set()
    status = ttk.Label(win, text=f"Entering {grid} on {host}…", padding=15)
    status.pack()
    pic = ttk.Label(win)
    pic.pack()
    events = queue.Queue()
    cancel = threading.Event()
    approved = threading.Event()

    def accept():
        approved.set()
        yes.configure(state="disabled")
        no.configure(state="disabled")
        status.configure(text="Verifying the saved locator on the radio…")

    def reject():
        if not approved.is_set():
            cancel.set()
            yes.configure(state="disabled")
            status.configure(text="Cancelling…")

    yes = ttk.Button(win, text="Confirm " + grid, command=accept, state="disabled")
    yes.pack(side="right", padx=12, pady=10)
    no = ttk.Button(win, text="Cancel", command=reject)
    no.pack(side="left", padx=12, pady=10)
    win.protocol("WM_DELETE_WINDOW", reject)

    def review(im, editor):
        events.put(("preview", im))
        deadline = time.monotonic() + 90
        while not cancel.is_set() and time.monotonic() < deadline:
            if approved.wait(0.18):
                return True
            editor.fresh()
        return False

    def worker():
        try:
            update(host, port, grid, review, cancel)
        except Exception as e:
            events.put(
                (
                    "error",
                    (
                        str(e)
                        if isinstance(e, ValueError)
                        else "Radio grid unconfirmed. Check the X6100 and pairing."
                    ),
                )
            )
        else:
            events.put(("ok", None))

    result = []

    def poll():
        try:
            k, data = events.get_nowait()
        except queue.Empty:
            pass
        else:
            if k != "preview":
                result.append(data)
                win.destroy()
                return
            if not cancel.is_set():
                pic.image = ImageTk.PhotoImage(data.crop((100, 80, 702, 210)))
                pic.configure(image=pic.image)
                status.configure(
                    text=f"Confirm only if this radio display reads {grid}."
                )
                yes.configure(state="normal")
        win.after(100, poll)

    threading.Thread(target=worker, daemon=True).start()
    poll()
    root.wait_window(win)
    if not result or result[0]:
        raise ValueError(result[0] if result else "Radio grid unconfirmed")
    return True
