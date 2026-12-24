"""Tests for the UDP-to-COM forwarder worker and GUI."""
import os
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

from app import ForwarderConfig, ForwarderWindow, UdpToComForwarder, format_preview


class FakeSerial:
    def __init__(self, port, baudrate, timeout=0, write_timeout=2, fail_on_write=False):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.fail_on_write = fail_on_write
        self.written: list[bytes] = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True

    def write(self, data: bytes) -> int:
        if self.fail_on_write:
            raise OSError("Simulated serial write failure")
        self.written.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass


class ForwarderTests(unittest.TestCase):
    def test_format_preview(self):
        self.assertEqual(format_preview(b"\x01\xab\xff"), "01 ab ff")
        self.assertTrue(format_preview(bytes(range(30)), limit=4).endswith(" ..."))

    def test_forwards_udp_payloads_to_serial(self):
        opened: list[FakeSerial] = []

        def factory(port, baudrate, timeout=0, write_timeout=2):
            ser = FakeSerial(port, baudrate, timeout, write_timeout)
            opened.append(ser)
            return ser

        cfg = ForwarderConfig(
            bind_host="127.0.0.1",
            udp_port=0,
            serial_port="COM9",
            baudrate=38400,
            log_packets=True,
        )
        worker = UdpToComForwarder(cfg, serial_factory=factory)
        worker.start()
        self.assertTrue(worker.wait_started(2.0))

        snap = worker.snapshot()
        self.assertTrue(snap["running"])
        self.assertEqual(snap["error"], "")
        host, port = snap["bound_address"]

        payloads = [b"\x02hello\x03", bytes(range(64))]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
            for payload in payloads:
                tx.sendto(payload, (host, port))

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if worker.snapshot()["packets"] == len(payloads):
                break
            time.sleep(0.02)

        worker.stop()
        worker.join(timeout=2.0)

        snap = worker.snapshot()
        self.assertFalse(snap["running"])
        self.assertEqual(snap["packets"], 2)
        self.assertEqual(snap["bytes_forwarded"], sum(len(p) for p in payloads))
        self.assertEqual(snap["errors"], 0)
        self.assertTrue(snap["last_peer"].startswith("127.0.0.1:"))
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0].port, "COM9")
        self.assertEqual(opened[0].baudrate, 38400)
        self.assertEqual(opened[0].written, payloads)
        self.assertTrue(opened[0].closed)

    def test_reports_serial_open_error(self):
        def failing_factory(*args, **kwargs):
            raise OSError("Port not found")

        cfg = ForwarderConfig(
            bind_host="127.0.0.1",
            udp_port=0,
            serial_port="COM99",
            baudrate=38400,
        )
        worker = UdpToComForwarder(cfg, serial_factory=failing_factory)
        worker.start()
        worker.join(timeout=2.0)

        snap = worker.snapshot()
        self.assertFalse(snap["running"])
        self.assertIn("Port not found", snap["error"])
        self.assertEqual(snap["errors"], 1)

    def test_gui_smoke_offscreen(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(os.path.join(tmp, "prefs.ini"), QSettings.Format.IniFormat)
            with patch("app.QSettings", return_value=settings):
                win = ForwarderWindow()
            self.assertEqual(win.windowTitle(), "UDP to COM Forwarder")
            self.assertEqual(win.port_spin.value(), 13861)
            win.close()
            win.deleteLater()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
