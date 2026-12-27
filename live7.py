"""RHX8-Q2C Live7 v2/v3 transport (auto-detects Q7L3 autonomous VM, falls back to Q7L2)."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import blake2s
from ipaddress import ip_address, ip_interface, ip_network
from pathlib import Path
import re
import socket
from struct import pack, unpack
import subprocess
from threading import Event, Thread
from time import monotonic, sleep

PORT = 25622
JOIN, FRAME, TOP, COLS, RUN, HALT, KEEP = range(7)
V3_JOIN, V3_FRAME, V3_BEGIN, V3_WRITE, V3_COMMIT, V3_RELEASE, V3_PING = range(7)
OK, BUSY, JOINING, WRONG_STATE = range(1, 5)
COLORS = ("Red", "Green", "Yellow", "Blue", "Magenta", "Cyan", "White")

# Live7 v3 (Q7L3) on-MCU bytecode VM constants.
CMD_CLEAR, CMD_WAIT, CMD_PAGE_7C, CMD_PAGE_1B, CMD_SCROLL, CMD_TOP_7C = range(1, 7)
V3_EFFECTS = {"static": 0, "up": 1, "down": 2, "left": 3, "right": 4, "dissolve": 5}
V3_BANDS = {"bottom": 0, "top": 1, "full": 2}
SCR_IN, SCR_OUT, SCR_LOOP, SCR_CLEAR = 4, 8, 16, 32
HOLD_FOREVER = 0xffff
PROG_MAX = 22012
CHUNK_MAX = 1536
V3_IDLE_CLOSE_SECONDS = 2.0


def quickack(stream):
    if hasattr(socket, "TCP_QUICKACK"):
        try:
            stream.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
        except OSError:
            pass


def read_exact(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.recv(size - len(data))
        if not chunk:
            raise ConnectionError("Board closed the connection")
        quickack(stream)
        data.extend(chunk)
    return bytes(data)


def pack_image(image):
    if image.size != (128, 32):
        raise ValueError("Expected a 128 × 32 image")
    return b"".join(channel.point(lambda p: 255 if p >= 128 else 0, mode="1").tobytes()
                    for channel in image.convert("RGB").split())


def halves(frame):
    return tuple(b"".join(frame[i:i+256] for i in range(start, 1536, 512))
                 for start in (0, 256))


def pack_mono_if_possible(image):
    """Return (bits512, top_rgb_mask, bot_rgb_mask) if each 16-row half uses <=1 non-black colour."""
    if image.size != (128, 32):
        raise ValueError("Expected a 128 × 32 image")
    rgb = image.convert("RGB")
    r_b, g_b, b_b = (c.point(lambda p: 255 if p >= 128 else 0, mode="1").tobytes() for c in rgb.split())
    masks = []
    bits = bytearray(512)
    for half in (0, 1):
        start, end = half * 256, (half + 1) * 256
        chosen = 0
        for i in range(start, end):
            rb, gb, bb = r_b[i], g_b[i], b_b[i]
            any_b = rb | gb | bb
            if not any_b:
                continue
            # Check each lit bit has the same 3-bit RGB mask across this half.
            for mask_bit in (0x80, 0x40, 0x20, 0x10, 0x08, 0x04, 0x02, 0x01):
                if any_b & mask_bit:
                    m = (1 if rb & mask_bit else 0) | (2 if gb & mask_bit else 0) | (4 if bb & mask_bit else 0)
                    if chosen == 0:
                        chosen = m
                    elif chosen != m:
                        return None
            bits[i] = any_b
        masks.append(chosen)
    return bytes(bits), masks[0], masks[1]


def _v3_color(color):
    if isinstance(color, int):
        if not 0 <= color <= 7:
            raise ValueError("Colour mask must be 0..7")
        return color
    name = color.strip().lower()
    if name == "black":
        return 0
    for idx, c in enumerate(COLORS, 1):
        if c.lower() == name:
            return idx
    raise ValueError(f"Unknown colour: {color}")


def _v3_effect(effect):
    if isinstance(effect, int):
        if not 0 <= effect <= 5:
            raise ValueError("Effect must be 0..5")
        return effect
    key = effect.strip().lower()
    if key not in V3_EFFECTS:
        raise ValueError(f"Unknown effect: {effect}")
    return V3_EFFECTS[key]


def _v3_band(band):
    if isinstance(band, int):
        if not 0 <= band <= 2:
            raise ValueError("Band must be 0..2")
        return band
    key = band.strip().lower()
    if key not in V3_BANDS:
        raise ValueError(f"Unknown band: {band}")
    return V3_BANDS[key]


class Program:
    """Live7 v3 (Q7L3) autonomous bytecode program builder (up to 22,012 bytes)."""

    def __init__(self, repeat=0, clear=False):
        if not 0 <= repeat <= 255:
            raise ValueError("repeat must be 0..255")
        self.repeat = repeat
        self.flags = 1 if clear else 0
        self._chunks = []
        self._size = 0

    def _add(self, data):
        if self._size + len(data) > PROG_MAX:
            raise ValueError(f"Program exceeds {PROG_MAX} bytes")
        self._chunks.append(data)
        self._size += len(data)
        return self

    @property
    def byte_len(self):
        return self._size

    def clear(self, hold_ms=0):
        return self._add(pack("<BH", CMD_CLEAR, hold_ms))

    def wait(self, hold_ms):
        return self._add(pack("<BH", CMD_WAIT, hold_ms))

    def _append_extra_wait(self, extra_ms):
        while extra_ms > 0:
            chunk = min(extra_ms, 60000)
            self.wait(chunk)
            extra_ms -= chunk
        return self

    def page_7color(self, pixels, effect="static", speed=8, hold_ms=5000):
        if len(pixels) != 1536:
            raise ValueError("7-color page must be 1,536 bytes")
        first = hold_ms if hold_ms == HOLD_FOREVER else min(hold_ms, 60000)
        self._add(pack("<BBBH", CMD_PAGE_7C, _v3_effect(effect), speed & 0xff, first) + pixels)
        if hold_ms != HOLD_FOREVER and hold_ms > 60000:
            self._append_extra_wait(hold_ms - 60000)
        return self

    def page_mono(self, bits, top_color=7, bottom_color=7, effect="static", speed=8, hold_ms=5000):
        if len(bits) != 512:
            raise ValueError("1-bit page must be 512 bytes")
        colors = _v3_color(top_color) | (_v3_color(bottom_color) << 4)
        first = hold_ms if hold_ms == HOLD_FOREVER else min(hold_ms, 60000)
        self._add(pack("<BBBHB", CMD_PAGE_1B, _v3_effect(effect), speed & 0xff, first, colors) + bits)
        if hold_ms != HOLD_FOREVER and hold_ms > 60000:
            self._append_extra_wait(hold_ms - 60000)
        return self

    def page_image(self, image, effect="static", speed=8, hold_ms=5000):
        """Encode a 128x32 PIL image compactly as PAGE_1B (518 B) if possible, else PAGE_7C (1,541 B)."""
        mono = pack_mono_if_possible(image)
        if mono is not None:
            bits, top_m, bot_m = mono
            return self.page_mono(bits, top_m, bot_m, effect=effect, speed=speed, hold_ms=hold_ms)
        return self.page_7color(pack_image(image), effect=effect, speed=speed, hold_ms=hold_ms)

    def top_7color(self, pixels, effect="static", speed=8, hold_ms=0):
        if len(pixels) != 768:
            raise ValueError("Top 7-color half must be 768 bytes")
        first = hold_ms if hold_ms == HOLD_FOREVER else min(hold_ms, 60000)
        self._add(pack("<BBBH", CMD_TOP_7C, _v3_effect(effect), speed & 0xff, first) + pixels)
        if hold_ms != HOLD_FOREVER and hold_ms > 60000:
            self._append_extra_wait(hold_ms - 60000)
        return self

    def scroll(self, columns, *, band="bottom", color="Yellow", speed=10, hold_ms=HOLD_FOREVER,
               scroll_in=True, scroll_out=False, loop=True, clear_band=True):
        b = _v3_band(band)
        h = 32 if b == 2 else 16
        if not columns or len(columns) % h:
            raise ValueError(f"Scroll columns must be a nonzero multiple of {h} bytes")
        cols = len(columns) // h
        if cols > 1375:
            raise ValueError("Scroll strip exceeds 1,375 columns")
        flags = (b
                 | (SCR_IN if scroll_in else 0)
                 | (SCR_OUT if scroll_out else 0)
                 | (SCR_LOOP if loop else 0)
                 | (SCR_CLEAR if clear_band else 0))
        clamped = hold_ms if hold_ms == HOLD_FOREVER else min(hold_ms, 65534)
        return self._add(pack("<BBBBBHH", CMD_SCROLL, flags, _v3_color(color),
                              speed & 0xff, 0, cols, clamped) + columns)

    def build(self):
        body = b"".join(self._chunks)
        if not body:
            raise ValueError("Program has no commands")
        if len(body) > PROG_MAX:
            raise ValueError(f"Program exceeds {PROG_MAX} bytes")
        return body

    def key(self):
        return ("prog", self.repeat, self.flags, self.build())


@dataclass(frozen=True)
class Ticker:
    columns: bytes
    scans: int
    color: int

    def __post_init__(self):
        if not self.columns or len(self.columns) % 16 or not 0 <= self.scans <= 255 or not 1 <= self.color <= 7:
            raise ValueError("Invalid ticker columns or style")


class Session:
    """Synchronous session. Only the output worker owns the socket."""

    def __init__(self, stream, key):
        if len(key) != 16:
            raise ValueError("Select the board’s 16-byte pairing.bin")
        self.stream, self.key = stream, key
        stream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        quickack(stream)
        stream.sendall(b"\xdbQ7\x02")
        magic = read_exact(stream, 4)
        if magic != b"Q7L2":
            raise ConnectionError("Live7 v2 unavailable. Check firmware and the stored Plus profile.")
        self.nonce = magic + read_exact(stream, 12)
        self.refresh = unpack("<H", self.nonce[12:14])[0]
        self.seq = self.x = self.end = 0
        self.view = "Stock"
        self.shown = self.ticker = None
        self.used = monotonic()

    def call(self, op, a=0, b=0, payload=b""):
        body = pack("<IBBH", self.seq + 1, op, a, b) + payload
        record = body + blake2s(self.nonce + body, key=self.key, digest_size=16).digest()
        for _ in range(60):
            self.stream.sendall(record)
            code, self.x = unpack("<II", read_exact(self.stream, 8))
            self.used = monotonic()
            if code == (JOINING if op == JOIN else OK):
                self.seq += 1
                return
            if code == WRONG_STATE:
                raise ConnectionError(f"Command {op} unavailable in {self.view}")
            if code != BUSY:
                raise ConnectionError("Live7 rejected the command. Check pairing.bin and the Plus profile.")
            sleep(.008)
        raise TimeoutError("Board stayed busy")

    def _frame(self, frame):
        self.call(FRAME, payload=frame)
        self.view = "B" if self.view == "A" else "A"

    def _top(self, top):
        self.call(TOP, payload=top)
        self.view = "T1" if self.view == "T0" else "T0"

    def _halt(self, frame):
        top, bottom = halves(frame)
        if self.view == "T0":
            self._top(top)
        self._top(top)
        self.call(TOP, 1, payload=bottom)
        self.call(HALT)
        self.view, self.end, self.x = "A", 0, 0
        self.ticker = None

    def _fill(self, columns):
        # Keep up to 64 strips ahead of the visible 16 in the 96-strip ring.
        count = 80 - (self.end - self.x // 8)
        if count < 4:
            return
        count = min(count, 64)
        offset = ((self.end - 16) * 16) % len(columns)
        size = count * 16
        chunk = columns[offset:offset + size]
        if len(chunk) < size:
            missing = size - len(chunk)
            chunk += (columns * (missing // len(columns) + 1))[:missing]
        self.call(COLS, count, payload=chunk)
        self.end += count

    def update(self, frame, ticker=None):
        """Apply the latest layout, preserving scroll position across top/style changes."""
        if len(frame) != 1536:
            raise ValueError("A frame must contain 1,536 bytes")
        if self.ticker and (not ticker or ticker.columns != self.ticker.columns):
            self._halt(frame)
            self.shown = frame
        if ticker is None:
            if frame != self.shown:
                self._frame(frame)
        elif self.ticker is None:
            if self.view != "A" or self.shown != frame:
                self._frame(frame)
                if self.view == "B":
                    self._frame(frame)
            self.call(COLS, 16, payload=bytes(256))
            self.end = 16
            self._fill(ticker.columns)
            self.call(RUN, ticker.scans, ticker.color)
            self.view = "T0"
        else:
            if frame != self.shown:
                self._top(halves(frame)[0])
            if ticker != self.ticker:
                self.call(RUN, ticker.scans, ticker.color)
        if monotonic() - self.used >= (.2 if ticker else 1):
            self.call(KEEP)
        if ticker:
            self._fill(ticker.columns)
        self.shown, self.ticker = frame, ticker


class SessionV3:
    """Live7 v3 (Q7L3) upload-once session. Disconnect safely once upload/frame returns."""

    def __init__(self, stream, key):
        if len(key) != 16:
            raise ValueError("Select the board’s 16-byte pairing.bin")
        self.stream, self.key = stream, key
        stream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        quickack(stream)
        stream.sendall(b"\xdbQ7\x03")
        magic = read_exact(stream, 4)
        if magic != b"Q7L3":
            raise ConnectionError("Live7 v3 unavailable")
        self.nonce = magic + read_exact(stream, 12)
        self.refresh, self.playing, self.active = unpack("<HBB", self.nonce[12:16])
        self.seq = 0
        self.pc = 0
        self.used = monotonic()

    def call(self, op, a=0, b=0, payload=b""):
        body = pack("<IBBH", self.seq + 1, op, a, b) + payload
        record = body + blake2s(self.nonce + body, key=self.key, digest_size=16).digest()
        for _ in range(60):
            self.stream.sendall(record)
            code, status = unpack("<II", read_exact(self.stream, 8))
            self.used = monotonic()
            self.pc = status & 0xffff
            self.playing = (status >> 16) & 0xff
            self.active = (status >> 24) & 0xff
            if code == (JOINING if op == V3_JOIN else OK):
                self.seq += 1
                return
            if code == WRONG_STATE:
                raise ConnectionError(f"Live7 v3 rejected command {op} (invalid state or program)")
            if code != BUSY:
                raise ConnectionError("Live7 v3 rejected the command. Check pairing.bin and the Plus profile.")
            sleep(.008)
        raise TimeoutError("Board stayed busy")

    def frame(self, pixels, effect=0, speed=8, clear=False):
        if len(pixels) != 1536:
            raise ValueError("A frame must contain 1,536 bytes")
        fx = _v3_effect(effect) if isinstance(effect, str) else effect
        self.call(V3_FRAME, fx, (speed & 0xff) | ((1 if clear else 0) << 8), pixels)

    def upload(self, program):
        body = program.build() if isinstance(program, Program) else program[3]
        repeat = program.repeat if isinstance(program, Program) else program[1]
        flags = program.flags if isinstance(program, Program) else program[2]
        self.call(V3_BEGIN, repeat, flags)
        for i in range(0, len(body), CHUNK_MAX):
            part = body[i:i + CHUNK_MAX]
            self.call(V3_WRITE, 0, len(part), part)
        self.call(V3_COMMIT)

    def release(self):
        self.call(V3_RELEASE)

    def ping(self):
        self.call(V3_PING)

    def join_router(self):
        self.call(V3_JOIN)


def _open_session(host, key, timeout=2.0, *, prefer_v3=True):
    """Connect and return (stream, session, protocol_version). Auto-detects Q7L3 -> Q7L2."""
    if prefer_v3:
        stream = socket.create_connection((host, PORT), timeout=timeout)
        try:
            return stream, SessionV3(stream, key), 3
        except ConnectionError:
            stream.close()
    stream = socket.create_connection((host, PORT), timeout=timeout)
    try:
        return stream, Session(stream, key), 2
    except BaseException:
        stream.close()
        raise


DEFAULT_BOARD_MAC = "02:50:c2:51:e4:c5"
HOTSPOT_IP = "192.168.47.1"
VERSION_QUERY = bytes.fromhex("aa55aa5500008304")
VERSION_REPLY = bytes.fromhex("d91809")


def local_prefixes(hint=""):
    """Return unique private/local IPv4 networks (preserving /22-/24 masks) to scan."""
    seen = []
    def add(value, default_prefix=24):
        try:
            if "/" in value:
                iface = ip_interface(value)
                addr = iface.ip
                # Avoid huge scans on overly broad masks (e.g. /8 or /16).
                prefix = max(22, min(30, iface.network.prefixlen))
            else:
                addr = ip_address(value)
                prefix = default_prefix
        except ValueError:
            return
        if addr.version != 4 or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            return
        net = ip_network(f"{addr}/{prefix}", strict=False)
        if net not in seen:
            seen.append(net)

    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show"], text=True, timeout=2)
        for match in re.finditer(r"\binet\s+(\d+\.\d+\.\d+\.\d+/\d+)", out):
            add(match.group(1))
    except (OSError, subprocess.SubprocessError):
        pass
    if not seen:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 80))
                add(probe.getsockname()[0])
        except OSError:
            pass
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                add(info[4][0])
        except OSError:
            pass
    if hint:
        add(hint)
    return seen


def _arp_candidates(mac=DEFAULT_BOARD_MAC):
    """Return cached IPv4 addresses matching mac from the OS neighbor table."""
    target = mac.lower()
    hits = []
    try:
        out = subprocess.check_output(["ip", "neigh"], text=True, timeout=2)
        for line in out.splitlines():
            if target in line.lower():
                ip = line.split()[0]
                try:
                    if ip_address(ip).version == 4 and ip not in hits:
                        hits.append(ip)
                except ValueError:
                    pass
    except (OSError, subprocess.SubprocessError):
        pass
    return hits


def _probe_port(host, port, timeout, stop, *, verify=True):
    if stop and stop.is_set():
        return None
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            if not verify:
                return host
            s.settimeout(timeout)
            s.sendall(VERSION_QUERY)
            return host if s.recv(8) == VERSION_REPLY else None
    except OSError:
        return None


def _scan_chunks(nets, hint=""):
    """Split networks into /24 chunks with the hint's /24 scanned first."""
    chunks = []
    for net in nets:
        subs = list(net.subnets(new_prefix=24)) if net.prefixlen < 24 else [net]
        for sub in subs:
            if sub not in chunks:
                chunks.append(sub)
    if hint:
        try:
            hint_net = ip_network(f"{ip_address(hint)}/24", strict=False)
            if hint_net in chunks:
                chunks.remove(hint_net)
                chunks.insert(0, hint_net)
        except ValueError:
            pass
    return chunks


