"""Portable configuration and schedule selection for daily sign playlists."""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import re

CATEGORIES = (
    "clock", "lunar", "weather", "forecast", "aqhi", "bus",
    "headline", "greeting", "reminder", "countdown", "holiday", "calendar",
)
_WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_WEEKDAY_MAP = {name.lower(): idx for idx, name in enumerate(_WEEKDAY_NAMES)}
_SCHEDULED_REM_RE = re.compile(
    r"^\[(?P<days>[A-Za-z,\-\s]+?)(?:\s+(?P<start>\d{1,2}:\d{2})-(?P<end>\d{1,2}:\d{2}))?\]\s*(?P<text>.+)$"
)
_COUNTDOWN_RE = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})(?P<repeat>\*)?\s+(?P<label>.+)$")


@dataclass(frozen=True)
class ArrivalSelection:
    route_id: str
    stop_id: str
    direction_id: str
    walk_minutes: int | None = None
    leave_buffer_minutes: int = 2


@dataclass
class PriorityWindow:
    name: str
    weekdays: list[int]
    start_minute: int
    end_minute: int
    selections: list[ArrivalSelection]
    suggested_routes: list[str] = field(default_factory=list)
    priority: int = 0


@dataclass
class ScheduledReminder:
    text: str
    weekdays: list[int] = field(default_factory=list)
    start_minute: int = 0
    end_minute: int = 1440


@dataclass
class CountdownItem:
    label: str
    target_date: str
    repeat_yearly: bool = False


@dataclass
class DailyConfig:
    all_day: list[ArrivalSelection] = field(default_factory=list)
    windows: list[PriorityWindow] = field(default_factory=list)
    greetings: dict[str, str] = field(default_factory=dict)
    content_order: list[str] = field(default_factory=list)
    reminders: list[str | ScheduledReminder] = field(default_factory=list)
    countdowns: list[CountdownItem] = field(default_factory=list)
    lunar_solar_term_only: bool = False
    quiet_mode_enabled: bool = False
    quiet_start_minute: int = 0
    quiet_end_minute: int = 420
    quiet_categories: list[str] = field(default_factory=lambda: ["clock"])
    aqhi_station: str = "Kwai Chung"
    calendar_url: str = ""
    calendar_imported_ics: str = ""
    weather_lang: str = "en"
    hidden_pages: list[str] = field(default_factory=list)
    show_humidity: bool = True
    show_weather_condition: bool = True
    show_uv: bool = True
    show_rainfall: bool = False
    show_weather_icons: bool = True
    show_weather_warnings: bool = True
    pack_weather: bool = True
    news_lang: str = "both"
    news_limit: int = 5
    news_mode: str = "pages"
    zh_multiseg_effect: str = "Static"
    section_effects: dict[str, str] = field(default_factory=dict)
    section_aligns: dict[str, str] = field(default_factory=dict)
    section_indents: dict[str, int] = field(default_factory=dict)
    section_speeds: dict[str, int] = field(default_factory=dict)
    section_durations: dict[str, int] = field(default_factory=dict)
    clock_format: str = "%H:%M  %d-%m"
    show_greeting_time: bool = True
    greeting_time_format: str = "%d %H:%M"
    morning_hour: int = 5
    afternoon_hour: int = 12
    evening_hour: int = 18
    night_hour: int = 22
    priority_repeat: int = 2
    bus_shorthand: bool = True
    default_align: str = "Auto"
    default_indent: int = 0
    default_speed: int = 16
    min_page_seconds: int = 2
    max_page_seconds: int = 45
    short_page_seconds: int = 5


def is_minute_in_window(minute: int, start_minute: int, end_minute: int) -> bool:
    """Return True when `minute` (0..1439) falls inside `[start_minute, end_minute)`.

    Handles full-day windows (0..1440), normal daytime windows, and overnight
    windows where `start_minute > end_minute`.
    """
    if start_minute == 0 and end_minute == 1440:
        return True
    if start_minute == end_minute:
        return False
    if start_minute < end_minute:
        return start_minute <= minute < end_minute
    return minute >= start_minute or minute < end_minute


