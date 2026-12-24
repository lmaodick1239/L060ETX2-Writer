"""Public Hong Kong information feeds for the daily display.

All network work is asynchronous on Qt's event loop. Parsing helpers are pure
functions so provider changes can be tested without network access.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone, timedelta
import json
import math
import re
from time import monotonic
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply

from daily_model import active_selections
from weather_icons import warning_icon_name

LIMIT = 256 * 1024
KMB_CATALOG_LIMIT = 8 * 1024 * 1024
KMB = "https://data.etabus.gov.hk/v1/transport/kmb"
HKO = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=rhrread&lang=en"
HKO_TC = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=rhrread&lang=tc"
HKO_WARNSUM = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=warnsum&lang=en"
HKO_WARNSUM_TC = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=warnsum&lang=tc"
HKO_FND = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=fnd&lang=en"
HKO_FND_TC = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=fnd&lang=tc"
AQHI_RSS = "https://www.aqhi.gov.hk/epd/ddata/html/out/aqhi_ind_rss_Eng.xml"
AQHI_RSS_TC = "https://www.aqhi.gov.hk/epd/ddata/html/out/aqhi_ind_rss_ChT.xml"
HK_HOLIDAYS_EN = "https://www.1823.gov.hk/common/ical/en.json"
HK_HOLIDAYS_TC = "https://www.1823.gov.hk/common/ical/tc.json"
RTHK = "https://rthk9.rthk.hk/rthk/news/rss/e_expressnews_elocal.xml"
RTHK_ZH = "https://rthk9.rthk.hk/rthk/news/rss/c_expressnews_clocal.xml"

HKO_ICONS = {
    50: ("Sunny", "sun"),
    51: ("Sunny periods", "partly_cloudy"),
    52: ("Sunny intervals", "partly_cloudy"),
    53: ("Sunny w/ showers", "rain"),
    54: ("Showers & sun", "rain"),
    60: ("Cloudy", "cloud"),
    61: ("Overcast", "cloud"),
    62: ("Light rain", "rain"),
    63: ("Rain", "rain"),
    64: ("Heavy rain", "rain"),
    65: ("Thunderstorm", "storm"),
    70: ("Fine", "sun"),
    71: ("Fine", "sun"),
    72: ("Fine", "sun"),
    73: ("Fine", "sun"),
    74: ("Fine", "sun"),
    75: ("Fine", "sun"),
    76: ("Mainly cloudy", "cloud"),
    77: ("Mainly fine", "partly_cloudy"),
    80: ("Windy", "wind"),
    81: ("Dry", "sun"),
    82: ("Humid", "cloud"),
    83: ("Fog", "cloud"),
    84: ("Mist", "cloud"),
    85: ("Haze", "cloud"),
    90: ("Hot", "therm_hot"),
    91: ("Warm", "therm_hot"),
    92: ("Cool", "therm_cold"),
    93: ("Cold", "therm_cold"),
}

HKO_ICONS_TC = {
    50: "陽光充沛",
    51: "間有陽光",
    52: "短暫陽光",
    53: "有幾陣驟雨",
    54: "驟雨及陽光",
    60: "多雲",
    61: "密雲",
    62: "微雨",
    63: "有雨",
    64: "大雨",
    65: "雷暴",
    70: "天色良好",
    71: "天色良好",
    72: "天色良好",
    73: "天色良好",
    74: "天色良好",
    75: "天色良好",
    76: "大致多雲",
    77: "天色大致良好",
    80: "大風",
    81: "乾燥",
    82: "潮濕",
    83: "有霧",
    84: "薄霧",
    85: "煙霞",
    90: "炎熱",
    91: "溫暖",
    92: "清涼",
    93: "寒冷",
}


def parse_kmb_routes(raw):
    data = _json_data(raw)
    routes = {}
    for item in data:
        route = str(item.get("route", "")).strip()
        if route:
            routes.setdefault(route, item)
    return sorted(routes)


def parse_kmb_route_destinations(raw):
    result = {}
    for item in _json_data(raw):
        route = str(item.get("route", ""))
        bound = str(item.get("bound", ""))
        service_type = str(item.get("service_type", ""))
        destination = str(item.get("dest_tc") or item.get("dest_en") or "").strip()
        if route and bound and service_type and destination:
            result.setdefault(route, {})[f"{bound}:{service_type}"] = destination
    return result


def parse_kmb_route_stops(raw):
    """Normalize KMB route-stop entries to stop and direction choices."""
    result = {}
    for item in _json_data(raw):
        stop_id = str(item.get("stop", ""))
        bound = str(item.get("bound", ""))
        service_type = str(item.get("service_type", ""))
        if not stop_id or not bound or not service_type:
            continue
        direction_id = f"{bound}:{service_type}"
        direction = str(item.get("dest_en") or item.get("dest_tc") or direction_id).strip()
        result.setdefault(stop_id, {})[direction_id] = direction
    return result


def parse_kmb_stops(raw):
    return {str(item.get("stop")): str(item.get("name_en") or item.get("name_tc") or item.get("stop"))
            for item in _json_data(raw) if item.get("stop")}


def parse_kmb_eta_times(raw, route_id, stop_id, direction_id, now=None):
    """Return sorted (destination, aware_datetime) ETA entries for a route/stop/direction."""
    bound, service_type = direction_id.split(":", 1)
    now = now or datetime.now().astimezone()
    found = []
    for item in _json_data(raw):
        if (str(item.get("route")) != str(route_id)
                or (item.get("stop") is not None and str(item.get("stop")) != str(stop_id))
                or str(item.get("dir")) != bound
                or str(item.get("service_type")) != service_type):
            continue
        eta = item.get("eta")
        if not eta:
            continue
        try:
            when = datetime.fromisoformat(str(eta).replace("Z", "+00:00"))
            seconds = (when.astimezone(now.tzinfo) - now).total_seconds()
            if seconds < 0:
                continue
        except (ValueError, TypeError):
            continue
        destination = str(item.get("dest_tc") or item.get("dest_en") or "").strip()
        found.append((when, destination))
    found.sort(key=lambda pair: pair[0])
    deduped = []
    seen = set()
    for when, destination in found:
        entry = (destination, when)
        if entry not in seen:
            seen.add(entry)
            deduped.append(entry)
    return deduped[:3]


def parse_kmb_eta(raw, route_id, stop_id, direction_id, now=None):
    now = now or datetime.now().astimezone()
    return [
        (destination, int((when.astimezone(now.tzinfo) - now).total_seconds() // 60))
        for destination, when in parse_kmb_eta_times(raw, route_id, stop_id, direction_id, now)
    ]


def format_hko_text(details, lang="en", *, show_humidity=True, show_condition=True,
                    show_uv=True, show_rainfall=False):
    """Build the HKO weather display string from parsed details and display toggles."""
    is_tc = lang == "tc"
    parts = [f"{details['temperature']}°C"]
    humidity_value = details.get("humidity")
    if show_humidity and humidity_value is not None:
        parts.append(f"{humidity_value}%" if is_tc else f"RH {humidity_value}%")
    icon_name = details.get("icon_name") or ""
    if show_condition and icon_name:
        parts.append(icon_name)
    uv = details.get("uv")
    if show_uv and uv is not None:
        uv_val, uv_desc = uv
        if is_tc:
            parts.append(f"紫外線{uv_val}{uv_desc}" if uv_desc else f"紫外線{uv_val}")
        else:
            parts.append(f"UV {uv_val} {uv_desc}" if uv_desc else f"UV {uv_val}")
    rain_mm = details.get("rain_mm")
    if show_rainfall and rain_mm is not None:
        parts.append(f"雨量{rain_mm}mm" if is_tc else f"Rain {rain_mm}mm")
    if details.get("stale"):
        parts.append("過期" if is_tc else "stale")
    return "  ".join(parts)


def parse_hko_details(raw, lang="en"):
    """Extract rich weather metrics, icon code, warnings, and tips from HKO rhrread."""
    obj = json.loads(raw.decode("utf-8-sig"))
    temperatures = obj.get("temperature", {}).get("data", [])
    humidity = obj.get("humidity") or {}
    humidity_data = humidity.get("data")
    if isinstance(humidity_data, dict):
        humidity_value = humidity_data.get("value")
    elif isinstance(humidity_data, list) and humidity_data:
        humidity_value = humidity_data[0].get("value")
    else:
        humidity_value = None
    # HKO labels the territory-wide reading as Hong Kong Observatory.
    temperature = next((v.get("value") for v in temperatures
                        if v.get("place") in ("Hong Kong Observatory", "香港天文台")), None)
    if temperature is None and temperatures:
        temperature = temperatures[0].get("value")
    if temperature is None:
        raise ValueError("HKO response has no temperature reading")

    icon_list = obj.get("icon") or []
    icon_code = icon_list[0] if isinstance(icon_list, list) and icon_list else None
    icon_en, icon_key = HKO_ICONS.get(icon_code, ("", ""))
    icon_name = HKO_ICONS_TC.get(icon_code, icon_en) if lang == "tc" else icon_en

    uv = None
    uv_obj = obj.get("uvindex")
    uv_data = uv_obj.get("data") if isinstance(uv_obj, dict) else None
    if isinstance(uv_data, list) and uv_data:
        first_uv = uv_data[0]
        if isinstance(first_uv, dict) and first_uv.get("value") is not None:
            uv = (first_uv.get("value"), str(first_uv.get("desc") or "").strip())

    rain_mm = None
    rain_obj = obj.get("rainfall")
    rain_data = rain_obj.get("data") if isinstance(rain_obj, dict) else None
    if isinstance(rain_data, list):
        max_rain = 0
        for station in rain_data:
            if not isinstance(station, dict):
                continue
            val = station.get("max")
            if isinstance(val, (int, float)) and val > max_rain:
                max_rain = val
        if max_rain > 0:
            rain_mm = max_rain

    warnings = []
    raw_warnings = obj.get("warningMessage")
    if isinstance(raw_warnings, str) and raw_warnings.strip():
        warnings.append(re.sub(r"\s+", " ", raw_warnings).strip()[:300])
    elif isinstance(raw_warnings, list):
        for msg in raw_warnings:
            if isinstance(msg, str) and msg.strip():
                warnings.append(re.sub(r"\s+", " ", msg).strip()[:300])

    tips = []
    for field in ("tcmessage", "specialWxTips"):
        raw_tips = obj.get(field)
        if isinstance(raw_tips, str) and raw_tips.strip():
            tips.append(re.sub(r"\s+", " ", raw_tips).strip()[:300])
        elif isinstance(raw_tips, list):
            for msg in raw_tips:
                if isinstance(msg, str) and msg.strip():
                    tips.append(re.sub(r"\s+", " ", msg).strip()[:300])

    stale = False
    issue = str(obj.get("updateTime") or "")
    if issue:
        try:
            issued = datetime.fromisoformat(issue.replace("Z", "+00:00"))
            age = (datetime.now(issued.tzinfo) - issued).total_seconds() / 60
            if age > 90:
                stale = True
        except ValueError:
            pass
    details = {
        "icon_code": icon_code,
        "icon_name": icon_name,
        "icon_key": icon_key,
        "temperature": temperature,
        "humidity": humidity_value,
        "uv": uv,
        "rain_mm": rain_mm,
        "warnings": warnings,
        "tips": tips,
        "stale": stale,
    }
    details["text"] = format_hko_text(details, lang=lang)
    return details


def parse_hko_warnsum(raw):
    """Parse active warning titles from HKO warnsum endpoint."""
    obj = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(obj, dict):
        return []
    result = []
    for entry in obj.values():
        if not isinstance(entry, dict):
            continue
        if str(entry.get("actionCode", "")).upper() == "CANCEL":
            continue
        name = str(entry.get("name") or "").strip()
        wtype = str(entry.get("type") or "").strip()
        if wtype and wtype.lower() not in name.lower():
            sep = "" if any("\u4e00" <= ch <= "\u9fff" for ch in wtype + name) else " "
            label = f"{wtype}{sep}{name}".strip()
        else:
            label = name
        if label:
            result.append((re.sub(r"\s+", " ", label)[:200], warning_icon_name(label)))
    return result


def parse_hko_weather(raw):
    return parse_hko_details(raw)["text"]


def hong_kong_sun_times(target_date: date) -> tuple[str, str]:
    """Compute approximate sunrise and sunset HH:MM in HKT for Hong Kong (22.32N, 114.17E)."""
    lat_rad = math.radians(22.3193)
    lon = 114.1694
    zenith_rad = math.radians(90.833)
    doy = target_date.timetuple().tm_yday
    gamma = 2.0 * math.pi / 365.0 * (doy - 1)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma)
        - 0.040849 * math.sin(2 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma)
        + 0.00148 * math.sin(3 * gamma)
    )
    cos_ha = (math.cos(zenith_rad) / (math.cos(lat_rad) * math.cos(decl))) - math.tan(lat_rad) * math.tan(decl)
    cos_ha = max(-1.0, min(1.0, cos_ha))
    ha_deg = math.degrees(math.acos(cos_ha))
    sunrise_utc_min = 720.0 - 4.0 * (lon + ha_deg) - eqtime
    sunset_utc_min = 720.0 - 4.0 * (lon - ha_deg) - eqtime

    def _fmt_hkt(utc_min: float) -> str:
        total = int(round(utc_min + 8 * 60)) % 1440
        h, m = divmod(total, 60)
        return f"{h:02d}:{m:02d}"

    return (_fmt_hkt(sunrise_utc_min), _fmt_hkt(sunset_utc_min))


def parse_hko_forecast(raw, *, lang="en", now=None) -> str:
    """Parse tomorrow's min-max temperature, PSR, and HK sunrise/sunset from HKO fnd JSON."""
    obj = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
    entries = obj.get("weatherForecast") if isinstance(obj, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("HKO forecast contained no days")
    now = now or datetime.now(timezone(timedelta(hours=8)))
    tomorrow = (now.date() + timedelta(days=1)).strftime("%Y%m%d")
    entry = next((item for item in entries if str(item.get("forecastDate")) == tomorrow), entries[0])
    min_t = entry.get("forecastMintemp", {}).get("value")
    max_t = entry.get("forecastMaxtemp", {}).get("value")
    psr = str(entry.get("PSR") or "").strip()
    sunrise, sunset = hong_kong_sun_times(now.date())
    parts = []
    if min_t is not None and max_t is not None:
        prefix = "明日" if lang == "tc" else "Tmr"
        parts.append(f"{prefix} {min_t}-{max_t}°C")
    if psr:
        parts.append(f"雨{psr}" if lang == "tc" else f"PSR {psr}")
    parts.append(f"↑{sunrise} ↓{sunset}")
    return "  ".join(parts)


_AQHI_BAND_MAP_EN = {
    "low": "Low", "moderate": "Mod", "high": "High",
    "very high": "V.High", "serious": "Serious",
}

_AQHI_STATION_PAIRS = (
    ("central/western", "中西區"),
    ("southern", "南區"),
    ("eastern", "東區"),
    ("kwun tong", "觀塘"),
    ("sham shui po", "深水埗"),
    ("kwai chung", "葵涌"),
    ("tsuen wan", "荃灣"),
    ("tseung kwan o", "將軍澳"),
    ("yuen long", "元朗"),
    ("tuen mun", "屯門"),
    ("tung chung", "東涌"),
    ("tai po", "大埔"),
    ("sha tin", "沙田"),
    ("north", "北區"),
    ("tap mun", "塔門"),
    ("causeway bay", "銅鑼灣"),
    ("central", "中環"),
    ("mong kok", "旺角"),
)
_AQHI_STATION_ALIASES: dict[str, tuple[str, ...]] = {}
for _en, _tc in _AQHI_STATION_PAIRS:
    _AQHI_STATION_ALIASES[_en] = (_en, _tc)
    _AQHI_STATION_ALIASES[_tc] = (_tc, _en)


def parse_aqhi(raw, *, station="Kwai Chung", lang="en") -> str:
    """Parse EPD AQHI RSS feed for the requested monitoring station."""
    root = ET.fromstring(raw)
    target = station.strip().lower()
    targets = _AQHI_STATION_ALIASES.get(target, (target,) if target else ())
    items = root.findall(".//item")
    chosen = None
    for item in items:
        title = re.sub(r"\s+", " ", "".join(item.find("title").itertext())).strip() if item.find("title") is not None else ""
        head = re.split(r"[:：]", title, 1)[0].strip().lower()
        if targets and any(t == head or t in head for t in targets):
            chosen = title
            break
    if chosen is None and items:
        first_title = items[0].find("title")
        chosen = re.sub(r"\s+", " ", "".join(first_title.itertext())).strip() if first_title is not None else ""
    if not chosen:
        raise ValueError("AQHI feed contained no station readings")
    # Typical RSS title: "Kwai Chung : 4 : Low" or "葵涌 : 4 : 低"
    parts = [p.strip() for p in re.split(r"[:：]", chosen)]
    if len(parts) >= 3:
        st_name, value, band = parts[0], parts[1], parts[2]
        if lang == "tc":
            return f"{st_name} 空氣 {value} {band}"
        short_band = _AQHI_BAND_MAP_EN.get(band.lower(), band)
        return f"{st_name} AQHI {value} {short_band}"
    return chosen[:48]


def parse_hk_holiday_events(raw) -> list[tuple[date, str]]:
    """Parse official HK 1823 public holiday JSON into sorted (date, summary) pairs."""
    obj = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
    vcals = obj.get("vcalendar") if isinstance(obj, dict) else None
    if not isinstance(vcals, list) or not vcals:
        raise ValueError("Invalid HK holidays feed")
    events = vcals[0].get("vevent", [])
    parsed = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        dtstart = ev.get("dtstart")
        raw_date = dtstart[0] if isinstance(dtstart, list) and dtstart else str(dtstart or "")
        summary = str(ev.get("summary") or "").strip()
        if len(raw_date) < 8 or not summary:
            continue
        try:
            ev_date = date(int(raw_date[:4]), int(raw_date[4:6]), int(raw_date[6:8]))
        except ValueError:
            continue
        parsed.append((ev_date, summary))
    parsed.sort(key=lambda pair: pair[0])
    return parsed


def format_next_holiday(events: list[tuple[date, str]], *, now=None, lang="en") -> str:
    """Format the next upcoming holiday from parsed (date, summary) pairs."""
    today = (now or datetime.now(timezone(timedelta(hours=8)))).date()
    upcoming = [pair for pair in events if pair[0] >= today]
    if not upcoming:
        return ""
    next_date, summary = upcoming[0]
    days = (next_date - today).days
    if lang == "tc":
        return f"{summary} 今日" if days == 0 else f"{summary} {days}日"
    return f"{summary} TODAY" if days == 0 else f"{summary} {days}d"


def parse_hk_holidays(raw, *, now=None, lang="en") -> str:
    """Parse official HK 1823 public holiday JSON and return the next upcoming holiday."""
    return format_next_holiday(parse_hk_holiday_events(raw), now=now, lang=lang)


def parse_rthk_titles(raw, limit=10):
    root = ET.fromstring(raw)
    titles = []
    for node in root.findall(".//item/title"):
        title = re.sub(r"\s+", " ", "".join(node.itertext())).strip()
        if title and title.lower() not in ("rthk news", "rthk english news", "香港電台", "香港電台新聞", "港台新聞"):
            titles.append(title[:300])
    if not titles:
        raise ValueError("RTHK feed contained no headlines")
    return titles[:limit]


def parse_ics_titles(raw, now=None):
    """Extract today's non-cancelled VEVENT summaries from an iCalendar file."""
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else str(raw)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    unfolded = re.sub(r"\n[ \t]", "", text)
    events, current, sub_depth = [], None, 0
    for line in unfolded.split("\n"):
        if line == "BEGIN:VEVENT" and current is None:
            current = {}
            sub_depth = 0
        elif current is not None and line.startswith("BEGIN:"):
            sub_depth += 1
        elif current is not None and line.startswith("END:"):
            if sub_depth > 0:
                sub_depth -= 1
            elif line == "END:VEVENT":
                events.append(current)
                current = None
        elif current is not None and sub_depth == 0 and ":" in line:
            key, value = line.split(":", 1)
            raw_key = key
            key = key.split(";", 1)[0].upper()
            if key in ("SUMMARY", "DTSTART", "STATUS", "RRULE", "EXDATE"):
                unescaped = value.replace("\\n", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")
                tzid = next((part[5:] for part in raw_key.split(";")[1:]
                             if part.upper().startswith("TZID=")), "")
                if key == "EXDATE":
                    current.setdefault("EXDATES", []).append((unescaped, tzid))
                else:
                    current[key] = unescaped
                    if key == "DTSTART" and tzid:
                        current["DTSTART_TZID"] = tzid
    day = now.date()
    titles = []
    for event in events:
        start = event.get("DTSTART", "")
        event_day = _ics_local_date(start, event.get("DTSTART_TZID", ""), now.tzinfo)
        if event_day is None:
            continue
        rule = _ics_rule(event.get("RRULE", ""))
        if (event.get("STATUS", "").upper() == "CANCELLED"
                or not (event_day == day or _ics_recurs(event_day, day, rule, now.tzinfo))
                or _ics_excludes(event.get("EXDATES", []), day, now.tzinfo)):
            continue
        title = re.sub(r"\s+", " ", event.get("SUMMARY", "")).strip()
        if title:
            titles.append(title[:300])
    return titles[:10]


def _ics_local_date(value, tzid, local_tz):
    try:
        if len(value) == 8:
            return datetime.strptime(value, "%Y%m%d").date()
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc).astimezone(local_tz).date()
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%S")
        if tzid:
            try:
                parsed = parsed.replace(tzinfo=ZoneInfo(tzid)).astimezone(local_tz)
            except ZoneInfoNotFoundError:
                pass
        return parsed.date()
    except ValueError:
        return None


def _ics_rule(raw):
    return dict(part.split("=", 1) for part in raw.split(";") if "=" in part)


def _ics_recurs(start, target, rule, local_tz=timezone.utc):
    frequency = rule.get("FREQ")
    if not frequency or target <= start:
        return False
    try:
        interval = max(1, int(rule.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    count = None
    if "COUNT" in rule:
        try:
            count = int(rule["COUNT"])
        except ValueError:
            count = None
        if count is not None and count <= 1:
            return False
    until = rule.get("UNTIL")
    if until:
        until_day = _ics_local_date(until, "", local_tz)
        if until_day and target > until_day:
            return False
    delta = (target - start).days
    if frequency == "DAILY":
        if delta % interval != 0:
            return False
        return count is None or (delta // interval + 1) <= count
    if frequency == "WEEKLY":
        week_delta = ((target - timedelta(days=target.weekday()))
                      - (start - timedelta(days=start.weekday()))).days // 7
        weekdays = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
        byday = rule.get("BYDAY", "")
        allowed = {weekdays[item[-2:]] for item in byday.split(",") if item[-2:] in weekdays}
        if not allowed:
            allowed = {start.weekday()}
        if not (week_delta >= 0 and week_delta % interval == 0 and target.weekday() in allowed):
            return False
        if count is None:
            return True
        if week_delta == 0:
            occ = 1 + sum(1 for d in allowed if start.weekday() < d <= target.weekday())
        else:
            start_week_occ = 1 + sum(1 for d in allowed if d > start.weekday())
            full_weeks = (week_delta // interval) - 1
            target_week_occ = sum(1 for d in allowed if d <= target.weekday())
            occ = start_week_occ + full_weeks * len(allowed) + target_week_occ
        return occ <= count
    if frequency == "MONTHLY":
        months = (target.year - start.year) * 12 + target.month - start.month
        if not (months >= 0 and months % interval == 0 and target.day == start.day):
            return False
        return count is None or (months // interval + 1) <= count
    if frequency == "YEARLY":
        years = target.year - start.year
        if not (years >= 0 and years % interval == 0 and (target.month, target.day) == (start.month, start.day)):
            return False
        return count is None or (years // interval + 1) <= count
    return False


def _ics_excludes(entries, target, local_tz):
    if not entries:
        return False
    if isinstance(entries, str):
        entries = [(entries, "")]
    for raw, tzid in entries:
        for value in raw.split(","):
            if _ics_local_date(value.strip(), tzid, local_tz) == target:
                return True
    return False


def _json_data(raw):
    obj = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
    data = obj.get("data") if isinstance(obj, dict) else None
    if not isinstance(data, list):
        raise ValueError("Unexpected public feed response")
    return data


@dataclass
class Request:
    reply: QNetworkReply | None = None
    last: float = 0


class DailyFeeds(QObject):
    """Refresh KMB reference data, route ETAs, HKO, RTHK and optional ICS."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.network = QNetworkAccessManager(self)
        self.requests = {}
        self.cache = {}
        self.eta_times = {}
        self.errors = {}
        self.routes_cache = []
        self.route_destinations = {}
        self.stop_names = {}
        self.route_stops = {}
        self.route_stop_loaded = set()
        self._pending_routes = set()
        self.last_weather = None
        self.last_warnsum = None
        self.last_forecast = None
        self.last_aqhi = None
        self.last_holiday = None
        self._last_weather_lang = "en"
        self._last_aqhi_station = ""
        self._last_calendar_url = ""
        self.last_news = None
        self.last_calendar = None
        self._last_config = None

    def routes(self):
        return list(self.routes_cache)

    def stops(self, route_id):
        if route_id:
            self._load_route_stops(str(route_id))
        return [(stop, self.stop_names.get(stop, stop))
                for stop in self.route_stops.get(str(route_id), {})]

    def directions(self, route_id, stop_id):
        return [(key, value) for key, value in
                self.route_stops.get(str(route_id), {}).get(str(stop_id), {}).items()]

    def update(self, config, now=None):
        now_mono = monotonic()
        now = now or datetime.now().astimezone()
        if now.tzinfo is None:
            now = now.astimezone()
        self._last_config = config
        reference_interval = 86400 if self.routes_cache and self.stop_names else 15
        self._get("routes", f"{KMB}/route/", self._routes_done, reference_interval, limit=KMB_CATALOG_LIMIT)
        self._get("stops", f"{KMB}/stop/", self._stops_done, reference_interval, limit=KMB_CATALOG_LIMIT)
        selected_routes = set(item.route_id for item in config.all_day)
        selected_routes.update(item.route_id for window in config.windows for item in window.selections)
        for route in selected_routes:
            self._load_route_stops(str(route))
        keys = {(item.route_id, item.stop_id, item.direction_id)
                for item in active_selections(config, now)}
        for route, stop, direction in keys:
            if direction.count(":") != 1:
                continue
            key = (route, stop, direction)
            if key not in self.eta_times or now_mono - self.eta_times[key][1] >= 60:
                if not self._busy(f"eta:{route}:{stop}:{direction}"):
                    service_type = direction.split(":", 1)[1]
                    self._get(f"eta:{route}:{stop}:{direction}",
                              f"{KMB}/eta/{stop}/{route}/{service_type}",
                              lambda raw, key=key: self._eta_done(key, raw),
                              interval=58)
        weather_lang = getattr(config, "weather_lang", "en")
        if weather_lang != self._last_weather_lang:
            self._last_weather_lang = weather_lang
            self.last_weather = None
            self.last_warnsum = None
            self.last_forecast = None
            self.last_aqhi = None
            self.last_holiday = None
            for k in ("weather", "weather_details", "warnsum", "forecast", "aqhi", "holiday", "holiday_events"):
                self.cache.pop(k, None)
            for k in ("weather", "warnsum", "forecast", "aqhi", "holiday"):
                self._invalidate_feed(k)
        aqhi_station = getattr(config, "aqhi_station", "Kwai Chung")
        if aqhi_station != self._last_aqhi_station:
            self._last_aqhi_station = aqhi_station
            self.last_aqhi = None
            self.cache.pop("aqhi", None)
            self._invalidate_feed("aqhi")
        weather_url = HKO_TC if weather_lang == "tc" else HKO
        warnsum_url = HKO_WARNSUM_TC if weather_lang == "tc" else HKO_WARNSUM
        forecast_url = HKO_FND_TC if weather_lang == "tc" else HKO_FND
        aqhi_url = AQHI_RSS_TC if weather_lang == "tc" else AQHI_RSS
        holiday_url = HK_HOLIDAYS_TC if weather_lang == "tc" else HK_HOLIDAYS_EN
        if self.last_weather is None or now_mono - self.last_weather >= 600:
            if self._get("weather", weather_url,
                         lambda raw, lang=weather_lang: self._weather_done(raw, lang)):
                self.last_weather = now_mono
        if self.last_warnsum is None or now_mono - self.last_warnsum >= 300:
            if self._get("warnsum", warnsum_url, self._warnsum_done):
                self.last_warnsum = now_mono
        if self.last_forecast is None or now_mono - self.last_forecast >= 1800:
            if self._get("forecast", forecast_url,
                         lambda raw, lang=weather_lang: self._forecast_done(raw, lang)):
                self.last_forecast = now_mono
        if self.last_aqhi is None or now_mono - self.last_aqhi >= 1800:
            if self._get("aqhi", aqhi_url,
                         lambda raw, st=aqhi_station, lang=weather_lang: self._aqhi_done(raw, st, lang)):
                self.last_aqhi = now_mono
        if self.last_holiday is None or now_mono - self.last_holiday >= 86400:
            if self._get("holiday", holiday_url,
                         lambda raw, lang=weather_lang: self._holiday_done(raw, lang)):
                self.last_holiday = now_mono
        if self.last_news is None or now_mono - self.last_news >= 300:
            started_en = self._get("news", RTHK, self._news_done)
            started_zh = self._get("news_zh", RTHK_ZH, self._news_zh_done)
            if started_en or started_zh:
                self.last_news = now_mono
        calendar_url = getattr(config, "calendar_url", "")
        if calendar_url != self._last_calendar_url:
            self._last_calendar_url = calendar_url
            self.last_calendar = None
            self.cache.pop("calendar", None)
            self._invalidate_feed("calendar")
        if calendar_url:
            if self.last_calendar is None or now_mono - self.last_calendar >= 300:
                if self._get("calendar", calendar_url, self._calendar_done):
                    self.last_calendar = now_mono
        else:
            self.errors.pop("calendar", None)
        arrivals = {}
        for key, (entries, timestamp) in self.eta_times.items():
            if now_mono - timestamp >= 180:
                continue
            computed = []
            for destination, when in entries:
                seconds = (when.astimezone(now.tzinfo) - now).total_seconds()
                if seconds < 0:
                    continue
                computed.append((destination, int(seconds // 60)))
            arrivals[key] = computed[:3]
        news_lang = getattr(config, "news_lang", "both")
        news_limit = max(1, min(10, int(getattr(config, "news_limit", 5))))
        headlines_en = (self.cache.get("news", ([], 0))[0][:news_limit]
                        if news_lang in ("both", "en") else [])
        headlines_zh = (self.cache.get("news_zh", ([], 0))[0][:news_limit]
                        if news_lang in ("both", "tc") else [])
        details = self.cache.get("weather_details", ({}, 0))[0] or {}
        if details:
            weather_text = format_hko_text(
                details,
                lang=weather_lang,
                show_humidity=getattr(config, "show_humidity", True),
                show_condition=getattr(config, "show_weather_condition", True),
                show_uv=getattr(config, "show_uv", True),
                show_rainfall=getattr(config, "show_rainfall", False),
            )
        else:
            weather_text = self.cache.get("weather", ("", 0))[0]
        weather_icon = details.get("icon_key", "") if getattr(config, "show_weather_icons", True) else ""
        weather_icon_code = details.get("icon_code") if getattr(config, "show_weather_icons", True) else None
        warnings = []
        if getattr(config, "show_weather_warnings", True):
            warnsum = self.cache.get("warnsum", ([], 0))[0] or []
            warnings = list(warnsum)
            if not warnings:
                for msg in details.get("warnings", ()):
                    warnings.append((msg, warning_icon_name(msg)))
        holiday_events_entry = self.cache.get("holiday_events")
        if holiday_events_entry is not None:
            events, cached_lang = holiday_events_entry[0]
            holiday_text = format_next_holiday(events, now=now, lang=cached_lang)
        else:
            holiday_text = self.cache.get("holiday", ("", 0))[0]
        return {
            "arrivals": arrivals,
            "weather": weather_text,
            "weather_icon": weather_icon,
            "weather_icon_code": weather_icon_code,
            "weather_warnings": warnings,
            "forecast": self.cache.get("forecast", ("", 0))[0],
            "aqhi": self.cache.get("aqhi", ("", 0))[0],
            "holiday": holiday_text,
            "headlines": list(dict.fromkeys([*headlines_en, *headlines_zh])),
            "calendar": self.cache.get("calendar", ([], 0))[0],
            "errors": dict(self.errors),
        }

    def _invalidate_feed(self, key):
        state = self.requests.get(key)
        if state is not None:
            reply = state.reply
            state.reply = None
            state.last = 0
            if reply is not None:
                reply.abort()
        self.errors.pop(key, None)

    def _busy(self, key):
        return key in self.requests and self.requests[key].reply is not None

    def _get(self, key, url, callback, interval=0, limit=LIMIT):
        if self._busy(key):
            return False
        state = self.requests.setdefault(key, Request())
        if state.last and monotonic() - state.last < max(interval, 15):
            return False
        req = QNetworkRequest(QUrl(url))
        req.setRawHeader(b"Accept", b"application/json, application/rss+xml, text/calendar, application/xml")
        req.setRawHeader(b"User-Agent", b"L060ETX2-Writer/1.0")
        req.setTransferTimeout(8000)
        reply = self.network.get(req)
        state.reply = reply
        reply.setReadBufferSize(limit + 1)
        timer = QTimer(reply)
        timer.setSingleShot(True)
        timer.timeout.connect(reply.abort)
        timer.start(10000)
        too_large = False

        def finish():
            timer.stop()
            reply.deleteLater()
            if state.reply is not reply:
                return
            state.last = monotonic()
            state.reply = None
            failed = False
            if too_large or reply.bytesAvailable() > limit:
                self.errors[key] = f"Response exceeds {limit // 1024} KiB"
                failed = True
            elif reply.error() != QNetworkReply.NetworkError.NoError:
                self.errors[key] = reply.errorString()
                failed = True
            else:
                try:
                    callback(bytes(reply.readAll()))
                    self.errors.pop(key, None)
                except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError, ET.ParseError) as exc:
                    self.errors[key] = str(exc)
                    failed = True
            if failed and key not in self.cache:
                last_attr = f"last_{key}"
                if hasattr(self, last_attr):
                    setattr(self, last_attr, None)

        def guard():
            nonlocal too_large
            if reply.bytesAvailable() > limit:
                too_large = True
                reply.abort()

        reply.readyRead.connect(guard)
        reply.finished.connect(finish)
        return True

    def _routes_done(self, raw):
        self.routes_cache = parse_kmb_routes(raw)
        self.route_destinations = parse_kmb_route_destinations(raw)
        # Route-stop rows omit destination names. Refresh any route catalogs
        # requested while the global route list was still loading.
        pending = self._pending_routes | set(self.route_stops)
        self._pending_routes.clear()
        for route in pending:
            self._load_route_stops(route)

    def _stops_done(self, raw):
        self.stop_names = parse_kmb_stops(raw)

    def _load_route_stops(self, route):
        catalog = self.route_destinations.get(route, {})
        if not catalog:
            self._pending_routes.add(route)
            return
        for direction_key in catalog:
            bound, service_type = direction_key.split(":", 1)
            direction = "outbound" if bound == "O" else "inbound"
            key = (route, direction_key)
            request_key = f"route-stops:{route}:{direction_key}"
            state = self.requests.get(request_key)
            interval = 86400 if key in self.route_stop_loaded else 15
            if key in self.route_stop_loaded and state and monotonic() - state.last < interval:
                continue
            self._get(request_key,
                      f"{KMB}/route-stop/{route}/{direction}/{service_type}",
                      lambda raw, route=route, direction_key=direction_key:
                          self._route_stops_done(route, direction_key, raw), interval)

    def _route_stops_done(self, route, direction_key, raw):
        data = parse_kmb_route_stops(raw)
        destination = self.route_destinations.get(str(route), {}).get(direction_key, direction_key)
        route_data = self.route_stops.setdefault(str(route), {})
        for stop, directions in data.items():
            if direction_key in directions:
                route_data.setdefault(stop, {})[direction_key] = destination
        self.route_stop_loaded.add((str(route), direction_key))

    def _eta_done(self, key, raw):
        now = datetime.now().astimezone()
        ts = monotonic()
        entries = parse_kmb_eta_times(raw, *key, now=now)
        self.eta_times[key] = (entries, ts)
        self.cache[key] = (
            [(dest, int((when.astimezone(now.tzinfo) - now).total_seconds() // 60))
             for dest, when in entries],
            ts,
        )

    def _weather_done(self, raw, lang="en"):
        ts = monotonic()
        details = parse_hko_details(raw, lang=lang)
        self.cache["weather"] = (details["text"], ts)
        self.cache["weather_details"] = (details, ts)

    def _warnsum_done(self, raw):
        self.cache["warnsum"] = (parse_hko_warnsum(raw), monotonic())

    def _forecast_done(self, raw, lang="en"):
        self.cache["forecast"] = (parse_hko_forecast(raw, lang=lang), monotonic())

    def _aqhi_done(self, raw, station="Kwai Chung", lang="en"):
        self.cache["aqhi"] = (parse_aqhi(raw, station=station, lang=lang), monotonic())

    def _holiday_done(self, raw, lang="en"):
        ts = monotonic()
        events = parse_hk_holiday_events(raw)
        self.cache["holiday_events"] = ((events, lang), ts)
        self.cache["holiday"] = (format_next_holiday(events, lang=lang), ts)

    def _news_done(self, raw):
        self.cache["news"] = (parse_rthk_titles(raw), monotonic())

    def _news_zh_done(self, raw):
        self.cache["news_zh"] = (parse_rthk_titles(raw), monotonic())

    def _calendar_done(self, raw):
        self.cache["calendar"] = (parse_ics_titles(raw), monotonic())

    def close(self):
        for state in self.requests.values():
            if state.reply:
                state.reply.abort()
