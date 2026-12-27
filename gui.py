"""L060ETX2 playlist editor. Start with python gui.py."""
from copy import deepcopy
from dataclasses import asdict
import argparse
import json
from pathlib import Path
import sys
from time import monotonic
from datetime import datetime

from PySide6.QtCore import Qt, QTimer, QSettings
from PySide6.QtWidgets import (
    QApplication, QWidget, QComboBox, QLineEdit,
    QSpinBox, QCheckBox, QListWidget, QHBoxLayout, QVBoxLayout, QFormLayout,
    QFileDialog, QMessageBox, QInputDialog, QDialog, QDialogButtonBox,
)
from serial.tools import list_ports

from editor_widgets import Preview, label, button, spin, combo, row, panel
from live7_editor import Live7Editor
import display as d
import daily_model
import daily_playlist
from daily_feeds import DailyFeeds
from daily_dialog import DailySetupDialog
from playback import Player, Settings, UDP_PROTOCOLS
from l060etx2 import FRAMES_PER_SECOND
from online import Feeds, validate

STYLE = """
QWidget {color:#edf1f7; font-size:14px;}
QDialog, QWidget#main {background:#101319;}
QFrame#panel {background:#191e26; border:1px solid #2b323e; border-radius:10px;}
QPushButton, QComboBox, QLineEdit, QSpinBox {background:#262d38; border:1px solid #354051;
  padding:6px 9px; min-height:19px; border-radius:5px;}
QPushButton {font-weight:550;}
QPushButton:hover {background:#353f50;}
QPushButton#primary {background:#ffb54e; color:#211602; border-color:#ffb54e; font-weight:bold;}
QPushButton#primary:hover {background:#ffc773;}
QPushButton:disabled {color:#758194; background:#20252e; border-color:#262d38;}
QComboBox QAbstractItemView {background:#242c36; selection-background-color:#395168;}
QListWidget {background:transparent; border:0; outline:none;}
QListWidget::item {padding:11px 6px; border-radius:5px; margin:2px 0; color:#c6cedb;}
QListWidget::item:selected {background:#39332b; color:#ffc470;}
QListWidget::item:hover:!selected {background:#212936;}
QLabel#title {font-size:21px; font-weight:bold;}
QLabel#heading {font-size:12px; font-weight:bold; letter-spacing:1px; color:#a9b6c9;}
QLabel#status {color:#88dac1;}
QLabel#hint {color:#a4b2c6; font-size:13px;}
QToolTip {color:#eee; background:#242c36;}
"""