def active_reminders(config: DailyConfig, now: datetime) -> list[str]:
    """Return reminder texts active at `now`."""
    minute = now.hour * 60 + now.minute
    weekday = now.weekday()
    result: list[str] = []
    for entry in config.reminders:
        if isinstance(entry, str):
            if entry:
                result.append(entry)
        elif isinstance(entry, ScheduledReminder):
            if not is_minute_in_window(minute, entry.start_minute, entry.end_minute):
                continue
            check_day = (weekday - 1) % 7 if (entry.start_minute > entry.end_minute and minute < entry.end_minute) else weekday
            if entry.weekdays and check_day not in entry.weekdays:
                continue
            if entry.text:
                result.append(entry.text)
    return result


def _next_yearly_date(target: date, today: date) -> date:
    for year in (today.year, today.year + 1, today.year + 2):
        try:
            candidate = date(year, target.month, target.day)
        except ValueError:
            # Handle Feb 29 on non-leap years by using Feb 28.
            candidate = date(year, target.month, 28)
        if candidate >= today:
            return candidate
    return target


def active_countdowns(config: DailyConfig, now: datetime) -> list[tuple[str, int]]:
    """Return `(label, days_left)` for upcoming/today countdowns, soonest first."""
    today = now.date()
    items: list[tuple[str, int]] = []
    for entry in config.countdowns:
        try:
            target = date.fromisoformat(entry.target_date)
        except ValueError:
            continue
        if entry.repeat_yearly:
            target = _next_yearly_date(target, today)
        days = (target - today).days
        if days < 0:
            continue
        items.append((entry.label, days))
    items.sort(key=lambda pair: (pair[1], pair[0]))
    return items


def is_quiet_time(config: DailyConfig, now: datetime) -> bool:
    """Return True when late-night quiet mode is enabled and active at `now`."""
    if not config.quiet_mode_enabled:
        return False
    minute = now.hour * 60 + now.minute
    return is_minute_in_window(minute, config.quiet_start_minute, config.quiet_end_minute)


def format_reminder_line(entry: str | ScheduledReminder) -> str:
    """Format a plain or scheduled reminder as a single editable line."""
    if isinstance(entry, str):
        return entry
    days_part = _format_weekdays(entry.weekdays)
    time_part = ""
    if not (entry.start_minute == 0 and entry.end_minute == 1440):
        sh, sm = divmod(entry.start_minute, 60)
        eh, em = divmod(entry.end_minute, 60)
        time_part = f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}"
    meta = " ".join(part for part in (days_part, time_part) if part)
    if not meta:
        return entry.text
    return f"[{meta}] {entry.text}"


def parse_reminder_line(line: str) -> str | ScheduledReminder:
    """Parse a reminder line with optional `[Mon-Fri 07:00-09:00]` prefix."""
    stripped = line.strip()
    match = _SCHEDULED_REM_RE.match(stripped)
    if not match:
        return stripped
    weekdays = _parse_weekdays(match.group("days"))
    if weekdays is None:
        return stripped
    start_minute, end_minute = 0, 1440
    if match.group("start") and match.group("end"):
        start_minute = _parse_hhmm(match.group("start"))
        end_minute = _parse_hhmm(match.group("end"))
        if start_minute is None or end_minute is None or start_minute == end_minute:
            return stripped
    return ScheduledReminder(
        text=match.group("text").strip(),
        weekdays=weekdays,
        start_minute=start_minute,
        end_minute=end_minute,
    )


def format_countdown_line(item: CountdownItem) -> str:
    """Format a countdown as `YYYY-MM-DD Label` or `YYYY-MM-DD* Label`."""
    star = "*" if item.repeat_yearly else ""
    return f"{item.target_date}{star} {item.label}"


