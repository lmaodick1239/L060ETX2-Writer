"""Offline Traditional Chinese lunar date and 24 solar terms (1900-2100).

All calculations are evaluated in Hong Kong Time (UTC+8) with no external
dependencies or network requests.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import math

HKT = timezone(timedelta(hours=8))

# Bit-packed lunar year table for 1900-2100 (201 entries).
# Bits 0..3: leap month number (0 if no leap month).
# Bits 4..15: month sizes for months 12..1 (1 = 30 days, 0 = 29 days).
# Bit 16: leap month size (1 = 30 days, 0 = 29 days).
_LUNAR_INFO = (
    0x04BD8, 0x04AE0, 0x0A570, 0x054D5, 0x0D260, 0x0D950, 0x16554, 0x056A0, 0x09AD0, 0x055D2,
    0x04AE0, 0x0A5B6, 0x0A4D0, 0x0D250, 0x1D255, 0x0B540, 0x0D6A0, 0x0ADA2, 0x095B0, 0x14977,
    0x04970, 0x0A4B0, 0x0B4B5, 0x06A50, 0x06D40, 0x1AB54, 0x02B60, 0x09570, 0x052F2, 0x04970,
    0x06566, 0x0D4A0, 0x0EA50, 0x06E95, 0x05AD0, 0x02B60, 0x186E3, 0x092E0, 0x1C8D7, 0x0C950,
    0x0D4A0, 0x1D8A6, 0x0B550, 0x056A0, 0x1A5B4, 0x025D0, 0x092D0, 0x0D2B2, 0x0A950, 0x0B557,
    0x06CA0, 0x0B550, 0x15355, 0x04DA0, 0x0A5B0, 0x14573, 0x052B0, 0x0A9A8, 0x0E950, 0x06AA0,
    0x0AEA6, 0x0AB50, 0x04B60, 0x0AAE4, 0x0A570, 0x05260, 0x0F263, 0x0D950, 0x05B57, 0x056A0,
    0x096D0, 0x04DD5, 0x04AD0, 0x0A4D0, 0x0D4D4, 0x0D250, 0x0D558, 0x0B540, 0x0B6A0, 0x195A6,
    0x095B0, 0x049B0, 0x0A974, 0x0A4B0, 0x0B27A, 0x06A50, 0x06D40, 0x0AF46, 0x0AB60, 0x09570,
    0x04AF5, 0x04970, 0x064B0, 0x074A3, 0x0EA50, 0x06B58, 0x055C0, 0x0AB60, 0x096D5, 0x092E0,
    0x0C960, 0x0D954, 0x0D4A0, 0x0DA50, 0x07552, 0x056A0, 0x0ABB7, 0x025D0, 0x092D0, 0x0CAB5,
    0x0A950, 0x0B4A0, 0x0BAA4, 0x0AD50, 0x055D9, 0x04BA0, 0x0A5B0, 0x15176, 0x052B0, 0x0A930,
    0x07954, 0x06AA0, 0x0AD50, 0x05B52, 0x04B60, 0x0A6E6, 0x0A4E0, 0x0D260, 0x0EA65, 0x0D530,
    0x05AA0, 0x076A3, 0x096D0, 0x04AFB, 0x04AD0, 0x0A4D0, 0x1D0B6, 0x0D250, 0x0D520, 0x0DD45,
    0x0B5A0, 0x056D0, 0x055B2, 0x049B0, 0x0A577, 0x0A4B0, 0x0AA50, 0x1B255, 0x06D20, 0x0ADA0,
    0x14B63, 0x09370, 0x049F8, 0x04970, 0x064B0, 0x168A6, 0x0EA50, 0x06B20, 0x1A6C4, 0x0AAE0,
    0x0A2E0, 0x0D2E3, 0x0C960, 0x0D557, 0x0D4A0, 0x0DA50, 0x05D55, 0x056A0, 0x0A6D0, 0x055D4,
    0x052D0, 0x0A9B8, 0x0A950, 0x0B4A0, 0x0B6A6, 0x0AD50, 0x055A0, 0x0ABA4, 0x0A5B0, 0x052B0,
    0x0B273, 0x06930, 0x07337, 0x06AA0, 0x0AD50, 0x14B55, 0x04B60, 0x0A570, 0x054E4, 0x0D160,
    0x0E968, 0x0D520, 0x0DAA0, 0x16AA6, 0x056D0, 0x04AE0, 0x0A9D4, 0x0A2D0, 0x0D150, 0x0F252,
    0x0D520,
)

_LUNAR_BASE = date(1900, 1, 31)  # 1900-01-31 is lunar 1900-01-01.

_MONTH_NAMES_TC = (
    "", "正月", "二月", "三月", "四月", "五月", "六月",
    "七月", "八月", "九月", "十月", "十一月", "十二月",
)
_DAY_NAMES_TC = (
    "",
    "初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
    "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
    "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十",
)

# 24 solar terms ordered by ecliptic longitude starting at 285° (小寒).
_SOLAR_TERMS_TC = (
    "小寒", "大寒", "立春", "雨水", "驚蟄", "春分",
    "清明", "穀雨", "立夏", "小滿", "芒種", "夏至",
    "小暑", "大暑", "立秋", "處暑", "白露", "秋分",
    "寒露", "霜降", "立冬", "小雪", "大雪", "冬至",
)
_SOLAR_TERMS_EN = (
    "Minor Cold", "Major Cold", "Start of Spring", "Rain Water",
    "Awakening", "Spring Equinox", "Qingming", "Grain Rain",
    "Start of Summer", "Grain Full", "Grain in Ear", "Summer Solstice",
    "Minor Heat", "Major Heat", "Start of Autumn", "End of Heat",
    "White Dew", "Autumn Equinox", "Cold Dew", "Frost Descent",
    "Start of Winter", "Minor Snow", "Major Snow", "Winter Solstice",
)

@dataclass(frozen=True)
class LunarDate:
    year: int
    month: int
    day: int
    is_leap: bool
    solar_term_tc: str = ""
    solar_term_en: str = ""


def _leap_month(year: int) -> int:
    return _LUNAR_INFO[year - 1900] & 0xF


def _leap_days(year: int) -> int:
    if _leap_month(year):
        return 30 if (_LUNAR_INFO[year - 1900] & 0x10000) else 29
    return 0


def _month_days(year: int, month: int) -> int:
    return 30 if (_LUNAR_INFO[year - 1900] & (0x10000 >> month)) else 29


def _year_days(year: int) -> int:
    info = _LUNAR_INFO[year - 1900]
    total = 348
    mask = 0x8000
    while mask > 0x8:
        if info & mask:
            total += 1
        mask >>= 1
    return total + _leap_days(year)


def _sun_longitude_deg(dt_utc: datetime) -> float:
    """Apparent geocentric solar ecliptic longitude in degrees (Meeus Ch. 25)."""
    year, month = dt_utc.year, dt_utc.month
    day = (dt_utc.day
           + (dt_utc.hour + (dt_utc.minute + dt_utc.second / 60.0) / 60.0) / 24.0)
    if month <= 2:
        year -= 1
        month += 12
    century = year // 100
    gregorian = 2 - century + century // 4
    jd = int(365.25 * (year + 4716)) + int(30.6001 * (month + 1)) + day + gregorian - 1524.5
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + 36000.76983 * t + 0.0003032 * t * t) % 360.0
    m_rad = math.radians(357.52911 + 35999.05029 * t - 0.0001537 * t * t)
    center = ((1.914602 - 0.004817 * t - 0.000014 * t * t) * math.sin(m_rad)
              + (0.019993 - 0.000101 * t) * math.sin(2.0 * m_rad)
              + 0.000289 * math.sin(3.0 * m_rad))
    omega = math.radians(125.04 - 1934.136 * t)
    return (l0 + center - 0.00569 - 0.00478 * math.sin(omega)) % 360.0


def _solar_term_date(year: int, term_index: int) -> date:
    """Return the Hong Kong calendar date of solar term `term_index` (0=小寒..23=冬至)."""
    target_lon = (285.0 + 15.0 * term_index) % 360.0
    dt_utc = datetime(year, 1, 5, 0, 0, tzinfo=timezone.utc) + timedelta(days=term_index * 15.22)
    for _ in range(12):
        diff = (target_lon - _sun_longitude_deg(dt_utc) + 180.0) % 360.0 - 180.0
        dt_utc += timedelta(days=diff / 0.9856474)
    return dt_utc.astimezone(HKT).date()


def solar_term_for_date(target: date) -> tuple[str, str]:
    """Return (tc_name, en_name) if `target` is one of the 24 solar terms in HKT."""
    if not 1900 <= target.year <= 2100:
        return ("", "")
    # Solar terms are strictly ordered within each Gregorian year; rough month window is ±2 terms.
    start = max(0, (target.month - 1) * 2 - 1)
    end = min(24, (target.month - 1) * 2 + 3)
    for idx in range(start, end):
        if _solar_term_date(target.year, idx) == target:
            return (_SOLAR_TERMS_TC[idx], _SOLAR_TERMS_EN[idx])
    return ("", "")


def solar_to_lunar(target: date) -> LunarDate | None:
    """Convert a Gregorian date (HKT) in 1900-2100 to a LunarDate."""
    if not 1900 <= target.year <= 2100:
        return None
    offset = (target - _LUNAR_BASE).days
    if offset < 0:
        return None

    year = 1900
    while year <= 2100:
        days_in_year = _year_days(year)
        if offset < days_in_year:
            break
        offset -= days_in_year
        year += 1
    if year > 2100:
        return None

    leap = _leap_month(year)
    is_leap = False
    month = 1
    while month <= 12:
        days_in_month = _leap_days(year) if is_leap else _month_days(year, month)
        if offset < days_in_month:
            break
        offset -= days_in_month

        if is_leap:
            is_leap = False
            month += 1
        elif leap > 0 and month == leap:
            is_leap = True
        else:
            month += 1

    day = offset + 1
    term_tc, term_en = solar_term_for_date(target)
    return LunarDate(
        year=year,
        month=month,
        day=day,
        is_leap=is_leap,
        solar_term_tc=term_tc,
        solar_term_en=term_en,
    )


def format_lunar_text(now: datetime, *, lang: str = "tc", solar_term_only: bool = False,
                      include_prefix: bool = True) -> str:
    """Format a compact 144x16-friendly lunar date / solar term string."""
    hkt_date = now.astimezone(HKT).date() if now.tzinfo is not None else now.date()
    info = solar_to_lunar(hkt_date)
    if info is None:
        return ""
    if solar_term_only and not info.solar_term_tc:
        return ""
    prefix = "閏" if info.is_leap else ""
    label = "農曆" if include_prefix else ""
    base = f"{label}{prefix}{_MONTH_NAMES_TC[info.month]}{_DAY_NAMES_TC[info.day]}"
    if info.solar_term_tc:
        if lang == "en":
            return f"{base}  {info.solar_term_en}"
        return f"{base}  {info.solar_term_tc}"
    return base
