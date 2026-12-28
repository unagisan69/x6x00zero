"""Operator-started rounds. Only the radio sequences and logs exchanges."""

import re
from ft8auto import AutoCQ
from ft8qso import call_fields
from ft8log import DEFAULTS, validate_digital


class Rounds:
    def __init__(self, settings, own, dial, ft):
        validate_digital(settings)
        self.cfg = {**DEFAULTS, **settings}
        self.own = own
        self.dial = dial
        self.queue = {}
        self.completed = set()
        self.rr73_counts = {}
        self.after_id = 0
        self.redirect = None
        self.last_sent = ""
        self.tried = set()
        self.begin("cq", "")
        self.logged = ft.get("logged")
        self.logged_age = ft.get("logged_s", -1)

    def hear(self, msg):
        call, tail = call_fields(msg)
        if (
            not msg.local_tx
            and msg.text.startswith(self.own + " ")
            and tail not in ("73", "RR73", "RRR")
            and "<" not in msg.text
            and AutoCQ.automatic_call(call)
            and call not in self.completed
            and call not in (self.partner, self.own)
            and (call in self.queue or len(self.queue) < 16)
        ):
            self.queue[call] = msg

    def interruptible(self, f):
        """Only an unanswered, still queued solicitation may yield to a caller."""
        if self.resume is not None or self.redirect or not f.get("tx"):
            return False
        text = f.get("next", "")
        if not text or text != self.stage:
            return False
        if self.phase == "cq":
            return f.get("cq") and text.startswith("CQ ")
        return (
            self.phase == "target"
            and not f.get("cq")
            and text.startswith(f"{self.partner} {self.own} ")
            and re.fullmatch(r"[A-R]{2}\d{2}", text.split()[-1]) is not None
        )

    def observe(self, f):
        call, age = f.get("logged"), f.get("logged_s", -1)
        if call and age >= 0 and (call != self.logged or age < self.logged_age):
            self.completed.add(call)
            self.queue.pop(call, None)
            if call == self.partner:
                self.phase = "logged"
        self.logged, self.logged_age = call, age
        text = f.get("next", "")
        if not text or text == self.stage:
            return
        self.stage, self.count = text, 0
        parts = text.split()
        if parts and parts[0] != "CQ":
            if self.phase != "target" or self.partner != parts[0] or self.answered:
                if self.phase != "logged":
                    self.phase = "exchange"
            self.answered = True
            self.partner = parts[0]
            self.queue.pop(self.partner, None)

    def response(self, rows, period):
        """New directed traffic after the last TX, in firmware ID order."""
        for m, i, age in rows:
            if i <= self.after_id or age > 2 * period or m.local_tx:
                continue
            words = m.text.split()
            if (
                len(words) != 3
                or words[0] != self.own
                or not AutoCQ.automatic_call(words[1])
            ):
                continue
            _, call, tail = words
            if call == self.own:
                continue
            if self.last_sent == f"{call} {self.own} RR73" and re.fullmatch(
                r"R[+-]\d{2}", tail
            ):
                if self.rr73_counts.get(call, 0) < int(
                    self.cfg["auto_exchange_attempts"]
                ):
                    return m
                continue
            if call in self.completed or tail == "73":
                continue
            if re.fullmatch(r"(?:R?[+-]\d{2}|[A-R]{2}\d{2}|RRR|RR73)", tail):
                return m
        return None

    def sent(self):
        self.last_sent = self.stage
        if self.stage.endswith(" RR73"):
            self.rr73_counts[self.partner] = self.rr73_counts.get(self.partner, 0) + 1
        self.count += 1
        key = {"cq": "auto_cq_count", "target": "auto_target_attempts"}.get(
            self.phase, "auto_exchange_attempts"
        )
        return self.phase == "logged" or self.count >= int(self.cfg[key])

    def choose(self, rows, worked):
        """Rows are newest first and still addressable in the firmware ring."""
        live = {id(m) for m, age in rows if age < 120}
        for call, msg in list(self.queue.items()):
            del self.queue[call]
            if id(msg) in live and call not in self.completed:
                self.begin("exchange", call)
                return msg
        if self.phase in ("cq", "target"):
            latest = {}
            for msg, age in rows:
                if msg.local_tx or age >= 90:
                    continue
                call, _ = call_fields(msg)
                latest.setdefault(call, msg)
            eligible = [
                m
                for call, m in latest.items()
                if m.text.startswith("CQ ")
                and "<" not in m.text
                and AutoCQ.automatic_call(call)
                and call != self.own
                and call not in self.completed
                and call not in self.tried
                and not (self.cfg["hide_worked"] and call in worked)
                and 200 <= m.hz <= 2800
            ]
            if eligible and len(self.tried) < int(self.cfg["auto_target_count"]):
                msg = max(eligible, key=lambda m: m.snr)
                call = call_fields(msg)[0]
                self.tried.add(call)
                self.begin("target", call)
                return msg
            if not self.cfg["auto_indefinite"]:
                return False
        self.tried.clear()
        self.begin("cq", "")
        return None

    def begin(self, phase, call):
        self.phase, self.partner = phase, call
        self.stage, self.count, self.answered = "", 0, False
        self.resume = None
