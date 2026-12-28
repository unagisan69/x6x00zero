import threading
import unittest
from unittest.mock import patch, Mock

import numpy as np

from ft8 import Decoder
from radio import Playout


class NetworkTiming(unittest.TestCase):
    def test_delayed_burst_is_played_once_in_order(self):
        sent = []
        output = Playout(lambda data: sent.append(data), None)
        frames = [bytes([i]) * 960 for i in range(220)]
        for i in range(315):
            if i < 220:
                if i == 180:
                    for packet in frames[110:180]:
                        output.push(packet, i / 100)
                if i < 110 or i >= 180:
                    output.push(frames[i], i / 100)
            if len(sent) < 220:
                output.pump(i / 100)
        self.assertEqual(sent, frames)
        self.assertEqual(output.underruns, 0)
        self.assertEqual(output.overruns, 0)

    def test_playout_runs_when_network_reader_stalls(self):
        ready = threading.Event()
        sent = []

        def play(data):
            sent.append(data)
            if len(sent) == 4:
                ready.set()

        output = Playout(play, None)
        import time

        for _ in range(48):
            output.push(bytes(1920), time.monotonic())
        output.start()
        try:
            self.assertTrue(ready.wait(1))
        finally:
            output.close()
        self.assertFalse(output.worker.is_alive())
        self.assertIsNone(output.error)

    def test_rebuffer_and_discard_stale_audio(self):
        gap = Mock()
        output = Playout(Mock(), gap)
        output.push(bytes(86400), 0)
        output.pump(0)
        output.pump(1)
        gap.assert_called_once()
        self.assertIsNone(output.due)
        output.push(bytes(160000), 2)
        output.push(bytes(40000), 3)
        self.assertEqual(output.overruns, 1)
        self.assertEqual(output.size, 40000)
        output.reset()
        self.assertFalse(output.queue)

    def test_receive_backlog_preserves_samples_and_utc(self):
        with patch.object(threading.Thread, "start"):
            for mode in ("FT8", "FT4"):
                decoder = Decoder(rate=12000, mode=mode)
                decoder.activate()
                values = np.arange(24000, dtype="<i2")
                for i in range(100):
                    stamp = (i + 1) * 0.02
                    if 20 <= i <= 60:
                        stamp = 1.22
                    decoder.feed(values[i * 240 : (i + 1) * 240].tobytes(), now=stamp)
                self.assertEqual(decoder.anchor, 0)
                self.assertEqual(b"".join(decoder.parts), values.tobytes())
                self.assertFalse(decoder.delayed)

    def test_missing_samples_and_retune_reset(self):
        with patch.object(threading.Thread, "start"):
            decoder = Decoder(rate=12000)
        decoder.activate()
        decoder.feed(bytes(480), now=0.02)
        decoder.feed(bytes(480), now=0.92)
        self.assertTrue(decoder.delayed)
        for i in range(1, 14):
            decoder.feed(bytes(480), now=0.92 + i * 0.02)
        self.assertFalse(decoder.complete)
        self.assertFalse(decoder.parts)
        decoder.feed(bytes(480), now=2.1)
        decoder.activate(False)
        self.assertFalse(decoder.delayed)
