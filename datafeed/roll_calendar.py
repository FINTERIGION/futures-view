"""Calendar-spread roll: map trading dates to the executable contract.

Venue-agnostic. The calendar is derived from each product's registered
``main_months`` (see ``datafeed.products.roll_rule``) rather than hard-coded:
a contract is rolled out of on the **first calendar day of the month
``lead_months`` before its delivery month**, so the position always sits in
the nearest main contract that has not yet reached its roll date.

With the registry default -- main months (1, 5, 9), one month of lead -- that
reproduces the usual schedule:
  Dec / Jan / Feb / Mar  ->  May contract (Dec uses next year's May)
  Apr / May / Jun / Jul  ->  September contract (same year)
  Aug / Sep / Oct / Nov  ->  next year's January contract

A product off that cycle just declares its own months; nothing here changes.

Contract codes are resolved from ``data/{symbol}.csv``, not constructed by
hand. Both suffix forms are accepted: 4-digit YYMM, which SHFE and DCE always
use and CZCE uses in its files (RB2601 / C2601 / FG2505), and the 3-digit YMM
short form CZCE prints on its own site (SA509).
"""

from __future__ import annotations

import logging
import re
from typing import Dict, Hashable, Iterable, Optional, Tuple

import pandas as pd

from .products import (
    DEFAULT_MAIN_MONTHS,
    DEFAULT_ROLL_LEAD_MONTHS,
    normalize_main_months,
)

logger = logging.getLogger(__name__)

Expiry = Tuple[int, int]  # (year, month)

ROLL_MODES = ('calendar', 'oi')

_CONTRACT_RE = re.compile(r'^[A-Za-z]+(\d+)$')


def normalize_roll_mode(mode: Optional[str]) -> str:
    """Validate and normalize a roll mode selector (``'calendar'`` or ``'oi'``)."""
    if mode is None:
        return 'calendar'
    norm = str(mode).strip().lower()
    if not norm:
        return 'calendar'
    if norm not in ROLL_MODES:
        raise ValueError(f"Unsupported roll_mode {mode!r}; expected one of {ROLL_MODES}")
    return norm


def normalize_contract_code(code) -> str:
    """Strip whitespace so exchange codes match feed names."""
    return str(code).strip().replace(' ', '')


def roll_date(expiry: Expiry, lead_months: int = DEFAULT_ROLL_LEAD_MONTHS):
    """First calendar day of the month ``lead_months`` ahead of delivery.

    This is the day the contract is rolled *out of*: with a one-month lead a
    05 contract is dropped on April 1st, not held into the delivery month.
    """
    year, month = int(expiry[0]), int(expiry[1])
    start = pd.Timestamp(year=year, month=month, day=1)
    return start - pd.DateOffset(months=int(lead_months))


def target_expiry(
    dt,
    main_months: Iterable[int] = DEFAULT_MAIN_MONTHS,
    lead_months: int = DEFAULT_ROLL_LEAD_MONTHS,
) -> Expiry:
    """Return the (year, month) of the contract that should be traded on ``dt``.

    The nearest main-month delivery whose roll date is still ahead of ``dt``.
    Roll dates rise with the delivery month, so the first candidate that
    clears ``dt`` is the closest one.
    """
    ts = pd.Timestamp(dt).normalize()
    months = normalize_main_months(main_months)
    lead = int(lead_months)
    # ``roll_date`` subtracts ``lead`` months from the delivery month, so a
    # longer lead pushes the needed delivery year further into the future.
    first_year = int(ts.year)
    last_year = int(ts.year) + lead // 12 + 3
    for year in range(first_year, last_year):
        for month in months:
            if roll_date((year, month), lead) > ts:
                return year, month
    raise ValueError(
        f'No contract found for {ts.date()} with main_months={months} '
        f'and lead_months={lead}'
    )


