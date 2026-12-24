# Daily Playlist Additions Design

## Goal

Extend the L060ETX2 144 × 16 daily playlist with eight practical, Hong Kong-relevant, and time-aware daily features that reuse existing playlist mechanisms (`content_order`, `section_effects`, `section_aligns`, `section_indents`, `section_speeds`, `section_durations`, and `hidden_pages`).

## Agreed Items & Phasing

### Phase 1 — Offline / Local (no new network requests)

1. **Scheduled recurring reminders (`reminder`)**
   - Extend reminders so each entry can optionally specify `weekdays` (`0..6`, Mon–Sun) and a time window (`start_minute`, `end_minute`, `0..1440`).
   - Keep backwards compatibility with existing plain-string entries in `DailyConfig.reminders`: plain strings remain active all day, every day.
   - An empty `weekdays` list means every day; `start_minute == 0` and `end_minute == 1440` means all day.
   - Overnight windows (e.g., `22:00–07:00`) are supported when `start_minute > end_minute`.

2. **Custom countdowns (`countdown`)**
   - New `content_order` category: `countdown`.
   - New `DailyConfig.countdowns` list of entries: `{label: str, target_date: "YYYY-MM-DD", repeat_yearly: bool}`.
   - Renders compact pages such as `"Japan 12d"` / `"Japan TODAY"` (or TC `"日本 12日"` / `"日本 今日"` when `weather_lang == "tc"`).
   - Past non-repeating targets are skipped automatically; yearly targets (e.g., birthdays) roll forward to the next occurrence.

3. **Lunar date & 24 solar terms (`lunar`)**
   - New `content_order` category: `lunar`.
   - Computed locally (no external network dependency) using Hong Kong time (`Asia/Hong_Kong`) from 1900–2100.
   - Displays compact Traditional Chinese lunar date (e.g. `農曆十一月十四`) and, when applicable, the solar term (e.g. `冬至`, or the next solar term when configured).
   - Optional setting to show only on solar term days or every day (default: every day).

4. **Late-night quiet mode**
   - New `DailyConfig` fields:
     - `quiet_mode_enabled: bool = False`
     - `quiet_start_minute: int = 0` (`00:00`)
     - `quiet_end_minute: int = 420` (`07:00`)
     - `quiet_categories: list[str] = ["clock"]`
   - When active (supports overnight ranges like `23:30–07:00`), only pages whose category is in `quiet_categories` are emitted into the active cycle.
   - If `quiet_categories` is empty, the display falls back to `["clock"]` or a blank frame depending on user choice (default fallback: blank when explicitly empty; UI defaults to `["clock"]`).

### Phase 2 — Live Hong Kong Open Data Feeds

5. **HKO forecast, rain probability (PSR), & sunrise/sunset (`forecast`)**
   - New `content_order` category: `forecast`.
   - Sources:
     - HKO 9-day forecast (`dataType=fnd`) for tonight/tomorrow min–max temperature and rain probability (PSR).
     - HKO local weather forecast (`dataType=flw`) for short outlook text (optional).
     - Local sunrise/sunset calculation for Hong Kong coordinates (22.3193°N, 114.1694°E) — zero extra API calls.
   - Respects `weather_lang` (`en` / `tc`). Keeps last successful value on network errors.

6. **AQHI air quality index (`aqhi`)**
   - New `content_order` category: `aqhi`.
   - Source: EPD Hong Kong AQHI RSS/JSON open data feed, filtered by configurable monitoring station (default: `Kwai Chung`).
   - Displays station name, numeric index, and health risk band (e.g. `KC AQHI 4 Low` / `葵涌 空氣 4 低`).
   - Keeps last successful value on network errors.

7. **HK public holiday & festival countdown (`holiday`)**
   - New `content_order` category: `holiday`.
   - Source: official Hong Kong 1823 public holidays JSON (`data.gov.hk`, `en`/`tc`), cached locally and refreshed rarely (daily/weekly).
   - Displays the next upcoming public holiday and days remaining (e.g. `Xmas Day 3d` / `聖誕節 3日` or `TODAY` / `今日`).

### Phase 3 — Transit Integration

8. **Smart "leave now" / bus-catching nudge (`bus` / `leave`)**
   - Extend `ArrivalSelection` with optional `walk_minutes: int | None = None` and `leave_buffer_minutes: int = 2` (or config-level default buffer).
   - When a priority bus ETA falls inside `[walk_minutes, walk_minutes + buffer]`, emit a highlighted nudge page (e.g. `LEAVE 31M 6m` / `出門 31M 6分`).
   - Backwards compatible: selections without `walk_minutes` behave identically to today.

## Shared Architecture & Constraints

- Every new category registers in `CATEGORIES` in `daily_model.py` so existing `section_effects`, `section_aligns`, `section_indents`, `section_speeds`, `section_durations`, `hidden_pages`, and `quiet_categories` apply uniformly.
- All new fields in `DailyConfig` have defaults so existing saved v2 projects load cleanly without migration errors.
- No OAuth, no API keys, and no external Python dependencies required for Phase 1.
- All existing unit tests (`test_daily.py`, `test_daily_feeds.py`, `test_writer.py`) must remain green.

## Verification Strategy

- **Unit tests (`test_daily.py`)**:
  - Scheduled reminders: plain-string backwards compatibility, weekday filtering, daytime & overnight windows.
  - Countdowns: future date, today, past skipped, yearly rollover.
  - Lunar date & solar terms: known HK dates (e.g., 2026-12-22 `冬至`, Lunar New Year dates).
  - Quiet mode: normal & overnight range filtering, user-selected `quiet_categories`.
  - Config validation & JSON round-trip for all new fields, plus loading older v2 configs missing the new fields.
- **Display readability**: verify formatted strings fit cleanly at 144 × 16 with `RC16x15.ttf`.
