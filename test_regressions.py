"""Regression tests for bugs found during the full codebase sweep."""
import base64
from datetime import date, datetime, timedelta, timezone
import json
import os
import unittest
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

import daily_feeds
import daily_model
import daily_playlist
import display
import editor_widgets
import gui
import l060etx2 as sign
import live7_content
import live7_editor
import lunar
import luxlite
import online
import playback
import weather_icons


def _app():
    return QApplication.instance() or QApplication([])


class CoreRegressionTests(unittest.TestCase):
    def test_lunar_dates_after_leap_month_advance_normally(self):
        # 2025 has a leap 6th month (starts 2025-07-25).
        # 2025-10-06 is Mid-Autumn Festival: 8th month day 15 (not leap).
        leap_start = lunar.solar_to_lunar(date(2025, 7, 25))
        self.assertEqual((leap_start.year, leap_start.month, leap_start.day, leap_start.is_leap),
                         (2025, 6, 1, True))
        mid_autumn = lunar.solar_to_lunar(date(2025, 10, 6))
        self.assertEqual((mid_autumn.year, mid_autumn.month, mid_autumn.day, mid_autumn.is_leap),
                         (2025, 8, 15, False))
        # Also verify 2023 (leap 2nd month): 2023-09-29 is Mid-Autumn Festival (8th month day 15).
        mid_autumn_2023 = lunar.solar_to_lunar(date(2023, 9, 29))
        self.assertEqual((mid_autumn_2023.year, mid_autumn_2023.month, mid_autumn_2023.day, mid_autumn_2023.is_leap),
                         (2023, 8, 15, False))

    def test_luxlite_decode_accepts_non_slot_2_and_merges_leading_blank_before_wait(self):
        pkt = luxlite.build_packet([sign.clear()], slot=1)
        prog = luxlite.decode(pkt)
        self.assertEqual(len(prog.commands), 1)
        self.assertEqual(prog.commands[0].kind, "C")

        # Leading blank scroll + content scroll + trailing wait -> merged scroll then wait.
        blank_img = b"\x1bG" + bytes([144]) + b"\x00" * 288
        text_img = b"\x1bG" + bytes([20]) + b"\xff" * 40
        stream = b"\x1bFS2" + blank_img + b"\x1bFS2" + text_img + b"\x1bFP05"
        cmds = luxlite.parse_commands(stream)
        self.assertEqual([c.kind for c in cmds], ["L2", "W"])
        self.assertEqual(cmds[0].image.width, 164)
        self.assertEqual(cmds[1].seconds, 5)

    def test_luxlite_program_renders_animation_for_preview(self):
        first = sign.Bitmap(144)
        first.set(0, 0)
        second = sign.Bitmap(144)
        second.set(1, 0)
        packet = luxlite.build_packet([sign.static(first), sign.wait(1), sign.static(second)], 1)
        program = luxlite.decode(packet)

        before_wait = program.render(.1)
        during_wait = program.render(.5)
        after_wait = program.render(1.3)
        self.assertTrue(before_wait.getpixel((0, 0)))
        self.assertTrue(during_wait.getpixel((0, 0)))
        self.assertFalse(during_wait.getpixel((1, 0)))
        self.assertTrue(after_wait.getpixel((1, 0)))
        self.assertFalse(after_wait.getpixel((0, 0)))

    def test_playback_release_resets_native_sent_and_resends_native_page(self):
        cfg = playback.Settings(usb=False, udp=True, udp_protocol="L060ETX2")
        player = playback.Player(cfg)
        player.tx = MagicMock()
        player.target = ("127.0.0.1", 13861)
        page = display.Page(
            name="scroll",
            seconds=20,
            regions=[display.Region(text="HELLO WORLD", x=0, y=0, w=144, h=16, effect="Left", speed=16)],
        )
        pl = display.Playlist(name="P", pages=[page])
        player.actions.put(("play", (pl, 0)))
        player.step(0.0)
        player.step(0.1)
        self.assertTrue(player.native_sent)
        sent_before = player.tx.sendto.call_count
        self.assertEqual(sent_before, 1)

        # Simulate LuxLite override arriving and expiring.
        override_pkt = sign.build_packet([sign.clear()], 1, 1)
        player.override = ((override_pkt, override_pkt), 1.0, "127.0.0.1")
        player.until = None
        player.last = None
        player.step(0.5)
        self.assertEqual(player.tx.sendto.call_count, 2)
        player.step(2.0)  # triggers release()
        player.step(2.1)  # should re-send the native Left page
        self.assertGreaterEqual(player.tx.sendto.call_count, 3)

    def test_playback_luxlite_override_populates_preview_image(self):
        bitmap = sign.Bitmap(144)
        bitmap.set(0, 0)
        packet = luxlite.build_packet([sign.scroll_up(bitmap, 2)], repeat=0)
        player = playback.Player(playback.Settings())
        player.override = ((packet, packet), None, "127.0.0.1")

        player.step(0.0)
        self.assertIsNotNone(player.state[1])
        self.assertIsNone(player.state[1].getbbox())
        player.step(.1)
        self.assertIsNotNone(player.state[1].getbbox())

    def test_playback_luxlite_truncates_oversized_native_left_scroll(self):
        cfg = playback.Settings(usb=False, udp=True, udp_protocol="LuxLite")
        player = playback.Player(cfg)
        player.tx = MagicMock()
        player.target = ("127.0.0.1", 13861)
        page = display.Page(
            name="long",
            seconds=30,
            regions=[display.Region(text="港" * 600, x=0, y=0, w=144, h=16, effect="Left", speed=16)],
        )
        pl = display.Playlist(name="P", pages=[page])
        player.actions.put(("play", (pl, 0)))
        player.step(0.0)
        player.step(0.1)
        self.assertEqual(player.error, "")
        self.assertEqual(player.tx.sendto.call_count, 1)

    def test_weather_icons_load_hko_bmp_for_tc8_and_tc9(self):
        for text, expected_key in (
            ("No. 8 Northeast Gale or Storm Signal", "tc08ne"),
            ("No. 8 Northwest Gale or Storm Signal", "tc08nw"),
            ("No. 8 Southeast Gale or Storm Signal", "tc08se"),
            ("No. 8 Southwest Gale or Storm Signal", "tc08sw"),
            ("Increasing Gale or Storm Signal No. 9", "tc09"),
        ):
            key = weather_icons.warning_icon_name(text)
            self.assertEqual(key, expected_key)
            bmp = weather_icons.load_hko_bmp(key)
            self.assertIsNotNone(bmp, f"Expected BMP for {key}")

    def test_l060etx2_unescape_and_short_bitmap_and_display_unpack(self):
        with self.assertRaises(ValueError):
            sign.unescape(b"\x01\x1b")
        bmp = sign.Bitmap(144, 8, [[True] * 144 for _ in range(8)])
        chunks = sign.encode_command(sign.static(bmp))
        self.assertTrue(chunks and len(chunks[0].data) > 0)
        with self.assertRaises(ValueError):
            display.unpack("")
        with self.assertRaises(ValueError):
            display.unpack(base64.b64encode(b"\x01\x02").decode("ascii"))


