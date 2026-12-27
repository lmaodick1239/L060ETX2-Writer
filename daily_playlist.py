"""Build short display pages from the active daily schedule and live values."""
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import display
from daily_model import (
    DailyConfig, active_countdowns, active_reminders, active_selections,
    destination_shorthand, format_clock_text, greeting_daypart, greeting_text,
    is_quiet_time, portable_format, validate_config,
)
from daily_feeds import parse_ics_titles
from lunar import format_lunar_text
from weather_icons import icon_frame

@lru_cache(4)
def _cached_ics_titles(ics_text: str, day_iso: str, tz_key: str) -> tuple[str, ...]:
    if tz_key.startswith(("+", "-")):
        now = datetime.fromisoformat(f"{day_iso}T12:00:00{tz_key}")
    else:
        try:
            now = datetime.fromisoformat(f"{day_iso}T12:00:00").replace(tzinfo=ZoneInfo(tz_key))
        except ZoneInfoNotFoundError:
            now = datetime.fromisoformat(f"{day_iso}T12:00:00").astimezone()
    return tuple(parse_ics_titles(ics_text, now))


def _imported_calendar_titles(ics_text: str, now: datetime) -> list[str]:
    if not ics_text:
        return []
    aware = now if now.tzinfo is not None else now.astimezone()
    if isinstance(aware.tzinfo, ZoneInfo):
        return list(_cached_ics_titles(ics_text, aware.date().isoformat(), aware.tzinfo.key))
    offset = aware.utcoffset()
    if offset is None:
        return parse_ics_titles(ics_text, aware)
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    return list(_cached_ics_titles(ics_text, aware.date().isoformat(), f"{sign}{hours:02d}:{minutes:02d}"))
DAILY_PAGE_EXACT = {"weather", "clock", "lunar", "forecast", "aqhi", "holiday"}
DAILY_PAGE_PREFIXES = (
    "bus:", "leave:", "weather:", "headline:", "greeting:",
    "reminder:", "calendar:", "warning:", "countdown:",
)


def is_daily_page_name(name: str) -> bool:
    """Return True for page names managed by the daily schedule generator."""
    return name in DAILY_PAGE_EXACT or name.startswith(DAILY_PAGE_PREFIXES)


@dataclass
class DailySnapshot:
    arrivals: dict[tuple[str, str, str], list[tuple[str, int]]] = field(default_factory=dict)
    weather: str = ""
    weather_icon: str = ""
    weather_icon_code: int | None = None
    weather_warnings: list[tuple[str, str]] = field(default_factory=list)
    forecast: str = ""
    aqhi: str = ""
    holiday: str = ""
    headlines: list[str] = field(default_factory=list)
    event_titles: list[str] = field(default_factory=list)
    fallbacks: dict[str, str] = field(default_factory=dict)


