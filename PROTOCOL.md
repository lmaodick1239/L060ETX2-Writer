# Live7 v2 Data & Protocol Specification (RHX8-Q2C / D9 v8.09)

Complete wire-level specification for driving an RHX8-Q2C board running Live7 v2 (`Q7L2`), including framing, authentication, pixel/column layouts, state machine, flow control, and companion stock D9 control commands.

---

## 1. Transport & Connection Multiplexing

- **Endpoint:** TCP port `25622`
  - Hotspot (AP) mode: `192.168.47.1:25622`
  - Router (STA/LAN) mode: board DHCP IP (e.g. `192.168.0.59:25622`)
- **Socket options (recommended):**
  - `TCP_NODELAY = 1`
  - On Linux, `TCP_QUICKACK = 1` after `connect()` and after each `recv()` (avoids ~40–65 ms Linux delayed-ACK stalls on back-to-back `FRAME`/`TOP` updates).
- **First-byte multiplexing:** The very first byte received on a TCP connection selects the parser for the **entire lifetime of that connection**:
  - `0xDB` → **Live7 v2 binary protocol**
  - Any other byte → unmodified **stock D9 parser** (e.g. `AA 55 AA 55 ...` commands)
- **Single-client:** Only one TCP client should talk to port `25622` at a time (keep 瑞合信Plus closed while streaming).

---

## 2. Session Handshake (`HELLO`)

### Client → Board (4 bytes)
```
DB 51 37 02    (b'\xdbQ7\x02')
```

### Board Preconditions
The board accepts `HELLO` only if the stored Plus program matches the verified 7-color profile (`stock_profile()`):
- Controller `RHX8-Q2C`, `128×32`, `1/16` scan ID `160`
- Work mode `0` or `1` (`七色模式`)
- Single program, single full-screen (`0,0 128×32`) still region, `永久停留` (`0xFFFF`), steady playback phase (`C(P+0x16) == 3`)

### Board → Client Reply
- **Accepted (16 bytes, little-endian `<4I`):** `nonce`

| Offset | Type | Field | Meaning |
|---|---|---|---|
| `0..3` | `char[4]` | `magic` | `"Q7L2"` (`51 37 4C 32`, `0x324c3751`) |
| `4..7` | `u32` | `serial` | Monotonic session counter (starts at 1 per boot) |
| `8..11` | `u32` | `tick` | Board millisecond tick (`0x20002fc8`) |
| `12..13` | `u16` | `refresh` | D9's calculated scan rate in scans/s (e.g. `231`, `584`) |
| `14..15` | `u16` | `cycles` | Low 16 bits of scan cycle counter (`D+0x98`) |

- **Rejected (8 bytes):** `00 00 00 00 00 00 00 00` (`REJECTED`, `x = 0`), and the board closes the TCP socket.

After a successful `HELLO`, the session starts in view `STOCK` (`front = 0`, `seq = 0`, `x = 0`, `end = 0`).

---

## 3. Authenticated Record Framing

Every command after `HELLO` is a single authenticated record. All integers are **little-endian**.

### Client → Board Record
```
+----------+------+------+------+-------------------+--------------------+
| seq (4B) | op   | a    | b    | payload (plen B)  | tag (16B)          |
| u32      | u8   | u8   | u16  | 0..1536 bytes     | BLAKE2s-128        |
+----------+------+------+------+-------------------+--------------------+
|<------- 8-byte header ------->|
```

- **`seq` (`u32`):** Starts at `1` for the first record after `HELLO`. Increments by `1` **only** when the board replies `OK (1)` or `JOINING (3)`. If the board replies `BUSY (2)` or `WRONG_STATE (4)`, do **not** increment `seq`.
- **`tag` (16 bytes):** RFC 7693 **keyed BLAKE2s** with:
  - `digest_size = 16`
  - `key =` the 16-byte `pairing.bin` embedded in the flashed `D9.bin`
  - `message = nonce (16 B) || header (8 B) || payload (plen B)`
  - Python equivalent:
    ```python
    from hashlib import blake2s
    from struct import pack

    body = pack('<IBBH', seq, op, a, b) + payload
    record = body + blake2s(nonce + body, key=key, digest_size=16).digest()
    ```

