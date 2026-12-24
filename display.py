"""Portable playlists and a monochrome compositor shared by the editor and output."""
import base64
from dataclasses import dataclass, asdict, field, replace
from datetime import datetime
from functools import lru_cache
import gzip
import json
import os
from pathlib import Path
import tempfile

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageSequence
import sign_clock
import l060etx2 as sign
import daily_model

EFFECTS = ("Static", "Left", "Right", "Up", "Down", "Blink", "Fade", "Frames")
TYPES = ("Text", "Clock", "Bitmap", "Online text")
ALIGN = ("Left", "Center", "Right")
SIZE = (144, 16)


@dataclass
class Region:
    text: str = "New message"
    source: str = "Text"
    x: int = 0
    y: int = 0
    w: int = 144
    h: int = 16
    align: str = "Center"
    effect: str = "Static"
    speed: int = 16
    clock: str = sign_clock.DEFAULT_TEMPLATE
    frames: list[str] = field(default_factory=list)
    url: str = ""
    pattern: str = "{value}"
    refresh: int = 60


@dataclass
class Page:
    name: str = "New page"
    seconds: int = 10
    regions: list[Region] = field(default_factory=lambda: [Region()])


@dataclass
class Playlist:
    name: str = "Playlist"
    pages: list[Page] = field(default_factory=lambda: [Page()])
    daily: daily_model.DailyConfig | None = None


def demo():
    daily_config = daily_model.default_daily_config()
    now = datetime.now()
    daypart = daily_model.greeting_daypart(now.hour, daily_config)
    from daily_playlist import auto_seconds_for_page, _greeting_time_page
    from weather_icons import icon_frame
    daily_pages = [
        Page("clock", 0, [Region(now.strftime("%H:%M  %d-%m"), effect="Left", speed=16)]),
        Page("weather", 0, [
            Region(source="Bitmap", x=0, y=0, w=16, h=16, effect="Static", frames=[icon_frame("cloud")]),
            Region("Weather unavailable", x=18, y=0, w=126, h=16, align="Left", effect="Left", speed=16),
        ]),
        Page("headline:1", 0, [Region("No headline", effect="Left", speed=16)]),
        _greeting_time_page(f"greeting:{daypart}", daily_model.greeting_text(daily_config, daypart),
                            now=now, config=daily_config),
    ]
    for page in daily_pages:
        page.seconds = auto_seconds_for_page(page)
    return [
        Playlist("City service", [
            Page("Route & destination", 15, [
                Region("968", w=32),
                Region("Yuen Long Station   元朗站", x=34, w=110, effect="Left", align="Left")]),
            Page("Local time", 6, [Region(source="Clock")]),
            Page("Welcome", 5, [Region("Welcome aboard", effect="Fade", speed=12)])]),
        Playlist("Daily", daily_pages, daily=daily_config),
    ]


def save(path, lists):
    write_project(path, {"version": 2, "playlists": [asdict(p) for p in lists]})


def write_project(path, project):
    path = Path(path)
    data = json.dumps(project, separators=(",", ":"), ensure_ascii=False).encode()
    if path.suffix.lower() == ".gz":
        data = gzip.compress(data)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def load(path):
    opener = gzip.open if str(path).lower().endswith(".gz") else open
    with opener(path, "rb") as stream:
        data = json.loads(stream.read(32 * 1024 * 1024))
    if data.get("version") not in (1, 2):
        raise ValueError("Unsupported project version")
    lists = []
    for entry in data["playlists"]:
        daily = daily_model.config_from_dict(entry.get("daily")) if data["version"] >= 2 else None
        playlist = Playlist(entry["name"], [], daily)
        for item in entry["pages"]:
            page = Page(item["name"], item["seconds"], [])
            if not isinstance(page.name, str) or type(page.seconds) is not int or not 1 <= page.seconds <= 86400:
                raise ValueError("Invalid page")
            for spec in item["regions"]:
                r = Region(**spec)
                if not (all(type(v) is int for v in (r.x, r.y, r.w, r.h, r.speed))
                        and 0 <= r.x < r.x + r.w <= 144 and 0 <= r.y < r.y + r.h <= 16
                        and r.effect in EFFECTS and r.source in TYPES and r.align in ALIGN
                        and isinstance(r.clock, str) and 0 < len(r.clock) <= 64
                        and _valid_clock_format(r.clock) and 1 <= r.speed <= 120
                        and isinstance(r.url, str) and len(r.url) <= 4096
                        and isinstance(r.pattern, str) and len(r.pattern) <= 1024
                        and type(r.refresh) is int and 5 <= r.refresh <= 86400
                        and isinstance(r.text, str) and len(r.text) <= 1024 and isinstance(r.frames, list)):
                    raise ValueError("Invalid region")
                for frame in r.frames:
                    unpack(frame)
                page.regions.append(r)
            if not page.regions:
                raise ValueError("Empty page")
            page.regions = greeting_layout(page, datetime.now())
            playlist.pages.append(page)
        if not playlist.pages or not isinstance(playlist.name, str):
            raise ValueError("Invalid playlist")
        lists.append(playlist)
    if not lists:
        raise ValueError("No playlists")
    return lists