def _scan_batch(targets, port, timeout, workers, stop, verify):
    if not targets:
        return []
    found = []
    with ThreadPoolExecutor(max_workers=min(workers, len(targets))) as pool:
        for result in pool.map(lambda ip: _probe_port(ip, port, timeout, stop, verify=verify), targets):
            if result:
                found.append(result)
    return sorted(set(found), key=ip_address)


def scan_network(hint="", *, port=PORT, timeout=0.6, workers=64, stop=None,
                 hosts=None, mac=DEFAULT_BOARD_MAC, verify=True):
    """Find RHX8-Q2C boards on TCP port 25622 via ARP cache first, then /24 chunks."""
    if hosts is not None:
        return _scan_batch(list(hosts), port, timeout, workers, stop, verify)
    if mac:
        arp_hits = [ip for ip in _arp_candidates(mac)
                    if _probe_port(ip, port, max(timeout, 0.5), stop, verify=verify)]
        if arp_hits:
            return sorted(set(arp_hits), key=ip_address)
    if _probe_port(HOTSPOT_IP, port, timeout, stop, verify=verify):
        return [HOTSPOT_IP]
    for chunk in _scan_chunks(local_prefixes(hint), hint):
        if stop and stop.is_set():
            break
        targets = [str(addr) for addr in chunk.hosts() if str(addr) != HOTSPOT_IP]
        found = _scan_batch(targets, port, timeout, workers, stop, verify)
        if found:
            return found
    return []


