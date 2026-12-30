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
        diagnostics = patch("native_remote.save_disconnect")
        self.diagnostic = diagnostics.start()
        self.addCleanup(diagnostics.stop)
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
            hold=1,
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

    def test_selected_cq_is_not_replaced_by_later_station_activity(self):
        self.row()
        msg = self.rx.rows[-1][0]
        self.directed(125, "K1ABC W1AW -06")
        self.assertTrue(self.rx.action("call_selected", msg, 7074000))
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 124")

    def test_expired_selection_does_not_disable_next_click(self):
        self.row()
        old = self.rx.rows[-1][0]
        self.rx.latest_id += 48
        self.assertFalse(self.rx.action("call_selected", old, 7074000))
        self.assertIn("expired", self.rx.status)
        self.assertFalse(self.rx.tx_block_reason)
        with patch("radio_identity.station_for", return_value={"callsign": "K1ABC"}):
            reply = self.directed(180, "K1ABC WB9XYZ R-10")
            self.assertTrue(self.rx.action("reply", reply, 7074000))
            self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 180")

    def test_rollover_after_click_rejects_without_latching_fault(self):
        self.row()
        self.assertTrue(self.rx.action("reply", self.rx.rows[-1][0], 7074000))
        self.rx.latest_id += 48
        self.tick()
        self.ws.send.assert_not_called()
        self.assertIn("expired", self.rx.selection_error)
        self.assertIsNone(self.rx.pending)
        self.assertFalse(self.rx.tx_block_reason)

    def test_unrelated_and_local_rows_cannot_start_contacts(self):
        with patch("radio_identity.station_for", return_value={"callsign": "K1ABC"}):
            unrelated = self.directed(125, "W1AW WB9XYZ -04")
            for action in ("call_selected", "reply"):
                self.assertFalse(self.rx.action(action, unrelated, 7074000))
                self.tick()
        self.ws.send.assert_not_called()

    def test_desktop_waits_for_matching_radio_destination(self):
        from desktop_ui import DesktopApp
        from desktop_session import Sessions

        self.row()
        selected = self.rx.rows[-1][0]
        ui = DesktopApp.__new__(DesktopApp)
        ui.sessions = s = Sessions({"Receiver": None}, Mock())
        s.station = s.rx = self.rx
        s.configured = True
        s.dial = 7074000
        ui.notify = Mock()
        ui.follow_decodes = Mock()
        ui.selected_decode = Mock(return_value=selected)
        ui.ft8_action("call_selected")
        self.tick()
        ui.check_reply()
        self.update(tx=1, next="CQ K1ABC FN42")
        ui.check_reply()
        ui.follow_decodes.assert_not_called()
        self.update(tx=1, next="W1AW K1ABC FN42")
        ui.check_reply()
        ui.follow_decodes.assert_called_once()
        ui.notify.assert_called_with("Radio queued W1AW K1ABC FN42")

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
        self.update(txf=800)
        self.tick()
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

    def test_idle_meter_gap_probes_before_stall(self):
        r = self.rx
        r.meter -= 0.6
        self.tick()
        self.tick()
        self.ws.send.assert_called_once_with("ping 1")
        r.receive("pong 1")
        self.assertIsNotNone(r.probe_rtt)
        self.assertGreater(time.monotonic() - r.meter, 0.5)

    def test_silent_link_probes_without_inbound_frames(self):
        r = self.rx
        now = time.monotonic()
        for elapsed in (0, 0.1, 2.1):
            r.service_gap(self.ws, now + elapsed, now - 2.1, None)
        self.assertEqual(
            [c.args[0] for c in self.ws.send.call_args_list], ["ping 1", "ping 2"]
        )
        for msg in ("pong 1", "m -92", "pong 2"):
            r.service_gap(self.ws, now + 2.2, now, msg)
            self.assertFalse(r.ready)
        r.service_gap(self.ws, now + 2.3, now, "m -91")
        self.assertTrue(r.ready)

    def test_delayed_meter_after_echo_requires_another_probe(self):
        r = self.rx
        now = time.monotonic()
        r.service_gap(self.ws, now, now - 2.1, None)
        r.service_gap(self.ws, now + 0.1, now, "pong 1")
        r.service_gap(self.ws, now + 2.1, now, "m -81")
        self.assertFalse(r.ready)
        self.ws.send.assert_called_with("ping 2")

    def test_stall_retains_socket_until_matching_pong_and_new_meter(self):
        r = self.rx
        now = time.monotonic()
        r.atu_startup = True
        self.assertTrue(r.service_gap(self.ws, now, now - 8.43, None))
        self.assertFalse(r.ready or r.atu_startup)
        self.assertFalse(r.action("cq"))
        r.service_gap(self.ws, now, now - 8.43, "m -72")
        self.ws.send.assert_called_once_with("ping 1")
        r.service_gap(self.ws, now, now, "pong 9")
        self.assertFalse(r.ready)
        r.service_gap(self.ws, now, now, "pong 1")
        self.assertFalse(r.ready)
        self.assertFalse(r.action("auto_cq"))
        r.service_gap(self.ws, now, now, "m -71")
        self.assertTrue(r.ready)
        self.assertFalse(r.tuning or r.pending or r.auto_active)
        self.ws.send.assert_called_once_with("ping 1")

    def test_auto_stall_stops_before_sync_and_never_rekeys(self):
        self.auto_start()
        self.update(sending=1)
        r = self.rx
        r.meter -= 2.01
        now = time.monotonic()
        self.ws.reset_mock()
        r.service_gap(self.ws, now, now - 2.01, None)
        self.ws.send.assert_called_once_with("ft8 stop")
        self.assertFalse(r.auto_active)
        self.assertFalse(r.action("clear_fault"))
        self.f.update(tx=0, cq=0, sending=0, next="")
        r.service_gap(self.ws, now + 6.4, now - 2.01, "ft8 " + json.dumps(self.f))
        self.assertIsNone(r.stop_due)
        r.service_gap(self.ws, now + 6.5, now + 6.4, "pong 1")
        r.service_gap(self.ws, now + 6.6, now + 6.5, "m -80")
        self.tick()
        self.assertIn("tx_fault", r.radio_state)
        self.assertFalse(r.active or r.auto_active or r.tuning)
        self.assertEqual(
            [c.args[0] for c in self.ws.send.call_args_list],
            ["ft8 stop", "ft8 stop", "ping 1"],
        )

    def test_unanswered_sync_retries_then_expires(self):
        r = self.rx
        now = time.monotonic()
        r.service_gap(self.ws, now, now - 2.5, "m -71")
        r.service_gap(self.ws, now + 3.2, now, "m -71")
        self.ws.send.assert_called_with("ping 2")
        r.service_gap(self.ws, now + 3.4, now + 3.2, "pong 1")
        self.assertFalse(r.ready)
        with self.assertRaises(TimeoutError):
            r.service_gap(self.ws, now + 13, now + 3.4, None)

    def test_partial_frame_yields_then_resumes_without_losing_framing(self):
        import socket, websocket
        from native_remote import read_remote_frame

        local, peer = socket.socketpair()
        with local, peer:
            ws = websocket.WebSocket()
            ws.sock = local
            ws.settimeout(2)
            peer.sendall(b"\x81\x05m ")
            self.assertIsNone(read_remote_frame(ws))
            self.assertEqual(ws.gettimeout(), 2)
            peer.sendall(b"-91\x81\x05m -80")
            self.assertEqual(read_remote_frame(ws), "m -91")
            self.assertEqual(read_remote_frame(ws), "m -80")
            peer.close()
            with self.assertRaises(websocket.WebSocketConnectionClosedException):
                read_remote_frame(ws)

    def test_partial_frame_does_not_mask_stop_or_extend_meter(self):
        from native_remote import read_remote_frame, WebSocketTimeoutException

        self.auto_start()
        self.ws.recv.side_effect = WebSocketTimeoutException()
        self.rx.meter -= 2.1
        self.assertIsNone(read_remote_frame(self.ws))
        self.tick()
        self.ws.send.assert_called_with("ft8 stop")
        self.assertFalse(self.rx.auto_active)

    def test_heartbeat_rate_and_stop_priority(self):
        r = self.rx
        r.last_ping = r.meter - 5.1
        self.tick()
        self.tick()
        self.ws.send.assert_called_once_with("ping")
        r.receive("pong")
        r.owned = True
        r.stop_tx()
        r.last_ping -= 6
        self.ws.reset_mock()
        self.tick()
        self.ws.send.assert_called_once_with("ft8 stop")

    def test_socket_counters_optional_and_no_peer_info(self):
        from native_remote import tcp_status

        raw = bytearray(104)
        struct.pack_into("=I", raw, 24, 2)
        struct.pack_into("=I", raw, 100, 5)
        with patch("native_remote.sys.platform", "linux"), patch(
            "native_remote.socket.TCP_INFO", 11, create=True
        ):
            self.ws.sock.getsockopt.return_value = bytes(raw)
            self.assertEqual(tcp_status(self.ws)["unacked"], 2)
            self.assertEqual(tcp_status(self.ws)["total_retrans"], 5)
            self.ws.sock.getsockopt.side_effect = OSError()
            self.assertEqual(tcp_status(self.ws), {})

    def test_meter_probe_does_not_extend_armed_timeout(self):
        self.auto_start()
        r = self.rx
        r.host = "test.local"
        self.ws.reset_mock()
        r.meter -= 0.6
        meter = r.meter
        self.tick()
        self.tick()
        self.ws.send.assert_called_once_with("ping 1")
        r.receive("pong 2")
        self.assertIsNone(r.probe_rtt)
        r.receive("pong 1")
        self.assertEqual(meter, r.meter)
        r.meter -= 1.5
        with patch("native_remote.threading.Thread") as worker:
            self.tick()
            diagnostic = worker.call_args.kwargs["args"][0]
        self.ws.send.assert_called_with("ft8 stop")
        self.assertFalse(r.auto_active)
        self.assertTrue(diagnostic["probe_sent"])
        self.assertIsNotNone(diagnostic["probe_rtt_s"])
        self.assertLess(diagnostic["frame_age_s"], 0.5)

    def test_fresh_meter_resets_probe_and_late_pong_is_ignored(self):
        self.auto_start()
        r = self.rx
        r.meter -= 0.6
        self.tick()
        r.receive("m -90")
        r.receive("pong 1")
        self.assertIsNone(r.probe_at)
        self.assertIsNone(r.probe_rtt)
        r.meter -= 0.6
        self.tick()
        self.ws.send.assert_called_with("ping 2")
        self.assertTrue(r.auto_active)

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

    def logged_signoff(self, tail="73"):
        self.auto_start()
        self.update(cq=0, tx=1, next="W1AW K1ABC " + tail)
        self.update(logged="W1AW", logged_s=0)
        self.send_slot()
        self.update(tx=0, next="W1AW K1ABC 73")
        self.ws.reset_mock()

    def test_late_logged_73_waits_then_resumes_once(self):
        self.logged_signoff()
        self.tick()
        self.ws.send.assert_not_called()
        self.rx.rounds.resume = time.monotonic()
        self.tick()
        self.tick()
        self.ws.send.assert_called_once_with("ft8 cq")
        self.assertEqual(self.rx.qso_revision, 1)

    def test_logged_73_does_not_mask_new_caller(self):
        self.logged_signoff()
        self.directed(203, "K1ABC W2ABC FN31")
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 203")

    def test_logged_73_does_not_mask_repeated_report(self):
        self.logged_signoff("RR73")
        self.directed(204, "K1ABC W1AW R-18")
        self.tick()
        self.ws.send.assert_called_once_with("ft8 reply 204")

    def test_signoff_requires_same_logged_pair_and_completed_tx(self):
        self.logged_signoff()
        a = self.rx.rounds
        for text in ("W2ABC K1ABC 73", "W1AW K2ABC 73", "W1AW K1ABC -08"):
            self.assertFalse(a.finished_signoff(text))
        a.last_sent = "W1AW K1ABC -08"
        self.assertFalse(a.finished_signoff("W1AW K1ABC 73"))
        a.last_sent = "W1AW K1ABC 73"
        a.completed.clear()
        a.resume = time.monotonic()
        self.tick()
        self.ws.send.assert_not_called()
        self.assertIn("Check radio reply", self.rx.status)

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

    def test_offset_waits_for_hold_and_frequency_before_reply(self):
        self.update(hold=0)
        self.rx.receive(struct.pack("<4H", 65533, 32, 100, 2900) + bytes(32))
        self.assertTrue(self.rx.set_offset(fraction=0.25))
        self.tick()
        self.tick()
        self.ws.send.assert_called_once_with("ft8 hold")
        self.assertFalse(self.rx.action("cq", dial=7074000))
        self.update(hold=1)
        self.tick()
        self.tick()
        self.assertEqual(self.ws.send.call_count, 2)
        self.ws.send.assert_called_with("ft8 txfreq 800")
        self.assertFalse(self.rx.action("cq", dial=7074000))
        self.update(txf=800)
        self.tick()
        self.row()
        self.rx.action("call_selected", self.rx.rows[-1][0], 7074000)
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 124")
        self.assertEqual(self.ws.send.call_count, 3)

    def test_hold_timeout_never_toggles_twice(self):
        self.update(hold=0)
        self.rx.receive(struct.pack("<4H", 65533, 32, 100, 2900) + bytes(32))
        self.assertTrue(self.rx.set_offset(step=10))
        self.tick()
        self.rx.offset_deadline -= 4
        self.tick()
        self.assertIn("tx_fault", self.rx.radio_state)
        self.ws.send.assert_called_once_with("ft8 hold")

    def test_fallback_holds_offset_and_yields_to_caller(self):
        self.auto_start()
        self.send_slot()
        self.send_slot()
        self.update(tx=0, cq=0, next="", hold=1)
        self.row()
        self.rx.rounds.resume = time.monotonic()
        self.tick()
        self.ws.send.assert_called_with("ft8 reply 124")
        self.assertFalse(any(c.args[0].startswith("ft8 txfreq") for c in self.ws.send.call_args_list))
        self.update(tx=1, next="W1AW K1ABC FN42", hold=1, qso=1)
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

    def test_atu_blocks_tx_without_queuing_or_hiding_fault(self):
        r = self.rx
        r.atu_startup = True
        self.assertIn("Preparing ATU", r.tx_block_reason)
        self.assertFalse(r.action("auto_cq"))
        r.atu_startup = False
        self.panel_update(atu=1)
        self.assertTrue(r.action("tuner", dial=7074000))
        self.assertFalse(r.action("cq"))
        self.assertEqual(r.status, r.atu.status)
        r.stop_tx()
        self.tick()
        self.assertFalse(r.tx_block_reason)
        self.assertFalse(r.pending or r.rounds)
        self.ws.send.assert_not_called()
        r.fault("Power or SWR limit")
        self.assertFalse(r.action("auto_cq"))
        self.assertEqual(r.status, "Power or SWR limit")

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

    def test_armed_disconnect_only_retries_as_observer(self):
        self.auto_start()
        r = self.rx
        r.owned = True
        r.stop_due = time.monotonic()
        r.session = Mock(side_effect=[TimeoutError("private data"), None])
        with patch.object(r.stop, "wait", return_value=False):
            r.run("test.local", 50002)
        self.assertEqual(r.session.call_count, 2)
        self.assertTrue(r.monitor_only)
        self.assertIn("tx_fault", r.radio_state)
        self.assertFalse(r.auto_active or r.owned or r.stop_due or r.pending)
        data = self.diagnostic.call_args.args[0]
        self.assertNotIn("private data", json.dumps(data))
        self.assertTrue(data["locked"])
        r.stop.clear()
        r.receive("role operate 1 x6x00zero")
        self.assertFalse(r.action("clear_fault"))
        r.receive("state " + json.dumps(self.panel))
        self.update(tx=1, sending=1)
        r.receive("m -91")
        self.ws.reset_mock()
        self.tick()
        self.assertIn("Radio transmitting", r.status)
        self.assertFalse(r.action("clear_fault"))
        self.update(tx=1, sending=0, cq=0, next="")
        self.tick()
        self.assertIn("Radio armed", r.status)
        self.assertFalse(r.action("clear_fault"))
        self.update(tx=0, sending=0, cq=0, next="")
        r.meter -= 3
        self.assertFalse(r.action("clear_fault"))
        r.receive("m -91")
        self.tick()
        self.assertFalse(r.action("auto_cq"))
        self.ws.send.assert_not_called()
        r.action("clear_fault")
        self.assertFalse(r.monitor_only)
        self.assertNotIn("tx_fault", r.radio_state)
        self.tick()
        self.ws.send.assert_called_once_with("control take")

    def test_repeated_timeout_preserves_first_failure(self):
        r = self.rx
        r.session = Mock(side_effect=[ConnectionResetError(), TimeoutError(), None])
        with patch.object(r.stop, "wait", return_value=False):
            r.run("test.local", 50002)
        self.diagnostic.assert_called_once()
        self.assertEqual(
            self.diagnostic.call_args.args[0]["error"], "ConnectionResetError"
        )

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


