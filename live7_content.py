"""Independent Live7 project format and renderer for the editor and TCP output."""
from base64 import b64decode, b64encode
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from functools import lru_cache
import json
import math
from pathlib import Path
import re

from PIL import Image, ImageOps

import display
from daily_playlist import bus_items, reminder_items
from live7 import COLORS, HOLD_FOREVER, PROG_MAX, Program, Ticker, halves, pack_image
from lunar import _MONTH_NAMES_TC, _DAY_NAMES_TC, format_lunar_text, solar_to_lunar
from weather_icons import icon_frame, load_hko_bmp

SOURCES = ("Text", "Clock", "Image", "Daily")
DAILY_FILTERS = (
    "All", "Greeting", "Clock", "Weather", "Weather icon", "Bus", "Headline",
    "Reminder", "Calendar", "Countdown", "Holiday", "Lunar",
    "Warning", "Forecast", "AQHI",
)
EFFECTS = ("Static", "Left", "Right", "Up", "Down")
TICKERS = ("Off", "Text", "Headlines")
SIZE = (128, 32)


@dataclass
class Region:
    source: str = "Text"
    text: str = "Welcome"
    clock: str = "%H:%M:%S"
    image: str = ""
    daily_filter: str = "All"
    daily_index: int = 0
    pattern: str = "{text}"
    color: str = "Cyan"
    align: str = "Center"
    effect: str = "Static"
    speed: int = 16
    x: int = 0
    y: int = 0
    w: int = 128
    h: int = 16


@dataclass
class Page:
    name: str = "New page"
    seconds: int = 15
    regions: list[Region] = field(default_factory=lambda: [Region()])
    ticker: str = "Off"
    message: str = "Welcome aboard"
    color: str = "Yellow"
    scans: int = 10
    auto_scroll_seconds: bool = False

    @property
    def height(self):
        return 32 if self.ticker == "Off" else 16


def demo():
    return [Page("Clock & ticker", regions=[Region(source="Clock")], ticker="Text")]


def import_image(path):
    with Image.open(path) as original:
        rgba = ImageOps.exif_transpose(original).convert("RGBA")
        rgba.thumbnail(SIZE, Image.Resampling.LANCZOS)
        rgb = Image.new("RGB", rgba.size)
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        return b64encode(bytes(rgb.size) + rgb.tobytes()).decode("ascii")


@lru_cache(64)
def bitmap(data):
    raw = b64decode(data, validate=True)
    if len(raw) < 2 or not 1 <= raw[0] <= 128 or not 1 <= raw[1] <= 32 or len(raw) != 2 + raw[0]*raw[1]*3:
        raise ValueError("Invalid Live7 image")
    return Image.frombytes("RGB", tuple(raw[:2]), raw[2:]).point(lambda p: 255 if p >= 128 else 0)


def validate(pages):
    if not pages:
        raise ValueError("At least one page is required")
    for p in pages:
        if (not isinstance(p.name, str) or type(p.seconds) is not int or not 1 <= p.seconds <= 86400
                or not isinstance(p.auto_scroll_seconds, bool)
                or p.ticker not in TICKERS or p.color not in COLORS or type(p.scans) is not int
                or not 0 <= p.scans <= 255 or not isinstance(p.message, str)
                or len(p.message) > 4096 or not p.regions):
            raise ValueError("Invalid Live7 page or ticker")
        for r in p.regions:
            if (not all(type(n) is int for n in (r.x, r.y, r.w, r.h, r.speed, r.daily_index))
                    or not 0 <= r.x < r.x + r.w <= 128 or not 0 <= r.y < r.y + r.h <= p.height
                    or r.source not in SOURCES or r.color not in COLORS or r.align not in display.ALIGN
                    or r.daily_filter not in DAILY_FILTERS or not 0 <= r.daily_index <= 99
                    or r.effect not in EFFECTS or not 1 <= r.speed <= 120
                    or not isinstance(r.text, str) or len(r.text) > 1024 or not isinstance(r.image, str)
                    or not isinstance(r.pattern, str) or len(r.pattern) > 1024
                    or not isinstance(r.clock, str) or not 1 <= len(r.clock) <= 64
                    or not display._valid_clock_format(r.clock)):
                raise ValueError("Invalid Live7 region or clock format")
            if r.image:
                bitmap(r.image)


def save(path, pages):
    validate(pages)
    display.write_project(path, {"live7": 1, "pages": [asdict(p) for p in pages]})


