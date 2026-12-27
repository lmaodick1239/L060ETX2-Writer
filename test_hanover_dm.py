"""Tests for FlippyAndroid DM Hanover protocol decoding and Live7 UDP pipe-in."""
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QWidget

import hanover_dm as hdm
import live7
from live7_editor import Live7Editor


class HanoverProtocolTests(unittest.TestCase):
    def test_checksum_and_wrap_match_flippyandroid(self):
        # Empty CLEAR_DISPLAY to broadcast (-1 -> '0'): STX(0x02) 'C'(0x43) '0'(0x30)
        # Sum = 0x75, (~0x75 & 0xFF) = 0x8A
        pkt = hdm.wrap_frame(-1, b"", hdm.OP_CLEAR_DISPLAY)
        self.assertEqual(pkt, b"\x02C0\x038A")
        decoded = hdm.decode_frame(pkt)
        self.assertEqual(decoded.kind, "clear")
        self.assertEqual(decoded.address, -1)
        self.assertTrue(decoded.matches_address(0))
        self.assertTrue(decoded.matches_address(14))

    def test_hex_graphics_roundtrip_bit_order_and_address_filter(self):
        img = Image.new("1", (16, 16))
        # Top-left (0,0) -> col 0, band 0, bit 0 (LSB = 0x01)
        img.putpixel((0, 0), 255)
        # (0, 7) -> col 0, band 0, bit 7 (MSB = 0x80)
        img.putpixel((0, 7), 255)
        # (0, 8) -> col 0, band 1, bit 0 (0x01)
        img.putpixel((0, 8), 255)
        # Bottom-right (15, 15) -> col 15, band 1, bit 7 (0x80)
        img.putpixel((15, 15), 255)

        pkt = hdm.encode_hex_graphics(2, img)
        # Opcode '1', address 2 -> '3'
        self.assertEqual(pkt[1:3], b"13")

        rx_wrong = hdm.HanoverReceiver(16, 16, address=1, only_128x32=False)
        self.assertIsNone(rx_wrong.apply(pkt))

        rx_right = hdm.HanoverReceiver(16, 16, address=2, only_128x32=False)
        out = rx_right.apply(pkt)
        self.assertIsNotNone(out)
        self.assertEqual(out.size, (16, 16))
        self.assertEqual(out.getpixel((0, 0)), 255)
        self.assertEqual(out.getpixel((0, 7)), 255)
        self.assertEqual(out.getpixel((0, 8)), 255)
        self.assertEqual(out.getpixel((15, 15)), 255)
        self.assertEqual(out.getpixel((1, 1)), 0)

    def test_escaped_binary_full_and_dot_delta_with_special_bytes(self):
        # Construct an image whose packed bytes contain 0x02, 0x03, and 0x1B to exercise escaping.
        img = Image.new("1", (8, 16))
        # Col 0 band 0 = 0x02 (bit 1 -> y=1)
        img.putpixel((0, 1), 255)
        # Col 0 band 1 = 0x03 (bits 0,1 -> y=8,9)
        img.putpixel((0, 8), 255)
        img.putpixel((0, 9), 255)
        # Col 1 band 0 = 0x1B (bits 0,1,3,4 -> y=0,1,3,4)
        for y in (0, 1, 3, 4):
            img.putpixel((1, y), 255)

        raw = hdm.pack_bitmap(img)
        self.assertEqual(raw[:3], bytes([0x02, 0x03, 0x1B]))
        full_pkt = hdm.encode_escaped_binary(0, raw, hdm.EB_TYPE_GRAPHICS)
        # Ensure STX/ETX only appear at frame boundaries.
        self.assertNotIn(hdm.STX, full_pkt[1:-3])
        self.assertNotIn(hdm.ETX, full_pkt[1:-3])

        rx = hdm.HanoverReceiver(8, 16, address=0, only_128x32=False)
        decoded_img = rx.apply(full_pkt)
        self.assertEqual(decoded_img.tobytes(), img.tobytes())

        # Now apply a dot-delta: turn off (0,1) and turn on (7,15) and (2,2) (uses 0x02!).
        delta_pkt = hdm.encode_dot_delta(0, [(0, 1, False), (7, 15, True), (2, 2, True)])
        updated = rx.apply(delta_pkt)
        self.assertEqual(updated.getpixel((0, 1)), 0)
        self.assertEqual(updated.getpixel((7, 15)), 255)
        self.assertEqual(updated.getpixel((2, 2)), 255)
        self.assertEqual(updated.getpixel((1, 4)), 255)

        # TEST_DISPLAY lights all dots; CLEAR_DISPLAY blanks all dots.
        tested = rx.apply(hdm.wrap_frame(0, b"", hdm.OP_TEST_DISPLAY))
        self.assertEqual(tested.getpixel((4, 4)), 255)
        cleared = rx.apply(hdm.wrap_frame(0, b"", hdm.OP_CLEAR_DISPLAY))
        self.assertEqual(cleared.getpixel((4, 4)), 0)

    def test_reject_corrupt_and_non_dm_packets(self):
        valid = hdm.wrap_frame(0, b"", hdm.OP_CLEAR_DISPLAY)
        bad_cs = valid[:-2] + b"00"
        with self.assertRaises(ValueError):
            hdm.decode_frame(bad_cs)
        with self.assertRaises(ValueError):
            hdm.decode_frame(b"not a frame")
        # L060ETX2 VM program (dataType 9) must not be treated as DM graphics.
        vm_pkt = hdm.encode_escaped_binary(0, b"\xE4\xD0\x01\x07", hdm.EB_TYPE_VM_PROGRAM)
        with self.assertRaises(ValueError):
            hdm.decode_frame(vm_pkt)
        # Invalid escape byte in ESCAPED_BINARY.
        bad_esc = hdm.wrap_frame(-1, b"\x00\x02\x01\x1B\x44", hdm.OP_ESCAPED_BINARY)
        with self.assertRaises(ValueError):
            hdm.decode_frame(bad_esc)

    def test_to_live7_image_center_and_scale_and_pack(self):
        mono = Image.new("1", (64, 16))
        mono.putpixel((0, 0), 255)

        centered = hdm.to_live7_image(mono, color="Green", fit="Center")
        self.assertEqual(centered.size, (128, 32))
        # Centered: ox = (128-64)//2 = 32, oy = (32-16)//2 = 8
        self.assertEqual(centered.getpixel((32, 8)), (0, 255, 0))
        self.assertEqual(centered.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(len(live7.pack_image(centered)), 1536)

        scaled = hdm.to_live7_image(mono, color="Cyan", fit="Scale")
        self.assertEqual(scaled.size, (128, 32))
        # Scaled 2x to 128x32 -> top-left 2x2 block is Cyan
        self.assertEqual(scaled.getpixel((0, 0)), (0, 255, 255))
        self.assertEqual(scaled.getpixel((1, 1)), (0, 255, 255))
        self.assertEqual(scaled.getpixel((2, 0)), (0, 0, 0))

    def test_only_128x32_filter_ignores_other_sign_sizes_and_their_deltas(self):
        rx = hdm.HanoverReceiver(128, 32, address=None, only_128x32=True)

        # 128x32 (512 bytes) on address 0 is accepted.
        front = Image.new("1", (128, 32))
        front.putpixel((5, 5), 255)
        out = rx.apply(hdm.encode_escaped_binary(0, hdm.pack_bitmap(front), hdm.EB_TYPE_GRAPHICS))
        self.assertIsNotNone(out)
        self.assertEqual(out.size, (128, 32))
        self.assertEqual(out.getpixel((5, 5)), 255)

        # 128x16 (256 bytes) on address 1 is ignored without touching buffer.
        side = Image.new("1", (128, 16), 255)
        self.assertIsNone(rx.apply(hdm.encode_hex_graphics(1, side)))
        self.assertIsNone(rx.apply(hdm.encode_escaped_binary(1, hdm.pack_bitmap(side), hdm.EB_TYPE_GRAPHICS)))
        self.assertEqual(rx.buffer.getpixel((5, 5)), 255)
        self.assertEqual(rx.buffer.getpixel((0, 0)), 0)

        # 160x32 (640 bytes) on address 2 is also ignored.
        wide = Image.new("1", (160, 32), 255)
        self.assertIsNone(rx.apply(hdm.encode_hex_graphics(2, wide)))

        # Dot-delta from non-128x32 address 1 is ignored, while address 0 delta is applied.
        self.assertIsNone(rx.apply(hdm.encode_dot_delta(1, [(0, 0, True)])))
        self.assertEqual(rx.buffer.getpixel((0, 0)), 0)
        # Dot-delta with out-of-bounds x >= 128 is ignored even on address 0.
        self.assertIsNone(rx.apply(hdm.encode_dot_delta(0, [(140, 0, True)])))

        updated = rx.apply(hdm.encode_dot_delta(0, [(127, 31, True)]))
        self.assertIsNotNone(updated)
        self.assertEqual(updated.getpixel((127, 31)), 255)


class HanoverUdpAndLive7IntegrationTests(unittest.TestCase):
    def test_udp_listener_receives_and_decodes_frames(self):
        cfg = hdm.Settings(bind="127.0.0.1", port=0, address=0, width=128, height=32, color="Yellow", fit="Center")
        listener = hdm.HanoverUdpListener(cfg)
        listener.bind_socket()
        try:
            img = Image.new("1", (128, 32))
            img.putpixel((10, 5), 255)
            pkt_ok = hdm.encode_hex_graphics(0, img)
            pkt_other = hdm.encode_hex_graphics(3, img)

            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                sender.sendto(b"garbage", ("127.0.0.1", listener.bound_port))
                sender.sendto(pkt_other, ("127.0.0.1", listener.bound_port))
                sender.sendto(pkt_ok, ("127.0.0.1", listener.bound_port))

            self.assertTrue(listener.poll())
            frame, packets, ignored, invalid, peer, kind, size, err = listener.snapshot()
            self.assertEqual(err, "")
            self.assertEqual(packets, 1)
            self.assertEqual(ignored, 1)
            self.assertEqual(invalid, 1)
            self.assertEqual(peer, "127.0.0.1")
            self.assertEqual(kind, "full_bitmap")
            self.assertEqual(size, (128, 32))
            self.assertEqual(frame.getpixel((10, 5)), (255, 255, 0))
            self.assertEqual(frame.getpixel((0, 0)), (0, 0, 0))
        finally:
            listener.close_socket()

    def test_live7_editor_hanover_pipe_forwards_to_worker_and_preview(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            class FakeMain(QWidget):
                def __init__(self):
                    super().__init__()
                    self.settings = QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)
                    self.list = type("P", (), {"name": "Test", "pages": [], "daily": None})()
                    self.daily_snapshot = type("S", (), {"headlines": []})()

            class FakeOutput:
                def __init__(self, host, key, **kwargs):
                    self.host = host
                    self.key = key
                    self.kwargs = kwargs
                    self.latest = None
                    self.status = "Live7 connected   ·   584 Hz   ·   A"
                    self.hz = 584
                    self.stop = type("E", (), {"set": lambda self: None})()
                    self.alive = True

                def start(self):
                    pass

                def is_alive(self):
                    return self.alive

                def join(self, timeout=None):
                    self.alive = False

            main = FakeMain()
            main.settings.setValue("live7/ip", "127.0.0.1")
            main.settings.setValue("live7/key", str(Path(tmp) / "pairing.bin"))
            main.settings.setValue("live7/hanover_bind", "127.0.0.1")
            main.settings.setValue("live7/hanover_port", 13860)
            main.settings.setValue("live7/hanover_address", "Any")
            main.settings.setValue("live7/hanover_width", 128)
            main.settings.setValue("live7/hanover_height", 32)
            main.settings.setValue("live7/hanover_color", "Red")
            main.settings.setValue("live7/hanover_fit", "Center")

            # Find a free UDP port so the test never collides with a running service.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.bind(("127.0.0.1", 0))
                free_port = probe.getsockname()[1]
            main.settings.setValue("live7/hanover_port", free_port)

            editor = Live7Editor(main)
            try:
                with patch("live7_editor.live7.Output", FakeOutput):
                    editor.start_hanover()
                    # Wait briefly until the listener thread binds the socket.
                    for _ in range(50):
                        if editor.hanover.rx is not None:
                            break
                        app.processEvents()
                    self.assertIsNotNone(editor.hanover.rx)

                    img = Image.new("1", (128, 32))
                    img.putpixel((0, 0), 255)
                    pkt = hdm.encode_escaped_binary(0, hdm.pack_bitmap(img), hdm.EB_TYPE_GRAPHICS)
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                        sender.sendto(pkt, ("127.0.0.1", free_port))

                    for _ in range(100):
                        if editor.hanover.snapshot()[1] >= 1:
                            break
                        editor.hanover.stop.wait(0.01)

                    editor.tick()
                    self.assertEqual(editor.preview.photo.getpixel((0, 0)), (255, 0, 0))
                    self.assertIsNotNone(editor.worker.latest)
                    packed, ticker = editor.worker.latest
                    self.assertIsNone(ticker)
                    self.assertEqual(packed, live7.pack_image(editor.preview.photo))
                    self.assertIn("1 pkts from 127.0.0.1", editor.status.text())
            finally:
                editor.stop_output()
                editor.finish("Offline")
                editor.close()

    def test_play_on_board_waits_for_hanover_dm_override_and_releases_back_to_playlist(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp:
            class FakeMain(QWidget):
                def __init__(self):
                    super().__init__()
                    self.settings = QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)
                    self.list = type("P", (), {"name": "Test", "pages": [], "daily": None})()
                    self.daily_snapshot = type("S", (), {"headlines": []})()

            class FakeOutput:
                def __init__(self, host, key, **kwargs):
                    self.host = host
                    self.key = key
                    self.kwargs = kwargs
                    self.latest = None
                    self.status = "Live7 connected   ·   584 Hz   ·   A"
                    self.hz = 584
                    self.stop = type("E", (), {"set": lambda self: None})()
                    self.alive = True

                def start(self):
                    pass

                def is_alive(self):
                    return self.alive

                def join(self, timeout=None):
                    self.alive = False

            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.bind(("127.0.0.1", 0))
                free_port = probe.getsockname()[1]

            main = FakeMain()
            main.settings.setValue("live7/ip", "127.0.0.1")
            main.settings.setValue("live7/key", str(Path(tmp) / "pairing.bin"))
            main.settings.setValue("live7/hanover_bind", "127.0.0.1")
            main.settings.setValue("live7/hanover_port", free_port)
            main.settings.setValue("live7/hanover_listen", True)
            main.settings.setValue("live7/hanover_only_128x32", True)
            main.settings.setValue("live7/hanover_color", "Green")

            editor = Live7Editor(main)
            try:
                with patch("live7_editor.live7.Output", FakeOutput):
                    editor.start_output()
                    self.assertIsNotNone(editor.hanover)
                    for _ in range(50):
                        if editor.hanover.rx is not None:
                            break
                        app.processEvents()
                    self.assertIsNotNone(editor.hanover.rx)

                    # Before any Hanover DM packet arrives, Live7 playlist runs normally.
                    editor.tick()
                    self.assertFalse(editor.release_btn.isEnabled())
                    self.assertIn("Hanover DM UDP", editor.status.text())
                    self.assertIsNotNone(editor.worker.latest)
                    self.assertIsNotNone(editor.worker.latest[1])  # demo page has a ticker

                    # Non-128x32 packet is ignored and does not trigger override.
                    small = Image.new("1", (128, 16), 255)
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                        sender.sendto(hdm.encode_hex_graphics(1, small), ("127.0.0.1", free_port))
                    editor.hanover.stop.wait(0.03)
                    editor.tick()
                    self.assertFalse(editor.release_btn.isEnabled())

                    # Valid 128x32 Hanover DM packet takes over the board and preview.
                    front = Image.new("1", (128, 32))
                    front.putpixel((2, 3), 255)
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                        sender.sendto(hdm.encode_hex_graphics(0, front), ("127.0.0.1", free_port))
                    for _ in range(100):
                        if editor.hanover.snapshot()[1] >= 1:
                            break
                        editor.hanover.stop.wait(0.01)

                    editor.tick()
                    self.assertTrue(editor.release_btn.isEnabled())
                    self.assertEqual(editor.preview.photo.getpixel((2, 3)), (0, 255, 0))
                    self.assertIsNone(editor.worker.latest[1])
                    self.assertIn("HANOVER DM OVERRIDE", editor.caption.text())

                    # Release UDP returns immediately to the Live7 playlist while keeping the listener alive.
                    editor.release_hanover()
                    self.assertFalse(editor.release_btn.isEnabled())
                    self.assertIsNotNone(editor.worker.latest[1])
                    self.assertIn("PLAYING", editor.caption.text())
            finally:
                editor.stop_output()
                editor.finish("Offline")
                editor.close()


if __name__ == "__main__":
    unittest.main()
