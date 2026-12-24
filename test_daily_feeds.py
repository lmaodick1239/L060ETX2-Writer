"""Offline contract checks for the public daily-display feed parsers."""
from datetime import datetime, timedelta
import json
import unittest

from daily_feeds import (
    parse_hko_details, parse_hko_warnsum, parse_hko_weather, parse_ics_titles, parse_kmb_eta,
    parse_kmb_route_destinations, parse_kmb_route_stops,
    parse_kmb_routes, parse_kmb_stops, parse_rthk_titles,
)
from weather_icons import _ART, icon_frame, warning_icon_name


class DailyFeedParserTests(unittest.TestCase):
    def test_warning_icon_bitmaps_and_hko_categories(self):
        for name, rows in _ART.items():
            with self.subTest(icon=name):
                self.assertEqual(len(rows), 16)
                self.assertTrue(all(len(row) == 16 for row in rows))
                self.assertTrue(icon_frame(name))

        warning_keys = (
            "warning", "thunder_warning", "landslide", "northflood", "sms", "frost",
            "fire_yellow", "fire_red", "cold_warning", "hot_warning", "tsunami",
            "tc1", "tc3", "tc08ne", "tc08nw", "tc08se", "tc08sw", "tc09", "tc10",
            "rainstorm_amber", "rainstorm_red", "rainstorm_black",
        )
        self.assertEqual(len({icon_frame(k) for k in warning_keys}), len(warning_keys))

        self.assertEqual(warning_icon_name("STRONG MONSOON SIGNAL"), "sms")
        self.assertEqual(warning_icon_name("STAND BY SIGNAL NO. 1"), "tc1")
        self.assertEqual(warning_icon_name("TC Strong Wind Signal, No. 3"), "tc3")
        self.assertEqual(warning_icon_name("NO. 8 NORTHEAST GALE OR STORM SIGNAL"), "tc08ne")
        self.assertEqual(warning_icon_name("NO. 8 SOUTHWEST GALE OR STORM SIGNAL"), "tc08sw")
        self.assertEqual(warning_icon_name("NO. 8 NORTHWEST GALE OR STORM SIGNAL"), "tc08nw")
        self.assertEqual(warning_icon_name("NO. 8 SOUTHEAST GALE OR STORM SIGNAL"), "tc08se")
        self.assertEqual(warning_icon_name("INCREASING GALE OR STORM SIGNAL NO. 9"), "tc09")
        self.assertEqual(warning_icon_name("HURRICANE SIGNAL NO. 10"), "tc10")
        self.assertEqual(warning_icon_name("Tropical Cyclone Warning"), "warning")
        self.assertEqual(warning_icon_name("黃色火災危險警告"), "fire_yellow")
        self.assertEqual(warning_icon_name("RED FIRE DANGER WARNING"), "fire_red")
        self.assertEqual(warning_icon_name("Landslip Warning"), "landslide")
        self.assertEqual(warning_icon_name("New Territories North Flooding Special Announcement"), "northflood")
        self.assertEqual(warning_icon_name("Amber Rainstorm Warning Signal"), "rainstorm_amber")
        self.assertEqual(warning_icon_name("BLACK RAINSTORM WARNING SIGNAL"), "rainstorm_black")
        self.assertEqual(warning_icon_name("RED RAINSTORM WARNING SIGNAL"), "rainstorm_red")
        self.assertEqual(warning_icon_name("THUNDERSTORM WARNING"), "thunder_warning")
        self.assertEqual(warning_icon_name("FROST WARNING"), "frost")
        self.assertEqual(warning_icon_name("COLD WEATHER WARNING"), "cold_warning")
        self.assertEqual(warning_icon_name("VERY HOT WEATHER WARNING"), "hot_warning")
        self.assertEqual(warning_icon_name("TSUNAMI WARNING"), "tsunami")
        self.assertEqual(warning_icon_name("八號東北烈風或暴風信號"), "tc08ne")

    def test_kmb_reference_feeds(self):
        self.assertEqual(parse_kmb_routes(b'{"data":[{"route":"35A"},{"route":"935"}]}'),
                         ["35A", "935"])
        self.assertEqual(parse_kmb_route_destinations(
            b'{"data":[{"route":"35A","bound":"O","service_type":"1","dest_en":"Central"}]}'),
            {"35A": {"O:1": "Central"}})
        self.assertEqual(parse_kmb_stops(b'{"data":[{"stop":"s1","name_en":"Shek Chun House"}]}'),
                         {"s1": "Shek Chun House"})
        self.assertEqual(parse_kmb_route_stops(b'{"data":[{"stop":"s1","bound":"O",'
                                                b'"service_type":"1","dest_en":"Central"}]}'),
                         {"s1": {"O:1": "Central"}})

    def test_kmb_eta_is_selected_by_route_stop_bound(self):
        raw = json.dumps({"data": [
            {"route": "35A", "stop": "s1", "dir": "O", "service_type": "1",
             "eta": "2026-12-20T09:04:00+08:00", "dest_en": "Yuen Long"},
            {"route": "35A", "dir": "O", "service_type": 1,
             "eta": "2026-12-20T08:59:00+08:00", "dest_en": "Expired"},
            {"route": "35A", "stop": "s1", "dir": "I", "service_type": "1",
             "eta": "2026-12-20T09:02:00+08:00", "dest_en": "Central"},
        ]}).encode()
        now = datetime.fromisoformat("2026-12-20T09:00:00+08:00")
        self.assertEqual(parse_kmb_eta(raw, "35A", "s1", "O:1", now), [("Yuen Long", 4)])

    def test_kmb_eta_prefers_chinese_destination_by_default(self):
        raw = json.dumps({"data": [
            {"route": "35A", "stop": "s1", "dir": "O", "service_type": "1",
             "eta": "2026-12-20T09:04:00+08:00", "dest_en": "On Yam", "dest_tc": "安蔭"},
        ]}).encode()
        now = datetime.fromisoformat("2026-12-20T09:00:00+08:00")
        self.assertEqual(parse_kmb_eta(raw, "35A", "s1", "O:1", now), [("安蔭", 4)])

    def test_hko_includes_temperature_and_humidity(self):
        raw = json.dumps({"temperature": {"data": [{"place": "Hong Kong Observatory", "value": 24}]},
                          "humidity": {"data": {"value": 76}},
                          "updateTime": datetime.now().astimezone().isoformat()}).encode()
        self.assertEqual(parse_hko_weather(raw), "24°C  RH 76%")

    def test_hko_marks_old_readings_in_both_languages(self):
        old = datetime.now().astimezone() - timedelta(hours=2)
        raw = json.dumps({"temperature": {"data": [{"value": 24}]},
                          "updateTime": old.isoformat()}).encode()
        self.assertEqual(parse_hko_weather(raw), "24°C  stale")
        self.assertEqual(parse_hko_details(raw, lang="tc")["text"], "24°C  過期")

    def test_hko_details_includes_icon_uv_rainfall_warnings_and_tips(self):
        raw = json.dumps({
            "icon": [65],
            "temperature": {"data": [{"place": "Hong Kong Observatory", "value": 28}]},
            "humidity": {"data": [{"value": 88}]},
            "uvindex": {"data": [{"place": "King's Park", "value": 7, "desc": "High"}]},
            "rainfall": {"data": [{"place": "Sha Tin", "max": 0}, {"place": "Tsuen Wan", "max": 12}]},
            "warningMessage": ["Thunderstorm Warning is in force."],
            "specialWxTips": ["Showers expected tonight."],
            "updateTime": "2026-12-20T09:00:00+08:00",
        }).encode()
        details = parse_hko_details(raw)
        self.assertEqual(details["icon_code"], 65)
        self.assertEqual(details["icon_key"], "storm")
        self.assertEqual(details["uv"], (7, "High"))
        self.assertEqual(details["rain_mm"], 12)
        self.assertEqual(details["warnings"], ["Thunderstorm Warning is in force."])
        self.assertEqual(details["tips"], ["Showers expected tonight."])
        self.assertIn("Thunderstorm", details["text"])
        self.assertIn("UV 7 High", details["text"])
        self.assertNotIn("Rain 12mm", details["text"])

    def test_hko_details_supports_traditional_chinese(self):
        raw = json.dumps({
            "icon": [62],
            "temperature": {"data": [{"place": "香港天文台", "value": 13}]},
            "humidity": {"data": [{"value": 77}]},
            "rainfall": {"data": [{"place": "沙田", "max": 2}]},
            "warningMessage": ["寒冷天氣警告現正生效。"],
            "updateTime": datetime.now().astimezone().isoformat(),
        }).encode()
        details = parse_hko_details(raw, lang="tc")
        self.assertEqual(details["text"], "13°C  77%  微雨")
        self.assertEqual(details["icon_key"], "rain")

    def test_hko_warnsum_skips_cancelled_and_picks_icon(self):
        raw = json.dumps({
            "WTCSGNL": {"name": "Strong Wind Signal, No. 3", "type": "TC", "actionCode": "ISSUE"},
            "WCOLD": {"name": "Cold Weather Warning", "actionCode": "CANCEL"},
        }).encode()
        self.assertEqual(parse_hko_warnsum(raw), [("TC Strong Wind Signal, No. 3", "tc3")])

        tc_raw = json.dumps({
            "WFIRE": {"name": "火災危險警告", "type": "黃色", "actionCode": "ISSUE"},
        }).encode("utf-8")
        self.assertEqual(parse_hko_warnsum(tc_raw), [("黃色火災危險警告", "fire_yellow")])

    def test_rthk_titles_are_plain_text(self):
        raw = b"<rss><channel><item><title>Hong Kong &amp; China news</title></item>" \
              b"<item><title>  Market   update </title></item></channel></rss>"
        self.assertEqual(parse_rthk_titles(raw), ["Hong Kong & China news", "Market update"])

    def test_ics_reads_today_and_skips_cancelled_events(self):
        raw = b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;TZID=Asia/Hong_Kong:20261220T090000\r\n" \
              b"SUMMARY:Morning\\, meeting\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\n" \
              b"DTSTART:20261219T180000Z\r\nSUMMARY:UTC evening\r\nEND:VEVENT\r\n" \
              b"DTSTART:20261221T090000Z\r\nSUMMARY:Tomorrow\r\nEND:VEVENT\r\n" \
              b"BEGIN:VEVENT\r\nDTSTART:20261220T100000Z\r\nSTATUS:CANCELLED\r\n" \
              b"SUMMARY:Cancelled\r\nEND:VEVENT\r\nEND:VCALENDAR"
        self.assertEqual(parse_ics_titles(raw, datetime.fromisoformat("2026-12-20T08:00:00+08:00")),
                         ["Morning, meeting", "UTC evening"])

    def test_ics_expands_basic_daily_and_weekly_recurrence(self):
        raw = b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:20261201\n" \
              b"RRULE:FREQ=DAILY\nSUMMARY:Daily\nEND:VEVENT\nBEGIN:VEVENT\n" \
              b"DTSTART;TZID=Asia/Hong_Kong:20261219T090000\nRRULE:FREQ=WEEKLY;BYDAY=SA\n" \
              b"SUMMARY:Saturday\nEND:VEVENT\nEND:VCALENDAR"
        self.assertEqual(parse_ics_titles(raw, datetime.fromisoformat("2026-12-26T08:00:00+08:00")),
                         ["Daily", "Saturday"])

    def test_rthk_chinese_titles_parse_and_skip_channel_header(self):
        raw = ("<rss><channel>"
               "<item><title>香港電台新聞</title></item>"
               "<item><title>天文台發出寒冷天氣警告</title></item>"
               "<item><title>港鐵今晚通宵服務</title></item>"
               "</channel></rss>").encode("utf-8")
        self.assertEqual(parse_rthk_titles(raw), ["天文台發出寒冷天氣警告", "港鐵今晚通宵服務"])


if __name__ == "__main__":
    unittest.main()
