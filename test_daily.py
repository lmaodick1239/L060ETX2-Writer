"""Pure schedule selection and destination shorthand tests."""
from datetime import datetime
import unittest

import display
from daily_dialog import SelectionDialog
from PySide6.QtWidgets import QApplication, QDialogButtonBox
from daily_model import (
    ArrivalSelection,
    DailyConfig,
    PriorityWindow,
    active_selections,
    default_daily_config,
    destination_shorthand,
    validate_config,
)
from daily_playlist import DailySnapshot, build_pages, is_daily_page_name, sync_pages


class DailyScheduleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_selection_dialog_discovers_second_direction_arriving_later(self):
        stops = [("stop-o1", "Stop O1")]
        directions = {("36B", "stop-o1"): [("O:1", "West Kowloon")]}
        dialog = SelectionDialog(
            None,
            lambda: ["36B"],
            lambda route_id: list(stops) if route_id == "36B" else [],
            lambda route_id, stop_id: list(directions.get((route_id, stop_id), [])),
        )
        self.assertEqual(dialog.direction.count(), 1)
        # Simulate inbound route-stop finishing after outbound
        stops.append(("stop-i1", "Stop I1"))
        directions[("36B", "stop-o1")].append(("I:1", "Lei Muk Shue"))
        dialog._refresh_options()
        self.assertEqual(dialog.stop.count(), 2)
        self.assertEqual(dialog.direction.count(), 2)
        dialog.reject()

    def test_selection_dialog_populates_stops_and_directions_for_a_route(self):
        route_stops = {"35A": [("stop-1", "Shek Chun House")]}
        route_directions = {("35A", "stop-1"): [("outbound", "Kwai Tsing")]}
        dialog = SelectionDialog(
            None,
            ["35A"],
            lambda route_id: route_stops[route_id],
            lambda route_id, stop_id: route_directions[(route_id, stop_id)],
        )

        self.assertEqual(dialog.route.currentText(), "35A")
        self.assertEqual(dialog.stop.currentData(), "stop-1")
        self.assertEqual(dialog.direction.currentData(), "outbound")
        self.assertEqual(dialog.direction.currentText(), "Kwai Tsing")
        self.assertEqual(dialog.selection,
                         ArrivalSelection("35A", "stop-1", "outbound"))

    def test_selection_dialog_accepts_typed_route_and_autopopulates_choices(self):
        route_stops = {"935": [("stop-kcc", "Kwai Chun Court")]}
        route_directions = {("935", "stop-kcc"): [("O:1", "Kwai Chung Court")]}
        dialog = SelectionDialog(
            None,
            lambda: ["31M", "935"],
            lambda route_id: route_stops.get(route_id, []),
            lambda route_id, stop_id: route_directions.get((route_id, stop_id), []),
        )

        self.assertTrue(dialog.route.isEditable())
        dialog.route.setEditText("935")
        dialog._load_stops()

        self.assertEqual(dialog.route.currentText(), "935")
        self.assertEqual(dialog.stop.currentData(), "stop-kcc")
        self.assertEqual(dialog.stop.currentText(), "Kwai Chun Court")
        self.assertEqual(dialog.direction.currentData(), "O:1")
        self.assertEqual(dialog.direction.currentText(), "Kwai Chung Court")
        self.assertTrue(dialog.actions.button(QDialogButtonBox.StandardButton.Ok).isEnabled())
        self.assertEqual(dialog.selection,
                         ArrivalSelection("935", "stop-kcc", "O:1"))
        dialog.reject()

    def test_daily_dialog_edits_priority_window_time(self):
        from daily_dialog import DailySetupDialog
        from PySide6.QtCore import QTime

        config = default_daily_config()
        dialog = DailySetupDialog(None, config, lambda: ["35A", "935", "31M"],
                                  lambda route_id: [], lambda route_id, stop_id: [])
        dialog.schedule.setCurrentIndex(1)
        self.assertEqual(dialog.start_time.time().toString("HH:mm"), "07:00")
        dialog.start_time.setTime(QTime(7, 15))
        dialog.schedule.setCurrentIndex(2)
        self.assertEqual(dialog.config.windows[0].start_minute, 7 * 60 + 15)
        dialog.schedule.setCurrentIndex(1)
        dialog._save()
        self.assertEqual(dialog.config.windows[0].start_minute, 7 * 60 + 15)

    def test_saturday_priority_keeps_all_day_arrivals(self):
        ordinary = ArrivalSelection("40P", "stop-a", "outbound")
        saturday = [
            ArrivalSelection("935", "stop-b", "outbound"),
            ArrivalSelection("31M", "stop-c", "outbound"),
        ]
        config = DailyConfig(
            all_day=[ordinary, *saturday],
            windows=[
                PriorityWindow("weekend", [5, 6], 0, 1440,
                               [ArrivalSelection("35A", "stop-d", "outbound")],
                               ["35A", "31M"], 0),
                PriorityWindow("Saturday morning", [5], 420, 510,
                               saturday, ["935", "31M"], 10),
            ],
            greetings={},
            content_order=[],
            reminders=[],
        )

        selected = active_selections(config, datetime(2026, 12, 26, 7, 30))

        self.assertEqual(selected, [*saturday, *saturday, ordinary])

    def test_three_or_more_words_use_initials(self):
        self.assertEqual(destination_shorthand("Kwai Chun Court"), "KCC")

    def test_two_words_use_two_letters_then_initial(self):
        self.assertEqual(destination_shorthand("Yuen Long"), "YUL")

    def test_one_word_uses_first_three_letters(self):
        self.assertEqual(destination_shorthand("Central"), "CEN")

    def test_default_windows_seed_the_requested_routes_and_times(self):
        config = default_daily_config()
        self.assertEqual(
            [(w.weekdays, w.start_minute, w.end_minute, w.suggested_routes)
             for w in config.windows],
            [
                ([5], 420, 510, ["935", "31M"]),
                ([0, 1, 2, 3, 4], 720, 840, ["35A", "36B"]),
                ([5, 6], 0, 1440, ["35A", "31M"]),
            ],
        )

    def test_priority_window_includes_start_and_excludes_end(self):
        priority = ArrivalSelection("935", "stop-a", "outbound")
        ordinary = ArrivalSelection("40P", "stop-b", "outbound")
        config = DailyConfig(
            all_day=[ordinary],
            windows=[PriorityWindow("Saturday morning", [5], 420, 510,
                                    [priority], ["935"], 10)],
        )
        self.assertEqual(active_selections(config, datetime(2026, 12, 26, 7, 0)),
                         [priority, priority, ordinary])
        self.assertEqual(active_selections(config, datetime(2026, 12, 26, 8, 30)),
                         [ordinary])

    def test_invalid_schedule_is_rejected(self):
        config = DailyConfig(
            windows=[PriorityWindow("Bad day", [7], 0, 60, [], ["35A"])],
        )
        with self.assertRaises(ValueError):
            validate_config(config)

    def test_both_directions_render_as_separate_upward_arrival_pages(self):
        outbound = ArrivalSelection("35A", "stop-1", "outbound")
        inbound = ArrivalSelection("35A", "stop-1", "inbound")
        config = DailyConfig(
            all_day=[outbound, inbound],
            greetings={},
            content_order=["bus"],
            reminders=[],
        )
        snapshot = DailySnapshot(
            arrivals={
                ("35A", "stop-1", "outbound"): [("Yuen Long", 4)],
                ("35A", "stop-1", "inbound"): [("Central", 7)],
            },
            weather="", headlines=[], event_titles=[], fallbacks={},
        )

        pages = build_pages(config, snapshot, datetime(2026, 12, 20, 9, 0))

        self.assertEqual([page.name for page in pages], [
            "bus:35A:stop-1:outbound:1", "bus:35A:stop-1:inbound:1",
        ])
        self.assertEqual([page.regions[0].text for page in pages],
                         ["35A YUL 4m", "35A CEN 7m"])
        self.assertTrue(all(page.regions[0].effect == "Up" for page in pages))

    def test_bus_schedule_reordering_keeps_selection_and_saves_order(self):
        from daily_dialog import DailySetupDialog
        config = default_daily_config()
        first = ArrivalSelection("35A", "s1", "O:1")
        second = ArrivalSelection("31M", "s2", "O:1")
        config.all_day = [first, second]
        dialog = DailySetupDialog(None, config, lambda: [], lambda r: [], lambda r, s: [])
        dialog.selections.setCurrentRow(1)
        dialog._move_selection(-1)
        self.assertEqual(dialog.selections.currentRow(), 0)
        self.assertTrue(dialog.selections.item(0).text().startswith("1. 31M"))
        dialog._save()
        self.assertEqual(dialog.config.all_day, [second, first])
        self.assertEqual(config.all_day, [first, second])

    def test_bus_slots_survive_missing_and_identical_arrivals(self):
        now = datetime(2026, 12, 22, 8)
        keys = [("35A", "s1", "O:1"), ("31M", "s2", "O:1"), ("31M", "s3", "O:1")]
        cfg = DailyConfig(all_day=[ArrivalSelection(*key) for key in keys], content_order=["bus"])
        snap = DailySnapshot(arrivals={keys[2]: [("Central", 4)], keys[0]: []})
        pages = build_pages(cfg, snap, now)
        names = ["bus:" + ":".join(key) + ":1" for key in keys]
        self.assertEqual([p.name for p in pages], names)
        self.assertEqual([p.regions[0].text for p in pages], ["35A No ETA", "31M No ETA", "31M CEN 4m"])
        snap.arrivals[keys[1]] = [("Central", 4)]
        snap.arrivals[keys[0]] = [("Jordan", 0)]
        refreshed = sync_pages(pages, cfg, snap, now)
        self.assertEqual([p.name for p in refreshed], names)
        self.assertEqual([p.regions[0].text for p in refreshed], ["35A JOR 0m", "31M CEN 4m", "31M CEN 4m"])

    def test_chinese_eta_destination_keeps_chinese_and_scrolls_up(self):
        selection = ArrivalSelection("35A", "stop-1", "outbound")
        config = DailyConfig(all_day=[selection], content_order=["bus"])
        snapshot = DailySnapshot(
            arrivals={("35A", "stop-1", "outbound"): [("安蔭", 4)]},
        )
        pages = build_pages(config, snapshot, datetime(2026, 12, 20, 9, 0))
        self.assertEqual(pages[0].regions[0].text, "35A 安蔭 4m")
        self.assertEqual(pages[0].regions[0].effect, "Up")

    def test_sync_pages_drops_stale_headline_pages_when_snapshot_is_shorter(self):
        config = DailyConfig(content_order=["headline"])
        existing = [
            display.Page("headline:1", 10, [display.Region("Old EN", effect="Left")]),
            display.Page("headline:6", 8, [display.Region("舊中文新聞", effect="Up", speed=10)]),
        ]
        snapshot = DailySnapshot(headlines=["Fresh EN headline"])
        synced = sync_pages(existing, config, snapshot, datetime(2026, 12, 20, 9, 0))
        self.assertEqual([p.name for p in synced], ["headline:1"])
        self.assertEqual(synced[0].regions[0].text, "Fresh EN headline")
        self.assertEqual(synced[0].regions[0].effect, "Left")

    def test_chinese_scrolls_up_english_scrolls_left_and_each_news_item_is_a_page(self):
        config = DailyConfig(
            greetings={"morning": "早晨"},
            content_order=["greeting", "headline", "reminder"],
            reminders=["Bring umbrella", "記得帶傘"],
        )
        snapshot = DailySnapshot(headlines=["First headline", "Second headline"])

        pages = build_pages(config, snapshot, datetime(2026, 12, 20, 9, 0))

        self.assertEqual([(p.name, p.regions[0].text, p.regions[0].effect) for p in pages], [
            ("greeting:morning", "早晨", "Static"),
            ("headline:1", "First headline", "Left"),
            ("headline:2", "Second headline", "Left"),
            ("reminder:1", "Bring umbrella", "Left"),
            ("reminder:2", "記得帶傘", "Up"),
        ])
        self.assertEqual(len(pages[0].regions), 2)
        self.assertEqual(pages[0].regions[1].source, "Clock")
        self.assertEqual(pages[0].regions[1].clock, "%d %H:%M")

    def test_horizontal_reminders_keep_one_page_per_active_line(self):
        from daily_model import ScheduledReminder
        text = "明早 08:30 記得帶齊文件，準時到達車站！"
        now = datetime(2026, 12, 22, 8, 0)
        config = DailyConfig(
            content_order=["reminder"],
            reminders=[ScheduledReminder(text, [1], 420, 540), "Keys"],
        )
        split = build_pages(config, DailySnapshot(), now)
        self.assertGreater(len(split), 2)
        for effect, multi, expected in (("Left", "Static", "Left"), ("Right", "Up", "Right"),
                                        ("Auto", "Left", "Left")):
            with self.subTest(effect=effect):
                config.section_effects["reminder"] = effect
                config.zh_multiseg_effect = multi
                pages = sync_pages(split, config, DailySnapshot(), now, apply_section_settings=True)
                self.assertEqual([(p.name, p.regions[0].text) for p in pages],
                                 [("reminder:1", text), ("reminder:2", "Keys")])
                self.assertEqual(pages[0].regions[0].effect, expected)

        config.section_effects["reminder"] = "Up"
        pages = build_pages(config, DailySnapshot(), now)
        self.assertEqual([p.regions[0].text for p in pages], [p.regions[0].text for p in split])

    def test_non_bus_content_uses_configured_order(self):
        config = DailyConfig(
            greetings={"afternoon": "午安"},
            content_order=["clock", "weather", "headline", "greeting", "reminder", "calendar"],
            reminders=["Buy milk"],
        )
        snapshot = DailySnapshot(
            weather="23C sunny", headlines=["RTHK headline"],
            event_titles=["Family dinner"],
        )

        pages = build_pages(config, snapshot, datetime(2026, 12, 20, 13, 0))

        self.assertEqual([page.regions[0].text for page in pages], [
            "13:00  20-12", "23C sunny", "RTHK headline", "午安", "Buy milk", "Family dinner",
        ])
        self.assertTrue(all(display.render(page, 0).size == (144, 16) for page in pages))

    def test_section_animation_overrides_and_dialog(self):
        from daily_dialog import DailySetupDialog

        config = default_daily_config()
        config.section_effects = {
            "clock": "Fade",
            "weather": "Static",
            "bus": "Left",
            "headline": "Up",
            "greeting": "Blink",
            "reminder": "Static",
            "calendar": "Fade",
        }
        config.section_aligns = {"clock": "Left", "greeting": "Right", "weather": "Center"}
        config.section_indents = {"clock": 4, "greeting": 6, "weather": 2}
        selection = ArrivalSelection("35A", "stop-1", "outbound")
        config.all_day = [selection]
        config.reminders = ["Bring umbrella"]
        snapshot = DailySnapshot(
            arrivals={("35A", "stop-1", "outbound"): [("Tsuen Wan", 4)]},
            weather="23C sunny",
            headlines=["Headline"],
            event_titles=["Meeting"],
        )
        built = {
            p.name: p.regions[0]
            for p in build_pages(config, snapshot, datetime(2026, 12, 20, 9, 0))
        }
        pages = {name: region.effect for name, region in built.items()}
        self.assertEqual(pages["clock"], "Fade")
        self.assertEqual(pages["weather"], "Static")
        self.assertEqual(pages["bus:35A:stop-1:outbound:1"], "Left")
        self.assertEqual(pages["headline:1"], "Up")
        self.assertEqual(pages["greeting:morning"], "Blink")
        self.assertEqual(pages["reminder:1"], "Static")
        self.assertEqual(pages["calendar:1"], "Fade")
        self.assertEqual((built["clock"].align, built["clock"].x, built["clock"].w), ("Left", 4, 140))
        self.assertEqual((built["greeting:morning"].align, built["greeting:morning"].x, built["greeting:morning"].w),
                         ("Right", 0, 82))
        self.assertEqual((built["weather"].align, built["weather"].x, built["weather"].w), ("Center", 2, 140))

        dialog = DailySetupDialog(None, config, lambda: [], lambda r: [], lambda r, s: [])
        self.assertEqual(set(dialog.section_effects), {
            "clock", "lunar", "weather", "forecast", "aqhi", "bus",
            "headline", "greeting", "reminder", "countdown", "holiday", "calendar",
        })
        self.assertEqual(set(dialog.section_aligns), set(dialog.section_effects))
        self.assertEqual(set(dialog.section_indents), set(dialog.section_effects))
        idx = dialog.section_effects["greeting"].findData("Static")
        dialog.section_effects["greeting"].setCurrentIndex(idx)
        dialog.section_aligns["greeting"].setCurrentIndex(dialog.section_aligns["greeting"].findData("Left"))
        dialog.section_indents["greeting"].setValue(8)
        dialog._save()
        self.assertEqual(dialog.config.section_effects["greeting"], "Static")
        self.assertEqual(dialog.config.section_aligns["greeting"], "Left")
        self.assertEqual(dialog.config.section_indents["greeting"], 8)

        bad = default_daily_config()
        bad.section_effects["greeting"] = "Spin"
        with self.assertRaises(ValueError):
            validate_config(bad)
        bad_align = default_daily_config()
        bad_align.section_aligns["greeting"] = "Justify"
        with self.assertRaises(ValueError):
            validate_config(bad_align)
        bad_indent = default_daily_config()
        bad_indent.section_indents["greeting"] = 99
        with self.assertRaises(ValueError):
            validate_config(bad_indent)

    def test_greeting_dayparts_cover_midnight_and_night_fallback(self):
        config = default_daily_config()
        config.show_greeting_time = False
        cases = [
            (0, "greeting:night", "早抖"),
            (4, "greeting:night", "早抖"),
            (5, "greeting:morning", "早晨"),
            (11, "greeting:morning", "早晨"),
            (12, "greeting:afternoon", "午安"),
            (17, "greeting:afternoon", "午安"),
            (18, "greeting:evening", "晚安"),
            (21, "greeting:evening", "晚安"),
            (22, "greeting:night", "早抖"),
            (23, "greeting:night", "早抖"),
        ]
        for hour, expected_name, expected_text in cases:
            pages = {p.name: p for p in build_pages(config, DailySnapshot(), datetime(2026, 12, 23, hour, 6))}
            self.assertIn(expected_name, pages, f"hour={hour}")
            self.assertEqual(pages[expected_name].regions[0].text, expected_text, f"hour={hour}")
        # Older configs without a night greeting fall back to evening instead of morning.
        config.greetings.pop("night")
        pages = {p.name: p for p in build_pages(config, DailySnapshot(), datetime(2026, 12, 23, 0, 6))}
        self.assertEqual(pages["greeting:night"].regions[0].text, "晚安")

    def test_extended_daily_fields_apply_and_persist(self):
        from daily_dialog import DailySetupDialog

        config = default_daily_config()
        config.clock_format = "%H:%M"
        config.show_greeting_time = False
        config.afternoon_hour = 11
        config.evening_hour = 17
        config.priority_repeat = 3
        config.bus_shorthand = False
        config.section_speeds = {"headline": 24}
        config.section_durations = {"clock": 9}
        selection = ArrivalSelection("35A", "stop-1", "outbound")
        config.all_day = [selection]
        config.windows[0].selections = [selection]
        config.windows[0].weekdays = [5]
        config.windows[0].start_minute = 0
        config.windows[0].end_minute = 1440
        snapshot = DailySnapshot(
            arrivals={("35A", "stop-1", "outbound"): [("Tsuen Wan", 4)]},
            headlines=["Breaking news"],
        )
        pages = {
            p.name: p
            for p in build_pages(config, snapshot, datetime(2026, 12, 26, 11, 30))
        }
        self.assertEqual(pages["clock"].regions[0].text, "11:30")
        self.assertEqual(pages["clock"].seconds, 9)
        self.assertIn("greeting:afternoon", pages)
        self.assertEqual(pages["greeting:afternoon"].regions[0].text, "午安")
        self.assertEqual(pages["headline:1"].regions[0].speed, 24)
        self.assertEqual(pages["bus:35A:stop-1:outbound:1"].regions[0].text, "35A Tsuen Wan 4m")
        self.assertNotIn("bus:35A:stop-1:outbound:2", pages)

        dialog = DailySetupDialog(None, config, lambda: [], lambda r: [], lambda r, s: [])
        dialog.clock_format.setText("%d/%m %H:%M")
        dialog.show_greeting_time.setChecked(True)
        dialog.greeting_time_format.setText("%H:%M")
        dialog.priority_repeat.setValue(1)
        dialog.bus_shorthand.setChecked(True)
        dialog.section_speeds["clock"].setValue(20)
        dialog.section_durations["clock"].setValue(7)
        dialog.schedule.setCurrentIndex(1)
        dialog.window_name.setText("Sat custom")
        dialog.window_priority.setValue(25)
        dialog._save()
        self.assertEqual(dialog.config.clock_format, "%d/%m %H:%M")
        self.assertTrue(dialog.config.show_greeting_time)
        self.assertEqual(dialog.config.greeting_time_format, "%H:%M")
        self.assertEqual(dialog.config.priority_repeat, 1)
        self.assertTrue(dialog.config.bus_shorthand)
        self.assertEqual(dialog.config.section_speeds["clock"], 20)
        self.assertEqual(dialog.config.section_durations["clock"], 7)
        self.assertEqual(dialog.config.windows[0].name, "Sat custom")
        self.assertEqual(dialog.config.windows[0].priority, 25)

    def test_news_scroll_mode_concats_into_single_l2_page(self):
        from daily_dialog import DailySetupDialog

        config = default_daily_config()
        config.content_order = ["headline"]
        config.news_mode = "pages"
        snapshot = DailySnapshot(headlines=["First news", "第二條新聞", "Third item"])
        now = datetime(2026, 12, 20, 17, 45)
        paged = build_pages(config, snapshot, now)
        self.assertEqual(len(paged), 3)

        config.news_mode = "scroll"
        scrolled = build_pages(config, snapshot, now)
        self.assertEqual(len(scrolled), 1)
        page = scrolled[0]
        self.assertEqual(page.name, "headline:1")
        self.assertEqual(page.regions[0].text, "First news   ·   第二條新聞   ·   Third item")
        self.assertEqual(display.native_effect(page), "L2")

        # Switching from pages -> scroll drops stale headline:2..N
        synced = sync_pages(paged, config, snapshot, now, apply_section_settings=True)
        self.assertEqual([p.name for p in synced], ["headline:1"])
        self.assertEqual(display.native_effect(synced[0]), "L2")

        dialog = DailySetupDialog(None, config, lambda: [], lambda r: [], lambda r, s: [])
        self.assertEqual(dialog.news_mode.currentData(), "scroll")
        dialog.news_mode.setCurrentIndex(dialog.news_mode.findData("pages"))
        dialog._save()
        self.assertEqual(dialog.config.news_mode, "pages")

        bad = default_daily_config()
        bad.news_mode = "ticker"
        with self.assertRaises(ValueError):
            validate_config(bad)

    def test_default_align_and_apply_section_settings_on_sync(self):
        config = default_daily_config()
        config.default_align = "Left"
        config.default_indent = 3
        config.section_aligns = {"greeting": "Right"}
        config.section_indents = {"greeting": 5}
        snapshot = DailySnapshot(weather="23C sunny", headlines=["Headline"])
        now = datetime(2026, 12, 20, 9, 0)
        pages = build_pages(config, snapshot, now)
        by_name = {p.name: p.regions[0] for p in pages}
        self.assertEqual((by_name["clock"].align, by_name["clock"].x, by_name["clock"].w),
                         ("Left", 3, 141))
        self.assertEqual((by_name["headline:1"].align, by_name["headline:1"].x, by_name["headline:1"].w),
                         ("Left", 3, 141))
        self.assertEqual((by_name["greeting:morning"].align, by_name["greeting:morning"].x, by_name["greeting:morning"].w),
                         ("Right", 0, 83))

        config.default_align = "Right"
        config.default_indent = 4
        synced_keep = sync_pages(pages, config, snapshot, now)
        self.assertEqual(next(p for p in synced_keep if p.name == "clock").regions[0].align, "Left")
        synced_apply = sync_pages(pages, config, snapshot, now, apply_section_settings=True)
        clock = next(p for p in synced_apply if p.name == "clock").regions[0]
        self.assertEqual((clock.align, clock.x, clock.w), ("Right", 0, 140))

        # Reordering content_order applies when apply_section_settings=True
        config.content_order = ["greeting", "headline", "clock", "weather"]
        reordered = sync_pages(synced_apply, config, snapshot, now, apply_section_settings=True)
        self.assertEqual(
            [p.name for p in reordered],
            ["greeting:morning", "headline:1", "clock", "weather"],
        )

    def test_live_fallbacks_are_used_when_values_are_missing(self):
        selection = ArrivalSelection("35A", "stop-1", "outbound")
        config = DailyConfig(
            all_day=[selection],
            content_order=["bus", "weather", "headline"],
        )
        snapshot = DailySnapshot(fallbacks={
            "bus:35A:stop-1:outbound": "35A ETA pending",
            "weather": "HKO unavailable",
            "headline": "No RTHK headline",
        })

        pages = build_pages(config, snapshot, datetime(2026, 12, 20, 9, 0))

        self.assertEqual([page.regions[0].text for page in pages], [
            "35A ETA pending", "HKO unavailable", "No RTHK headline",
        ])

    def test_sync_pages_preserves_custom_layout_order_extra_regions_and_custom_pages(self):
        config = DailyConfig(
            content_order=["weather", "clock", "reminder"],
            reminders=["Bring umbrella"],
        )
        custom_page = display.Page("Banner", 5, [display.Region("Welcome", effect="Fade")])
        existing = [
            display.Page("clock", 7, [
                display.Region("08:00  20-12", x=20, y=0, w=100, h=16,
                               align="Left", effect="Static", speed=10),
                display.Region("HK", x=0, y=0, w=20, h=16, effect="Static"),
            ]),
            custom_page,
            display.Page("weather", 12, [
                display.Region("old weather", effect="Left", speed=24, align="Right"),
            ]),
            display.Page("headline:1", 10, [display.Region("Stale headline")]),
        ]
        snapshot = DailySnapshot(weather="25C clear")

        synced = sync_pages(existing, config, snapshot, datetime(2026, 12, 20, 9, 15))

        # Daily pages follow content_order ["weather", "clock", "reminder"],
        # while custom page "Banner" stays at its original index (1).
        self.assertEqual([p.name for p in synced], ["weather", "Banner", "clock", "reminder:1"])
        # Weather layout preserved, live text and duration updated (288 cols / 56 px/s -> 6 s)
        self.assertEqual(synced[0].seconds, 6)
        self.assertEqual(synced[0].regions[0].text, "25C clear")
        self.assertEqual(synced[0].regions[0].effect, "Left")
        self.assertEqual(synced[0].regions[0].speed, 24)
        self.assertEqual(synced[0].regions[0].align, "Right")
        # Custom page untouched
        self.assertEqual(synced[1], custom_page)
        # Custom layout and extra region preserved; primary Text and duration refreshed
        self.assertEqual(synced[2].seconds, 4)
        self.assertEqual(len(synced[2].regions), 2)
        self.assertEqual(synced[2].regions[0].text, "09:15  20-12")
        self.assertEqual(synced[2].regions[0].x, 20)
        self.assertEqual(synced[2].regions[0].w, 100)
        self.assertEqual(synced[2].regions[0].effect, "Static")
        self.assertEqual(synced[2].regions[1].text, "HK")
        # Stale headline dropped, new reminder appended
        self.assertEqual(synced[3].regions[0].text, "Bring umbrella")
        self.assertTrue(is_daily_page_name("headline:1"))
        self.assertFalse(is_daily_page_name("Banner"))

    def test_sync_pages_respects_non_text_source_on_daily_page(self):
        config = DailyConfig(content_order=["clock"])
        existing = [display.Page("clock", 6, [display.Region(source="Clock", clock="HH:mm")])]

        synced = sync_pages(existing, config, DailySnapshot(), datetime(2026, 12, 20, 9, 15))

        self.assertEqual(synced[0].regions[0].source, "Clock")
        self.assertEqual(synced[0].regions[0].clock, "HH:mm")

    def test_new_warnings_are_inserted_right_after_weather(self):
        config = DailyConfig(content_order=["clock", "weather", "headline"])
        existing = [
            display.Page("clock", 5, [display.Region("09:00  20-12")]),
            display.Page("weather", 5, [display.Region("13°C  77%")]),
            display.Page("headline:1", 5, [display.Region("News item")]),
        ]
        snapshot = DailySnapshot(
            weather="13°C  77%",
            weather_icon="rain",
            weather_warnings=[("Cold Weather Warning", "therm_cold")],
            headlines=["News item"],
        )
        synced = sync_pages(existing, config, snapshot, datetime(2026, 12, 20, 9, 0))
        self.assertEqual([p.name for p in synced], ["clock", "weather", "warning:1", "headline:1"])

    def test_hidden_pages_stay_deleted_across_sync(self):
        config = DailyConfig(
            content_order=["clock", "weather", "headline"],
            hidden_pages=["clock", "headline:1"],
        )
        snapshot = DailySnapshot(weather="13°C  RH 77%", headlines=["News one", "News two"])
        pages = build_pages(config, snapshot, datetime(2026, 12, 20, 9, 0))
        self.assertEqual([p.name for p in pages], ["weather", "headline:2"])
        synced = sync_pages([], config, snapshot, datetime(2026, 12, 20, 9, 0))
        self.assertEqual([p.name for p in synced], ["weather", "headline:2"])

    def test_empty_sections_are_omitted_without_placeholders(self):
        config = DailyConfig(
            all_day=[ArrivalSelection("35A", "stop-1", "O:1")],
            greetings={"morning": "早晨"},
            content_order=["bus", "clock", "weather", "headline", "greeting", "reminder", "calendar"],
        )
        pages = build_pages(config, DailySnapshot(), datetime(2026, 12, 20, 9, 0))
        self.assertEqual([p.name for p in pages], ["clock", "greeting:morning"])

    def test_chinese_news_auto_segments_to_fit_display_width(self):
        from daily_playlist import segment_chinese_text
        title = "強烈季候風信號生效　長洲錄得最高陣風為每小時97公里"
        segments = segment_chinese_text(title)
        self.assertEqual(segments, ["強烈季候風信號生效", "長洲錄得最高陣風", "為每小時97公里"])
        f = display.font(16)
        self.assertTrue(all(f.getlength(s) <= 144 for s in segments))
        pages = build_pages(
            DailyConfig(content_order=["headline"]),
            DailySnapshot(headlines=[title]),
            datetime(2026, 12, 20, 9, 0),
        )
        self.assertEqual([p.regions[0].text for p in pages], segments)
        self.assertTrue(all(p.regions[0].effect == "Static" for p in pages))

    def test_weather_icon_and_warning_pages_render_as_bitmap_plus_text(self):
        config = DailyConfig(content_order=["weather"])
        snapshot = DailySnapshot(
            weather="28°C  RH 88%  Thunderstorm  Rain 12mm",
            weather_icon="storm",
            weather_warnings=[("Amber Rainstorm Warning Signal", "rain")],
        )
        pages = build_pages(config, snapshot, datetime(2026, 12, 20, 9, 0))
        self.assertEqual([p.name for p in pages], ["weather", "warning:1"])
        self.assertEqual([r.source for r in pages[0].regions], ["Bitmap", "Text"])
        self.assertEqual(pages[0].regions[0].w, 16)
        self.assertEqual(pages[0].regions[1].x, 18)
        self.assertEqual(pages[1].regions[1].text, "Amber Rainstorm Warning Signal")
        self.assertTrue(all(display.render(page, 0).size == (144, 16) for page in pages))
        self.assertTrue(is_daily_page_name("warning:1"))

        fire_pages = build_pages(
            config,
            DailySnapshot(weather_warnings=[("黃色火災危險警告", "fire_yellow"), ("紅色火災危險警告", "fire_red")]),
            datetime(2026, 12, 20, 9, 0),
        )
        warnings = [p for p in fire_pages if p.name.startswith("warning:")]
        self.assertEqual(
            [(p.name, [r.source for r in p.regions], p.regions[1].x, p.regions[1].w, p.regions[1].text) for p in warnings],
            [
                ("warning:1", ["Bitmap", "Text"], 16, 128, "黃色火災危險警告"),
                ("warning:2", ["Bitmap", "Text"], 16, 128, "紅色火災危險警告"),
            ],
        )

    def test_36b_west_kowloon_uses_short_chinese_destination(self):
        outbound = ArrivalSelection("36B", "stop-o1", "O:1")
        inbound = ArrivalSelection("36B", "stop-i1", "I:1")
        config = DailyConfig(all_day=[outbound, inbound], content_order=["bus"])
        for raw_dest in ("佐敦(西九龍站)", "高鐵(西九龍站)", "Jordan (West Kowloon Station)"):
            snapshot = DailySnapshot(arrivals={
                ("36B", "stop-o1", "O:1"): [(raw_dest, 6)],
                ("36B", "stop-i1", "I:1"): [("梨木樹", 4)],
            })
            pages = build_pages(config, snapshot, datetime(2026, 12, 20, 12, 30))
            self.assertEqual([p.regions[0].text for p in pages], ["36B 西九龍站 6m", "36B 梨木樹 4m"])

    def test_auto_seconds_tracks_flippyandroid_speed_tiers(self):
        from daily_playlist import _auto_seconds
        long_text = "A" * 100
        # Full-width Left uses L1 (28 px/s), L2 (56 px/s), L3 (133 px/s)
        t_l1 = _auto_seconds(long_text, "Left", 144, 8)
        t_l2 = _auto_seconds(long_text, "Left", 144, 16)
        t_l3 = _auto_seconds(long_text, "Left", 144, 32)
        self.assertGreater(t_l1, t_l2)
        self.assertGreater(t_l2, t_l3)
        # Short full-width Left at slow L1 still gets enough time to finish scrolling
        self.assertGreater(_auto_seconds("Short headline", "Left", 144, 8), 5)
        # Up accounts for U1 (2.29 s) > U2 (1.14 s) > U3 (0.57 s)
        t_u1 = _auto_seconds("35A 尖沙咀東 2m", "Up", 144, 8)
        t_u2 = _auto_seconds("35A 尖沙咀東 2m", "Up", 144, 16)
        t_u3 = _auto_seconds("35A 尖沙咀東 2m", "Up", 144, 32)
        self.assertGreater(t_u1, t_u2)
        self.assertGreaterEqual(t_u2, t_u3)
        # Scroll news mode respects config.default_speed when headline speed is not overridden
        config = DailyConfig(content_order=["headline"], news_mode="scroll", default_speed=32)
        pages = build_pages(config, DailySnapshot(headlines=[long_text]), datetime(2026, 12, 20, 9, 0))
        self.assertEqual(pages[0].regions[0].speed, 32)
        self.assertEqual(pages[0].seconds, t_l3)

    def test_sync_pages_keeps_defined_stages_across_live_changes(self):
        bus_31m = ArrivalSelection("31M", "s1", "O:1")
        bus_35a = ArrivalSelection("35A", "s2", "O:1")
        bus_36b = ArrivalSelection("36B", "s3", "O:1")
        config = DailyConfig(
            all_day=[bus_31m, bus_35a],
            windows=[
                PriorityWindow("Weekday midday", [0, 1, 2, 3, 4], 12 * 60, 14 * 60,
                               [bus_35a, bus_36b], ["35A", "36B"], 0),
            ],
            greetings={"morning": "早晨", "afternoon": "午安"},
            content_order=["greeting", "clock", "bus", "weather", "reminder", "headline"],
            reminders=["Take umbrella"],
        )
        # Start with scrambled morning pages
        existing = [
            display.Page("headline:1", 5, [display.Region("Old news")]),
            display.Page("weather", 5, [display.Region("13°C")]),
            display.Page("bus:31M:s1:O:1:1", 5, [display.Region("31M 葵芳站 2m")]),
            display.Page("greeting:morning", 5, [display.Region("早晨")]),
            display.Page("clock", 5, [display.Region("11:59")]),
        ]
        # Cross into afternoon + weekday midday priority window + warning appears
        snapshot = DailySnapshot(
            arrivals={
                ("31M", "s1", "O:1"): [("葵芳站", 4)],
                ("35A", "s2", "O:1"): [("尖沙咀東", 2)],
                ("36B", "s3", "O:1"): [("高鐵(西九龍站)", 5)],
            },
            weather="14°C",
            weather_warnings=[("寒冷天氣警告", "therm_cold")],
            headlines=["Fresh news"],
        )
        synced = sync_pages(existing, config, snapshot, datetime(2026, 12, 21, 12, 5))
        self.assertEqual(
            [p.name for p in synced],
            [
                "greeting:afternoon",
                "clock",
                "bus:35A:s2:O:1:1",
                "bus:36B:s3:O:1:1",
                "bus:31M:s1:O:1:1",
                "weather",
                "warning:1",
                "reminder:1",
                "headline:1",
            ],
        )

    def test_bus_pages_are_deduplicated(self):
        bus_35a = ArrivalSelection("35A", "s2", "O:1")
        bus_36b = ArrivalSelection("36B", "s3", "O:1")
        bus_31m = ArrivalSelection("31M", "s1", "O:1")
        config = DailyConfig(
            all_day=[bus_31m, bus_35a, bus_31m],
            windows=[
                PriorityWindow("Weekday midday", [0, 1, 2, 3, 4], 12 * 60, 14 * 60,
                               [bus_35a, bus_36b, bus_35a], ["35A", "36B"], 0),
            ],
            content_order=["bus"],
            priority_repeat=3,
        )
        snapshot = DailySnapshot(arrivals={
            ("35A", "s2", "O:1"): [("尖沙咀東", 2)],
            ("36B", "s3", "O:1"): [("高鐵(西九龍站)", 5)],
            ("31M", "s1", "O:1"): [("葵芳站", 4)],
        })
        pages = build_pages(config, snapshot, datetime(2026, 12, 21, 12, 30))
        self.assertEqual(
            [(p.name, p.regions[0].text) for p in pages],
            [
                ("bus:35A:s2:O:1:1", "35A 尖沙咀東 2m"),
                ("bus:36B:s3:O:1:1", "36B 西九龍站 5m"),
                ("bus:31M:s1:O:1:1", "31M 葵芳站 4m"),
            ],
        )

        # Long news_mode="scroll" is not truncated by max_page_seconds=45
        long_news = ["天文台料今晚明早天氣寒冷市區最低氣溫約8度新界嚴寒"] * 8
        scroll_cfg = DailyConfig(content_order=["headline"], news_mode="scroll",
                                 default_speed=16, max_page_seconds=45)
        scroll_pages = build_pages(scroll_cfg, DailySnapshot(headlines=long_news), datetime(2026, 12, 20, 9, 0))
        self.assertGreater(scroll_pages[0].seconds, 45)

    def test_demo_includes_daily_profile(self):
        lists = display.demo()
        names = [p.name for p in lists]
        self.assertIn("Daily", names)
        daily = next(p for p in lists if p.name == "Daily")
        self.assertIsNotNone(daily.daily)
        self.assertTrue(len(daily.pages) >= 1)


