"""Encode and decode FlippyAndroid LuxLiteHelper.wrapLedBin2 datagrams."""
from dataclasses import dataclass
from functools import reduce
from operator import xor
import l060etx2 as sign
from PIL import Image, ImageChops

MAX_PACKET_BYTES = 16384
MAX_STREAM_BYTES = MAX_PACKET_BYTES - 33
DEFAULT_SLOT = 2
DISPLAY_SIZE = (sign.SIGN_WIDTH, sign.SIGN_HEIGHT)


def _bitmap_image(bitmap: sign.Bitmap) -> Image.Image:
    """Convert a protocol bitmap into a Pillow 1-bit image."""
    width = max(1, int(bitmap.width))
    height = max(1, int(bitmap.height))
    image = Image.new("1", (width, height))
    image.putdata([255 if pixel else 0 for row in bitmap.pixels for pixel in row])
    return image


def _panel_image(bitmap: sign.Bitmap) -> Image.Image:
    """Place a bitmap at the panel origin, cropping or padding as needed."""
    panel = Image.new("1", DISPLAY_SIZE)
    panel.paste(_bitmap_image(bitmap), (0, 0))
    return panel


def _fade_frame(bitmap: sign.Bitmap, elapsed: float, duration: float) -> Image.Image:
    # Keep this in step with display.render's ordered one-bit fade preview.
    panel = _panel_image(bitmap)
    phase = int(elapsed * 16 / duration) if duration > 0 else 16
    if phase >= 16:
        return panel
    from display import _fade_mask
    return ImageChops.darker(panel, _fade_mask(max(0, phase), *DISPLAY_SIZE))


def _command_frames(command: sign.Command) -> int:
    return sum(chunk.frames for chunk in sign.encode_command(command))


def _command_duration(command: sign.Command) -> float:
    cached = getattr(command, "_luxlite_preview_duration", None)
    if cached is None:
        cached = _command_frames(command) / sign.FRAMES_PER_SECOND
        # Rendering runs at the preview clock rate. Keep large scroll images
        # from being re-encoded solely to recover their fixed duration.
        try:
            command._luxlite_preview_duration = cached
        except AttributeError:
            pass
    return cached


def _render_cycle(commands, elapsed: float) -> Image.Image:
    """Render one pass through a decoded LuxLite command sequence."""
    panel = Image.new("1", DISPLAY_SIZE)
    cursor = 0.0
    for command in commands:
        duration = _command_duration(command)
        local = max(0.0, elapsed - cursor)
        if duration > 0 and local < duration:
            if command.kind == "F":
                return _fade_frame(command.image, local, duration)
            if command.kind.startswith("U"):
                image = _bitmap_image(command.image)
                progress = min(1.0, local / duration)
                y = round(sign.SIGN_HEIGHT - sign.SIGN_HEIGHT * progress)
                panel.paste(image, (0, y))
                return panel
            if command.kind.startswith("L"):
                image = _bitmap_image(command.image)
                speed = sign.FRAMES_PER_SECOND * sign.LEFT_SPEED_FACTOR[command.kind]
                phase = int(local * speed)
                panel.paste(image, (sign.SIGN_WIDTH - phase, 0))
                return panel
            if command.kind == "S":
                return _panel_image(command.image)
            # A wait leaves the previous image in place.
            return panel

        if command.kind == "C":
            panel = Image.new("1", DISPLAY_SIZE)
        elif command.kind == "S":
            panel = _panel_image(command.image)
        elif command.kind == "F":
            panel = _panel_image(command.image)
        elif command.kind.startswith("U"):
            panel = _panel_image(command.image)
        elif command.kind.startswith("L"):
            # A completed left scroll has moved its complete image off the panel.
            panel = Image.new("1", DISPLAY_SIZE)
        cursor += duration
    return panel


def render(program, elapsed: float, repeats=None) -> Image.Image:
    """Render a LuxLite ``Program`` at ``elapsed`` seconds as a panel image.

    Native effects are sampled at the same frame timings used by the L060ETX2
    translator.  A finite program keeps its final image after its last pass,
    while repeat zero loops through the command sequence.
    """
    commands = list(getattr(program, "commands", program))
    if not commands:
        return Image.new("1", DISPLAY_SIZE)
    if repeats is None:
        repeats = getattr(program, "repeats", 1)
    cycle = sum(_command_duration(command) for command in commands)
    elapsed = max(0.0, float(elapsed))
    if repeats == 0:
        return _render_cycle(commands, elapsed % cycle) if cycle else _render_cycle(commands, 0)
    total = cycle * max(1, int(repeats))
    if cycle and elapsed < total:
        return _render_cycle(commands, elapsed % cycle)
    return _render_cycle(commands, cycle)


