# Daily Playlist Core Implementation Plan

> **For agentic workers:** Use the executing-plans workflow to implement this plan task by task. Steps use checkbox syntax for tracking.

**Goal:** Add a saved, time-aware daily playlist with configurable bus priorities and readable non-transit pages.

**Architecture:** Keep schedule and selection logic in pure Python modules with deterministic tests. Persist daily settings alongside existing playlists with a versioned JSON migration. Build ordinary `display.Page` objects from the current schedule and live snapshot so the existing renderer and output protocol remain in use.

**Tech Stack:** Python 3.10+, PySide6, Pillow, the existing JSON/gzip project format, and `unittest`.

## Global Constraints

- Preserve Python 3.10+ compatibility and the existing 144 × 16 monochrome renderer.
- Preserve loading of version 1 projects and existing static playlists.
- Keep the design OAuth-free. Calendar ingestion belongs to the separate calendar plan.
- Destination shorthand is uppercase. Three or more words use initials, two words use the first two letters of word one plus the initial of word two, and one word uses its first three letters.
- The Saturday 07:00–08:30 priority takes precedence over the general weekend priority.
- The current workspace has no Git metadata. Do not initialize a repository. Report that commits cannot be made until repository metadata is restored.

---

## File map

- Create `daily_model.py` for schedule configuration, route-stop-direction selections, and pure schedule resolution.
- Create `daily_playlist.py` for converting the active schedule and normalized snapshot into existing `display.Page` objects.
- Create `daily_dialog.py` for the Qt daily setup dialog, keeping schedule controls out of the main window implementation.
- Modify `display.py` to persist the daily configuration and migrate version 1 projects.
- Modify `gui.py` to add a daily setup dialog, feed snapshot updates, and daily preview/play controls.
- Modify `playback.py` to accept refreshed pages without interrupting an in-progress page unnecessarily.
- Create `test_daily.py` for schedule, shorthand, and page construction tests.
- Extend `test_writer.py` and `test_online.py` for persistence, GUI, live refresh, and player replacement behavior.
- Modify `README.md` with setup and operation instructions.

## Task 1: Add the pure schedule model

**Files:** Create `daily_model.py` and `test_daily.py`.

**Interfaces:**

```python
@dataclass(frozen=True)
class ArrivalSelection:
    route_id: str
    stop_id: str
    direction_id: str

@dataclass
class PriorityWindow:
    name: str
    weekdays: list[int]  # Monday is 0, Sunday is 6
    start_minute: int
    end_minute: int
    selections: list[ArrivalSelection]
    suggested_routes: list[str]
    priority: int = 0

@dataclass
class DailyConfig:
    all_day: list[ArrivalSelection]
    windows: list[PriorityWindow]
    greetings: dict[str, str]
    content_order: list[str]
    reminders: list[str]

def active_selections(config: DailyConfig, now: datetime) -> list[ArrivalSelection]: ...
def destination_shorthand(name: str) -> str: ...
def default_daily_config() -> DailyConfig: ...
def validate_config(config: DailyConfig) -> None: ...
```

- [ ] **Step 1: Write failing `unittest` tests** for a matching weekday window, the Saturday-over-weekend precedence, the all-day fallback, default route suggestions, and all three shorthand cases.

```python
from datetime import datetime
import unittest

from daily_model import (
    ArrivalSelection, DailyConfig, PriorityWindow, active_selections,
    default_daily_config, destination_shorthand,
)


class DailyScheduleTests(unittest.TestCase):
    def test_saturday_window_precedes_weekend(self):
        config = DailyConfig(
            all_day=[ArrivalSelection("40P", "stop-a", "outbound")],
            windows=[
                PriorityWindow("weekend", [5, 6], 0, 1440,
                               [ArrivalSelection("35A", "stop-b", "outbound")],
                               ["35A", "31M"], 0),
                PriorityWindow("Saturday morning", [5], 420, 510,
                               [ArrivalSelection("935", "stop-c", "outbound"),
                                ArrivalSelection("31M", "stop-d", "outbound")],
                               ["935", "31M"], 10),
            ],
            greetings={}, content_order=[], reminders=[],
        )
        result = active_selections(config, datetime(2026, 12, 26, 7, 30))
        self.assertEqual(
            [item.route_id for item in result],
            ["935", "31M", "935", "31M", "40P"],
        )

    def test_default_windows_have_the_requested_route_suggestions(self):
        config = default_daily_config()
        self.assertEqual(
            [window.suggested_routes for window in config.windows],
            [["935", "31M"], ["35A", "36B"], ["35A", "31M"]],
        )

    def test_destination_shorthand(self):
        self.assertEqual(destination_shorthand("Kwai Chun Court"), "KCC")
        self.assertEqual(destination_shorthand("Yuen Long"), "YUL")
        self.assertEqual(destination_shorthand("Central"), "CEN")
```

- [ ] **Step 2: Run the focused tests and verify they fail** with missing module or function errors.

Run `python -m unittest -v test_daily`.

