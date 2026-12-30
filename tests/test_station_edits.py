import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from desktop_ui import DesktopApp
from ft8log import load_settings, save_settings, save_station_fields


class StationEdits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.radio = {"callsign": "K1ABC", "grid": "FN42"}
        for item in (
            patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name),
            patch("radio_identity.current", return_value=self.radio),
        ):
            item.start()
            self.addCleanup(item.stop)

    def test_refresh_and_save(self):
        ui = DesktopApp.__new__(DesktopApp)
        ui.sessions = Mock(armed=False)
        ui.notify = Mock()
        ui.station_display = self.radio.copy()
        ui.station_vars = {}
        for key, val in dict(self.radio, qso_beep=False).items():
            var = ui.station_vars[key] = Mock()
            var.get.return_value = val
            var.set.side_effect = lambda v, item=var: setattr(
                item.get, "return_value", v
            )
        ui.station_vars["grid"].set(" el98rb ")
        self.radio.update(callsign="K2ABC", grid="FN32")
        ui.refresh_station()
        self.assertEqual(ui.station_vars["grid"].get(), " el98rb ")
        self.assertEqual(ui.station_vars["callsign"].get(), "K2ABC")
        ui.sessions.mode = None
        ui.sessions.switching = False
        ui.root = Mock()
        ui.app = dict(
            load=Mock(),
            connection=Mock(return_value=("test.local", 50001, 50002, "X6100")),
        )
        with patch("station_grid.dialog", return_value=False):
            ui.save_station()
            self.assertEqual(load_settings()["grid"], "FN32")

        def commit(root, host, port, grid):
            self.radio.update(grid=grid)
            return True

        with patch("station_grid.dialog", side_effect=commit):
            ui.save_station()
        self.assertEqual(ui.station_vars["grid"].get(), "EL98RB")
        self.radio.update(callsign="K3ABC")
        self.assertEqual(load_settings()["callsign"], "K3ABC")
        self.assertFalse(load_settings()["qso_beep"])
        ui.station_vars["callsign"].set("k4abc")
        ui.save_station()
        self.assertEqual(load_settings()["callsign"], "K4ABC")
        self.radio["grid"] = "FN32"
        ui.station_vars["grid"].set("")
        ui.save_station()
        self.assertEqual(load_settings()["grid"], "FN32")

    def test_unrelated_save_and_reconnect(self):
        save_settings(dict(load_settings(), qrz_enabled=True))
        save_station_fields({"grid": "EL98rb", "callsign": "W1AW"})
        self.radio.clear()
        save_settings(dict(load_settings(), hide_worked=True))
        self.assertEqual(load_settings()["grid"], "EL98RB")
        self.radio.update(grid="FN31", callsign="N1ABC")
        self.assertEqual(load_settings()["grid"], "FN31")
        self.assertEqual(load_settings()["callsign"], "W1AW")
        self.assertTrue(load_settings()["qrz_enabled"])
        save_station_fields({"callsign": ""})
        self.assertEqual(load_settings()["callsign"], "N1ABC")

    def test_invalid_edit_is_atomic(self):
        for edits in ({"callsign": "W1AW", "grid": "ZZ99ZZ"}, {"callsign": "bad!"}):
            with self.assertRaises(ValueError):
                save_station_fields(edits)
            self.assertEqual(load_settings()["callsign"], "K1ABC")


class RadioGrid(unittest.TestCase):
    def test_idle_and_control_required_for_every_key(self):
        import time
        from station_grid import Editor

        ws = Mock()
        e = Editor(ws)
        e.role, e.ctl = "operate", "1"
        e.meter = time.monotonic()
        e.p = dict(tx=0, tune=0, app="")
        e.f = dict(open=0, tx=0, sending=0, cq=0)
        e.wait = Mock()
        self.assertTrue(e.idle())
        for obj in [e.p, e.f]:
            for k, old in list(obj.items()):
                obj[k] = 1
                with self.assertRaises(ValueError):
                    e.key()
                obj[k] = old
        e.ctl = "0"
        with self.assertRaises(ValueError):
            e.turn(2)
        self.assertTrue(
            all(c.args[0].startswith("ping ") for c in ws.send.call_args_list)
        )

    def test_confirmation_and_readback_required(self):
        import station_grid as sg

        radio = dict(callsign="K1ABC", grid="EM85")
        with patch.object(sg, "connect") as conn, patch.object(
            sg, "subscribe"
        ), patch.object(sg, "Editor") as editor, patch.object(
            sg.radio_identity, "read", return_value=radio
        ) as read, patch.object(
            sg.time, "sleep"
        ), patch.object(
            sg.radio_identity, "remember"
        ) as remember:
            with self.assertRaises(ValueError):
                sg.update("test", 50002, "ZZ99", Mock())
            conn.assert_not_called()
            with self.assertRaises(ValueError):
                sg.update("test", 50002, "EL98RB", Mock(return_value=False))
            editor.return_value.commit.assert_not_called()
            conn.return_value.send.assert_called_with("control release")
            with self.assertRaises(ValueError):
                sg.update("test", 50002, "EL98", Mock(return_value=True))
            remember.assert_not_called()
            read.side_effect = [radio, dict(radio, grid="EL98RB")]
            sg.update("test", 50002, "EL98RB", Mock(return_value=True))
            remember.assert_called_once_with("test", dict(radio, grid="EL98RB"))