def load(path):
    if Path(path).stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Live7 project exceeds 32 MiB")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("live7") != 1:
        raise ValueError("Choose a Live7 project")
    pages = []
    for spec in data["pages"]:
        regions = [Region(**item) for item in spec.pop("regions")]
        pages.append(Page(regions=regions, **spec))
    validate(pages)
    return pages


def rgb(color):
    mask = COLORS.index(color) + 1
    return tuple(255 if mask & bit else 0 for bit in (1, 2, 4))


def timed_page(pages, elapsed, durations=None):
    secs = [max(1, d) for d in durations] if durations is not None else [page.seconds for page in pages]
    elapsed %= sum(secs)
    for page, dur in zip(pages, secs):
        if elapsed < dur:
            return page, elapsed
        elapsed -= dur
    return pages[0], 0


def has_horizontal_scroll(page):
    """Return True if the page has any Left/Right scrolling region or an active ticker."""
    return page.ticker != "Off" or any(r.effect in ("Left", "Right") for r in page.regions)


def scroll_offscreen_seconds(page, now=None, daily=(), headlines=(), *,
                             snapshot=None, daily_config=None, hz=584, paused=False):
    """Return seconds for all Left/Right scrolls (and ticker) on `page` to scroll off-screen, or None."""
    now = now or datetime.now()
    durations = []
    for r in page.regions:
        if r.effect not in ("Left", "Right"):
            continue
        speed = float(max(1, r.speed))
        if (r.effect == "Left" and page.ticker == "Off"
                and r.x == 0 and r.w == 128 and (r.y, r.h) in ((0, 32), (0, 16), (16, 16))):
            scans = _px_speed_to_scans(r.speed, hz)
            speed = min(speed, max(60, hz) / scans)
        if r.source == "Daily" and r.daily_filter == "Reminder" and daily_config is not None:
            items = _scrolling_reminders(daily, daily_config, now)
            if items:
                if r.daily_index > len(items):
                    tiles = [display.lettering("No reminder", r.h)]
                else:
                    tiles = [
                        display.lettering(_apply_pattern(r.pattern, text, {"index": i, "count": len(items)}), r.h)
                        for i, text in enumerate(items, 1) if not r.daily_index or r.daily_index == i
                    ]
                durations.append(math.ceil(sum(r.w + t.width for t in tiles) / speed))
                continue
        tile = _source_tile(r, now, 0, daily, snapshot=snapshot, daily_config=daily_config)
        durations.append(math.ceil((r.w + tile.width) / speed))
    if page.ticker != "Off" and not paused and page.scans > 0:
        message = page.message if page.ticker == "Text" else "   ·   ".join(headlines) or "Waiting for headlines"
        tile = display.lettering(message[:4096], 16)
        ticker_speed = max(60, hz) / page.scans
        durations.append(math.ceil((SIZE[0] + tile.width) / ticker_speed))
    if not durations:
        return None
    return max(1, min(86400, max(durations)))


def page_seconds(page, now=None, daily=(), headlines=(), *,
                 snapshot=None, daily_config=None, hz=584, paused=False):
    """Return effective page duration in seconds, using scroll-off-screen time when enabled."""
    if page.auto_scroll_seconds:
        auto = scroll_offscreen_seconds(
            page, now=now, daily=daily, headlines=headlines,
            snapshot=snapshot, daily_config=daily_config, hz=hz, paused=paused,
        )
        if auto is not None:
            return auto
    return page.seconds


def _fit_mono(tile, size):
    if tile.width <= size[0] and tile.height <= size[1]:
        return tile.resize(size, Image.Resampling.NEAREST)
    # Nearest-neighbour reduction can drop an entire colon or a vertical stroke.
    grey = tile.convert("L").resize(size, Image.Resampling.BILINEAR)
    return grey.point(lambda v: 255 if v >= 110 else 0, mode="1")


def filter_daily(pages, daily_filter="All"):
    """Select Daily playlist pages matching a Live7 region's daily_filter."""
    if daily_filter == "All":
        return [p for p in pages if not p.name.startswith("headline:")]
    if daily_filter == "Greeting":
        return [p for p in pages if p.name.startswith("greeting:")]
    if daily_filter == "Clock":
        return [p for p in pages if p.name == "clock"]
    if daily_filter == "Weather":
        return [p for p in pages if p.name == "weather" or p.name.startswith("weather:")]
    if daily_filter == "Bus":
        return [p for p in pages if p.name.startswith("bus:")]
    if daily_filter == "Headline":
        return [p for p in pages if p.name.startswith("headline:")]
    if daily_filter == "Reminder":
        return [p for p in pages if p.name.startswith("reminder:")]
    if daily_filter == "Calendar":
        return [p for p in pages if p.name.startswith("calendar:")]
    if daily_filter == "Countdown":
        return [p for p in pages if p.name.startswith("countdown:")]
    if daily_filter == "Holiday":
        return [p for p in pages if p.name == "holiday"]
    if daily_filter == "Lunar":
        return [p for p in pages if p.name == "lunar"]
    if daily_filter == "Warning":
        return [p for p in pages if p.name.startswith("warning:")]
    if daily_filter == "Forecast":
        return [p for p in pages if p.name == "forecast"]
    if daily_filter == "AQHI":
        return [p for p in pages if p.name == "aqhi"]
    return []