def _column_bytes(bmp: sign.Bitmap, x: int) -> bytes:
    """Two bytes for one 16-dot column in LuxLite bit order (MSB = top)."""
    out = bytearray(2)
    for half in (0, 1):
        value = 0
        for bit in range(8):
            if bmp.lit(x, half * 8 + bit):
                value |= 128 >> bit
        out[half] = value
    return bytes(out)


def _encode_image(bmp: sign.Bitmap, width: int) -> bytes:
    raw = bytearray()
    for x in range(width):
        raw.extend(_column_bytes(bmp, x))
    out = bytearray()
    for start in range(0, width, 255):
        cols = min(255, width - start)
        out.extend(b"\x1bG")
        out.append(cols)
        out.extend(raw[2 * start:2 * (start + cols)])
    return bytes(out)


def encode_command(cmd: sign.Command) -> bytes:
    """Encode one sign.Command into LuxLite command stream bytes."""
    if cmd.kind == "C":
        return b"\x1bFC"
    if cmd.kind == "W":
        seconds = max(0, int(cmd.seconds))
        out = bytearray()
        while seconds > 0:
            chunk = min(99, seconds)
            out.extend(b"\x1bFP" + f"{chunk:02d}".encode("ascii"))
            seconds -= chunk
        return bytes(out)
    if cmd.image is None:
        raise ValueError(f"Command {cmd.kind!r} requires a Bitmap")
    if cmd.kind == "S":
        header = b"\x1bFA"
        width = sign.SIGN_WIDTH
    elif cmd.kind == "F":
        header = b"\x1bFG"
        width = sign.SIGN_WIDTH
    elif cmd.kind in sign.LEFT_KINDS:
        header = b"\x1bFS" + cmd.kind[1].encode("ascii")
        width = max(1, cmd.image.width)
    elif cmd.kind in ("U1", "U2", "U3"):
        header = b"\x1bFU" + cmd.kind[1].encode("ascii")
        width = sign.SIGN_WIDTH
    else:
        raise ValueError(f"Unsupported LuxLite command kind {cmd.kind!r}")
    return header + _encode_image(cmd.image, width)


def _frame_checksum(body: bytes) -> int:
    return reduce(xor, body) ^ 0xFF


def build_packet(commands, repeat: int = 1, slot: int = DEFAULT_SLOT) -> bytes:
    """Wrap sign.Command objects in FlippyAndroid LuxLiteHelper.wrapLedBin2 framing."""
    stream = b"".join(encode_command(cmd) for cmd in commands)
    if not stream:
        raise ValueError("No LuxLite commands to encode")
    if len(stream) > MAX_STREAM_BYTES:
        raise ValueError("LuxLite program exceeds maximum packet size")
    if not 0 <= repeat <= 255:
        raise ValueError("Repeat must be in 0..255")
    if not 0 <= slot <= 255:
        raise ValueError("Slot must be in 0..255")

    erase_body = b"\x00\xff\x02\x00E" + bytes([slot])
    erase = b"\x02" + erase_body + bytes([_frame_checksum(erase_body), 3])

    mem_len = (len(stream) + 6).to_bytes(2, "little")
    stream_len = len(stream).to_bytes(4, "little")
    mem_body = b"\x00\xff" + mem_len + bytes([77, slot]) + stream_len + stream
    mem = b"\x02" + mem_body + bytes([_frame_checksum(mem_body), 3])

    play_body = b"\x00\xff\x04\x00P" + bytes([slot, repeat, 0])
    play = b"\x02" + play_body + bytes([_frame_checksum(play_body), 3])
    return erase + mem + play


def image_packet(bitmap: sign.Bitmap, kind: str = "S", repeat: int = 1,
                 slot: int = DEFAULT_SLOT) -> bytes:
    return build_packet([sign.Command(kind, bitmap)], repeat=repeat, slot=slot)


def with_repeat(data: bytes, repeat: int) -> bytes:
    """Return a copy of a validated wrapLedBin2 datagram with a different repeat byte."""
    if not 0 <= repeat <= 255:
        raise ValueError("Repeat must be in 0..255")
    out = bytearray(data)
    out[-4] = repeat
    out[-2] = _frame_checksum(bytes(out[-10:-2]))
    return bytes(out)