def parse_countdown_line(line: str) -> CountdownItem | None:
    """Parse a countdown line (`YYYY-MM-DD[*] Label`)."""
    stripped = line.strip()
    if not stripped:
        return None
    match = _COUNTDOWN_RE.match(stripped)
    if not match:
        raise ValueError(f"Invalid countdown line: {stripped}")
    target = match.group("date")
    date.fromisoformat(target)
    label = match.group("label").strip()
    if not label:
        raise ValueError(f"Invalid countdown line: {stripped}")
    return CountdownItem(label=label, target_date=target, repeat_yearly=bool(match.group("repeat")))


def parse_countdown_lines(text: str) -> list[CountdownItem]:
    """Parse one or more `YYYY-MM-DD[*] Label` countdown entries (even if on the same line)."""
    items: list[CountdownItem] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        for part in re.split(r"\s+(?=\d{4}-\d{2}-\d{2}\*?\s+)", stripped):
            item = parse_countdown_line(part)
            if item is not None:
                items.append(item)
    return items


def _parse_hhmm(value: str) -> int | None:
    try:
        h_str, m_str = value.split(":")
        h, m = int(h_str), int(m_str)
    except ValueError:
        return None
    if h == 24 and m == 0:
        return 1440
    if 0 <= h <= 23 and 0 <= m <= 59:
        return h * 60 + m
    return None


def _parse_weekdays(spec: str) -> list[int] | None:
    cleaned = spec.strip()
    if cleaned.lower() in ("daily", "everyday", "all"):
        return []
    days: list[int] = []
    for token in cleaned.split(","):
        part = token.strip().lower()
        if not part:
            continue
        if "-" in part:
            pieces = [p.strip() for p in part.split("-", 1)]
            if pieces[0] not in _WEEKDAY_MAP or pieces[1] not in _WEEKDAY_MAP:
                return None
            start_d, end_d = _WEEKDAY_MAP[pieces[0]], _WEEKDAY_MAP[pieces[1]]
            if start_d <= end_d:
                days.extend(range(start_d, end_d + 1))
            else:
                days.extend(range(start_d, 7))
                days.extend(range(0, end_d + 1))
        else:
            if part not in _WEEKDAY_MAP:
                return None
            days.append(_WEEKDAY_MAP[part])
    return sorted(set(days)) if days else None


def _format_weekdays(weekdays: list[int]) -> str:
    if not weekdays:
        return "Daily"
    ordered = sorted(set(weekdays))
    if ordered == [0, 1, 2, 3, 4]:
        return "Mon-Fri"
    if ordered == [5, 6]:
        return "Sat-Sun"
    return ",".join(_WEEKDAY_NAMES[d] for d in ordered)


def active_selections(config: DailyConfig, now: datetime) -> list[ArrivalSelection]:
    """Return current priority arrivals twice, followed by other all-day arrivals."""
    minute = now.hour * 60 + now.minute
    matching = [
        window for window in config.windows
        if now.weekday() in window.weekdays
        and window.start_minute <= minute < window.end_minute
    ]
    all_day = list(dict.fromkeys(config.all_day))
    if not matching:
        return all_day
    window = max(matching, key=lambda item: item.priority)
    if not window.selections:
        return all_day
    priority = list(dict.fromkeys(window.selections))
    remaining = [item for item in all_day if item not in priority]
    return priority * max(1, config.priority_repeat) + remaining


def destination_shorthand(name: str) -> str:
    """Build the requested uppercase English shorthand from a destination."""
    words = re.findall(r"[A-Za-z0-9]+", name)
    if not words:
        raise ValueError("Destination must contain an English word")
    if len(words) >= 3:
        return "".join(word[0] for word in words).upper()
    if len(words) == 2:
        return (words[0][:2] + words[1][:1]).upper()
    return words[0][:3].upper()