class DailyAndOnlineRegressionTests(unittest.TestCase):
    def test_aqhi_matches_english_station_in_tc_feed(self):
        rss_tc = """<?xml version="1.0" encoding="UTF-8"?>
        <rss><channel>
            <item><title>中西區 : 3 : 低</title></item>
            <item><title>葵涌 : 5 : 中</title></item>
        </channel></rss>"""
        self.assertEqual(
            daily_feeds.parse_aqhi(rss_tc, station="Kwai Chung", lang="tc"),
            "葵涌 空氣 5 中",
        )

    def test_ics_valarm_exdates_and_rrule_count_until(self):
        tz = timezone(timedelta(hours=8))
        ics = "\r\n".join([
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "SUMMARY:Real Meeting",
            "DTSTART:20261223T090000",
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "SUMMARY:Alarm Noise",
            "END:VALARM",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "SUMMARY:Excluded Series",
            "DTSTART;TZID=Asia/Hong_Kong:20261220T100000",
            "RRULE:FREQ=DAILY;COUNT=10",
            "EXDATE;TZID=Asia/Hong_Kong:20261222T100000",
            "EXDATE;TZID=Asia/Hong_Kong:20261223T100000",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "SUMMARY:Short Count Series",
            "DTSTART:20261220T100000",
            "RRULE:FREQ=DAILY;COUNT=2",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "SUMMARY:Local Until Event",
            "DTSTART:20261220T090000",
            "RRULE:FREQ=DAILY;UNTIL=20261222T180000Z",
            "END:VEVENT",
            "END:VCALENDAR",
        ])
        now = datetime(2026, 12, 23, 12, 0, tzinfo=tz)
        titles = daily_feeds.parse_ics_titles(ics, now=now)
        self.assertIn("Real Meeting", titles)
        self.assertNotIn("Alarm Noise", titles)
        self.assertNotIn("Excluded Series", titles)
        self.assertNotIn("Short Count Series", titles)
        # 2026-12-22T18:00:00Z is 2026-12-23 02:00:00+08:00, so Dec 23 is still within UNTIL!
        self.assertIn("Local Until Event", titles)

    def test_overnight_scheduled_reminder_and_weekday_spaces(self):
        rem = daily_model.parse_reminder_line("[Mon - Fri 22:00-06:00] Night shift")
        self.assertIsInstance(rem, daily_model.ScheduledReminder)
        self.assertEqual(rem.weekdays, [0, 1, 2, 3, 4])
        cfg = daily_model.default_daily_config()
        cfg.reminders = [daily_model.ScheduledReminder("Night shift", [0], 22 * 60, 6 * 60)]
        # Monday 01:00 is BEFORE Monday 22:00 -> should NOT fire
        self.assertEqual(daily_model.active_reminders(cfg, datetime(2026, 12, 21, 1, 0)), [])
        # Monday 23:00 -> should fire
        self.assertEqual(daily_model.active_reminders(cfg, datetime(2026, 12, 21, 23, 0)), ["Night shift"])
        # Tuesday 01:00 is the post-midnight half of Monday's window -> should fire
        self.assertEqual(daily_model.active_reminders(cfg, datetime(2026, 12, 22, 1, 0)), ["Night shift"])

    def test_sync_pages_icon_transitions_and_section_duration_preservation(self):
        cfg = daily_model.default_daily_config()
        cfg.enabled_sections = ["weather", "clock"]
        cfg.section_durations = {"clock": 9}
        cfg.show_weather_icons = True
        now = datetime(2026, 12, 23, 12, 0)

        # Start with text-only fallback weather page and a clock page
        fallback_snap = daily_playlist.DailySnapshot(fallbacks={"weather": "HKO unavailable"})
        pages = daily_playlist.build_pages(cfg, fallback_snap, now)
        weather_page = next(p for p in pages if p.name == "weather")
        self.assertEqual([r.source for r in weather_page.regions], ["Text"])

        # Now live weather arrives with an icon
        live_snap = daily_playlist.DailySnapshot(weather="24°C Sunny", weather_icon="50")
        synced = daily_playlist.sync_pages(pages, cfg, live_snap, now, apply_section_settings=True)
        w2 = next(p for p in synced if p.name == "weather")
        self.assertEqual([r.source for r in w2.regions], ["Bitmap", "Text"])
        self.assertGreater(w2.regions[1].w, 100)
        self.assertEqual(w2.regions[1].text, "24°C Sunny")

        # Now toggle icons OFF
        cfg.show_weather_icons = False
        synced_off = daily_playlist.sync_pages(synced, cfg, live_snap, now, apply_section_settings=True)
        w3 = next(p for p in synced_off if p.name == "weather")
        self.assertEqual([r.source for r in w3.regions], ["Text"])
        self.assertEqual(w3.regions[0].w, 144)

        # Advance clock by 1 minute with apply_section_settings=False -> custom duration 9s must stay!
        synced_next_min = daily_playlist.sync_pages(
            synced_off, cfg, live_snap, datetime(2026, 12, 23, 12, 1), apply_section_settings=False
        )
        clock_page = next(p for p in synced_next_min if p.name == "clock")
        self.assertEqual(clock_page.seconds, 9)

    def test_online_invalid_pattern_sharing_url_keeps_error(self):
        _app()
        feeds = online.Feeds()
        valid_r = display.Region(source="Online text", url="http://example.test/a", pattern="{value}")
        invalid_r = display.Region(source="Online text", url="http://example.test/a", pattern="plain_no_braces")
        with patch.object(feeds, "fetch"):
            feeds.update([valid_r, invalid_r])
            feed = feeds.feeds["http://example.test/a"]
            feed.raw = b"hello"
            feed.mime = "text/plain"
            feed.completed = 100.0
            feeds.update([valid_r, invalid_r])
        self.assertIn(("http://example.test/a", "plain_no_braces"), feeds.errors)
        self.assertNotIn(("http://example.test/a", "plain_no_braces"), feeds.good)