@dataclass
class Program:
    commands: list[sign.Command]
    repeats: int

    def render(self, elapsed: float, repeats=None) -> Image.Image:
        """Render this decoded program for preview at ``elapsed`` seconds."""
        return render(self, elapsed, repeats)

    def translate(self, address, fallback=5, loop=True):
        chunks = [chunk for cmd in self.commands for chunk in sign.encode_command(cmd)]
        if sum(c.escaped_size for c in chunks) > sign.MAX_ESCAPED_COMMAND_BYTES:
            raise ValueError("Translated program exceeds sign memory")
        repeat = self.repeats if loop else self.repeats or 1
        packet = sign.build_packet(self.commands, address, repeat)
        if repeat == 0:
            return packet, None
        seconds = sum(c.frames for c in chunks) * repeat / sign.FRAMES_PER_SECOND
        # Data Manager sends a bare static command. Explicit FP waits already
        # contribute their exact duration to the sign program.
        if self.commands[-1].kind in ("S", "C"):
            seconds = max(seconds, fallback)
        return packet, seconds


def decode(data):
    if not 36 <= len(data) <= 16384:
        raise ValueError("Invalid LuxLite size")
    slot = data[6]
    erase_body = b"\x00\xff\x02\x00E" + bytes([slot])
    if (data[:9] != b"\x02" + erase_body + bytes([_frame_checksum(erase_body), 3])
            or data[9:12] != b"\x02\x00\xff"
            or int.from_bytes(data[12:14], "little") != len(data) - 27
            or data[14:16] != bytes([77, slot])
            or data[-12:-4] != b"\x03\x02\x00\xff\x04\x00P" + bytes([slot])
            or data[-3] != 0 or data[-1] != 3
            or reduce(xor, data[10:-12]) != 255
            or reduce(xor, data[-10:-1]) != 255
            or int.from_bytes(data[16:20], "little") != len(data) - 33):
        raise ValueError("Invalid LuxLite wrapper, length or checksum")
    return Program(parse_commands(data[20:-13]), data[-4])


def parse_commands(stream):
    parts = []
    i = 0
    while i < len(stream):
        if stream[i:i+2] != b"\x1bF" or i+2 >= len(stream):
            raise ValueError("Expected LuxLite command")
        code = chr(stream[i+2])
        i += 3
        if code == "C":
            parts.append(("C", None))
            continue
        if code == "P":
            digits = stream[i:i+2]
            if len(digits) != 2 or not digits.isdigit():
                raise ValueError("Invalid LuxLite wait")
            seconds = int(digits)
            while seconds:
                parts.append(("W", min(31, seconds)))
                seconds -= min(31, seconds)
            i += 2
            continue
        if code in "SRU" and i < len(stream) and stream[i] in b"123":
            kind = ("U" if code == "U" else "L") + chr(stream[i])
            i += 1
        elif code in ("A", "G"):
            kind = "S" if code == "A" else "F"
        else:
            raise ValueError("Unknown LuxLite effect")
        if stream[i:i+2] != b"\x1bG":
            raise ValueError("Missing LuxLite image")
        # A single LuxLite effect may carry its image in several G blocks.
        # Consume the complete image here.  A wait or another command remains
        # a boundary, while split image blocks are translated together.
        image = bytearray()
        while stream[i:i+2] == b"\x1bG":
            if i+2 >= len(stream) or stream[i+2] == 0:
                raise ValueError("Invalid LuxLite block")
            size = 2 * stream[i+2]
            i += 3
            if i + size > len(stream):
                raise ValueError("Short LuxLite image")
            image.extend(stream[i:i+size])
            i += size
        parts.append((kind, bytes(image)))
    if not parts or all(k == "W" for k, _ in parts):
        raise ValueError("No display commands")
    # The Android simulator moves leading blank scroll space to the end.
    first, raw = parts[0]
    last = len(parts) - 1 - (parts[-1][0] == "W")
    if first in sign.LEFT_KINDS and last > 0 and parts[last][0] == first and not any(raw):
        parts.insert(last, parts.pop(0))
    commands = []
    i = 0
    while i < len(parts):
        kind, raw = parts[i]
        i += 1
        if kind == "C":
            commands.append(sign.clear())
        elif kind == "W":
            commands.append(sign.wait(raw))
        else:
            if kind in sign.LEFT_KINDS:
                # LuxLite senders may split one scroll image across adjacent
                # effect records.  Keep static frames as separate S commands
                # so they all ship in one L060ETX2 packet without cropping.
                while i < len(parts) and parts[i][0] == kind:
                    raw += parts[i][1]
                    i += 1
            else:
                raw = raw[:288].ljust(288, b"\0")
            pixels = [[bool(b & (128 >> (y % 8))) for b in raw[y//8::2]]
                      for y in range(16)]
            commands.append(sign.Command(kind, sign.Bitmap(len(raw)//2, 16, pixels)))
    return commands
