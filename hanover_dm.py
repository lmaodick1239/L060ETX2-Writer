"""Decode FlippyAndroid Data Manager (DM) Hanover UDP frames for Live7.

Byte-exact Python counterpart of the Hanover DM path in FlippyAndroid
(`HanoverHelper.java` and `DMSendSignService.java`):

- Outer frame: ``02 <opcode> <addr_hex> <payload...> 03 <checksum_hi> <checksum_lo>``
  where checksum is ``((sum(frame[:-3]) & 0xFF) ^ 0xFF)`` as two uppercase ASCII hex digits.
- ``HEX_GRAPHICS`` (opcode ``'1'``): ASCII hex ``<len_low_byte><column_major_lsb_top_bytes>``
- ``ESCAPED_BINARY`` (opcode ``'E'``): ``0x1B``-escaped ``<mask_hi><mask_lo><data_type><body...>``
  - ``data_type == 1``: full column-major LSB-at-top bitmap
  - ``data_type == 7``: dot-delta pairs ``(x, (y << 1) | state)``
- ``CLEAR_DISPLAY`` (opcode ``'C'``): blank display
- ``TEST_DISPLAY`` (opcode ``'3'``): all-dots-lit test display
"""
from __future__ import annotations

from dataclasses import dataclass
import socket
from threading import Event, Lock, Thread
from typing import Optional

from PIL import Image

import live7

STX = 0x02
ETX = 0x03
ESC = 0x1B

ESC_STX = 0x82
ESC_ETX = 0x83
ESC_ESC = 0x9B

_ESCAPE_MAP = {STX: ESC_STX, ETX: ESC_ETX, ESC: ESC_ESC}
_UNESCAPE_MAP = {ESC_STX: STX, ESC_ETX: ETX, ESC_ESC: ESC}

OP_LH_PLAIN_TEXT = ord("0")
OP_HEX_GRAPHICS = ord("1")
OP_TEST_DISPLAY = ord("3")
OP_RH_PLAIN_TEXT = ord("4")
OP_ROUTE_NUMBER = ord("6")
OP_EXT_REQUEST = ord("9")
OP_CLEAR_DISPLAY = ord("C")
OP_ESCAPED_BINARY = ord("E")

EB_TYPE_TEXT = 0
EB_TYPE_GRAPHICS = 1
EB_TYPE_DOT_DELTA = 7
EB_TYPE_VM_PROGRAM = 9