DAILY_FORMAT_HINTS = {
    "Lunar": "{text} {short} {month} {day} {leap} {term} {term_en}",
    "Greeting": "{text} {part}",
    "Clock": "{text} (+ strftime, %cw/%cW)",
    "Bus": "{text} {route} {dest} {eta} {index} {count}",
    "Weather": "{text} {temp} {humidity} {cond} {uv} {rain}",
    "Forecast": "{text} {min} {max} {range} {psr}",
    "AQHI": "{text} {aqhi} {level}",
    "Holiday": "{text} {name} {days}",
    "Warning": "{text} {title} {index} {count}",
    "Headline": "{text} {index} {count}",
    "Calendar": "{text} {index} {count}",
    "Reminder": "{text} {index} {count}",
    "Countdown": "{text} {name} {days} {index} {count}",
}


def _apply_pattern(pattern, value, tokens=None):
    if not pattern or pattern in ("{text}", "{value}"):
        return value
    mapping = {"text": value, "value": value, "short": value.removeprefix("農曆")}
    if tokens:
        for key, val in tokens.items():
            mapping[key] = val
    return re.sub(
        r"\{([^{}]+)\}",
        lambda m: str(mapping[m.group(1)]) if m.group(1) in mapping else m.group(0),
        pattern,
    )


def _extract_tokens(daily_filter, text, now, *, daily_config=None, index=1, count=1):
    """Build per-category template token dict for Live7 Format patterns."""
    tokens = {"text": text, "short": text.removeprefix("農曆"), "index": index, "count": count}
    if daily_filter == "Lunar":
        hkt_date = now.astimezone(display.daily_model.HKT).date() if (
            hasattr(display.daily_model, "HKT") and now.tzinfo is not None
        ) else now.date()
        info = solar_to_lunar(hkt_date)
        if info:
            tokens.update(
                month=_MONTH_NAMES_TC[info.month],
                day=_DAY_NAMES_TC[info.day],
                leap="閏" if info.is_leap else "",
                term=info.solar_term_tc,
                term_en=info.solar_term_en,
                short=f"{'閏' if info.is_leap else ''}{_MONTH_NAMES_TC[info.month]}{_DAY_NAMES_TC[info.day]}"
                      + (f"  {info.solar_term_tc}" if info.solar_term_tc else ""),
            )
    elif daily_filter == "Greeting":
        cfg = daily_config or display.daily_model.default_daily_config()
        tokens["part"] = display.daily_model.greeting_daypart(now.hour, cfg)
    elif daily_filter == "Bus":
        status = re.fullmatch(r"(\S+) (No ETA|ETA unavailable|ETA pending|unavailable)", text.strip())
        if status:
            tokens.update(route=status[1], dest="", eta=status[2])
            return tokens
        match = re.match(r"^(\S+)\s+(.*?)\s+(\d+[m分]|Arr|Due|離站|即將抵達)$", text.strip())
        if match:
            tokens.update(route=match.group(1), dest=match.group(2), eta=match.group(3))
        else:
            parts = text.split(None, 2)
            tokens.update(route=parts[0] if parts else "", dest=parts[1] if len(parts) > 1 else "",
                          eta=parts[2] if len(parts) > 2 else "")
    elif daily_filter == "Weather":
        temp = re.search(r"-?\d+(?:\.\d+)?\s*°C", text)
        hum = re.search(r"(?:RH\s*)?\d+\s*%", text, re.IGNORECASE)
        uv = re.search(r"(?:UV\s*\d+(?:\.\d+)?(?:\s+[A-Za-z]+)?|紫外線\s*\d+(?:\.\d+)?[^\s]*)", text, re.IGNORECASE)
        rain = re.search(r"(?:Rain\s*|雨量)?\d+(?:\.\d+)?\s*mm", text, re.IGNORECASE)
        # Extract condition text by dropping the metric tokens from double-space-joined parts.
        parts = [p.strip() for p in re.split(r"\s{2,}", text) if p.strip()]
        metric_pat = re.compile(r"^(-?\d+(?:\.\d+)?\s*°C|(?:RH\s*)?\d+\s*%|UV\b|紫外線|Rain\b|雨量|\d+(?:\.\d+)?\s*mm|stale$|過期$)", re.IGNORECASE)
        cond_parts = [p for p in parts if not metric_pat.search(p)]
        tokens.update(
            temp=temp.group(0) if temp else "",
            humidity=hum.group(0) if hum else "",
            cond=" ".join(cond_parts),
            uv=uv.group(0).strip() if uv else "",
            rain=rain.group(0).strip() if rain else "",
        )
    elif daily_filter == "Forecast":
        rng = re.search(r"(-?\d+)\s*[-–~]\s*(-?\d+)\s*°?C?", text)
        psr = re.search(r"(Low|Medium Low|Medium High|Medium|High|低|中低|中高|中|高)", text, re.IGNORECASE)
        tokens.update(
            min=f"{rng.group(1)}°C" if rng else "",
            max=f"{rng.group(2)}°C" if rng else "",
            range=f"{rng.group(1)}-{rng.group(2)}°C" if rng else "",
            psr=psr.group(1) if psr else "",
        )
    elif daily_filter == "AQHI":
        num = re.search(r"(?<!\w)(\d+\+?)(?!\w)", text)
        level = re.search(
            r"(Very High|V\.High|Moderate|Mod|Serious|Low|High|甚高|嚴重|低|中|高)",
            text, re.IGNORECASE,
        )
        tokens.update(aqhi=num.group(1) if num else "", level=level.group(1) if level else "")
    elif daily_filter in ("Holiday", "Countdown"):
        match = re.match(r"^(.*?)\s+\(?(\d+d|\d+日|\d+天|Today|今日|今天|D-\d+)\)?$", text.strip(), re.IGNORECASE)
        if match:
            tokens.update(name=match.group(1), days=match.group(2))
        else:
            tokens.update(name=text, days="")
    elif daily_filter == "Warning":
        tokens["title"] = text
    return tokens