def build_pages(config: DailyConfig, snapshot: DailySnapshot, now: datetime) -> list[display.Page]:
    """Create upward-scrolling pages in the configured daily content order."""
    validate_config(config)
    order = config.content_order or ["clock", "weather", "bus", "headline", "greeting", "reminder", "calendar"]
    pages = []
    hidden = set(config.hidden_pages)
    speed = config.default_speed
    zh_eff = config.zh_multiseg_effect
    use_icons = config.show_weather_icons
    use_warnings = config.show_weather_warnings
    pack_w = config.pack_weather
    for section in order:
        if section == "bus":
            bus_eff = _section_effect(config, "bus", "Up")
            # Keep the initial empty playlist quiet until the first bus response.
            if not snapshot.arrivals and not any(k.startswith("bus:") for k in snapshot.fallbacks):
                continue
            for name, selection, text, minutes in bus_items(config, snapshot, now):
                if (minutes is not None and selection.walk_minutes is not None
                        and selection.walk_minutes <= minutes <= selection.walk_minutes + selection.leave_buffer_minutes):
                    nudge = (f"出門 {selection.route_id} {minutes}分"
                             if config.weather_lang == "tc"
                             else f"LEAVE {selection.route_id} {minutes}m")
                    pages.append(_page(name.replace("bus:", "leave:", 1), nudge,
                                       effect="Blink", speed=speed, config=config))
                pages.append(_page(name, text, effect=bus_eff, speed=speed, config=config))
        elif section == "weather":
            weather_text = snapshot.weather or snapshot.fallbacks.get("weather", "")
            icon_key = snapshot.weather_icon if use_icons else ""
            if weather_text:
                w_width = 126 if icon_key else 144
                if _contains_chinese(weather_text):
                    segs = segment_chinese_text(weather_text, max_width=w_width, pack=pack_w)
                    eff = _section_effect(config, "weather", zh_eff if len(segs) > 1 else None)
                    for idx, seg in enumerate(segs, 1):
                        pname = "weather" if idx == 1 else f"weather:{idx}"
                        if icon_key:
                            pages.append(_icon_page(pname, seg, icon_key, effect=eff, speed=speed, config=config))
                        else:
                            pages.append(_page(pname, seg, effect=eff, speed=speed, config=config))
                elif icon_key:
                    pages.append(_icon_page("weather", weather_text, icon_key,
                                            effect=_section_effect(config, "weather"), speed=speed, config=config))
                else:
                    pages.append(_page("weather", weather_text,
                                       effect=_section_effect(config, "weather"), speed=speed, config=config))
            if use_warnings:
                warn_idx = 1
                for wtext, wicon in snapshot.weather_warnings:
                    if _contains_chinese(wtext):
                        if use_icons and _text_width(wtext) <= display.SIZE[0]:
                            eff = _section_effect(config, "weather")
                            if _text_width(wtext) <= display.SIZE[0] - 16:
                                pages.append(_icon_page(f"warning:{warn_idx}", wtext, wicon or "warning", effect=eff, speed=speed, config=config))
                            else:
                                pages.append(_page(f"warning:{warn_idx}", wtext, effect=eff, speed=speed, config=config))
                            warn_idx += 1
                            continue
                        segs = segment_chinese_text(wtext, max_width=126 if use_icons else 144)
                        eff = _section_effect(config, "weather", zh_eff if len(segs) > 1 else None)
                        for seg in segs:
                            if use_icons:
                                pages.append(_icon_page(f"warning:{warn_idx}", seg, wicon or "warning", effect=eff, speed=speed, config=config))
                            else:
                                pages.append(_page(f"warning:{warn_idx}", seg, effect=eff, speed=speed, config=config))
                            warn_idx += 1
                    else:
                        if use_icons:
                            pages.append(_icon_page(f"warning:{warn_idx}", wtext, wicon or "warning",
                                                    effect=_section_effect(config, "weather"), speed=speed, config=config))
                        else:
                            pages.append(_page(f"warning:{warn_idx}", wtext,
                                               effect=_section_effect(config, "weather"), speed=speed, config=config))
                        warn_idx += 1
        elif section == "headline":
            headlines = snapshot.headlines or (
                [snapshot.fallbacks["headline"]] if "headline" in snapshot.fallbacks else []
            )
            if config.news_mode == "scroll" and headlines:
                joined = "   ·   ".join(title.strip() for title in headlines if title.strip())
                if joined:
                    clipped = joined[:1024]
                    actual_speed = _section_speed(config, "headline", speed)
                    # Keep full-width 144x16 Left region so the sign runs one native L1-L3 command.
                    region = display.Region(text=clipped, x=0, y=0, w=display.SIZE[0],
                                            h=display.SIZE[1], align="Left",
                                            effect="Left", speed=actual_speed)
                    seconds = _section_duration(
                        config, "headline",
                        _auto_seconds(clipped, "Left", display.SIZE[0], actual_speed,
                                      config=config, allow_long_scroll=True),
                    )
                    pages.append(display.Page(name="headline:1", seconds=seconds, regions=[region]))
            else:
                hl_idx = 1
                for title in headlines:
                    if _contains_chinese(title):
                        segs = segment_chinese_text(title)
                        eff = _section_effect(config, "headline", zh_eff if len(segs) > 1 else None)
                        for seg in segs:
                            pages.append(_page(f"headline:{hl_idx}", seg, effect=eff, speed=speed, config=config))
                            hl_idx += 1
                    else:
                        pages.append(_page(f"headline:{hl_idx}", title,
                                           effect=_section_effect(config, "headline"), speed=speed, config=config))
                        hl_idx += 1
        elif section == "clock":
            pages.append(_page("clock", format_clock_text(now, config.clock_format),
                               effect=_section_effect(config, "clock"), speed=speed, config=config))
        elif section == "greeting":
            daypart = greeting_daypart(now.hour, config)
            greeting = greeting_text(config, daypart)
            if greeting:
                eff = _section_effect(config, "greeting", "Static")
                if config.show_greeting_time:
                    pages.append(_greeting_time_page(
                        f"greeting:{daypart}", greeting, now=now,
                        effect=eff, speed=speed, config=config,
                    ))
                else:
                    pages.append(_page(f"greeting:{daypart}", greeting,
                                       effect=eff, speed=speed, config=config))
        elif section == "reminder":
            rem_idx = 1
            for _, segs, eff in reminder_items(config, now):
                for seg in segs:
                    pages.append(_page(f"reminder:{rem_idx}", seg, effect=eff, speed=speed, config=config))
                    rem_idx += 1
        elif section == "countdown":
            cd_idx = 1
            for label, days in active_countdowns(config, now):
                if config.weather_lang == "tc":
                    text = f"{label} 今日" if days == 0 else f"{label} {days}日"
                else:
                    text = f"{label} TODAY" if days == 0 else f"{label} {days}d"
                eff = _section_effect(config, "countdown")
                pages.append(_page(f"countdown:{cd_idx}", text, effect=eff, speed=speed, config=config))
                cd_idx += 1
        elif section == "lunar":
            lunar_text = format_lunar_text(
                now, lang=config.weather_lang, solar_term_only=config.lunar_solar_term_only,
            )
            if lunar_text:
                pages.append(_page("lunar", lunar_text,
                                   effect=_section_effect(config, "lunar"), speed=speed, config=config))
        elif section == "forecast":
            fc_text = snapshot.forecast or snapshot.fallbacks.get("forecast", "")
            if fc_text:
                pages.append(_page("forecast", fc_text,
                                   effect=_section_effect(config, "forecast"), speed=speed, config=config))
        elif section == "aqhi":
            aqhi_text = snapshot.aqhi or snapshot.fallbacks.get("aqhi", "")
            if aqhi_text:
                pages.append(_page("aqhi", aqhi_text,
                                   effect=_section_effect(config, "aqhi"), speed=speed, config=config))
        elif section == "holiday":
            hol_text = snapshot.holiday or snapshot.fallbacks.get("holiday", "")
            if hol_text:
                pages.append(_page("holiday", hol_text,
                                   effect=_section_effect(config, "holiday"), speed=speed, config=config))
        elif section == "calendar":
            imported = _imported_calendar_titles(config.calendar_imported_ics, now)
            event_titles = list(dict.fromkeys([*snapshot.event_titles, *imported]))
            cal_idx = 1
            for title in event_titles:
                if _contains_chinese(title):
                    segs = segment_chinese_text(title)
                    eff = _section_effect(config, "calendar", zh_eff if len(segs) > 1 else None)
                    for seg in segs:
                        pages.append(_page(f"calendar:{cal_idx}", seg, effect=eff, speed=speed, config=config))
                        cal_idx += 1
                else:
                    pages.append(_page(f"calendar:{cal_idx}", title,
                                       effect=_section_effect(config, "calendar"), speed=speed, config=config))
                    cal_idx += 1
    if is_quiet_time(config, now):
        allowed = set(config.quiet_categories)
        pages = [p for p in pages if _daily_page_category(p.name) in allowed]
    return [p for p in pages if p.name not in hidden]


