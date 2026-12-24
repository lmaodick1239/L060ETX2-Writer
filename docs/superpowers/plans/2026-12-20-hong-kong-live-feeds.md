# Hong Kong Live Feeds Implementation Plan

> **For agentic workers:** Use the executing-plans workflow to implement this plan task by task. Steps use checkbox syntax for tracking.

**Goal:** Supply normalized bus arrivals, stop lists, Hong Kong Observatory weather, and RTHK headline data to the daily playlist.

**Architecture:** Verify current official or clearly documented public data sources first. Parse each provider response into a small normalized snapshot, with network access isolated from parsing. Keep the existing `online.Feeds` path working for arbitrary user JSON feeds.

**Dependencies:** Provider parsing and request tests are independent. Run the integration task after the core plan defines `DailyConfig`, `DailySnapshot`, and `build_pages`.

**Tech Stack:** Python 3.10+, PySide6 Qt Network, JSON, `unittest`, and the providers identified during source verification.

## Global Constraints

- Use read-only public data sources and avoid OAuth.
- Do not embed credentials or secret URLs in project files, logs, or tests.
- Preserve existing generic HTTP/JSON region feeds.
- Use last-known values after temporary network failures.
- The current workspace has no Git metadata. Do not initialize a repository. Report that commits cannot be made until repository metadata is restored.

---

## File map

- Create `hkfeeds.py` for provider data types, response parsers, and provider requests.
- Modify `online.py` only where shared asynchronous HTTP behavior is needed. Keep `Feeds.extract` semantics covered by existing tests.
- Modify `gui.py` to load route/stop catalogs, refresh snapshots, and pass normalized values to the daily playlist builder.
- Create `test_hkfeeds.py` with sanitized provider fixtures and local HTTP tests.
- Extend `test_online.py` to protect existing feed behavior.
- Modify `README.md` with source, refresh, and failure behavior.

## Task 1: Verify provider contracts and capture fixtures

**Files:** Create `docs/superpowers/specs/2026-12-20-live-feed-contracts.md` and `testdata/hkfeeds/` fixtures.

**Interfaces to verify:** route catalog, route stop list, stop-specific arrivals including direction and destination, current HKO weather, and RTHK headline titles. Record the HTTP method, URL pattern, required parameters, response fields, refresh guidance, terms/attribution requirements, and representative sanitized payload for each source.

- [ ] **Step 1: Check current official provider documentation** for Hong Kong route/stop/arrival data, HKO weather data, and RTHK headline feeds. Record source URLs and access conditions in `docs/superpowers/specs/2026-12-20-live-feed-contracts.md`.
- [ ] **Step 2: Save sanitized representative payloads** under `testdata/hkfeeds/`, preserving the actual field names and value types while removing personal or credential data.
- [ ] **Step 3: Verify refresh intervals and usage terms** against each source's current documentation. The contract document must state a concrete interval per source and any attribution text required by the provider.
- [ ] **Step 4: Do not begin provider request code until each required source has a documented response contract.** If a source lacks a stable public endpoint, record that source as unsupported and use the existing user-configured online text feed for that content type.

## Task 2: Implement pure parsers and normalized value types

**Files:** Create `hkfeeds.py` and `test_hkfeeds.py`.

**Interfaces:**

```python
@dataclass(frozen=True)
class Stop:
    stop_id: str
    name: str

@dataclass(frozen=True)
class Direction:
    direction_id: str
    destination: str

@dataclass(frozen=True)
class Arrival:
    route_id: str
    stop_id: str
    direction_id: str
    destination: str
    minutes: int

@dataclass
class FeedSnapshot:
    arrivals: dict[tuple[str, str, str], list[tuple[str, int]]]
    weather: str
    headlines: list[str]
    fallbacks: dict[str, str]

def parse_stops(route_id: str, payload: object) -> list[Stop]: ...
def parse_arrivals(route_id: str, stop_id: str, payload: object) -> list[Arrival]: ...
def parse_weather(payload: object) -> str: ...
def parse_headlines(payload: object) -> list[str]: ...
```

- [ ] **Step 1: Write parser tests from the captured fixtures** for valid data, empty results, missing required fields, unexpected types, and zero-minute arrival values.
- [ ] **Step 2: Run** `python -m unittest -v test_hkfeeds` and verify parser tests fail.
- [ ] **Step 3: Implement the four pure parser functions**. Raise `ValueError` with the provider field name when required data is malformed. Ignore malformed individual optional arrival rows while returning other valid arrivals.
- [ ] **Step 4: Run** `python -m unittest -v test_hkfeeds` and require PASS.

## Task 3: Add asynchronous provider refresh and stale-value retention

**Files:** Modify `hkfeeds.py`, modify `online.py` only for reusable request primitives, and extend `test_hkfeeds.py`.

- [ ] **Step 1: Add a local HTTP test server** that returns each sanitized fixture and counts requests.
- [ ] **Step 2: Write tests** for successful refresh, refresh interval suppression, failed refresh retaining the last good snapshot, timeout, and payload size limits.
- [ ] **Step 3: Implement `HKFeeds(QObject)`** with `QNetworkAccessManager`. Expose `update(config, now) -> FeedSnapshot` and `status(source_id) -> str`. Keep the latest successfully parsed value by source and never erase it on a failed refresh. The GUI combines `FeedSnapshot` with configured reminders and calendar events to create `DailySnapshot`.
- [ ] **Step 4: Run** `QT_QPA_PLATFORM=offscreen python -m unittest -v test_hkfeeds` and require PASS.

## Task 4: Connect route/stop selection and daily snapshots to the app

**Files:** Modify `gui.py`, integrate with `daily_model.py` and `daily_playlist.py`, extend `test_online.py`.

- [ ] **Step 1: Add a GUI test** that choosing a route loads its stop list, allows multiple stop selections, and stores selected direction identifiers.
- [ ] **Step 2: Add a GUI test** that active route-stop-direction choices resolve to arrival lines with destination shorthand and minutes.
- [ ] **Step 3: Add route, stop, and direction selectors** to the daily setup dialog. Populate stop options from `HKFeeds`; retain saved choices if a refresh is unavailable and display a concise status in the dialog.
- [ ] **Step 4: Connect provider snapshots** to the daily page builder by combining arrivals, weather, headlines, and fallbacks with `DailyConfig.reminders` and the calendar event snapshot. Refresh the current local preview/player when the combined snapshot changes. Do not replace the existing generic `Online text` editor.
- [ ] **Step 5: Run** `QT_QPA_PLATFORM=offscreen python -m unittest -v test_hkfeeds test_online test_writer` and require PASS.

## Task 5: Verify integration and document the data sources

**Files:** Modify `README.md` and `docs/superpowers/specs/2026-12-20-live-feed-contracts.md` if source documentation changed during implementation.

- [ ] **Step 1: Document** each configured provider, its data refresh behavior, attribution, fallback behavior, and how to use a custom feed if an official source is unavailable.
- [ ] **Step 2: Run** `QT_QPA_PLATFORM=offscreen python -m unittest -v` and require PASS.
- [ ] **Step 3: Manually verify** using fixture mode that each generated bus, weather, and headline page fits the 144 × 16 renderer and scrolls upward.