def fallback_daily_items(daily_filter, now, *, snapshot=None, daily_config=None):
    """Return text items directly for a Daily category when omitted from the main playlist."""
    cfg = daily_config or display.daily_model.default_daily_config()
    if daily_filter == "Greeting":
        daypart = display.daily_model.greeting_daypart(now.hour, cfg)
        text = display.daily_model.greeting_text(cfg, daypart)
        return [text] if text else []
    if daily_filter == "Lunar":
        text = format_lunar_text(now, lang=cfg.weather_lang)
        return [text] if text else []
    if daily_filter == "Reminder":
        return list(display.daily_model.active_reminders(cfg, now))
    if daily_filter == "Countdown":
        items = []
        for item in display.daily_model.active_countdowns(cfg, now):
            if isinstance(item, tuple) and len(item) >= 2:
                label, days = item[0], item[1]
                if cfg.weather_lang == "tc":
                    items.append(f"{label} 今日" if days == 0 else f"{label} {days}日")
                else:
                    items.append(f"{label} TODAY" if days == 0 else f"{label} {days}d")
            else:
                items.append(str(item))
        return items
    if daily_filter == "Bus" and daily_config is not None:
        return [text for _, _, text, _ in bus_items(cfg, snapshot, now)]
    if snapshot is None:
        return []
    if daily_filter == "Weather":
        val = snapshot.weather or snapshot.fallbacks.get("weather", "")
        return [val] if val else []
    if daily_filter == "Forecast":
        val = snapshot.forecast or snapshot.fallbacks.get("forecast", "")
        return [val] if val else []
    if daily_filter == "AQHI":
        val = snapshot.aqhi or snapshot.fallbacks.get("aqhi", "")
        return [val] if val else []
    if daily_filter == "Holiday":
        val = snapshot.holiday or snapshot.fallbacks.get("holiday", "")
        return [val] if val else []
    if daily_filter == "Warning":
        return [title for title, _ in snapshot.weather_warnings if title]
    if daily_filter == "Headline":
        return [h for h in snapshot.headlines if h]
    if daily_filter == "Calendar":
        return [e for e in snapshot.event_titles if e]
    if daily_filter == "Bus":
        items = []
        for (route_id, _stop_id, _direction), entries in snapshot.arrivals.items():
            for dest, minutes in entries[:1]:
                if cfg.bus_shorthand and dest.isascii():
                    try:
                        label = display.daily_model.destination_shorthand(dest)
                    except ValueError:
                        label = dest
                else:
                    label = dest
                items.append(f"{route_id} {label} {minutes}m".strip())
        if not items:
            items = [v for k, v in snapshot.fallbacks.items() if k.startswith("bus:") and v]
        return items
    return []


