"""Single owner of the output timeline. Never queue stale animation frames."""
from contextlib import ExitStack
from dataclasses import dataclass
from queue import SimpleQueue
import socket
from threading import Event, Thread
from time import monotonic

from PIL import Image
import serial

import display
import l060etx2 as sign
import luxlite


UDP_PROTOCOLS = ("L060ETX2", "LuxLite")


@dataclass
class Settings:
    usb: bool = False
    device: str = ""
    baud: int = 38400
    udp: bool = True
    udp_protocol: str = "L060ETX2"
    host: str = "127.0.0.1"
    port: int = 13861
    address: int = 1
    listen: bool = True
    bind: str = "0.0.0.0"
    incoming: int = 1486
    fallback: int = 5
    loop: bool = True
    autoreconnect: bool = True
    reconnect_cooldown: int = 5


def _build_static_batch_commands(page, start_elapsed, online, luxlite_limit=False):
    """Render static frames for a composite page from start_elapsed to the end
    of the page and pack as many unique frames as fit in one sign packet."""
    period = 1 / sign.FRAMES_PER_SECOND
    commands = []
    used = 0
    used_luxlite = 0
    total_frames = 0
    previous = None
    truncated = False
    t = start_elapsed
    while t < page.seconds:
        image = display.render(page, t, online=online)
        raw = image.tobytes()
        if raw != previous:
            previous = raw
            cmd = sign.static(sign.Bitmap.from_image(image))
            chunks = sign.encode_command(cmd)
            size = sum(c.escaped_size for c in chunks)
            luxlite_size = len(luxlite.encode_command(cmd)) if luxlite_limit else 0
            if commands and (used + size > sign.MAX_ESCAPED_COMMAND_BYTES
                             or (luxlite_limit and used_luxlite + luxlite_size > luxlite.MAX_STREAM_BYTES)):
                truncated = True
                break
            used += size
            used_luxlite += luxlite_size
            total_frames += sum(c.frames for c in chunks)
            commands.append(cmd)
        t += period
    if not commands:
        image = display.render(page, start_elapsed, online=online)
        cmd = sign.static(sign.Bitmap.from_image(image))
        total_frames = sum(c.frames for c in sign.encode_command(cmd))
        commands.append(cmd)
    play_seconds = total_frames / sign.FRAMES_PER_SECOND
    duration = max(t - start_elapsed, play_seconds) if len(commands) > 1 else play_seconds
    return commands, duration, truncated


def _build_static_batch(page, start_elapsed, online, address):
    """Render static frames for a composite page from start_elapsed to the end
    of the page and pack as many unique frames as fit in one L060ETX2 packet."""
    commands, duration, truncated = _build_static_batch_commands(page, start_elapsed, online)
    return sign.build_packet(commands, address), duration, truncated