- [ ] **Step 3: Implement the dataclasses, validation, `active_selections`, `default_daily_config`, and `destination_shorthand`** in `daily_model.py`. Seed priority templates for Saturday 07:00–08:30 with suggested routes 935 and 31M, weekdays 12:00–14:00 with 35A and 36B, and weekends with 35A and 31M. Leave stop and direction selection to the setup dialog. When windows overlap, use the matching window with the greatest `priority`. Return that window's selections twice at the start of the carousel, followed by all-day selections not already in the window once. This makes the chosen routes more frequent while preserving the remaining all-day rotation. If a matching window has no saved selections yet, return the all-day selections. Reject invalid weekdays, minute bounds, empty identifiers, and start/end values outside `0 <= minute < 1440`.

- [ ] **Step 4: Add boundary tests** for start inclusive, end exclusive, invalid settings, and repeated priority slots, then run `python -m unittest -v test_daily` and require PASS.

## Task 2: Persist the new configuration without breaking projects

**Files:** Modify `display.py`; extend `test_writer.py`.

**Interfaces:** `Playlist.daily` is `DailyConfig | None`. New saves use project version 2. `load()` accepts versions 1 and 2, assigning `None` to `daily` for version 1.

- [ ] **Step 1: Add failing round-trip tests** for a version 2 playlist with selections and windows, and a version 1 fixture that loads as a playlist with `daily is None`.

- [ ] **Step 2: Run** `python -m unittest -v test_writer.WriterTests.test_daily_project_round_trip test_writer.WriterTests.test_load_version_one_project` and verify failure.

- [ ] **Step 3: Add `daily` to `Playlist`, serialize version 2, and validate loaded nested values using the model's validation function.** Keep static playlist fields and compressed `.json.gz` behavior unchanged.

- [ ] **Step 4: Run** `python -m unittest -v test_writer` and require PASS, including existing static project and bitmap round-trip tests.

## Task 3: Build pages from the schedule and normalized data

**Files:** Create `daily_playlist.py`; extend `test_daily.py`.

**Interfaces:**

```python
@dataclass
class DailySnapshot:
    arrivals: dict[tuple[str, str, str], list[tuple[str, int]]]
    weather: str
    headlines: list[str]
    event_titles: list[str]
    fallbacks: dict[str, str]

def build_pages(config: DailyConfig, snapshot: DailySnapshot, now: datetime) -> list[display.Page]: ...
```

- [ ] **Step 1: Write tests** asserting that each selected route-stop-direction gets an arrival page, missing values use the configured last value or fallback, and weather, headline, greeting, reminder, and opted-in event title pages are represented.

- [ ] **Step 2: Run** `python -m unittest -v test_daily` and verify the new page-builder tests fail.

- [ ] **Step 3: Implement `build_pages`** using `display.Page` and `display.Region`. Keep route number, generated destination shorthand, and minutes together in a short scrolling line. Include each direction present in the active selections as a separate page. Use `DailyConfig.greetings`, `DailyConfig.content_order`, and `DailyConfig.reminders`. For an absent live value, use `DailySnapshot.fallbacks`; providers supply their last successful value before this function is called.

- [ ] **Step 4: Add preview assertions** that every generated page renders to a 144 × 16 image using `display.render`, then run `python -m unittest -v test_daily` and require PASS.

## Task 4: Add daily setup and keep playback current

**Files:** Create `daily_dialog.py`; modify `gui.py` and `playback.py`; extend `test_online.py` and `test_writer.py`.

**Interfaces:** `Window.daily_config` is the selected playlist's daily configuration. The GUI sends a `("refresh", pages)` action only when the generated page sequence changes. The player replaces the active page sequence while retaining the current page when its stable page key remains present, otherwise it starts at index zero.

- [ ] **Step 1: Add a player test** that a refresh action preserves the current page and resets elapsed time only when that page is absent from the refreshed sequence.

- [ ] **Step 2: Run** `python -m unittest -v test_writer.WriterTests.test_player_refresh_keeps_current_page` and verify it fails.

- [ ] **Step 3: Implement the refresh action in `Player.step`** using the existing `SimpleQueue`. Do not change output pacing, LuxLite takeover, or sign packet encoding.

- [ ] **Step 4: Add a GUI test** that a daily setup edit persists to the project and that a changed active window sends one refreshed page sequence to the player.

- [ ] **Step 5: Add `DailySetupDialog` to `daily_dialog.py`** with route-stop-direction selections, all-day selections, weekday/time windows, Traditional Chinese greeting text by daypart, and manual reminders. Pass a stop-provider callback into the dialog so its tests can use a deterministic fake provider. Calendar-specific event title controls are covered by the calendar integration plan.

- [ ] **Step 6: Run** `QT_QPA_PLATFORM=offscreen python -m unittest -v test_online test_writer` and require PASS.

## Task 5: Document operation and run the complete suite

**Files:** Modify `README.md`.

- [ ] **Step 1: Document** how to select a route, choose populated stops and directions, configure all-day and time-window selections, import or refresh a calendar, and interpret stale values.
- [ ] **Step 2: Run** `QT_QPA_PLATFORM=offscreen python -m unittest -v` and require PASS.
- [ ] **Step 3: Review** the changed README against the UI labels and verify the sample schedule matches Saturday 07:00–08:30, weekday 12:00–14:00, and weekend priorities.