def _scrolling_reminders(daily, config, now):
    """Recover complete lines from Daily pages without restoring hidden fragments."""
    matches = filter_daily(daily, "Reminder")
    if not matches:
        return display.daily_model.active_reminders(config, now)
    visible = {p.name: next((reg.text for reg in p.regions if reg.source == "Text"), None)
               for p in matches}
    items = []
    first = 1
    for text, parts, _ in reminder_items(config, now):
        group = tuple(visible.get(f"reminder:{i}") for i in range(first, first + len(parts)))
        if group == parts:
            items.append(text)
        else:
            items.extend(part for part in group if part is not None)
        first += len(parts)
    return items


def _region_tile_and_phase(r, now, elapsed, daily, *, snapshot=None, daily_config=None, offscreen_scroll=False):
    phase = int(elapsed * r.speed)
    if (r.source == "Daily" and r.daily_filter == "Reminder"
            and r.effect in ("Left", "Right") and daily_config is not None):
        items = _scrolling_reminders(daily, daily_config, now)
        if items:
            if r.daily_index > len(items):
                return display.lettering("No reminder", r.h), phase
            tiles = [display.lettering(_apply_pattern(r.pattern, text, {"index": i, "count": len(items)}), r.h)
                     for i, text in enumerate(items, 1) if not r.daily_index or r.daily_index == i]
            # Advance only after a full pass, starting each new line at its own origin.
            periods = [(r.w + tile.width) if offscreen_scroll else (max(r.w, tile.width) + 10) for tile in tiles]
            phase %= sum(periods)
            for tile, period in zip(tiles, periods):
                if phase < period:
                    return tile, phase
                phase -= period
    return _source_tile(r, now, elapsed, daily, snapshot=snapshot, daily_config=daily_config), phase


def _region_tile(r, now, elapsed, daily, *, snapshot=None, daily_config=None):
    return _region_tile_and_phase(r, now, elapsed, daily, snapshot=snapshot, daily_config=daily_config)[0]


