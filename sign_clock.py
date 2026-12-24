"""Clock templates and serial output for the 144 by 16 L060ETX2."""

from datetime import datetime
from pathlib import Path

import serial

import l060etx2 as sign


PORT = "/dev/ttyUSB0"
BAUD = 38400
ADDRESS = 1
TEMPLATES = {
    "DD-MM HH:mm:ss": "%d-%m %H:%M:%S",
    "DD-MM HH:mm": "%d-%m %H:%M",
    "HH:mm:ss": "%H:%M:%S",
}
DEFAULT_TEMPLATE = "DD-MM HH:mm:ss"

FONT_PATH = Path(__file__).resolve().with_name("RC16x15.ttf")


def _clock_glyphs():
    """Rasterize once, using the sign encoder's 16 px size and baseline."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(str(FONT_PATH), 16)
    glyphs = {}
    for char in "0123456789- :/":
        width = round(font.getlength(char))
        # Give the narrower '1' a full digit cell to prevent clock jitter.
        cell = round(font.getlength("0")) if char.isdigit() else width
        tile = Image.new("1", (cell, sign.SIGN_HEIGHT))
        draw = ImageDraw.Draw(tile)
        draw.fontmode = "1"
        draw.text(((cell - width) // 2, 13), char, font=font, fill=1, anchor="ls")
        glyphs[char] = tile
    return glyphs


GLYPHS = _clock_glyphs()


def render(text):
    """Center the RC16x15 clock on the preview and the physical sign."""
    from PIL import Image

    width = sum(GLYPHS[ch].width for ch in text)
    if width > sign.SIGN_WIDTH:
        raise ValueError("Clock exceeds the display width")
    page = Image.new("1", (sign.SIGN_WIDTH, sign.SIGN_HEIGHT))
    left = (page.width - width) // 2
    for ch in text:
        glyph = GLYPHS[ch]
        page.paste(glyph, (left, 0))
        left += glyph.width
    return sign.Bitmap.from_image(page)


def transmit(port, baud, address, template, mode, stop, report):
    """Hold the port for one session. Run on a worker to keep Tk responsive."""
    if not 0 <= address <= 14:
        raise ValueError("Sign address must be between 0 and 14")
    if not port:
        raise ValueError("Choose a serial port")
    with serial.Serial(port, baudrate=baud, bytesize=8, parity="N", stopbits=1,
                       write_timeout=1, timeout=0, exclusive=True) as device:
        last = None
        while not stop.is_set():
            text = datetime.now().strftime(TEMPLATES[template])
            if mode == "clear":
                packet = sign.build_packet([sign.clear()], address)
                text = "Clear"
            else:
                packet = sign.image_packet(render(text), address)
            if text != last:
                if device.write(packet) != len(packet):
                    raise OSError("Incomplete serial write")
                device.flush()
                report(text, len(packet))
                last = text
            if mode != "live":
                return
            # Re-align to wall time after each write, including after suspend.
            stop.wait(1 - datetime.now().microsecond / 1_000_000)