### Board → Client Reply (always 8 bytes, `<II`)
```
+-----------+---------+
| code (4B) | x (4B)  |
| u32       | u32     |
+-----------+---------+
```

| `code` | Name | `seq` advances? | Lease renewed? | Meaning |
|---|---|---|---|---|
| `0` | `REJECTED` | No (closed) | No | Bad MAC, wrong `seq`, invalid `op`/`a`/`b`, timeout, or profile lost. Board revokes live display and closes TCP. |
| `1` | `OK` | **Yes** | **Yes** | Accepted and queued/applied. |
| `2` | `BUSY` | No | **Yes** | Previous `pending` bank swap hasn't latched at row 0 yet, or `COLS` exceeds free ring space. Sleep ~5–10 ms and retry with the **same `seq`**. |
| `3` | `JOINING` | **Yes** (closed) | No | `JOIN` accepted. Client must disconnect so `lan_poll` observes 2 s quiet and reboots into router STA mode. |
| `4` | `WRONG_STATE` | No | **Yes** | Authenticated record, but `op` is not valid in the current display view. |

- **`x` (`u32`):** Current leftmost visible pixel index of the bottom ticker (`0` when not in ticker mode). Monotonically increases by `1` every `scans_per_pixel` panel scans while `x + 128 < end * 8`.

### Timeouts & Failsafe
- **Per-record timeout (`RECORD_LIMIT`):** `2,000 ms` from first byte of a record (or `HELLO`) to its final byte.
- **Idle lease (`IDLE_LIMIT`):** `5,000 ms` between verified records. Send `KEEP` (or any valid op) at least every ~0.5–2 s to keep live mode active.
- **Disconnect / timeout:** Board immediately revokes live display and seamlessly returns to the stored Plus program on the next scan start.

---

## 4. Opcodes

| `op` | Name | `a` (`u8`) | `b` (`u16`) | `payload` | Valid Views | Effect |
|---|---|---|---|---|---|---|
| `0` | `JOIN` | `0` | `0` | `0 B` | `STOCK` (`seq==0` & `AP_READY`) | Queues one-boot router join (`TICKET=0x5d005d00`, `mark(1)`, `restart()` after 2 s quiet). Replies `JOINING (3)` and closes. |
| `1` | `FRAME` | `0` | `0` | `1,536 B` | `STOCK`, `BANK_A`, `BANK_B` | Writes full 128×32 7-color image to inactive bank (`BANK_B` if `BANK_A`, else `BANK_A`), swaps at next scan start. |
| `2` | `TOP` | `0` (show)<br>`1` (preload) | `0` | `768 B` | `a=0`: `TICKER0`, `TICKER1`<br>`a=1`: `TICKER0` only | `a=0`: writes 128×16 7-color top half into spare half of Bank A and swaps `TICKER0 ↔ TICKER1`.<br>`a=1`: writes rows 16–31 into Bank A's bottom half without switching view (used before `HALT`). |
| `3` | `COLS` | `1..64` | `0` | `16 × a B` | `BANK_A`, `TICKER0`, `TICKER1` | Appends `a` 8-px columns to the 96-column ring in Bank B. `BUSY` if `end + a > (x >> 3) + 96`. |
| `4` | `RUN` | `0..255` (`scans/px`) | `1..7` (color) | `0 B` | `TICKER0`, `TICKER1`, or `BANK_A` (`end >= 16`) | Sets ticker speed (`a` scans per 1-px step; `0` = pause) and RGB color mask `b`. From `BANK_A`, resets `wraps = 0` and enters `TICKER0`. |
| `5` | `HALT` | `0` | `0` | `0 B` | `TICKER0` only | Switches to whole-picture `BANK_A` at next scan start and resets `x = end = 0`. |
| `6` | `KEEP` | `0` | `0` | `0 B` | Any | Renews 5 s lease and returns current `x`. Allowed even while a swap is `pending`. |

### Color Bitmask (`RUN.b`)
| Value | Color | RGB Bits |
|---|---|---|
| `1` | Red | `R` |
| `2` | Green | `G` |
| `3` | Yellow | `R + G` |
| `4` | Blue | `B` |
| `5` | Magenta | `R + B` |
| `6` | Cyan | `G + B` |
| `7` | White | `R + G + B` |

---

## 5. Binary Pixel & Column Data Layouts