def _source_tile(r, now, elapsed, daily, *, snapshot=None, daily_config=None):
    if r.source == "Image":
        if not r.image:
            return Image.new("RGB", (1, 1))
        image = bitmap(r.image)
        scale = min(r.w/image.width, r.h/image.height)
        size = tuple(max(1, round(d*scale)) for d in image.size)
        return image.resize(size, Image.Resampling.NEAREST)
    if r.source == "Daily" and r.daily_filter == "Weather icon":
        code = snapshot.weather_icon_code if snapshot else None
        key = snapshot.weather_icon if snapshot else ""
        icon = load_hko_bmp(code) or load_hko_bmp(key)
        if icon is None and key:
            icon = display.unpack(icon_frame(key))
        if icon is None:
            return display.lettering("No icon", r.h)
        scale = min(r.w / icon.width, r.h / icon.height)
        size = tuple(max(1, round(d * scale)) for d in icon.size)
        return icon if icon.size == size else icon.resize(size, Image.Resampling.NEAREST)
    if r.source == "Daily" and r.daily_filter == "Clock":
        value = display.daily_model.format_clock_text(
            now, display.sign_clock.TEMPLATES.get(r.clock, r.clock)
        )
        formatted = _apply_pattern(r.pattern, value)
        if formatted == value:
            tile = display.source(display.Region(source="Clock", clock=r.clock, h=r.h), 0, now)
        else:
            tile = display.lettering(formatted, r.h)
        if tile.width > r.w and r.effect not in ("Left", "Right"):
            tile = _fit_mono(tile, (r.w, r.h))
        return tile
    if r.source == "Daily" and r.daily_filter != "All":
        matches = filter_daily(daily, r.daily_filter) if daily else []
        if r.daily_filter == "Bus" and daily_config is not None:
            # Reuse page timing, but a saved playlist may have stale or missing ETAs.
            by_name = {p.name: p for p in matches}
            matches = []
            for name, _, text, _ in bus_items(daily_config, snapshot, now):
                page = by_name.get(name)
                if name in daily_config.hidden_pages:
                    text = "No bus"
                elif snapshot is None and page is not None:
                    matches.append(page)
                    continue
                matches.append(display.Page(name, page.seconds if page else 5, [display.Region(text)]))
        if r.daily_filter == "Weather" and matches:
            combined = (snapshot.weather if snapshot and snapshot.weather else
                        "  ".join(reg.text for pg in matches for reg in pg.regions
                                  if reg.source == "Text" and reg.text))
            if combined:
                tokens = _extract_tokens("Weather", combined, now, daily_config=daily_config)
                tile = display.lettering(_apply_pattern(r.pattern, combined, tokens), r.h)
                if tile.width > r.w and r.effect not in ("Left", "Right"):
                    tile = _fit_mono(tile, (r.w, r.h))
                return tile
        if not matches:
            items = fallback_daily_items(r.daily_filter, now, snapshot=snapshot, daily_config=daily_config)
            if not items or (r.daily_index > 0 and r.daily_index > len(items)):
                tile = display.lettering(f"No {r.daily_filter.lower()}", r.h)
            else:
                idx = (r.daily_index - 1) if r.daily_index > 0 else (int(elapsed // 5) % len(items))
                text = items[idx]
                tokens = _extract_tokens(r.daily_filter, text, now, daily_config=daily_config,
                                         index=idx + 1, count=len(items))
                tile = display.lettering(_apply_pattern(r.pattern, text, tokens), r.h)
            if tile.width > r.w and r.effect not in ("Left", "Right"):
                tile = _fit_mono(tile, (r.w, r.h))
            return tile
        if r.daily_index > 0:
            if r.daily_index > len(matches):
                tile = display.lettering(f"No {r.daily_filter.lower()}", r.h)
                if tile.width > r.w and r.effect not in ("Left", "Right"):
                    tile = _fit_mono(tile, (r.w, r.h))
                return tile
            page, seconds = matches[r.daily_index - 1], elapsed
        else:
            page, seconds = timed_page(matches, elapsed)
        text_src = next((reg for reg in page.regions if reg.source == "Text"), None)
        if text_src is not None:
            idx = matches.index(page)
            tokens = _extract_tokens(r.daily_filter, text_src.text, now, daily_config=daily_config,
                                     index=idx + 1, count=len(matches))
            tile = display.lettering(_apply_pattern(r.pattern, text_src.text, tokens), r.h)
            if tile.width > r.w and r.effect not in ("Left", "Right"):
                tile = _fit_mono(tile, (r.w, r.h))
            return tile
        if len(page.regions) == 1 and page.regions[0].source == "Clock":
            tile = display.source(replace(page.regions[0], h=r.h), seconds, now)
            if tile.width > r.w and r.effect not in ("Left", "Right"):
                tile = _fit_mono(tile, (r.w, r.h))
            return tile
        return _fit_mono(display.render(page, seconds, now), (r.w, r.h))
    if r.source == "Daily" and daily:
        matches = filter_daily(daily, r.daily_filter)
        if not matches or (r.daily_index > 0 and r.daily_index > len(matches)):
            tile = display.lettering("No daily", r.h)
            if tile.width > r.w and r.effect not in ("Left", "Right"):
                tile = _fit_mono(tile, (r.w, r.h))
            return tile
        if r.daily_index > 0:
            page, seconds = matches[r.daily_index - 1], elapsed
        else:
            page, seconds = timed_page(matches, elapsed)
        return _fit_mono(display.render(page, seconds, now), (r.w, r.h))
    if r.source == "Clock":
        tile = display.source(display.Region(source="Clock", clock=r.clock, h=r.h), 0, now)
    else:
        tile = display.lettering("Select Daily" if r.source == "Daily" else r.text, r.h)
    if tile.width > r.w and r.effect not in ("Left", "Right"):
        tile = _fit_mono(tile, (r.w, r.h))
    return tile


def _paste(layer, tile, x, y, color):
    if tile.mode == "1":
        layer.paste(color, (x, y, x + tile.width, y + tile.height), tile)
    else:
        layer.paste(tile, (x, y))


def render(page, elapsed, now=None, daily=(), *, snapshot=None, daily_config=None):
    now = now or datetime.now()
    frame = Image.new("RGB", SIZE)
    for r in page.regions:
        tile, phase = _region_tile_and_phase(
            r, now, elapsed, daily, snapshot=snapshot, daily_config=daily_config,
            offscreen_scroll=page.auto_scroll_seconds,
        )
        base_x = {"Left": 0, "Center": (r.w-tile.width)//2, "Right": r.w-tile.width}[r.align]
        base_y = (r.h-tile.height)//2
        layer = Image.new("RGB", (r.w, r.h))
        color = rgb(r.color)
        if r.effect in ("Left", "Right"):
            if page.auto_scroll_seconds:
                period = r.w + tile.width
                offset = phase % period
                x = r.w - offset if r.effect == "Left" else -tile.width + offset
                _paste(layer, tile, x, base_y, color)
            else:
                period = max(r.w, tile.width) + 10
                offset = phase % period
                x = -offset if r.effect == "Left" else r.w - tile.width + offset
                _paste(layer, tile, x, base_y, color)
                _paste(layer, tile, x + (period if r.effect == "Left" else -period), base_y, color)
        elif r.effect == "Up":
            _paste(layer, tile, base_x, max(base_y, r.h - phase), color)
        elif r.effect == "Down":
            _paste(layer, tile, base_x, min(base_y, -tile.height + phase), color)
        else:
            _paste(layer, tile, base_x, base_y, color)
        frame.paste(layer, (r.x, r.y))
    return frame


@lru_cache(16)
def ticker_data(message):
    tile = display.lettering(message, 16)
    count = (tile.width + 7) // 8 + 6
    strip = Image.new("1", (count * 8, 16))
    strip.paste(tile)
    rows = strip.tobytes()
    columns = bytes(rows[y * count + c] for c in range(count) for y in range(16))
    return strip, columns


def ticker(page, headlines):
    if page.ticker == "Off":
        return None
    message = page.message if page.ticker == "Text" else "   ·   ".join(headlines) or "Waiting for headlines"
    return ticker_data(message[:4096])


def output_ticker(page, data, paused=False):
    return Ticker(data[1], 0 if paused else page.scans, COLORS.index(page.color)+1) if data else None


def preview_ticker(frame, strip, color, offset):
    """Same 128 blank pixels and repeating strips as the board's ring."""
    x = 128 - int(offset)
    if x < 0:
        x = -((-x) % strip.width)
    while x < 128:
        frame.paste(rgb(color), (x, 16, x+strip.width, 32), strip)
        x += strip.width


def has_seconds_clock(page):
    """Return True if any region on `page` formats seconds (%S / %T / %X / %c, excluding %cw/%cW)."""
    for r in page.regions:
        if r.source == "Clock" or (r.source == "Daily" and r.daily_filter == "Clock"):
            fmt = display.sign_clock.TEMPLATES.get(r.clock, r.clock)
            if re.search(r"%(?:S|T|X)|%c(?![wW])", fmt):
                return True
    return False


def _px_speed_to_scans(px_per_sec, hz):
    return max(1, min(255, round(max(60, hz) / max(1, px_per_sec))))


def _tile_to_scroll_columns(tile, height, gap=10):
    """Pack a monochrome/RGB tile into 1-bit column-major strips (8 px wide x `height`)."""
    mono = tile if tile.mode == "1" else tile.convert("L").point(lambda v: 255 if v >= 128 else 0, mode="1")
    width = (max(1, mono.width) + gap + 7) // 8 * 8
    strip = Image.new("1", (width, height))
    strip.paste(mono, (0, (height - mono.height) // 2))
    rows, n = strip.tobytes(), width // 8
    return bytes(rows[y * n + c] for c in range(n) for y in range(height))


def _append_page_v3(prog, page, now, daily, headlines, *, snapshot=None, daily_config=None,
                    hz=584, paused=False, hold_ms=None, allow_fallback_static=False):
    """Append Q7L3 bytecode commands for one Page to `prog`. Returns True if compiled."""
    dur_ms = HOLD_FOREVER if hold_ms is None else max(0, int(hold_ms))
    if page.ticker != "Off":
        if any(r.effect != "Static" for r in page.regions) and not allow_fallback_static:
            return False
        frame = render(page, 0, now=now, daily=daily, snapshot=snapshot, daily_config=daily_config)
        top_half = halves(pack_image(frame))[0]
        data = ticker(page, headlines)
        if not data:
            prog.page_image(frame, effect="static", speed=1, hold_ms=dur_ms)
            return True
        cols = data[1]
        if len(cols) // 16 > 1375:
            cols = cols[:1375 * 16]
        prog.top_7color(top_half, effect="static", speed=1, hold_ms=0)
        prog.scroll(
            cols,
            band="bottom",
            color=page.color,
            speed=0 if paused else page.scans,
            hold_ms=dur_ms,
            scroll_in=True,
            loop=True,
            clear_band=True,
        )
        return True

    moving = [r for r in page.regions if r.effect != "Static"]
    if not moving:
        frame = render(page, 0, now=now, daily=daily, snapshot=snapshot, daily_config=daily_config)
        prog.page_image(frame, effect="static", speed=1, hold_ms=dur_ms)
        return True

    # Single shared vertical slide-in (Up / Down) maps directly to PAGE_1B/PAGE_7C FX_UP/FX_DOWN.
    effects = {r.effect for r in moving}
    if len(effects) == 1 and next(iter(effects)) in ("Up", "Down"):
        fx = next(iter(effects)).lower()
        spd = _px_speed_to_scans(moving[0].speed, hz)
        # Render at t=10s so all Up/Down regions have settled at their final resting position.
        settled = render(page, 10.0, now=now, daily=daily, snapshot=snapshot, daily_config=daily_config)
        prog.page_image(settled, effect=fx, speed=spd, hold_ms=dur_ms)
        return True

    # Single full-width horizontal Left marquee band (top, bottom, or full) maps to CMD_SCROLL.
    if len(moving) == 1 and moving[0].effect == "Left":
        mr = moving[0]
        if mr.x == 0 and mr.w == 128 and (mr.y, mr.h) in ((0, 32), (0, 16), (16, 16)):
            band = "full" if mr.h == 32 else ("top" if mr.y == 0 else "bottom")
            static_regs = [r for r in page.regions if r is not mr]
            # Static regions only allowed in the opposite half for 16-row bands.
            if band == "bottom" and all(r.y + r.h <= 16 for r in static_regs):
                top_frame = render(replace(page, regions=static_regs), 0, now=now,
                                   daily=daily, snapshot=snapshot, daily_config=daily_config)
                prog.top_7color(halves(pack_image(top_frame))[0], effect="static", speed=1, hold_ms=0)
            elif static_regs:
                if not allow_fallback_static:
                    return False
                frame = render(page, 0, now=now, daily=daily, snapshot=snapshot, daily_config=daily_config)
                prog.page_image(frame, effect="static", speed=1, hold_ms=dur_ms)
                return True
            tile = _region_tile(mr, now, 0, daily, snapshot=snapshot, daily_config=daily_config)
            cols = _tile_to_scroll_columns(tile, mr.h, gap=10)
            if len(cols) // mr.h > 1375:
                cols = cols[:1375 * mr.h]
            prog.scroll(
                cols,
                band=band,
                color=mr.color,
                speed=_px_speed_to_scans(mr.speed, hz),
                hold_ms=dur_ms,
                scroll_in=True,
                loop=True,
                clear_band=True,
            )
            return True

    if allow_fallback_static:
        frame = render(page, 0, now=now, daily=daily, snapshot=snapshot, daily_config=daily_config)
        prog.page_image(frame, effect="static", speed=1, hold_ms=dur_ms)
        return True
    return False


def compile_page_v3(page, now=None, daily=(), headlines=(), *, snapshot=None, daily_config=None,
                    hz=584, paused=False):
    """Compile a single active Page into a standalone looping Q7L3 Program, or None if streaming needed."""
    now = now or datetime.now()
    prog = Program(repeat=1)
    try:
        ok = _append_page_v3(prog, page, now, daily, headlines, snapshot=snapshot,
                             daily_config=daily_config, hz=hz, paused=paused,
                             hold_ms=HOLD_FOREVER, allow_fallback_static=False)
        if not ok or prog.byte_len == 0 or prog.byte_len > PROG_MAX:
            return None
        return prog
    except ValueError:
        return None


def compile_playlist_v3(pages, now=None, daily=(), headlines=(), *, snapshot=None, daily_config=None,
                        hz=584, paused=False, allow_fallback_static=False):
    """Compile an entire multi-page playlist into one autonomous looping Q7L3 Program (<=22,012 B)."""
    if not pages:
        return None
    if not allow_fallback_static and any(has_seconds_clock(p) for p in pages):
        return None
    now = now or datetime.now()
    single = len(pages) == 1
    prog = Program(repeat=1 if single else 0)
    try:
        for p in pages:
            dur = page_seconds(p, now=now, daily=daily, headlines=headlines,
                               snapshot=snapshot, daily_config=daily_config,
                               hz=hz, paused=paused)
            hold_ms = HOLD_FOREVER if single else dur * 1000
            ok = _append_page_v3(prog, p, now, daily, headlines, snapshot=snapshot,
                                 daily_config=daily_config, hz=hz, paused=paused,
                                 hold_ms=hold_ms, allow_fallback_static=allow_fallback_static)
            if not ok:
                return None
        if prog.byte_len == 0 or prog.byte_len > PROG_MAX:
            return None
        return prog
    except ValueError:
        return None
