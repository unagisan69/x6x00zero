import json
import unittest
from unittest.mock import Mock
import numpy as np

from digital import FT4, FT8
from ft8 import decode
from ft8qso import waveform
from ft8tx import Job
from radio import Session
from tci_tx import CHRONO, BLOCK, DigitalTX, AUDIO


class DigitalTests(unittest.TestCase):
    def setup_radio(self, spec=FT8):
        self.ws = Mock()
        self.state = {}
        self.radio = Session(int, self.state.__setitem__)
        dial = dict(spec.bands)["40m"]
        self.pending = []
        self.tx = DigitalTX(
            self.ws,
            self.radio,
            lambda: self.pending.pop() if self.pending else None,
            "X6100",
        )
        self.receive(
            f"device:OpenX6X00;ready;vfo:0,0,{dial};modulation:0,digu;trx:0,false;receive_only:false;tx_enable:0,true;rit_enable:0,false;rit_offset:0,0;split_enable:0,false;"
        )
        self.panel = dict(tx=0, lock=0, app="", freq=dial, mode=3, pwr=5, tune=0)
        self.update()
        self.tx.remote("pwrmax 100", 0)
        self.tx.remote("m -92", 0)
        self.tx.command("ft8_power", 5)
        self.tx.command("ft8_prepare", None)
        self.job = Job(waveform("CQ W1AW FN31", 1500, mode=spec.name), 0.2, dial)

    def receive(self, msg):
        self.radio.receive(msg)
        self.tx.text(msg)

    def update(self, **changes):
        self.panel.update(changes)
        self.tx.remote("state " + json.dumps(self.panel), 0)

    def begin(self):
        self.pending.append(self.job)
        self.tx.tick(0, 0)
        self.ws.send.assert_called_once_with("trx:0,true,tci;")
        self.receive("trx:0,true;")
        self.update(tx=1)

    def test_full_frames_decode_and_rx_confirmation(self):
        for spec in (FT8, FT4):
            with self.subTest(spec=spec.name):
                self.setup_radio(spec)
                self.begin()
                for n in range(700):
                    now = 0.2 + n * BLOCK
                    self.tx.remote("t 4.1 1.2 0.0", now)
                    self.tx.tick(now, now)
                    if self.tx.release is not None:
                        break
                    self.tx.chrono(CHRONO, now)
                self.assertIsNotNone(self.tx.release)
                self.receive("trx:0,false;")
                self.assertFalse(self.job.done.is_set())
                self.update(tx=0)
                self.tx.remote("m -90", now + 0.1)
                self.tx.tick(now + 0.1, now + 0.1)
                self.assertTrue(self.job.success, self.job.error)
                frames = [call.args[0] for call in self.ws.send_binary.call_args_list]
                self.assertTrue(all(len(f) == 1088 and f[:64] == AUDIO for f in frames))
                pcm = np.frombuffer(b"".join(f[64:] for f in frames), "<i2")[::2]
                data = np.zeros(round(12000 * spec.period), "<i2")
                data[6000 : 6000 + len(pcm)] = pcm
                self.assertIn(
                    "CQ W1AW FN31",
                    [r[2] for r in decode(data.tobytes(), mode=spec.name)],
                )

    def test_blocks(self):
        for changed in (
            dict(app="FT8"),
            dict(tune=1),
            dict(tx=1),
            dict(lock=1),
            dict(mode=2),
            dict(freq=1),
        ):
            self.setup_radio()
            self.update(**changed)
            self.tx.tick(0, 0)
            self.ws.send.assert_not_called()
            self.assertTrue(self.tx.fault)

    def test_power_readback(self):
        self.setup_radio()
        self.update(pwr=10)
        self.tx.tick(0, 0)
        self.ws.send.assert_called_once_with("drive:0,49;")
        self.assertFalse(self.tx.ready)
        self.update(pwr=5)
        self.tx.tick(0.1, 0.1)
        self.assertTrue(self.tx.ready)

    def test_denied_does_not_retry_or_require_reconnect(self):
        self.setup_radio()
        self.pending.append(self.job)
        self.tx.tick(0, 0)
        self.receive("trx:0,false;")
        self.assertIn("Allow once", self.tx.fault)
        self.assertFalse(self.job.started.is_set())
        self.tx.command("clear_fault", None)
        self.tx.tick(0.1, 0.1)
        self.assertIsNone(self.tx.fault)
        self.assertFalse(self.tx.ready)
        self.assertEqual(
            [c.args[0] for c in self.ws.send.call_args_list],
            ["trx:0,true,tci;", "trx:0,false;"],
        )

    def test_interrupted_audio_is_not_a_permission_request(self):
        self.setup_radio()
        self.begin()
        self.tx.chrono(CHRONO, 0.2)
        self.receive("trx:0,false;")
        self.assertIn("PTT dropped", self.tx.fault)
        self.assertFalse(self.job.success)

    def test_key_up_alc_trip_precedes_first_tone(self):
        self.setup_radio()
        self.begin()
        self.tx.remote("t 0.2 1.00 8.5", 0.1)
        self.ws.send.assert_called_with("trx:0,false;")
        self.assertTrue(self.job.done.is_set())
        self.assertFalse(self.job.started.is_set())
        self.assertIn("before audio", self.job.error)
        self.assertIn("ALC 8.5", self.job.error)
        self.ws.send_binary.assert_not_called()

    def test_abort(self):
        for fault in (
            "t 4 2.5 0",
            "t 6 1 0",
            "t 4 1 4",
            "t nan 1 0",
            "offline",
            "cancel",
            "late",
            "jump",
            "denied",
        ):
            with self.subTest(fault=fault):
                self.setup_radio()
                self.begin()
                if fault == "cancel":
                    self.job.cancel.set()
                    self.tx.tick(0.05, 0.05)
                elif fault == "late":
                    self.tx.tick(0.4, 0.4)
                elif fault == "jump":
                    self.tx.tick(0.05, 0.25)
                elif fault == "denied":
                    self.receive("trx:0,false;")
                else:
                    self.tx.remote(fault, 0.1)
                self.ws.send.assert_called_with("trx:0,false;")
                self.assertTrue(self.job.done.is_set())
                self.assertFalse(self.job.success)
                self.ws.send_binary.assert_not_called()
