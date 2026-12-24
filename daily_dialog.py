"""Qt setup dialogs for route-stop choices and daily playlist content."""
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QTime, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QSpinBox, QTabWidget, QTextEdit, QTimeEdit, QVBoxLayout, QWidget,
)

from daily_model import (
    ArrivalSelection, DailyConfig, format_countdown_line, format_reminder_line,
    parse_countdown_line, parse_countdown_lines, parse_reminder_line, validate_config,
)
from daily_feeds import parse_ics_titles


class SelectionDialog(QDialog):
    """Choose one route, one served stop, and one direction."""

    def __init__(self, parent, routes, stop_provider, direction_provider):
        super().__init__(parent)
        self.setWindowTitle("Add bus arrival")
        self.setMinimumWidth(480)
        self.stop_provider = stop_provider
        self.direction_provider = direction_provider
        self.route_provider = routes if callable(routes) else lambda: list(routes)
        self.route = QComboBox()
        self.route.setEditable(True)
        self.route.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.route.setPlaceholderText("Type a route, e.g. 35A")
        self.route.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.stop = QComboBox()
        self.stop.setEnabled(False)
        self.stop.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.direction = QComboBox()
        self.direction.setEnabled(False)
        self.direction.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.walk_minutes = QSpinBox()
        self.walk_minutes.setRange(0, 60)
        self.walk_minutes.setSpecialValueText("Off")
        self.walk_minutes.setSuffix(" min")
        self.leave_buffer_minutes = QSpinBox()
        self.leave_buffer_minutes.setRange(0, 15)
        self.leave_buffer_minutes.setValue(2)
        self.leave_buffer_minutes.setSuffix(" min")
        self.hint = QLabel("")
        form = QFormLayout(self)
        form.addRow("Route", self.route)
        form.addRow("Stop", self.stop)
        form.addRow("Direction", self.direction)
        form.addRow("Walk time (leave nudge)", self.walk_minutes)
        form.addRow("Leave buffer", self.leave_buffer_minutes)
        form.addRow(self.hint)
        self.actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                        QDialogButtonBox.StandardButton.Cancel)
        self.actions.accepted.connect(self.accept)
        self.actions.rejected.connect(self.reject)
        form.addRow(self.actions)
        self._known_routes = set()
        self._add_routes(self.route_provider())
        if self.route.count():
            self.route.setCurrentIndex(0)
        self.route.currentTextChanged.connect(self._route_changed)
        self.stop.currentIndexChanged.connect(self._load_directions)
        self.query_timer = QTimer(self)
        self.query_timer.setSingleShot(True)
        self.query_timer.setInterval(250)
        self.query_timer.timeout.connect(self._load_stops)
        self._route_changed()
        if self.route.currentText().strip():
            self.query_timer.stop()
            self._load_stops()
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self._refresh_options)
        self.refresh_timer.start(500)
        self.finished.connect(self.refresh_timer.stop)
        self.finished.connect(self.query_timer.stop)

    def _current_route_id(self):
        return self.route.currentText().strip().upper()

    def _refresh_options(self):
        available = list(self.route_provider())
        if any(str(route) not in self._known_routes for route in available):
            text = self.route.currentText()
            self.route.blockSignals(True)
            self._add_routes(available)
            if text:
                self.route.setEditText(text)
            elif self.route.count():
                self.route.setCurrentIndex(0)
            self.route.blockSignals(False)
        route_id = self._current_route_id()
        if route_id and not self.query_timer.isActive():
            self._load_stops()
            if self.stop.currentData():
                self._load_directions()

    def _add_routes(self, routes):
        for route in routes:
            route = str(route).strip()
            if route and route not in self._known_routes:
                self.route.addItem(route, route)
                self._known_routes.add(route)

    def _route_changed(self, *_):
        self.stop.clear()
        self.direction.clear()
        self.stop.setEnabled(False)
        self.direction.setEnabled(False)
        self.actions.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.query_timer.start()

    @property
    def selection(self):
        walk = self.walk_minutes.value()
        return ArrivalSelection(
            self._current_route_id(),
            str(self.stop.currentData()),
            str(self.direction.currentData()),
            walk_minutes=walk if walk > 0 else None,
            leave_buffer_minutes=self.leave_buffer_minutes.value(),
        )

    def _load_stops(self):
        route_id = self._current_route_id()
        stops = self.stop_provider(route_id) if route_id else []
        if not route_id:
            self.hint.setText("Enter or choose a bus route.")
        elif not stops:
            self.hint.setText(f"Loading stops for route {route_id}…")
        else:
            self.hint.setText("")
        choices = [(_choice(item, "stop_id", "name")) for item in stops]
        if choices == [(self.stop.itemData(i), self.stop.itemText(i))
                       for i in range(self.stop.count())]:
            return
        previous = self.stop.currentData()
        self.stop.blockSignals(True)
        self.stop.clear()
        for identifier, title in choices:
            self.stop.addItem(title, identifier)
        preserved = self.stop.findData(previous)
        if preserved >= 0:
            self.stop.setCurrentIndex(preserved)
        self.stop.blockSignals(False)
        self.stop.setEnabled(bool(stops))
        self._load_directions()

    def _load_directions(self):
        route_id, stop_id = self._current_route_id(), self.stop.currentData()
        directions = self.direction_provider(route_id, stop_id) if route_id and stop_id else []
        choices = [_choice(item, "direction_id", "destination") for item in directions]
        existing = [(self.direction.itemData(i), self.direction.itemText(i))
                    for i in range(self.direction.count())]
        if choices != existing:
            previous = self.direction.currentData()
            self.direction.clear()
            for identifier, title in choices:
                self.direction.addItem(title, identifier)
            preserved = self.direction.findData(previous)
            if preserved >= 0:
                self.direction.setCurrentIndex(preserved)
        self.direction.setEnabled(bool(directions))
        self.actions.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(directions))
        if directions:
            self.hint.setText("")
        elif stop_id:
            self.hint.setText(f"No directions loaded for {route_id} at this stop yet.")


