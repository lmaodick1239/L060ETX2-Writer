"""Exercise the wire formats, compositor and takeover on local transports."""
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime
import gzip
import json
import os
from pathlib import Path
import select
import socket
import tempfile
import unittest

from PIL import Image
import display as d
import l060etx2 as sign
import luxlite
from playback import Player, Settings
from daily_model import default_daily_config

# FlippyAndroid framing for a single two-dot column followed by a 45s wait.
TIMED = bytes.fromhex("0200ff020045024503 0200ff13004d02 0d000000 1b4641 1b47018001"
                      " 1b46503435 9d03 0200ff0400500201005703")
LOOP = TIMED[:-4] + bytes.fromhex("00005603")
STATIC = bytes.fromhex("0200ff020045024503 0200ff0e004d02 08000000 1b4641 1b47018001"
                       " 8903 0200ff0400500201005703")


class WriterTests(unittest.TestCase):
    def test_flippyandroid_l060etx2_static_border_golden(self):
        # The known good address-1 packet documented in L060ETX2.md and
        # produced by FlippyAndroid's HanoverHelper ETX2 path.
        image = sign.test_pattern("border")
        expected = (
            b"\x02E0\x00\x04\x09\xe4\xd0\x01"
            b"\x16\x00\x00\x00\x92\x19\x05\x00\x90"
            b"\xff\xff" + b"\x01\x80" * 142 + b"\xff\xff"
            b"\x17\x1b\x82\x1b\x82\x07\x03" + b"8E"
        )
        self.assertEqual(sign.build_packet([sign.static(image)], 1), expected)

    def test_daily_project_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daily.json.gz"
            config = default_daily_config()
            config.calendar_url = "https://calendar.example/private.ics"
            config.calendar_imported_ics = "BEGIN:VCALENDAR\nEND:VCALENDAR"
            config.content_order = ["clock", "calendar"]
            project = [d.Playlist("Daily", [d.Page("Test", 5)], config)]
            d.save(path, project)
            self.assertEqual(d.load(path), project)
            with gzip.open(path, "rt", encoding="utf-8") as stream:
                self.assertEqual(json.load(stream)["version"], 2)

    def test_load_version_one_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            old_playlist = asdict(d.Playlist("Old", [d.Page("Static", 5)]))
            old_playlist.pop("daily", None)
            path.write_text(json.dumps({"version": 1, "playlists": [old_playlist]}),
                            encoding="utf-8")
            loaded = d.load(path)
            self.assertEqual(loaded[0].name, "Old")
            self.assertEqual(loaded[0].daily, None)

    def test_player_refresh_preserves_current_page(self):
        player = Player(Settings())
        first = d.Page("first", 10, [d.Region("one")])
        second = d.Page("second", 10, [d.Region("two")])
        player.tick = player.next_frame = 0
        player.actions.put(("play", (d.Playlist("Daily", [first, second]), 1)))
        player.step(0)
        player.tick = .1
        player.elapsed = 2.5
        refreshed = [d.Page("new", 10), d.Page("second", 12, [d.Region("updated")])]

        player.actions.put(("refresh", refreshed))
        player.step(.1)

        self.assertEqual(player.index, 1)
        self.assertEqual(player.playlist.pages[1], refreshed[1])
        self.assertEqual(player.elapsed, 2.5)

    def test_player_refresh_resets_when_current_page_disappears(self):
        player = Player(Settings())
        player.tick = player.next_frame = 0
        player.actions.put(("play", (d.Playlist("Daily", [d.Page("old", 10)]), 0)))
        player.step(0)
        player.tick = .1
        player.elapsed = 2.5
        refreshed = [d.Page("new", 10), d.Page("next", 12)]

        player.actions.put(("refresh", refreshed))
        player.step(.1)

        self.assertEqual(player.index, 0)
        self.assertEqual(player.elapsed, 0)
        self.assertEqual(player.playlist.pages, refreshed)

    def test_greeting_fits_without_overlap_or_compression(self):
        from daily_playlist import _greeting_time_page
        config = default_daily_config()
        config.greeting_time_format = "%D %H:%M:%S"
        narrow = datetime(2011, 11, 11, 11, 11, 11)
        wide = datetime(2026, 8, 22, 20, 58, 58)
        page = _greeting_time_page("greeting:evening", "晚安!", narrow, config=config)
        text, clock = page.regions
        self.assertEqual((text.w, clock.x, clock.w), (33, 35, 109))
        for now in (narrow, wide):
            image = d.render(page, 0, now)
            expected = d._clock_tile(clock, now, compact=True)
            self.assertEqual(expected.width, 109)
            self.assertEqual(image.crop((35, 0, 144, 16)), expected)
            self.assertEqual(image.crop((0, 0, 33, 16)),
                             d._trim_right(d.lettering("晚安!", 16)))
            self.assertIsNone(image.crop((33, 0, 35, 16)).getbbox())
        # Old/overlapping saves are normalized cleanly without clipping or squashing.
        text.w, clock.x, clock.w = 33, 32, 112
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            d.save(path, [d.Playlist(pages=[page])])
            restored = d.load(path)[0].pages[0]
        self.assertEqual([(r.x, r.w) for r in restored.regions], [(0, 33), (35, 109)])
        self.assertEqual(d.render(restored, 0, wide), image)

    def test_custom_clock_format(self):
        page = d.Page(regions=[d.Region(source="Clock", clock="%Y/%m/%d %H:%M")])
        image = d.render(page, 0)
        self.assertIsNotNone(image.getbbox())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom.json"
            project = [d.Playlist(pages=[page])]
            d.save(path, project)
            self.assertEqual(d.load(path), project)
        # Chinese weekday tokens %cw (short) and %cW (full), plus literal %%cw.
        wed = datetime(2026, 12, 23, 0, 15, 0)
        self.assertEqual(d.daily_model.format_clock_text(wed, "%cw %H:%M"), "週三 00:15")
        self.assertEqual(d.daily_model.format_clock_text(wed, "%cW %H:%M"), "星期三 00:15")
        self.assertEqual(d.daily_model.format_clock_text(wed, "%%cw"), "%cw")
        self.assertTrue(d._valid_clock_format("%cw %H:%M"))
        self.assertTrue(d._valid_clock_format("%cW %H:%M"))
        # Day-offset prefix (%+Nd / %-Nd).
        self.assertEqual(d.daily_model.format_clock_text(wed, "%+1d %m/%d/%y %cw"), "12/24/26 週四")
        self.assertEqual(d.daily_model.format_clock_text(wed, "%-1d %m/%d/%y %cw"), "12/22/26 週二")
        self.assertTrue(d._valid_clock_format("%+1d %D"))

    def test_native_fade_repeats_only_at_page_entry(self):
        from unittest.mock import Mock
        player = Player(Settings())
        player.tx, player.target = Mock(), ("127.0.0.1", 13861)
        player.tick = player.next_frame = 0
        page = d.Page(seconds=3, regions=[d.Region("Welcome", effect="Fade")])
        player.actions.put(("play", (d.Playlist(pages=[page]), 0)))
        player.step(0)
        expected = sign.build_packet([sign.fade(sign.Bitmap.from_image(
            d.render(d.Page(regions=[d.Region("Welcome")]), 0)))], 1)
        player.tx.sendto.assert_called_once_with(expected, player.target)
        first = player.state[1].tobytes()
        player.step(.48)
        self.assertNotEqual(first, player.state[1].tobytes())
        player.step(1.5)
        player.step(2.99)
        self.assertEqual(player.tx.sendto.call_count, 1)
        player.step(3.02)
        self.assertEqual(player.tx.sendto.call_count, 2)
        player.tx.sendto.assert_called_with(expected, player.target)

    def test_scroll_up_stops_at_top_and_uses_native_command(self):
        from unittest.mock import Mock
        page = d.Page(seconds=4, regions=[d.Region("早晨", effect="Up", speed=16)])
        self.assertEqual(d.native_effect(page), "U2")
        duration = d.native_up_seconds(page)
        start = d.render(page, 0).tobytes()
        at_top = d.render(page, duration).tobytes()
        later = d.render(page, duration + 2.0).tobytes()
        self.assertNotEqual(start, at_top)
        self.assertEqual(at_top, later)

        player = Player(Settings())
        player.tx, player.target = Mock(), ("127.0.0.1", 13861)
        player.tick = player.next_frame = 0
        player.actions.put(("play", (d.Playlist(pages=[page]), 0)))
        player.step(0)
        expected = sign.image_packet(sign.Bitmap.from_image(d.render(page, duration)), 1, "U2")
        player.tx.sendto.assert_called_once_with(expected, player.target)
        player.step(1.5)
        player.step(3.5)
        self.assertEqual(player.tx.sendto.call_count, 1)

    def test_full_width_scroll_left_uses_native_command_with_scroll_out(self):
        from unittest.mock import Mock
        page = d.Page(seconds=5, regions=[d.Region("Headline news item", effect="Left", speed=16)])
        self.assertEqual(d.native_effect(page), "L2")
        player = Player(Settings())
        player.tx, player.target = Mock(), ("127.0.0.1", 13861)
        player.tick = player.next_frame = 0
        player.actions.put(("play", (d.Playlist(pages=[page]), 0)))
        player.step(0)
        expected = sign.image_packet(d.native_left_bitmap(page), 1, "L2")
        player.tx.sendto.assert_called_once_with(expected, player.target)
        player.step(1.0)
        player.step(2.0)
        self.assertEqual(player.tx.sendto.call_count, 1)

    def test_native_animation_speeds_match_flippyandroid(self):
        self.assertEqual(sign.FRAMES_PER_SECOND, 56)
        self.assertAlmostEqual(d.FADE_SECONDS, 48 / 56)
        for speed, tier, up_frames, left_px_s in (
            (8, 1, 128, 28.0),
            (16, 2, 64, 56.0),
            (32, 3, 32, 133.0),
        ):
            up_page = d.Page(seconds=4, regions=[d.Region("早晨", effect="Up", speed=speed)])
            self.assertEqual(d.native_effect(up_page), f"U{tier}")
            self.assertAlmostEqual(d.native_up_seconds(up_page), up_frames / 56)
            left_page = d.Page(seconds=5, regions=[d.Region("Headline news item", effect="Left", speed=speed)])
            self.assertEqual(d.native_effect(left_page), f"L{tier}")
            self.assertAlmostEqual(d.native_left_speed(left_page), left_px_s)
        # Full-width L2 preview matches native sign: starts blank (off right edge),
        # scrolls in from right at 56 px/s, and scrolls off left to blank without wrapping.
        page = d.Page(seconds=10, regions=[d.Region("ABCDEFGHIJKLMNOPQRSTUVWXYZ", effect="Left", speed=16)])
        tile_w = d.source(page.regions[0], 0, None).width
        self.assertIsNone(d.render(page, 0).getbbox())
        self.assertIsNotNone(d.render(page, 0.5).getbbox())
        # After (tile_w + 144) / 56 seconds, text has scrolled completely off left and stays blank.
        end_t = (tile_w + 144) / 56.0
        self.assertIsNone(d.render(page, end_t + 0.1).getbbox())
        self.assertIsNone(d.render(page, end_t + 1.0).getbbox())

    def test_playback_waits_for_native_scroll_wire_and_play_time_before_advancing(self):
        from unittest.mock import Mock
        long_text = "Headline " * 40
        news_page = d.Page("headline:1", seconds=10, regions=[d.Region(long_text, effect="Left", speed=16)])
        next_page = d.Page("clock", seconds=5, regions=[d.Region("12:00")])
        player = Player(Settings(baud=4800))
        player.tx, player.target = Mock(), ("127.0.0.1", 13861)
        player.tick = player.next_frame = 0
        player.actions.put(("play", (d.Playlist("Daily", [news_page, next_page]), 0)))
        player.step(0)
        self.assertEqual(player.index, 0)
        self.assertGreater(player.native_until, news_page.seconds)
        # Past page.seconds but still before wire_time + native_seconds: must not cut off news.
        player.step(news_page.seconds + 1.0)
        self.assertEqual(player.index, 0)
        self.assertEqual(player.tx.sendto.call_count, 1)
        # Once native_until is reached, advance to next page.
        player.step(player.native_until + 0.05)
        self.assertEqual(player.index, 1)
        self.assertEqual(player.tx.sendto.call_count, 2)

    def test_partial_fade_batches_composite_static_frames(self):
        from playback import _build_static_batch
        page = d.Page(seconds=2, regions=[d.Region("968", w=32),
                                          d.Region("Welcome", x=32, w=112, effect="Fade")])
        player = Player(Settings())
        player.tick = player.next_frame = 0
        player.actions.put(("play", (d.Playlist(pages=[page]), 0)))
        expected, _, _ = _build_static_batch(page, 0, {}, 1)
        previews = set()
        for t in (0, .5, 1.0):
            player.step(t)
            previews.add(player.state[1].tobytes())
            self.assertEqual(player.last, expected)
        self.assertEqual(player.count, 1)
        self.assertEqual(len(previews), 3)

    def test_clock_page_updates_on_sign_when_time_changes(self):
        from datetime import datetime
        from unittest.mock import patch
        page = d.Page(seconds=10, regions=[d.Region(source="Clock", clock="%H:%M:%S")])
        player = Player(Settings())
        player.tick = player.next_frame = 0
        player.actions.put(("play", (d.Playlist(pages=[page]), 0)))
        t0 = datetime(2026, 12, 20, 16, 24, 0)
        t1 = datetime(2026, 12, 20, 16, 24, 1)
        with patch("display.datetime") as mock_dt:
            mock_dt.now.return_value = t0
            player.step(0)
            first = player.last
            self.assertEqual(player.count, 1)
            mock_dt.now.return_value = t1
            player.step(1.0)
            self.assertEqual(player.count, 2)
            self.assertNotEqual(player.last, first)

    def test_output_batches_static_frames_without_slowing_preview(self):
        from unittest.mock import Mock
        from playback import _build_static_batch
        for baud in (9600, 38400, 230400):
            with self.subTest(baud=baud):
                p = Player(Settings(baud=baud))
                p.tx, p.target = Mock(), ("127.0.0.1", 13861)
                p.usb = Mock()
                p.usb.write.side_effect = len
                p.tick = p.next_frame = 0
                page = d.Page(regions=[d.Region("968", w=32),
                                       d.Region("Moving destination", x=34, w=110, effect="Left", speed=50)])
                expected, _, _ = _build_static_batch(page, 0, {}, 1)
                p.actions.put(("play", (d.Playlist(pages=[page]), 0)))
                previous = None
                for i in range(50):
                    now = i * .02 + .000001 * i
                    p.step(now)
                    preview = p.state[1]
                    self.assertNotEqual(preview.tobytes(), previous)
                    previous = preview.tobytes()
                self.assertEqual(p.tx.sendto.call_count, 1)
                self.assertEqual(p.usb.write.call_count, 1)
                self.assertEqual(p.tx.sendto.call_args.args[0], expected)
                self.assertEqual(p.usb.write.call_args.args[0], expected)
                self.assertLessEqual(len(expected), sign.PROGRAM_BUFFER)

    def test_wait_and_orientation(self):
        result = luxlite.decode(TIMED)
        bmp = sign.Bitmap(144)
        bmp.set(0, 0)
        bmp.set(0, 15)
        packet, time = result.translate(4)
        expected = sign.build_packet([sign.static(bmp), sign.wait(31), sign.wait(14)], 4)
        self.assertEqual(packet, expected)
        self.assertAlmostEqual(time, 45 + 16 / sign.FRAMES_PER_SECOND)
        self.assertIsNone(luxlite.decode(LOOP).translate(1)[1])
        self.assertEqual(luxlite.decode(LOOP).translate(4, loop=False)[0], packet)
        self.assertEqual(luxlite.decode(STATIC).translate(1, 8)[1], 8)

    def test_reject_corrupt(self):
        for i in range(len(TIMED)):
            bad = bytearray(TIMED)
            bad[i] ^= 1
            with self.assertRaises(ValueError, msg=f"byte {i}"):
                luxlite.decode(bad)
        for data in [b"\x1bFS3", b"\x1bFA\x1bG\xff\x80", b"\x1bFP5"]:
            with self.assertRaises(ValueError):
                luxlite.parse_commands(data)

    def test_scroll_and_effects(self):
        block = b"\x1bG\x01\x80\x01"
        commands = luxlite.parse_commands(b"\x1bFS2"+block+block+b"\x1bFR2"+block+
                                          b"\x1bFU1"+block+b"\x1bFG"+block+b"\x1bFC")
        self.assertEqual([c.kind for c in commands], ["L2", "U1", "F", "C"])
        self.assertEqual(commands[0].image.width, 3)

    def test_adjacent_static_records_sent_in_one_packet(self):
        first = b"\x1bG\x01\x80\x01"
        second = b"\x1bG\x01\x40\x02"
        commands = luxlite.parse_commands(b"\x1bFA" + first + b"\x1bFA" + second)
        self.assertEqual([c.kind for c in commands], ["S", "S"])
        self.assertEqual([c.image.width for c in commands], [144, 144])
        self.assertTrue(commands[0].image.lit(0, 0))
        self.assertTrue(commands[0].image.lit(0, 15))
        self.assertTrue(commands[1].image.lit(0, 1))
        self.assertTrue(commands[1].image.lit(0, 14))
        packet, _ = luxlite.Program(commands, 1).translate(1)
        self.assertEqual(packet, sign.build_packet(commands, 1, 1))

    def test_wait_keeps_static_records_as_separate_commands(self):
        block = b"\x1bG\x01\x80\x01"
        commands = luxlite.parse_commands(
            b"\x1bFA" + block + b"\x1bFP01\x1bFA" + block)
        self.assertEqual([c.kind for c in commands], ["S", "W", "S"])

    def test_clipped_motion(self):
        page = d.demo()[0].pages[0]
        for effect in ("Left", "Right", "Up", "Down", "Fade", "Blink"):
            page.regions[1].effect = effect
            a, b = [d.render(page, t) for t in (0, .5)]
            self.assertNotEqual(a.tobytes(), b.tobytes(), effect)
            self.assertEqual(a.crop((0,0,34,16)).tobytes(), b.crop((0,0,34,16)).tobytes())

    def test_portable_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.gif"
            Image.new("L", (7, 16), 0).save(path, save_all=True,
                                           append_images=[Image.new("L", (7, 16), 255)])
            project = d.demo()
            region = project[0].pages[0].regions[1]
            region.frames = d.import_frames([path])
            region.source, region.effect = "Bitmap", "Frames"
            path.unlink()
            for name in ("project.json", "project.json.gz"):
                file = Path(tmp) / name
                d.save(file, project)
                loaded = d.load(file)
                self.assertEqual(project, loaded)
                page = loaded[0].pages[0]
                self.assertNotEqual(d.render(page, 0).tobytes(), d.render(page, 1/16).tobytes())

    def test_takeover(self):
        with ExitStack() as stack:
            def udp():
                s = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                s.bind(("127.0.0.1", 0))
                s.settimeout(1)
                return s

            rx, output = udp(), udp()
            rx.setblocking(False)
            player = Player(Settings(port=output.getsockname()[1]))
            player.rx, player.tx = rx, output
            player.target = output.getsockname()
            player.tick = player.next_frame = 0
            player.actions.put(("play", (d.demo()[0], 0)))
            player.step(0)
            local = output.recv(4096)
            output.sendto(b"garbage", rx.getsockname())
            player.step(.001)
            self.assertEqual(player.invalid, 1)
            output.sendto(LOOP, rx.getsockname())
            player.step(.01)
            self.assertEqual(output.recv(4096), luxlite.decode(LOOP).translate(1)[0])
            player.step(500)
            self.assertTrue(player.override)
            output.sendto(TIMED, rx.getsockname())
            player.step(501)
            self.assertEqual(output.recv(4096), luxlite.decode(TIMED).translate(1)[0])
            player.step(546)
            self.assertTrue(player.override)
            player.step(546.28)
            self.assertTrue(player.override)
            player.step(546.30)
            self.assertFalse(player.override)
            self.assertEqual(output.recv(4096), local)
            self.assertAlmostEqual(player.elapsed, .01)

    def test_luxlite_udp_only_finite_program_returns_to_blank(self):
        with ExitStack() as stack:
            def udp():
                s = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                s.bind(("127.0.0.1", 0))
                s.settimeout(1)
                return s

            rx, output = udp(), udp()
            rx.setblocking(False)
            player = Player(Settings(usb=False, udp=True, listen=True,
                                    port=output.getsockname()[1], fallback=5))
            player.rx, player.tx = rx, output
            player.target = output.getsockname()
            player.tick = player.next_frame = 0
            output.sendto(STATIC, rx.getsockname())
            player.step(0)
            expected, duration = luxlite.decode(STATIC).translate(1, 5)
            self.assertEqual(output.recv(4096), expected)
            self.assertEqual(duration, 5)
            self.assertAlmostEqual(player.until, duration)
            player.step(4.99)
            self.assertTrue(player.override)
            player.step(5.01)
            self.assertFalse(player.override)
            self.assertIsNotNone(output.recv(4096))

    @unittest.skipUnless(hasattr(os, "openpty"), "Requires POSIX virtual serial ports")
    def test_usb_and_udp_together(self):
        with ExitStack() as stack:
            master, slave = os.openpty()
            for fd in master, slave:
                stack.callback(os.close, fd)
            out = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            out.bind(("127.0.0.1", 0))
            out.settimeout(2)
            p = Player(Settings(usb=True, device=os.ttyname(slave), bind="127.0.0.1",
                                incoming=0, port=out.getsockname()[1]))
            p.actions.put(("hold", Image.new("1", (144,16), 1)))
            p.start()
            try:
                for packet in (None, LOOP, STATIC):
                    if packet:
                        out.sendto(packet, p.rx.getsockname())
                    msg = out.recv(4096)
                    if packet:
                        self.assertEqual(msg, luxlite.decode(packet).translate(1)[0])
                    self.assertTrue(select.select([master], [], [], 2)[0])
                    self.assertEqual(os.read(master, 4096), msg)
            finally:
                p.stop.set()
                p.join(2)
                self.assertEqual(p.error, "")

    def test_luxlite_encode_round_trip_and_with_repeat(self):
        bmp = sign.Bitmap(144)
        bmp.set(0, 0)
        bmp.set(0, 15)
        bmp.set(143, 7)
        wide = sign.Bitmap(300)
        wide.set(0, 0)
        wide.set(299, 15)
        commands = [
            sign.static(bmp),
            sign.wait(45),
            sign.fade(bmp),
            sign.scroll_up(bmp, 2),
            sign.scroll_left(wide, 3),
            sign.clear(),
        ]
        packet = luxlite.build_packet(commands, repeat=0)
        decoded = luxlite.decode(packet)
        self.assertEqual(decoded.repeats, 0)
        self.assertEqual([c.kind for c in decoded.commands], ["S", "W", "W", "F", "U2", "L3", "C"])
        self.assertTrue(decoded.commands[0].image.lit(0, 0))
        self.assertTrue(decoded.commands[0].image.lit(0, 15))
        self.assertTrue(decoded.commands[0].image.lit(143, 7))
        self.assertEqual(decoded.commands[5].image.width, 300)
        self.assertTrue(decoded.commands[5].image.lit(0, 0))
        self.assertTrue(decoded.commands[5].image.lit(299, 15))
        self.assertEqual(luxlite.with_repeat(LOOP, 1), TIMED)

    def test_udp_luxlite_protocol_outputs_luxlite_and_forwards_overrides(self):
        with ExitStack() as stack:
            def udp():
                s = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                s.bind(("127.0.0.1", 0))
                s.settimeout(1)
                return s

            rx, output = udp(), udp()
            rx.setblocking(False)
            player = Player(Settings(usb=False, udp=True, udp_protocol="LuxLite",
                                     listen=True, port=output.getsockname()[1], loop=False))
            player.rx, player.tx = rx, output
            player.target = output.getsockname()
            player.tick = player.next_frame = 0

            # Local held frame encodes as valid LuxLite
            frame = Image.new("1", (144, 16), 0)
            frame.putpixel((0, 0), 1)
            frame.putpixel((0, 15), 1)
            player.actions.put(("hold", frame))
            player.step(0)
            local = output.recv(4096)
            decoded = luxlite.decode(local)
            self.assertEqual([c.kind for c in decoded.commands], ["S"])
            self.assertTrue(decoded.commands[0].image.lit(0, 0))
            self.assertTrue(decoded.commands[0].image.lit(0, 15))

            # Incoming LuxLite loop=0 with cfg.loop=False rewrites repeat to 1 and forwards LuxLite
            output.sendto(LOOP, rx.getsockname())
            player.step(.01)
            forwarded = output.recv(4096)
            self.assertEqual(forwarded, TIMED)

    @unittest.skipUnless(hasattr(os, "openpty"), "Requires POSIX virtual serial ports")
    def test_usb_l060etx2_and_udp_luxlite_together(self):
        with ExitStack() as stack:
            master, slave = os.openpty()
            for fd in master, slave:
                stack.callback(os.close, fd)
            out = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            out.bind(("127.0.0.1", 0))
            out.settimeout(2)
            p = Player(Settings(usb=True, device=os.ttyname(slave), udp=True,
                                udp_protocol="LuxLite", bind="127.0.0.1",
                                incoming=0, port=out.getsockname()[1]))
            frame = Image.new("1", (144, 16), 1)
            p.actions.put(("hold", frame))
            p.start()
            try:
                udp_msg = out.recv(4096)
                self.assertEqual(luxlite.decode(udp_msg).commands[0].kind, "S")
                self.assertTrue(select.select([master], [], [], 2)[0])
                usb_msg = os.read(master, 4096)
                self.assertEqual(usb_msg, sign.image_packet(sign.Bitmap.from_image(frame), 1))

                out.sendto(LOOP, p.rx.getsockname())
                self.assertEqual(out.recv(4096), LOOP)
                self.assertTrue(select.select([master], [], [], 2)[0])
                self.assertEqual(os.read(master, 4096), luxlite.decode(LOOP).translate(1)[0])
            finally:
                p.stop.set()
                p.join(2)
                self.assertEqual(p.error, "")

    def test_player_autoreconnect_respects_cooldown_and_resumes_output(self):
        import time
        from unittest.mock import patch

        writes = []
        attempts = []

        class FlakySerial:
            def __init__(self, fail_on_write=False):
                self.fail_on_write = fail_on_write
                self.closed = False

            def write(self, data):
                if self.fail_on_write:
                    raise OSError("USB cable unplugged")
                writes.append(data)
                return len(data)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.closed = True
                return False

        def open_serial(*args, **kwargs):
            attempts.append(time.monotonic())
            if len(attempts) == 1:
                return FlakySerial(fail_on_write=True)
            if len(attempts) == 2:
                raise OSError("Port busy")
            return FlakySerial(fail_on_write=False)

        cfg = Settings(usb=True, device="/dev/fake-tty", udp=False, listen=False,
                       autoreconnect=True, reconnect_cooldown=0.1)
        frame = Image.new("1", (144, 16), 1)
        with patch("playback.serial.Serial", side_effect=open_serial):
            p = Player(cfg)
            p.actions.put(("hold", frame))
            p.start()
            try:
                deadline = time.monotonic() + 2.0
                while not writes and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(len(writes), 1)
                self.assertEqual(len(attempts), 3)
                # Cooldown enforced between consecutive reconnect attempts
                self.assertGreaterEqual(attempts[1] - attempts[0], 0.08)
                self.assertGreaterEqual(attempts[2] - attempts[1], 0.08)
                self.assertEqual(p.error, "")
            finally:
                p.stop.set()
                p.join(2)
        self.assertEqual(p.error, "")

    def test_player_no_autoreconnect_exits_on_disconnect(self):
        from unittest.mock import patch

        cfg = Settings(usb=True, device="/dev/fake-tty", udp=False, listen=False,
                       autoreconnect=False, reconnect_cooldown=5)
        with patch("playback.serial.Serial", side_effect=OSError("Device gone")):
            p = Player(cfg)
            p.start()
            p.join(2)
        self.assertFalse(p.is_alive())
        self.assertIn("Device gone", p.error)

    def test_player_stop_cancels_reconnect_cooldown_cleanly(self):
        import time
        from unittest.mock import patch

        cfg = Settings(usb=True, device="/dev/fake-tty", udp=False, listen=False,
                       autoreconnect=True, reconnect_cooldown=60)
        with patch("playback.serial.Serial", side_effect=OSError("Disconnected")):
            p = Player(cfg)
            p.start()
            deadline = time.monotonic() + 1.0
            while "Reconnecting in" not in p.state[0] and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIn("Reconnecting in", p.state[0])
            p.stop.set()
            p.join(1.0)
        self.assertFalse(p.is_alive())
        self.assertEqual(p.error, "")

    def test_connections_dialog_autoreconnect_settings(self):
        from PySide6.QtWidgets import QApplication
        import gui

        app = QApplication.instance() or QApplication([])
        cfg = Settings(autoreconnect=True, reconnect_cooldown=12)
        dlg = gui.Connections(None, cfg)
        self.assertTrue(dlg.inputs["autoreconnect"].isChecked())
        self.assertEqual(dlg.inputs["reconnect_cooldown"].value(), 12)
        self.assertTrue(dlg.inputs["reconnect_cooldown"].isEnabled())
        dlg.inputs["autoreconnect"].setChecked(False)
        self.assertFalse(dlg.inputs["reconnect_cooldown"].isEnabled())
        dlg.inputs["autoreconnect"].setChecked(True)
        dlg.inputs["reconnect_cooldown"].setValue(25)
        dlg.accept()
        self.assertTrue(dlg.cfg.autoreconnect)
        self.assertEqual(dlg.cfg.reconnect_cooldown, 25)
        dlg.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
