"""Separate non-modal Live7 workspace for the desktop writer."""
from copy import deepcopy
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QWidget, QDialog, QLineEdit, QHBoxLayout, QVBoxLayout, QFormLayout,
    QListWidget, QMessageBox, QFileDialog, QCheckBox, QInputDialog, QSpinBox,
)

import display
import hanover_dm
import live7
import live7_content as content
from editor_widgets import Preview, button, combo, label, panel, row, spin


class BoardDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Live7 board")
        self.resize(640, 520)
        self.settings = parent.settings
        self.worker = None
        self.scan_stop = None
        self.scan_results = None
        self.scanning = False
        outer = QVBoxLayout(self)
        self.controls = QWidget()
        outer.addWidget(self.controls)
        box = QVBoxLayout(self.controls)
        box.addWidget(label("RHX8-Q2C   /   TCP 25622"))
        form = QFormLayout()
        self.host = QLineEdit(self.settings.value("live7/ip", "192.168.47.1"))
        self.key = QLineEdit(self.settings.value("live7/key", ""))
        self.key.setPlaceholderText("Choose the 16-byte pairing.bin for this board")
        self.autoreconnect = QCheckBox("Auto-reconnect when disconnected")
        self.autoreconnect.setChecked(
            str(self.settings.value("live7/autoreconnect", "true")).strip().lower() not in ("false", "0", "no")
        )
        try:
            saved_cooldown = max(1, min(3600, int(self.settings.value("live7/reconnect_cooldown", 5))))
        except (TypeError, ValueError):
            saved_cooldown = 5
        self.reconnect_cooldown = spin(1, 3600, saved_cooldown, " s")
        self.reconnect_cooldown.setEnabled(self.autoreconnect.isChecked())
        self.autoreconnect.toggled.connect(self.reconnect_cooldown.setEnabled)
        form.addRow("Board IP", row(self.host, button("Scan", self.scan)))
        form.addRow("Pairing file", row(self.key, button("Browse…", self.browse)))
        form.addRow("", self.autoreconnect)
        form.addRow("Reconnect cooldown", self.reconnect_cooldown)
        box.addLayout(form)
        box.addLayout(row(button("Join router once…", lambda: self.run("join")),
                          button("Release to stock", lambda: self.run("release")), None))
        box.addSpacing(12)
        box.addWidget(label("STOCK D9   /   STREAMING STOPPED"))
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Blank uses the controller’s default password")
        self.password.setMaxLength(19)
        self.level = spin(1, 16, 12)
        self.hz = spin(60, 10000, 584, " Hz")
        form = QFormLayout()
        form.addRow("Password", self.password)
        form.addRow("Brightness", row(self.level, button("Apply", lambda: self.run("brightness", self.level.value())),
                                      button("Factory schedule", lambda: self.run("brightness"))))
        form.addRow("Refresh", row(self.hz, button("Read", lambda: self.run("query")),
                                   button("Apply in RAM", lambda: self.run("refresh", self.hz.value()))))
        form.addRow("Flash", row(button("Save current Hz…", lambda: self.run("save")),
                                 button("Reset to auto…", lambda: self.run("reset"))))
        box.addLayout(form)
        box.addWidget(label("Brightness changes restart the display and reset temporary refresh.", "hint"))
        self.status = label("Keep other board clients closed.", "status")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.done_button = button("Done", self.accept, True)
        outer.addLayout(row(None, self.done_button))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Pairing file", "", "Pairing key (*.bin);;All files (*)")
        if path:
            self.key.setText(path)

    def run(self, operation, value=None):
        confirm = {"join": "Restart the board to join its configured router once?",
                   "save": "Write the board’s current refresh rate to flash?",
                   "reset": "Reset the saved refresh rate in flash to automatic?"}
        if operation in confirm and QMessageBox.question(self, "Live7 board", confirm[operation]) != QMessageBox.StandardButton.Yes:
            return
        self.worker = live7.Output(self.host.text().strip(), self.key.text().strip(), operation,
                                   password=self.password.text(), value=value)
        self.controls.setEnabled(False)
        self.done_button.setEnabled(False)
        self.status.setText("Connecting…")
        self.worker.start()
        self.timer.start(80)

    def scan(self):
        hint = self.host.text().strip()
        self.scan_stop = Event()
        self.scan_results = []
        self.scanning = True
        def work():
            self.scan_results = live7.scan_network(hint, stop=self.scan_stop)
        self.worker = Thread(target=work, daemon=True)
        self.controls.setEnabled(False)
        self.done_button.setEnabled(False)
        self.status.setText(f"Scanning ARP and local network(s) for TCP {live7.PORT}…")
        self.worker.start()
        self.timer.start(80)

    def poll(self):
        if not self.worker.is_alive():
            if self.scanning:
                found = self.scan_results or []
                self.scanning = False
                self.scan_stop = None
                self.worker = None
                self.controls.setEnabled(True)
                self.done_button.setEnabled(True)
                self.timer.stop()
                if not found:
                    self.status.setText(f"No board found on TCP {live7.PORT}.")
                elif len(found) == 1:
                    self.host.setText(found[0])
                    self.status.setText(f"Found {found[0]} on TCP {live7.PORT}.")
                else:
                    chosen, ok = QInputDialog.getItem(self, "Select board",
                                                      f"Found on TCP {live7.PORT}", found, 0, False)
                    if ok:
                        self.host.setText(chosen)
                        self.status.setText(f"Selected {chosen} on TCP {live7.PORT}.")
                    else:
                        self.status.setText(f"Found {len(found)} boards on TCP {live7.PORT}.")
                return
            self.status.setText(self.worker.status)
            self.worker = None
            self.controls.setEnabled(True)
            self.done_button.setEnabled(True)
            self.timer.stop()

    def done(self, result):
        if self.worker:
            if self.scanning and self.scan_stop:
                self.scan_stop.set()
                self.status.setText("Cancelling scan…")
            return
        if result == QDialog.DialogCode.Accepted:
            self.settings.setValue("live7/ip", self.host.text().strip())
            self.settings.setValue("live7/key", self.key.text().strip())
            self.settings.setValue("live7/autoreconnect", self.autoreconnect.isChecked())
            self.settings.setValue("live7/reconnect_cooldown", self.reconnect_cooldown.value())
        self.password.clear()
        super().done(result)