DEFAULT_PORT = 1386
LIVE7_SIZE = (128, 32)
LIVE7_HANOVER_BYTES = LIVE7_SIZE[0] * ((LIVE7_SIZE[1] + 7) // 8)  # 512 bytes
FIT_MODES = ("Center", "Scale")

COLOR_RGB = {
    "Red": (255, 0, 0),
    "Green": (0, 255, 0),
    "Yellow": (255, 255, 0),
    "Blue": (0, 0, 255),
    "Magenta": (255, 0, 255),
    "Cyan": (0, 255, 255),
    "White": (255, 255, 255),
}


@dataclass
class Settings:
    bind: str = "0.0.0.0"
    port: int = DEFAULT_PORT
    address: Optional[int] = None  # None = any sign address, else 0..14
    width: int = 128
    height: int = 32
    only_128x32: bool = True
    listen: bool = True
    color: str = "Yellow"
    fit: str = "Center"


@dataclass(frozen=True)
class DecodedPacket:
    kind: str  # "full_bitmap" | "dot_delta" | "clear" | "test"
    address: Optional[int]  # -1 = broadcast, 0..14 = specific address, None = masked
    address_mask: Optional[int]  # 16-bit multicast mask for ESCAPED_BINARY
    raw: bytes = b""
    deltas: tuple[tuple[int, int, bool], ...] = ()

    def matches_address(self, target: Optional[int]) -> bool:
        if target is None:
            return True
        if self.address_mask is not None:
            return bool(self.address_mask & (1 << (target + 1))) or self.address_mask == 0xFFFF or bool(self.address_mask & 1)
        return self.address == -1 or self.address == target


def checksum(frame_before_etx: bytes) -> bytes:
    """Compute FlippyAndroid HanoverHelper.calculateHanoverCheckSum2."""
    value = (sum(frame_before_etx) & 0xFF) ^ 0xFF
    return f"{value:02X}".encode("ascii")


def escape(data: bytes) -> bytes:
    """Escape STX/ETX/ESC for Hanover ESCAPED_BINARY payloads."""
    out = bytearray()
    for byte in data:
        mapped = _ESCAPE_MAP.get(byte)
        if mapped is not None:
            out.append(ESC)
            out.append(mapped)
        else:
            out.append(byte)
    return bytes(out)


def unescape(data: bytes) -> bytes:
    """Unescape a Hanover ESCAPED_BINARY payload."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        byte = data[i]
        if byte == ESC:
            i += 1
            if i >= n:
                raise ValueError("Truncated escape sequence in Hanover frame")
            mapped = _UNESCAPE_MAP.get(data[i])
            if mapped is None:
                raise ValueError(f"Invalid escape byte 0x{data[i]:02X} in Hanover frame")
            out.append(mapped)
        else:
            out.append(byte)
        i += 1
    return bytes(out)


def wrap_frame(address: int, payload: bytes, opcode: int) -> bytes:
    """Wrap a payload in FlippyAndroid HanoverHelper.wrapByteArray framing."""
    if not -1 <= address <= 14:
        raise ValueError("Hanover sign address must be -1 (broadcast) or 0..14")
    addr_char = f"{address + 1:X}".encode("ascii")
    head = bytes([STX, opcode]) + addr_char + payload
    return head + bytes([ETX]) + checksum(head)


def encode_escaped_binary(address: int, body: bytes, data_type: int) -> bytes:
    """Build a FlippyAndroid HanoverHelper.escapedBinary + wrapByteArray frame."""
    if not -1 <= address <= 14:
        raise ValueError("Hanover sign address must be -1 (broadcast) or 0..14")
    mask = 0xFFFF if address == -1 else (1 << (address + 1))
    inner = bytes([(mask >> 8) & 0xFF, mask & 0xFF, data_type & 0xFF]) + body
    return wrap_frame(-1, escape(inner), OP_ESCAPED_BINARY)


def pack_bitmap(image: Image.Image) -> bytes:
    """Pack a 1-bit image into Hanover column-major LSB-at-top bytes."""
    mono = image.convert("1")
    w, h = mono.size
    px = mono.load()
    py = (h + 7) // 8
    out = bytearray(w * py)
    for x in range(w):
        for j in range(py):
            value = 0
            for k in range(7, -1, -1):
                value <<= 1
                y = j * 8 + k
                if y < h and px[x, y]:
                    value |= 1
            out[x * py + j] = value
    return bytes(out)


def unpack_bitmap(raw: bytes, width: int, height: int) -> Image.Image:
    """Unpack Hanover column-major LSB-at-top bytes into a 1-bit Pillow image."""
    if width <= 0 or height <= 0:
        raise ValueError("Sign dimensions must be positive")
    py = (height + 7) // 8
    expected = width * py
    if len(raw) != expected:
        raise ValueError(f"Expected {expected} bitmap bytes for {width}x{height}, got {len(raw)}")
    image = Image.new("1", (width, height))
    px = image.load()
    for x in range(width):
        base = x * py
        for j in range(py):
            byte = raw[base + j]
            if not byte:
                continue
            for k in range(8):
                y = j * 8 + k
                if y < height and ((byte >> k) & 1):
                    px[x, y] = 255
    return image


def encode_hex_graphics(address: int, image: Image.Image) -> bytes:
    """Encode a 1-bit image as a FlippyAndroid HEX_GRAPHICS ('1') frame."""
    raw = pack_bitmap(image)
    payload = f"{len(raw) & 0xFF:02X}".encode("ascii") + raw.hex().upper().encode("ascii")
    return wrap_frame(address, payload, OP_HEX_GRAPHICS)


def encode_dot_delta(address: int, deltas: list[tuple[int, int, bool]]) -> bytes:
    """Encode dot-delta tuples (x, y, on) as a FlippyAndroid ESCAPED_BINARY type-7 frame."""
    body = bytearray()
    for x, y, on in deltas:
        body.append(x & 0xFF)
        body.append(((y & 0x7F) << 1) | (1 if on else 0))
    return encode_escaped_binary(address, bytes(body), EB_TYPE_DOT_DELTA)


def decode_frame(data: bytes) -> DecodedPacket:
    """Decode one FlippyAndroid DM Hanover frame."""
    if len(data) < 6 or data[0] != STX or data[-3] != ETX:
        raise ValueError("Invalid Hanover frame delimiters or length")
    try:
        given_cs = data[-2:].decode("ascii").upper()
        int(given_cs, 16)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Invalid Hanover checksum encoding") from exc
    expected_cs = checksum(data[:-3]).decode("ascii")
    if given_cs != expected_cs:
        raise ValueError(f"Hanover checksum mismatch: got {given_cs}, expected {expected_cs}")

    opcode = data[1]
    try:
        addr_nibble = int(chr(data[2]), 16)
    except ValueError as exc:
        raise ValueError("Invalid Hanover address byte") from exc
    address = addr_nibble - 1  # '0' -> -1 (broadcast), '1'..'F' -> 0..14
    payload = data[3:-3]

    if opcode == OP_HEX_GRAPHICS:
        if len(payload) < 2 or len(payload) % 2 != 0:
            raise ValueError("Invalid HEX_GRAPHICS payload length")
        try:
            hex_text = payload.decode("ascii")
            expected_len_low = int(hex_text[:2], 16)
            raw = bytes.fromhex(hex_text[2:])
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("Invalid HEX_GRAPHICS hex payload") from exc
        if (len(raw) & 0xFF) != expected_len_low:
            raise ValueError("HEX_GRAPHICS length byte mismatch")
        return DecodedPacket(kind="full_bitmap", address=address, address_mask=None, raw=raw)

    if opcode == OP_ESCAPED_BINARY:
        raw_inner = unescape(payload)
        if len(raw_inner) < 3:
            raise ValueError("Truncated ESCAPED_BINARY payload")
        mask = (raw_inner[0] << 8) | raw_inner[1]
        data_type = raw_inner[2]
        body = raw_inner[3:]
        if data_type == EB_TYPE_GRAPHICS:
            if body.startswith(b"*11ZIP,"):
                raise ValueError("HD GZIP Hanover frames are not supported")
            return DecodedPacket(kind="full_bitmap", address=None, address_mask=mask, raw=body)
        if data_type == EB_TYPE_DOT_DELTA:
            if len(body) % 2 != 0:
                raise ValueError("Odd byte count in Hanover dot-delta payload")
            deltas = tuple((body[i], body[i + 1] >> 1, bool(body[i + 1] & 1))
                           for i in range(0, len(body), 2))
            return DecodedPacket(kind="dot_delta", address=None, address_mask=mask, deltas=deltas)
        raise ValueError(f"Unsupported ESCAPED_BINARY data type {data_type}")

    if opcode == OP_CLEAR_DISPLAY:
        return DecodedPacket(kind="clear", address=address, address_mask=None)

    if opcode == OP_TEST_DISPLAY:
        return DecodedPacket(kind="test", address=address, address_mask=None)

    raise ValueError(f"Unsupported Hanover opcode 0x{opcode:02X}")


def to_live7_image(mono: Image.Image, color: str = "Yellow", fit: str = "Center") -> Image.Image:
    """Map a 1-bit Hanover bitmap onto a 128 x 32 RGB Live7 frame."""
    rgb_on = COLOR_RGB.get(color)
    if rgb_on is None:
        raise ValueError(f"Unsupported Live7 colour: {color}")
    if fit not in FIT_MODES:
        raise ValueError(f"Unsupported fit mode: {fit}")

    src = mono.convert("1")
    target_w, target_h = LIVE7_SIZE
    src_w, src_h = src.size

    if fit == "Scale" and (src_w, src_h) != LIVE7_SIZE:
        scale = min(target_w / src_w, target_h / src_h)
        new_w = max(1, min(target_w, round(src_w * scale)))
        new_h = max(1, min(target_h, round(src_h * scale)))
        src = src.resize((new_w, new_h), Image.Resampling.NEAREST)
        src_w, src_h = src.size

    canvas_1bit = Image.new("1", LIVE7_SIZE)
    ox = (target_w - src_w) // 2
    oy = (target_h - src_h) // 2
    canvas_1bit.paste(src, (ox, oy))

    out = Image.new("RGB", LIVE7_SIZE, (0, 0, 0))
    out.paste(Image.new("RGB", LIVE7_SIZE, rgb_on), (0, 0), mask=canvas_1bit)
    return out


class HanoverReceiver:
    """Stateful Hanover DM framebuffer supporting full bitmaps, dot-deltas, clear and test."""

    def __init__(self, width: int = 128, height: int = 32, address: Optional[int] = None,
                 only_128x32: bool = True):
        if width <= 0 or height <= 0:
            raise ValueError("Sign dimensions must be positive")
        self.only_128x32 = bool(only_128x32)
        self.width = LIVE7_SIZE[0] if self.only_128x32 else width
        self.height = LIVE7_SIZE[1] if self.only_128x32 else height
        self.address = address
        self.buffer = Image.new("1", (self.width, self.height))
        self.last_kind = ""
        self._non_128x32_masks: set[int] = set()
        self._accepted_128x32_masks: set[int] = set()

    def clear(self) -> Image.Image:
        self.buffer = Image.new("1", (self.width, self.height))
        self.last_kind = "clear"
        return self.buffer.copy()

    @staticmethod
    def _packet_mask(packet: DecodedPacket) -> Optional[int]:
        if packet.address_mask is not None:
            return packet.address_mask
        if packet.address is not None and packet.address >= 0:
            return 1 << (packet.address + 1)
        return None

    def apply(self, data: bytes) -> Optional[Image.Image]:
        """Decode and apply one datagram.

        Returns a copy of the updated 1-bit framebuffer, or ``None`` if the packet
        is valid but filtered out (different sign address or non-128x32 payload when
        ``only_128x32`` is enabled). Raises ``ValueError`` on invalid or unsupported
        packets.
        """
        packet = decode_frame(data)
        if not packet.matches_address(self.address):
            return None

        mask = self._packet_mask(packet)

        if packet.kind == "clear":
            return self.clear()

        if packet.kind == "test":
            self.buffer = Image.new("1", (self.width, self.height), 255)
            self.last_kind = "test"
            return self.buffer.copy()

        if packet.kind == "full_bitmap":
            if self.only_128x32:
                if len(packet.raw) != LIVE7_HANOVER_BYTES:
                    if mask is not None:
                        self._non_128x32_masks.add(mask)
                        self._accepted_128x32_masks.discard(mask)
                    return None
                if mask is not None:
                    self._accepted_128x32_masks.add(mask)
                    self._non_128x32_masks.discard(mask)
                self.buffer = unpack_bitmap(packet.raw, LIVE7_SIZE[0], LIVE7_SIZE[1])
                self.last_kind = "full_bitmap"
                return self.buffer.copy()
            py = (self.height + 7) // 8
            if not packet.raw or len(packet.raw) % py != 0:
                raise ValueError(f"Bitmap payload length {len(packet.raw)} is incompatible with height {self.height}")
            width = len(packet.raw) // py
            self.buffer = unpack_bitmap(packet.raw, width, self.height)
            self.last_kind = "full_bitmap"
            return self.buffer.copy()

        if packet.kind == "dot_delta":
            if self.only_128x32:
                if mask is not None and mask in self._non_128x32_masks:
                    return None
                if any(x >= LIVE7_SIZE[0] or y >= LIVE7_SIZE[1] for x, y, _ in packet.deltas):
                    return None
            px = self.buffer.load()
            bw, bh = self.buffer.size
            for x, y, on in packet.deltas:
                if 0 <= x < bw and 0 <= y < bh:
                    px[x, y] = 255 if on else 0
            self.last_kind = "dot_delta"
            return self.buffer.copy()

        raise ValueError(f"Unknown decoded packet kind {packet.kind!r}")


class HanoverUdpListener(Thread):
    """Background UDP listener that decodes Hanover DM datagrams into Live7 frames."""

    def __init__(self, settings: Settings):
        super().__init__(daemon=True)
        if settings.color not in live7.COLORS:
            raise ValueError(f"Unsupported colour: {settings.color}")
        if settings.fit not in FIT_MODES:
            raise ValueError(f"Unsupported fit mode: {settings.fit}")
        self.cfg = settings
        self.receiver = HanoverReceiver(
            settings.width,
            settings.height,
            settings.address,
            only_128x32=settings.only_128x32,
        )
        self.stop = Event()
        self._lock = Lock()
        self.rx: Optional[socket.socket] = None
        self.bound_port: int = settings.port
        self.error: str = ""
        self.packets: int = 0
        self.ignored: int = 0
        self.invalid: int = 0
        self.last_peer: str = ""
        self.last_kind: str = ""
        self.last_size: tuple[int, int] = (settings.width, settings.height)
        self.latest_image: Image.Image = Image.new("RGB", LIVE7_SIZE, (0, 0, 0))

    def bind_socket(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((self.cfg.bind, self.cfg.port))
        sock.setblocking(False)
        self.rx = sock
        self.bound_port = sock.getsockname()[1]

    def close_socket(self) -> None:
        if self.rx is not None:
            try:
                self.rx.close()
            except OSError:
                pass
            self.rx = None

    def poll(self) -> bool:
        """Drain up to 32 pending UDP datagrams. Returns True if a frame was updated."""
        if self.rx is None:
            return False
        updated = False
        for _ in range(32):
            try:
                data, peer = self.rx.recvfrom(65535)
            except BlockingIOError:
                break
            except OSError as exc:
                self.error = str(exc) or type(exc).__name__
                break
            try:
                mono = self.receiver.apply(data)
            except ValueError:
                with self._lock:
                    self.invalid += 1
                continue
            if mono is None:
                with self._lock:
                    self.ignored += 1
                continue
            frame = to_live7_image(mono, self.cfg.color, self.cfg.fit)
            with self._lock:
                self.latest_image = frame
                self.packets += 1
                self.last_peer = peer[0]
                self.last_kind = self.receiver.last_kind
                self.last_size = mono.size
            updated = True
        return updated

    def clear_display(self) -> None:
        with self._lock:
            self.receiver.clear()
            self.latest_image = Image.new("RGB", LIVE7_SIZE, (0, 0, 0))
            self.last_kind = "clear"

    def snapshot(self) -> tuple[Image.Image, int, int, int, str, str, tuple[int, int], str]:
        with self._lock:
            return (
                self.latest_image,
                self.packets,
                self.ignored,
                self.invalid,
                self.last_peer,
                self.last_kind,
                self.last_size,
                self.error,
            )

    def run(self) -> None:
        try:
            self.bind_socket()
            while not self.stop.is_set():
                self.poll()
                if self.error:
                    break
                self.stop.wait(0.005)
        except OSError as exc:
            with self._lock:
                self.error = str(exc) or type(exc).__name__
        finally:
            self.close_socket()