def default_daily_config() -> DailyConfig:
    """Return the approved daily schedule templates with editable stops."""
    return DailyConfig(
        all_day=[],
        windows=[
            PriorityWindow(
                "Saturday morning", [5], 7 * 60, 8 * 60 + 30, [],
                ["935", "31M"], priority=10,
            ),
            PriorityWindow(
                "Weekday midday", [0, 1, 2, 3, 4], 12 * 60, 14 * 60, [],
                ["35A", "36B"], priority=0,
            ),
            PriorityWindow(
                "Weekend", [5, 6], 0, 24 * 60, [],
                ["35A", "31M"], priority=0,
            ),
        ],
        greetings={"morning": "早晨", "afternoon": "午安", "evening": "晚安", "night": "早抖"},
        content_order=["clock", "weather", "bus", "headline", "greeting", "reminder", "calendar"],
        reminders=[],
        section_effects={"greeting": "Static"},
    )


def greeting_daypart(hour: int, config: DailyConfig | None = None) -> str:
    """Return morning/afternoon/evening/night for the given hour (0..23)."""
    morning_h = config.morning_hour if config else 5
    afternoon_h = config.afternoon_hour if config else 12
    evening_h = config.evening_hour if config else 18
    night_h = config.night_hour if config else 22
    if morning_h <= hour < afternoon_h:
        return "morning"
    if afternoon_h <= hour < evening_h:
        return "afternoon"
    if evening_h <= hour < night_h:
        return "evening"
    return "night"


def greeting_text(config: DailyConfig, daypart: str) -> str:
    """Return configured greeting for daypart, falling back to evening for night."""
    text = config.greetings.get(daypart, "")
    if not text and daypart == "night":
        text = config.greetings.get("evening", "")
    return text


_WEEKDAYS_TC_SHORT = ("週一", "週二", "週三", "週四", "週五", "週六", "週日")
_WEEKDAYS_TC_LONG = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def portable_format(fmt: str) -> str:
    """Windows strftime lacks the %D shorthand used in saved greetings."""
    return re.sub(r"%%|%D", lambda match: "%%" if match[0] == "%%" else "%m/%d/%y", fmt)


def format_clock_text(now: datetime, fmt: str) -> str:
    """Format a datetime with optional day offset (%+Nd/%-Nd), %D, and %cw/%cW."""
    offset_match = re.match(r"^%([+-]\d+)d\s*", fmt)
    if offset_match:
        days = int(offset_match.group(1))
        try:
            now = now + timedelta(days=days)
        except OverflowError as exc:
            raise ValueError("Day offset out of range") from exc
        fmt = fmt[offset_match.end():]

    def _sub(match):
        token = match[0]
        if token == "%%":
            return "%%"
        if token == "%D":
            return "%m/%d/%y"
        if token == "%cw":
            return _WEEKDAYS_TC_SHORT[now.weekday()]
        return _WEEKDAYS_TC_LONG[now.weekday()]

    return now.strftime(re.sub(r"%%|%D|%cW|%cw", _sub, fmt))