class HanoverDialog(QDialog):
    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.setWindowTitle("Hanover DM UDP input")
        self.setMinimumWidth(420)
        self.cfg = cfg
        outer = QVBoxLayout(self)
        outer.addWidget(label("FLIPPYANDROID DM HANOVER   /   UDP → LIVE7"))
        form = QFormLayout()
        self.bind = combo(["0.0.0.0", "127.0.0.1"])
        self.bind.setEditable(True)
        self.bind.setCurrentText(cfg.bind)
        self.port = spin(1, 65535, cfg.port)
        self.address = combo(["Any"] + [str(i) for i in range(15)])
        self.address.setCurrentText("Any" if cfg.address is None else str(cfg.address))
        self.width_spin = spin(1, 240, cfg.width, " px")
        self.height_spin = spin(1, 32, cfg.height, " px")
        self.only_128x32 = QCheckBox("Only accept 128 × 32 data (512 bytes)")
        self.only_128x32.setChecked(cfg.only_128x32)
        self.only_128x32.toggled.connect(self._sync_size_controls)
        self.listen = QCheckBox("Allow Hanover DM UDP overrides while playing on board")
        self.listen.setChecked(cfg.listen)
        self.color = combo(live7.COLORS)
        self.color.setCurrentText(cfg.color)
        self.fit = combo(hanover_dm.FIT_MODES)
        self.fit.setCurrentText(cfg.fit)
        form.addRow("Listen on", self.bind)
        form.addRow("UDP port", self.port)
        form.addRow("Sign address", self.address)
        form.addRow("", self.only_128x32)
        form.addRow("", self.listen)
        form.addRow("Sign size", row(self.width_spin, label("×"), self.height_spin))
        form.addRow("Colour", self.color)
        form.addRow("Fit to 128 × 32", self.fit)
        self._sync_size_controls(cfg.only_128x32)
        outer.addLayout(form)
        hint = label("Set FlippyAndroid Data Manager to Hanover over UDP (default port 1386). Supports HEX_GRAPHICS ('1'), ESCAPED_BINARY ('E' full & dot-delta), CLEAR and TEST.", "hint")
        hint.setWordWrap(True)
        outer.addWidget(hint)
        outer.addLayout(row(None, button("Cancel", self.reject), button("Save", self.accept, True)))

    def _sync_size_controls(self, checked):
        if checked:
            self.width_spin.setValue(128)
            self.height_spin.setValue(32)
        self.width_spin.setEnabled(not checked)
        self.height_spin.setEnabled(not checked)
        self.fit.setEnabled(not checked)

    def accept(self):
        addr_text = self.address.currentText().strip()
        address = None if addr_text == "Any" else int(addr_text)
        bind = self.bind.currentText().strip() or "0.0.0.0"
        only_128x32 = self.only_128x32.isChecked()
        self.cfg = hanover_dm.Settings(
            bind=bind,
            port=self.port.value(),
            address=address,
            width=128 if only_128x32 else self.width_spin.value(),
            height=32 if only_128x32 else self.height_spin.value(),
            only_128x32=only_128x32,
            listen=self.listen.isChecked(),
            color=self.color.currentText(),
            fit="Center" if only_128x32 else self.fit.currentText(),
        )
        super().accept()