class Output(Thread):
    """Board output worker. Auto-detects Live7 v3 (upload-only-on-change) and falls back to v2."""

    def __init__(self, host, path, operation="play", *, password="", value=None,
                 autoreconnect=False, reconnect_cooldown=5):
        super().__init__(daemon=True)
        self.host, self.path, self.operation = host, path, operation
        self.password, self.value = password, value
        self.autoreconnect = bool(autoreconnect)
        self.reconnect_cooldown = max(0.0, float(reconnect_cooldown))
        self.stop = Event()
        self.latest = None      # (frame_1536, Ticker | None) for v2 & v3 fallback
        self.latest_v3 = None   # Program | ("frame", frame_1536, fx, speed, clear)
        self.status = "Connecting…"
        self.hz = 0
        self.protocol = 0       # 3 for Q7L3, 2 for Q7L2
        self.sends = 0

    def _read_key(self):
        if not self.path:
            raise ValueError("Choose pairing.bin before connecting")
        with Path(self.path).open("rb") as f:
            key = f.read(17)
        if len(key) != 16:
            raise ValueError("pairing.bin must contain exactly 16 bytes")
        return key

    @staticmethod
    def _v3_payload_key(latest_v3, latest_v2):
        if latest_v3 is not None:
            if isinstance(latest_v3, Program):
                return latest_v3.key()
            return latest_v3
        if latest_v2 is None:
            return None
        frame, ticker = latest_v2
        if ticker is None:
            return ("frame", frame, 0, 8, False)
        prog = Program(repeat=0)
        prog.top_7color(halves(frame)[0], effect="static", speed=1, hold_ms=0)
        cols = ticker.columns
        if len(cols) // 16 > 1375:
            cols = cols[:1375 * 16]
        prog.scroll(cols, band="bottom", color=ticker.color, speed=ticker.scans,
                    hold_ms=HOLD_FOREVER, scroll_in=True, loop=True, clear_band=True)
        return prog.key()

    def _run_v3_loop(self, host, key, stream, session):
        last_sent = None
        try:
            while not self.stop.is_set():
                desired = self._v3_payload_key(self.latest_v3, self.latest)
                if desired is not None and desired != last_sent:
                    for attempt in range(2):
                        try:
                            if stream is None:
                                stream = socket.create_connection((host, PORT), timeout=2)
                                session = SessionV3(stream, key)
                                self.hz = session.refresh
                            if desired[0] == "frame":
                                _, pixels, fx, spd, clr = desired
                                session.frame(pixels, fx, spd, clr)
                            else:
                                session.upload(desired)
                            last_sent = desired
                            self.sends += 1
                            kind = "frame" if desired[0] == "frame" else f"program ({len(desired[3])} B)"
                            self.status = f"Live7 v3   ·   {self.hz} Hz   ·   Sent {kind} (#{self.sends})"
                            break
                        except OSError:
                            if stream is not None:
                                try:
                                    stream.close()
                                except OSError:
                                    pass
                                stream = session = None
                            if attempt == 1:
                                raise
                elif stream is not None and monotonic() - session.used >= V3_IDLE_CLOSE_SECONDS:
                    try:
                        stream.close()
                    except OSError:
                        pass
                    stream = session = None
                    if last_sent is not None:
                        self.status = f"Live7 v3   ·   {self.hz} Hz   ·   Idle (board playing autonomously)"
                self.stop.wait(.02)
            self.status = "Stopped   ·   Live7 v3 keeps playing on board (use Board → Release to stock to revert)."
        finally:
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def run(self):
        try:
            host = str(ip_address(self.host))
            if self.operation not in ("play", "join", "upload", "release"):
                with socket.create_connection((host, PORT), timeout=2) as stream:
                    if self.stop.is_set():
                        return
                    from d9 import control
                    self.status = control(stream, self.operation, self.value, self.password)
                    return

            key = self._read_key()
            if self.stop.is_set():
                return

            if self.operation == "upload":
                with socket.create_connection((host, PORT), timeout=2) as stream:
                    session = SessionV3(stream, key)
                    self.protocol = 3
                    self.hz = session.refresh
                    body = self.value.build() if isinstance(self.value, Program) else self.value[3]
                    session.upload(self.value)
                    self.sends = 1
                    self.status = f"Uploaded {len(body):,} B to Live7 v3   ·   {self.hz} Hz   ·   Playing autonomously."
                return

            if self.operation == "release":
                with socket.create_connection((host, PORT), timeout=2) as stream:
                    session = SessionV3(stream, key)
                    self.protocol = 3
                    self.hz = session.refresh
                    session.release()
                    self.status = "Released   ·   Board returned to the stored Plus program."
                return

            if self.operation == "join":
                stream, session, ver = _open_session(host, key, timeout=2)
                with stream:
                    self.protocol = ver
                    self.hz = session.refresh
                    session.call(V3_JOIN if ver == 3 else JOIN)
                    self.status = "Join queued. Leave the board idle for two seconds, then use its LAN IP."
                return

            # operation == "play": auto-detect Q7L3 (upload-only-on-change) -> Q7L2 (streaming)
            while not self.stop.is_set():
                try:
                    stream, session, ver = _open_session(host, key, timeout=2)
                    self.protocol = ver
                    self.hz = session.refresh
                    if ver == 3:
                        self.status = f"Live7 v3 connected   ·   {self.hz} Hz   ·   Upload-on-change"
                        self._run_v3_loop(host, key, stream, session)
                        return

                    with stream:
                        while not self.stop.is_set():
                            current = self.latest
                            if current:
                                session.update(*current)
                                self.status = f"Live7 v2 connected   ·   {self.hz} Hz   ·   {session.view}"
                            self.stop.wait(.02)
                        self.status = "Stopped   ·   Board returned to the stored Plus program."
                        return
                except OSError as error:
                    if not self.autoreconnect or self.stop.is_set():
                        self.status = f"Disconnected   ·   {error}"
                        return
                    deadline = monotonic() + self.reconnect_cooldown
                    while not self.stop.is_set():
                        left = deadline - monotonic()
                        if left <= 0:
                            break
                        self.status = f"Disconnected ({error})   ·   Reconnecting in {int(left + 0.999)} s…"
                        self.stop.wait(min(0.2, left))
                    if not self.stop.is_set():
                        self.status = "Reconnecting…"
            self.status = "Stopped"
        except (OSError, ValueError) as error:
            self.status = f"Disconnected   ·   {error}"
        finally:
            self.password = ""