class DailySetupDialog(QDialog):
    """Tabbed panel to customize every aspect of the daily sign playlist."""

    _CATEGORIES = (
        ("clock", "Time/date"),
        ("lunar", "Lunar date"),
        ("weather", "Weather"),
        ("forecast", "Forecast & sun"),
        ("aqhi", "Air quality (AQHI)"),
        ("bus", "Bus ETAs"),
        ("headline", "News"),
        ("greeting", "Greeting"),
        ("reminder", "Reminders"),
        ("countdown", "Countdowns"),
        ("holiday", "Public holidays"),
        ("calendar", "Calendar"),
    )

    def __init__(self, parent, config: DailyConfig, route_provider,
                 stop_provider, direction_provider):
        super().__init__(parent)
        self.setWindowTitle("Daily playlist settings")
        self.setMinimumSize(680, 620)
        self.config = deepcopy(config)
        self.route_provider = route_provider
        self.stop_provider = stop_provider
        self.direction_provider = direction_provider
        list_style = (
            "QListWidget {background:#191e26; border:1px solid #354051; border-radius:6px; padding:4px;}"
            "QListWidget::item {padding:7px 8px; border-radius:4px; color:#edf1f7;}"
            "QListWidget::item:selected {background:#39332b; color:#ffc470;}"
            "QListWidget::item:hover:!selected {background:#212936;}"
        )
        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs, 1)

        # --- Tab 1: Content & Order ---
        content_tab = QWidget()
        content_layout = QVBoxLayout(content_tab)
        content_layout.addWidget(QLabel("Enable and order playlist sections"))
        self.content_checks = {}
        self.order_list = QListWidget()
        self.order_list.setStyleSheet(list_style)
        title_map = dict(self._CATEGORIES)
        ordered_keys = [k for k in self.config.content_order if k in title_map]
        for k, _ in self._CATEGORIES:
            if k not in ordered_keys:
                ordered_keys.append(k)
        for key in ordered_keys:
            item = QListWidgetItem(title_map[key])
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if key in self.config.content_order
                               else Qt.CheckState.Unchecked)
            self.order_list.addItem(item)
            self.content_checks[key] = _ListItemCheck(item)
        content_layout.addWidget(self.order_list, 1)
        order_btns = QHBoxLayout()
        btn_up = QPushButton("Move up")
        btn_down = QPushButton("Move down")
        btn_up.clicked.connect(lambda: self._move_order(-1))
        btn_down.clicked.connect(lambda: self._move_order(1))
        order_btns.addWidget(btn_up)
        order_btns.addWidget(btn_down)
        order_btns.addStretch()
        content_layout.addLayout(order_btns)
        hidden_group = QGroupBox("Deleted / hidden daily pages")
        hidden_layout = QVBoxLayout(hidden_group)
        self.hidden_list = QListWidget()
        self.hidden_list.setMaximumHeight(120)
        self.hidden_list.setStyleSheet(list_style)
        for name in self.config.hidden_pages:
            self.hidden_list.addItem(name)
        hidden_layout.addWidget(self.hidden_list)
        hidden_btns = QHBoxLayout()
        btn_restore_one = QPushButton("Restore selected")
        btn_restore_all = QPushButton("Restore all")
        btn_restore_one.clicked.connect(self._restore_selected_hidden)
        btn_restore_all.clicked.connect(self._restore_hidden_pages)
        hidden_btns.addWidget(btn_restore_one)
        hidden_btns.addWidget(btn_restore_all)
        hidden_btns.addStretch()
        hidden_layout.addLayout(hidden_btns)
        content_layout.addWidget(hidden_group)
        tabs.addTab(content_tab, "Content & order")

        # --- Tab 2: Weather & News ---
        feeds_tab = QWidget()
        feeds_layout = QVBoxLayout(feeds_tab)
        weather_group = QGroupBox("Weather (HKO)")
        weather_form = QFormLayout(weather_group)
        self.weather_lang = QComboBox()
        self.weather_lang.addItem("English", "en")
        self.weather_lang.addItem("繁體中文", "tc")
        lang_idx = self.weather_lang.findData(self.config.weather_lang)
        if lang_idx >= 0:
            self.weather_lang.setCurrentIndex(lang_idx)
        weather_form.addRow("Language", self.weather_lang)
        self.show_humidity = QCheckBox("Show humidity (%)")
        self.show_humidity.setChecked(self.config.show_humidity)
        self.show_weather_condition = QCheckBox("Show condition (e.g. Light rain / 微雨)")
        self.show_weather_condition.setChecked(self.config.show_weather_condition)
        self.show_uv = QCheckBox("Show UV index")
        self.show_uv.setChecked(self.config.show_uv)
        self.show_rainfall = QCheckBox("Show rainfall amount (mm)")
        self.show_rainfall.setChecked(self.config.show_rainfall)
        self.show_weather_icons = QCheckBox("Show 16×16 weather & warning icons")
        self.show_weather_icons.setChecked(self.config.show_weather_icons)
        self.show_weather_warnings = QCheckBox("Show active weather warnings & tips")
        self.show_weather_warnings.setChecked(self.config.show_weather_warnings)
        self.pack_weather = QCheckBox("Pack multiple weather items onto one page")
        self.pack_weather.setChecked(self.config.pack_weather)
        for check in (self.show_humidity, self.show_weather_condition, self.show_uv,
                      self.show_rainfall, self.show_weather_icons,
                      self.show_weather_warnings, self.pack_weather):
            weather_form.addRow(check)
        self.aqhi_station = QLineEdit(self.config.aqhi_station)
        self.aqhi_station.setPlaceholderText("e.g. Kwai Chung, Tsuen Wan, Mong Kok")
        weather_form.addRow("AQHI station", self.aqhi_station)
        feeds_layout.addWidget(weather_group)

        news_group = QGroupBox("News (RTHK)")
        news_form = QFormLayout(news_group)
        self.news_lang = QComboBox()
        self.news_lang.addItem("English + 繁體中文", "both")
        self.news_lang.addItem("English only", "en")
        self.news_lang.addItem("繁體中文 only", "tc")
        nlang_idx = self.news_lang.findData(self.config.news_lang)
        if nlang_idx >= 0:
            self.news_lang.setCurrentIndex(nlang_idx)
        self.news_limit = QSpinBox()
        self.news_limit.setRange(1, 10)
        self.news_limit.setValue(self.config.news_limit)
        self.news_mode = QComboBox()
        self.news_mode.addItem("Separate pages", "pages")
        self.news_mode.addItem("Concatenate as one L2 scroll", "scroll")
        nmode_idx = self.news_mode.findData(self.config.news_mode)
        if nmode_idx >= 0:
            self.news_mode.setCurrentIndex(nmode_idx)
        news_form.addRow("Feed language", self.news_lang)
        news_form.addRow("Max headlines per feed", self.news_limit)
        news_form.addRow("Display mode", self.news_mode)
        feeds_layout.addWidget(news_group)
        feeds_layout.addStretch()
        tabs.addTab(feeds_tab, "Weather & news")

        # --- Tab 3: Bus ETAs ---
        bus_tab = QWidget()
        bus_layout = QVBoxLayout(bus_tab)
        self.schedule = QComboBox()
        self.schedule.addItem("All day", "all_day")
        for index, window in enumerate(self.config.windows):
            self.schedule.addItem(window.name, index)
        form = QFormLayout()
        form.addRow("Schedule", self.schedule)
        bus_layout.addLayout(form)
        self.window_editor = QGroupBox("Priority window")
        window_layout = QVBoxLayout(self.window_editor)
        window_meta = QHBoxLayout()
        self.window_name = QLineEdit()
        self.window_priority = QSpinBox()
        self.window_priority.setRange(-100, 100)
        window_meta.addWidget(QLabel("Name"))
        window_meta.addWidget(self.window_name, 1)
        window_meta.addWidget(QLabel("Priority"))
        window_meta.addWidget(self.window_priority)
        window_layout.addLayout(window_meta)
        days_row = QHBoxLayout()
        self.weekday_checks = {}
        for index, day in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
            check = QCheckBox(day)
            self.weekday_checks[index] = check
            days_row.addWidget(check)
        days_row.addStretch()
        window_layout.addLayout(days_row)
        time_row = QHBoxLayout()
        self.start_time = QTimeEdit()
        self.start_time.setDisplayFormat("HH:mm")
        self.end_time = QTimeEdit()
        self.end_time.setDisplayFormat("HH:mm")
        self.end_time.setSpecialValueText("24:00")
        self.end_time.setTime(QTime(23, 59))
        time_row.addWidget(QLabel("From"))
        time_row.addWidget(self.start_time)
        time_row.addWidget(QLabel("to"))
        time_row.addWidget(self.end_time)
        time_row.addStretch()
        window_layout.addLayout(time_row)
        bus_layout.addWidget(self.window_editor)
        bus_opts = QHBoxLayout()
        self.priority_repeat = QSpinBox()
        self.priority_repeat.setRange(1, 5)
        self.priority_repeat.setValue(self.config.priority_repeat)
        self.bus_shorthand = QCheckBox("Use English destination shorthand")
        self.bus_shorthand.setChecked(self.config.bus_shorthand)
        bus_opts.addWidget(QLabel("Priority repeat"))
        bus_opts.addWidget(self.priority_repeat)
        bus_opts.addWidget(self.bus_shorthand)
        bus_opts.addStretch()
        bus_layout.addLayout(bus_opts)
        self.selections_count = QLabel("")
        bus_layout.addWidget(self.selections_count)
        self.selections = QListWidget()
        self.selections.setMinimumHeight(130)
        self.selections.setStyleSheet(list_style)
        bus_layout.addWidget(self.selections, 1)
        controls = QHBoxLayout()
        self.add = QPushButton("Add route and stop…")
        self.remove = QPushButton("Remove selected")
        controls.addWidget(self.add)
        for caption, delta in (("Move up", -1), ("Move down", 1)):
            move = QPushButton(caption)
            move.clicked.connect(lambda checked, step=delta: self._move_selection(step))
            controls.addWidget(move)
        controls.addWidget(self.remove)
        bus_layout.addLayout(controls)
        tabs.addTab(bus_tab, "Bus ETAs")

        # --- Tab 4: Timing & Motion ---
        timing_tab = QWidget()
        timing_layout = QVBoxLayout(timing_tab)
        timing_form = QFormLayout()
        self.zh_multiseg_effect = QComboBox()
        self.zh_multiseg_effect.addItem("Skip pages (Static)", "Static")
        self.zh_multiseg_effect.addItem("Scroll up", "Up")
        self.zh_multiseg_effect.addItem("Scroll left", "Left")
        eff_idx = self.zh_multiseg_effect.findData(self.config.zh_multiseg_effect)
        if eff_idx >= 0:
            self.zh_multiseg_effect.setCurrentIndex(eff_idx)
        self.default_align = QComboBox()
        for text, value in (("Auto", "Auto"), ("Left", "Left"),
                            ("Center", "Center"), ("Right", "Right")):
            self.default_align.addItem(text, value)
        da_idx = self.default_align.findData(self.config.default_align)
        if da_idx >= 0:
            self.default_align.setCurrentIndex(da_idx)
        self.default_indent = QSpinBox()
        self.default_indent.setRange(0, 48)
        self.default_indent.setSuffix(" px")
        self.default_indent.setValue(self.config.default_indent)
        self.default_speed = QSpinBox()
        self.default_speed.setRange(1, 120)
        self.default_speed.setSuffix(" px/s")
        self.default_speed.setValue(self.config.default_speed)
        self.short_page_seconds = QSpinBox()
        self.short_page_seconds.setRange(1, 60)
        self.short_page_seconds.setSuffix(" s")
        self.short_page_seconds.setValue(self.config.short_page_seconds)
        self.min_page_seconds = QSpinBox()
        self.min_page_seconds.setRange(1, 120)
        self.min_page_seconds.setSuffix(" s")
        self.min_page_seconds.setValue(self.config.min_page_seconds)
        self.max_page_seconds = QSpinBox()
        self.max_page_seconds.setRange(1, 120)
        self.max_page_seconds.setSuffix(" s")
        self.max_page_seconds.setValue(self.config.max_page_seconds)
        timing_form.addRow("Multi-segment Chinese", self.zh_multiseg_effect)
        timing_form.addRow("Default alignment", self.default_align)
        timing_form.addRow("Default indent", self.default_indent)
        timing_form.addRow("Default scroll speed", self.default_speed)
        timing_form.addRow("Short-page hold", self.short_page_seconds)
        timing_form.addRow("Minimum page duration", self.min_page_seconds)
        timing_form.addRow("Maximum page duration", self.max_page_seconds)
        timing_layout.addLayout(timing_form)
        section_eff_group = QGroupBox("Section animations, alignment & timing")
        section_eff_grid = QGridLayout(section_eff_group)
        section_eff_grid.addWidget(QLabel("Section"), 0, 0)
        section_eff_grid.addWidget(QLabel("Animation"), 0, 1)
        section_eff_grid.addWidget(QLabel("Align"), 0, 2)
        section_eff_grid.addWidget(QLabel("Indent"), 0, 3)
        section_eff_grid.addWidget(QLabel("Speed"), 0, 4)
        section_eff_grid.addWidget(QLabel("Duration"), 0, 5)
        self.section_effects = {}
        self.section_aligns = {}
        self.section_indents = {}
        self.section_speeds = {}
        self.section_durations = {}
        effect_choices = (
            ("Auto", "Auto"),
            ("Static", "Static"),
            ("Scroll left", "Left"),
            ("Scroll up", "Up"),
            ("Scroll right", "Right"),
            ("Scroll down", "Down"),
            ("Fade", "Fade"),
            ("Blink", "Blink"),
        )
        align_choices = (
            ("Auto", "Auto"),
            ("Left", "Left"),
            ("Center", "Center"),
            ("Right", "Right"),
        )
        for row, (key, label) in enumerate(self._CATEGORIES, 1):
            combo = QComboBox()
            for text, value in effect_choices:
                combo.addItem(text, value)
            default_eff = "Static" if key == "greeting" else "Auto"
            idx = combo.findData(self.config.section_effects.get(key, default_eff))
            if idx >= 0:
                combo.setCurrentIndex(idx)
            self.section_effects[key] = combo

            align_combo = QComboBox()
            for text, value in align_choices:
                align_combo.addItem(text, value)
            aidx = align_combo.findData(self.config.section_aligns.get(key, "Auto"))
            if aidx >= 0:
                align_combo.setCurrentIndex(aidx)
            self.section_aligns[key] = align_combo

            indent_spin = QSpinBox()
            indent_spin.setRange(0, 48)
            indent_spin.setSuffix(" px")
            indent_spin.setValue(self.config.section_indents.get(key, 0))
            self.section_indents[key] = indent_spin

            speed_spin = QSpinBox()
            speed_spin.setRange(0, 120)
            speed_spin.setSpecialValueText("Default")
            speed_spin.setSuffix(" px/s")
            speed_spin.setValue(self.config.section_speeds.get(key, 0))
            self.section_speeds[key] = speed_spin

            dur_spin = QSpinBox()
            dur_spin.setRange(0, 120)
            dur_spin.setSpecialValueText("Auto")
            dur_spin.setSuffix(" s")
            dur_spin.setValue(self.config.section_durations.get(key, 0))
            self.section_durations[key] = dur_spin

            section_eff_grid.addWidget(QLabel(label), row, 0)
            section_eff_grid.addWidget(combo, row, 1)
            section_eff_grid.addWidget(align_combo, row, 2)
            section_eff_grid.addWidget(indent_spin, row, 3)
            section_eff_grid.addWidget(speed_spin, row, 4)
            section_eff_grid.addWidget(dur_spin, row, 5)
        timing_layout.addWidget(section_eff_group)
        timing_layout.addStretch()
        tabs.addTab(timing_tab, "Timing & motion")

        # --- Tab 5: Greetings, Reminders & Calendar ---
        personal_tab = QWidget()
        personal_layout = QVBoxLayout(personal_tab)
        self.greetings = {
            part: QLineEdit(self.config.greetings.get(part, ""))
            for part in ("morning", "afternoon", "evening", "night")
        }
        greeting_form = QFormLayout()
        self.clock_format = QLineEdit(self.config.clock_format)
        self.show_greeting_time = QCheckBox("Show date/time next to greeting")
        self.show_greeting_time.setChecked(self.config.show_greeting_time)
        self.greeting_time_format = QLineEdit(self.config.greeting_time_format)
        self.morning_hour = QSpinBox()
        self.morning_hour.setRange(0, 11)
        self.morning_hour.setSuffix(":00")
        self.morning_hour.setValue(self.config.morning_hour)
        self.afternoon_hour = QSpinBox()
        self.afternoon_hour.setRange(1, 21)
        self.afternoon_hour.setSuffix(":00")
        self.afternoon_hour.setValue(self.config.afternoon_hour)
        self.evening_hour = QSpinBox()
        self.evening_hour.setRange(2, 22)
        self.evening_hour.setSuffix(":00")
        self.evening_hour.setValue(self.config.evening_hour)
        self.night_hour = QSpinBox()
        self.night_hour.setRange(3, 23)
        self.night_hour.setSuffix(":00")
        self.night_hour.setValue(self.config.night_hour)
        greeting_form.addRow("Clock format", self.clock_format)
        greeting_form.addRow("Morning greeting", self.greetings["morning"])
        greeting_form.addRow("Afternoon greeting", self.greetings["afternoon"])
        greeting_form.addRow("Evening greeting", self.greetings["evening"])
        greeting_form.addRow("Late night greeting", self.greetings["night"])
        greeting_form.addRow(self.show_greeting_time)
        greeting_form.addRow("Greeting time format", self.greeting_time_format)
        greeting_form.addRow("Morning starts at", self.morning_hour)
        greeting_form.addRow("Afternoon starts at", self.afternoon_hour)
        greeting_form.addRow("Evening starts at", self.evening_hour)
        greeting_form.addRow("Late night starts at", self.night_hour)
        personal_layout.addWidget(QLabel("Clock & greetings"))
        personal_layout.addLayout(greeting_form)
        self.reminders = QTextEdit("\n".join(format_reminder_line(r) for r in self.config.reminders))
        self.reminders.setMinimumHeight(80)
        self.reminders.setPlaceholderText("One per line; optional [Mon-Fri 07:00-09:00] prefix")
        personal_layout.addWidget(QLabel("Reminders"))
        personal_layout.addWidget(self.reminders, 1)
        self.countdowns = QTextEdit("\n".join(format_countdown_line(c) for c in self.config.countdowns))
        self.countdowns.setMinimumHeight(70)
        self.countdowns.setPlaceholderText("YYYY-MM-DD Label (add * after date to repeat yearly)")
        personal_layout.addWidget(QLabel("Countdowns"))
        personal_layout.addWidget(self.countdowns, 1)
        self.lunar_solar_term_only = QCheckBox("Show lunar date only on 24 solar term days")
        self.lunar_solar_term_only.setChecked(self.config.lunar_solar_term_only)
        personal_layout.addWidget(self.lunar_solar_term_only)
        quiet_group = QGroupBox("Late-night quiet mode")
        quiet_layout = QVBoxLayout(quiet_group)
        quiet_top = QHBoxLayout()
        self.quiet_mode_enabled = QCheckBox("Enable quiet mode")
        self.quiet_mode_enabled.setChecked(self.config.quiet_mode_enabled)
        self.quiet_start = QTimeEdit()
        self.quiet_start.setDisplayFormat("HH:mm")
        qsh, qsm = divmod(self.config.quiet_start_minute % 1440, 60)
        self.quiet_start.setTime(QTime(qsh, qsm))
        self.quiet_end = QTimeEdit()
        self.quiet_end.setDisplayFormat("HH:mm")
        qeh, qem = divmod(self.config.quiet_end_minute % 1440, 60)
        self.quiet_end.setTime(QTime(qeh, qem))
        quiet_top.addWidget(self.quiet_mode_enabled)
        quiet_top.addWidget(QLabel("From"))
        quiet_top.addWidget(self.quiet_start)
        quiet_top.addWidget(QLabel("to"))
        quiet_top.addWidget(self.quiet_end)
        quiet_top.addStretch()
        quiet_layout.addLayout(quiet_top)
        quiet_grid = QGridLayout()
        self.quiet_category_checks = {}
        for idx, (key, label) in enumerate(self._CATEGORIES):
            chk = QCheckBox(label)
            chk.setChecked(key in self.config.quiet_categories)
            quiet_grid.addWidget(chk, idx // 3, idx % 3)
            self.quiet_category_checks[key] = chk
        quiet_layout.addLayout(quiet_grid)
        personal_layout.addWidget(quiet_group)
        calendar_form = QFormLayout()
        self.calendar_url = QLineEdit(self.config.calendar_url)
        self.calendar_url.setPlaceholderText("Google Calendar iCal URL (no OAuth)")
        self.imported_calendar = QLabel(
            "Downloaded calendar imported" if self.config.calendar_imported_ics
            else "No downloaded calendar imported")
        self.import_calendar = QPushButton("Import downloaded .ics…")
        self.import_calendar.clicked.connect(self._import_calendar)
        calendar_form.addRow("Calendar feed URL", self.calendar_url)
        calendar_form.addRow("Downloaded calendar", self.import_calendar)
        calendar_form.addRow("Import status", self.imported_calendar)
        personal_layout.addWidget(QLabel("Calendar (optional)"))
        personal_layout.addLayout(calendar_form)
        tabs.addTab(personal_tab, "Personal & calendar")

        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self._save)
        actions.rejected.connect(self.reject)
        root.addWidget(actions)
        self.schedule.currentIndexChanged.connect(self._refresh_schedule)
        self.add.clicked.connect(self._add_selection)
        self.remove.clicked.connect(self._remove_selection)
        self._schedule_loaded = False
        self._refresh_schedule()

    def _move_order(self, delta):
        row = self.order_list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.order_list.count():
            return
        item = self.order_list.takeItem(row)
        self.order_list.insertItem(target, item)
        self.order_list.setCurrentRow(target)

    def _restore_selected_hidden(self):
        row = self.hidden_list.currentRow()
        if 0 <= row < len(self.config.hidden_pages):
            self.config.hidden_pages.pop(row)
            self.hidden_list.takeItem(row)

    def _current_selections(self):
        schedule_id = self.schedule.currentData()
        if schedule_id == "all_day":
            return self.config.all_day
        return self.config.windows[int(schedule_id)].selections

    def _format_selection(self, item):
        stop_label = item.stop_id
        for choice in self.stop_provider(item.route_id) or []:
            ident, title = _choice(choice, "stop_id", "name")
            if ident == item.stop_id:
                stop_label = title
                break
        dir_label = item.direction_id
        for choice in self.direction_provider(item.route_id, item.stop_id) or []:
            ident, title = _choice(choice, "direction_id", "destination")
            if ident == item.direction_id:
                dir_label = title
                break
        return f"{item.route_id} · {stop_label} · {dir_label}"

    def _refresh_selections(self):
        self.selections.clear()
        items = self._current_selections()
        for index, item in enumerate(items, 1):
            self.selections.addItem(f"{index}. {self._format_selection(item)}")
        label = "All day" if self.schedule.currentData() == "all_day" else self.schedule.currentText()
        if items:
            self.selections_count.setText(f"{len(items)} bus arrival(s) in {label}")
        else:
            self.selections_count.setText(f"No bus arrivals added yet in {label}")

    def _refresh_schedule(self):
        self._commit_window_editor()
        self._refresh_selections()
        schedule_id = self.schedule.currentData()
        is_window = schedule_id != "all_day"
        self.window_editor.setVisible(is_window)
        if not is_window:
            self._schedule_loaded = False
            return
        window = self.config.windows[int(schedule_id)]
        self.window_name.setText(window.name)
        self.window_priority.setValue(window.priority)
        self.start_time.setTime(QTime(window.start_minute // 60, window.start_minute % 60))
        end_hour, end_minute = divmod(window.end_minute % 1440, 60)
        self.end_time.setTime(QTime(end_hour, end_minute))
        for index, check in self.weekday_checks.items():
            check.setChecked(index in window.weekdays)
        self._schedule_loaded = True
        self._loaded_window_id = int(schedule_id)

    def _commit_window_editor(self):
        if not getattr(self, "_schedule_loaded", False):
            return
        if not hasattr(self, "_loaded_window_id"):
            return
        window = self.config.windows[self._loaded_window_id]
        name = self.window_name.text().strip()
        if name:
            window.name = name
            idx = self.schedule.findData(self._loaded_window_id)
            if idx >= 0:
                self.schedule.setItemText(idx, name)
        window.priority = self.window_priority.value()
        start = self.start_time.time()
        end = self.end_time.time()
        window.start_minute = start.hour() * 60 + start.minute()
        window.end_minute = end.hour() * 60 + end.minute()
        if window.end_minute == 0:
            window.end_minute = 1440
        window.weekdays = [index for index, check in self.weekday_checks.items()
                           if check.isChecked()]

    def _add_selection(self):
        dialog = SelectionDialog(self, self.route_provider,
                                 self.stop_provider, self.direction_provider)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selection = dialog.selection
            choices = self._current_selections()
            if selection not in choices:
                choices.append(selection)
                self._refresh_selections()

    def _move_selection(self, step):
        row = self.selections.currentRow()
        choices = self._current_selections()
        target = row + step
        if row >= 0 and 0 <= target < len(choices):
            choices.insert(target, choices.pop(row))
            self._refresh_selections()
            self.selections.setCurrentRow(target)

    def _remove_selection(self):
        row = self.selections.currentRow()
        choices = self._current_selections()
        if 0 <= row < len(choices):
            del choices[row]
            self._refresh_selections()

    def _restore_hidden_pages(self):
        self.config.hidden_pages.clear()
        self.hidden_list.clear()

    def _save(self):
        self._commit_window_editor()
        self.config.greetings = {part: edit.text().strip()
                                 for part, edit in self.greetings.items()}
        self.config.reminders = [
            parse_reminder_line(line) for line in self.reminders.toPlainText().splitlines()
            if line.strip()
        ]
        try:
            self.config.countdowns = parse_countdown_lines(self.countdowns.toPlainText())
        except ValueError as exc:
            self.setWindowTitle(f"Check daily playlist — {exc}")
            QMessageBox.warning(self, "Invalid countdown",
                                f"{exc}\n\nUse: YYYY-MM-DD Label (or YYYY-MM-DD* Label to repeat yearly)")
            return
        self.config.lunar_solar_term_only = self.lunar_solar_term_only.isChecked()
        self.config.quiet_mode_enabled = self.quiet_mode_enabled.isChecked()
        qs = self.quiet_start.time()
        qe = self.quiet_end.time()
        self.config.quiet_start_minute = qs.hour() * 60 + qs.minute()
        self.config.quiet_end_minute = qe.hour() * 60 + qe.minute()
        self.config.quiet_categories = [
            key for key, chk in self.quiet_category_checks.items() if chk.isChecked()
        ]
        self.config.content_order = [
            str(self.order_list.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.order_list.count())
            if self.order_list.item(i).checkState() == Qt.CheckState.Checked
        ]
        self.config.weather_lang = str(self.weather_lang.currentData() or "en")
        self.config.aqhi_station = self.aqhi_station.text().strip() or "Kwai Chung"
        self.config.show_humidity = self.show_humidity.isChecked()
        self.config.show_weather_condition = self.show_weather_condition.isChecked()
        self.config.show_uv = self.show_uv.isChecked()
        self.config.show_rainfall = self.show_rainfall.isChecked()
        self.config.show_weather_icons = self.show_weather_icons.isChecked()
        self.config.show_weather_warnings = self.show_weather_warnings.isChecked()
        self.config.pack_weather = self.pack_weather.isChecked()
        self.config.news_lang = str(self.news_lang.currentData() or "both")
        self.config.news_limit = self.news_limit.value()
        self.config.news_mode = str(self.news_mode.currentData() or "pages")
        self.config.zh_multiseg_effect = str(self.zh_multiseg_effect.currentData() or "Static")
        self.config.section_effects = {
            key: str(combo.currentData() or "Auto")
            for key, combo in self.section_effects.items()
        }
        self.config.section_aligns = {
            key: str(combo.currentData() or "Auto")
            for key, combo in self.section_aligns.items()
        }
        self.config.section_indents = {
            key: spin.value()
            for key, spin in self.section_indents.items()
        }
        self.config.section_speeds = {
            key: spin.value()
            for key, spin in self.section_speeds.items()
        }
        self.config.section_durations = {
            key: spin.value()
            for key, spin in self.section_durations.items()
        }
        self.config.clock_format = self.clock_format.text().strip()
        self.config.show_greeting_time = self.show_greeting_time.isChecked()
        self.config.greeting_time_format = self.greeting_time_format.text().strip()
        self.config.morning_hour = self.morning_hour.value()
        self.config.afternoon_hour = self.afternoon_hour.value()
        self.config.evening_hour = self.evening_hour.value()
        self.config.night_hour = self.night_hour.value()
        self.config.priority_repeat = self.priority_repeat.value()
        self.config.bus_shorthand = self.bus_shorthand.isChecked()
        self.config.default_align = str(self.default_align.currentData() or "Auto")
        self.config.default_indent = self.default_indent.value()
        self.config.default_speed = self.default_speed.value()
        self.config.short_page_seconds = self.short_page_seconds.value()
        self.config.min_page_seconds = self.min_page_seconds.value()
        self.config.max_page_seconds = self.max_page_seconds.value()
        self.config.calendar_url = self.calendar_url.text().strip()
        try:
            validate_config(self.config)
        except ValueError as exc:
            self.setWindowTitle(f"Check daily playlist — {exc}")
            QMessageBox.warning(self, "Check daily playlist", str(exc))
            return
        self.accept()

    def _import_calendar(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Google Calendar download", "", "iCalendar files (*.ics);;All files (*)")
        if not path:
            return
        try:
            raw = Path(path).read_bytes()
            if len(raw) > 256 * 1024:
                raise ValueError("Downloaded calendar must be 256 KiB or smaller")
            text = raw.decode("utf-8-sig")
            titles = parse_ics_titles(text)
        except (OSError, UnicodeError, ValueError) as exc:
            self.imported_calendar.setText(f"Could not read calendar: {exc}")
            return
        self.config.calendar_imported_ics = text
        self.imported_calendar.setText(
            f"{len(titles)} events for today" if titles else "No events for today in this download")


class _ListItemCheck:
    """Thin adapter exposing QCheckBox-like isChecked/setChecked on a QListWidgetItem."""

    def __init__(self, item: QListWidgetItem):
        self._item = item

    def isChecked(self) -> bool:
        return self._item.checkState() == Qt.CheckState.Checked

    def setChecked(self, checked: bool) -> None:
        self._item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)


def _choice(item, identifier_field, title_field):
    if isinstance(item, (tuple, list)) and len(item) == 2:
        return str(item[0]), str(item[1])
    if isinstance(item, dict):
        return str(item[identifier_field]), str(item[title_field])
    return str(getattr(item, identifier_field)), str(getattr(item, title_field))
