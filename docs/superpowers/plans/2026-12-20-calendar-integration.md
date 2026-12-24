# Calendar Integration Implementation Plan

> **For agentic workers:** Use the executing-plans workflow to implement this plan task by task. Steps use checkbox syntax for tracking.

**Goal:** Let calendar events activate reusable bus-priority rules and optionally display selected event titles, without OAuth.

**Architecture:** Parse `.ics` files and calendar-link responses into normalized read-only events. Match events to user-configured rules by selected calendar and optional keyword, then expose active rules to the daily schedule resolver. Keep source URLs out of portable playlist files and redact them from diagnostics.

**Dependencies:** Implement the `ArrivalSelection`, `PriorityWindow`, and `DailyConfig` interfaces from `2026-12-20-daily-playlist-core.md` first. The calendar parser remains independently testable with synthetic `.ics` fixtures.

**Tech Stack:** Python 3.10+, PySide6 Qt Network, an RFC 5545-compatible calendar parser selected after dependency review, and `unittest`.

## Global Constraints

- No OAuth flow and no calendar write operations.
- Support downloaded `.ics` import and periodic refresh from a user-supplied calendar URL.
- Treat private calendar links as credentials. Store them in local application settings, not in exported playlist JSON, and redact them from logs and status text.
- Calendar failures retain the last successfully parsed event set.
- Event titles appear only when the user selects them for display.
- The current workspace has no Git metadata. Do not initialize a repository. Report that commits cannot be made until repository metadata is restored.

---

## File map

- Create `calendar_feed.py` for event types, `.ics` parsing, calendar matching, and event-to-rule resolution.
- Modify `daily_model.py` to accept active calendar priority selections without importing calendar parser code.
- Modify `gui.py` to configure `.ics` import, calendar-link refresh, matching rules, lead time, and per-event title visibility.
- Modify `display.py` only for portable calendar-rule settings. Secret URLs remain in `QSettings`.
- Create `test_calendar_feed.py` with local fixtures and parser tests.
- Extend `test_writer.py` for calendar-rule persistence and daily schedule interaction.
- Modify `README.md` with setup and privacy guidance.

## Task 1: Select and verify the calendar parser

**Files:** Create `docs/superpowers/specs/2026-12-20-calendar-format.md` and `testdata/calendar/` fixtures.

- [ ] **Step 1: Compare maintained Python RFC 5545 parsers** for recurrence support, Python 3.10 compatibility, licensing, and small dependency footprint. Record the chosen package and version range in `docs/superpowers/specs/2026-12-20-calendar-format.md`.
- [ ] **Step 2: Create fixtures** for a timed event, all-day event, recurring event, cancellation, timezone, and event with a long title. Use synthetic event text only.
- [ ] **Step 3: Add the selected parser dependency** to `requirements.txt` and verify it installs in the existing virtual environment.

## Task 2: Parse calendar events and match rules

**Files:** Create `calendar_feed.py` and `test_calendar_feed.py`.

**Interfaces:**

```python
@dataclass(frozen=True)
class CalendarEvent:
    calendar_id: str
    uid: str
    title: str
    start: datetime
    end: datetime
    all_day: bool

@dataclass
class CalendarRule:
    calendar_ids: list[str]
    keywords: list[str]
    lead_minutes: int
    selections: list[ArrivalSelection]  # imported from daily_model.py

def parse_ics(data: bytes, calendar_id: str, start: datetime, end: datetime) -> list[CalendarEvent]: ...
def matching_rules(events: list[CalendarEvent], rules: list[CalendarRule], now: datetime) -> list[CalendarRule]: ...
```

- [ ] **Step 1: Write tests** for fixture parsing, timezone normalization, all-day boundaries, recurring instances within the requested range, keyword matching without case sensitivity, lead-time activation, and no-match behavior.
- [ ] **Step 2: Run** `python -m unittest -v test_calendar_feed` and verify failure.
- [ ] **Step 3: Implement `parse_ics`** with the selected library. Normalize event times to the app's local timezone. Expand recurring instances only within the requested date range. Ignore cancelled events and reject malformed feeds with a useful `ValueError`.
- [ ] **Step 4: Implement `matching_rules`** so a rule matches only selected calendar IDs and, when keywords are configured, at least one keyword in the event title. For timed events, activate it from `start - lead_minutes` through the event end. For all-day events, activate it for the local calendar date and ignore lead time. Preserve matching event order and priority-window precedence.
- [ ] **Step 5: Run** `python -m unittest -v test_calendar_feed` and require PASS.

## Task 3: Add safe file import and calendar-link refresh

**Files:** Modify `calendar_feed.py`, `gui.py`, and `test_calendar_feed.py`.

- [ ] **Step 1: Add a file-import test** that imports a synthetic `.ics` file and exposes its events to the rule editor.
- [ ] **Step 2: Add a local HTTP test** that verifies calendar-link refresh, refresh interval behavior, last-good retention, and URL redaction.
- [ ] **Step 3: Implement read-only `.ics` import and periodic HTTPS refresh** with the existing Qt network event loop. Use the existing online-feed timeout and response-size limits for network responses.
- [ ] **Step 4: Store calendar URLs in `QSettings`** keyed by a stable local calendar ID. Exclude them from `display.save()` output. Ensure status text contains the host and source label only, never the path or query string.
- [ ] **Step 5: Run** `QT_QPA_PLATFORM=offscreen python -m unittest -v test_calendar_feed` and require PASS.

## Task 4: Configure event rules and title visibility

**Files:** Modify `gui.py`, `daily_model.py`, and `display.py`; extend `test_writer.py`.

- [ ] **Step 1: Add tests** that a matching event activates its configured route-stop-direction selections, a nonmatching event does not, and an event title appears only after its display flag is enabled.
- [ ] **Step 2: Add controls** for selected calendars, optional keywords, a nonnegative lead time, route-stop-direction priority selections, and per-event title visibility.
- [ ] **Step 3: Store reusable rules** in the playlist project. Store only event UID/title visibility metadata needed for selected titles. Keep calendar URLs in local settings.
- [ ] **Step 4: Apply active rules** through the pure daily schedule resolver. When the event set changes, use the existing player refresh action to update pages while preserving the current page when possible.
- [ ] **Step 5: Run** `QT_QPA_PLATFORM=offscreen python -m unittest -v test_calendar_feed test_writer` and require PASS.

## Task 5: Document privacy, operation, and validate

**Files:** Modify `README.md`.

- [ ] **Step 1: Document** file import, calendar-link refresh, rule matching, lead time, title opt-in, stale event behavior, and how to revoke a private calendar link in the calendar provider.
- [ ] **Step 2: Run** `QT_QPA_PLATFORM=offscreen python -m unittest -v` and require PASS.
- [ ] **Step 3: Inspect** a saved project and application settings test fixture. Confirm no private URL appears in project JSON, error text, or logs.