def import_frames(paths):
    result = []
    for path in paths:
        with Image.open(path) as original:
            for frame in ImageSequence.Iterator(original):
                rgba = frame.convert("RGBA")
                grey = Image.new("L", rgba.size)
                grey.paste(rgba.convert("L"), mask=rgba.getchannel("A"))
                grey.thumbnail((4096, 16), Image.Resampling.LANCZOS)
                mono = grey.point(lambda p: 255 if p >= 128 else 0, mode="1")
                raw = mono.width.to_bytes(2, "little") + bytes([mono.height]) + mono.tobytes()
                result.append(base64.b64encode(raw).decode("ascii"))
    return result


@lru_cache(128)
def unpack(frame):
    data = base64.b64decode(frame, validate=True)
    if len(data) < 3:
        raise ValueError("Invalid bitmap")
    w, h = int.from_bytes(data[:2], "little"), data[2]
    if not 1 <= w <= 4096 or not 1 <= h <= 16 or len(data) != 3 + ((w+7)//8)*h:
        raise ValueError("Invalid bitmap")
    return Image.frombytes("1", (w, h), data[3:])


@lru_cache(16)
def font(height):
    return ImageFont.truetype(str(sign_clock.FONT_PATH), height)


@lru_cache(128)
def lettering(text, height):
    face = font(height)
    tile = Image.new("1", (max(1, round(face.getlength(text))), height))
    draw = ImageDraw.Draw(tile)
    draw.fontmode = "1"
    draw.text((0, round(height*13/16)), text, font=face, fill=1, anchor="ls")
    return tile


def _valid_clock_format(value):
    try:
        daily_model.format_clock_text(datetime.now(), sign_clock.TEMPLATES.get(value, value))
    except (TypeError, ValueError):
        return False
    return True


def _trim_right(tile):
    """Drop trailing blank columns while keeping at least one pixel."""
    bbox = tile.getbbox()
    return tile if bbox is None else tile.crop((0, 0, bbox[2], tile.height))


def _clock_tile(r, now, *, compact=False):
    value = daily_model.format_clock_text(now, sign_clock.TEMPLATES.get(r.clock, r.clock))
    if r.h == 16 and all(char in sign_clock.GLYPHS for char in value):
        cells = [sign_clock.GLYPHS[c] for c in value]
        widths = [2 if (compact and c == " ") else c_img.width for c, c_img in zip(value, cells)]
        total = sum(widths)
        # Every digit glyph has a 1px trailing blank column; drop it in compact mode
        # without touching digit cell widths so the clock does not jitter between ticks.
        if compact and value and value[-1].isdigit() and total > 1:
            total -= 1
        tile = Image.new("1", (max(1, total), 16))
        x = 0
        for cell, w in zip(cells, widths):
            tile.paste(cell.crop((0, 0, min(w, cell.width), 16)), (x, 0))
            x += w
        return tile
    tile = lettering(value, r.h)
    return _trim_right(tile) if compact else tile


def source(r, t, now, online=None):
    if r.source == "Online text" and online is not None:
        return lettering(online.get((r.url, r.pattern), r.text), r.h)
    if r.source == "Bitmap":
        if not r.frames:
            return Image.new("1", (1, 1))
        frame = int(t*r.speed) % len(r.frames) if r.effect == "Frames" else 0
        return unpack(r.frames[frame])
    if r.source == "Clock":
        return _clock_tile(r, now)
    return lettering(r.text, r.h)


def greeting_layout(page, now):
    """Give the right-anchored daily clock room without needlessly compressing the greeting."""
    regions = page.regions
    if not page.name.startswith("greeting:") or len(regions) < 2:
        return regions
    text, clock = regions[:2]
    if (text.source != "Text" or clock.source != "Clock" or text.y != clock.y
            or clock.x + clock.w != SIZE[0] or text.x >= clock.x):
        return regions
    gap = 2
    full_clock_w = source(clock, 0, now).width
    text_trim_w = _trim_right(lettering(text.text, text.h)).width
    if text.x + text_trim_w + gap + full_clock_w <= SIZE[0]:
        clock_w = min(SIZE[0] - gap - 1, full_clock_w)
    else:
        clock_w = min(SIZE[0] - gap - 1, _clock_tile(clock, now, compact=True).width)
    left = SIZE[0] - clock_w
    if clock_w == clock.w and text.w <= left - gap - text.x:
        return regions
    x = min(text.x, left - gap - 1)
    max_text_w = max(1, left - gap - x)
    text_w = min(text_trim_w, max_text_w)
    return [replace(text, x=x, w=text_w),
            replace(clock, x=left, w=clock_w), *regions[2:]]


FADE_SECONDS = sign.PAGE_FRAMES["F"] / sign.FRAMES_PER_SECOND


def _speed_tier(speed):
    return 1 if speed <= 10 else 2 if speed <= 24 else 3


def native_fade(page):
    """The sign can fade a complete image when every region fades together."""
    return bool(page.regions) and all(r.effect == "Fade" for r in page.regions)


def native_effect(page):
    """Return the L060ETX2 built-in command kind ('F', 'U1'-'U3', 'L1'-'L3') if
    the page maps directly to a native sign effect, else None."""
    if not page.regions:
        return None
    effects = {r.effect for r in page.regions}
    if len(effects) != 1:
        return None
    effect = next(iter(effects))
    if effect == "Fade":
        return "F"
    if effect == "Up":
        return f"U{_speed_tier(page.regions[0].speed)}"
    if effect == "Left" and len(page.regions) == 1:
        r = page.regions[0]
        if r.x == 0 and r.y == 0 and r.w == SIZE[0] and r.h == SIZE[1]:
            return f"L{_speed_tier(r.speed)}"
    return None


def native_up_seconds_for(speed):
    tier = _speed_tier(speed)
    return sign.PAGE_FRAMES[f"U{tier}"] / sign.FRAMES_PER_SECOND


def native_up_seconds(page):
    return native_up_seconds_for(page.regions[0].speed)


def native_left_speed_for(speed):
    kind = f"L{_speed_tier(speed)}"
    return sign.FRAMES_PER_SECOND * sign.LEFT_SPEED_FACTOR[kind]


def native_left_speed(page):
    return native_left_speed_for(page.regions[0].speed)


def native_left_bitmap(page, now=None, online=None):
    """Render a single full-width Left-scrolling region at its natural width
    with 144 trailing blank columns so L060ETX2 triggers native scroll-out."""
    now = now or datetime.now()
    r = page.regions[0]
    tile = source(r, 0, now, online)
    width = max(SIZE[0], tile.width) + SIZE[0]
    image = Image.new("1", (width, SIZE[1]))
    image.paste(tile, (0, (SIZE[1] - tile.height) // 2))
    return sign.Bitmap.from_image(image)


_BAYER_4X4 = (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)


@lru_cache(16)
def _fade_mask(phase, w, h):
    mask = Image.new("1", (w, h))
    # Build one 4x4 tile and repeat it across the region size.
    tile = Image.new("1", (4, 4))
    tile.putdata([255 if value < phase else 0 for value in _BAYER_4X4])
    for y in range(0, h, 4):
        for x in range(0, w, 4):
            mask.paste(tile, (x, y))
    return mask


def render(page, elapsed, now=None, online=None, *, fade_target=False):
    now = now or datetime.now()
    display = Image.new("1", SIZE)
    native_kind = native_effect(page)
    whole_fade = native_kind == "F"
    whole_up = (native_kind or "").startswith("U")
    whole_left = (native_kind or "").startswith("L")
    regions = greeting_layout(page, now)
    for r in regions:
        tile = source(r, elapsed, now, online)
        if page.name.startswith("greeting:") and len(regions) >= 2 and regions[1].source == "Clock":
            if r is regions[0] and tile.width > r.w:
                tile = _trim_right(tile)
            elif r is regions[1] and tile.width > r.w:
                tile = _clock_tile(r, now, compact=True)
            if (r is regions[0] or r is regions[1]) and tile.width > r.w:
                tile = tile.resize((r.w, tile.height), Image.Resampling.NEAREST)
        x = {"Left": 0, "Center": (r.w-tile.width)//2, "Right": r.w-tile.width}[r.align]
        y = (r.h-tile.height)//2
        layer = Image.new("1", (r.w, r.h))
        phase = int(elapsed * (native_left_speed(page) if whole_left else r.speed))
        if r.effect in ("Left", "Right"):
            if whole_left:
                # Match FlippyAndroid / L060ETX2 native L1-L3: scroll in from the
                # right edge and scroll completely off the left edge to blank.
                x = r.w - phase
            else:
                period = max(r.w, tile.width) + 10
                offset = phase % period
                x = -offset if r.effect == "Left" else r.w-tile.width+offset
                layer.paste(tile, (x + (period if r.effect == "Left" else -period), y))
        elif r.effect == "Up":
            start_y = r.h
            if whole_up:
                duration = native_up_seconds(page)
                progress = min(1.0, elapsed / duration) if duration > 0 else 1.0
                y = round(start_y - (start_y - y) * progress)
            else:
                y = max(y, start_y - phase)
        elif r.effect == "Down":
            start_y = -tile.height
            y = min(y, start_y + phase)
        layer.paste(tile, (x, y))
        if r.effect == "Blink" and phase % 16 >= 8:
            layer = Image.new("1", layer.size)
        elif r.effect == "Fade" and not fade_target:
            if whole_fade:
                phase = int(elapsed * 16 / FADE_SECONDS)
            if phase >= 16:
                display.paste(layer, (r.x, r.y))
                continue
            # Ordered reveal approximates variable intensity on a one-bit panel.
            layer = ImageChops.darker(layer, _fade_mask(max(0, phase), r.w, r.h))
        display.paste(layer, (r.x, r.y))
    return display
