"""Offline wire, editor and rendering checks. Use QT_QPA_PLATFORM=offscreen."""
from datetime import datetime
from hashlib import blake2s
from pathlib import Path
from struct import pack, unpack
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

import d9
import display
import live7 as wire
import live7_content as content


class Socket:
    def __init__(self, replies=(), chunk=3):
        self.replies = iter(replies)
        self.chunk = chunk
        self.sent = []
        self.pending = b""

    def setsockopt(self, *args):
        pass

    def sendall(self, data):
        assert not self.pending
        self.sent.append(data)
        self.pending = next(self.replies)

    def recv(self, size):
        n = min(self.chunk, size)
        part, self.pending = self.pending[:n], self.pending[n:]
        return part


NONCE = b"Q7L2" + pack("<IIHH", 1, 1000, 584, 6)
KEY = bytes(range(16))
OK = pack("<II", 1, 0)


class ProtocolTests(unittest.TestCase):
    def test_planar_and_strip_order(self):
        frame = Image.new("RGB", (128, 32))
        frame.putpixel((0, 0), (255, 0, 0))
        frame.putpixel((127, 31), (0, 255, 255))
        encoded = wire.pack_image(frame)
        self.assertEqual(encoded, b"\x80" + bytes(1022) + b"\x01" + bytes(511) + b"\x01")
        strip, columns = content.ticker_data("早晨")
        self.assertEqual(columns, b"".join(strip.crop((i, 0, i+8, 16)).tobytes()
                                           for i in range(0, strip.width, 8)))

    def test_handshake_busy_and_lease(self):
        sock = Socket([NONCE, pack("<II", 2, 0), OK, OK])
        s = wire.Session(sock, KEY)
        self.assertEqual(s.refresh, 584)
        self.assertEqual(sock.sent[0], b"\xdbQ7\x02")
        s.update(bytes(1536))
        s.update(bytes(1536))
        self.assertEqual(len(sock.sent), 3)
        self.assertEqual(sock.sent[1], sock.sent[2])
        body = pack("<IBBH", 1, 1, 0, 0) + bytes(1536)
        self.assertEqual(sock.sent[1], body + blake2s(NONCE + body, key=KEY, digest_size=16).digest())
        s.used -= 2
        s.update(bytes(1536))
        self.assertEqual(unpack("<IBBH", sock.sent[-1][:8]), (2, 6, 0, 0))

    def test_errors_and_join(self):
        with self.assertRaises(ConnectionError):
            wire.Session(Socket([bytes(8)]), KEY)
        for reply in [b"", bytes(8), pack("<II", 4, 0)]:
            s = wire.Session(Socket([NONCE, reply]), KEY)
            with self.assertRaises(ConnectionError):
                s.update(bytes(1536))
            self.assertEqual(s.seq, 0)
        sock = Socket([NONCE, pack("<II", 3, 0)])
        wire.Session(sock, KEY).call(wire.JOIN)
        self.assertEqual(sock.sent[1][:8], pack("<IBBH", 1, 0, 0, 0))

    def test_ticker_start_refill_pause_and_seamless_halt(self):
        for update_top in (False, True):
            sock = Socket([NONCE] + [OK]*6 + [pack("<II", 1, 80)]*10)
            s = wire.Session(sock, KEY)
            tick = wire.Ticker(bytes(range(256))*8, 10, 3)
            a, b = bytes(1536), bytes(range(256))*6
            s.update(a)
            s.update(b, tick)
            self.assertEqual([r[4] for r in sock.sent[1:]], [1, 1, 1, 3, 3, 4])
            self.assertEqual(sock.sent[4][8:-16], bytes(256))
            self.assertEqual(sock.sent[5][8:-16], tick.columns[:1024])
            s.used -= 1
            s.update(b, tick)
            self.assertEqual(sock.sent[-1][4:6], bytes((3, 10)))
            self.assertEqual(s.end, 90)
            self.assertEqual(sock.sent[-1][8:-16], tick.columns[1024:1184])
            s.update(b, wire.Ticker(tick.columns, 0, 6))
            self.assertEqual(sock.sent[-1][4:8], bytes((4, 0, 6, 0)))
            if update_top:
                s.update(a, tick)
            n = len(sock.sent)
            s.update(b)
            top, bottom = wire.halves(b)
            expected = [(2, 0, top)] * (1 if update_top else 2) + [(2, 1, bottom), (5, 0, b"")]
            self.assertEqual([(r[4], r[5], r[8:-16]) for r in sock.sent[n:]], expected)
            self.assertEqual((s.view, s.end), ("A", 0))

    def test_d9_auto_login_and_brightness(self):
        challenge = d9.PREFIX + b"\x59\xa0\x08" + d9.rc5_enc(b"\xcaABC" + bytes(4)) + b"\0"
        for password in ("", "example-controller"):
            sock = Socket([challenge, d9.PREFIX + b"\x59\xa2", b"\x88"])
            d9.control(sock, "brightness", 12, password)
            self.assertEqual(sock.sent[0], sock.sent[2])
            self.assertEqual(sock.sent[0], d9.PREFIX + bytes.fromhex("0c 0000fb 0600fb 0c00fb 1200fb"))
            expected = (password or d9.DEFAULT_PASSWORD).encode()
            self.assertEqual(d9.rc5_dec(sock.sent[1][9:]).rstrip(b"\0"),
                             b"\xcaABC" + bytes([len(expected)]) + expected)
        sock = Socket([challenge, d9.PREFIX + b"\x59\xa3"])
        with self.assertRaisesRegex(ValueError, "login failed"):
            d9.control(sock, "query")
        self.assertEqual(len(sock.sent), 2)

    def test_stock_refresh_and_default_brightness(self):
        query = pack(">HH", 584, 231)
        for op, command, result in (("refresh", "87020200", pack(">H", 510)),
                                    ("save", "870301", b"\x88"), ("reset", "870300", b"\x88")):
            sock = Socket([query, result])
            d9.control(sock, op, 512)
            self.assertEqual(sock.sent, [d9.PREFIX + bytes.fromhex(c) for c in ("8701", command)])
        sock = Socket([b"\x88"])
        d9.control(sock, "brightness")
        self.assertEqual(sock.sent[0], d9.PREFIX + b"\x0c" + b"\xff"*12)

    def test_scan_network_verifies_board_and_prefers_arp(self):
        class DummyConn:
            def __init__(self, reply):
                self.reply = reply
                self.sent = []
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def settimeout(self, timeout):
                pass
            def sendall(self, data):
                self.sent.append(data)
            def recv(self, size):
                return self.reply

        replies = {
            "192.168.1.20": wire.VERSION_REPLY,
            "192.168.1.3": wire.VERSION_REPLY,
            "192.168.1.9": b"NOPE",
        }
        def fake_connect(addr, timeout=None):
            if addr[0] in replies and addr[1] == wire.PORT:
                return DummyConn(replies[addr[0]])
            raise OSError("refused")

        with patch("live7.socket.create_connection", side_effect=fake_connect):
            found = wire.scan_network(hosts=["192.168.1.20", "192.168.1.9", "192.168.1.5", "192.168.1.3"])
        self.assertEqual(found, ["192.168.1.3", "192.168.1.20"])

        # Instant ARP hit skips full subnet scan.
        with patch("live7._arp_candidates", return_value=["192.168.0.59"]), \
             patch("live7.local_prefixes") as prefixes, \
             patch("live7.socket.create_connection", return_value=DummyConn(wire.VERSION_REPLY)):
            self.assertEqual(wire.scan_network(), ["192.168.0.59"])
            prefixes.assert_not_called()

        # /22 networks are scanned in /24 chunks, prioritizing the hint /24 and stopping on first hit.
        from ipaddress import ip_network
        chunks = wire._scan_chunks([ip_network("192.168.0.0/22")], hint="192.168.2.10")
        self.assertEqual([str(c) for c in chunks],
                         ["192.168.2.0/24", "192.168.0.0/24", "192.168.1.0/24", "192.168.3.0/24"])


