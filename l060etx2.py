"""L060ETX2 sign protocol: reference encoder and sender.

A byte-exact Python port of the L060ETX2 path in Flippy (com.edsstudio.datamanager):
HanoverHelper.encodeOneCommandVMNEW / escapedBinary / wrapByteArray and
ANSendSignService.sendToHanoverETX2. `test_writer.py` checks the documented address-1 static
border packet and the bridge transport behavior.

The core needs only the standard library. Pillow is used only by Bitmap.from_image / from_file /
from_text, and pyserial only by send_serial.

Packet layers (outermost first):

    frame    02 'E' '0' <escaped payload> 03 <checksum as 2 ASCII hex chars>
    payload  <address mask hi> <address mask lo> 09 <program>      (then 02/03/1B are escaped)
    program  E4 D0 <repeat> <commands...> <07 if repeat == 1 else 08>

Quick use:

    import l060etx2 as sign
    img = sign.Bitmap.from_file("page.png")
    packet = sign.build_packet([sign.static(img), sign.wait(5)], address=1)
    sign.send_udp(packet, "192.168.31.80", 13861)
"""

from __future__ import annotations

import argparse
from pathlib import Path
import socket
import sys
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Sequence

SIGN_WIDTH = 144
SIGN_HEIGHT = 16

STX, ETX, ESC = 0x02, 0x03, 0x1B
OPCODE_ESCAPED_BINARY = ord("E")
PAYLOAD_TYPE_VM_PROGRAM = 0x09

PROGRAM_START = bytes([0xE4, 0xD0])  # E4 = initialise/clear, D0 = program header (followed by repeat byte)
END_ONCE = 0x07  # terminator when repeat == 1
END_REPEAT = 0x08  # terminator for any other repeat value (0 = loop forever)
PROGRAM_BUFFER = 16384
MAX_ESCAPED_COMMAND_BYTES = 16367  # commands stop being added past this many escaped bytes

OP_CLEAR = 0x1C
OP_WAIT = 0x02  # followed by seconds * 8
OP_LITERAL_COLUMNS = 0x05  # followed by uint16 BE column count, then 2 bytes per column
OP_BLANK_COLUMNS = 0xCD  # followed by uint16 BE column count

# Scroll-left: opening byte before the image, and the byte that scrolls the image off the sign.
LEFT_OPEN = {"L1": 0xD7, "L2": 0x0F, "L3": 0xEB}
LEFT_SCROLL_OUT = {"L1": 0xE1, "L2": 0x19, "L3": 0xF5}
# Page effects (one 144-column page): 4-byte effect header and the frame count the app assumes.
PAGE_HEADER = {
    "U1": bytes([0xDB, 0, 0, 0]),
    "U2": bytes([0x13, 0, 0, 0]),
    "U3": bytes([0xEF, 0, 0, 0]),
    "F": bytes([0xDE, 0, 0, 0]),
    "S": bytes([0x16, 0, 0, 0]),
}
PAGE_FRAMES = {"U1": 128, "U2": 64, "U3": 32, "F": 48, "S": 16}
LEFT_SPEED_FACTOR = {"L1": 0.5, "L2": 1.0, "L3": 2.375}

FRAMES_PER_SECOND = 56  # Matches FlippyAndroid L060ETX2 timing. Wait commands encode seconds.

LEFT_KINDS = ("L1", "L2", "L3")
PAGE_KINDS = tuple(PAGE_HEADER)
ALL_KINDS = LEFT_KINDS + PAGE_KINDS + ("C", "W")


# --------------------------------------------------------------------------------------------
# Images
# --------------------------------------------------------------------------------------------


