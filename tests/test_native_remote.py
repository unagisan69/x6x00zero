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

    def timed_slot(self, late, elapsed, watts, countdown=1500):
        self.auto_start()
        start = time.monotonic()
        with patch("native_remote.time.monotonic", return_value=start):
            self.update(**{"in": countdown})
        begin = start + 2 + late
        with patch("native_remote.time.monotonic", return_value=begin):
            self.update(sending=1)
        with patch("native_remote.time.monotonic", return_value=begin + elapsed - 0.2):
            self.rx.receive(f"t {watts} 1.3 0")
        with patch("native_remote.time.monotonic", return_value=begin + elapsed):
            self.update(sending=0)
            self.tick()

    def test_trimmed_start_with_rf_through_slot_end(self):
        self.timed_slot(1.6, 11.04, 4)
        self.assertTrue(self.rx.auto_active)
        self.assertEqual(self.rx.rounds.count, 1)
        self.assertNotIn("tx_fault", self.rx.radio_state)

    def test_early_end_stops_even_with_power(self):
        self.timed_slot(0, 11.04, 4)
        self.assertIn("11.0s", self.rx.radio_state["tx_fault"])
        self.ws.send.assert_called_with("ft8 stop")

    def test_trimmed_start_without_rf_stops(self):
        self.timed_slot(1.6, 11.04, 0)
        self.ws.send.assert_called_with("ft8 stop")

    def test_short_without_countdown_stops(self):
        self.timed_slot(1.6, 11.04, 4, countdown=0)
        self.ws.send.assert_called_with("ft8 stop")

    def test_excessive_trim_stops(self):
        self.timed_slot(3, 9.64, 4)
        self.ws.send.assert_called_with("ft8 stop")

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
            "state " + json.dumps(dict(self.panel, pwr=11)),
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

    def test_live_power_and_idle_tx_enable(self):
        self.settings.return_value["tx_power_w"] = 1
        self.rx.receive("pwrmax 100")
        self.rx.receive("state " + json.dumps(dict(self.panel, pwr=10)))
        self.update(tx=1, qso=1)
        self.row()
        self.rx.action("call_selected", self.rx.rows[0][0], 7074000)
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 124")
        self.assertEqual(self.rx.limit, 10)

    def test_expired_selection_refreshes_same_station(self):
        self.row()
        msg = self.rx.rows[0][0]
        self.rx.receive(
            "ft8r "
            + json.dumps(
                dict(
                    x=time.strftime("%H:%M:%S", time.gmtime()) + " CQ W1AW FN31",
                    t=3,
                    id=201,
                    f=901,
                    snr=-4,
                )
            )
        )
        self.rx.action("call_selected", msg, 7074000)
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 201")

    def test_tx_freezes_waterfall_and_discards_clicks(self):
        r = self.rx
        r.receive(struct.pack("<4H", 65533, 32, 100, 2900) + bytes(32))
        self.assertTrue(r.set_offset(fraction=0.25))
        self.tick()
        self.ws.send.assert_called_once_with("ft8 txfreq 800")
        self.assertTrue(r.set_offset(step=10))
        self.update(sending=1)
        self.tick()
        self.assertFalse(r.set_offset(step=-10))
        now, *data = r.waterfall.pop()
        r.waterfall.append((now - 8, *data))
        self.assertIsNotNone(r.strip(320, 64))
        self.update(sending=0)
        self.tick()
        self.assertEqual(self.ws.send.call_count, 1)

    def auto_start(self):
        cfg = patch(
            "radio_identity.station_for",
            return_value={"callsign": "K1ABC", "grid": "FN42"},
        )
        cfg.start()
        self.addCleanup(cfg.stop)
        self.update(auto=1)
        self.rx.action("auto_cq", dial=7074000)
        self.tick()
        self.ws.send.assert_called_once_with("ft8 cq")
        self.update(cq=1, tx=1, next="CQ K1ABC FN42")

    def send_slot(self):
        self.update(sending=1)
        self.rx.tone_start -= self.rx.spec.duration
        self.update(sending=0)
        self.tick()

    def test_auto_round_listens_then_calls_once_and_stop_cancels(self):
        self.auto_start()
        self.send_slot()
        self.ws.send.assert_called_once_with("ft8 cq")
        self.send_slot()
        self.ws.send.assert_called_with("ft8 stop")
        self.update(tx=0, cq=0, next="")
        self.row()
        self.tick()
        self.assertEqual(self.ws.send.call_count, 2)
        self.rx.rounds.resume = time.monotonic()
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 124")
        self.update(tx=1, next="W1AW K1ABC FN42")
        self.rx.stop_tx()
        self.tick()
        self.assertFalse(self.rx.auto_active)
        self.ws.send.assert_called_with("ft8 stop")

    def test_auto_stop_identifies_interlock_and_records_only_status(self):
        from native_remote import save_auto_stop
        from pathlib import Path

        self.auto_start()
        self.rx.host = "test.local"
        self.update(auto=0)
        with patch("native_remote.threading.Thread") as worker:
            self.tick()
            reason = self.rx.radio_state["tx_fault"]
            self.assertIn("Radio Auto is off", reason)
            (diagnostic,) = worker.call_args.kwargs["args"]
        self.tick()
        self.ws.send.assert_called_with("ft8 stop")
        with tempfile.TemporaryDirectory() as folder, patch(
            "native_remote.config_directory", return_value=Path(folder)
        ):
            save_auto_stop(diagnostic)
            file = Path(folder) / "last-auto-stop.json"
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("K1ABC", file.read_text())
            self.assertEqual(
                json.loads(file.read_text())["reason"], "Radio Auto is off"
            )

    def test_auto_distinguishes_control_dial_and_identity(self):
        self.auto_start()
        r = self.rx
        a = r.rounds
        self.assertIsNone(r.auto_stop_reason(a))
        r.may_tx = False
        self.assertIn("permission", r.auto_stop_reason(a))
        r.may_tx = True
        self.panel_update(freq=14074000)
        self.assertIn("Dial", r.auto_stop_reason(a))
        self.panel_update(freq=7074000, pwr=11)
        self.assertIn("Power", r.auto_stop_reason(a))
        self.panel_update(pwr=10)
        with patch("radio_identity.station_for", return_value={}):
            self.assertIn("identity", r.auto_stop_reason(a))

    def test_auto_stale_armed_stops_at_two_seconds(self):
        self.auto_start()
        self.rx.meter -= 2.1
        self.tick()
        self.assertFalse(self.rx.auto_active)
        self.assertIn("No meter", self.rx.radio_state["tx_fault"])
        self.tick()
        self.ws.send.assert_called_with("ft8 stop")

    def test_auto_disarmed_meter_gap_waits_for_fresh_rx(self):
        self.auto_start()
        self.send_slot()
        self.send_slot()
        self.update(cq=0, tx=0, next="")
        self.directed(2326, "<K1ABC> N1UL/2")
        self.ws.reset_mock()
        self.rx.meter -= 2.3
        self.tick()
        self.assertIn("waiting for meter", self.rx.status)
        self.ws.send.assert_not_called()
        self.rx.receive("m -80")
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 2326")

    def test_auto_disarmed_stale_timeout_never_rearms(self):
        self.auto_start()
        self.send_slot()
        self.send_slot()
        self.update(cq=0, tx=0, next="")
        self.ws.reset_mock()
        self.rx.meter -= 5.1
        self.tick()
        self.rx.receive("m -80")
        self.tick()
        self.assertFalse(self.rx.auto_active)
        self.ws.send.assert_not_called()

    def test_auto_aborts_on_control_loss(self):
        self.auto_start()
        self.rx.receive("ctl none 0")
        self.tick()
        self.assertFalse(self.rx.auto_active)
        self.ws.send.assert_called_once_with("ft8 cq")

    def test_auto_targets_and_queue(self):
        from native_auto import Rounds
        from ft8 import Message

        a = Rounds({}, "K1ABC", 7074000, {})
        rows = [
            (Message(1, 700, text, snr), 10)
            for text, snr in [
                ("W2XYZ N3ABC -05", -1),
                ("CQ N3ABC FM19", 5),
                ("CQ W1AW FN31", -5),
                ("CQ K2ABC FN20", -8),
            ]
        ]
        self.assertIs(a.choose(rows, set()), rows[2][0])
        self.assertIs(a.choose(rows, set()), rows[3][0])
        self.assertIs(a.choose(rows, set()), False)
        a.observe({"next": "K2ABC K1ABC FN42"})
        a.observe({"next": "K2ABC K1ABC R-05"})
        self.assertEqual([a.sent() for _ in range(4)], [False, False, False, True])
        m = Message(2, 900, "K1ABC W1AW -05", -4)
        a.hear(m)
        a.observe({"logged": "K2ABC", "logged_s": 0})
        self.assertIn("K2ABC", a.completed)
        self.assertIs(a.choose([(m, 15)], set()), m)

    def test_station_from_firmware(self):
        import radio_identity

        with patch.object(radio_identity, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = (
                b'const MYCALL = "k1abc".toUpperCase(), MYGRID = "fn42".toUpperCase();'
            )
            self.assertEqual(
                radio_identity.read("test.local"), dict(callsign="K1ABC", grid="FN42")
            )
            response.read.return_value = b"not a station"
            with self.assertRaises(ValueError):
                radio_identity.read("test.local")

    def test_ft4_auto_stop_during_listening_no_restart(self):
        self.rx = RemoteDigital("FT4")
        r = self.rx
        r.last_ping = time.monotonic()
        for frame in ("role operate 1 test", "ctl browser test 1", "m -85"):
            r.receive(frame)
        r.receive("state " + json.dumps(dict(self.panel, app="FT4", freq=7047500)))
        self.update(auto=1, proto=0, slot=7500)
        self.settings.return_value.update(auto_indefinite=True, auto_cq_count="1")
        with patch("radio_identity.station_for", return_value={"callsign": "K1ABC"}):
            r.action("auto_cq", dial=7047500)
            self.tick()
            self.update(cq=1, tx=1, next="CQ K1ABC FN42")
            self.send_slot()
            self.ws.send.assert_called_with("ft8 stop")
            self.update(tx=0, cq=0, next="")
            self.assertIsNotNone(r.rounds.resume)
            r.action("stop")
            self.tick()
            self.assertFalse(r.auto_active)
            self.assertEqual(self.ws.send.call_count, 2)

    def test_final_rx_caller_with_disabled_tx(self):
        self.settings.return_value.update(auto_cq_count="1")
        self.auto_start()
        self.send_slot()
        self.update(tx=0, cq=0, next="")
        self.rx.receive(
            "ft8r "
            + json.dumps(
                dict(
                    x=time.strftime("%H:%M:%S", time.gmtime()) + " K1ABC W1AW FN31",
                    t=4,
                    id=60,
                    f=710,
                    snr=-10,
                )
            )
        )
        self.update(next="W1AW K1ABC -10", qso=1)
        self.rx.rounds.resume = time.monotonic()
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 60")
        self.assertEqual(self.rx.rounds.phase, "exchange")

    def test_radio_stop_cancels_auto(self):
        self.auto_start()
        self.update(tx=0, cq=0, next="")
        self.tick()
        self.assertFalse(self.rx.auto_active)
        self.ws.send.assert_called_once_with("ft8 cq")

    def test_firmware_power_ceiling(self):
        self.rx.receive("pwrmax 40")
        self.rx.action("cq", dial=7074000)
        self.tick()
        self.ws.send.assert_not_called()
        self.assertIn("tx_fault", self.rx.radio_state)

    def directed(self, num, text):
        self.rx.receive(
            "ft8r "
            + json.dumps(
                dict(
                    x=time.strftime("%H:%M:%S", time.gmtime()) + " " + text,
                    t=4,
                    id=num,
                    f=863,
                    snr=-7,
                )
            )
        )
        return self.rx.rows[-1][0]

    def test_direct_response_immediately_after_second_cq(self):
        self.auto_start()
        self.send_slot()
        self.send_slot()
        self.update(cq=0, tx=0, next="")
        self.directed(200, "K1ABC W1AW FN31")
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 200")
        self.assertIsNone(self.rx.rounds.resume)

    def test_repeated_report_after_logged_rr73(self):
        self.auto_start()
        self.update(cq=0, tx=1, next="W1AW K1ABC RR73")
        self.update(logged="W1AW", logged_s=0)
        self.send_slot()
        self.update(tx=0, next="")
        self.assertIn("W1AW", self.rx.rounds.completed)
        self.directed(201, "K1ABC W1AW R-18")
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 201")
        self.update(tx=1, next="W1AW K1ABC RR73", logged_s=16)
        self.send_slot()
        self.update(tx=0, next="")
        self.tick()
        self.ws.send.assert_called_with("ft8 stop")
        self.assertEqual(self.rx.qso_revision, 1)
        self.assertEqual(self.rx.saved_qso["call"], "W1AW")
        self.assertEqual(self.rx.saved_qso["source"], "radio")
        self.assertEqual(self.rx.rounds.rr73_counts["W1AW"], 2)

    def test_manual_reply_takes_over_auto_in_rx_only(self):
        self.auto_start()
        msg = self.directed(220, "K1ABC W1AW R-18")
        self.update(sending=1)
        self.assertFalse(self.rx.action("reply", msg, 7074000))
        self.rx.tone_start -= 13
        self.update(sending=0)
        self.assertTrue(self.rx.action("reply", msg, 7074000))
        self.tick()
        self.assertFalse(self.rx.auto_active)
        self.ws.send.assert_called_with("ft8 reply 220")

    def test_old_log_on_connect_is_silent(self):
        self.rx.ft = {}
        self.update(logged="W1AW", logged_s=1)
        self.update(logged_s=2)
        self.assertEqual(self.rx.qso_revision, 0)
        self.update(logged="W2ABC", logged_s=0)
        self.update(logged_s=1)
        self.assertEqual(self.rx.qso_revision, 1)

    def test_read_only_radio_log(self):
        import radio_log

        with patch.object(radio_log, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            row = dict(
                file="day.adi",
                n=1,
                call="W1AW",
                qso_date="20261227",
                time_on="045445",
                freq="7.074000",
                mode="FT8",
                band="40m",
                station_callsign="K1ABC",
                gridsquare="FN31",
                rst_sent="-07",
                rst_rcvd="-18",
            )
            response.read.return_value = json.dumps(
                {
                    "qsos": [
                        row,
                        dict(row, n=2, mode="MFSK", submode="FT4", time_on="050000"),
                        {},
                    ]
                }
            )
            rows, skipped = radio_log.fetch("test.local")
            connection.return_value.request.assert_called_once_with("GET", "/api/logs")
            self.assertEqual(skipped, 1)
            self.assertEqual([r["mode"] for r in rows], ["FT4", "FT8"])
            self.assertEqual(rows[1]["dial"], 7074000)
            self.assertEqual(rows[1]["received"], "-18")
            self.assertEqual(rows[1]["own_call"], "K1ABC")

    def fallback(self):
        self.auto_start()
        self.send_slot()
        self.send_slot()
        self.update(tx=0, cq=0, next="")
        self.row()
        self.rx.rounds.resume = time.monotonic()
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 124")
        self.update(tx=1, next="W1AW K1ABC FN42", hold=1, qso=1)
        self.ws.reset_mock()

    def test_direct_caller_interrupts_unanswered_target(self):
        self.fallback()
        self.directed(434, "K1ABC WB9XYZ EN50")
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 434")
        self.update(next="WB9XYZ K1ABC -08")
        self.assertEqual(self.rx.rounds.phase, "exchange")
        self.assertEqual(self.rx.rounds.partner, "WB9XYZ")
        self.directed(438, "K1ABC WB9XYZ EN50")
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 434")

    def test_caller_does_not_interrupt_two_way_exchange(self):
        self.fallback()
        self.update(next="W1AW K1ABC R-10")
        self.directed(434, "K1ABC WB9XYZ EN50")
        self.tick()
        self.ws.send.assert_not_called()
        self.assertIn("WB9XYZ", self.rx.rounds.queue)

    def test_caller_after_first_cq(self):
        self.auto_start()
        self.send_slot()
        self.directed(434, "K1ABC WB9XYZ EN50")
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 434")

    def test_no_redirect_mid_transmission_or_after_stop(self):
        self.fallback()
        self.update(sending=1)
        self.directed(434, "K1ABC WB9XYZ EN50")
        self.tick()
        self.ws.send.assert_not_called()
        self.rx.stop_tx()
        self.tick()
        self.ws.send.assert_called_once_with("ft8 stop")

    def test_unconfirmed_redirection_stops_old_retries(self):
        self.fallback()
        self.directed(434, "K1ABC WB9XYZ EN50")
        self.tick()
        self.update(next="W1AW K1ABC FN42")
        self.rx.armed_at -= 4
        self.tick()
        self.tick()
        self.ws.send.assert_called_with("ft8 stop")
        self.assertFalse(self.rx.auto_active)

    def test_caller_before_target_offset_confirmed(self):
        self.auto_start()
        self.send_slot()
        self.send_slot()
        self.update(tx=0, cq=0, next="", hold=1)
        self.row()
        self.rx.rounds.resume = time.monotonic()
        self.tick()
        self.ws.send.assert_called_with("ft8 txfreq 700")
        self.directed(434, "K1ABC WB9XYZ EN50")
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 434")
        self.assertEqual(self.rx.rounds.partner, "WB9XYZ")

    def test_old_caller_does_not_interrupt_new_round(self):
        self.directed(434, "K1ABC WB9XYZ EN50")
        self.auto_start()
        self.tick()
        self.ws.send.assert_called_once_with("ft8 cq")

    def test_type4_portable_caller_while_disarmed(self):
        self.auto_start()
        self.send_slot()
        self.send_slot()
        self.update(cq=0, tx=0, next="")
        self.update(next="N1UL/2 K1ABC -08", qso=1)
        self.directed(2326, "<K1ABC> N1UL/2")
        self.rx.rounds.resume = time.monotonic()
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 2326")
        self.assertEqual(self.rx.rounds.partner, "N1UL/2")
        self.assertTrue(self.rx.auto_active)
        self.update(tx=1, next="N1UL/2 K1ABC -08")
        self.send_slot()
        self.assertEqual(self.rx.rounds.last_sent, "N1UL/2 K1ABC -08")

    def test_portable_preempts_unanswered_target(self):
        self.fallback()
        self.directed(434, "<K1ABC> PA/W1AW")
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 434")
        self.update(next="PA/W1AW K1ABC +02")
        self.assertIsNone(self.rx.rounds.redirect)
        self.assertEqual(self.rx.rounds.partner, "PA/W1AW")

    def test_portable_manual_reply(self):
        with patch("radio_identity.station_for", return_value={"callsign": "K1ABC"}):
            msg = self.directed(44, "<K1ABC> N1UL/2")
            self.assertIsNot(self.rx.action("reply", msg, 7074000), False)
            self.tick()
            self.ws.send.assert_called_once_with("ft8 reply 44")

    def test_ambiguous_or_unrelated_queue_stays_disarmed(self):
        self.auto_start()
        self.send_slot()
        self.send_slot()
        self.update(cq=0, tx=0, next="N1UL/2 K1ABC -08")
        for i, text in enumerate(
            (
                "<K1ABC> <...>",
                "<K1ABC> BAD/2",
                "<K2ABC> N1UL/2",
                "K1ABC N1UL/2",
                "<K1ABC> N1UL/2 73",
                "K1ABC W1AW FN31",
            ),
            100,
        ):
            self.directed(i, text)
        self.rx.rounds.resume = time.monotonic()
        self.tick()
        self.assertFalse(self.rx.auto_active)
        self.assertIn("N1UL/2", self.rx.status)
        self.ws.send.assert_called_with("ft8 stop")

    def test_cardputer_volume_key_events(self):
        import runpy
        from pathlib import Path

        app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "app/x6x00zero"))
        step = app["volume_step"]
        for key, code, expected in ((30, 113, 0), (31, 114, -1), (32, 115, 1)):
            self.assertIsNone(step(key, False))
            self.assertEqual(step(key, True), expected)
            self.assertEqual(step(code, False), expected)
        self.assertEqual(step(app["KEY_FN_S"], False), -1)
        self.assertEqual(step(app["KEY_FN_D"], False), 1)

    def test_digital_radio_volume_roundtrip(self):
        self.rx.receive("volmax 55")
        self.panel_update(vol=54)
        self.tick()
        volume = self.rx.radio_state["panel_volume"]
        for steps, expected in [([1, 1], 55), ([-1, -1], 53), ([0], 0), ([0], 53)]:
            for step in steps:
                volume.adjust(step)
            self.tick()
            self.ws.send.assert_called_with(f"set vol {expected}")
            self.panel_update(vol=expected)
        volume.adjust(1)
        self.rx.claimed = True
        self.rx.receive("ctl none - 0")
        self.tick()
        self.assertIsNone(self.rx.radio_state["panel_volume"])
        self.assertEqual(self.ws.send.call_count, 4)

    def test_radio_panel_volume_and_manual_atu(self):
        from native_remote import radio_panel

        self.panel.update(atu=1, app="", lock=0, vol=60)
        events = iter(
            [
                "role operate 1 test",
                "volmax 100",
                "state " + json.dumps(self.panel),
                "ctl browser test 1",
                "m -90",
                "m -89",
                "m -90",
                "state " + json.dumps(dict(self.panel, tx=1)),
                "state " + json.dumps(self.panel),
                "",
            ]
        )
        self.ws.recv.side_effect = lambda: next(events)
        state = {}

        def command():
            volume = state.get("panel_volume")
            if volume and "requested" not in state:
                state["requested"] = True
                volume.adjust(-1)
                return [("tuner", (7074000, time.monotonic()))]
            return []

        done = Mock()
        done.is_set.return_value = False
        with patch("native_remote.connect", return_value=self.ws), patch(
            "native_remote.token_path"
        ) as token, patch("native_remote.radio_identity.refresh"), patch(
            "native_remote.select.select", return_value=([1], [], [])
        ), patch(
            "native_remote.time.monotonic",
            side_effect=lambda: [10, 10, 10, 10, 10, 10.2, 10.8, 12, 13][
                self.ws.recv.call_count - 1
            ],
        ):
            token.return_value.read_text.return_value = "a" * 32
            radio_panel(
                "test.local",
                50002,
                done,
                Mock(),
                Mock(),
                state.__setitem__,
                lambda: None,
                command,
            )
        self.assertEqual(
            [
                c.args[0]
                for c in self.ws.send.call_args_list
                if c.args[0].startswith(("set ", "key "))
            ],
            ["set vol 59", "key ATU 1", "key ATU 0"],
        )
        self.assertEqual(state["tuner"], 1)

    def panel_update(self, **changes):
        self.panel.update(changes)
        self.rx.receive("state " + json.dumps(self.panel))

    def test_atu_on_open_both_modes_once(self):
        for mode, dial in (("FT8", 7074000), ("FT4", 7047500)):
            with self.subTest(mode=mode):
                self.ws.reset_mock()
                self.rx = r = RemoteDigital(mode)
                with patch("native_remote.threading.Thread"), patch(
                    "native_remote.radio_identity.refresh"
                ):
                    r.start(("test.local", 50001, 50002, "X6100"))
                r.last_ping = r.ready_at = time.monotonic()
                r.receive("role operate 1 x6x00zero")
                r.receive("ctl browser x6x00zero 1")
                self.panel_update(app=mode, freq=dial, atu=0, pwr=10)
                self.update(proto=r.proto, slot=r.spec.period * 1000, tx=1)
                r.receive("m -95")
                self.tick()
                self.assertTrue(r.tuning)
                self.tick()
                self.ws.send.assert_called_once_with("ft8 stop")
                self.update(tx=0)
                r.atu.after = 0
                self.tick()
                self.tick()
                self.panel_update(atu=1)
                self.tick()
                self.assertFalse(r.action("cq", dial=dial))
                self.assertFalse(r.tune(dial))
                r.receive("tx 1")
                self.tick()
                self.panel_update(tx=1)
                self.tick()
                self.panel_update(tx=0)
                self.tick()
                self.tick()
                self.assertFalse(r.tuning)
                self.assertNotIn("tx_fault", r.radio_state)
                self.assertEqual(
                    [c.args[0] for c in self.ws.send.call_args_list],
                    ["ft8 stop", "set atu 1", "key ATU 1", "key ATU 0"],
                )

    def test_atu_only_on_final_band(self):
        self.panel_update(atu=1)
        self.assertTrue(self.rx.tune(7074000))
        self.tick()
        self.assertFalse(self.rx.tuning)
        self.assertTrue(self.rx.tune(14074000))
        self.tick()
        for hz in (10136000, 14074000):
            self.panel_update(freq=hz)
            self.tick()
            self.assertFalse(self.rx.tuning)
            self.rx.band_pause = 0
            self.tick()
        self.assertTrue(self.rx.tuning)
        self.rx.atu.after = 0
        self.tick()
        self.ws.send.assert_called_with("key ATU 1")
        self.rx.atu.after = 0
        self.tick()
        self.ws.send.assert_called_with("key ATU 0")
        self.rx.atu.deadline = 0
        self.tick()
        self.tick()
        self.assertIn("tx_fault", self.rx.radio_state)
        self.assertEqual(self.ws.send.call_count, 6)

    def test_manual_atu_and_stop_before_press(self):
        self.panel_update(atu=1)
        self.assertTrue(self.rx.action("tuner", dial=7074000))
        self.rx.stop_tx()
        self.tick()
        self.ws.send.assert_not_called()
        self.assertFalse(self.rx.tuning)
        self.assertTrue(self.rx.action("tuner", dial=7074000))
        self.rx.atu.after = 0
        self.tick()
        self.rx.receive("ctl none - 0")
        self.tick()
        self.ws.send.assert_called_with("key ATU 0")
        self.assertIn("tx_fault", self.rx.radio_state)

    def test_atu_requires_idle_fresh_authorized_radio(self):
        self.panel_update(atu=1, tx=1)
        self.assertFalse(self.rx.action("tuner", dial=7074000))
        self.panel_update(tx=0)
        self.rx.receive("role operate 0 x6x00zero")
        self.assertFalse(self.rx.action("tuner", dial=7074000))
        self.rx.receive("role operate 1 x6x00zero")
        self.assertTrue(self.rx.action("tuner", dial=7074000))
        self.rx.meter = 0
        self.rx.atu.after = 0
        self.tick()
        self.ws.send.assert_not_called()
        self.assertFalse(self.rx.tuning)

    def test_atu_not_replayed_after_link_loss(self):
        self.rx.atu_startup = True
        self.rx.session = Mock(side_effect=[TimeoutError(), None])
        with patch.object(self.rx.stop, "wait", return_value=False):
            self.rx.run("test.local", 50002)
        self.assertFalse(self.rx.atu_startup)

    def test_band_step_disarm_and_confirm(self):
        self.update(tx=1)
        self.assertTrue(self.rx.tune(14074000))
        self.tick()
        self.ws.send.assert_called_once_with("ft8 stop")
        self.update(tx=0)
        self.tick()
        self.tick()
        self.assertFalse(self.rx.ready)
        self.assertEqual(
            [c.args[0] for c in self.ws.send.call_args_list],
            ["ft8 stop", "key BAND_UP 1", "key BAND_UP 0"],
        )
        for hz in (10136000, 14074000):
            self.rx.receive("state " + json.dumps(dict(self.panel, freq=hz)))
            self.tick()
            self.rx.band_pause = 0
            self.tick()
        self.assertIsNone(self.rx.target)
        self.assertTrue(self.rx.ready)
        self.assertEqual(self.ws.send.call_count, 5)
        self.assertTrue(self.rx.tune(7074000))
        self.tick()
        self.ws.send.assert_called_with("key BAND_DOWN 0")

    def test_missing_band_ack_does_not_repeat(self):
        self.assertTrue(self.rx.tune(14074000))
        self.tick()
        self.rx.waiting = ("band", 7074000, 0)
        self.tick()
        self.tick()
        self.assertEqual(self.ws.send.call_count, 2)
        self.assertIsNone(self.rx.target)
        self.assertIn("confirm band", self.rx.status)

    def test_idle_disconnect_retries_with_fresh_state(self):
        self.row()
        self.rx.tune(14074000)
        self.rx.session = Mock(side_effect=[TimeoutError(), None])
        with patch.object(self.rx.stop, "wait", return_value=False):
            self.rx.run("test.local", 50002)
        self.assertEqual(self.rx.session.call_count, 2)
        self.assertFalse(self.rx.rows)
        self.assertIsNone(self.rx.target)
        self.assertFalse(self.rx.control)

    def test_no_retry_after_armed_disconnect(self):
        self.auto_start()
        self.rx.session = Mock(side_effect=TimeoutError())
        self.rx.run("test.local", 50002)
        self.rx.session.assert_called_once()
        self.assertIn("tx_fault", self.rx.radio_state)
        self.assertFalse(self.rx.auto_active)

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
