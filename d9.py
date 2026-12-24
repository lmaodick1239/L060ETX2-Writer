"""Stock D9 controls. RC5 codec from the supplied projct/sender/rhx_brightness.py."""
import struct

from live7 import read_exact

PREFIX = bytes.fromhex("aa55aa550000")
DEFAULT_PASSWORD = "12345678"

S = (0x8c546ec0, 0xefc58278, 0xf75565d0, 0x344f5f35, 0xe89b90ae, 0xc0b223a2,
     0x974c46fb, 0x485f5f8c, 0xf3190670, 0xf25eee6c, 0x1f3266c1, 0xfde17066,
     0x607ed91d, 0xfa70780a, 0xc2d2d368, 0x50ac4c1e, 0x0837c948, 0x4a48351c,
     0xf96e2cb7, 0xb558e569, 0x476ec9b0, 0x0029931a, 0x4a7a3661, 0x4fa86f35,
     0x056de029, 0x4ff13261)

def _rol(v, n):
    n &= 31
    return ((v << n) | (v >> (32 - n))) & 0xffffffff

def _ror(v, n):
    n &= 31
    return ((v >> n) | (v << (32 - n))) & 0xffffffff

def rc5_enc(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 8):
        a, c = struct.unpack('<II', data[i:i+8])
        a = (a + S[0]) & 0xffffffff
        c = (c + S[1]) & 0xffffffff
        for r in range(1, 13):
            a = (_rol(a ^ c, c) + S[2*r]) & 0xffffffff
            c = (_rol(c ^ a, a) + S[2*r+1]) & 0xffffffff
        out += struct.pack('<II', a, c)
    return bytes(out)

def rc5_dec(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 8):
        a, c = struct.unpack('<II', data[i:i+8])
        for r in range(12, 0, -1):
            c = _ror((c - S[2*r+1]) & 0xffffffff, a) ^ a
            a = _ror((a - S[2*r]) & 0xffffffff, c) ^ c
        c = (c - S[1]) & 0xffffffff
        a = (a - S[0]) & 0xffffffff
        out += struct.pack('<II', a, c)
    return bytes(out)


def _request(stream, command, size, password):
    """Handle the stock challenge once and retry the command on the same connection."""
    stream.sendall(PREFIX + command)
    reply = stream.recv(64)
    if len(reply) < size:
        reply += read_exact(stream, size - len(reply))
    if len(reply) == size and reply[0] not in (0xaa, 0x55):
        return reply
    challenge = reply + read_exact(stream, 18 - len(reply))
    if len(challenge) != 18 or challenge[6:8] != b"\x59\xa0":
        raise ValueError("Unexpected D9 challenge")
    plain = rc5_dec(challenge[9:17])
    if plain[0] != 0xca:
        raise ValueError("Invalid D9 challenge")
    password = password or DEFAULT_PASSWORD
    if not password.isascii() or not 8 <= len(password) <= 19:
        raise ValueError("D9 password must be 8–19 ASCII characters")
    response = plain[:4] + bytes([len(password)]) + password.encode("ascii")
    encrypted = rc5_enc(response.ljust((len(response) + 7) // 8 * 8, b"\0"))
    stream.sendall(PREFIX + b"\x89\xa1" + bytes([len(encrypted)]) + encrypted)
    # Stock replies can include trailing status bytes after the result code.
    auth = stream.recv(64)
    if len(auth) < 8:
        auth += read_exact(stream, 8 - len(auth))
    if auth[6:8] not in (b"\x59\xa1", b"\x59\xa2"):
        raise ValueError("D9 login failed. Check the controller password.")
    stream.sendall(PREFIX + command)
    return read_exact(stream, size)


def control(stream, operation, value=None, password=""):
    if operation == "brightness":
        if value is None:
            schedule = b"\xff" * 12
        elif 1 <= value <= 16:
            schedule = bytes(v for hour in range(0, 24, 6) for v in (hour, 0, 0xef + value))
        else:
            raise ValueError("Brightness must be 1–16")
        if _request(stream, b"\x0c" + schedule, 1, password) != b"\x88":
            raise ValueError("Brightness was not acknowledged")
        return "Brightness updated. Reapply any temporary refresh setting."
    maximum, current = struct.unpack(">HH", _request(stream, b"\x87\x01", 4, password))
    if operation == "query":
        return f"Refresh   ·   {current} Hz current   ·   {maximum} Hz maximum"
    if operation == "refresh":
        if not 60 <= value <= 10000:
            raise ValueError("Refresh must be 60–10000 Hz")
        stream.sendall(PREFIX + b"\x87\x02" + struct.pack(">H", value))
        actual, = struct.unpack(">H", read_exact(stream, 2))
        return f"Temporary refresh set to {actual} Hz"
    if operation not in ("save", "reset"):
        raise ValueError("Unknown D9 operation")
    stream.sendall(PREFIX + b"\x87\x03" + bytes([operation == "save"]))
    if read_exact(stream, 1) != b"\x88":
        raise ValueError("Refresh setting was not acknowledged")
    return f"Saved {current} Hz to flash" if operation == "save" else "Saved refresh reset to automatic"