class Connections(QDialog):
    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.setWindowTitle("Connections")
        self.setMinimumWidth(470)
        form = QFormLayout(self)
        form.setSpacing(12)
        self.inputs = {}

        def add(key, title, widget, editable=True):
            self.inputs[key] = widget
            value = getattr(cfg, key)
            if isinstance(widget, QCheckBox):
                widget.setChecked(value)
                form.addRow(widget)
                return
            if isinstance(widget, QComboBox):
                widget.setEditable(editable)
                if value:
                    widget.setCurrentText(str(value))
            elif isinstance(widget, QSpinBox):
                widget.setValue(value)
            else:
                widget.setText(value)
            form.addRow(title, widget)

        add("address", "Sign address", spin(0, 14))
        add("baud", "Sign baud rate", combo("4800 9600 19200 38400 57600 115200 230400".split()))
        form.addRow(label(f"USB and UDP frames follow the baud rate. Preview runs at {FRAMES_PER_SECOND} fps.", "hint"))
        add("usb", "", QCheckBox("USB serial   ·   8N1"))
        add("device", "COM / serial port", combo(sorted(p.device for p in list_ports.comports())))
        add("udp", "", QCheckBox("UDP output"))
        add("udp_protocol", "UDP protocol", combo(list(UDP_PROTOCOLS)), editable=False)
        add("host", "Destination", QLineEdit())
        add("port", "Destination port", spin(1, 65535))
        add("listen", "", QCheckBox("Allow LuxLite UDP overrides"))
        add("bind", "Listen on", combo(["0.0.0.0", "127.0.0.1"]))
        add("incoming", "Listen port", spin(1, 65535))
        add("fallback", "Untimed static hold", spin(1, 3600, suffix=" s"))
        add("loop", "", QCheckBox("Keep repeat 0 looping until replaced or released"))
        form.addRow(label("Unchecked plays repeat 0 once. Encoded waits are preserved.", "hint"))
        add("autoreconnect", "", QCheckBox("Auto-reconnect when disconnected"))
        add("reconnect_cooldown", "Reconnect cooldown", spin(1, 3600, suffix=" s"))
        self.inputs["reconnect_cooldown"].setEnabled(self.inputs["autoreconnect"].isChecked())
        self.inputs["autoreconnect"].toggled.connect(self.inputs["reconnect_cooldown"].setEnabled)
        flags = QDialogButtonBox.StandardButton
        actions = QDialogButtonBox(flags.Save | flags.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        form.addRow(actions)

    def accept(self):
        values = {}
        for key, widget in self.inputs.items():
            if isinstance(widget, QCheckBox):
                value = widget.isChecked()
            elif isinstance(widget, QComboBox):
                value = widget.currentText().strip()
            elif isinstance(widget, QSpinBox):
                value = widget.value()
            else:
                value = widget.text().strip()
            values[key] = value
        cfg = Settings(**values)
        try:
            cfg.baud = int(cfg.baud)
            if cfg.baud <= 0 or (cfg.usb and not cfg.device):
                raise ValueError("Select a serial port and positive baud rate.")
            if not cfg.usb and not cfg.udp:
                raise ValueError("Enable USB serial or UDP output.")
            if cfg.udp and not cfg.host:
                raise ValueError("Enter a UDP destination.")
            if cfg.udp_protocol not in UDP_PROTOCOLS:
                raise ValueError("Select a valid UDP protocol.")
            if cfg.reconnect_cooldown < 1:
                raise ValueError("Reconnect cooldown must be at least 1 second.")
        except ValueError as exc:
            QMessageBox.warning(self, "Check connections", str(exc))
            return
        self.cfg = cfg
        super().accept()


class OnlineDialog(QDialog):
    def __init__(self, parent, region):
        super().__init__(parent)
        self.setWindowTitle("Online text")
        self.setMinimumWidth(520)
        self.url = QLineEdit(region.url)
        self.url.setPlaceholderText("https://example.org/arrivals.json")
        self.url.setMaxLength(4096)
        self.pattern = QLineEdit(region.pattern)
        self.fallback = QLineEdit(region.text)
        for field in (self.pattern, self.fallback):
            field.setMaxLength(1024)
        self.refresh = spin(5, 86400, region.refresh, " s")
        form = QFormLayout(self)
        form.setSpacing(12)
        form.addRow("Feed URL", self.url)
        form.addRow("Template", self.pattern)
        form.addRow(label("Plain text   {value}      JSON   {route} in {arrivals.0.minutes} min", "hint"))
        form.addRow("Refresh", self.refresh)
        form.addRow("Fallback", self.fallback)
        self.result = label("The project stores the URL. Keep API keys out of it.", "hint")
        self.result.setWordWrap(True)
        self.result.setMaximumWidth(475)
        form.addRow(self.result)
        flags = QDialogButtonBox.StandardButton
        actions = QDialogButtonBox(flags.Save | flags.Cancel)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        form.addRow(button("Test feed", self.test), actions)
        self.test_feeds = Feeds(self)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.url.textEdited.connect(self.reset)
        self.pattern.textEdited.connect(self.reset)
        self.finished.connect(self.reset)

    def reset(self):
        self.timer.stop()
        self.test_feeds.update([])
        self.result.clear()

    def valid(self):
        try:
            validate(self.url.text().strip(), self.pattern.text())
            return True
        except ValueError as exc:
            self.result.setText(str(exc))
            return False

    def test(self):
        self.reset()
        if self.valid():
            self.sample = d.Region(source="Online text", url=self.url.text().strip(),
                                   pattern=self.pattern.text())
            self.timer.start(100)
            self.check()

    def check(self):
        snapshot = self.test_feeds.update([self.sample])
        key = self.sample.url, self.sample.pattern
        self.result.setText(self.test_feeds.status(key, snapshot)[:240])
        if self.test_feeds.feeds[self.sample.url].reply is None:
            self.timer.stop()

    def accept(self):
        if self.valid():
            super().accept()


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("main")
        self.setStyleSheet(STYLE)
        self.resize(1140, 735)
        self.settings = QSettings("L060ETX2", "Writer")
        saved = json.loads(self.settings.value("connections", "{}"))
        saved.pop("fps", None)  # Older versions stored a manual frame limit.
        if saved.get("udp_protocol") not in UDP_PROTOCOLS:
            saved.pop("udp_protocol", None)
        if "reconnect_cooldown" in saved:
            try:
                saved["reconnect_cooldown"] = max(1, min(3600, int(saved["reconnect_cooldown"])))
            except (TypeError, ValueError):
                saved.pop("reconnect_cooldown", None)
        self.cfg = Settings(**saved)
        self.live7 = None
        self.path = None
        self.lists = d.demo()
        self.player = None
        self.feeds = Feeds(self)
        self.hkfeeds = DailyFeeds(self)
        self.approved_urls = set()
        self.snapshot = {}
        self.playing_regions = []
        self.daily_mode = False
        self.daily_playlist_id = None
        self.forward_only = False
        self.daily_pages = []
        self.daily_snapshot = daily_playlist.DailySnapshot()
        self._last_daily_sync_key = None
        self.next_poll = 0
        self.busy = self.dirty = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 17)
        layout.setSpacing(13)
        self.configure = button("Connections", self.connections)
        self.connect_btn = button("Connect", self.toggle)
        self.luxlite_btn = button("LuxLite only", self.toggle_luxlite_forwarding)
        layout.addLayout(row(label("L060ETX2", "title"), label("WRITER"), None,
                             button("New", self.new), button("Open", self.open),
                             button("Save", self.save), button("Save as", lambda: self.save(True)),
                             button("Daily setup", self.daily_setup), button("Live7", self.open_live7),
                             self.configure, self.connect_btn, self.luxlite_btn))
        self.routes = label("", "hint")
        layout.addWidget(self.routes)
        self.preview = Preview()
        self.preview.picked.connect(self.select_region)
        self.preview.moved.connect(self.move)
        layout.addWidget(self.preview)
        self.mode = label("PAGE PREVIEW")
        self.live = QCheckBox("Show output")
        self.release = button("Release UDP", lambda: self.send("release"))
        self.release.setEnabled(False)
        self.clear_btn = button("Clear sign", lambda: self.send("clear"))
        self.hold_btn = button("Send frame", lambda: self.send("hold"))
        self.play_btn = button("Play playlist", lambda: self.send("play"), True)
        layout.addLayout(row(self.mode, self.live, None, self.release,
                             self.clear_btn, self.hold_btn, self.play_btn))
        columns = QHBoxLayout()
        columns.setSpacing(12)
        layout.addLayout(columns, 1)
        left = panel(columns, 10)
        left.addWidget(label("PLAYLIST"))
        self.playlists = combo([])
        self.playlists.activated.connect(self.select_playlist)
        left.addWidget(self.playlists)
        left.addLayout(row(button("Add", self.add_list), button("Rename", self.rename),
                           button("Delete", lambda: self.remove("list"))))
        left.addWidget(label("PAGES"))
        self.pages = QListWidget()
        self.pages.currentRowChanged.connect(self.select_page)
        left.addWidget(self.pages)
        self.delete_page = button("Delete page", lambda: self.remove("page"))
        left.addLayout(row(button("+ Page", self.add_page), button("Copy", lambda: self.add_page(True)),
                           self.delete_page, button("↑", lambda: self.shift(-1)), button("↓", lambda: self.shift(1))))
        middle = panel(columns, 11)
        middle.addLayout(row(label("PAGE"), None, button("Delete page", lambda: self.remove("page"))))
        self.name = QLineEdit()
        self.seconds = spin(1, 86400, suffix=" s")
        self.name.textEdited.connect(self.edit_page)
        self.seconds.valueChanged.connect(self.edit_page)
        middle.addLayout(row(self.name, self.seconds))
        middle.addWidget(label("REGIONS"))
        self.regions = QListWidget()
        self.regions.currentRowChanged.connect(self.select_region)
        middle.addWidget(self.regions)
        middle.addLayout(row(button("+ Region", self.add_region),
                             button("Delete", lambda: self.remove("region"))))
        right = panel(columns, 14)
        right.addWidget(label("REGION PROPERTIES"))
        form = QFormLayout()
        form.setSpacing(9)
        right.addLayout(form)
        self.inputs = dict(source=combo(d.TYPES), text=QLineEdit(), clock=combo(list(d.sign_clock.TEMPLATES)),
                           x=spin(0, 143), y=spin(0, 15), w=spin(1, 144), h=spin(1, 16),
                           align=combo(d.ALIGN), effect=combo(d.EFFECTS), speed=spin(1, 120))
        f = self.inputs
        f["clock"].setEditable(True)
        f["clock"].setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        f["clock"].lineEdit().setPlaceholderText("strftime, e.g. %Y-%m-%d %H:%M")
        f["clock"].setToolTip("Presets are shortcuts. You can enter any Python strftime format, such as %Y-%m-%d %H:%M.")
        f["text"].setMaxLength(1024)
        self.import_button = button("Import images…", self.import_images)
        self.online_button = button("Set up online text…", self.configure_online)
        form.addRow("Content", f["source"])
        form.addRow("Text", f["text"])
        form.addRow("Format", f["clock"])
        form.addRow("Frames", self.import_button)
        form.addRow("Feed", self.online_button)
        form.addRow("Position", row(label("X"), f["x"], label("Y"), f["y"]))
        form.addRow("Size", row(label("W"), f["w"], label("H"), f["h"]))
        form.addRow("Align", f["align"])
        form.addRow("Motion", f["effect"])
        form.addRow("Speed", f["speed"])
        self.form = form
        self.tip = label("", "hint")
        self.tip.setWordWrap(True)
        right.addWidget(self.tip)
        right.addStretch()
        for key, w in f.items():
            if isinstance(w, QLineEdit):
                signal = w.textEdited
            elif isinstance(w, QSpinBox):
                signal = w.valueChanged
            else:
                signal = w.currentTextChanged
            signal.connect(lambda v, k=key: self.edit(k, v))
        self.status = label("Offline   ·   Drag a region or its lower right corner to adjust it.", "status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh_routes()
        previous = self.settings.value("path", "")
        if previous and Path(previous).is_file():
            try:
                self.lists = d.load(previous)
                self.path = previous
            except Exception as exc:
                self.status.setText(f"Could not restore project — {exc}")
        self.select_playlist(0)
        self.title()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.start(round(1000 / FRAMES_PER_SECOND))
        self.tick()

    def title(self):
        self.setWindowTitle(("* " if self.dirty else "") +
                            (Path(self.path).name if self.path else "Untitled") + " — L060ETX2 Writer")

    def changed(self):
        self.dirty = True
        self.title()

    def select_playlist(self, index):
        self.playlists.clear()
        self.playlists.addItems([p.name for p in self.lists])
        self.playlists.setCurrentIndex(index)
        self.list = self.lists[index]
        if self.list.daily is not None and self._has_daily_data(self.daily_snapshot):
            synced = daily_playlist.sync_pages(
                self.list.pages, self.list.daily, self.daily_snapshot, datetime.now())
            if synced:
                self.list.pages = synced
        self.refresh_pages(0)

    def refresh_pages(self, index):
        self.pages.blockSignals(True)
        self.pages.clear()
        self.pages.addItems([self.page_title(i) for i in range(len(self.list.pages))])
        self.pages.blockSignals(False)
        self.pages.setCurrentRow(index)
        if hasattr(self, "delete_page"):
            self.delete_page.setEnabled(len(self.list.pages) > 1 and self.pages.currentRow() >= 0)

    def page_title(self, i):
        p = self.list.pages[i]
        return f"{i+1:02}    {p.name}   ·   {p.seconds}s"

    def select_page(self, index):
        if index < 0:
            return
        self.page = self.list.pages[index]
        self.start = monotonic()
        self.busy = True
        self.name.setText(self.page.name)
        self.seconds.setValue(self.page.seconds)
        self.busy = False
        self.refresh_regions(0)

    def edit_page(self):
        if not self.busy:
            self.page.name = self.name.text()
            self.page.seconds = self.seconds.value()
            i = self.pages.currentRow()
            self.pages.item(i).setText(self.page_title(i))
            self.changed()

    def region_title(self, i):
        r = self.page.regions[i]
        text = r.text if r.source == "Text" else r.source
        return f"{i+1:02}    {text[:18]}   ·   {r.effect}"

    def refresh_regions(self, index):
        self.regions.blockSignals(True)
        self.regions.clear()
        self.regions.addItems([self.region_title(i) for i in range(len(self.page.regions))])
        self.regions.blockSignals(False)
        self.regions.setCurrentRow(index)

    def select_region(self, index):
        if index < 0:
            return
        self.live.setChecked(False)
        self.regions.blockSignals(True)
        self.regions.setCurrentRow(index)
        self.regions.blockSignals(False)
        self.region = self.page.regions[index]
        self.preview.index = index
        self.preview.regions = self.page.regions
        self.sync()

    def sync(self):
        self.busy = True
        r = self.region
        self.inputs["w"].setMaximum(144-r.x)
        self.inputs["h"].setMaximum(16-r.y)
        for key, w in self.inputs.items():
            value = getattr(r, key)
            if isinstance(w, QSpinBox):
                w.setValue(value)
            elif isinstance(w, QComboBox):
                w.setCurrentText(value)
            elif w.text() != value:
                w.setText(value)
        for w, source in [(self.inputs["text"], "Text"), (self.inputs["clock"], "Clock"),
                          (self.import_button, "Bitmap"), (self.online_button, "Online text")]:
            self.form.setRowVisible(w, r.source == source)
        self.import_button.setText(f"Import images…  ({len(r.frames)})")
        native_kind = d.native_effect(self.page)
        native_fade = native_kind == "F"
        self.inputs["speed"].setEnabled(r.effect != "Static" and not native_fade)
        self.form.setRowVisible(self.inputs["speed"], not native_fade)
        self.inputs["speed"].setSuffix({"Frames": " fps", "Blink": " /16 Hz",
                                        "Fade": " steps/s"}.get(r.effect, " px/s"))
        fade_tip = (f"Native sign fade-in · {d.FADE_SECONDS:.2f} s" if native_fade else
                    "This region fades in over 16 steps while other regions play.")
        up_tip = (f"Native sign scroll-up ({native_kind}) · {d.native_up_seconds(self.page):.2f} s · stops at top"
                  if native_kind and native_kind.startswith("U")
                  else "Scrolls up and stops at the top.")
        left_tip = (f"Native sign scroll-left ({native_kind}) · {d.native_left_speed(self.page):.0f} px/s"
                    if native_kind and native_kind.startswith("L")
                    else "Drag the selection to move it. Drag the corner to resize.")
        self.tip.setText({"Blink": "16 steps make one blink.", "Fade": fade_tip,
                          "Up": up_tip, "Left": left_tip,
                          "Frames": "Import a GIF or several images in playback order."}.get(
                              r.effect, "Drag the selection to move it. Drag the corner to resize."))
        self.busy = False

    def edit(self, key, value):
        if self.busy:
            return
        r = self.region
        setattr(r, key, value)
        r.w, r.h = min(144-r.x, r.w), min(16-r.y, r.h)
        if key == "effect" and value == "Frames":
            r.source = "Bitmap"
        if key == "source" and r.source != "Bitmap" and r.effect == "Frames":
            r.effect = "Static"
        self.live.setChecked(False)
        self.start = monotonic()
        i = self.regions.currentRow()
        self.regions.item(i).setText(self.region_title(i))
        self.sync()
        self.changed()

    def move(self, x, y, w, h):
        r = self.region
        r.x, r.y, r.w, r.h = x, y, w, h
        self.sync()
        self.changed()

    def configure_online(self):
        r = self.region
        dialog = OnlineDialog(self, r)
        if dialog.exec():
            r.url = dialog.url.text().strip()
            self.approved_urls.add(r.url)
            r.pattern = dialog.pattern.text()
            r.refresh = dialog.refresh.value()
            self.edit("text", dialog.fallback.text())
            self.next_poll = 0
        dialog.deleteLater()

    def import_images(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Import frames", "",
                                                "Images (*.png *.bmp *.gif *.jpg *.jpeg *.webp)")
        if paths:
            try:
                self.region.frames = d.import_frames(paths)
                self.edit("effect", "Frames" if len(self.region.frames) > 1 else "Static")
            except Exception as exc:
                QMessageBox.warning(self, "Import failed", str(exc))

    def add_list(self):
        name, ok = QInputDialog.getText(self, "New playlist", "Playlist name")
        if ok and name:
            self.lists.append(d.Playlist(name))
            self.select_playlist(len(self.lists)-1)
            self.changed()

    def rename(self):
        name, ok = QInputDialog.getText(self, "Rename playlist", "Playlist name", text=self.list.name)
        if ok and name:
            self.list.name = name
            self.playlists.setItemText(self.playlists.currentIndex(), name)
            self.changed()

    def add_page(self, copy=False):
        i = self.pages.currentRow()+1
        page = deepcopy(self.page) if copy else d.Page()
        if copy:
            page.name += " copy"
        self.list.pages.insert(i, page)
        self.refresh_pages(i)
        self.changed()

    def shift(self, delta):
        i = self.pages.currentRow()
        j = i+delta
        pages = self.list.pages
        if 0 <= j < len(pages):
            pages.insert(j, pages.pop(i))
            self.refresh_pages(j)
            self.changed()

    def add_region(self):
        self.page.regions.append(d.Region("Text", w=40))
        self.refresh_regions(len(self.page.regions)-1)
        self.changed()

    def remove(self, what):
        items, i, refresh = {
            "list": (self.lists, self.playlists.currentIndex(), self.select_playlist),
            "page": (self.list.pages, self.pages.currentRow(), self.refresh_pages),
            "region": (self.page.regions, self.regions.currentRow(), self.refresh_regions)
        }[what]
        if i < 0:
            self.status.setText(f"Select a {what} first.")
            return
        if len(items) == 1:
            self.status.setText(f"Keep at least one {what}.")
            return
        if QMessageBox.question(self, "Delete", f"Delete selected {what}?") == QMessageBox.StandardButton.Yes:
            removed = items.pop(i)
            if what == "page" and self.list.daily and daily_playlist.is_daily_page_name(removed.name):
                if removed.name not in self.list.daily.hidden_pages:
                    self.list.daily.hidden_pages.append(removed.name)
            refresh(min(i, len(items)-1))
            self.changed()

    def discard(self):
        if not self.dirty:
            return True
        buttons = QMessageBox.StandardButton
        choice = QMessageBox.question(self, "Unsaved project", "Save changes before continuing?",
                                      buttons.Save | buttons.Discard | buttons.Cancel)
        return choice == buttons.Discard or (choice == buttons.Save and self.save())

    def new(self):
        if self.discard():
            self.lists = [d.Playlist()]
            self.approved_urls.clear()
            self.path = None
            self.dirty = False
            self.settings.remove("path")
            self.select_playlist(0)
            self.title()

    def open(self):
        if not self.discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open project", "", "Playlists (*.json *.json.gz)")
        if path:
            try:
                self.lists = d.load(path)
            except Exception as exc:
                QMessageBox.warning(self, "Cannot open project", str(exc))
                return
            self.approved_urls.clear()
            self.saved(path)
            self.select_playlist(0)

    def saved(self, path):
        self.path = path
        self.settings.setValue("path", path)
        self.dirty = False
        self.title()

    def save(self, choose=False):
        path = self.path
        if choose or not path:
            path, fmt = QFileDialog.getSaveFileName(self, "Save project", path or "",
                                                    "JSON (*.json);;Compressed JSON (*.json.gz)")
            if not path:
                return False
            if not path.lower().endswith((".json", ".json.gz")):
                path += ".json.gz" if "gz" in fmt else ".json"
        try:
            d.save(path, self.lists)
        except Exception as exc:
            QMessageBox.warning(self, "Cannot save project", str(exc))
            return False
        self.saved(path)
        return True

    def open_live7(self):
        if self.live7 is None:
            self.live7 = Live7Editor(self)
        self.live7.showNormal()
        self.live7.raise_()
        self.live7.activateWindow()

    def connections(self):
        dlg = Connections(self, self.cfg)
        if dlg.exec():
            self.cfg = dlg.cfg
            self.settings.setValue("connections", json.dumps(asdict(self.cfg)))
            self.refresh_routes()

    def daily_setup(self):
        config = deepcopy(self.list.daily) if self.list.daily else daily_model.default_daily_config()
        self.hkfeeds.update(config)
        dialog = DailySetupDialog(self, config, self._route_options,
                                  self._stop_options, self._direction_options)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.list.daily = dialog.config
            synced = daily_playlist.sync_pages(
                self.list.pages, self.list.daily, self.daily_snapshot, datetime.now(),
                apply_section_settings=True)
            if synced:
                self.list.pages = synced
            self.refresh_pages(min(max(self.pages.currentRow(), 0), len(self.list.pages) - 1))
            self.changed()
        dialog.deleteLater()

    def _route_options(self):
        provider = getattr(self, "hkfeeds", None)
        if provider:
            return sorted(set(provider.routes()) | {"31M", "35A", "36B", "40P", "935"})
        config = self.list.daily or daily_model.default_daily_config()
        routes = {route for window in config.windows for route in window.suggested_routes}
        routes.update(item.route_id for item in config.all_day)
        routes.update(("31M", "35A", "36B", "40P", "935"))
        return sorted(routes)

    def _stop_options(self, route_id):
        provider = getattr(self, "hkfeeds", None)
        return provider.stops(route_id) if provider else []

    def _direction_options(self, route_id, stop_id):
        provider = getattr(self, "hkfeeds", None)
        return provider.directions(route_id, stop_id) if provider else []

    def _output_parts(self):
        c = self.cfg
        parts = []
        if c.usb:
            parts.append(c.device)
        if c.udp:
            parts.append(f"UDP out ({c.udp_protocol})   {c.host}:{c.port}")
        return parts

    def refresh_routes(self):
        c = self.cfg
        outputs = self._output_parts()
        if self.forward_only:
            out = "   /   ".join(outputs) or "No output"
            self.routes.setText(
                f"LuxLite forwarding only   /   UDP in {c.bind}:{c.incoming}   /   "
                f"{out}   /   Sign {c.address}")
            return
        parts = [f"144 × 16   /   Sign {c.address}   /   {c.baud} baud", *outputs]
        if c.listen:
            parts.append(f"LuxLite in   {c.bind}:{c.incoming}")
        self.routes.setText("      ·      ".join(parts))

    def toggle(self):
        if self.player:
            self.player.stop.set()
            self.connect_btn.setEnabled(False)
        else:
            self.player = Player(self.cfg)
            self.player.online = self.snapshot
            self.player.start()
            self.connect_btn.setText("Disconnect")
            self.configure.setEnabled(False)

    def toggle_luxlite_forwarding(self):
        if self.forward_only:
            if self.player:
                self.player.stop.set()
            self.luxlite_btn.setEnabled(False)
            return
        if self.player:
            self.player.stop.set()
            self.player.join(1)
            if self.player.is_alive():
                QMessageBox.warning(self, "Still disconnecting",
                                    "Wait for the current output connection to close, then try again.")
                return
            self.player = None
        cfg = deepcopy(self.cfg)
        if not (cfg.usb or cfg.udp):
            QMessageBox.warning(self, "Check connections",
                                "Enable USB serial or UDP output before starting LuxLite forwarding.")
            return
        cfg.listen = True
        self.forward_only = True
        self.daily_mode = False
        self.daily_pages = []
        self.playing_regions = []
        self.feeds.update([])
        self.hkfeeds.close()
        self.player = Player(cfg)
        self.player.start()
        self.refresh_routes()
        self.connect_btn.setEnabled(False)
        self.connect_btn.setText("Connect")
        self.configure.setEnabled(False)
        for control in (self.play_btn, self.clear_btn, self.hold_btn):
            control.setEnabled(False)
        self.luxlite_btn.setText("Stop LuxLite")
        self.live.setChecked(False)
        out = " · ".join(self._output_parts())
        self.status.setText(f"LuxLite forwarding only   ·   {out}")

    def send(self, action):
        if self.forward_only and action != "release":
            self.status.setText("LuxLite-only mode is forwarding incoming UDP programs.")
            return
        if not self.player:
            self.toggle()
        value = None
        if action == "play":
            playlist = deepcopy(self.list)
            self.daily_mode = playlist.daily is not None
            self.daily_playlist_id = id(self.list) if self.daily_mode else None
            if self.daily_mode:
                synced = daily_playlist.sync_pages(
                    playlist.pages, playlist.daily, self.daily_snapshot, datetime.now())
                if synced:
                    playlist.pages = synced
                    if synced != self.list.pages:
                        current_name = self.page.name
                        self.list.pages = deepcopy(synced)
                        target = next((i for i, p in enumerate(self.list.pages) if p.name == current_name),
                                      min(max(self.pages.currentRow(), 0), len(self.list.pages) - 1))
                        self.refresh_pages(target)
                self.daily_pages = deepcopy(playlist.pages)
            else:
                self.daily_pages = []
            start_index = max(0, min(self.pages.currentRow(), len(playlist.pages) - 1))
            value = playlist, start_index
            self.playing_regions = [r for p in value[0].pages for r in p.regions
                                    if r.source == "Online text"]
            self.approved_urls.update(r.url for r in self.playing_regions)
        elif action != "release":
            self.daily_mode = False
            self.daily_playlist_id = None
            self.daily_pages = []
            self.playing_regions = []
        self.next_poll = 0
        if action == "hold":
            value = self.editor_frame()
        self.player.actions.put((action, value))
        if not self.forward_only:
            self.live.setChecked(True)

    def editor_frame(self):
        return d.render(self.page, (monotonic()-self.start) % self.page.seconds, online=self.snapshot)

    def tick(self):
        image = None
        override = False
        if self.player:
            if not self.player.is_alive():
                self.status.setText(self.player.error or "Disconnected   ·   Sign retains its last program.")
                self.player = None
                self.daily_mode = False
                self.daily_playlist_id = None
                self.daily_pages = []
                self.playing_regions = []
                self.connect_btn.setEnabled(True)
                self.connect_btn.setText("Connect")
                self.configure.setEnabled(True)
                self.forward_only = False
                self.refresh_routes()
                self.luxlite_btn.setEnabled(True)
                self.luxlite_btn.setText("LuxLite only")
                for control in (self.play_btn, self.clear_btn, self.hold_btn):
                    control.setEnabled(True)
                self.live.setChecked(False)
            else:
                message, image, override = self.player.state
                self.status.setText(message)
        if monotonic() >= self.next_poll:
            self.next_poll = monotonic() + .2
            if not self.forward_only:
                preview = [r for r in self.page.regions if r.url in self.approved_urls]
                self.snapshot = self.feeds.update(self.playing_regions + preview)
                if self.list.daily:
                    live = self.hkfeeds.update(self.list.daily)
                    self.daily_snapshot = daily_playlist.DailySnapshot(
                        arrivals=live["arrivals"],
                        weather=live["weather"],
                        weather_icon=live.get("weather_icon", ""),
                        weather_icon_code=live.get("weather_icon_code"),
                        weather_warnings=live.get("weather_warnings", []),
                        forecast=live.get("forecast", ""),
                        aqhi=live.get("aqhi", ""),
                        holiday=live.get("holiday", ""),
                        headlines=live["headlines"],
                        event_titles=live["calendar"],
                        fallbacks=self._daily_fallbacks(live["errors"], self.list.daily),
                    )
            if self.player:
                self.player.online = self.snapshot
            if self.region.source == "Online text":
                key = self.region.url, self.region.pattern
                status = self.feeds.status(key, self.snapshot)
                self.tip.setText(status[:85])
            self._refresh_daily_pages()
        self.release.setEnabled(override)
        self.live.setEnabled(bool(self.player) and not self.forward_only)
        # A remote LuxLite program is the sign's current output, even when the
        # local-output checkbox was not enabled before the takeover arrived.
        output = image is not None and (self.live.isChecked() or override)
        self.mode.setText("LOCAL OUTPUT" if output else "PAGE PREVIEW")
        photo = image if output else self.editor_frame()
        regions = None if output else self.page.regions
        self.preview.photo = photo
        self.preview.regions = regions
        overlay_key = None
        if regions:
            r = regions[self.preview.index]
            overlay_key = (self.preview.index, r.x, r.y, r.w, r.h)
        frame_key = (photo.tobytes() if photo is not None else None, overlay_key,
                     self.preview.width(), self.preview.height())
        if frame_key != self.preview._last_frame_key:
            self.preview._last_frame_key = frame_key
            self.preview.update()

    @staticmethod
    def _has_daily_data(snapshot, config=None):
        if (snapshot.arrivals
                or snapshot.weather
                or snapshot.weather_warnings
                or snapshot.forecast
                or snapshot.aqhi
                or snapshot.holiday
                or snapshot.headlines
                or snapshot.event_titles
                or snapshot.fallbacks):
            return True
        if config is not None:
            enabled = set(getattr(config, "enabled_sections", ()))
            if enabled & {"clock", "lunar", "greeting", "reminder", "countdown"}:
                return True
            if "calendar" in enabled and getattr(config, "calendar_ics", ""):
                return True
        return False

    def _refresh_daily_pages(self):
        if (not self.list.daily or self.busy
                or not self._has_daily_data(self.daily_snapshot, self.list.daily)
                or getattr(self.preview, "drag", None) is not None
                or self.name.hasFocus()
                or self.inputs["text"].hasFocus()):
            return
        now = datetime.now()
        sync_key = (
            id(self.list),
            now.strftime("%Y-%m-%d %H:%M"),
            self.daily_snapshot,
            repr(self.list.daily),
        )
        playing_this_daily = (self.daily_mode and self.player
                              and self.daily_playlist_id == id(self.list))
        if sync_key == self._last_daily_sync_key and not (playing_this_daily and self.list.pages != self.daily_pages):
            return
        pages = daily_playlist.sync_pages(
            self.list.pages, self.list.daily, self.daily_snapshot, now)
        if not pages:
            return
        self._last_daily_sync_key = sync_key
        if pages != self.list.pages:
            current_name = self.page.name
            current_region = self.regions.currentRow()
            same_structure = (
                [(p.name, tuple(r.source for r in p.regions)) for p in pages]
                == [(p.name, tuple(r.source for r in p.regions)) for p in self.list.pages]
            )
            if same_structure:
                for page_idx, (dst, src) in enumerate(zip(self.list.pages, pages)):
                    dst.seconds = src.seconds
                    for dst_r, src_r in zip(dst.regions, src.regions):
                        dst_r.text = src_r.text
                        dst_r.frames = list(src_r.frames)
                        dst_r.x = src_r.x
                        dst_r.y = src_r.y
                        dst_r.w = src_r.w
                        dst_r.h = src_r.h
                        dst_r.align = src_r.align
                        dst_r.effect = src_r.effect
                        dst_r.speed = src_r.speed
                    p_item = self.pages.item(page_idx)
                    if p_item:
                        p_item.setText(f"{dst.name}   ·   {dst.seconds} s")
                self.busy = True
                self.seconds.setValue(self.page.seconds)
                cur_row = self.regions.currentRow()
                if cur_row >= 0 and self.region.source == "Text":
                    if self.inputs["text"].text() != self.region.text:
                        self.inputs["text"].setText(self.region.text)
                self.busy = False
                if cur_row >= 0:
                    item = self.regions.item(cur_row)
                    if item:
                        item.setText(self.region_title(cur_row))
            else:
                self.list.pages = pages
                target = next((i for i, p in enumerate(pages) if p.name == current_name),
                              min(max(self.pages.currentRow(), 0), len(pages) - 1))
                self.refresh_pages(target)
                if 0 <= current_region < len(self.page.regions):
                    self.refresh_regions(current_region)
        if playing_this_daily and pages != self.daily_pages:
            self.daily_pages = deepcopy(pages)
            self.player.actions.put(("refresh", deepcopy(pages)))

    @staticmethod
    def _daily_fallbacks(errors, config):
        values = {}
        if "weather" in errors:
            values["weather"] = "HKO unavailable"
        if "news" in errors and "news_zh" in errors:
            values["headline"] = "RTHK unavailable"
        all_selections = [*config.all_day, *(item for window in config.windows for item in window.selections)]
        for item in all_selections:
            key = f"eta:{item.route_id}:{item.stop_id}:{item.direction_id}"
            if key in errors:
                values[f"bus:{item.route_id}:{item.stop_id}:{item.direction_id}"] = \
                    f"{item.route_id} ETA unavailable"
        return values

    def closeEvent(self, event):
        if not self.discard():
            event.ignore()
            return
        if self.live7 and not self.live7.close():
            event.ignore()
            return
        if self.player:
            self.player.stop.set()
            self.player.join(2.2)
        self.feeds.update([])
        self.hkfeeds.close()
        event.accept()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--play", action="store_true", help="Start playing the loaded playlist on launch.")
    parser.add_argument("--live7", action="store_true", help="Open the Live7 editor on launch.")
    parser.add_argument("--live7-play", action="store_true", help="Open Live7 and start output to the board on launch.")
    args, qt_args = parser.parse_known_args()
    app = QApplication([sys.argv[0], *qt_args])
    app.setStyle("Fusion")
    window = Window()
    window.show()
    if args.play:
        window.send("play")
    if args.live7 or args.live7_play:
        window.open_live7()
        if args.live7_play and window.live7:
            window.live7.start_output()
    sys.exit(app.exec())