def validate_config(config: DailyConfig) -> None:
    """Validate persisted schedule values before they enter the editor or player."""
    if not isinstance(config, DailyConfig):
        raise ValueError("Invalid daily configuration")
    if not all(isinstance(value, list) for value in
               (config.all_day, config.windows, config.content_order,
                config.reminders, config.countdowns, config.quiet_categories)):
        raise ValueError("Invalid daily configuration lists")
    for selection in config.all_day:
        _validate_selection(selection)
    for window in config.windows:
        if (not isinstance(window, PriorityWindow)
                or not isinstance(window.name, str) or not window.name.strip()
                or not isinstance(window.weekdays, list)
                or any(type(day) is not int or not 0 <= day <= 6 for day in window.weekdays)
                or type(window.start_minute) is not int
                or type(window.end_minute) is not int
                or not 0 <= window.start_minute < window.end_minute <= 1440
                or type(window.priority) is not int
                or not isinstance(window.suggested_routes, list)
                or any(not _valid_identifier(route) for route in window.suggested_routes)
                or not isinstance(window.selections, list)):
            raise ValueError("Invalid priority window")
        for selection in window.selections:
            _validate_selection(selection)
    if not isinstance(config.greetings, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in config.greetings.items()):
        raise ValueError("Invalid greetings")
    categories = set(CATEGORIES)
    if any(not isinstance(item, str) or item not in categories for item in config.content_order):
        raise ValueError("Invalid content order")
    if any(not isinstance(item, str) or item not in categories for item in config.quiet_categories):
        raise ValueError("Invalid quiet mode categories")
    for item in config.reminders:
        if isinstance(item, str):
            if len(item) > 1024:
                raise ValueError("Invalid reminder")
        elif isinstance(item, ScheduledReminder):
            if (not isinstance(item.text, str) or not item.text.strip() or len(item.text) > 1024
                    or not isinstance(item.weekdays, list)
                    or any(type(d) is not int or not 0 <= d <= 6 for d in item.weekdays)
                    or type(item.start_minute) is not int
                    or type(item.end_minute) is not int
                    or not 0 <= item.start_minute <= 1440
                    or not 0 <= item.end_minute <= 1440
                    or item.start_minute == item.end_minute):
                raise ValueError("Invalid scheduled reminder")
        else:
            raise ValueError("Invalid reminder")
    for cd in config.countdowns:
        if (not isinstance(cd, CountdownItem)
                or not isinstance(cd.label, str) or not cd.label.strip() or len(cd.label) > 128
                or not isinstance(cd.target_date, str)
                or not isinstance(cd.repeat_yearly, bool)):
            raise ValueError("Invalid countdown")
        try:
            date.fromisoformat(cd.target_date)
        except ValueError as exc:
            raise ValueError("Invalid countdown date") from exc
    if not isinstance(config.aqhi_station, str) or len(config.aqhi_station.strip()) > 64:
        raise ValueError("Invalid AQHI station name")
    if (type(config.quiet_start_minute) is not int or type(config.quiet_end_minute) is not int
            or not 0 <= config.quiet_start_minute <= 1440
            or not 0 <= config.quiet_end_minute <= 1440):
        raise ValueError("Invalid quiet mode hours")
    if (not isinstance(config.calendar_url, str) or len(config.calendar_url) > 2048
            or (config.calendar_url and not config.calendar_url.startswith(("https://", "http://")))):
        raise ValueError("Calendar feed must be an HTTP or HTTPS URL")
    if not isinstance(config.calendar_imported_ics, str) or len(config.calendar_imported_ics.encode("utf-8")) > 256 * 1024:
        raise ValueError("Downloaded calendar must be 256 KiB or smaller")
    if config.weather_lang not in ("en", "tc"):
        raise ValueError("Weather language must be 'en' or 'tc'")
    if not isinstance(config.hidden_pages, list) or any(
            not isinstance(item, str) or len(item) > 256 for item in config.hidden_pages):
        raise ValueError("Invalid hidden pages list")
    for flag_name in ("show_humidity", "show_weather_condition", "show_uv",
                      "show_rainfall", "show_weather_icons", "show_weather_warnings",
                      "pack_weather", "show_greeting_time", "bus_shorthand",
                      "lunar_solar_term_only", "quiet_mode_enabled"):
        if not isinstance(getattr(config, flag_name), bool):
            raise ValueError(f"Invalid boolean setting: {flag_name}")
    if config.news_lang not in ("both", "en", "tc"):
        raise ValueError("News language must be 'both', 'en', or 'tc'")
    if type(config.news_limit) is not int or not 1 <= config.news_limit <= 10:
        raise ValueError("News limit must be between 1 and 10")
    if config.news_mode not in ("pages", "scroll"):
        raise ValueError("News mode must be 'pages' or 'scroll'")
    if config.zh_multiseg_effect not in ("Static", "Up", "Left"):
        raise ValueError("Chinese multi-segment effect must be Static, Up, or Left")
    valid_effects = ("Auto", "Static", "Left", "Right", "Up", "Down", "Blink", "Fade")
    if not isinstance(config.section_effects, dict) or any(
            not isinstance(key, str) or key not in categories
            or not isinstance(value, str) or value not in valid_effects
            for key, value in config.section_effects.items()):
        raise ValueError("Invalid section animation setting")
    valid_aligns = ("Auto", "Left", "Center", "Right")
    if not isinstance(config.section_aligns, dict) or any(
            not isinstance(key, str) or key not in categories
            or not isinstance(value, str) or value not in valid_aligns
            for key, value in config.section_aligns.items()):
        raise ValueError("Invalid section alignment setting")
    if not isinstance(config.section_indents, dict) or any(
            not isinstance(key, str) or key not in categories
            or type(value) is not int or not 0 <= value <= 48
            for key, value in config.section_indents.items()):
        raise ValueError("Invalid section indent setting")
    if not isinstance(config.section_speeds, dict) or any(
            not isinstance(key, str) or key not in categories
            or type(value) is not int or not 0 <= value <= 120
            for key, value in config.section_speeds.items()):
        raise ValueError("Invalid section speed setting")
    if not isinstance(config.section_durations, dict) or any(
            not isinstance(key, str) or key not in categories
            or type(value) is not int or not 0 <= value <= 120
            for key, value in config.section_durations.items()):
        raise ValueError("Invalid section duration setting")
    for fmt_name in ("clock_format", "greeting_time_format"):
        fmt = getattr(config, fmt_name)
        if not isinstance(fmt, str) or not 0 < len(fmt) <= 64:
            raise ValueError(f"Invalid format setting: {fmt_name}")
        try:
            format_clock_text(datetime.now(), fmt)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid format setting: {fmt_name}") from exc
    if (any(type(h) is not int for h in (
                config.morning_hour, config.afternoon_hour,
                config.evening_hour, config.night_hour))
            or not 0 <= config.morning_hour < config.afternoon_hour < config.evening_hour < config.night_hour <= 23):
        raise ValueError("Invalid greeting hour cutoffs")
    if type(config.priority_repeat) is not int or not 1 <= config.priority_repeat <= 5:
        raise ValueError("Priority repeat must be between 1 and 5")
    if config.default_align not in valid_aligns:
        raise ValueError("Invalid default alignment setting")
    if type(config.default_indent) is not int or not 0 <= config.default_indent <= 48:
        raise ValueError("Invalid default indent setting")
    if type(config.default_speed) is not int or not 1 <= config.default_speed <= 120:
        raise ValueError("Default speed must be between 1 and 120")
    if (type(config.min_page_seconds) is not int or type(config.max_page_seconds) is not int
            or not 1 <= config.min_page_seconds <= config.max_page_seconds <= 120):
        raise ValueError("Invalid page duration bounds")
    if type(config.short_page_seconds) is not int or not 1 <= config.short_page_seconds <= 60:
        raise ValueError("Short page duration must be between 1 and 60")