class Live7Editor(QWidget):
    def __init__(self, main):
        super().__init__(main, Qt.WindowType.Window)
        self.setObjectName("main")
        self.resize(1110, 800)
        self.main, self.settings = main, main.settings
        self.worker = self.hanover = self.path = self.playing = None
        self.hanover_only = False
        self.hanover_released_packets = 0
        self.hanover_error = ""
        self.v3_cache_key = None
        self.v3_cache_payload = None
        self.v3_cache_at = 0.0
        self.syncing = self.dirty = False
        self.pages = content.demo()
        self.offset = 0
        self.last_strip = None
        self.started = self.last = monotonic()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        self.files = QWidget()
        files = row(button("New", self.new), button("Open", self.open), button("Save", self.save),
                    button("Save as", lambda: self.save(True)), button("Hanover DM…", self.configure_hanover),
                    button("Board…", self.board))
        files.setContentsMargins(0, 0, 0, 0)
        self.files.setLayout(files)
        outer.addLayout(row(label("Live7", "title"), label("128 × 32   /   SEVEN COLOURS"), None, self.files))
        self.preview = Preview(128, 32)
        self.preview.picked.connect(self.select_region)
        self.preview.moved.connect(self.move_region)
        outer.addWidget(self.preview, 2)
        self.caption = label("PAGE PREVIEW")
        self.pause = QCheckBox("Pause ticker")
        self.pause.toggled.connect(self._sync_page_timing)
        self.loop = button("Preview loop", self.preview_loop)
        self.hanover_btn = button("Hanover DM", self.start_hanover)
        self.release_btn = button("Release UDP", self.release_hanover)
        self.release_btn.setEnabled(False)
        self.send_once_btn = button("Send once", self.send_once)
        self.play = button("Play on board", self.start_output, True)
        self.stop = button("Stop", self.stop_output)
        self.stop.setEnabled(False)
        outer.addLayout(row(self.caption, None, self.pause, self.loop, self.hanover_btn,
                            self.release_btn, self.send_once_btn, self.play, self.stop))
        self.editor = QWidget()
        columns = QHBoxLayout(self.editor)
        columns.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.editor, 3)
        pages = panel(columns, 10)
        pages.addWidget(label("PAGES"))
        self.page_list = QListWidget()
        self.page_list.currentRowChanged.connect(self.select_page)
        pages.addWidget(self.page_list)
        pages.addLayout(row(button("+ Page", self.add_page), button("Copy", lambda: self.add_page(True)),
                            button("Delete", self.delete_page), button("↑", lambda: self.shift(-1)),
                            button("↓", lambda: self.shift(1))))
        self.name = QLineEdit()
        self.seconds = spin(1, 86400, suffix=" s")
        self.name.textEdited.connect(self.edit_page)
        self.seconds.valueChanged.connect(self.edit_page)
        pages.addLayout(row(self.name, self.seconds))
        self.auto_scroll_seconds = QCheckBox("Auto page time (scroll off-screen)")
        self.auto_scroll_seconds.setToolTip(
            "Automatically set page duration to how long Left/Right scrolling or ticker text takes to scroll off-screen."
        )
        self.auto_scroll_seconds.toggled.connect(self.edit_page)
        pages.addWidget(self.auto_scroll_seconds)
        pages.addWidget(label("REGIONS"))
        self.region_list = QListWidget()
        self.region_list.currentRowChanged.connect(self.select_region)
        pages.addWidget(self.region_list)
        pages.addLayout(row(button("+ Region", self.add_region), button("Delete", self.delete_region)))
        props = panel(columns, 12)
        props.addWidget(label("REGION PROPERTIES"))
        self.form = QFormLayout()
        props.addLayout(self.form)
        self.inputs = dict(source=combo(content.SOURCES), text=QLineEdit(), clock=QLineEdit(),
                           daily_filter=combo(content.DAILY_FILTERS), daily_index=spin(0, 99, 0),
                           pattern=QLineEdit(),
                           color=combo(live7.COLORS), align=combo(display.ALIGN),
                           effect=combo(content.EFFECTS), speed=spin(1, 120, 16, " px/s"),
                           x=spin(0, 127), y=spin(0, 31), w=spin(1, 128), h=spin(1, 32))
        f = self.inputs
        f["daily_index"].setSpecialValueText("Cycle all")
        f["daily_index"].setToolTip("0 cycles through all items; 1 = first item, 2 = second item, etc.")
        f["text"].setMaxLength(1024)
        f["clock"].setMaxLength(64)
        f["pattern"].setMaxLength(1024)
        f["pattern"].setPlaceholderText("{text} (optional Live7 format)")
        self.image_button = button("Import image…", self.import_image)
        self.form.addRow("Content", f["source"])
        self.form.addRow("Daily item", f["daily_filter"])
        self.form.addRow("Item #", f["daily_index"])
        self.form.addRow("Format", f["pattern"])
        self.form.addRow("Text", f["text"])
        self.form.addRow("Time format", f["clock"])
        self.form.addRow("Image", self.image_button)
        self.form.addRow("Colour", f["color"])
        self.form.addRow("Align", f["align"])
        self.form.addRow("Motion", f["effect"])
        self.form.addRow("Speed", f["speed"])
        self.form.addRow("Position", row(label("X"), f["x"], label("Y"), f["y"]))
        self.form.addRow("Size", row(label("W"), f["w"], label("H"), f["h"]))
        self.daily_hint = label("", "hint")
        self.daily_hint.setWordWrap(True)
        props.addWidget(self.daily_hint)
        props.addStretch()
        for key, widget in f.items():
            if isinstance(widget, QLineEdit):
                signal = widget.textEdited
            elif isinstance(widget, QSpinBox):
                signal = widget.valueChanged
            else:
                signal = widget.currentTextChanged
            signal.connect(lambda value, k=key: self.edit_region(k, value))
        ticker = panel(columns, 11)
        ticker.addWidget(label("DISPLAY MODE   /   TICKER"))
        self.ticker = combo(content.TICKERS)
        self.message = QLineEdit()
        self.message.setMaxLength(4096)
        self.color = combo(live7.COLORS)
        self.scans = spin(0, 255)
        self.scans.setSpecialValueText("Paused")
        self.ticker.currentTextChanged.connect(self.edit_ticker)
        self.message.textEdited.connect(self.edit_ticker)
        self.color.currentTextChanged.connect(self.edit_ticker)
        self.scans.valueChanged.connect(self.edit_ticker)
        form = QFormLayout()
        form.addRow("Source", self.ticker)
        form.addRow("Text", self.message)
        form.addRow("Colour", self.color)
        form.addRow("Scans / px", self.scans)
        ticker.addLayout(form)
        self.full_frame_button = button("Use full frame (128 × 32)", self.fit_full_frame)
        ticker.addWidget(self.full_frame_button)
        self.speed = label("", "hint")
        self.speed.setWordWrap(True)
        ticker.addWidget(self.speed)
        hint = label("Set ticker Source to Off for full 128 × 32 mode. Drag regions or resize from the lower right; enabling the ticker fits regions into the top half.", "hint")
        hint.setWordWrap(True)
        ticker.addWidget(hint)
        ticker.addStretch()
        self.status = label("Offline   ·   Use Board to choose the IP and pairing file.", "status")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        previous = self.settings.value("live7/path", "")
        if previous and Path(previous).is_file():
            try:
                self.pages = content.load(previous)
                self.path = Path(previous)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                self.status.setText(f"Could not restore Live7 project — {error}")
        self.refresh_pages(0)
        self.title()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)

    def showEvent(self, event):
        self.timer.start(33)
        self.tick()
        super().showEvent(event)

    def title(self):
        self.setWindowTitle(("* " if self.dirty else "") + (self.path.name if self.path else "Untitled") + " — Live7")

    def changed(self):
        self.dirty = True
        self.title()

    def board(self):
        dialog = BoardDialog(self)
        dialog.exec()
        dialog.deleteLater()
        self.status.setText(f"Offline   ·   {self.settings.value('live7/ip', '192.168.47.1')}   ·   TCP 25622")

    def discard(self):
        if not self.dirty:
            return True
        b = QMessageBox.StandardButton
        answer = QMessageBox.question(self, "Live7", "Save changes to the Live7 project?",
                                      b.Save | b.Discard | b.Cancel)
        return answer == b.Discard or (answer == b.Save and self.save())

    def new(self):
        if self.discard():
            self.pages, self.path, self.dirty = content.demo(), None, False
            self.refresh_pages(0)
            self.title()

    def open(self):
        if not self.discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open Live7 project", "", "Live7 (*.json)")
        if path:
            try:
                self.pages = content.load(path)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                QMessageBox.warning(self, "Cannot open Live7 project", str(error))
                return
            self.path, self.dirty = Path(path), False
            self.settings.setValue("live7/path", str(self.path))
            self.refresh_pages(0)
            self.title()

    def save(self, choose=False):
        path = self.path
        if choose or not path:
            name, _ = QFileDialog.getSaveFileName(self, "Save Live7 project", str(path or ""), "Live7 (*.live7.json)")
            if not name:
                return False
            path = Path(name if name.lower().endswith(".json") else name + ".live7.json")
        try:
            content.save(path, self.pages)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Cannot save Live7 project", str(error))
            return False
        self.path, self.dirty = path, False
        self.settings.setValue("live7/path", str(self.path))
        self.title()
        return True

    def _effective_page_seconds(self, page):
        playlist = self.main.list
        daily = list(playlist.pages) if playlist.daily else []
        headlines = self.main.daily_snapshot.headlines if playlist.daily else []
        snap = self.main.daily_snapshot if playlist.daily else None
        hz = self.worker.hz if self.worker and self.worker.hz else 584
        return content.page_seconds(
            page, daily=daily, headlines=headlines,
            snapshot=snap, daily_config=playlist.daily,
            hz=hz, paused=self.pause.isChecked(),
        )

    def _sync_page_timing(self):
        if not hasattr(self, "page") or self.page is None:
            return
        p = self.page
        can_auto = content.has_horizontal_scroll(p)
        use_auto = can_auto and p.auto_scroll_seconds
        was_syncing = self.syncing
        self.syncing = True
        self.auto_scroll_seconds.setVisible(can_auto)
        self.auto_scroll_seconds.setChecked(p.auto_scroll_seconds)
        self.seconds.setEnabled(not use_auto)
        self.seconds.setValue(self._effective_page_seconds(p) if use_auto else p.seconds)
        self.syncing = was_syncing
        item = self.page_list.currentItem()
        if item is not None:
            item.setText(self.page_title(p))

    def page_title(self, page):
        if page.auto_scroll_seconds and content.has_horizontal_scroll(page):
            return f"{page.name}   ·   {self._effective_page_seconds(page)}s (auto)"
        return f"{page.name}   ·   {page.seconds}s"

    def refresh_pages(self, index):
        self.page_list.clear()
        self.page_list.addItems([self.page_title(p) for p in self.pages])
        self.page_list.setCurrentRow(index)

    def select_page(self, index):
        if index < 0:
            return
        self.started = monotonic()
        self.last_strip = None
        self.page = p = self.pages[index]
        self.syncing = True
        self.name.setText(p.name)
        self.seconds.setValue(p.seconds)
        self.auto_scroll_seconds.setChecked(p.auto_scroll_seconds)
        self.ticker.setCurrentText(p.ticker)
        self.message.setText(p.message)
        self.color.setCurrentText(p.color)
        self.scans.setValue(p.scans)
        self.syncing = False
        self.ticker_controls()
        self.refresh_regions(0)
        self._sync_page_timing()

    def edit_page(self):
        if not self.syncing:
            self.page.name = self.name.text()
            self.page.auto_scroll_seconds = self.auto_scroll_seconds.isChecked()
            if self.seconds.isEnabled():
                self.page.seconds = self.seconds.value()
            if self.page.auto_scroll_seconds and content.has_horizontal_scroll(self.page):
                self.started = monotonic()
            self._sync_page_timing()
            self.changed()

    def add_page(self, copy=False):
        if copy:
            page = deepcopy(self.page)
        else:
            layout, ok = QInputDialog.getItem(self, "Add Live7 page", "Layout",
                                               ["Full frame", "Two rows", "Top + ticker", "Daily + headlines"], 0, False)
            if not ok:
                return
            page = content.Page(layout)
            if layout == "Full frame":
                page.regions[0].h = 32
            elif layout == "Two rows":
                page.regions.append(content.Region(y=16, color="Yellow"))
            elif layout == "Top + ticker":
                page.ticker = "Text"
            else:
                page.regions[0].source = "Daily"
                page.ticker = "Headlines"
        index = self.page_list.currentRow()+1
        self.pages.insert(index, page)
        self.refresh_pages(index)
        self.changed()

    def shift(self, delta):
        index = self.page_list.currentRow()
        if 0 <= index+delta < len(self.pages):
            self.pages.insert(index+delta, self.pages.pop(index))
            self.refresh_pages(index+delta)
            self.changed()

    def delete_page(self):
        if len(self.pages) > 1:
            i = self.page_list.currentRow()
            del self.pages[i]
            self.refresh_pages(min(i, len(self.pages)-1))
            self.changed()

    def ticker_controls(self):
        self.message.setEnabled(self.page.ticker == "Text")
        self.color.setEnabled(self.page.ticker != "Off")
        self.scans.setEnabled(self.page.ticker != "Off")
        self.full_frame_button.setEnabled(self.page.ticker == "Off")
        self.preview.edit_height = self.page.height

    def fit_full_frame(self):
        if self.page.ticker != "Off":
            return
        self.move_region(0, 0, 128, 32)

    def edit_ticker(self):
        if self.syncing:
            return
        p = self.page
        p.ticker, p.message = self.ticker.currentText(), self.message.text()
        p.color, p.scans = self.color.currentText(), self.scans.value()
        self.ticker_controls()
        if p.height == 16 and any(r.y+r.h > 16 for r in p.regions):
            for r in p.regions:
                bottom = (r.y+r.h+1)//2
                r.y //= 2
                r.h = bottom-r.y
            self.refresh_regions(self.region_list.currentRow())
        else:
            self.sync_region()
        self._sync_page_timing()
        self.changed()

    def region_title(self, r):
        if r.source == "Daily" and r.daily_filter != "All":
            pin = f" #{r.daily_index}" if r.daily_index > 0 else ""
            name = f"Daily ({r.daily_filter}{pin})"
        else:
            name = r.source
        motion = f"   ·   {r.effect}" if r.effect != "Static" else ""
        return f"{name}{motion}   ·   {r.w} × {r.h}   ·   {r.x}, {r.y}"

    def refresh_regions(self, index):
        self.region_list.clear()
        self.region_list.addItems([self.region_title(r) for r in self.page.regions])
        self.region_list.setCurrentRow(index)

    def select_region(self, index):
        if index < 0:
            return
        self.region_list.setCurrentRow(index)
        self.preview.regions = self.page.regions
        self.preview.index = index
        self.region = self.page.regions[index]
        self.sync_region()

    def sync_region(self):
        self.syncing = True
        f, r = self.inputs, self.region
        for k, limit in (("x", 128-r.w), ("y", self.page.height-r.h),
                         ("w", 128-r.x), ("h", self.page.height-r.y)):
            f[k].setMaximum(limit)
            f[k].setValue(getattr(r, k))
        for k in ("source", "daily_filter", "align", "color", "effect"):
            f[k].setCurrentText(getattr(r, k))
        f["daily_index"].setValue(r.daily_index)
        f["speed"].setValue(r.speed)
        f["speed"].setEnabled(r.effect != "Static")
        for k in ("clock", "text", "pattern"):
            if f[k].text() != getattr(r, k):
                f[k].setText(getattr(r, k))
        self.form.setRowVisible(f["daily_filter"], r.source == "Daily")
        self.form.setRowVisible(f["daily_index"], r.source == "Daily" and r.daily_filter not in ("Clock", "Lunar", "Greeting", "Weather", "Weather icon", "Forecast", "AQHI", "Holiday"))
        self.form.setRowVisible(f["pattern"], r.source == "Daily" and r.daily_filter not in ("All", "Weather icon"))
        hint = content.DAILY_FORMAT_HINTS.get(r.daily_filter, "{text}")
        f["pattern"].setPlaceholderText(hint)
        f["pattern"].setToolTip(f"Available tokens: {hint}")
        self.form.setRowVisible(f["text"], r.source == "Text")
        self.form.setRowVisible(f["clock"], r.source == "Clock" or (r.source == "Daily" and r.daily_filter == "Clock"))
        self.form.setRowVisible(self.image_button, r.source == "Image")
        self.form.setRowVisible(f["color"], r.source != "Image")
        self.form.setRowVisible(f["align"], r.source != "Daily" or r.daily_filter != "All")
        self.image_button.setText("Replace image…" if r.image else "Import image…")
        self.region_list.currentItem().setText(self.region_title(r))
        self.syncing = False

    def edit_region(self, key, value):
        if not self.syncing:
            setattr(self.region, key, value)
            if key in ("effect", "speed"):
                self.started = monotonic()
            self.sync_region()
            self._sync_page_timing()
            self.changed()

    def move_region(self, x, y, w, h):
        r = self.region
        r.x, r.y, r.w, r.h = x, y, w, h
        self.sync_region()
        self._sync_page_timing()
        self.changed()

    def add_region(self):
        self.page.regions.append(content.Region(w=64, color="Yellow"))
        self.refresh_regions(len(self.page.regions)-1)
        self._sync_page_timing()
        self.changed()

    def delete_region(self):
        if len(self.page.regions) > 1:
            i = self.region_list.currentRow()
            del self.page.regions[i]
            self.refresh_regions(min(i, len(self.page.regions)-1))
            self._sync_page_timing()
            self.changed()

    def import_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import image", "", "Images (*.png *.jpg *.jpeg *.bmp *.gif *.webp)")
        if path:
            try:
                self.edit_region("image", content.import_image(path))
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Image import", str(error))

    def preview_loop(self):
        try:
            content.validate(self.pages)
        except ValueError as error:
            self.status.setText(str(error))
            return
        start = self.page_list.currentRow()
        self.playing = self.pages[start:] + self.pages[:start]
        self.started = monotonic()
        self.last_strip = None
        self.preview.drag = None
        self.preview.regions = None
        self.set_running(True)
        self.status.setText("Previewing offline")
        self.tick()

    def hanover_settings(self):
        raw_addr = str(self.settings.value("live7/hanover_address", "Any")).strip()
        try:
            address = None if raw_addr in ("", "Any", "None") else max(0, min(14, int(raw_addr)))
        except ValueError:
            address = None
        color = str(self.settings.value("live7/hanover_color", "Yellow"))
        if color not in live7.COLORS:
            color = "Yellow"
        fit = str(self.settings.value("live7/hanover_fit", "Center"))
        if fit not in hanover_dm.FIT_MODES:
            fit = "Center"
        only_128x32 = str(self.settings.value("live7/hanover_only_128x32", "true")).strip().lower() not in ("false", "0", "no")
        listen = str(self.settings.value("live7/hanover_listen", "true")).strip().lower() not in ("false", "0", "no")
        return hanover_dm.Settings(
            bind=str(self.settings.value("live7/hanover_bind", "0.0.0.0")) or "0.0.0.0",
            port=max(1, min(65535, int(self.settings.value("live7/hanover_port", hanover_dm.DEFAULT_PORT)))),
            address=address,
            width=128 if only_128x32 else max(1, min(240, int(self.settings.value("live7/hanover_width", 128)))),
            height=32 if only_128x32 else max(1, min(32, int(self.settings.value("live7/hanover_height", 32)))),
            only_128x32=only_128x32,
            listen=listen,
            color=color,
            fit=fit,
        )

    def save_hanover_settings(self, cfg):
        self.settings.setValue("live7/hanover_bind", cfg.bind)
        self.settings.setValue("live7/hanover_port", cfg.port)
        self.settings.setValue("live7/hanover_address", "Any" if cfg.address is None else str(cfg.address))
        self.settings.setValue("live7/hanover_width", cfg.width)
        self.settings.setValue("live7/hanover_height", cfg.height)
        self.settings.setValue("live7/hanover_only_128x32", cfg.only_128x32)
        self.settings.setValue("live7/hanover_listen", cfg.listen)
        self.settings.setValue("live7/hanover_color", cfg.color)
        self.settings.setValue("live7/hanover_fit", cfg.fit)

    def configure_hanover(self):
        dialog = HanoverDialog(self, self.hanover_settings())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.save_hanover_settings(dialog.cfg)
            addr = "Any" if dialog.cfg.address is None else f"addr {dialog.cfg.address}"
            self.status.setText(
                f"Hanover DM configured   ·   UDP {dialog.cfg.bind}:{dialog.cfg.port}   ·   "
                f"{dialog.cfg.width} × {dialog.cfg.height}   ·   {addr}   ·   {dialog.cfg.color}"
            )
        dialog.deleteLater()

    def set_running(self, running):
        for widget in (self.editor, self.files, self.send_once_btn, self.play, self.loop, self.hanover_btn):
            widget.setEnabled(not running)
        self.stop.setEnabled(running)
        if not running:
            self.release_btn.setEnabled(False)

    def send_once(self):
        """Compile the full playlist into one autonomous Live7 v3 Program, upload once, and disconnect."""
        if not self.settings.value("live7/key", ""):
            self.board()
            if not self.settings.value("live7/key", ""):
                return
        try:
            content.validate(self.pages)
        except ValueError as error:
            QMessageBox.warning(self, "Live7", str(error))
            return
        playlist = self.main.list
        daily = list(playlist.pages) if playlist.daily else []
        headlines = self.main.daily_snapshot.headlines if playlist.daily else []
        snap = self.main.daily_snapshot if playlist.daily else None
        prog = content.compile_playlist_v3(
            self.pages,
            daily=daily,
            headlines=headlines,
            snapshot=snap,
            daily_config=playlist.daily,
            hz=584,
            paused=self.pause.isChecked(),
            allow_fallback_static=True,
        )
        if prog is None:
            QMessageBox.warning(
                self, "Live7 v3",
                f"Playlist exceeds the {live7.PROG_MAX:,}-byte Live7 v3 bank limit. "
                "Reduce page count / ticker length, or use Play on board."
            )
            return
        self.worker = live7.Output(
            self.settings.value("live7/ip", "192.168.47.1"),
            self.settings.value("live7/key"),
            "upload",
            value=prog,
        )
        self.set_running(True)
        self.status.setText(f"Uploading {prog.byte_len:,} B autonomous program to Live7 v3…")
        self.worker.start()

    def release_hanover(self):
        if not self.hanover:
            return
        if self.hanover_only:
            self.hanover.clear_display()
            self.hanover_released_packets = self.hanover.snapshot()[1]
        else:
            self.hanover_released_packets = self.hanover.snapshot()[1]
            self.last_strip = None
        self.release_btn.setEnabled(False)
        self.tick()

    def reconnect_settings(self):
        autoreconnect = str(self.settings.value("live7/autoreconnect", "true")).strip().lower() not in ("false", "0", "no")
        try:
            cooldown = max(1, min(3600, int(self.settings.value("live7/reconnect_cooldown", 5))))
        except (TypeError, ValueError):
            cooldown = 5
        return autoreconnect, cooldown

    def start_hanover(self):
        cfg = self.hanover_settings()
        if not self.settings.value("live7/key", ""):
            self.board()
        self.preview.drag = None
        self.preview.regions = None
        self.playing = None
        self.last_strip = None
        self.hanover_only = True
        self.hanover_released_packets = 0
        self.hanover_error = ""
        self.hanover = hanover_dm.HanoverUdpListener(cfg)
        self.hanover.start()
        key = self.settings.value("live7/key", "")
        if key:
            autoreconnect, cooldown = self.reconnect_settings()
            self.worker = live7.Output(self.settings.value("live7/ip", "192.168.47.1"), key,
                                       autoreconnect=autoreconnect, reconnect_cooldown=cooldown)
            self.worker.start()
        self.set_running(True)
        self.tick()

    def start_output(self):
        if not self.settings.value("live7/key", ""):
            self.board()
            if not self.settings.value("live7/key", ""):
                return
        self.preview_loop()
        if self.playing:
            self.hanover_only = False
            self.hanover_released_packets = 0
            self.hanover_error = ""
            cfg = self.hanover_settings()
            if cfg.listen:
                self.hanover = hanover_dm.HanoverUdpListener(cfg)
                self.hanover.start()
            autoreconnect, cooldown = self.reconnect_settings()
            self.worker = live7.Output(self.settings.value("live7/ip", "192.168.47.1"),
                                       self.settings.value("live7/key"),
                                       autoreconnect=autoreconnect, reconnect_cooldown=cooldown)
            self.worker.start()

    def stop_output(self):
        if self.hanover:
            self.hanover.stop.set()
        if self.worker:
            self.worker.stop.set()
            self.stop.setEnabled(False)
            self.release_btn.setEnabled(False)
        elif self.hanover:
            self.hanover.join(1.0)
            self.finish("Offline")
        else:
            self.finish("Offline")

    def finish(self, message):
        if self.hanover:
            self.hanover.stop.set()
            self.hanover.join(1.0)
        self.worker = self.hanover = self.playing = self.last_strip = None
        self.hanover_only = False
        self.hanover_released_packets = 0
        self.hanover_error = ""
        self.v3_cache_key = self.v3_cache_payload = None
        self.v3_cache_at = 0.0
        self.started = monotonic()
        self.set_running(False)
        self.status.setText(message)

    def tick(self):
        now = monotonic()
        dt, self.last = now - self.last, now
        if self.hanover:
            frame, packets, ignored, invalid, peer, kind, size, err = self.hanover.snapshot()
            if err:
                if self.hanover_only:
                    if self.worker:
                        self.worker.stop.set()
                        self.worker.join(1.0)
                    self.finish(f"Hanover DM UDP error   ·   {err}")
                    return
                self.hanover.stop.set()
                self.hanover.join(0.2)
                self.hanover = None
                self.hanover_error = err
                self.release_btn.setEnabled(False)
            elif self.hanover_only:
                if self.worker and not self.worker.is_alive():
                    self.finish(self.worker.status)
                    return
                if self.worker:
                    packed = live7.pack_image(frame)
                    self.worker.latest = packed, None
                    self.worker.latest_v3 = ("frame", packed, 0, 8, False)
                cfg = self.hanover.cfg
                self.caption.setText(f"HANOVER DM   ·   UDP {cfg.bind}:{self.hanover.bound_port}")
                head = self.worker.status if self.worker else "Preview only (no pairing.bin)"
                detail = (f"{packets} pkts from {peer} ({size[0]} × {size[1]}, {kind})"
                          if packets else f"Waiting for Hanover DM UDP on :{self.hanover.bound_port}")
                if invalid:
                    detail += f"   ·   {invalid} invalid"
                self.status.setText(f"{head}   ·   {detail}")
                self.speed.setText("Hanover DM 128 × 32 pipe-in")
                self.release_btn.setEnabled(packets > self.hanover_released_packets)
                self.preview.regions = None
                self.preview.photo = frame
                self.preview.update()
                return
            elif packets > self.hanover_released_packets:
                if self.worker and not self.worker.is_alive():
                    self.finish(self.worker.status)
                    return
                # Pause playlist elapsed time during Hanover DM override so the interrupted page resumes cleanly.
                self.started += dt
                if self.worker:
                    packed = live7.pack_image(frame)
                    self.worker.latest = packed, None
                    self.worker.latest_v3 = ("frame", packed, 0, 8, False)
                cfg = self.hanover.cfg
                self.caption.setText(f"HANOVER DM OVERRIDE   ·   UDP {cfg.bind}:{self.hanover.bound_port}")
                head = self.worker.status if self.worker else "Previewing offline"
                detail = f"Hanover DM from {peer} ({packets} pkts, {size[0]} × {size[1]})"
                if invalid:
                    detail += f"   ·   {invalid} invalid"
                self.status.setText(f"{head}   ·   {detail}")
                self.speed.setText("Hanover DM 128 × 32 override")
                self.release_btn.setEnabled(True)
                self.preview.regions = None
                self.preview.photo = frame
                self.preview.update()
                return
            else:
                self.release_btn.setEnabled(False)
        if self.worker:
            if not self.worker.is_alive():
                self.finish(self.worker.status)
            else:
                extra = ""
                if self.hanover:
                    extra = f"   ·   Hanover DM UDP :{self.hanover.bound_port}"
                elif self.hanover_error:
                    extra = f"   ·   Hanover DM UDP error: {self.hanover_error}"
                self.status.setText(self.worker.status + extra)
        playlist = self.main.list
        daily = list(playlist.pages) if playlist.daily else []
        headlines = self.main.daily_snapshot.headlines if playlist.daily else []
        snap = self.main.daily_snapshot if playlist.daily else None
        hz = self.worker.hz if self.worker and self.worker.hz else 584
        elapsed = now - self.started
        if self.playing:
            durations = [
                content.page_seconds(
                    pg, daily=daily, headlines=headlines,
                    snapshot=snap, daily_config=playlist.daily,
                    hz=hz, paused=self.pause.isChecked(),
                )
                for pg in self.playing
            ]
            p, page_elapsed = content.timed_page(self.playing, elapsed, durations)
        else:
            p, page_elapsed = self.page, elapsed
        self.caption.setText(("PLAYING   ·   " if self.playing else "PAGE PREVIEW   ·   ") + p.name)
        self.daily_hint.setText(f"Daily source   ·   {playlist.name}" if playlist.daily else
                                "For Daily and Headlines, select a Daily playlist in the main window.")
        try:
            frame = content.render(p, page_elapsed, daily=daily,
                                   snapshot=snap,
                                   daily_config=playlist.daily)
            data = content.ticker(p, headlines)
        except (OSError, ValueError, OverflowError) as error:
            self.status.setText(f"Preview unavailable   ·   {error}")
            return
        ticker = content.output_ticker(p, data, self.pause.isChecked())
        if self.worker and getattr(self.worker, "operation", "play") == "play":
            packed = live7.pack_image(frame)
            self.worker.latest = packed, ticker
            paused = self.pause.isChecked()
            cache_key = (id(p), paused, hz, bool(self.playing))
            if self.playing and (cache_key != self.v3_cache_key or now - self.v3_cache_at >= 0.5):
                # Prefer uploading the entire autonomous playlist once when no page has a seconds clock.
                compiled = content.compile_playlist_v3(
                    self.playing,
                    daily=daily,
                    headlines=headlines,
                    snapshot=snap,
                    daily_config=playlist.daily,
                    hz=hz,
                    paused=paused,
                    allow_fallback_static=False,
                )
                if compiled is None and not content.has_seconds_clock(p):
                    compiled = content.compile_page_v3(
                        p,
                        daily=daily,
                        headlines=headlines,
                        snapshot=snap,
                        daily_config=playlist.daily,
                        hz=hz,
                        paused=paused,
                    )
                self.v3_cache_key = cache_key
                self.v3_cache_payload = compiled
                self.v3_cache_at = now
            if self.v3_cache_payload is not None:
                self.worker.latest_v3 = self.v3_cache_payload
            else:
                self.worker.latest_v3 = ("frame", packed, 0, 8, False)
        if data:
            strip = data[0]
            if self.last_strip is not strip:
                self.offset = 0
            elif ticker.scans:
                self.offset += dt * hz / ticker.scans
            self.last_strip = strip
            content.preview_ticker(frame, strip, p.color, self.offset)
            self.speed.setText(f"≈ {hz/ticker.scans:.1f} px/s at {hz} Hz" if ticker.scans else "Ticker paused")
        else:
            self.last_strip = None
            self.speed.setText("Full 128 × 32 frame")
        self.preview.regions = None if self.playing else p.regions
        self.preview.photo = frame
        self.preview.update()

    def closeEvent(self, event):
        if not self.discard():
            event.ignore()
            return
        if self.hanover:
            self.hanover.stop.set()
            self.hanover.join(1.0)
        if self.worker:
            self.worker.stop.set()
            self.worker.join(2.2)
        self.timer.stop()
        self.finish("Offline")
        if self.dirty:
            # Discard also drops the in-memory edits when this window reopens.
            self.pages, self.path = content.demo(), None
            self.refresh_pages(0)
            self.dirty = False
            self.title()
        event.accept()
