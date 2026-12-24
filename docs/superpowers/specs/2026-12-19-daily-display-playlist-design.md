# Daily Display Playlist Design

## Goal

Create a readable, time-aware daily playlist for the L060ETX2 144 × 16 monochrome sign. The playlist should make bus arrivals useful throughout the day, prioritize selected routes at relevant times, and add brief household information and personality between arrival pages.

## Recommended experience

Use a transit-led carousel. It cycles through compact pages with upward scrolling text. Bus pages become more frequent during configured priority windows. Weather, headlines, greetings, reminders, and selected calendar event titles fill the rest of the loop.

Each bus arrival is associated with a configured route, stop, and direction. The user chooses a route, selects one or more stops from the route's populated stop list, and chooses which directions to show. Both directions can appear as separate arrivals. The user controls which route-stop-direction combinations appear in the all-day rotation and which are prioritized in each schedule window.

English destination shorthand is generated as follows:

- Three or more words use the initial of each word, such as “Kwai Chun Court” becoming **KCC**.
- Two words use the first two letters of the first word and the initial of the second, such as “Yuen Long” becoming **YUL**.
- One word uses its first three letters, such as “Central” becoming **CEN**.
- Results are uppercase. Route numbers remain unchanged.

## Schedule

The initial priority windows are:

| Days and time | Priority routes and stops |
| --- | --- |
| Saturday, 07:00–08:30 | 935 at Kwai Chun Court and 31M at a user-selected stop |
| Monday–Friday, 12:00–14:00 | 35A and 36B at user-selected stops |
| Weekends | 35A and 31M at user-selected stops |

The Saturday morning window takes precedence over the general weekend priority. Other periods use the configured all-day bus rotation alongside the other playlist pages. Users can configure the route-stop-direction combinations shown in each window.

Date-specific changes can be driven by selected calendar events. Users can create reusable rules that match selected calendars and optional keywords, then associate each rule with bus-priority combinations. The event time can activate the rule using a configurable lead time. A particular event can be adjusted separately. Showing an event title is opt-in for each event.

## Other playlist content

- Warm, time-based greetings in Traditional Chinese.
- Weather from the Hong Kong Observatory.
- Short headline titles from RTHK or a comparable source.
- Short reminders entered by the user.
- The last successful feed value remains visible when a refresh fails.

Calendar support includes importing a downloaded `.ics` file and periodically refreshing from a calendar link. It uses read-only calendar data and requires no OAuth flow. A private calendar link can grant access to calendar contents to anyone who has it, so it must be handled as a secret. The design should avoid exposing it in logs or generated playlist text.

## Data flow

1. The user configures routes, stops, directions, all-day visibility, and time-window priorities.
2. A local feed adapter retrieves bus arrivals, HKO weather, RTHK headlines, and calendar data in a format the playlist app can consume.
3. Calendar rules determine temporary bus-priority settings and optionally expose a selected event title.
4. The playlist selects the current page based on the schedule and configured rotation.
5. The existing renderer scrolls text upward and retains the most recent successful value for a failed live feed.

## Failure handling

The playlist keeps the last successful value when a feed refresh fails. If no successful value exists yet, it uses a configured fallback for that content source. Calendar import or refresh errors should leave the previously loaded events available until a later successful update. The interface should identify stale or unavailable data without putting long error messages on the sign.

## Scope and open integration checks

This design covers the playlist experience and the required feed connections. It does not select specific transit, HKO, or RTHK endpoints. Before implementation, confirm suitable data sources, their update terms and formats, stop-population data, and whether the existing app's generic HTTP/JSON feed support can consume them directly or needs a local adapter.

The user named Shek Chun House for 35A and 40P, Shek Lei Tai Loong Street for 36B and 935, and Shek Lei Community Complex for 31M. Kwai Chun Court is an additional desired stop for 935. These should be offered as initial stop suggestions after confirming exact operator stop IDs and routes against official route-stop data. The exact stop for 31M, weekday stops for 35A and 36B, weekend stops for 35A and 31M, the all-day route-stop-direction selections, and event-rule keywords remain user-configurable. Reminder text is assumed to be entered manually because no reminder service was selected.

## Validation

- Verify stop selection populates valid stops for a chosen route and allows direction selection.
- Verify the shorthand rules against one-, two-, and three-word destinations.
- Verify weekday, Saturday, weekend, and date-specific priority windows, including the Saturday-over-weekend precedence.
- Verify calendar `.ics` import and link refresh, keyword rules, configurable lead time, per-event adjustments, and opt-in title display.
- Verify that feed failures retain the last successful value and that a first-load failure uses a fallback.
- Preview all page types at 144 × 16 and confirm scrolling text remains legible.