class ContentTests(unittest.TestCase):
    def test_bus_indices_follow_schedule_across_missing_etas_alerts_and_fallbacks(self):
        from daily_model import ArrivalSelection, DailyConfig, PriorityWindow
        from daily_playlist import DailySnapshot, build_pages

        now = datetime(2026, 12, 22, 8)
        first = ArrivalSelection("35A", "s1", "O:1")
        second = ArrivalSelection("31M", "s2", "O:1", walk_minutes=4)
        third = ArrivalSelection("935", "s3", "I:1")
        cfg = DailyConfig(content_order=["bus"], all_day=[third, second],
                          windows=[PriorityWindow("Morning", [1], 420, 540, [first, second])])
        snap = DailySnapshot(arrivals={("935", "s3", "I:1"): [("Jordan", 7)],
                                       ("31M", "s2", "O:1"): [("Central", 5)],
                                       ("35A", "s1", "O:1"): []})
        region = content.Region(source="Daily", daily_filter="Bus", pattern="{index}/{count} {route} {eta}",
                                effect="Left")
        pages = build_pages(cfg, snap, now)
        partial = [p for p in reversed(pages) if not p.name.startswith("bus:35A:")]
        for daily in (pages, partial, []):
            for i, expected in enumerate(("35A No ETA", "31M 5m", "935 7m"), 1):
                region.daily_index = i
                self.assertEqual(content._region_tile(region, now, 0, daily, daily_config=cfg, snapshot=snap),
                                 display.lettering(f"{i}/3 {expected}", 16))
        snap.fallbacks["bus:35A:s1:O:1"] = "35A ETA unavailable"
        self.assertEqual(content.fallback_daily_items("Bus", now, snapshot=snap, daily_config=cfg),
                         ["35A ETA unavailable", "31M CEN 5m", "935 JOR 7m"])
        region.daily_index = 1
        self.assertEqual(content._region_tile(region, now, 0, pages, daily_config=cfg, snapshot=snap),
                         display.lettering("1/3 35A ETA unavailable", 16))
        snap.arrivals[("35A", "s1", "O:1")] = [("Central", 0)]
        self.assertEqual(content._region_tile(region, now, 0, pages, daily_config=cfg, snapshot=snap),
                         display.lettering("1/3 35A 0m", 16))

    def test_scrolling_reminder_uses_whole_items_even_when_daily_pages_are_split(self):
        from daily_playlist import DailySnapshot, build_pages

        now = datetime(2026, 12, 22, 8, 0)
        text = "明早 08:30 記得帶齊文件，準時到達車站！"
        cfg = display.daily_model.DailyConfig(content_order=["reminder"], reminders=[text, "Keys"])
        daily = build_pages(cfg, DailySnapshot(), now)
        self.assertGreater(len(daily), 2)
        region = content.Region(source="Daily", daily_filter="Reminder", effect="Left",
                                pattern="{index}/{count} {text}")
        for index, elapsed, expected in ((0, 6, f"1/2 {text}"), (2, 0, "2/2 Keys")):
            region.daily_index = index
            tile = content._region_tile(region, now, elapsed, daily, daily_config=cfg)
            self.assertEqual(tile, display.lettering(expected, 16))

        region.daily_index = 0
        region.effect = "Right"
        page = content.Page(regions=[region])
        next_line = (display.lettering(f"1/2 {text}", 16).width + 10) / region.speed
        second = content.render(page, next_line, now, daily, daily_config=cfg)
        region.daily_index = 2
        self.assertEqual(second, content.render(page, 0, now, daily, daily_config=cfg))

        # Hiding a fragment must not reveal it again when the region scrolls.
        region.daily_index = 1
        region.pattern = "{text}"
        self.assertEqual(content._region_tile(region, now, 0, daily[1:], daily_config=cfg),
                         display.lettering(daily[1].regions[0].text, 16))

    def test_project_roundtrip_and_rgb_position(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.live7.json"
            image = Path(tmp) / "source.png"
            Image.new("RGB", (10, 8), (255, 10, 190)).save(image)
            pages = [content.Page(regions=[content.Region(source="Image", x=118, y=24, w=10, h=8,
                                                         image=content.import_image(image))])]
            content.save(path, pages)
            image.unlink()
            saved = content.load(path)
            self.assertEqual(pages, saved)
            frame = content.render(saved[0], 0)
            self.assertEqual(frame.getbbox(), (118, 24, 128, 32))
            self.assertEqual(frame.getpixel((127, 31)), (255, 0, 255))
            pages[0].ticker = "Text"
            with self.assertRaises(ValueError):
                content.save(path, pages)
            self.assertEqual(content.load(path), saved)

    def test_daily_content_and_ticker(self):
        p = content.Page(regions=[content.Region(source="Daily")], ticker="Headlines")
        daily = [display.Page("one", 1, [display.Region("A")]), display.Page("two", 2, [display.Region("B")])]
        a = content.render(p, 0, daily=daily)
        self.assertNotEqual(a.tobytes(), content.render(p, 1, daily=daily).tobytes())
        self.assertEqual(a.tobytes(), content.render(p, 3, daily=daily).tobytes())
        strip, cols = content.ticker(p, ["News", "Latest"])
        self.assertEqual(cols, content.ticker_data("News   ·   Latest")[1])
        content.preview_ticker(a, strip, p.color, 0)
        self.assertIsNone(a.crop((0, 16, 128, 32)).getbbox())
        content.preview_ticker(a, strip, p.color, 128)
        self.assertIsNotNone(a.crop((0, 16, 128, 32)).getbbox())

    def test_editor_free_regions_and_loop(self):
        from gui import Window
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            settings = QSettings(tmp+"/prefs.ini", QSettings.Format.IniFormat)
            with patch("gui.QSettings", return_value=settings):
                main = Window()
            main.timer.stop()
            main.open_live7()
            editor = main.live7
            editor.ticker.setCurrentText("Off")
            editor.add_region()
            editor.move_region(20, 16, 80, 16)
            editor.inputs["source"].setCurrentText("Daily")
            editor.ticker.setCurrentText("Headlines")
            self.assertEqual((editor.region.y, editor.region.h), (8, 8))
            editor.ticker.setCurrentText("Off")
            editor.fit_full_frame()
            self.assertEqual((editor.region.x, editor.region.y, editor.region.w, editor.region.h), (0, 0, 128, 32))
            editor.inputs["effect"].setCurrentText("Up")
            self.assertTrue(editor.inputs["speed"].isEnabled())
            editor.inputs["effect"].setCurrentText("Static")
            self.assertFalse(editor.inputs["speed"].isEnabled())
            editor.add_page(True)
            editor.shift(-1)
            editor.tick()
            app.processEvents()
            editor.preview_loop()
            self.assertFalse(editor.editor.isEnabled())
            self.assertIsNone(editor.preview.regions)
            editor.stop_output()
            self.assertTrue(editor.editor.isEnabled())
            editor.dirty = False
            main.close()

    def test_full_frame_scroll_directions_and_roundtrip(self):
        for effect in ("Left", "Right", "Up", "Down"):
            page = content.Page(
                "Full scroll",
                regions=[content.Region(text="HELLO WORLD", x=0, y=0, w=128, h=32, effect=effect, speed=32)],
                ticker="Off",
            )
            a = content.render(page, 0.0)
            b = content.render(page, 0.5)
            self.assertNotEqual(a.tobytes(), b.tobytes(), f"{effect} should animate over time")
            if effect == "Up":
                self.assertIsNone(a.getbbox())
                self.assertIsNotNone(b.getbbox())
            elif effect == "Down":
                self.assertIsNone(a.getbbox())
                self.assertIsNotNone(b.getbbox())
        # Old project files without effect/speed default to Static/16.
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.live7.json"
            path.write_text('{"live7":1,"pages":[{"name":"Legacy","seconds":5,"ticker":"Off",'
                            '"message":"","color":"Yellow","scans":10,"regions":[{"source":"Text",'
                            '"text":"Hi","clock":"%H:%M:%S","image":"","color":"Cyan","align":"Center",'
                            '"x":0,"y":0,"w":128,"h":32}]}]}', encoding="utf-8")
            loaded = content.load(path)
            self.assertEqual((loaded[0].regions[0].effect, loaded[0].regions[0].speed), ("Static", 16))
            self.assertEqual((loaded[0].regions[0].daily_filter, loaded[0].regions[0].pattern), ("All", "{text}"))

    def test_daily_region_filters(self):
        daily = [
            display.Page("greeting:evening", 5, [display.Region("晚安!")]),
            display.Page("clock", 5, [display.Region(source="Clock")]),
            display.Page("bus:31M:STOP:O:1:1", 5, [display.Region("31M 葵芳站 11m")]),
            display.Page("weather", 5, [display.Region("22C")]),
            display.Page("headline:1", 5, [display.Region("Top story")]),
        ]
        self.assertEqual([p.name for p in content.filter_daily(daily, "All")],
                         ["greeting:evening", "clock", "bus:31M:STOP:O:1:1", "weather"])
        self.assertEqual([p.name for p in content.filter_daily(daily, "Bus")],
                         ["bus:31M:STOP:O:1:1"])
        self.assertEqual([p.name for p in content.filter_daily(daily, "Headline")],
                         ["headline:1"])
        self.assertEqual([p.name for p in content.filter_daily(daily, "Warning")], [])
        # Single-region filtered item renders at region height and scrolls horizontally without squashing.
        page = content.Page("Split", regions=[
            content.Region(source="Daily", daily_filter="Bus", x=0, y=16, w=128, h=16, effect="Left", speed=32, color="Yellow"),
            content.Region(source="Daily", daily_filter="Weather", x=0, y=0, w=64, h=16, color="Green"),
        ], ticker="Off")
        a = content.render(page, 0.0, daily=daily)
        b = content.render(page, 0.5, daily=daily)
        self.assertNotEqual(a.crop((0, 16, 128, 32)).tobytes(), b.crop((0, 16, 128, 32)).tobytes())
        self.assertIsNotNone(a.crop((0, 0, 64, 16)).getbbox())
        # Live7-specific Format pattern and Time format override.
        self.assertEqual(content._apply_pattern("Temp {text}", "22C"), "Temp 22C")
        self.assertEqual(content._apply_pattern("[{value}]", "22C"), "[22C]")
        now = datetime(2026, 12, 23, 0, 8, 59)
        custom_clock = content.Region(source="Daily", daily_filter="Clock", clock="%H:%M", pattern="Now {text}", h=16)
        tile = content._region_tile(custom_clock, now, 0, daily)
        self.assertEqual(tile, display.lettering("Now 00:08", 16))
        # Lunar and Clock work in Live7 even when the main Daily playlist omits them.
        lunar_region = content.Region(source="Daily", daily_filter="Lunar", w=128, h=16)
        self.assertEqual(content._region_tile(lunar_region, now, 0, ()),
                         display.lettering("農曆十一月十五", 16))
        lunar_short = content.Region(source="Daily", daily_filter="Lunar", pattern="{short}", w=128, h=16)
        self.assertEqual(content._region_tile(lunar_short, now, 0, ()),
                         display.lettering("十一月十五", 16))
        from lunar import format_lunar_text
        self.assertEqual(format_lunar_text(now, include_prefix=False), "十一月十五")
        # Greeting and snapshot-backed categories also work when omitted from main playlist pages.
        from daily_playlist import DailySnapshot
        greeting_region = content.Region(source="Daily", daily_filter="Greeting", w=128, h=16)
        self.assertEqual(content._region_tile(greeting_region, now, 0, ()),
                         display.lettering("早抖", 16))
        snap = DailySnapshot(weather="18°C", forecast="16-22°C", aqhi="AQHI 3", holiday="Christmas 2d",
                             headlines=["News A"], event_titles=["Meet 10am"],
                             weather_warnings=[("Cold Warning", "cold")],
                             arrivals={("31M", "S1", "O:1"): [("葵芳站", 5)]})
        for flt, expected in (("Weather", "18°C"), ("Forecast", "16-22°C"), ("AQHI", "AQHI 3"),
                              ("Holiday", "Christmas 2d"), ("Headline", "News A"),
                              ("Calendar", "Meet 10am"), ("Warning", "Cold Warning"),
                              ("Bus", "31M 葵芳站 5m")):
            reg = content.Region(source="Daily", daily_filter=flt, w=128, h=16)
            self.assertEqual(content._region_tile(reg, now, 0, (), snapshot=snap),
                             display.lettering(expected, 16), flt)
        # Per-category Format tokens across Daily items.
        bus_reg = content.Region(source="Daily", daily_filter="Bus", pattern="{route}->{eta}", w=128, h=16)
        self.assertEqual(content._region_tile(bus_reg, now, 0, (), snapshot=snap),
                         display.lettering("31M->5m", 16))
        wx_reg = content.Region(source="Daily", daily_filter="Weather", pattern="T:{temp}", w=128, h=16)
        self.assertEqual(content._region_tile(wx_reg, now, 0, (), snapshot=snap),
                         display.lettering("T:18°C", 16))
        fc_reg = content.Region(source="Daily", daily_filter="Forecast", pattern="{min}/{max}", w=128, h=16)
        self.assertEqual(content._region_tile(fc_reg, now, 0, (), snapshot=snap),
                         display.lettering("16°C/22°C", 16))
        aq_reg = content.Region(source="Daily", daily_filter="AQHI", pattern="Q{aqhi}", w=128, h=16)
        self.assertEqual(content._region_tile(aq_reg, now, 0, (), snapshot=snap),
                         display.lettering("Q3", 16))
        hl_reg = content.Region(source="Daily", daily_filter="Holiday", pattern="{name} ({days})", w=128, h=16)
        self.assertEqual(content._region_tile(hl_reg, now, 0, (), snapshot=snap),
                         display.lettering("Christmas (2d)", 16))
        ld_reg = content.Region(source="Daily", daily_filter="Lunar", pattern="{month}-{day}", w=128, h=16)
        self.assertEqual(content._region_tile(ld_reg, now, 0, ()),
                         display.lettering("十一月-十五", 16))
        # Weather Icon/ .bmp loader maps HKO numeric codes & skips 1x1 placeholders.
        from weather_icons import load_hko_bmp
        bmp50 = load_hko_bmp(50)
        self.assertIsNotNone(bmp50)
        self.assertEqual(bmp50.size, (32, 32))
        self.assertIsNone(load_hko_bmp(80))  # 1x1 placeholder
        self.assertIsNotNone(load_hko_bmp("cold_warning"))
        icon_snap = DailySnapshot(weather_icon_code=50, weather_icon="sunny")
        icon_reg = content.Region(source="Daily", daily_filter="Weather icon", w=32, h=32)
        self.assertEqual(content._region_tile(icon_reg, now, 0, (), snapshot=icon_snap).size, (32, 32))
        # Multi-region Daily pages from DEFAULT.json (Bitmap+Text weather, Text+Clock greeting) support Format tokens.
        wx_page = [display.Page("weather", 5, [
            display.Region(source="Bitmap", x=0, y=0, w=16, h=16, frames=["EAAQAAAEACCADgAfAF8AHOAjEAQMCAIIAgf8AAAAAAAAAAA="]),
            display.Region("18°C  65%  天晴  紫外線3中  雨量2mm", x=18, y=0, w=126, h=16, align="Left"),
        ])]
        self.assertEqual(
            content._region_tile(content.Region(source="Daily", daily_filter="Weather", pattern="{temp} {cond} {humidity}", w=128, h=16), now, 0, wx_page),
            display.lettering("18°C 天晴 65%", 16),
        )
        self.assertEqual(
            content._region_tile(content.Region(source="Daily", daily_filter="Weather", pattern="{uv} {rain}", effect="Left", w=128, h=16), now, 0, wx_page),
            display.lettering("紫外線3中 雨量2mm", 16),
        )
        greet_page = [display.Page("greeting:night", 5, [
            display.Region("早抖!", x=0, y=0, w=33, h=16, align="Left"),
            display.Region(source="Clock", clock="%D %H:%M:%S", x=35, y=0, w=109, h=16, align="Right"),
        ])]
        self.assertEqual(
            content._region_tile(content.Region(source="Daily", daily_filter="Greeting", pattern="{text} ({part})", w=128, h=16), now, 0, greet_page),
            display.lettering("早抖! (night)", 16),
        )
        # Bus fallback surfaces snapshot.fallbacks when arrivals are empty.
        fb_snap = DailySnapshot(fallbacks={"bus:31M:S1:O:1": "31M unavailable"})
        self.assertEqual(
            content._region_tile(content.Region(source="Daily", daily_filter="Bus", w=128, h=16), now, 0, (), snapshot=fb_snap),
            display.lettering("31M unavailable", 16),
        )
        # Split weather / weather:2 pages are combined so {temp}/{cond} never flicker away.
        split_wx = [
            display.Page("weather", 4, [display.Region("19°C  72%")]),
            display.Page("weather:2", 2, [display.Region("大致多雲")]),
        ]
        temp_reg = content.Region(source="Daily", daily_filter="Weather", pattern="{temp}", w=128, h=16)
        cond_reg = content.Region(source="Daily", daily_filter="Weather", pattern="{cond}", w=128, h=16)
        for t in (0, 2, 4, 5):
            self.assertEqual(content._region_tile(temp_reg, now, t, split_wx), display.lettering("19°C", 16))
            self.assertEqual(content._region_tile(cond_reg, now, t, split_wx), display.lettering("大致多雲", 16))
        # Pinning Item # lets one full-frame page show 2 distinct bus routes simultaneously.
        two_buses = [
            display.Page("bus:31M:S1:O:1:1", 5, [display.Region("31M 葵芳站 11m")]),
            display.Page("bus:35A:S2:O:1:1", 5, [display.Region("35A 尖沙咀東 7m")]),
        ]
        r1 = content.Region(source="Daily", daily_filter="Bus", daily_index=1, pattern="{route} {eta}", w=128, h=16)
        r2 = content.Region(source="Daily", daily_filter="Bus", daily_index=2, pattern="{route} {eta}", w=128, h=16)
        self.assertEqual(content._region_tile(r1, now, 0, two_buses), display.lettering("31M 11m", 16))
        self.assertEqual(content._region_tile(r2, now, 0, two_buses), display.lettering("35A 7m", 16))
        self.assertEqual(content._region_tile(r1, now, 6, two_buses), display.lettering("31M 11m", 16))
        self.assertEqual(content._region_tile(r2, now, 6, two_buses), display.lettering("35A 7m", 16))
        # Item # pinning works across all other multi-entry categories too.
        multi_snap = DailySnapshot(
            headlines=["News 1", "News 2"],
            event_titles=["Event 1", "Event 2"],
            weather_warnings=[("Warn 1", "cold"), ("Warn 2", "fire")],
        )
        for flt, expected_second in (("Headline", "News 2"), ("Calendar", "Event 2"), ("Warning", "Warn 2")):
            reg = content.Region(source="Daily", daily_filter=flt, daily_index=2, w=128, h=16)
            self.assertEqual(content._region_tile(reg, now, 0, (), snapshot=multi_snap),
                             display.lettering(expected_second, 16), flt)
        rem_cfg = display.daily_model.default_daily_config()
        rem_cfg.reminders = ["Keys", "Umbrella"]
        rem_cfg.countdowns = [
            display.daily_model.CountdownItem("A", "2026-12-24", False),
            display.daily_model.CountdownItem("B", "2026-12-26", False),
        ]
        self.assertEqual(
            content._region_tile(content.Region(source="Daily", daily_filter="Reminder", daily_index=2, w=128, h=16),
                                 now, 0, (), daily_config=rem_cfg),
            display.lettering("Umbrella", 16),
        )
        self.assertEqual(
            content._region_tile(content.Region(source="Daily", daily_filter="Countdown", daily_index=2, w=128, h=16),
                                 now, 0, (), daily_config=rem_cfg),
            display.lettering("B 3d", 16),
        )
        # All also supports pinning a specific page index.
        all_pin = content.Region(source="Daily", daily_filter="All", daily_index=2, w=144, h=16)
        self.assertEqual(content._region_tile(all_pin, now, 0, two_buses),
                         display.render(two_buses[1], 0, now))


class Live7V3Tests(unittest.TestCase):
    def test_v3_session_upload_frame_release_and_busy(self):
        nonce3 = b"Q7L3" + pack("<IIHBB", 1, 2000, 584, 0, 0)
        ok3 = pack("<II", 1, 0x00010000)
        busy3 = pack("<II", 2, 0)
        prog = wire.Program(repeat=0).page_7color(bytes(1536), effect="up", speed=6, hold_ms=5000)
        # 1541 B splits into 2 WRITE chunks (1536 + 5)
        sock = Socket([nonce3, ok3, ok3, busy3, ok3, ok3, ok3, ok3])
        s = wire.SessionV3(sock, KEY)
        self.assertEqual((s.refresh, s.playing, s.active), (584, 0, 0))
        self.assertEqual(sock.sent[0], b"\xdbQ7\x03")
        s.upload(prog)
        # BEGIN (seq 1), WRITE 1536 (seq 2), WRITE 5 (seq 3, BUSY then OK), COMMIT (seq 4)
        ops = [unpack("<IBBH", r[:8]) for r in sock.sent[1:6]]
        self.assertEqual(ops, [
            (1, wire.V3_BEGIN, 0, 0),
            (2, wire.V3_WRITE, 0, 1536),
            (3, wire.V3_WRITE, 0, 5),
            (3, wire.V3_WRITE, 0, 5),
            (4, wire.V3_COMMIT, 0, 0),
        ])
        body = sock.sent[1][:-16]
        self.assertEqual(sock.sent[1][-16:], blake2s(nonce3 + body, key=KEY, digest_size=16).digest())
        s.frame(bytes(1536), effect="dissolve", speed=4)
        self.assertEqual(unpack("<IBBH", sock.sent[6][:8]), (5, wire.V3_FRAME, 5, 4))
        s.release()
        self.assertEqual(unpack("<IBBH", sock.sent[7][:8]), (6, wire.V3_RELEASE, 0, 0))

    def test_pack_mono_and_playlist_compiler(self):
        # Single-color-per-half image packs as 518 B PAGE_1B instead of 1,541 B PAGE_7C.
        img = Image.new("RGB", (128, 32))
        img.putpixel((2, 2), (0, 255, 255))    # cyan top
        img.putpixel((10, 20), (255, 255, 0))  # yellow bottom
        mono = wire.pack_mono_if_possible(img)
        self.assertIsNotNone(mono)
        self.assertEqual((mono[1], mono[2]), (6, 3))
        # Adding a second colour in the top half falls back to 7-color.
        img.putpixel((4, 2), (255, 0, 0))
        self.assertIsNone(wire.pack_mono_if_possible(img))

        # DEFAULT.live7.json: Page 1 has %H:%M:%S so auto playlist returns None,
        # while Send-once (allow_fallback_static=True) packs all 6 pages compactly under 22 KiB.
        pages = content.load(Path(__file__).resolve().parent / "DEFAULT.live7.json")
        self.assertTrue(content.has_seconds_clock(pages[0]))
        self.assertFalse(any(content.has_seconds_clock(p) for p in pages[1:]))
        now = datetime(2026, 12, 23, 12, 34, 56)
        self.assertIsNone(content.compile_playlist_v3(pages, now=now, allow_fallback_static=False))
        full = content.compile_playlist_v3(pages, now=now, allow_fallback_static=True)
        self.assertIsNotNone(full)
        self.assertEqual(full.repeat, 0)
        self.assertLess(full.byte_len, 10000)

        # Switching Page 1 to %H:%M lets Play-on-board upload the entire autonomous playlist once!
        pages[0].regions[0].clock = "%H:%M"
        auto = content.compile_playlist_v3(pages, now=now, allow_fallback_static=False)
        self.assertIsNotNone(auto)
        self.assertEqual(auto.repeat, 0)

        # Ticker and Up/Left pages compile natively to v3 bytecode.
        tpage = content.Page("Ticker", 10, [content.Region(text="12:34", h=16)], ticker="Text", message="Hello")
        tprog = content.compile_page_v3(tpage, now=now)
        self.assertIsNotNone(tprog)
        self.assertEqual(tprog.build()[0], wire.CMD_TOP_7C)

        up_page = content.Page("Up", 5, [content.Region(text="Slide", h=32, effect="Up", speed=32)], ticker="Off")
        uprog = content.compile_page_v3(up_page, now=now)
        self.assertIsNotNone(uprog)
        self.assertEqual(uprog.build()[:2], bytes((wire.CMD_PAGE_1B, 1)))

        left_page = content.Page("Marquee", 5, [content.Region(text="Long line", x=0, y=16, w=128, h=16, effect="Left", speed=40)], ticker="Off")
        lprog = content.compile_page_v3(left_page, now=now)
        self.assertIsNotNone(lprog)
        self.assertIn(wire.CMD_SCROLL, lprog.build())

    def test_output_auto_detects_v3_and_falls_back_to_v2(self):
        class FakeStream(Socket):
            def __init__(self, replies):
                super().__init__(replies, chunk=64)
                self.closed = False
            def close(self):
                self.closed = True
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.close()
                return False

        # V2 board rejects Q7L3 then accepts Q7L2 on second connection.
        s1 = FakeStream([bytes(8)])
        s2 = FakeStream([NONCE])
        conns = iter([s1, s2])
        with patch("live7.socket.create_connection", side_effect=lambda *a, **k: next(conns)):
            stream, session, ver = wire._open_session("192.168.0.59", KEY)
        self.assertEqual(ver, 2)
        self.assertTrue(s1.closed)
        self.assertIs(stream, s2)
        self.assertIsInstance(session, wire.Session)

        # V3 Output uploads only once when payload stays unchanged, and closes cleanly on stop.
        nonce3 = b"Q7L3" + pack("<IIHBB", 1, 1000, 584, 0, 0)
        ok3 = pack("<II", 1, 0x00010000)
        v3_sock = FakeStream([nonce3, ok3])
        with TemporaryDirectory() as tmp:
            kpath = Path(tmp) / "pairing.bin"
            kpath.write_bytes(KEY)
            with patch("live7.socket.create_connection", return_value=v3_sock):
                out = wire.Output("192.168.0.59", str(kpath), "play")
                out.latest_v3 = ("frame", bytes(1536), 0, 8, False)
                out.start()
                for _ in range(50):
                    if out.sends >= 1:
                        break
                    import time
                    time.sleep(0.01)
                import time
                time.sleep(0.08)  # Several loop ticks with identical frame: must NOT resend!
                out.stop.set()
                out.join(1.0)
        self.assertEqual(out.protocol, 3)
        self.assertEqual(out.sends, 1)
        self.assertEqual(len(v3_sock.sent), 2)  # HELLO + 1 FRAME, zero KEEPs!
        self.assertTrue(v3_sock.closed)

    def test_output_autoreconnect_respects_cooldown_and_resends(self):
        import time

        class FakeStream(Socket):
            def __init__(self, replies):
                super().__init__(replies, chunk=64)
                self.closed = False

            def close(self):
                self.closed = True

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()
                return False

        nonce3 = b"Q7L3" + pack("<IIHBB", 1, 1000, 584, 0, 0)
        ok3 = pack("<II", 1, 0x00010000)
        # First connection drops after handshake (EOF on first frame reply),
        # second connection attempt fails with OSError, third succeeds.
        s_drop = FakeStream([nonce3, b""])
        s_ok = FakeStream([nonce3, ok3])
        attempts = []

        def connect(*args, **kwargs):
            attempts.append(time.monotonic())
            if len(attempts) == 1:
                return s_drop
            if len(attempts) == 2:
                raise OSError("Network unreachable")
            return s_ok

        with TemporaryDirectory() as tmp:
            kpath = Path(tmp) / "pairing.bin"
            kpath.write_bytes(KEY)
            with patch("live7.socket.create_connection", side_effect=connect):
                out = wire.Output("192.168.0.59", str(kpath), "play",
                                  autoreconnect=True, reconnect_cooldown=0.1)
                out.latest_v3 = ("frame", bytes(1536), 0, 8, False)
                out.start()
                try:
                    deadline = time.monotonic() + 2.0
                    while out.sends < 1 and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(out.sends, 1)
                    self.assertGreaterEqual(len(attempts), 3)
                    # Cooldown enforced before retrying after disconnect
                    self.assertGreaterEqual(attempts[-1] - attempts[-2], 0.08)
                finally:
                    out.stop.set()
                    out.join(1.0)
        self.assertTrue(s_drop.closed)
        self.assertTrue(s_ok.closed)

    def test_output_stop_cancels_reconnect_cooldown(self):
        import time

        with TemporaryDirectory() as tmp:
            kpath = Path(tmp) / "pairing.bin"
            kpath.write_bytes(KEY)
            with patch("live7.socket.create_connection", side_effect=OSError("Board offline")):
                out = wire.Output("192.168.0.59", str(kpath), "play",
                                  autoreconnect=True, reconnect_cooldown=60)
                out.start()
                deadline = time.monotonic() + 1.0
                while "Reconnecting in" not in out.status and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertIn("Reconnecting in", out.status)
                out.stop.set()
                out.join(1.0)
        self.assertFalse(out.is_alive())
        self.assertEqual(out.status, "Stopped")

    def test_board_dialog_persists_autoreconnect_settings(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        import live7_editor

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            ini = str(Path(tmp) / "settings.ini")
            settings = QSettings(ini, QSettings.Format.IniFormat)

            class DummyParent(live7_editor.QWidget):
                pass

            parent = DummyParent()
            parent.settings = settings
            dlg = live7_editor.BoardDialog(parent)
            self.assertTrue(dlg.autoreconnect.isChecked())
            self.assertEqual(dlg.reconnect_cooldown.value(), 5)
            dlg.autoreconnect.setChecked(False)
            self.assertFalse(dlg.reconnect_cooldown.isEnabled())
            dlg.autoreconnect.setChecked(True)
            dlg.reconnect_cooldown.setValue(18)
            dlg.done(live7_editor.QDialog.DialogCode.Accepted)
            self.assertEqual(settings.value("live7/autoreconnect"), True)
            self.assertEqual(int(settings.value("live7/reconnect_cooldown")), 18)
            dlg.deleteLater()
            parent.deleteLater()
            app.processEvents()

    def test_auto_scroll_seconds_for_left_right_ticker_and_v3(self):
        import math
        from struct import unpack_from

        now = datetime(2026, 12, 27, 18, 0, 0)
        text = "Long scrolling announcement message"
        tile_w = display.lettering(text, 16).width

        # Left and Right scrolling regions compute off-screen travel (r.w + tile.width) / speed.
        for effect in ("Left", "Right"):
            page = content.Page(
                "Scroll",
                seconds=5,
                regions=[content.Region(text=text, effect=effect, speed=20, x=0, y=0, w=128, h=16)],
                ticker="Off",
                auto_scroll_seconds=True,
            )
            self.assertTrue(content.has_horizontal_scroll(page))
            expected_speed = (min(20.0, 584 / content._px_speed_to_scans(20, 584))
                              if effect == "Left" else 20.0)
            expected = math.ceil((128 + tile_w) / expected_speed)
            self.assertEqual(content.page_seconds(page, now=now, hz=584), expected)
            # At t=0 text is just off the entry edge (blank), midway it is visible, and at t=travel it is off-screen.
            self.assertIsNone(content.render(page, 0, now=now).getbbox())
            self.assertIsNotNone(content.render(page, 2.0, now=now).getbbox())

        # Ticker scrolling also computes off-screen time when auto_scroll_seconds is enabled.
        ticker_page = content.Page(
            "Ticker",
            seconds=5,
            regions=[content.Region(text="12:00", effect="Static", h=16)],
            ticker="Text",
            message=text,
            scans=10,
            auto_scroll_seconds=True,
        )
        self.assertTrue(content.has_horizontal_scroll(ticker_page))
        expected_ticker = math.ceil((128 + tile_w) / (584 / 10))
        self.assertEqual(content.page_seconds(ticker_page, now=now, hz=584), expected_ticker)

        # Save/load round-trip preserves auto_scroll_seconds.
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "auto.live7.json"
            content.save(path, [page, ticker_page])
            loaded = content.load(path)
            self.assertTrue(loaded[0].auto_scroll_seconds)
            self.assertTrue(loaded[1].auto_scroll_seconds)

        # compile_playlist_v3 uses the computed auto-scroll duration for hold_ms.
        left_page = content.Page(
            "Left",
            seconds=3,
            regions=[content.Region(text=text, effect="Left", speed=20, x=0, y=0, w=128, h=16)],
            ticker="Off",
            auto_scroll_seconds=True,
        )
        static_page = content.Page("Static", seconds=4, regions=[content.Region(text="OK", h=32)], ticker="Off")
        prog = content.compile_playlist_v3([left_page, static_page], now=now, hz=584)
        self.assertIsNotNone(prog)
        body = prog.build()
        self.assertEqual(body[0], wire.CMD_SCROLL)
        _, _, _, _, _, _, hold_ms = unpack_from("<BBBBBHH", body, 0)
        self.assertEqual(hold_ms, content.page_seconds(left_page, now=now, hz=584) * 1000)

    def test_live7_editor_auto_scroll_checkbox_visibility_and_timing(self):
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication, QWidget
        import live7_editor

        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            class FakeMain(QWidget):
                def __init__(self):
                    super().__init__()
                    self.settings = QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)
                    self.list = type("P", (), {"name": "Test", "pages": [], "daily": None})()
                    self.daily_snapshot = type("S", (), {"headlines": []})()

            main = FakeMain()
            editor = live7_editor.Live7Editor(main)
            try:
                # Start with a Static page with no ticker: checkbox hidden, manual seconds enabled.
                editor.pages = [content.Page("Static", seconds=9, regions=[content.Region(text="Hello", effect="Static", h=32)], ticker="Off")]
                editor.refresh_pages(0)
                self.assertTrue(editor.auto_scroll_seconds.isHidden())
                self.assertTrue(editor.seconds.isEnabled())
                self.assertEqual(editor.seconds.value(), 9)

                # Switching region to Right makes the checkbox visible; ticking locks seconds to computed scroll time.
                editor.inputs["effect"].setCurrentText("Right")
                self.assertFalse(editor.auto_scroll_seconds.isHidden())
                editor.auto_scroll_seconds.setChecked(True)
                self.assertTrue(editor.page.auto_scroll_seconds)
                self.assertFalse(editor.seconds.isEnabled())
                expected = content.page_seconds(editor.page)
                self.assertEqual(editor.seconds.value(), expected)
                self.assertIn("(auto)", editor.page_list.currentItem().text())

                # Unticking restores manual seconds (9).
                editor.auto_scroll_seconds.setChecked(False)
                self.assertTrue(editor.seconds.isEnabled())
                self.assertEqual(editor.seconds.value(), 9)
                self.assertEqual(editor.page.seconds, 9)
            finally:
                editor.dirty = False
                editor.close()
                main.deleteLater()
                app.processEvents()