class Live7AndGuiRegressionTests(unittest.TestCase):
    def test_live7_extract_tokens_and_countdown_fallback_and_apply_pattern(self):
        now = datetime(2026, 12, 23, 12, 0)
        toks_aqhi = live7_content._extract_tokens("AQHI", "Kwai Chung AQHI 10+ V.High", now)
        self.assertEqual(toks_aqhi["aqhi"], "10+")
        self.assertEqual(toks_aqhi["level"], "V.High")
        toks_mod = live7_content._extract_tokens("AQHI", "Kwai Chung AQHI 5 Mod", now)
        self.assertEqual(toks_mod["level"], "Mod")

        toks_hol = live7_content._extract_tokens("Holiday", "Christmas Day TODAY", now)
        self.assertEqual((toks_hol["name"], toks_hol["days"]), ("Christmas Day", "TODAY"))
        toks_tc = live7_content._extract_tokens("Countdown", "考試 5日", now)
        self.assertEqual((toks_tc["name"], toks_tc["days"]), ("考試", "5日"))

        cfg = daily_model.default_daily_config()
        cfg.countdowns = [daily_model.CountdownItem("Exam", "2026-12-28")]
        items = live7_content.fallback_daily_items("Countdown", now, daily_config=cfg)
        self.assertEqual(items, ["Exam 5d"])

        # Merged countdowns saved in older project files are auto-split on load
        from dataclasses import asdict
        raw_cfg = asdict(cfg)
        raw_cfg["countdowns"] = [
            {"label": "RG34 D1 2026-12-26 RG34 D2", "target_date": "2026-12-25", "repeat_yearly": False}
        ]
        loaded_cfg = daily_model.config_from_dict(raw_cfg)
        self.assertEqual(
            [(c.target_date, c.label) for c in loaded_cfg.countdowns],
            [("2026-12-25", "RG34 D1"), ("2026-12-26", "RG34 D2")],
        )

        # _apply_pattern must not double-substitute literal {index} inside value
        out = live7_content._apply_pattern("{text} ({index}/{count})", "Use {index}", {"index": 2, "count": 5})
        self.assertEqual(out, "Use {index} (2/5)")

    def test_live7_editor_ticker_updates_spinbox_limits(self):
        _app()
        main = gui.Window()
        editor = live7_editor.Live7Editor(main)
        try:
            # Start with 32px page where region already fits in 16px
            p = editor.page
            p.ticker = "Off"
            p.regions[0].y = 0
            p.regions[0].h = 16
            editor.select_page(0)
            self.assertEqual(editor.inputs["y"].maximum(), 16)
            self.assertEqual(editor.inputs["h"].maximum(), 32)
            # Toggle ticker ON -> page height becomes 16, spinbox limits must update immediately
            editor.ticker.setCurrentText("Text")
            self.assertEqual(editor.inputs["y"].maximum(), 0)
            self.assertEqual(editor.inputs["h"].maximum(), 16)
            # Toggle ticker OFF -> spinbox limits must expand back to 32
            editor.ticker.setCurrentText("Off")
            self.assertEqual(editor.inputs["y"].maximum(), 16)
            self.assertEqual(editor.inputs["h"].maximum(), 32)
        finally:
            editor.dirty = False
            editor.close()
            main.dirty = False
            main.close()

    def test_gui_daily_refresh_handles_region_count_change_and_has_daily_data(self):
        _app()
        w = gui.Window()
        try:
            cfg = daily_model.default_daily_config()
            cfg.enabled_sections = ["clock"]
            self.assertTrue(gui.Window._has_daily_data(daily_playlist.DailySnapshot(forecast="20-26C")))
            self.assertTrue(gui.Window._has_daily_data(daily_playlist.DailySnapshot(), cfg))

            # Preview coords at width=32 must not raise ZeroDivisionError
            preview = editor_widgets.Preview()
            preview.resize(32, 132)
            ev = MagicMock()
            ev.position.return_value = QPointF(16.0, 16.0)
            self.assertEqual(preview.coords(ev), (0.0, 0.0))
        finally:
            w.dirty = False
            w.close()


if __name__ == "__main__":
    unittest.main()