def parse_contract_expiry(code, asof) -> Optional[Expiry]:
    """Parse a contract code into (expiry_year, expiry_month).

    4-digit suffixes are YYMM (SA2505, RB2601, C2601 -> 2025-05 / 2026-01).
    3-digit suffixes are the CZCE short form, YMM (SA509 -> year ending in 5,
    month 09), disambiguated with ``asof`` so the expiry is not already past.
    """
    code = normalize_contract_code(code)
    match = _CONTRACT_RE.match(code)
    if not match:
        return None

    digits = match.group(1)
    asof = pd.Timestamp(asof).normalize()

    if len(digits) >= 4:
        yy = int(digits[-4:-2])
        month = int(digits[-2:])
        if not 1 <= month <= 12:
            return None
        return 2000 + yy, month

    if len(digits) == 3:
        year_digit = int(digits[0])
        month = int(digits[1:])
        if not 1 <= month <= 12:
            return None
        best: Optional[pd.Timestamp] = None
        best_exp: Optional[Expiry] = None
        for year in range(int(asof.year) - 2, int(asof.year) + 12):
            if year % 10 != year_digit:
                continue
            exp = pd.Timestamp(year=year, month=month, day=1)
            month_end = exp + pd.offsets.MonthEnd(0)
            if month_end < asof:
                continue
            if best is None or exp < best:
                best = exp
                best_exp = (year, month)
        return best_exp

    return None


def annotate_expiries(contracts_df: pd.DataFrame) -> pd.DataFrame:
    """Add an ``expiry`` column parsed with each row's own date as ``asof``.

    The CZCE 3-digit short form wraps every 10 years (FG501 is both 2015-01
    and 2025-01); 4-digit codes do not, so this only bites on CZCE.
    Expiry must be parsed per print date, not from the code's first-ever bar.
    """
    df = contracts_df.copy()
    df['date'] = pd.to_datetime(df['date']).dt.normalize()
    df['contract'] = df['contract'].map(normalize_contract_code)
    df = df.dropna(subset=['date', 'contract'])
    df['expiry'] = [
        parse_contract_expiry(code, dt)
        for code, dt in zip(df['contract'], df['date'])
    ]
    return df.dropna(subset=['expiry'])


def colliding_codes(df: pd.DataFrame, start, end) -> set:
    """Codes that map to more than one expiry inside ``[start, end]``."""
    start = pd.Timestamp(start).normalize()
    end = pd.Timestamp(end).normalize()
    window = df[(df['date'] >= start) & (df['date'] <= end)]
    if window.empty or 'expiry' not in window.columns:
        return set()
    counts = window.groupby('contract')['expiry'].nunique()
    return set(counts[counts > 1].index)


def contract_feed_name(code: str, expiry: Expiry, colliding: set) -> str:
    """Unique feed name; suffix YYYYMM when a 3-digit CZCE code is reused."""
    if code in colliding:
        year, month = expiry
        return f'{code}_{year}{month:02d}'
    return code


def build_date_contract_map(
    trading_index: Iterable,
    contracts_df: pd.DataFrame,
    warn: bool = True,
    listed_from=None,
    main_months: Iterable[int] = DEFAULT_MAIN_MONTHS,
    lead_months: int = DEFAULT_ROLL_LEAD_MONTHS,
) -> Dict[Hashable, str]:
    """Map each trading date to the calendar contract feed name.

    ``contracts_df`` must contain ``date`` and ``contract`` columns.
    Expiry is parsed per row so 3-digit codes that wrap every decade
    (FG501 in 2015 vs 2025) resolve independently.

    ``main_months`` / ``lead_months`` come from the product registry
    (``datafeed.products.roll_rule``) and decide which delivery month is
    active on each date.

    If the target main contract has no row on ``dt`` (for example right after
    a product lists before its nearest cycle month exists, or on a dark day),
    this falls back to the **next nearest available main contract** on that
    date (``expiry[1] in main_months`` and ``expiry > target``). Only when no
    such later main contract prints on ``dt`` is the date left unmapped (not
    tradable), with a warning logged once per target expiry.
    Dates before ``listed_from`` (product listing) are skipped.
    """
    months = normalize_main_months(main_months)
    months_set = set(months)
    lead = int(lead_months)
    if contracts_df.empty:
        raise ValueError("contracts_df is empty; cannot build a roll calendar")

    index = pd.DatetimeIndex(pd.to_datetime(list(trading_index))).normalize()
    df = annotate_expiries(contracts_df)
    if df.empty:
        raise ValueError("contracts_df has no parsable contract expiries")

    colliding = colliding_codes(df, index.min(), index.max()) if len(index) else set()
    listed = (
        pd.Timestamp(listed_from).normalize() if listed_from is not None else None
    )

    avail_by_date: Dict[Hashable, Dict[Expiry, str]] = {}
    for expiry, code, dt in zip(df['expiry'], df['contract'], df['date']):
        if expiry[1] not in months_set:
            continue
        name = contract_feed_name(code, expiry, colliding)
        avail_by_date.setdefault(dt, {}).setdefault(expiry, name)

    mapping: Dict[Hashable, str] = {}
    warned_expiries = set()
    fallback_logged = set()

    for dt in index:
        if listed is not None and dt < listed:
            continue
        expiry = target_expiry(dt, months, lead)
        day_map = avail_by_date.get(dt)

        code = None
        chosen_expiry = None
        if day_map:
            if expiry in day_map:
                chosen_expiry = expiry
                code = day_map[expiry]
            else:
                later = [exp for exp in day_map if exp > expiry]
                if later:
                    chosen_expiry = min(later)
                    code = day_map[chosen_expiry]

        if code is None:
            if warn and expiry not in warned_expiries:
                logger.warning(
                    "%s: no print for %s-%02d or any later main contract, skipping session",
                    dt.date(), expiry[0], expiry[1],
                )
                warned_expiries.add(expiry)
            continue

        if chosen_expiry != expiry and warn and (expiry, chosen_expiry) not in fallback_logged:
            logger.info(
                "%s: no print for %s-%02d, mapped to next main contract %s (%s-%02d)",
                dt.date(), expiry[0], expiry[1], code, chosen_expiry[0], chosen_expiry[1],
            )
            fallback_logged.add((expiry, chosen_expiry))

        mapping[dt] = code

    return mapping


