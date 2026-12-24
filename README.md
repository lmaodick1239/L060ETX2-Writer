# L060ETX2 Writer

A desktop editor for **144 × 16 monochrome L060ETX2 signs** and **128 × 32 seven-colour Live7 boards**. Design playlists offline, display live Hong Kong bus arrivals and weather, or forward UDP messages to a sign.

[Quick start](#quick-start) · [Bus ETAs](#bus-etas) · [Daily settings](#daily-settings) · [Live7](#live7) · [Connections](#connections-and-udp-bridges) · [Packaging](#packaging-and-tests)

## Quick start

Use Python 3.10 or newer. Run these commands from the project folder. Keep `RC16x15.ttf` and `Weather Icon/` alongside `gui.py`.

**Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python gui.py
```

**Windows PowerShell**

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe gui.py
```

1. Open [DEFAULT.json](DEFAULT.json) in the main window. Select **City service** to try a fixed route number and a moving destination. Select **Default** to see the Daily setup.
2. Select a page. Drag a region to move it or drag its lower-right corner to resize it. Later regions cover earlier ones, including black pixels.
3. Set the page duration, then choose a source and motion for each region. Use **Save as** to keep the example intact.
4. For a monochrome sign, open **Connections** and choose **Play playlist**. For a colour board, open **Live7** and load [DEFAULT.live7.json](DEFAULT.live7.json) there.

The editor restores the last project and local connection settings. It starts disconnected by default. Launch options include `--play`, `--live7` and `--live7-play` for automatic playback, opening Live7 or starting board output.

## Editing a playlist

| Setting | How it works |
| --- | --- |
| Playlists and pages | Add, copy or reorder pages. Playback starts at the selected page and loops. Save as `.json` or `.json.gz` with embedded bitmap frames. |
| Text | Set alignment, position and size in pixels. Use **Left** or **Right** for a line wider than its region. |
| Clock | Choose a preset or a Python `strftime` format such as `%Y-%m-%d %H:%M`. Daily clocks also support `%cw` and `%cW` for Chinese weekdays and a leading `%+1d` for tomorrow. |
| Bitmap | Import an image, GIF or image sequence. Choose **Frames** to animate the converted monochrome frames. |
| Motion | Choose Static, Left, Right, Up, Down, Blink, Fade or Frames. A single full-width Left region and pages where every region uses Up or Fade can use native sign effects. |
| Online text | Choose **Set up online text**, enter an HTTP(S) URL, format, fallback and refresh interval, then use **Test feed**. |

For plain text, use `{value}`. For JSON such as `{"route":"968","arrivals":[{"minutes":4}]}`, use `{route}  {arrivals.0.minutes} min`. Array indices start at zero. Regions sharing a URL use the shortest refresh interval (60 seconds by default, minimum 5). Responses can be up to 256 KiB. After a failed refresh, the last value remains available for up to three refresh intervals. Reopen and save the source or play the playlist to resume polling a saved online source.

## Bus ETAs

1. In **Daily setup → Bus ETAs**, choose **All day** or a priority window. Select **Add route and stop…**, then choose the KMB route, stop and direction. Add the opposite direction separately.
2. Use **Move up** and **Move down** to order the numbered rows. Enable **Bus ETAs** under **Content & order** to show the arrivals in the main playlist. Save the settings.
3. To show two arrivals at once in Live7, create two **Daily** regions. Set **Daily item** to **Bus**, choose **Item #** 1 and 2, and enter `{route} {eta}` in **Format**. Choose **Cycle all** to rotate instead.

**Item numbers follow the active schedule.** The highest-priority matching window supplies the first rows in its saved order. Remaining all-day selections follow in their own order. A window includes its start time and excludes its end time. Schedule changes can intentionally change which route owns a slot.

| Example order | First response | After the next refresh |
| --- | --- | --- |
| 1 · 35A | 35A No ETA | 35A 3m |
| 2 · 31M | 31M 5m | 31M 4m |

An empty result keeps its slot. A feed error can show **ETA unavailable**. A reported zero minutes displays **0m**. Each distinct route, stop and direction gets one slot, even when two rows have identical text. **Priority repeat** does not duplicate numbered slots. KMB refreshes about once a minute and cached arrivals expire after three minutes.

- **Walk time** enables a blinking leave alert when the ETA is between your walking time and walking time plus **Leave buffer**. Alerts appear in the main rotation without taking a Bus item number.
- **English destination shorthand** shortens names such as Yuen Long to YUL. Chinese destinations retain their Chinese labels.

## Daily settings

**Daily setup** belongs to the selected main playlist. Feed updates refresh generated pages. Custom pages stay in the playlist. Saving Daily setup reapplies the section settings.

| Tab | Main controls |
| --- | --- |
| Content & order | Check the sections to display and move them into order. Deleting a generated page hides it across refreshes. Use **Restore selected** or **Restore all** to bring it back. |
| Weather & news | Choose English or Traditional Chinese weather, humidity, condition, UV, rain, icons, warnings, packing and an AQHI station. Choose English, Chinese or both for RTHK, 1–10 headlines per feed and separate pages or one continuous scroll. |
| Bus ETAs | Set all-day routes, window names, weekdays, start and end times, priority, stop order and walking alerts. |
| Timing & motion | Set default alignment, indent, speed, short hold and duration limits. Override motion, alignment, indent, speed or duration per section. **Auto** estimates duration from text and motion. |
| Personal & calendar | Set four greeting periods, a clock beside the greeting, reminders, countdowns, lunar dates, calendar events and quiet hours. Quiet mode limits the main rotation to the checked categories. |

Enter one reminder or countdown per line. Schedules use the computer’s local time.

| Example | Meaning |
| --- | --- |
| `Bring umbrella` | Always show this reminder. |
| `[Mon-Fri 07:00-09:00] Bring keys` | Show on weekday mornings. Overnight windows such as `[Fri 22:00-06:00]` continue into Saturday. |
| `2027-03-15 Trip` | Count down to one date. |
| `2027-03-15* Anniversary` | Repeat every year. |

For long reminders choose **Scroll left** or **Scroll right**. Each line scrolls as one item, including spaces and punctuation. Static and vertical Chinese text can split across pages. Allow enough page time for the whole message to pass.

Calendar accepts an iCal URL or an imported `.ics` file up to 256 KiB. Today’s titles appear on the sign. Imported files are embedded. **Check projects and ZIPs before sharing** because they can contain private feed URLs, calendar events and reminders.

Other feeds include [HKO](https://www.hko.gov.hk/en/abouthko/opendata_intro.htm) weather (10 minutes), warnings, [RTHK](https://news.rthk.hk/rthk/en/rss) news and calendar events (5 minutes), forecasts and [AQHI](https://www.aqhi.gov.hk/) (30 minutes), and [1823 public holidays](https://www.1823.gov.hk/) (daily).

## Live7

Use **Live7** for RHX8-Q2C boards. The editor saves its own `.live7.json` file with embedded images. **Preview loop** works offline. The selected main Daily playlist supplies the data and schedules.

- **Regions** support text, clocks, images and Daily content. Choose a colour, alignment, motion, speed and pixel bounds. Image import uses the first frame.
- **Daily item → All** cycles the main pages except headlines. Choose a category for individual items. **Item #** starts at 1, with 0 meaning **Cycle all**. Hover over **Format** to see the available fields.
- **Ticker** reserves the bottom 16 rows for text or live headlines. Enabling it scales a full-height layout into the upper half. Fewer scans per pixel scroll faster. Zero pauses movement. **Pause ticker** freezes it temporarily.

| Daily item | Example format |
| --- | --- |
| Bus | `{index}/{count} {route} {dest} {eta}` |
| Weather | `{temp} {cond} {humidity}` or `{uv} {rain}`. Use **Weather icon** for a separate image. |
| Forecast and AQHI | `{min}/{max}` for forecast, `{aqhi} {level}` for air quality |
| Greeting and lunar date | `{text} ({part})` for greeting, `{month}{day} {term}` for lunar date |
| Countdown and holiday | `{name} {days}` |
| Reminder, headline or calendar | `{index}/{count} {text}` |

### Board output

Close other board clients. Under **Board**, enter the hotspot IP `192.168.47.1` or the board’s LAN address and select its matching 16-byte `pairing.bin`. Keep that file private. Live7 uses TCP port `25622`.

| Action | Result |
| --- | --- |
| Play on board | Keeps live data and clocks current while the app runs. **Stop** ends the session. |
| Send once | Uploads an autonomous v3 playlist, then disconnects. Live values become snapshots and unsupported motion can become static. If the program exceeds 22,012 bytes, shorten it or use **Play on board**. |
| Join router once | Restarts using the board’s saved router settings. Reconnect at the LAN address. |
| Brightness and refresh | Stop playback before using D9 controls. Set brightness first because it resets temporary refresh. **Apply in RAM** is temporary. **Save current Hz** and **Reset to auto** write to flash. |

## Connections and UDP bridges

| Path | Setup |
| --- | --- |
| USB serial | Enable **USB serial** and select the COM or `/dev/tty*` device. Match the sign address and baud rate. GUI defaults are address 1, 38400 baud, 8N1. |
| UDP output | Defaults to `127.0.0.1:13861`. Select L060ETX2 or LuxLite and enter the bridge address. USB and UDP can run together. See the [UDP-to-COM forwarder](forwarder/README.md). |
| LuxLite input | Enable overrides in **Connections**. Match the sender’s port, commonly 1486 for Announcements or 1386 for Data Manager. **LuxLite only** runs a dedicated bridge. |
| Hanover DM input | Configure **Hanover DM…** in Live7. Default UDP port 1386 accepts 128 × 32 data. Set address, dimensions, colour and Center or Scale fit. Use **Hanover DM** alone or allow overrides during board playback. |

**Connect** starts the connection without playing. **Show output** displays the local output preview. **Send frame** holds one snapshot. **Clear sign** stops playback and clears the display. Disconnecting stops writes. Slow links skip intermediate frames, so match the configured baud rate to the sign or bridge.

**Release UDP** returns control to local playback while keeping the listener open. Finite LuxLite programs resume the interrupted page automatically. Repeat zero loops until released unless disabled. Untimed static holds default to five seconds. Use separate input and output ports. Bind to `127.0.0.1` for local senders only or `0.0.0.0` for all reachable interfaces on a trusted network.

## Packaging and tests

- **Source ZIP** — Double-click **Package Project.desktop** on Linux or **Package Project.bat** on Windows, or run `python package_project.py`. The script verifies `dist/L060ETX2_WRITER_project.zip` before replacing the previous archive. It excludes virtual environments, caches, build output, existing ZIPs, symlinks, Git metadata, environment files and `pairing.bin`.
- **Windows EXE** — Run `py build_exe.py` on Windows. It installs build dependencies in `build\venv` and creates `dist\L060ETX2 Writer.exe`. Open playlist files separately.
- **Tests** — Activate the virtual environment and run `python -m unittest discover` followed by `python -m unittest discover -s forwarder`. For headless Linux set `QT_QPA_PLATFORM=offscreen` and use a temporary `XDG_CONFIG_HOME` to isolate saved editor preferences. Integration tests use local sockets.

For packet examples, run `python l060etx2.py --pattern border --dump`. See the [L060ETX2 protocol](L060ETX2.md) and [Live7 v2 protocol](PROTOCOL.md) for wire formats.