class PanelTimingAndLog(unittest.TestCase):
    def setUp(self):
        self.fixture = RemoteTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.auto_start()
        self.rx = self.fixture.rx
        self.update = self.fixture.update

    def test_partner_and_fresh_owned_receipt_only(self):
        self.assertEqual(self.rx.current_partner, "")
        self.rx.host = "test.invalid"
        self.rx.book = Mock()
        self.update(next="W1AW K1ABC RR73", sending=1)
        self.assertEqual(self.rx.current_partner, "W1AW")
        self.rx.tone_start -= 13
        self.update(sending=0, logged="W1AW", logged_s=0)
        self.update(logged_s=1)
        self.rx.book.radio_saved.assert_called_once()
        self.assertEqual(
            self.rx.book.radio_saved.call_args.args[:6],
            ("test.invalid", "K1ABC", "W1AW", "40m", "FT8", 7074000),
        )
        self.update(tx=0, cq=0, logged="W2ABC", logged_s=0)
        self.assertEqual(self.rx.current_partner, "")
        self.rx.book.radio_saved.assert_called_once()

    def repeat(self, countdown, power=4, repeats=2):
        start = time.monotonic()
        with patch("native_remote.time.monotonic", return_value=start):
            self.update(sending=1, rep=3)
        with patch("native_remote.time.monotonic", return_value=start + 10.9):
            self.rx.receive(f"t {power} 1.2 0")
        with patch("native_remote.time.monotonic", return_value=start + 11.1):
            self.update(sending=0, rep=repeats, **{"in": countdown})
            self.fixture.tick()

    def test_11s_late_start_confirmed_by_same_slot_parity_and_rf(self):
        self.repeat(16860)
        self.assertTrue(self.rx.auto_active)
        self.assertEqual(self.rx.rounds.count, 1)

    def test_11s_early_end_is_stopped(self):
        self.repeat(18400)
        self.fixture.ws.send.assert_called_with("ft8 stop")

    def test_11s_no_rf_is_stopped(self):
        self.repeat(16860, power=0)
        self.fixture.ws.send.assert_called_with("ft8 stop")

    def test_11s_without_confirmed_repeat_is_stopped(self):
        self.repeat(16860, repeats=3)
        self.fixture.ws.send.assert_called_with("ft8 stop")