All pixel bitmaps use **1 bit per pixel per color plane**, **MSB-first** within each byte:
- For horizontal pixel `px` (`0..127`):
  - Byte in row: `px >> 3` (`0..15`)
  - Bit in byte: `7 - (px & 7)` (`bit 7` = leftmost pixel, `bit 0` = rightmost pixel)
  - `1` = LED on, `0` = LED off

### 5.1 Full Frame (`FRAME`, 1,536 bytes, 128×32, 7-color)
Three consecutive **512-byte** planar bitmaps (32 rows × 16 bytes/row):
```
Offset     0 ..  511 : Red plane   (y = 0..31, 16 bytes per row)
Offset   512 .. 1023 : Green plane (y = 0..31, 16 bytes per row)
Offset  1024 .. 1535 : Blue plane  (y = 0..31, 16 bytes per row)
```
Byte index for plane `c ∈ {0=R, 1=G, 2=B}`, row `y ∈ 0..31`, byte-column `col ∈ 0..15`:
```
offset = c * 512 + y * 16 + col
```

### 5.2 Half Frame (`TOP`, 768 bytes, 128×16, 7-color)
Three consecutive **256-byte** planar bitmaps (16 rows × 16 bytes/row):
```
Offset     0 .. 255 : Red plane   (y = 0..15, 16 bytes per row)
Offset   256 .. 511 : Green plane (y = 0..15, 16 bytes per row)
Offset   512 .. 767 : Blue plane  (y = 0..15, 16 bytes per row)
```
Byte index for plane `c ∈ {0,1,2}`, row `y ∈ 0..15`, byte-column `col ∈ 0..15`:
```
offset = c * 256 + y * 16 + col
```
Inside Bank A (1,536 B), the firmware places each 256 B plane into either the top half (`+0`) or bottom half (`+256`) of its 512 B plane:
- `TICKER0` shows Bank A's top half (`+0`); `TOP` writes to the spare bottom half (`+256`).
- `TICKER1` shows Bank A's bottom half (`+256`); `TOP` writes to the spare top half (`+0`).

### 5.3 Ticker Columns (`COLS`, `16 × count` bytes, 1-bit monochrome, 16 rows high)
**Column-major** in 8-pixel-wide vertical strips covering panel rows `16..31`:
```
Column 0 : bytes   0..15  (y = 0..15, 8 horizontal pixels per byte, MSB-first)
Column 1 : bytes  16..31  (y = 0..15, next 8 horizontal pixels)
...
Column c : bytes c*16 .. c*16+15
```
For a monochrome image of width `W` (padded to a multiple of 8, `n = W // 8` columns) and height `16`:
```python
rows = image_1bit.tobytes()  # 16 rows * n bytes/row, MSB-first
cols = bytes(rows[y * n + c] for c in range(n) for y in range(16))
```

### 5.4 Ticker Ring Buffer & Flow Control
- Bank B (`1,536 B`) holds a **96-column (768 px)** circular buffer (`COLUMNS = 96`).
- Appended column `k` (`0, 1, 2, ...`) lands at slot `k % 96` (`STORE + 1536 + (k % 96) * 16`).
- Because the visible screen is 128 px (`16` columns) wide:
  - **Queued lead ahead of screen:** `lead = end - (x // 8) - 16` columns
  - **Free ring space:** `space = 96 - (end - (x // 8))` columns (max `80` ahead of visible right edge)
- **Lead-in:** Before calling `RUN`, send 16 blank columns (`bytes(256)`) so text scrolls in cleanly from the right edge instead of popping in.
- **Starvation safety:** If `x + 128 >= end * 8`, the scanner stops incrementing `x` and holds the last verified pixel until more `COLS` arrive.
- **Scroll speed:** `px_per_sec = real_panel_refresh_hz / scans_per_pixel` (e.g. at `584 Hz` with `scans = 10` → `~56 px/s`).

---

## 6. Display View State Machine

```
                      +-------+
           HELLO ---> | STOCK | (0)
                      +---+---+
                          | FRAME (lands in Bank A)
                          v
                      +--------+  FRAME   +--------+
            +-------> | BANK_A | <------> | BANK_B |
            |         +---+----+  FRAME   +--------+
            |             |
            |  HALT       | COLS (>=16) + RUN
            | (from T0)   v
            |         +---------+  TOP(a=0)  +---------+
            +---------+ TICKER0 | <--------> | TICKER1 |
                      +---------+  TOP(a=0)  +---------+
```

