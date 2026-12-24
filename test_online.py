"""Run with QT_QPA_PLATFORM=offscreen on a headless Linux desktop."""
from http.server import HTTPServer, BaseHTTPRequestHandler
from threading import Thread
import tempfile
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import QSettings
from gui import Window, OnlineDialog
import display
from online import extract
from playback import Player, Settings
import l060etx2 as sign


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(self.server.body)

    def log_message(self, *args):
        pass


class OnlineTest(unittest.TestCase):
    def test_daily_setup_saves_config_to_selected_playlist(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            with patch("gui.QSettings", return_value=QSettings(tmp+"/prefs.ini", QSettings.Format.IniFormat)):
                w = Window()
            w.timer.stop()

            class AcceptedDialog:
                def __init__(self, parent, config, *providers):
                    from daily_model import default_daily_config
                    self.config = config or default_daily_config()

                def exec(self):
                    return 1

                def deleteLater(self):
                    pass

            with patch("gui.DailySetupDialog", AcceptedDialog):
                w.daily_setup()

            self.assertIsNotNone(w.list.daily)
            self.assertTrue(w.dirty)
            w.dirty = False
            w.close()

    def test_daily_profile_page_is_editable_and_keeps_layout_on_refresh(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            with patch("gui.QSettings", return_value=QSettings(tmp+"/prefs.ini", QSettings.Format.IniFormat)):
                w = Window()
            w.timer.stop()
            from daily_playlist import DailySnapshot
            w.daily_snapshot = DailySnapshot(weather="24C clear")
            daily_idx = next(i for i, p in enumerate(w.lists) if p.daily is not None)
            w.select_playlist(daily_idx)
            weather_idx = next(i for i, p in enumerate(w.list.pages) if p.name == "weather")
            w.pages.setCurrentRow(weather_idx)
            text_region_idx = next(i for i, r in enumerate(w.page.regions) if r.source == "Text")
            w.select_region(text_region_idx)
            w.page.seconds = 4
            w.region.effect = "Static"
            w.region.align = "Left"
            w.region.w = 80
            w.dirty = False

            w.daily_snapshot = DailySnapshot(weather="28C humid")
            w._refresh_daily_pages()

            self.assertEqual(w.page.seconds, 4)
            self.assertEqual(w.region.effect, "Static")
            self.assertEqual(w.region.align, "Left")
            self.assertEqual(w.region.w, 80)
            self.assertEqual(w.region.text, "28C humid")
            self.assertFalse(w.dirty)
            # Preview renders the edited page directly
            expected = display.render(w.page, 0, online=w.snapshot)
            w.start = 0
            with patch("gui.monotonic", return_value=0):
                actual = w.editor_frame()
            self.assertEqual(actual.tobytes(), expected.tobytes())
            w.close()

    def test_luxlite_only_mode_uses_configured_outputs_without_playlist(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            with patch("gui.QSettings", return_value=QSettings(tmp+"/prefs.ini", QSettings.Format.IniFormat)):
                w = Window()
            w.timer.stop()

            class FakePlayer:
                def __init__(self, cfg):
                    from threading import Event
                    self.cfg = cfg
                    self.stop = Event()
                    self.state = ("Listening", None, False)
                    self.online = {}

                def start(self):
                    pass

                def is_alive(self):
                    return not self.stop.is_set()

                def join(self, timeout=None):
                    pass

            with patch("gui.Player", FakePlayer):
                w.cfg.usb = True
                w.cfg.device = "/dev/ttyUSB0"
                w.cfg.udp = False
                w.cfg.listen = False
                w.toggle_luxlite_forwarding()
                self.assertTrue(w.forward_only)
                self.assertTrue(w.player.cfg.usb)
                self.assertFalse(w.player.cfg.udp)
                self.assertTrue(w.player.cfg.listen)
                self.assertIn("/dev/ttyUSB0", w.routes.text())
                self.assertFalse(w.play_btn.isEnabled())
                w.close()

    def test_connections_dialog_selects_udp_protocol(self):
        from gui import Connections
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            with patch("gui.QSettings", return_value=QSettings(tmp+"/prefs.ini", QSettings.Format.IniFormat)):
                w = Window()
            w.timer.stop()
            dlg = Connections(w, w.cfg)
            self.assertEqual(dlg.inputs["udp_protocol"].currentText(), "L060ETX2")
            dlg.inputs["udp_protocol"].setCurrentText("LuxLite")
            dlg.accept()
            self.assertEqual(dlg.cfg.udp_protocol, "LuxLite")
            w.cfg = dlg.cfg
            w.refresh_routes()
            self.assertIn("UDP out (LuxLite)", w.routes.text())
            w.close()

    def test_fields(self):
        self.assertEqual(extract(b"[968] Express", "{value}", "text/plain"), "[968] Express")
        self.assertEqual(extract("元朗站\n".encode(), "Next {value}"), "Next 元朗站")
        self.assertEqual(extract(b'{"arrivals":[{"minutes":0}]}', "{arrivals.0.minutes} min"), "0 min")
        with self.assertRaises(ValueError):
            extract(b'{"arrivals":[]}', "{arrivals.0.minutes}")
        with self.assertRaises(ValueError):
            extract(b"<html>error</html>", "{value}", "text/html")

    def test_editor_and_refresh(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Handler) as srv:
            srv.calls = 0
            srv.body = b'{"route":968, "minutes":4}'
            Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.shutdown)
            url = f"http://127.0.0.1:{srv.server_port}/arrivals"
            with patch("gui.QSettings", return_value=QSettings(tmp+"/prefs.ini", QSettings.Format.IniFormat)):
                w = Window()
            w.timer.stop()
            w.show()
            app.processEvents()
            r, second = w.page.regions
            w.inputs["source"].setCurrentText("Online text")
            dlg = OnlineDialog(w, r)
            dlg.url.setText(url)
            dlg.pattern.setText("{route} in {minutes} min")
            dlg.test()
            self.wait(lambda: not dlg.timer.isActive())
            self.assertEqual(dlg.result.text(), "Live · 968 in 4 min")
            dlg.reject()
            r.text, r.url, r.pattern = "N/A", url, "{route}"
            second.source, second.url, second.pattern = r.source, url, "{minutes} min"
            path = Path(tmp)/"project.json.gz"
            display.save(path, w.lists)
            self.assertEqual(display.load(path), w.lists)
            w.tick()
            self.assertEqual(srv.calls, 1)
            w.approved_urls.add(url)
            w.next_poll = 0
            w.tick()
            feed = w.feeds.feeds[url]
            self.wait(lambda: feed.reply is None)
            w.next_poll = 0
            w.tick()
            self.assertEqual(srv.calls, 2)
            self.assertEqual(set(w.snapshot.values()), {"968", "4 min"})
            from playback import _build_static_batch
            player = Player(Settings())
            player.tick = player.next_frame = 0
            player.actions.put(("play", (w.list, 0)))
            player.step(0)
            before = player.last
            player.online = w.snapshot
            player.actions.put(("play", (w.list, 0)))
            player.step(player.ready)
            self.assertNotEqual(player.last, before)
            expected = display.Page(seconds=w.list.pages[0].seconds,
                regions=[display.Region("968", w=32),
                display.Region("4 min", x=34, w=110, effect="Left", align="Left")])
            expected_packet, _, _ = _build_static_batch(expected, 0, {}, 1)
            self.assertEqual(player.last, expected_packet)
            srv.body = b'{"route":900}'
            with patch("online.monotonic", return_value=feed.completed+61):
                w.feeds.update(w.page.regions)
                self.wait(lambda: feed.reply is None)
                values = w.feeds.update(w.page.regions)
                self.assertEqual(set(values.values()), {"900", "4 min"})
            with patch("online.monotonic", return_value=feed.completed+121):
                self.assertEqual(list(w.feeds.update(w.page.regions).values()), ["900"])
            w.dirty = False
            w.close()
            srv.shutdown()

    def wait(self, condition):
        end = time.monotonic()+3
        while not condition() and time.monotonic() < end:
            QTest.qWait(20)
        self.assertTrue(condition())


if __name__ == "__main__":
    unittest.main()