class PhaseOneDailyAdditionsTests(unittest.TestCase):
    def test_scheduled_reminders_filter_weekday_and_window(self):
        from daily_model import (
            ScheduledReminder, active_reminders, format_reminder_line, parse_reminder_line,
        )
        rem_weekday = ScheduledReminder("Morning prep", weekdays=[0, 1, 2, 3, 4], start_minute=420, end_minute=540)
        rem_overnight = ScheduledReminder("Lock door", weekdays=[], start_minute=23 * 60, end_minute=7 * 60)
        cfg = DailyConfig(
            content_order=["reminder"],
            reminders=["Always on", rem_weekday, rem_overnight],
        )
        # Tuesday 2026-12-22 08:00 -> Always on + Morning prep
        self.assertEqual(active_reminders(cfg, datetime(2026, 12, 22, 8, 0)), ["Always on", "Morning prep"])
        # Tuesday 2026-12-22 23:30 -> Always on + Lock door
        self.assertEqual(active_reminders(cfg, datetime(2026, 12, 22, 23, 30)), ["Always on", "Lock door"])
        # Saturday 2026-12-26 08:00 -> Always on only
        self.assertEqual(active_reminders(cfg, datetime(2026, 12, 26, 8, 0)), ["Always on"])
        # Line format / parse round-trip
        self.assertEqual(format_reminder_line(rem_weekday), "[Mon-Fri 07:00-09:00] Morning prep")
        self.assertEqual(parse_reminder_line("[Mon-Fri 07:00-09:00] Morning prep"), rem_weekday)
        self.assertEqual(parse_reminder_line("Plain text"), "Plain text")

    def test_countdowns_skip_past_and_roll_yearly(self):
        from daily_model import (
            CountdownItem, active_countdowns, format_countdown_line, parse_countdown_line,
        )
        cfg = DailyConfig(
            content_order=["countdown"],
            weather_lang="en",
            countdowns=[
                CountdownItem("Past trip", "2026-12-01", repeat_yearly=False),
                CountdownItem("Solstice", "2026-12-22", repeat_yearly=False),
                CountdownItem("Japan", "2026-12-25", repeat_yearly=False),
                CountdownItem("Birthday", "2020-01-05", repeat_yearly=True),
                CountdownItem("LeapBday", "2024-02-29", repeat_yearly=True),
            ],
        )
        now = datetime(2026, 12, 22, 10, 0)
        self.assertEqual(
            active_countdowns(cfg, now),
            [("Solstice", 0), ("Japan", 3), ("Birthday", 14), ("LeapBday", 68)],
        )
        pages = build_pages(cfg, DailySnapshot(), now)
        self.assertEqual(
            [p.regions[0].text for p in pages],
            ["Solstice TODAY", "Japan 3d", "Birthday 14d", "LeapBday 68d"],
        )
        # TC formatting
        cfg.weather_lang = "tc"
        pages_tc = build_pages(cfg, DailySnapshot(), now)
        self.assertEqual(pages_tc[0].regions[0].text, "Solstice 今日")
        self.assertEqual(pages_tc[1].regions[0].text, "Japan 3日")
        # Line format / parse round-trip
        self.assertEqual(format_countdown_line(CountdownItem("Birthday", "2020-01-05", True)), "2020-01-05* Birthday")
        self.assertEqual(parse_countdown_line("2020-01-05* Birthday"), CountdownItem("Birthday", "2020-01-05", True))
        # Multiple countdown entries pasted on the same line split automatically.
        from daily_model import parse_countdown_lines
        self.assertEqual(
            parse_countdown_lines("2026-12-24 RG34 D1 2026-12-26 RG34 D2"),
            [
                CountdownItem("RG34 D1", "2026-12-24", False),
                CountdownItem("RG34 D2", "2026-12-26", False),
            ],
        )

    def test_lunar_date_and_solar_term_pages(self):
        cfg = DailyConfig(content_order=["lunar"], weather_lang="tc")
        # 2026-12-22 is Winter Solstice (冬至), 農曆十一月十四
        pages = build_pages(cfg, DailySnapshot(), datetime(2026, 12, 22, 10, 0))
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0].name, "lunar")
        self.assertEqual(pages[0].regions[0].text, "農曆十一月十四  冬至")
        # Non-solar-term day with solar_term_only=True yields no lunar page
        cfg.lunar_solar_term_only = True
        self.assertEqual(build_pages(cfg, DailySnapshot(), datetime(2026, 12, 23, 10, 0)), [])
        # Leap month check (2025-07-25 is 農曆閏六月初一)
        cfg.lunar_solar_term_only = False
        pages_leap = build_pages(cfg, DailySnapshot(), datetime(2025, 7, 25, 10, 0))
        self.assertEqual(pages_leap[0].regions[0].text, "農曆閏六月初一")
        # 2026 solar terms match HKT astronomical dates (e.g. Spring Equinox Mar 20, Summer Solstice Jun 21).
        from datetime import date as _date
        from lunar import format_lunar_text, solar_term_for_date
        self.assertEqual(solar_term_for_date(_date(2026, 3, 20))[0], "春分")
        self.assertEqual(solar_term_for_date(_date(2026, 6, 21))[0], "夏至")
        self.assertEqual(solar_term_for_date(_date(2026, 8, 7))[0], "立秋")
        self.assertEqual(solar_term_for_date(_date(2026, 11, 7))[0], "立冬")
        self.assertEqual(solar_term_for_date(_date(2026, 12, 22))[0], "冬至")
        # 2027 lunar key dates and solar terms.
        self.assertEqual(format_lunar_text(datetime(2027, 2, 6, 10, 0)), "農曆正月初一")
        self.assertEqual(format_lunar_text(datetime(2027, 9, 15, 10, 0)), "農曆八月十五")
        self.assertEqual(solar_term_for_date(_date(2027, 3, 21))[0], "春分")
        self.assertEqual(solar_term_for_date(_date(2027, 6, 21))[0], "夏至")
        self.assertEqual(solar_term_for_date(_date(2027, 12, 22))[0], "冬至")

    def test_quiet_mode_filters_to_selected_categories(self):
        cfg = DailyConfig(
            content_order=["clock", "lunar", "reminder"],
            reminders=["Drink water"],
            quiet_mode_enabled=True,
            quiet_start_minute=23 * 60 + 30,
            quiet_end_minute=7 * 60,
            quiet_categories=["clock", "lunar"],
        )
        # During overnight quiet hours (02:00) -> only clock & lunar
        quiet_pages = build_pages(cfg, DailySnapshot(), datetime(2026, 12, 22, 2, 0))
        self.assertEqual([p.name for p in quiet_pages], ["clock", "lunar"])
        # Outside quiet hours (12:00) -> all three
        day_pages = build_pages(cfg, DailySnapshot(), datetime(2026, 12, 22, 12, 0))
        self.assertEqual([p.name for p in day_pages], ["clock", "lunar", "reminder:1"])
        # Empty quiet_categories -> blank (no pages)
        cfg.quiet_categories = []
        self.assertEqual(build_pages(cfg, DailySnapshot(), datetime(2026, 12, 22, 2, 0)), [])

    def test_config_from_dict_backwards_compatible_and_roundtrips(self):
        from dataclasses import asdict
        from daily_model import CountdownItem, ScheduledReminder, config_from_dict
        # Legacy dict missing all new Phase 1 keys
        legacy = {"content_order": ["clock", "reminder"], "reminders": ["Legacy"]}
        parsed = config_from_dict(legacy)
        self.assertEqual(parsed.reminders, ["Legacy"])
        self.assertEqual(parsed.countdowns, [])
        self.assertFalse(parsed.quiet_mode_enabled)
        self.assertEqual(parsed.quiet_categories, ["clock"])
        # Full round-trip with new types
        full = DailyConfig(
            content_order=["clock", "lunar", "countdown", "reminder"],
            reminders=["Plain", ScheduledReminder("Bin night", [1, 4], 18 * 60, 22 * 60)],
            countdowns=[CountdownItem("New Year", "2027-01-01", True)],
            lunar_solar_term_only=True,
            quiet_mode_enabled=True,
            quiet_start_minute=1410,
            quiet_end_minute=420,
            quiet_categories=["clock"],
        )
        reloaded = config_from_dict(asdict(full))
        self.assertEqual(reloaded.reminders, full.reminders)
        self.assertEqual(reloaded.countdowns, full.countdowns)
        self.assertTrue(reloaded.lunar_solar_term_only)
        self.assertTrue(reloaded.quiet_mode_enabled)
        self.assertEqual(reloaded.quiet_start_minute, 1410)
        self.assertEqual(reloaded.quiet_end_minute, 420)
        self.assertEqual(reloaded.quiet_categories, ["clock"])


