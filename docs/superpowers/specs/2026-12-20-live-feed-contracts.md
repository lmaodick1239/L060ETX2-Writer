# Hong Kong Live Feed Contracts

Verified against official DATA.GOV.HK dataset pages, the KMB API specification version 1.05, and live public responses from KMB, HKO, and RTHK on 2026-12-20.

## Bus routes, stops, and ETAs

| Operator | Official source | Verified contract | Refresh guidance |
| --- | --- | --- | --- |
| KMB and Long Win | [DATA.GOV.HK KMB/LWB ETA dataset](https://data.gov.hk/en-data/dataset/hk-td-tis_21-etakmb) | The [API specification v1.05](https://data.etabus.gov.hk/datagovhk/kmb_eta_api_specification.pdf) defines `/route/`, `/stop/`, `/route-stop/{route}/{direction}/{service_type}`, and `/eta/{stop_id}/{route}/{service_type}`. Route catalog `bound` values are `O` and `I`; path direction values are `outbound` and `inbound`. Route-stop data supplies `route`, `bound`, `service_type`, `seq`, and `stop`. ETA supplies `route`, `dir`, `service_type`, destination and ETA. The live ETA response can omit `stop`, which is implicit in the request path. | ETA data every minute. Reference data daily. Route list and stop list updated at 05:00. |
| Citybus | [DATA.GOV.HK Citybus next-bus dataset](https://data.gov.hk/en-data/dataset/ctb-eta-transport-realtime-eta) | Five JSON resources cover company, routes, bus stops, route stop lists, and ETA. Dataset page links the [data dictionary](https://www.citybus.com.hk/datagovhk/bus_eta_data_dictionary.pdf) and [API specification](https://www.citybus.com.hk/datagovhk/bus_eta_spi_specifications.pdf). | ETA data every minute. Reference data updates when adjusted. |

Use the operators' own route, stop, route-stop, and ETA data. Include operator identity in route configuration, because route numbers can overlap between operators. A saved selection uses operator ID, route ID, stop ID, and direction/bound. Display the source destination with the agreed shorthand rule. Follow temporary diversion notices from the operators' websites because the dataset warns route service may be diverted.

## Weather

- Provider: [Hong Kong Observatory open data](https://www.hko.gov.hk/en/abouthko/opendata_intro.htm).
- Current conditions endpoint: `https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=rhrread&lang=en`.
- The implementation shows current temperature and humidity when present. It checks `updateTime` and labels readings older than 90 minutes as stale.
- Refresh on the provider's documented cadence and retain the last successful report after errors.

## RTHK headlines

- Provider: [RTHK News RSS catalog](https://news.rthk.hk/rthk/en/rss). The implementation uses its English local-news feed at `https://rthk9.rthk.hk/rthk/news/rss/e_expressnews_elocal.xml` over HTTPS. The catalog URL redirects to an HTTP mirror, so use the secure mirror hostname directly.
- Parse RSS/XML, show titles only, and discard markup from titles. Refresh no more frequently than once every five minutes and retain the last successfully parsed titles after errors.

## Fixture policy and limits

- Parser tests use compact representative responses in `test_daily_feeds.py`, and stay offline. Full time-sensitive snapshots are not committed.
- Use the existing eight-second Qt transfer timeout and 256 KiB response limit for requests.
- Do not send route selection, calendar details, or reminders to any provider. Queries are limited to the public route/stop identifiers needed for ETA retrieval.
- Show source attribution in the application help and README.

## Evidence limits

The KMB route-stop endpoint and route-specific ETA endpoint were queried live for route 35A. One ETA response omitted the `stop` field and included a past ETA, so the parser treats the request path as stop identity and drops estimates earlier than the local clock. HKO's documented `rhrread` endpoint was queried live and returned `temperature.data`, `humidity.data`, and `updateTime`. The RTHK local English RSS feed was queried live and returned RSS 2.0 item titles. Parser unit tests use compact local examples. They do not make network requests.
