import json
import os
import struct
import tempfile
import time
import unittest
from unittest.mock import patch, Mock
from native_remote import RemoteDigital, token_path, pair


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.ws = Mock()
        self.rx = r = RemoteDigital("FT8")
        r.ready_at = 0
        r.last_ping = time.monotonic()
        r.receive("role operate 1 x6x00zero")
        r.receive("ctl browser x6x00zero 1")
        self.panel = dict(freq=7074000, mode=3, tx=0, tune=0, pwr=5, app="FT8")
        r.receive("state " + json.dumps(self.panel))
        self.f = dict(
            open=1,
            proto=1,
            slot=15000,
            tx=0,
            sending=0,
            next="",
            cq=0,
            hound=0,
            qso=0,
            nocall=0,
            txf=1500,
        )
        r.receive("ft8 " + json.dumps(self.f))
        r.receive("m -91")
        cfg = patch(
            "ft8log.load_settings", return_value={"tx_hz": "Auto", "tx_power_w": 5}
        )
        self.settings = cfg.start()
        self.addCleanup(cfg.stop)

    def tick(self):
        self.rx.tick(self.ws, time.monotonic())

    def update(self, **kw):
        self.f.update(kw)
        self.rx.receive("ft8 " + json.dumps(self.f))

    def row(self):
        self.rx.receive(
            "ft8r "
            + json.dumps(
                dict(
                    x=time.strftime("%H:%M:%S", time.gmtime()) + " CQ W1AW FN31",
                    t=3,
                    id=124,
                    f=700,
                    snr=-7,
                )
            )
        )

    def test_no_tx_on_connect_and_no_replay(self):
        self.tick()
        self.ws.send.assert_not_called()
        self.rx.action("cq", dial=7074000)
        self.tick()
        self.tick()
        self.ws.send.assert_called_once_with("ft8 cq")
        self.ws.send_binary.assert_not_called()
        self.update(tx=1, cq=1)
        self.rx.action("stop")
        self.tick()
        self.ws.send.assert_called_with("ft8 stop")
        self.update(tx=0, cq=0)
        self.assertFalse(self.rx.active)

    def test_cancel_pending_and_block_stale_state(self):
        self.rx.action("cq", dial=7074000)
        self.rx.stop_tx()
        self.tick()
        self.rx.meter -= 3
        self.rx.action("cq", dial=7074000)
        self.tick()
        self.ws.send.assert_not_called()
        self.assertIn("tx_fault", self.rx.radio_state)

    def test_short_tx_stops_repeats(self):
        self.rx.action("cq", dial=7074000)
        self.tick()
        self.update(tx=1, cq=1, sending=1)
        self.rx.receive("t 0.7 1 0")
        self.update(sending=0)
        self.tick()
        self.ws.send.assert_called_with("ft8 stop")
        self.assertIn("Short TX", self.rx.radio_state["tx_fault"])

    def test_reply_uses_live_row(self):
        self.row()
        self.row()
        rows, _, _ = self.rx.snapshot()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].text, "CQ W1AW FN31")
        self.rx.action("call_selected", rows[0], 7074000)
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 124")

    def test_clear_invalidates_reply(self):
        self.row()
        old = self.rx.snapshot()[0][0]
        self.rx.activate(clear=True)
        self.rx.action("reply", old, 7074000)
        self.tick()
        self.ws.send.assert_not_called()

    def test_view_or_excess_power_never_keys(self):
        for msg in (
            "role view 0 -",
            "role operate 0 test",
            "ctl none 0",
            "state " + json.dumps(dict(self.panel, pwr=6)),
        ):
            self.rx.receive("role operate 1 test")
            self.rx.receive("ctl browser test 1")
            self.rx.action("clear_fault")
            self.rx.receive(msg)
            self.rx.action("cq", dial=7074000)
            self.tick()
            self.assertIn("tx_fault", self.rx.radio_state)
        self.ws.send.assert_not_called()

    def test_waterfall_and_ft4(self):
        r = self.rx
        r.receive(struct.pack("<4H", 65533, 32, 100, 2900) + bytes(32))
        self.assertEqual(r.strip(320, 50).size, (320, 50))
        self.update(proto=0, slot=7500)
        self.assertFalse(r.ready)
        self.assertFalse(r.waterfall)
        other = RemoteDigital("FT4")
        other.receive("state " + json.dumps(dict(self.panel, app="FT4", freq=7047500)))
        other.receive("ft8 " + json.dumps(self.f))
        other.receive("m -80")
        self.assertTrue(other.ready)

    def test_private_pairing(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(
            os.environ, XDG_CONFIG_HOME=d
        ), patch("native_remote.connect", return_value=self.ws):
            self.ws.recv.side_effect = [
                "pairing code shown",
                "paired " + "a" * 32 + " operate 1",
            ]
            self.assertTrue(pair("test.local", 50002, lambda: "000000"))
            self.assertEqual(
                token_path("test.local", 50002).stat().st_mode & 0o777, 0o600
            )