class PhaseTwoAndThreeTests(unittest.TestCase):
    def test_hong_kong_sun_times_winter_solstice(self):
        from datetime import date
        from daily_feeds import hong_kong_sun_times
        sunrise, sunset = hong_kong_sun_times(date(2026, 12, 22))
        self.assertTrue(sunrise.startswith("07:") or sunrise.startswith("06:5"), sunrise)
        self.assertTrue(sunset.startswith("17:4"), sunset)

    def test_parse_hko_forecast_en_and_tc(self):
        from daily_feeds import parse_hko_forecast
        sample = (
            '{"weatherForecast": ['
            '{"forecastDate": "20261222", "forecastMintemp": {"value": 16}, "forecastMaxtemp": {"value": 22}, "PSR": "Low"},'
            '{"forecastDate": "20261223", "forecastMintemp": {"value": 15}, "forecastMaxtemp": {"value": 21}, "PSR": "Medium High"}'
            ']}'
        ).encode("utf-8")
        now = datetime(2026, 12, 22, 10, 0)
        text_en = parse_hko_forecast(sample, lang="en", now=now)
        self.assertIn("Tmr 15-21°C", text_en)
        self.assertIn("PSR Medium High", text_en)
        self.assertIn("↑", text_en)
        self.assertIn("↓", text_en)
        text_tc = parse_hko_forecast(sample, lang="tc", now=now)
        self.assertIn("明日 15-21°C", text_tc)
        self.assertIn("雨Medium High", text_tc)

    def test_parse_aqhi_matches_station(self):
        from daily_feeds import parse_aqhi
        rss_en = (
            b"<rss><channel>"
            b"<item><title>Central/Western : 3 : Low</title></item>"
            b"<item><title>Kwai Chung : 5 : Moderate</title></item>"
            b"</channel></rss>"
        )
        self.assertEqual(parse_aqhi(rss_en, station="Kwai Chung", lang="en"), "Kwai Chung AQHI 5 Mod")
        rss_tc = (
            "<rss><channel>"
            "<item><title>葵涌 : 4 : 低</title></item>"
            "</channel></rss>"
        ).encode("utf-8")
        self.assertEqual(parse_aqhi(rss_tc, station="葵涌", lang="tc"), "葵涌 空氣 4 低")

    def test_parse_hk_holidays_next_and_today(self):
        from daily_feeds import parse_hk_holidays
        raw = (
            '{"vcalendar": [{"vevent": ['
            '{"dtstart": ["20261201"], "summary": "Old Day"},'
            '{"dtstart": ["20261225"], "summary": "Christmas Day"},'
            '{"dtstart": ["20270101"], "summary": "New Year"}'
            ']}]}'
        ).encode("utf-8")
        self.assertEqual(
            parse_hk_holidays(raw, now=datetime(2026, 12, 22, 10, 0), lang="en"),
            "Christmas Day 3d",
        )
        self.assertEqual(
            parse_hk_holidays(raw, now=datetime(2026, 12, 25, 10, 0), lang="tc"),
            "Christmas Day 今日",
        )

    def test_phase_two_categories_render_in_build_pages(self):
        cfg = DailyConfig(content_order=["forecast", "aqhi", "holiday"])
        snap = DailySnapshot(
            forecast="Tmr 15-21°C  PSR Low  ↑07:01 ↓17:44",
            aqhi="Kwai Chung AQHI 4 Low",
            holiday="Christmas Day 3d",
        )
        pages = build_pages(cfg, snap, datetime(2026, 12, 22, 10, 0))
        self.assertEqual([p.name for p in pages], ["forecast", "aqhi", "holiday"])
        self.assertEqual(pages[1].regions[0].text, "Kwai Chung AQHI 4 Low")

    def test_leave_now_nudge_triggers_within_walk_window(self):
        from dataclasses import asdict
        from daily_model import config_from_dict
        sel = ArrivalSelection("31M", "S1", "O:1", walk_minutes=6, leave_buffer_minutes=2)
        cfg = DailyConfig(all_day=[sel], content_order=["bus"], weather_lang="en")
        now = datetime(2026, 12, 22, 10, 0)
        # ETA 7m is inside [6, 8] -> emits leave page before bus page
        pages_hit = build_pages(cfg, DailySnapshot(arrivals={("31M", "S1", "O:1"): [("KFC", 7)]}), now)
        self.assertEqual([p.name for p in pages_hit], ["leave:31M:S1:O:1:1", "bus:31M:S1:O:1:1"])
        self.assertEqual(pages_hit[0].regions[0].text, "LEAVE 31M 7m")
        # TC wording
        cfg.weather_lang = "tc"
        pages_tc = build_pages(cfg, DailySnapshot(arrivals={("31M", "S1", "O:1"): [("KFC", 6)]}), now)
        self.assertEqual(pages_tc[0].regions[0].text, "出門 31M 6分")
        # ETA 12m is outside [6, 8] -> no leave page
        pages_miss = build_pages(cfg, DailySnapshot(arrivals={("31M", "S1", "O:1"): [("KFC", 12)]}), now)
        self.assertEqual([p.name for p in pages_miss], ["bus:31M:S1:O:1:1"])
        # Backwards-compatible round-trip
        reloaded = config_from_dict(asdict(cfg))
        self.assertEqual(reloaded.all_day[0].walk_minutes, 6)
        self.assertEqual(reloaded.all_day[0].leave_buffer_minutes, 2)


if __name__ == "__main__":
    unittest.main()