def config_from_dict(value: object) -> DailyConfig | None:
    """Parse and validate a JSON object stored in a playlist project."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("Invalid daily configuration")
    try:
        all_day = [ArrivalSelection(**item) for item in value.get("all_day", [])]
        windows = []
        for item in value.get("windows", []):
            window = dict(item)
            window["selections"] = [ArrivalSelection(**spec)
                                    for spec in window.get("selections", [])]
            windows.append(PriorityWindow(**window))
        raw_reminders = value.get("reminders", [])
        reminders: list[str | ScheduledReminder] = []
        for item in raw_reminders:
            if isinstance(item, dict):
                reminders.append(ScheduledReminder(
                    text=item.get("text", ""),
                    weekdays=list(item.get("weekdays", [])),
                    start_minute=item.get("start_minute", 0),
                    end_minute=item.get("end_minute", 1440),
                ))
            else:
                reminders.append(item)
        countdowns = []
        for item in value.get("countdowns", []):
            cd = CountdownItem(
                label=item.get("label", ""),
                target_date=item.get("target_date", ""),
                repeat_yearly=item.get("repeat_yearly", False),
            )
            if re.search(r"\s+\d{4}-\d{2}-\d{2}\*?\s+", cd.label):
                try:
                    countdowns.extend(parse_countdown_lines(format_countdown_line(cd)))
                    continue
                except ValueError:
                    pass
            countdowns.append(cd)
        config = DailyConfig(all_day=all_day, windows=windows,
                             greetings=value.get("greetings", {}),
                             content_order=value.get("content_order", []),
                             reminders=reminders,
                             countdowns=countdowns,
                             lunar_solar_term_only=value.get("lunar_solar_term_only", False),
                             quiet_mode_enabled=value.get("quiet_mode_enabled", False),
                             quiet_start_minute=value.get("quiet_start_minute", 0),
                             quiet_end_minute=value.get("quiet_end_minute", 420),
                             quiet_categories=list(value.get("quiet_categories", ["clock"])),
                             aqhi_station=value.get("aqhi_station", "Kwai Chung"),
                             calendar_url=value.get("calendar_url", ""),
                             calendar_imported_ics=value.get("calendar_imported_ics", ""),
                             weather_lang=value.get("weather_lang", "en"),
                             hidden_pages=value.get("hidden_pages", []),
                             show_humidity=value.get("show_humidity", True),
                             show_weather_condition=value.get("show_weather_condition", True),
                             show_uv=value.get("show_uv", True),
                             show_rainfall=value.get("show_rainfall", False),
                             show_weather_icons=value.get("show_weather_icons", True),
                             show_weather_warnings=value.get("show_weather_warnings", True),
                             pack_weather=value.get("pack_weather", True),
                             news_lang=value.get("news_lang", "both"),
                             news_limit=value.get("news_limit", 5),
                             news_mode=value.get("news_mode", "pages"),
                             zh_multiseg_effect=value.get("zh_multiseg_effect", "Static"),
                             section_effects=dict(value.get("section_effects", {})),
                             section_aligns=dict(value.get("section_aligns", {})),
                             section_indents=dict(value.get("section_indents", {})),
                             section_speeds=dict(value.get("section_speeds", {})),
                             section_durations=dict(value.get("section_durations", {})),
                             clock_format=value.get("clock_format", "%H:%M  %d-%m"),
                             show_greeting_time=value.get("show_greeting_time", True),
                             greeting_time_format=value.get("greeting_time_format", "%d %H:%M"),
                             morning_hour=value.get("morning_hour", 5),
                             afternoon_hour=value.get("afternoon_hour", 12),
                             evening_hour=value.get("evening_hour", 18),
                             night_hour=value.get("night_hour", 22),
                             priority_repeat=value.get("priority_repeat", 2),
                             bus_shorthand=value.get("bus_shorthand", True),
                             default_align=value.get("default_align", "Auto"),
                             default_indent=value.get("default_indent", 0),
                             default_speed=value.get("default_speed", 16),
                             min_page_seconds=value.get("min_page_seconds", 2),
                             max_page_seconds=value.get("max_page_seconds", 45),
                             short_page_seconds=value.get("short_page_seconds", 5))
    except (TypeError, AttributeError) as exc:
        raise ValueError("Invalid daily configuration") from exc
    validate_config(config)
    return config


def _validate_selection(selection: ArrivalSelection) -> None:
    if (not isinstance(selection, ArrivalSelection)
            or not all(_valid_identifier(value) for value in
                       (selection.route_id, selection.stop_id, selection.direction_id))):
        raise ValueError("Invalid route, stop, or direction selection")
    if selection.walk_minutes is not None and (
            type(selection.walk_minutes) is not int or not 0 <= selection.walk_minutes <= 60):
        raise ValueError("Walk minutes must be between 0 and 60")
    if type(selection.leave_buffer_minutes) is not int or not 0 <= selection.leave_buffer_minutes <= 15:
        raise ValueError("Leave buffer must be between 0 and 15")


def _valid_identifier(value: str) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= 128