def _daily_page_category(name: str) -> str | None:
    if name in DAILY_PAGE_EXACT:
        return name
    if name.startswith("warning:"):
        return "weather"
    if name.startswith("leave:"):
        return "bus"
    for prefix in DAILY_PAGE_PREFIXES:
        if name.startswith(prefix):
            return prefix[:-1]
    return None


def sync_pages(existing_pages: list[display.Page], config: DailyConfig,
               snapshot: DailySnapshot, now: datetime,
               *, apply_section_settings: bool = False) -> list[display.Page]:
    """Merge live daily content into editable pages while following content_order.

    Daily pages always follow the configured stage order (`config.content_order`)
    and intra-stage order produced by `build_pages`. Matching daily pages keep
    their duration, region geometry, alignment, motion, speed, and extra regions
    unless `apply_section_settings` is True; only dynamic text and icons are
    refreshed. Custom pages (names not managed by the daily generator) are kept
    at their original playlist positions; stale daily pages are dropped.
    """
    generated = build_pages(config, snapshot, now)
    existing_by_name: dict[str, display.Page] = {}
    custom_pages: list[tuple[int, display.Page]] = []
    for idx, page in enumerate(existing_pages):
        if _daily_page_category(page.name) is None:
            custom_pages.append((idx, deepcopy(page)))
        elif page.name not in existing_by_name:
            existing_by_name[page.name] = page

    result: list[display.Page] = []
    for fresh in generated:
        existing = existing_by_name.get(fresh.name)
        if existing is None:
            result.append(fresh)
            continue
        merged = deepcopy(existing)
        text_changed = False
        if merged.regions and fresh.regions:
            fresh_text_region = next((r for r in fresh.regions if r.source == "Text"), None)
            fresh_text = fresh_text_region.text if fresh_text_region is not None else None
            fresh_has_icon = (
                fresh.regions[0].source == "Bitmap" and len(fresh.regions) >= 2
                and fresh.regions[1].source == "Text"
            )
            merged_has_icon = (
                merged.regions[0].source == "Bitmap" and len(merged.regions) >= 2
                and merged.regions[1].source == "Text"
            )
            if merged.regions[0].source == "Text" and fresh_text is not None:
                if fresh_has_icon:
                    # Transition [Text] -> [Bitmap, Text] (icons enabled or fallback -> live)
                    text_reg = merged.regions[0]
                    text_changed = text_reg.text != fresh_text
                    text_reg.text = fresh_text
                    if apply_section_settings or (text_reg.x == 0 and text_reg.w == display.SIZE[0]):
                        text_reg.x = fresh.regions[1].x
                        text_reg.w = fresh.regions[1].w
                    if apply_section_settings:
                        text_reg.align = fresh.regions[1].align
                        text_reg.effect = fresh.regions[1].effect
                        text_reg.speed = fresh.regions[1].speed
                    merged.regions.insert(0, deepcopy(fresh.regions[0]))
                else:
                    text_changed = merged.regions[0].text != fresh_text
                    merged.regions[0].text = fresh_text
                    if apply_section_settings and fresh_text_region is not None:
                        fr = fresh_text_region
                        merged.regions[0].x = fr.x
                        merged.regions[0].w = fr.w
                        merged.regions[0].align = fr.align
                        merged.regions[0].effect = fr.effect
                        merged.regions[0].speed = fr.speed
            elif merged_has_icon:
                if fresh_has_icon:
                    merged.regions[0].frames = list(fresh.regions[0].frames)
                    if fresh_text is not None:
                        text_changed = merged.regions[1].text != fresh_text
                        merged.regions[1].text = fresh_text
                    if apply_section_settings:
                        fr = fresh.regions[1]
                        merged.regions[1].x = fr.x
                        merged.regions[1].w = fr.w
                        merged.regions[1].align = fr.align
                        merged.regions[1].effect = fr.effect
                        merged.regions[1].speed = fr.speed
                elif fresh.regions[0].source == "Text" and fresh_text is not None:
                    # Transition [Bitmap, Text] -> [Text] (icons disabled or warning threshold)
                    icon_w = merged.regions[0].w
                    del merged.regions[0]
                    text_reg = merged.regions[0]
                    text_changed = text_reg.text != fresh_text
                    text_reg.text = fresh_text
                    if apply_section_settings or (text_reg.x == icon_w + 2 and text_reg.w == display.SIZE[0] - (icon_w + 2)):
                        text_reg.x = fresh.regions[0].x
                        text_reg.w = fresh.regions[0].w
                    if apply_section_settings:
                        text_reg.align = fresh.regions[0].align
                        text_reg.effect = fresh.regions[0].effect
                        text_reg.speed = fresh.regions[0].speed
        if apply_section_settings and fresh.name.startswith("greeting:"):
            if len(fresh.regions) >= 2 and fresh.regions[1].source == "Clock":
                if len(merged.regions) >= 2 and merged.regions[1].source == "Clock":
                    merged.regions[1] = deepcopy(fresh.regions[1])
                else:
                    merged.regions.append(deepcopy(fresh.regions[1]))
            elif len(merged.regions) >= 2 and merged.regions[1].source == "Clock":
                del merged.regions[1]
        if apply_section_settings:
            merged.seconds = fresh.seconds
        elif text_changed:
            merged.seconds = _section_duration(
                config, _daily_page_category(merged.name),
                auto_seconds_for_page(merged, config=config))
        result.append(merged)

    for idx, page in custom_pages:
        result.insert(min(idx, len(result)), page)
    return result


