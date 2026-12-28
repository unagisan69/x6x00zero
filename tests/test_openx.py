import struct
import unittest
import runpy

from radio import Session, spectrum, pcm, RadioError, START
from models import PROFILES


class OpenX(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.freq = []
        self.radio = Session(self.freq.append, self.state.__setitem__)
        self.radio.receive(
            "device:OpenX6X00;vfo:0,0,7074000;modulation:0,digu;trx:0,false;ready;"
        )

    def test_receive_only(self):
        self.assertEqual(set(PROFILES), {"X6100", "X6200"})
        for p in PROFILES.values():
            self.assertFalse(p["transmit"] or p["tuner"])
        self.assertEqual(self.freq, [7074000])
        self.assertEqual(self.state["mode"], 1)
        self.assertEqual(self.state["data_mode"], 1)
        self.assertEqual(
            list(
                self.radio.controls(
                    None,
                    [
                        (a, 1)
                        for a in [
                            "cw_send",
                            "ptt",
                            "tuner",
                            "ft8_power",
                            "force_rx",
                            "ft8_receive",
                        ]
                    ],
                )
            ),
            [],
        )
        self.assertNotIn("trx", START)

    def test_control(self):
        self.assertEqual(
            list(self.radio.controls(14074000, [("ft8_receive", None)])),
            ["vfo:0,0,14074000;", "modulation:0,digu;"],
        )
        self.assertEqual(
            list(self.radio.controls(None, [("mode", 3)])), ["modulation:0,cw;"]
        )
        self.radio.receive("trx:0,true;")
        self.assertEqual(list(self.radio.controls(7100000, [("mode", 1)])), [])
        with self.assertRaises(RadioError):
            self.radio.receive("device:unknown;")

    def test_audio(self):
        header = struct.pack("<8I32x", 0, 48000, 0, 0, 0, 2, 1, 1)
        self.assertEqual(pcm(header + b"abcd"), b"abcd")
        with self.assertRaises(RadioError):
            pcm(header + b"abc")
        self.assertEqual(
            pcm(struct.pack("<8I32x2f", 0, 48000, 3, 0, 0, 2, 1, 2, 1.0, 0.0)),
            b"\xff\x7f",
        )

    def test_native_rate_interpolation_does_not_wrap(self):
        frame = struct.pack("<8I32x2h", 0, 24000, 0, 0, 0, 2, 1, 1, 32000, 30000)
        self.assertEqual(
            struct.unpack("<4h", pcm(frame, 28000)), (30000, 32000, 31000, 30000)
        )

    def test_scope(self):
        frame = struct.pack("<HHIII3b", 65535, 3, 7074000, 100000, 3, -120, -60, -110)
        lo, hi, bins = spectrum(frame)
        self.assertEqual((lo, hi), (7024000, 7124000))
        self.assertGreater(bins[1], bins[2])
        self.assertIsNone(spectrum(frame[:-1]))

    def test_configuration(self):
        parse = runpy.run_path("app/x6x00zero")["connection"]
        self.assertEqual(
            parse(["x6200.local", "50001", "50002", "X6200"]),
            ("x6200.local", 50001, 50002, "X6200"),
        )
        with self.assertRaises(RadioError):
            parse(["other/host", "50001", "50002", "X6100"])