def build_oi_contract_map(
    trading_index: Iterable,
    contracts_df: pd.DataFrame,
    *,
    warn: bool = True,
    listed_from=None,
    main_months: Iterable[int] = DEFAULT_MAIN_MONTHS,
    lead_months: int = DEFAULT_ROLL_LEAD_MONTHS,
    confirm_days: int = 2,
    return_pending: bool = False,
):
    """Map each trading date to the OI-dominant main contract (strictly causal).

    Rules:
      1. Forward-only & monotonic across ``main_months``: once rolled onto a
         later contract, never ping-pongs back to an earlier expiry.
      2. Hard calendar deadline: if ``roll_date(cur_exp, lead_months) <= dt``,
         rolls immediately on ``dt`` to the highest-OI valid main contract so a
         position is never carried into delivery month.
      3. Strictly causal OI overtake: when a strictly later valid main contract
         holds higher ``oi`` than the active contract (with positive ``volume``)
         for ``confirm_days`` consecutive sessions ending at day ``t``'s close,
         the switch takes effect at day ``t+1``'s OPEN — day ``t`` itself never
         looks ahead at day ``t``'s close OI.
      4. When ``return_pending=True``, returns ``(mapping, pending_roll)``, where
         ``pending_roll`` is ``{'from_contract': ..., 'to_contract': ...}`` if
         an OI overtake finished confirming on the final session of
         ``trading_index`` (else ``None``).
    """
    months = normalize_main_months(main_months)
    months_set = set(months)
    lead = int(lead_months)
    req_days = max(1, int(confirm_days))
    if contracts_df.empty:
        raise ValueError("contracts_df is empty; cannot build an OI roll calendar")

    index = pd.DatetimeIndex(pd.to_datetime(list(trading_index))).normalize()
    df = annotate_expiries(contracts_df)
    if df.empty:
        raise ValueError("contracts_df has no parsable contract expiries")

    colliding = colliding_codes(df, index.min(), index.max()) if len(index) else set()
    listed = pd.Timestamp(listed_from).normalize() if listed_from is not None else None

    oi_vals = (
        pd.to_numeric(df['oi'], errors='coerce').fillna(0.0)
        if 'oi' in df.columns
        else pd.Series(0.0, index=df.index)
    )
    vol_vals = (
        pd.to_numeric(df['volume'], errors='coerce').fillna(0.0)
        if 'volume' in df.columns
        else pd.Series(0.0, index=df.index)
    )

    avail_by_date: Dict[Hashable, Dict[Expiry, Tuple[str, float, float]]] = {}
    last_seen: Dict[Expiry, pd.Timestamp] = {}
    for expiry, code, dt, oi, vol in zip(
        df['expiry'], df['contract'], df['date'], oi_vals, vol_vals,
    ):
        if expiry[1] not in months_set:
            continue
        name = contract_feed_name(code, expiry, colliding)
        day_dict = avail_by_date.setdefault(dt, {})
        prev = day_dict.get(expiry)
        if prev is None or oi > prev[1]:
            day_dict[expiry] = (name, float(oi), float(vol))
        seen = last_seen.get(expiry)
        if seen is None or dt > seen:
            last_seen[expiry] = dt

    def _pick_best(day_map: Dict[Expiry, Tuple[str, float, float]], candidates: list) -> Expiry:
        if any(day_map[e][1] > 0 for e in candidates):
            return max(candidates, key=lambda e: (day_map[e][1], -e[0], -e[1]))
        return min(candidates)

    mapping: Dict[Hashable, str] = {}
    cur_exp: Optional[Expiry] = None
    cur_code: Optional[str] = None
    scheduled_next: Optional[Tuple[Expiry, str]] = None
    streak_exp: Optional[Expiry] = None
    streak_count = 0
    warned_expiries = set()

    for dt in index:
        if listed is not None and dt < listed:
            continue
        day_map = avail_by_date.get(dt)
        cal_exp = target_expiry(dt, months, lead)

        if not day_map:
            if warn and cal_exp not in warned_expiries:
                logger.warning(
                    "%s: no print for %s-%02d or any later main contract, skipping session",
                    dt.date(), cal_exp[0], cal_exp[1],
                )
                warned_expiries.add(cal_exp)
            continue

        valid_exps = sorted(exp for exp in day_map if exp >= cal_exp)
        if not valid_exps:
            if warn and cal_exp not in warned_expiries:
                logger.warning(
                    "%s: no print for %s-%02d or any later main contract, skipping session",
                    dt.date(), cal_exp[0], cal_exp[1],
                )
                warned_expiries.add(cal_exp)
            continue

        # 1. Apply any causal OI switch confirmed by a previous session's close.
        if scheduled_next is not None:
            nxt_exp, _ = scheduled_next
            if nxt_exp in day_map and nxt_exp >= cal_exp:
                cur_exp = nxt_exp
                cur_code = day_map[nxt_exp][0]
                scheduled_next = None
                streak_exp = None
                streak_count = 0

        # 2. Initialize, enforce hard calendar deadline, or advance past finished contract.
        if cur_exp is None:
            cur_exp = _pick_best(day_map, valid_exps)
            cur_code = day_map[cur_exp][0]
        elif cur_exp < cal_exp:
            later_valid = [e for e in valid_exps if e > cur_exp]
            cur_exp = _pick_best(day_map, later_valid or valid_exps)
            cur_code = day_map[cur_exp][0]
            scheduled_next = None
            streak_exp = None
            streak_count = 0
        elif cur_exp not in day_map:
            if last_seen.get(cur_exp, dt) < dt:
                later_valid = [e for e in valid_exps if e > cur_exp]
                if not later_valid:
                    continue
                cur_exp = _pick_best(day_map, later_valid)
                cur_code = day_map[cur_exp][0]
                scheduled_next = None
                streak_exp = None
                streak_count = 0
            else:
                # Active contract is still alive, simply dark today.
                continue
        else:
            cur_code = day_map[cur_exp][0]

        mapping[dt] = cur_code

        # 3. End-of-day causal OI overtake detection for NEXT session.
        cur_oi = day_map[cur_exp][1]
        challengers = [
            e for e in valid_exps
            if e > cur_exp and day_map[e][1] > cur_oi and day_map[e][2] > 0
        ]
        if challengers:
            best_ch = max(challengers, key=lambda e: (day_map[e][1], -e[0], -e[1]))
            if best_ch == streak_exp:
                streak_count += 1
            else:
                streak_exp = best_ch
                streak_count = 1
            if streak_count >= req_days:
                scheduled_next = (best_ch, day_map[best_ch][0])
        else:
            streak_exp = None
            streak_count = 0

    pending_after_last = None
    if scheduled_next is not None and cur_code is not None and scheduled_next[1] != cur_code:
        pending_after_last = {
            'from_contract': cur_code,
            'to_contract': scheduled_next[1],
        }
    if return_pending:
        return mapping, pending_after_last
    return mapping


def mapping_as_dates(mapping: Dict[Hashable, str]) -> Dict:
    """Convert Timestamp keys to ``datetime.date`` for strategy params."""
    return {pd.Timestamp(k).date(): v for k, v in mapping.items()}