def bus_items(config: DailyConfig, snapshot: DailySnapshot | None, now: datetime):
    """Yield one stable slot per active route, stop and direction, in schedule order."""
    seen = set()
    for selection in active_selections(config, now):
        key = (selection.route_id, selection.stop_id, selection.direction_id)
        if key in seen:
            continue
        seen.add(key)
        prefix = ":".join(("bus", *key))
        entries = snapshot.arrivals.get(key) if snapshot else None
        if entries:
            destination, minutes = entries[0]
            label = _format_bus_destination(selection.route_id, destination, bus_shorthand=config.bus_shorthand)
            text = f"{selection.route_id} {label} {minutes}m"
        else:
            minutes = None
            fallback = snapshot.fallbacks.get(prefix) if snapshot else None
            text = fallback or f"{selection.route_id} No ETA"
        yield f"{prefix}:1", selection, text, minutes


def _format_bus_destination(route_id: str, destination: str, *, bus_shorthand: bool) -> str:
    if route_id.strip().upper() == "36B":
        lowered = destination.lower()
        if any(token in destination for token in ("西九龍", "佐敦")) or any(
                token in lowered for token in ("west kowloon", "jordan")):
            return "西九龍站"
    if _contains_chinese(destination):
        return destination
    if bus_shorthand:
        try:
            return destination_shorthand(destination)
        except ValueError:
            return destination[:8]
    return destination


