"""Simple UDP-to-COM (serial) forwarder GUI. Run with: python forwarder/app.py"""
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
import socket
import sys
from threading import Event, Lock, Thread

from PySide6.QtCore import Qt, QSettings, QTimer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout,
    QWidget,
)
import serial
from serial.tools import list_ports


DEFAULT_BIND = "0.0.0.0"
DEFAULT_PORT = 13861
DEFAULT_BAUD = 38400
COMMON_BAUDS = (
    "9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600",
)

STYLE = """
QWidget {color:#edf1f7; font-size:14px;}
QWidget#main {background:#101319;}
QFrame#panel {background:#191e26; border:1px solid #2b323e; border-radius:10px;}
QPushButton, QComboBox, QLineEdit, QSpinBox {background:#262d38; border:1px solid #354051;
  padding:6px 9px; min-height:19px; border-radius:5px;}
QPushButton {font-weight:550;}
QPushButton:hover {background:#353f50;}
QPushButton#primary {background:#ffb54e; color:#211602; border-color:#ffb54e; font-weight:bold;}
QPushButton#primary:hover {background:#ffc773;}
QPushButton#stop {background:#e05a5a; color:#ffffff; border-color:#e05a5a; font-weight:bold;}
QPushButton#stop:hover {background:#ec7373;}
QPushButton:disabled, QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled {
  color:#758194; background:#20252e; border-color:#262d38;}
QComboBox QAbstractItemView {background:#242c36; selection-background-color:#395168;}
QPlainTextEdit {background:#12161d; border:1px solid #2b323e; border-radius:6px;
  font-family:monospace; font-size:12px; color:#c6cedb;}
QLabel#title {font-size:20px; font-weight:bold;}
QLabel#heading {font-size:12px; font-weight:bold; letter-spacing:1px; color:#a9b6c9;}
QLabel#status {color:#88dac1; font-weight:550;}
QLabel#error {color:#ff8080; font-weight:550;}
QLabel#stat {color:#edf1f7; font-family:monospace; font-size:13px;}
"""


@dataclass
class ForwarderConfig:
    bind_host: str = DEFAULT_BIND
    udp_port: int = DEFAULT_PORT
    serial_port: str = ""
    baudrate: int = DEFAULT_BAUD
    log_packets: bool = True


def format_preview(data: bytes, limit: int = 24) -> str:
    head = data[:limit].hex(" ")
    if len(data) > limit:
        return f"{head} ..."
    return head


class UdpToComForwarder(Thread):
    """Receives raw UDP datagrams and writes them verbatim to a serial port."""

    def __init__(self, config: ForwarderConfig, serial_factory=None):
        super().__init__(daemon=True)
        self.cfg = config
        self._serial_factory = serial_factory or serial.Serial
        self._stop = Event()
        self._ready = Event()
        self._lock = Lock()

        self.running = False
        self.error = ""
        self.bound_address: tuple[str, int] | None = None
        self.packets = 0
        self.bytes_forwarded = 0
        self.errors = 0
        self.last_peer = ""
        self._logs: deque[str] = deque(maxlen=400)
        self._sock = None
        self._ser = None

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        with self._lock:
            self._logs.append(f"[{stamp}] {message}")

    def drain_logs(self) -> list[str]:
        with self._lock:
            items = list(self._logs)
            self._logs.clear()
            return items

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "running": self.running,
                "error": self.error,
                "bound_address": self.bound_address,
                "packets": self.packets,
                "bytes_forwarded": self.bytes_forwarded,
                "errors": self.errors,
                "last_peer": self.last_peer,
            }

    def wait_started(self, timeout: float = 2.0) -> bool:
        return self._ready.wait(timeout)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            sock, ser = self._sock, self._ser
        for handle in (sock, ser):
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass

    def run(self) -> None:
        cfg = self.cfg
        try:
            if not cfg.serial_port.strip():
                raise ValueError("Select or enter a COM/serial port.")
            with ExitStack() as stack:
                sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((cfg.bind_host, cfg.udp_port))
                sock.settimeout(0.1)
                with self._lock:
                    self._sock = sock

                ser = stack.enter_context(
                    self._serial_factory(
                        cfg.serial_port.strip(),
                        cfg.baudrate,
                        timeout=0,
                        write_timeout=2,
                    )
                )
                with self._lock:
                    self._ser = ser
                    self.bound_address = sock.getsockname()
                    self.running = True
                self._ready.set()
                self._log(
                    f"Started: UDP {self.bound_address[0]}:{self.bound_address[1]} "
                    f"-> {cfg.serial_port.strip()} @ {cfg.baudrate}"
                )

                while not self._stop.is_set():
                    try:
                        data, peer = sock.recvfrom(65535)
                    except socket.timeout:
                        continue
                    except OSError as exc:
                        if self._stop.is_set():
                            break
                        raise exc

                    if not data:
                        continue

                    try:
                        written = ser.write(data)
                        if written is not None and written != len(data):
                            raise OSError(f"Short serial write ({written}/{len(data)} bytes)")
                        ser.flush()
                    except Exception as exc:
                        if self._stop.is_set():
                            break
                        with self._lock:
                            self.errors += 1
                            self.error = f"Serial write error: {exc}"
                        self._log(f"ERROR writing to serial: {exc}")
                        break

                    peer_text = f"{peer[0]}:{peer[1]}"
                    with self._lock:
                        self.packets += 1
                        self.bytes_forwarded += len(data)
                        self.last_peer = peer_text
                    if cfg.log_packets:
                        self._log(
                            f"UDP {peer_text} -> COM ({len(data)} B): {format_preview(data)}"
                        )
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
            with self._lock:
                self.error = msg
                self.errors += 1
            self._log(f"ERROR: {msg}")
        finally:
            with self._lock:
                self.running = False
                self._sock = None
                self._ser = None
            self._ready.set()
            self._log("Stopped.")


class ForwarderWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("main")
        self.setWindowTitle("UDP to COM Forwarder")
        self.resize(560, 480)
        self.setStyleSheet(STYLE)

        self.settings = QSettings("L060ETX2", "UdpToComForwarder")
        self.worker: UdpToComForwarder | None = None

        self._build_ui()
        self._load_settings()
        self.refresh_ports(keep_current=True)

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._poll_worker)
        self.timer.start()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        title = QLabel("UDP → COM Forwarder")
        title.setObjectName("title")
        root.addWidget(title)

        # Settings panel
        panel = QFrame()
        panel.setObjectName("panel")
        form = QFormLayout(panel)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)

        self.bind_edit = QLineEdit(DEFAULT_BIND)
        self.bind_edit.setPlaceholderText("0.0.0.0")
        form.addRow("UDP Bind IP", self.bind_edit)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(DEFAULT_PORT)
        form.addRow("UDP Port", self.port_spin)

        port_row = QHBoxLayout()
        port_row.setSpacing(8)
        self.com_combo = QComboBox()
        self.com_combo.setEditable(True)
        self.com_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.com_combo.setPlaceholderText("Select or type COM port (e.g. COM3 or /dev/ttyUSB0)")
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(lambda: self.refresh_ports(keep_current=True))
        port_row.addWidget(self.com_combo, 1)
        port_row.addWidget(self.refresh_btn)
        form.addRow("COM Port", port_row)

        self.baud_combo = QComboBox()
        self.baud_combo.setEditable(True)
        self.baud_combo.addItems(COMMON_BAUDS)
        self.baud_combo.setCurrentText(str(DEFAULT_BAUD))
        form.addRow("Baud Rate", self.baud_combo)

        self.log_packets_cb = QCheckBox("Log forwarded packets (hex preview)")
        self.log_packets_cb.setChecked(True)
        form.addRow("", self.log_packets_cb)

        root.addWidget(panel)

        # Controls + status row
        controls = QHBoxLayout()
        controls.setSpacing(10)
        self.toggle_btn = QPushButton("Start Forwarding")
        self.toggle_btn.setObjectName("primary")
        self.toggle_btn.clicked.connect(self.toggle_forwarding)
        controls.addWidget(self.toggle_btn)

        self.clear_btn = QPushButton("Clear Log")
        self.clear_btn.clicked.connect(self.clear_log)
        controls.addWidget(self.clear_btn)
        controls.addStretch(1)
        root.addLayout(controls)

        # Status & stats panel
        status_panel = QFrame()
        status_panel.setObjectName("panel")
        status_layout = QVBoxLayout(status_panel)
        status_layout.setContentsMargins(14, 10, 14, 10)
        status_layout.setSpacing(6)

        self.status_label = QLabel("Idle")
        self.status_label.setObjectName("status")
        self.status_label.setWordWrap(True)
        status_layout.addWidget(self.status_label)

        self.stats_label = QLabel("Packets: 0   |   Bytes: 0   |   Errors: 0   |   Last peer: —")
        self.stats_label.setObjectName("stat")
        status_layout.addWidget(self.stats_label)
        root.addWidget(status_panel)

        # Log viewer
        log_heading = QLabel("ACTIVITY LOG")
        log_heading.setObjectName("heading")
        root.addWidget(log_heading)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(300)
        root.addWidget(self.log_view, 1)

    def _current_serial_port(self) -> str:
        idx = self.com_combo.currentIndex()
        text = self.com_combo.currentText().strip()
        if idx >= 0 and self.com_combo.itemText(idx) == text:
            data = self.com_combo.itemData(idx)
            if data:
                return str(data)
        return text

    def refresh_ports(self, keep_current: bool = True) -> None:
        current = self._current_serial_port() if keep_current else ""
        self.com_combo.clear()
        ports = sorted(list_ports.comports(), key=lambda p: p.device)
        matched = -1
        for i, port in enumerate(ports):
            desc = f" — {port.description}" if port.description and port.description != "n/a" else ""
            self.com_combo.addItem(f"{port.device}{desc}", port.device)
            if port.device == current:
                matched = i
        if matched >= 0:
            self.com_combo.setCurrentIndex(matched)
        elif current:
            self.com_combo.setCurrentText(current)

    def _load_settings(self) -> None:
        self.bind_edit.setText(str(self.settings.value("bind_host", DEFAULT_BIND)))
        self.port_spin.setValue(int(self.settings.value("udp_port", DEFAULT_PORT)))
        saved_port = str(self.settings.value("serial_port", ""))
        if saved_port:
            self.com_combo.setCurrentText(saved_port)
        self.baud_combo.setCurrentText(str(self.settings.value("baudrate", DEFAULT_BAUD)))
        log_val = self.settings.value("log_packets", True)
        self.log_packets_cb.setChecked(str(log_val).lower() not in ("false", "0", ""))

    def _save_settings(self) -> None:
        self.settings.setValue("bind_host", self.bind_edit.text().strip() or DEFAULT_BIND)
        self.settings.setValue("udp_port", self.port_spin.value())
        self.settings.setValue("serial_port", self._current_serial_port())
        self.settings.setValue("baudrate", self.baud_combo.currentText().strip() or str(DEFAULT_BAUD))
        self.settings.setValue("log_packets", self.log_packets_cb.isChecked())

    def _set_inputs_enabled(self, enabled: bool) -> None:
        for w in (self.bind_edit, self.port_spin, self.com_combo, self.refresh_btn, self.baud_combo):
            w.setEnabled(enabled)

    def _set_status(self, text: str, is_error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setObjectName("error" if is_error else "status")
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def _update_button_state(self, running: bool) -> None:
        self.toggle_btn.setText("Stop Forwarding" if running else "Start Forwarding")
        self.toggle_btn.setObjectName("stop" if running else "primary")
        self.toggle_btn.style().unpolish(self.toggle_btn)
        self.toggle_btn.style().polish(self.toggle_btn)

    def toggle_forwarding(self) -> None:
        if self.worker and self.worker.is_alive():
            self.stop_forwarding()
        else:
            self.start_forwarding()

    def start_forwarding(self) -> None:
        if self.worker and not self.worker.is_alive():
            self.worker = None
        bind_host = self.bind_edit.text().strip() or DEFAULT_BIND
        udp_port = self.port_spin.value()
        serial_port = self._current_serial_port()
        try:
            baudrate = int(self.baud_combo.currentText().strip())
            if baudrate <= 0:
                raise ValueError
        except ValueError:
            self._set_status("Invalid baud rate. Enter a positive integer.", is_error=True)
            return

        if not serial_port:
            self._set_status("Select or enter a COM/serial port.", is_error=True)
            return

        self._save_settings()
        cfg = ForwarderConfig(
            bind_host=bind_host,
            udp_port=udp_port,
            serial_port=serial_port,
            baudrate=baudrate,
            log_packets=self.log_packets_cb.isChecked(),
        )
        self.worker = UdpToComForwarder(cfg)
        self.worker.start()
        self.worker.wait_started(1.0)
        self._poll_worker()

    def stop_forwarding(self) -> None:
        if self.worker:
            self.worker.stop()
            self.worker.join(timeout=1.5)
            self._poll_worker()

    def clear_log(self) -> None:
        self.log_view.clear()

    def _poll_worker(self) -> None:
        if not self.worker:
            return
        self.worker.cfg.log_packets = self.log_packets_cb.isChecked()
        for line in self.worker.drain_logs():
            self.log_view.appendPlainText(line)

        snap = self.worker.snapshot()
        peer = snap["last_peer"] or "—"
        self.stats_label.setText(
            f"Packets: {snap['packets']}   |   Bytes: {snap['bytes_forwarded']}   "
            f"|   Errors: {snap['errors']}   |   Last peer: {peer}"
        )

        if snap["running"]:
            host, port = snap["bound_address"]
            self._set_status(
                f"Listening on UDP {host}:{port} → {self.worker.cfg.serial_port} @ {self.worker.cfg.baudrate}"
            )
            self._set_inputs_enabled(False)
            self._update_button_state(True)
        elif self.worker.is_alive():
            self._set_status("Starting…")
            self._set_inputs_enabled(False)
            self._update_button_state(True)
        else:
            self._set_inputs_enabled(True)
            self._update_button_state(False)
            if snap["error"]:
                self._set_status(snap["error"], is_error=True)
            else:
                self._set_status("Stopped")
            self.worker = None

    def closeEvent(self, event) -> None:
        self.timer.stop()
        self._save_settings()
        self.stop_forwarding()
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    window = ForwarderWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