- **Starting ticker from `BANK_B`:** Send one `FRAME` first so `front` is `BANK_A` (its top 16 rows become the initial top half in `TICKER0`), then `COLS` (≥16 columns) + `RUN`.
- **Seamless return from ticker to whole picture (zero black flash):**
  1. Ensure view is `TICKER0` (if in `TICKER0`, send `TOP(0, new_top)` to `TICKER1`, then `TOP(0, new_top)` back to `TICKER0`; if already in `TICKER1`, one `TOP(0, new_top)` puts `new_top` in slot 0 and switches to `TICKER0`).
  2. Send `TOP(1, new_bottom)` to preload rows 16–31 into slot 1 while `TICKER0` keeps scrolling.
  3. Send `HALT` → at next row 0, Bank A is displayed as a complete 128×32 picture.

---

## 7. Firmware RAM Reservation (`0x20024588..0x20025270`)

Live7 v2 lives entirely inside the 3,328 bytes carved out of the top of D9's stock display arena (`0x20024582..0x20025282`), with zero heap allocations and zero flash writes:

| Address | Size | Purpose |
|---|---|---|
| `0x20024582..0x20024587` | 6 B | Leading guard gap |
| `0x20024588..0x20024653` | 204 B | `State L` (protocol state, ticker `x`/`end`/`style`, incremental BLAKE2s `Hash`) |
| `0x20024654..0x2002466F` | 28 B | `Network NET` (AP/STA supervisor state) |
| `0x20024670..0x20024C6F` | 1,536 B | `STORE` Bank A (full frame A, or two 768 B top-half slots in ticker mode) |
| `0x20024C70..0x2002526F` | 1,536 B | `STORE` Bank B (full frame B, or 96-column ticker ring in ticker mode) |
| `0x20025270..0x20025281` | 18 B | Trailing guard gap |
| `0x20036484..0x20036487` | 4 B | Retained one-boot `TICKET` (`0x5d005d00` triggers STA join across `restart()`) |

---

## 8. Companion Stock D9 Commands (Port `25622`, `AA 55 AA 55` Framing)

Because non-`0xDB` connections fall through to stock D9, these commands work on both AP and LAN (implemented in `projct/sender/rhx_brightness.py` and `projct/sender/rhx_refresh.py`):

- **Auth (`0x89 A1`):** Protected commands reply with an 18-byte `59 A0` challenge containing an 8-byte RC5-32/12 ciphertext (`CA <3B nonce> 00 00 00 00`). Decrypt with D9's fixed RC5 key schedule, encrypt `CA <3B nonce> <pw_len> <ascii_pw>` (zero-padded to 8-byte multiple), send `AA 55 AA 55 00 00 89 A1 <len> <ciphertext>` → `59 A1`/`59 A2` = OK (`59 A3` = wrong password), then resend the command on the same TCP socket.
- **Brightness (`0x0C`):** `AA 55 AA 55 00 00 0C <12B schedule>`.
  - Fixed level `n ∈ 1..16`: `val = 0xEF + n` (`0xF0..0xFF`), payload `[0,0,val, 6,0,val, 12,0,val, 18,0,val]`.
  - Levels `1..11` share minimum OE pulse (`2`); `12..16` step through `3, 7, 15, 31, 63`.
  - Factory default (schedule off): `FF * 12`.
  - **Note:** `0x0C` restarts the display task and resets any unsaved RAM-only refresh rate.
- **Refresh Rate (`0x87`):**
  - `AA 55 AA 55 00 00 87 01` → 4 bytes `>HH`: `(max_hz, current_hz)` (on this panel: `max = 584 Hz`).
  - `AA 55 AA 55 00 00 87 02 <hz_be16>` → live RAM-only change (zero flash writes), replies 2 bytes `>H` (`actual_hz`).
  - `AA 55 AA 55 00 00 87 03 01` → save current Hz to flash (`0x88` reply); `87 03 00` → reset saved Hz to auto (`0xFFFF`).
- **GPIO Clock Delay (`0x86`):** `AA 55 AA 55 00 00 86 <0xFE - delay>` (`delay = 0..14`; keep at `0` / `0xFE`).