def _contains_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


_ZH_CLAUSE_SPLIT = re.compile(r"[\s\u3000，。；：！？、—–]+")
_ZH_SOFT_BREAK_BEFORE = frozenset("在及與或但並而為至到由於因把被將指稱料預另亦均已仍再又")
_ZH_UNIT_CHARS = frozenset("度倍元隻名個人條次時分秒年月日公里厘米米%°℃")


def _text_width(text: str, font_height: int = 16) -> float:
    return display.font(font_height).getlength(text)


def _split_long_clause(clause: str, max_width: int, font_height: int) -> list[str]:
    parts: list[str] = []
    remaining = clause.strip()
    while remaining:
        if _text_width(remaining, font_height) <= max_width:
            parts.append(remaining)
            break
        # Find the longest prefix that fits within max_width.
        fit = 0
        for i in range(1, len(remaining) + 1):
            if _text_width(remaining[:i], font_height) <= max_width:
                fit = i
            else:
                break
        fit = max(1, fit)
        cut = fit
        # Avoid splitting inside an ASCII/digit run (e.g. "97", "12").
        if (cut < len(remaining)
                and remaining[cut - 1].isascii() and remaining[cut - 1].isalnum()
                and remaining[cut].isascii() and remaining[cut].isalnum()):
            back = cut
            while back > 1 and remaining[back - 1].isascii() and remaining[back - 1].isalnum():
                back -= 1
            if back > 1:
                cut = back
        # Avoid separating a digit from its immediately following Chinese unit (e.g. "10度").
        elif (cut < len(remaining)
                and remaining[cut - 1].isdigit()
                and remaining[cut] in _ZH_UNIT_CHARS):
            back = cut - 1
            while back > 1 and remaining[back - 1].isdigit():
                back -= 1
            if back > 1:
                cut = back
        # Prefer a natural Chinese phrasing boundary in the second half of the line.
        min_soft = max(2, cut // 2)
        for idx in range(cut - 1, min_soft - 1, -1):
            if remaining[idx] in _ZH_SOFT_BREAK_BEFORE:
                cut = idx
                break
        parts.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    return [p for p in parts if p]


def segment_chinese_text(text: str, max_width: int = 144, font_height: int = 16,
                         *, pack: bool = False) -> list[str]:
    """Break a Chinese headline into readable clauses that fit within max_width px."""
    raw_clauses = [c.strip() for c in _ZH_CLAUSE_SPLIT.split(text.strip()) if c.strip()]
    if not raw_clauses:
        return [text.strip()] if text.strip() else []
    result: list[str] = []
    for clause in raw_clauses:
        if _text_width(clause, font_height) <= max_width:
            result.append(clause)
        else:
            result.extend(_split_long_clause(clause, max_width, font_height))
    if pack and len(result) > 1:
        packed: list[str] = []
        for item in result:
            if packed and _text_width(f"{packed[-1]}  {item}", font_height) <= max_width:
                packed[-1] = f"{packed[-1]}  {item}"
            else:
                packed.append(item)
        return packed
    return result


def reminder_items(config: DailyConfig, now: datetime):
    """Yield each active line alongside its Daily display segments and effect."""
    effect = _section_effect(config, "reminder")
    for text in active_reminders(config, now):
        parts, motion = _reminder_parts(text, effect, config.zh_multiseg_effect)
        yield text, parts, motion


@lru_cache(128)
def _reminder_parts(text: str, effect: str | None, zh_effect: str) -> tuple[tuple[str, ...], str | None]:
    """Horizontal motion needs the original line, including spacing and punctuation."""
    if effect in ("Left", "Right") or not _contains_chinese(text):
        return (text,), effect
    parts = segment_chinese_text(text)
    if len(parts) > 1 and effect is None:
        effect = zh_effect
    return ((text,) if effect == "Left" else tuple(parts)), effect


def auto_seconds_for_page(page: display.Page, config: DailyConfig | None = None) -> int:
    """Compute a page's duration from its active regions with no hardcoded default."""
    durations = []
    short_s = config.short_page_seconds if config else 5
    allow_long = bool(config and config.news_mode == "scroll" and page.name == "headline:1")
    for r in page.regions:
        if r.source == "Text":
            durations.append(_auto_seconds(r.text, r.effect, r.w, r.speed,
                                           config=config, allow_long_scroll=allow_long))
        elif r.source == "Clock":
            durations.append(short_s)
    return max(durations) if durations else short_s


def _auto_seconds(text: str, effect: str, width: int = 144, speed: int = 16,
                  config: DailyConfig | None = None, *,
                  allow_long_scroll: bool = False) -> int:
    """Estimate a comfortable display duration from motion type and rendered width."""
    min_s = config.min_page_seconds if config else 2
    max_s = config.max_page_seconds if config else 45
    short_s = config.short_page_seconds if config else 5
    text_w = _text_width(text)
    if effect == "Left":
        scroll_speed = display.native_left_speed_for(speed) if width == display.SIZE[0] else speed
        travel_cols = (max(width, text_w) + width) if width == display.SIZE[0] else (text_w + width)
        travel_seconds = math.ceil(travel_cols / max(1, scroll_speed))
        if text_w <= width:
            return max(min_s, min(max_s, max(short_s, travel_seconds)))
        cap = max(max_s, 300) if allow_long_scroll else max_s
        return max(min_s, min(cap, travel_seconds))
    if effect == "Right":
        if text_w <= width:
            return max(min_s, min(max_s, short_s))
        return max(min_s, min(max_s, math.ceil((text_w + width) / max(1, speed))))
    if effect == "Up":
        up_seconds = display.native_up_seconds_for(speed)
        return max(max(4, min_s), min(min(8, max_s), round(up_seconds + 0.36 + len(text) * 0.35)))
    if effect == "Fade":
        return max(min_s, min(min(10, max_s), round(display.FADE_SECONDS + 1.65 + len(text) * 0.15)))
    if effect == "Static":
        if _contains_chinese(text):
            return max(min_s, min(min(5, max_s), round(1.2 + len(text) * 0.25)))
        return max(min_s, min(min(10, max_s), round(2.5 + len(text) * 0.15)))
    return max(min_s, min(min(10, max_s), round(2.5 + len(text) * 0.15)))


def _section_effect(config: DailyConfig, section: str,
                    default: str | None = None) -> str | None:
    chosen = config.section_effects.get(section, "Auto")
    if chosen and chosen != "Auto":
        return chosen
    return default


def _section_align(config: DailyConfig | None, section: str | None,
                   default: str = "Center") -> str:
    if config and section:
        chosen = config.section_aligns.get(section, "Auto")
        if chosen in ("Left", "Center", "Right"):
            return chosen
    if config and config.default_align in ("Left", "Center", "Right"):
        return config.default_align
    return default


def _section_indent(config: DailyConfig | None, section: str | None) -> int:
    if config and section:
        if section in config.section_indents and config.section_indents[section] > 0:
            return config.section_indents[section]
        return config.default_indent
    return 0


def _section_speed(config: DailyConfig | None, section: str | None, fallback: int) -> int:
    if config and section:
        override = config.section_speeds.get(section, 0)
        if override > 0:
            return override
    return fallback


def _section_duration(config: DailyConfig | None, section: str | None, fallback: int) -> int:
    if config and section:
        override = config.section_durations.get(section, 0)
        if override > 0:
            return override
    return fallback


def _apply_layout(base_x: int, base_w: int, align: str, indent: int) -> tuple[int, int]:
    indent = max(0, min(indent, base_w - 1))
    if align == "Left":
        return base_x + indent, base_w - indent
    if align == "Right":
        return base_x, base_w - indent
    margin = min(indent, (base_w - 1) // 2)
    return base_x + margin, base_w - 2 * margin


def _page(name: str, text: str, effect: str | None = None,
          speed: int = 16, config: DailyConfig | None = None) -> display.Page:
    chosen = effect or ("Up" if _contains_chinese(text) else "Left")
    section = _daily_page_category(name)
    align = _section_align(config, section, "Center")
    indent = _section_indent(config, section)
    actual_speed = _section_speed(config, section, speed)
    x, w = _apply_layout(0, 144, align, indent)
    clipped = text[:1024]
    region = display.Region(text=clipped, x=x, w=w, align=align, effect=chosen, speed=actual_speed)
    seconds = _section_duration(config, section, _auto_seconds(clipped, chosen, w, actual_speed, config=config))
    return display.Page(name=name, seconds=seconds, regions=[region])


def _greeting_time_page(name: str, greeting: str, now: datetime | None = None,
                        effect: str | None = None, speed: int = 16,
                        config: DailyConfig | None = None) -> display.Page:
    now = now or datetime.now()
    chosen = effect or "Static"
    align = _section_align(config, "greeting", "Left")
    indent = _section_indent(config, "greeting")
    actual_speed = _section_speed(config, "greeting", speed)
    clock_fmt = config.greeting_time_format if config else "%d %H:%M"
    clock_region = display.Region(source="Clock", clock=clock_fmt, x=0, y=0,
                                  w=display.SIZE[0], h=display.SIZE[1],
                                  align="Right", effect="Static", speed=actual_speed)
    gap = 2
    clock_w = min(display.SIZE[0] - gap - 1, max(1, display.source(clock_region, 0, now).width))
    clock_x = display.SIZE[0] - clock_w
    base_w = max(1, clock_x - gap)
    clock_region.x = clock_x
    clock_region.w = clock_w
    x, w = _apply_layout(0, base_w, align, indent)
    clipped = greeting[:1024]
    text_region = display.Region(text=clipped, x=x, w=w, align=align, effect=chosen, speed=actual_speed)
    seconds = _section_duration(config, "greeting", _auto_seconds(clipped, chosen, w, actual_speed, config=config))
    page = display.Page(name=name, seconds=seconds, regions=[text_region, clock_region])
    page.regions = display.greeting_layout(page, now)
    return page


def _icon_page(name: str, text: str, icon_key: str, effect: str | None = None,
               speed: int = 16, config: DailyConfig | None = None) -> display.Page:
    chosen = effect or ("Up" if _contains_chinese(text) else "Left")
    section = _daily_page_category(name)
    align = _section_align(config, section, "Left")
    indent = _section_indent(config, section)
    actual_speed = _section_speed(config, section, speed)
    frame = icon_frame(icon_key)
    icon_w = min(display.SIZE[0] - 1, max(1, display.unpack(frame).width))
    text_w = _text_width(text)
    gap = min(2, int(display.SIZE[0] - icon_w - text_w)) if icon_w + text_w <= display.SIZE[0] else 2
    label_base_x = icon_w + gap
    label_base_w = max(1, display.SIZE[0] - label_base_x)
    x, w = _apply_layout(label_base_x, label_base_w, align, indent)
    clipped = text[:1024]
    icon = display.Region(source="Bitmap", x=0, y=0, w=icon_w, h=display.SIZE[1],
                          effect="Static", frames=[frame])
    label = display.Region(text=clipped, x=x, y=0, w=w, h=display.SIZE[1],
                           align=align, effect=chosen, speed=actual_speed)
    seconds = _section_duration(config, section, _auto_seconds(clipped, chosen, w, actual_speed, config=config))
    return display.Page(name=name, seconds=seconds, regions=[icon, label])