class Player(Thread):
    def __init__(self, settings):
        super().__init__(daemon=True)
        self.cfg = settings
        self.actions = SimpleQueue()
        self.stop = Event()
        self.error = ""
        self.state = ("Connecting…", None, False)
        self.rx = self.tx = self.usb = None
        self.ready = 0
        self.pending = None
        self.image = None
        self.native_sent = False
        self.native_until = 0
        self.native_seconds = 0
        self.batch_truncated = False
        self.playlist = None
        self.held = None
        self.override = None
        self.override_program = None
        self.override_started = 0.0
        self.override_repeats = None
        self.until = None
        self.last = None
        self.elapsed = 0
        self.online = {}
        self.count = self.invalid = 0

    def _reset_transport_state(self):
        self.rx = self.tx = self.usb = None
        self.pending = None
        self.ready = 0
        self.last = None
        self.native_sent = False
        self.native_until = 0
        self.native_seconds = 0
        self.batch_truncated = False
        self.next_frame = 0

    def run(self):
        cfg = self.cfg
        try:
            if not (cfg.usb or cfg.udp):
                raise ValueError("Enable at least one output")
            if cfg.udp and cfg.udp_protocol not in UDP_PROTOCOLS:
                raise ValueError(f"Unsupported UDP protocol: {cfg.udp_protocol}")
            cooldown = max(0.0, float(cfg.reconnect_cooldown))
            while not self.stop.is_set():
                try:
                    with ExitStack() as stack:
                        if cfg.listen:
                            self.rx = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                            self.rx.bind((cfg.bind, cfg.incoming))
                            self.rx.setblocking(False)
                        if cfg.udp:
                            self.target = (socket.gethostbyname(cfg.host), cfg.port)
                            self.tx = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                        if cfg.usb:
                            self.usb = stack.enter_context(serial.Serial(cfg.device, cfg.baud, timeout=0,
                                                                        write_timeout=2))
                        self.tick = monotonic()
                        self.next_frame = 0
                        while not self.stop.is_set():
                            self.step(monotonic())
                            delay = .005
                            if not self.override and self.next_frame:
                                delay = min(delay, max(0, self.next_frame - monotonic()))
                            if self.pending is not None:
                                delay = min(delay, max(0, self.ready - monotonic()))
                            self.stop.wait(delay)
                        return
                except OSError as exc:
                    self._reset_transport_state()
                    msg = str(exc) or type(exc).__name__
                    if not cfg.autoreconnect or self.stop.is_set():
                        self.error = msg
                        return
                    deadline = monotonic() + cooldown
                    while not self.stop.is_set():
                        left = deadline - monotonic()
                        if left <= 0:
                            break
                        self.state = (f"Disconnected ({msg})   ·   Reconnecting in {int(left + 0.999)} s…",
                                      self.image, bool(self.override))
                        self.stop.wait(min(0.2, left))
                    if not self.stop.is_set():
                        self.state = ("Reconnecting…", self.image, bool(self.override))
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__

    def _pack(self, commands, repeat=1):
        l060_packet = sign.build_packet(commands, self.cfg.address, repeat)
        if self.cfg.udp and self.cfg.udp_protocol == "LuxLite":
            udp_packet = luxlite.build_packet(commands, repeat)
        else:
            udp_packet = l060_packet
        return l060_packet, udp_packet

    def _last_key(self, packets):
        l060_packet, udp_packet = packets
        if self.cfg.udp and not self.cfg.usb and self.cfg.udp_protocol == "LuxLite":
            return udp_packet
        return l060_packet

    def receive(self, now):
        if self.rx is None:
            return
        for _ in range(16):
            try:
                data, peer = self.rx.recvfrom(65535)
            except BlockingIOError:
                return
            try:
                program = luxlite.decode(data)
                l060_packet, duration = program.translate(self.cfg.address, self.cfg.fallback, self.cfg.loop)
            except ValueError:
                self.invalid += 1
                continue
            if self.cfg.udp and self.cfg.udp_protocol == "LuxLite":
                udp_packet = data if (self.cfg.loop or program.repeats != 0) else luxlite.with_repeat(data, 1)
            else:
                udp_packet = l060_packet
            self.override = ((l060_packet, udp_packet), duration, peer[0])
            self.override_program = program
            self.override_started = now
            self.override_repeats = (program.repeats if self.cfg.loop or program.repeats != 0 else 1)
            self.pending = None
            self.until = None
            self.last = None

    def write_pending(self, now):
        if self.pending is None or now < self.ready:
            return
        l060_packet, udp_packet = self.pending
        self.pending = None
        if self.tx and not self.override:
            self.tx.sendto(udp_packet, self.target)
        if self.usb and self.usb.write(l060_packet) != len(l060_packet):
            raise OSError("Incomplete serial write")
        # Both USB and UDP bridges drive an 8N1 link. Charge the actual
        # escaped packet size, independently of the 50 Hz preview clock.
        wire_len = max(
            len(l060_packet) if self.usb else 0,
            len(udp_packet) if self.tx else 0,
        ) or len(l060_packet)
        wire_time = wire_len * 10 / self.cfg.baud
        self.ready = now + max(1 / sign.FRAMES_PER_SECOND, wire_time)
        if not self.override and self.playlist and not self.native_sent:
            self.native_sent = True
            self.native_until = now + wire_time + self.native_seconds
        self.last = self._last_key((l060_packet, udp_packet))
        self.count += 1
        if self.override and self.override[1] is not None:
            self.until = now + wire_time + self.override[1]

    def release(self):
        self.override = None
        self.override_program = None
        self.override_started = 0.0
        self.override_repeats = None
        self.pending = None
        self.native_sent = False
        self.native_until = 0
        self.batch_truncated = False
        self.last = None
        self.next_frame = 0
        if not self.playlist and self.held is None:
            self.held = Image.new("1", display.SIZE)

    def step(self, now):
        if self.playlist and not self.override:
            self.elapsed += now - self.tick
        self.tick = now
        while not self.actions.empty():
            action, value = self.actions.get()
            if action == "release":
                self.release()
                continue
            if action == "refresh":
                if self.playlist and value:
                    old_page = self.playlist.pages[self.index]
                    current_name = old_page.name
                    pages = value
                    matching = next((i for i, page in enumerate(pages)
                                     if page.name == current_name), None)
                    self.playlist.pages = pages
                    if matching is None:
                        self.index = 0
                        self.elapsed = 0
                        self.native_sent = False
                        self.native_until = 0
                        self.native_seconds = 0
                        self.batch_truncated = False
                        self.last = None
                        self.next_frame = 0
                    else:
                        self.index = matching
                        if pages[matching] != old_page:
                            self.native_sent = False
                            self.native_until = 0
                            self.native_seconds = 0
                            self.batch_truncated = False
                            self.last = None
                            self.next_frame = 0
                continue
            if action == "clear":
                self.release()
                value = Image.new("1", display.SIZE)
            if action == "play":
                self.playlist, self.index = value
                self.elapsed = 0
                self.native_sent = False
                self.native_until = 0
                self.native_seconds = 0
                self.batch_truncated = False
            else:
                self.playlist = None
                self.held = value
            if not self.override:
                self.next_frame = 0
                self.last = None
        self.receive(now)
        if self.override and self.until is not None and now >= self.until:
            self.release()
        if self.override:
            packets, duration, peer = self.override
            _, udp_packet = packets
            if self.override_program is None:
                # Tests and callers may install a pre-built override directly.
                # Decode its LuxLite packet when possible so the preview still
                # follows the remote animation.
                try:
                    self.override_program = luxlite.decode(udp_packet)
                    self.override_started = now
                    self.override_repeats = (self.override_program.repeats
                                             if self.cfg.loop or self.override_program.repeats != 0
                                             else 1)
                except ValueError:
                    self.override_program = None
            if self.last is None:
                # Native programs preempt local UDP animation immediately.
                # USB must finish its in-flight packet first.
                if self.tx:
                    self.tx.sendto(udp_packet, self.target)
                    self.count += 1
                self.last = self._last_key(packets)
                if self.usb:
                    self.pending = packets
                elif duration is not None:
                    self.until = now + duration
            time_left = "looping" if duration is None else (
                "transmitting" if self.until is None else f"{max(0,self.until-now):.1f} s")
            label = f"LuxLite from {peer}  ·  {time_left}"
            self.image = (luxlite.render(self.override_program, now - self.override_started,
                                         self.override_repeats)
                          if self.override_program is not None else None)
        elif now >= self.next_frame:
            # Anchor deadlines to the frame clock so wake-up latency doesn't accumulate.
            period = 1 / sign.FRAMES_PER_SECOND
            self.next_frame += period
            if self.next_frame <= now:
                self.next_frame = now + period
            if self.playlist:
                pages = self.playlist.pages
                while self.elapsed >= pages[self.index].seconds:
                    if self.native_sent and now < self.native_until:
                        break
                    self.elapsed = (0 if self.native_sent and self.native_until
                                    else self.elapsed - pages[self.index].seconds)
                    self.index = (self.index+1) % len(pages)
                    self.native_sent = False
                    self.native_until = 0
                    self.native_seconds = 0
                    self.batch_truncated = False
                    self.last = None
                page = pages[self.index]
                self.image = display.render(page, self.elapsed, online=self.online)
                remaining = max(0.0, page.seconds - self.elapsed)
                if self.native_sent and now < self.native_until:
                    remaining = max(remaining, self.native_until - now)
                label = f"{self.playlist.name}  /  {page.name}  ·  {remaining:.1f} s"
            else:
                self.image = self.held
                label = "Holding frame" if self.held is not None else "Connected"
            if self.image is not None:
                kind = display.native_effect(page) if self.playlist else None
                if kind is not None:
                    # A new packet cancels an active sign effect. Send the native
                    # command once and keep intermediate preview frames off the wire.
                    if not self.native_sent:
                        if kind.startswith("L"):
                            bitmap = display.native_left_bitmap(page, online=self.online)
                            if self.cfg.udp and self.cfg.udp_protocol == "LuxLite":
                                max_cols = 8125
                                if bitmap.width > max_cols:
                                    bitmap = sign.Bitmap(
                                        max_cols, bitmap.height,
                                        [row[:max_cols] for row in bitmap.pixels],
                                    )
                            frames = sum(c.frames for c in sign.encode_command(sign.Command(kind, bitmap)))
                            self.native_seconds = frames / sign.FRAMES_PER_SECOND
                        elif kind.startswith("U"):
                            target = display.render(page, display.native_up_seconds(page), online=self.online)
                            bitmap = sign.Bitmap.from_image(target)
                            self.native_seconds = display.native_up_seconds(page)
                        else:
                            target = display.render(page, self.elapsed, online=self.online, fade_target=True)
                            bitmap = sign.Bitmap.from_image(target)
                            self.native_seconds = display.FADE_SECONDS
                        self.pending = self._pack([sign.Command(kind, bitmap)])
                    elif now >= self.native_until and kind == "F":
                        target = display.render(page, self.elapsed, online=self.online, fade_target=True)
                        bitmap = sign.Bitmap.from_image(target)
                        if self._last_key(self._pack([sign.Command(kind, bitmap)])) != self.last:
                            packets = self._pack([sign.static(bitmap)])
                            self.pending = packets if self._last_key(packets) != self.last else None
                elif self.playlist:
                    if not self.native_sent or (now >= self.native_until and self.batch_truncated):
                        self.native_sent = False
                        commands, self.native_seconds, self.batch_truncated = _build_static_batch_commands(
                            page, self.elapsed, self.online,
                            luxlite_limit=self.cfg.udp and self.cfg.udp_protocol == "LuxLite")
                        packets = self._pack(commands)
                        if self._last_key(packets) != self.last:
                            self.pending = packets
                        else:
                            self.pending = None
                            self.native_sent = True
                            self.native_until = now + self.native_seconds
                    elif now >= self.native_until:
                        packets = self._pack([sign.static(sign.Bitmap.from_image(self.image))])
                        if self._last_key(packets) != self.last:
                            self.native_seconds = sign.PAGE_FRAMES["S"] / sign.FRAMES_PER_SECOND
                            self.native_sent = False
                            self.pending = packets
                else:
                    packets = self._pack([sign.static(sign.Bitmap.from_image(self.image))])
                    self.pending = packets if self._last_key(packets) != self.last else None
        else:
            self.write_pending(now)
            return
        self.write_pending(now)
        self.state = (f"{label}   ·   {self.count} packets   ·   {self.invalid} ignored",
                      self.image, bool(self.override))