class Bitmap:
    """A 1-bit image. pixels[y][x] is True when the dot is lit."""

    def __init__(self, width: int, height: int = SIGN_HEIGHT, pixels: Optional[List[List[bool]]] = None):
        self.width = width
        self.height = height
        self.pixels = pixels if pixels is not None else [[False] * width for _ in range(height)]

    def lit(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height and self.pixels[y][x]

    def set(self, x: int, y: int, on: bool = True) -> None:
        self.pixels[y][x] = on

    @classmethod
    def from_rows(cls, rows: Sequence) -> "Bitmap":
        """From rows of '0'/'1' (or '.'/'#') strings, or rows of 0/1 / bools."""
        pixels = [[c in ("1", "#", 1, True) for c in row] for row in rows]
        return cls(len(pixels[0]) if pixels else 0, len(pixels), pixels)

    @classmethod
    def from_image(cls, image, threshold: int = 0) -> "Bitmap":
        """From a Pillow image. A dot is lit when its brightest RGB channel is above `threshold`.

        Like the app, any non-black pixel counts as lit by default. Transparent pixels count as black.
        """
        rgba = image.convert("RGBA")
        w, h = rgba.size
        data = rgba.load()
        pixels = []
        for y in range(h):
            row = []
            for x in range(w):
                r, g, b, a = data[x, y]
                row.append(a > 0 and max(r, g, b) > threshold)
            pixels.append(row)
        return cls(w, h, pixels)

    @classmethod
    def from_file(cls, path: str, threshold: int = 0) -> "Bitmap":
        from PIL import Image

        with Image.open(path) as im:
            return cls.from_image(im, threshold)

    @classmethod
    def from_text(cls, text: str, font_path: str, size: int = 16, baseline: int = 13,
                  width: Optional[int] = None, center: bool = True) -> "Bitmap":
        """Render text with a TTF (e.g. assets/fonts/RC16x15.ttf) as crisp 1-bit dots.

        Defaults match the app's default text style: RC16x15 at 16 px, baseline y=13, centred in
        144 columns, or as wide as the text when it is longer (for scrolling).
        """
        from PIL import Image, ImageDraw, ImageFont

        font = ImageFont.truetype(font_path, size)
        text_width = int(round(font.getlength(text)))
        w = width if width is not None else max(text_width, SIGN_WIDTH)
        im = Image.new("1", (max(w, 1), SIGN_HEIGHT), 0)
        draw = ImageDraw.Draw(im)
        draw.fontmode = "1"
        x = (w - text_width) // 2 if center and text_width < w else 0
        draw.text((x, baseline), text, font=font, fill=1, anchor="ls")
        return cls.from_image(im)

    def to_ascii(self) -> str:
        return "\n".join("".join("#" if p else "." for p in row) for row in self.pixels)


def _column_bytes(bmp: Bitmap, x: int, band: int = 0) -> bytes:
    """Two bytes for one 16-dot column of a band. Bit k of byte n is row band*16 + n*8 + k (LSB = top)."""
    out = bytearray()
    for half in (band * 2, band * 2 + 1):
        value = 0
        for bit in range(8):
            if bmp.lit(x, half * 8 + bit):
                value |= 1 << bit
        out.append(value)
    return bytes(out)


# --------------------------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------------------------


@dataclass
class Command:
    """One sign action. kind is one of L1 L2 L3 (scroll left: slow/regular/fast), U1 U2 U3
    (scroll up: slow/regular/fast), S (show static), F (fade in), C (clear), W (wait seconds)."""

    kind: str
    image: Optional[Bitmap] = None
    seconds: int = 0

    def __post_init__(self):
        if self.kind not in ALL_KINDS:
            raise ValueError(f"unknown command kind {self.kind!r}")


def clear() -> Command:
    return Command("C")


def wait(seconds: int) -> Command:
    """Pause. The protocol only supports 1..31 whole seconds; other values are silently dropped
    (exactly like the app)."""
    return Command("W", seconds=seconds)


def static(image: Bitmap) -> Command:
    return Command("S", image)


def fade(image: Bitmap) -> Command:
    return Command("F", image)


def scroll_up(image: Bitmap, speed: int = 2) -> Command:
    """speed: 1 slow, 2 regular, 3 fast."""
    return Command(f"U{speed}", image)


def scroll_left(image: Bitmap, speed: int = 2) -> Command:
    """speed: 1 slow, 2 regular, 3 fast. Images of any width scroll through. If the image is wider
    than 144 and its last 144 columns are blank, those are replaced by a 'scroll out' instruction."""
    return Command(f"L{speed}", image)


@dataclass
class VmChunk:
    """Encoded bytes for (part of) one command, plus the app's frame estimate."""

    data: bytes
    frames: int = 0
    is_left_scroll: bool = False
    escaped_size: int = field(init=False)

    def __post_init__(self):
        self.escaped_size = len(self.data) + sum(1 for b in self.data if b in (STX, ETX, ESC))


def _encode_columns(columns: bytes, kind: str, scroll_out: bool) -> bytes:
    """Image data as literal (05) and blank-run (CD) blocks. Port of processHanoverVmImage."""
    out = bytearray()
    if not columns:
        return bytes(out)
    if kind in LEFT_OPEN:
        out.append(LEFT_OPEN[kind])
    literal = bytearray()
    blank_run = 0
    n = len(columns)

    def flush_literal():
        out.append(OP_LITERAL_COLUMNS)
        out.extend((len(literal) >> 1).to_bytes(2, "big"))
        out.extend(literal)

    for i in range(0, n + 2, 2):
        if i < n and columns[i] == 0 and columns[i + 1] == 0:
            blank_run += 1
            continue
        # A blank run becomes a CD block only if it is >= 4 columns AND either we are at the very
        # start or the pending literal block holds more than 4 columns. Otherwise it stays literal.
        if blank_run < 4 or (len(literal) <= 8 and len(out) > 1):
            literal += b"\x00\x00" * blank_run
        else:
            if literal:
                flush_literal()
                literal.clear()
            out.append(OP_BLANK_COLUMNS)
            out += (blank_run & 0xFFFF).to_bytes(2, "big")
        blank_run = 0
        if i < n:
            literal += columns[i:i + 2]
        else:
            if literal:
                flush_literal()
            if scroll_out:
                out.append(LEFT_SCROLL_OUT[kind])
    return bytes(out)


def _rightmost_144_blank(bmp: Bitmap) -> bool:
    return all(not bmp.lit(x, y) for x in range(bmp.width - 144, bmp.width) for y in range(bmp.height))


def _page_margin(bmp: Bitmap, band: int) -> int:
    """Blank columns trimmed from BOTH sides of the 144-column page (0..72). Port of checkImage."""
    for m in range(72):
        for y in range(band * 16, band * 16 + 16):
            if bmp.lit(m, y) or bmp.lit(143 - m, y):
                return m
    return 72


def encode_command(cmd: Command) -> List[VmChunk]:
    """Encode one command. Port of HanoverHelper.encodeOneCommandVMNEW."""
    if cmd.kind == "C":
        return [VmChunk(bytes([OP_CLEAR]))]
    if cmd.kind == "W":
        if 0 < cmd.seconds <= 31:
            return [VmChunk(bytes([OP_WAIT, cmd.seconds * 8]), cmd.seconds * FRAMES_PER_SECOND)]
        return []
    bmp = cmd.image
    if bmp is None:
        raise ValueError(f"{cmd.kind} needs an image")
    if cmd.kind in LEFT_KINDS:
        return _encode_scroll_left(cmd.kind, bmp)
    return [_encode_page(cmd.kind, bmp)]


def _encode_scroll_left(kind: str, bmp: Bitmap) -> List[VmChunk]:
    width = bmp.width
    scroll_out = False
    if width > 144 and _rightmost_144_blank(bmp):
        width -= 144
        scroll_out = True
    # Split into equal-ish chunks of at most 512 columns (Java integer division semantics).
    last = width - 1
    chunk = _java_div(last, _java_div(last, 512) + 1) + 1
    chunks: List[VmChunk] = []
    start = 0
    while start < width:
        end = min(start + chunk, width)
        is_last = end == width
        columns = b"".join(_column_bytes(bmp, x) for x in range(start, end))
        frames = (end - start) + (144 if is_last and scroll_out else 0)
        if kind == "L1":
            frames <<= 1
        elif kind == "L3":
            frames = int(frames / 2.375)
        chunks.append(VmChunk(_encode_columns(columns, kind, is_last and scroll_out), frames, True))
        start = end
    return chunks


def _encode_page(kind: str, bmp: Bitmap) -> VmChunk:
    out = bytearray()
    frames = 0
    for band in range((bmp.height + 15) >> 4):
        margin = _page_margin(bmp, band)
        visible = 144 - 2 * margin
        if visible < 1:
            out.append(OP_CLEAR)
            continue
        frames += PAGE_FRAMES[kind]
        columns = b"".join(_column_bytes(bmp, x, band) for x in range(margin, 144 - margin))
        out += PAGE_HEADER[kind]
        out.append((visible + 2) & 0xFF)
        out.append(0x19)
        out += _encode_columns(columns, kind, False)
        out += bytes([0x17, 0x02, 0x02 if kind == "S" else 0x00])
    return VmChunk(bytes(out), frames, False)


def _java_div(a: int, b: int) -> int:
    """Integer division truncating toward zero, like Java."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


# --------------------------------------------------------------------------------------------
# Program, framing, packet
# --------------------------------------------------------------------------------------------


def build_program(commands: Iterable[Command], repeat: int = 1) -> bytes:
    """VM program: E4 D0 <repeat> <commands> <07|08>.

    repeat: 1 = play once and stay on the last page, 0 = loop forever, n = play n times.
    Commands past ~16 KB are dropped, like the app does.
    """
    out = bytearray(PROGRAM_START)
    out.append(repeat & 0xFF)
    used = 0
    for cmd in commands:
        for chunk in encode_command(cmd):
            if used + chunk.escaped_size > MAX_ESCAPED_COMMAND_BYTES:
                out.append(END_ONCE if repeat == 1 else END_REPEAT)
                return bytes(out)
            out += chunk.data
            used += chunk.escaped_size
    out.append(END_ONCE if repeat == 1 else END_REPEAT)
    return bytes(out)


def escape(data: bytes) -> bytes:
    """02 -> 1B 82, 03 -> 1B 83, 1B -> 1B 9B."""
    out = bytearray()
    for b in data:
        if b in (STX, ETX, ESC):
            out += bytes([ESC, b | 0x80])
        else:
            out.append(b)
    return bytes(out)


def unescape(data: bytes) -> bytes:
    out = bytearray()
    it = iter(data)
    for b in it:
        if b == ESC:
            try:
                out.append(next(it) & 0x7F)
            except StopIteration:
                raise ValueError("Truncated escape sequence") from None
        else:
            out.append(b)
    return bytes(out)


def address_mask(address: int) -> bytes:
    """The sign address as a 16-bit mask: 1 << (address + 1), big-endian."""
    return ((1 << (address + 1)) & 0xFFFF).to_bytes(2, "big")


def checksum(data: bytes) -> bytes:
    """(sum of bytes & 0xFF) ^ 0xFF, as two uppercase ASCII hex characters."""
    return f"{(sum(data) & 0xFF) ^ 0xFF:02X}".encode("ascii")


def wrap_frame(escaped_payload: bytes) -> bytes:
    """02 'E' '0' <payload> 03 <checksum>. The checksum covers everything before the 03."""
    body = bytes([STX, OPCODE_ESCAPED_BINARY, ord("0")]) + escaped_payload
    return body + bytes([ETX]) + checksum(body)


def frame_program(program: bytes, address: int) -> bytes:
    """Wrap a ready-made VM program (starting E4 D0 ...) into a complete packet."""
    payload = address_mask(address) + bytes([PAYLOAD_TYPE_VM_PROGRAM]) + program
    return wrap_frame(escape(payload))


def build_packet(commands: Iterable[Command], address: int, repeat: int = 1) -> bytes:
    """Commands -> complete L060ETX2 packet, ready to write to the serial line / UDP bridge."""
    return frame_program(build_program(commands, repeat), address)


def image_packet(image: Bitmap, address: int, effect: str = "S", hold_seconds: int = 0) -> bytes:
    """Convenience: one image with one effect (S, F, U1-3, L1-3), optional hold, played once."""
    cmds = [Command(effect, image)]
    if hold_seconds:
        cmds.append(wait(hold_seconds))
    return build_packet(cmds, address)


def estimate_seconds(commands: Iterable[Command], baudrate: int = 4800, address: int = 0) -> float:
    """The app's estimate of transmit time + animation time."""
    cmds = list(commands)
    frames = sum(c.frames for cmd in cmds for c in encode_command(cmd))
    packet = build_packet(cmds, address)
    return len(packet) / (baudrate // 10) + frames / FRAMES_PER_SECOND


# --------------------------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------------------------


def send_udp(packet: bytes, host: str, port: int) -> None:
    """Send one packet as one UDP datagram (what the app does for network bridges)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(packet, (host, port))


def send_serial(packet: bytes, port: str, baudrate: int = 4800) -> None:
    """Write one packet to a USB-serial adapter (8N1). Requires pyserial."""
    import serial

    with serial.Serial(port, baudrate=baudrate, bytesize=8, parity="N", stopbits=1, timeout=2) as s:
        s.write(packet)
        s.flush()


# --------------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------------


def test_pattern(name: str) -> Bitmap:
    bmp = Bitmap(SIGN_WIDTH, SIGN_HEIGHT)
    for y in range(SIGN_HEIGHT):
        for x in range(SIGN_WIDTH):
            if name == "border":
                on = x in (0, SIGN_WIDTH - 1) or y in (0, SIGN_HEIGHT - 1)
            elif name == "checker":
                on = (x + y) % 2 == 0
            elif name == "full":
                on = True
            elif name == "stripes":
                on = (x // 8) % 2 == 0
            else:
                raise ValueError(f"unknown pattern {name!r}")
            bmp.set(x, y, on)
    return bmp


def _main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Build and send L060ETX2 packets.")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--image", help="image file (PNG/BMP...), 144x16 for pages, any width for L1-L3")
    src.add_argument("--text", help="text rendered with --font")
    src.add_argument("--pattern", choices=["border", "checker", "full", "stripes"], help="built-in test image")
    src.add_argument("--clear", action="store_true", help="just clear the sign")
    src.add_argument("--program-hex", help="raw VM program bytes (E4 D0 ...), will be framed")
    src.add_argument("--frame-hex", help="complete packet bytes, sent as-is")
    p.add_argument("--effect", default="S", choices=LEFT_KINDS + PAGE_KINDS)
    p.add_argument("--hold", type=int, default=0, help="seconds to wait after the effect (1-31)")
    p.add_argument("--repeat", type=int, default=1, help="1 once (default), 0 forever, n times")
    p.add_argument("--address", type=int, default=1, help="sign address (default 1)")
    p.add_argument("--font", default=str(Path(__file__).resolve().with_name("RC16x15.ttf")))
    p.add_argument("--threshold", type=int, default=0, help="image: brightness above which a dot is lit")
    p.add_argument("--udp", help="host:port of a UDP bridge, e.g. 192.168.31.80:13861")
    p.add_argument("--serial", help="serial port, e.g. COM3 or /dev/tty.usbserial-1410")
    p.add_argument("--baud", type=int, default=4800)
    p.add_argument("--dump", action="store_true", help="print the packet as hex (default when not sending)")
    args = p.parse_args(argv)

    if args.frame_hex:
        packet = bytes.fromhex(args.frame_hex)
    elif args.program_hex:
        packet = frame_program(bytes.fromhex(args.program_hex), args.address)
    else:
        if args.clear:
            cmds = [clear()]
        else:
            if args.image:
                bmp = Bitmap.from_file(args.image, args.threshold)
            elif args.text is not None:
                bmp = Bitmap.from_text(args.text, args.font)
            else:
                bmp = test_pattern(args.pattern)
            cmds = [Command(args.effect, bmp)]
            if args.hold:
                cmds.append(wait(args.hold))
        packet = build_packet(cmds, args.address, args.repeat)

    if args.dump or not (args.udp or args.serial):
        print(packet.hex(" ").upper())
    if args.udp:
        host, port = args.udp.rsplit(":", 1)
        send_udp(packet, host, int(port))
        print(f"sent {len(packet)} bytes to udp://{host}:{port}", file=sys.stderr)
    if args.serial:
        send_serial(packet, args.serial, args.baud)
        print(f"sent {len(packet)} bytes to {args.serial} @ {args.baud}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(_main())
