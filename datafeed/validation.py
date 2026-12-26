"""Cross-exchange calendar consistency and market-data integrity validation.

All four Chinese commodity futures exchanges (SHFE, DCE, CZCE, GFEX) share the
exact same CSRC national holiday schedule. When one venue silently drops a real
trading day (for example, DCE or SHFE recording a transient empty response into
``cache/{EXCHANGE}/_calendar.json``'s ``no_data`` list), comparing each venue's
dates against its peers immediately exposes the hole.

This module provides:
- :func:`validate_dataset`: checks cross-exchange calendar gaps, trailing lag,
  poisoned ``_calendar.json`` entries, OHLC bar invariants, raw-vs-weighted
  consistency, stale cache keys, and corrupt cache files.
- :func:`purge_poisoned_calendar`: removes peer-confirmed trading dates from
  ``cache/{SHFE,DCE}/_calendar.json`` so the next normal incremental update
  re-fetches them cleanly without ``--force``.
- :func:`format_validation_report`: renders a concise human-readable summary
  for the CLI.
"""

from __future__ import annotations

import csv
import gzip
import json
import math
import os
import re
import zipfile
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .products import get_product, list_products, require_products
from .sources import (
    _DAILY_CACHE_SPECS,
    _GFEX_MIN_BYTES,
    _ISO_DATE_RE,
    _MIN_GZIP_BYTES,
    _atomic_path,
    _calendar_lock,
    _is_valid_czce_file,
)

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA_DIR = os.path.join(ROOT_DIR, 'data')
DEFAULT_CACHE_DIR = os.path.join(ROOT_DIR, 'cache')

_MAX_ISSUES_PER_PRODUCT = 20
_CZCE_FILE_RE = re.compile(r'^[A-Z]+\d{4}\.txt$')
_GFEX_FILE_RE = re.compile(r'^ALLFUTURES\d{4}_CSV\.zip$')


def _read_weighted_dates_and_check_ohlc(
    path: str,
) -> Tuple[List[str], List[str]]:
    """Read a ``{SYM}_weighted.csv`` once, returning ``(dates, ohlc_issues)``."""
    dates: List[str] = []
    issues: List[str] = []
    seen: Set[str] = set()
    prev_date = ''

    def _add(msg: str) -> None:
        if len(issues) < _MAX_ISSUES_PER_PRODUCT:
            issues.append(msg)

    try:
        with open(path, encoding='utf-8', newline='') as fh:
            reader = csv.DictReader(fh)
            required = {'date', 'open', 'high', 'low', 'close', 'settle', 'oi', 'volume'}
            cols = set(reader.fieldnames or ())
            missing_cols = sorted(required - cols)
            if missing_cols:
                _add(f'missing columns: {", ".join(missing_cols)}')
                return dates, issues

            for row_num, row in enumerate(reader, start=2):
                dt = str(row.get('date') or '').strip()
                if not _ISO_DATE_RE.match(dt):
                    _add(f'row {row_num}: invalid date {dt!r}')
                    continue
                if dt in seen:
                    _add(f'{dt}: duplicate date')
                else:
                    seen.add(dt)
                    dates.append(dt)
                if prev_date and dt < prev_date:
                    _add(f'{dt}: date out of order (after {prev_date})')
                prev_date = dt

                try:
                    o = float(row['open'])
                    h = float(row['high'])
                    l_px = float(row['low'])
                    c = float(row['close'])
                    s = float(row['settle'])
                    oi = float(row['oi'])
                    vol = float(row['volume'])
                except (TypeError, ValueError):
                    _add(f'{dt}: non-numeric OHLCV value')
                    continue

                vals = (o, h, l_px, c, s, oi, vol)
                if not all(math.isfinite(v) for v in vals):
                    _add(f'{dt}: NaN/Inf in OHLCV')
                    continue
                if min(o, h, l_px, c, s) <= 0.0:
                    _add(f'{dt}: non-positive price')
                    continue
                if h < l_px or h < max(o, c) or l_px > min(o, c):
                    _add(f'{dt}: inconsistent OHLC (O={o} H={h} L={l_px} C={c})')
                    continue
                if oi <= 0.0 or vol <= 0.0:
                    _add(f'{dt}: non-positive oi/volume (oi={oi}, vol={vol})')
    except OSError as exc:
        _add(f'read error: {exc}')

    return dates, issues


def _read_raw_dates(path: str) -> Tuple[Set[str], List[str]]:
    """Return unique ISO dates in ``{SYM}.csv`` and any structural issues."""
    dates: Set[str] = set()
    issues: List[str] = []
    if not os.path.exists(path):
        return dates, ['raw contract CSV missing']
    try:
        with open(path, encoding='utf-8', newline='') as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            if not header or 'date' not in header or 'contract' not in header:
                return dates, ['raw contract CSV missing date/contract columns']
            date_idx = header.index('date')
            for row in reader:
                if date_idx < len(row):
                    dt = row[date_idx].strip()
                    if _ISO_DATE_RE.match(dt):
                        dates.add(dt)
    except OSError as exc:
        issues.append(f'raw CSV read error: {exc}')
    if not dates and not issues:
        issues.append('raw contract CSV is empty')
    return dates, issues


def _read_stale_keys(cache_dir: str, symbol: str) -> List[str]:
    meta_path = os.path.join(cache_dir, f'{symbol}.meta.json')
    if not os.path.exists(meta_path):
        return []
    try:
        with open(meta_path, encoding='utf-8') as fh:
            data = json.load(fh)
        raw = data.get('stale_keys')
        return [str(k) for k in raw] if isinstance(raw, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _peer_confirmed_dates(
    exchange: str,
    dates_by_exchange: Dict[str, Set[str]],
    spans_by_exchange: Dict[str, Tuple[str, str]],
) -> Set[str]:
    """Trading dates confirmed by peer exchanges (excluding ``exchange``).

    A date is peer-confirmed when at least 2 peer exchanges have valid bars on
    it, OR when exactly 1 peer exchange spans that date and has valid bars on
    it. Returns an empty set when no other exchange has data on disk.
    """
    peers = [e for e in dates_by_exchange if e != exchange and dates_by_exchange[e]]
    if not peers:
        return set()
    candidate_dates: Set[str] = set()
    for p in peers:
        candidate_dates.update(dates_by_exchange[p])

    confirmed: Set[str] = set()
    for dt in candidate_dates:
        covering = sum(
            1 for p in peers
            if spans_by_exchange[p][0] <= dt <= spans_by_exchange[p][1]
        )
        present = sum(1 for p in peers if dt in dates_by_exchange[p])
        if present >= 2 or (covering == 1 and present == 1):
            confirmed.add(dt)
    return confirmed


def _inspect_poisoned_calendars(
    cache_dir: str,
    dates_by_exchange: Dict[str, Set[str]],
    spans_by_exchange: Dict[str, Tuple[str, str]],
) -> Dict[str, List[str]]:
    """Find ``no_data`` entries in ``cache/{SHFE,DCE}/_calendar.json`` that
    peer exchanges confirmed as real trading days."""
    poisoned: Dict[str, List[str]] = {}
    if not os.path.isdir(cache_dir):
        return poisoned
    for exch, _ in _DAILY_CACHE_SPECS:
        cal_path = os.path.join(cache_dir, exch, '_calendar.json')
        if not os.path.exists(cal_path):
            continue
        try:
            with open(cal_path, encoding='utf-8') as fh:
                state = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        no_data = {str(d) for d in (state.get('no_data') or ())}
        if not no_data:
            continue
        peer_ok = _peer_confirmed_dates(exch, dates_by_exchange, spans_by_exchange)
        bad = sorted(no_data & peer_ok)
        if bad:
            poisoned[exch] = bad
    return poisoned


def _inspect_corrupt_cache(cache_dir: str) -> Dict[str, List[str]]:
    """Fast structural health check of cached exchange payloads."""
    corrupt: Dict[str, List[str]] = {}
    if not os.path.isdir(cache_dir):
        return corrupt

    # 1. SHFE / DCE daily .json.gz files: size + gzip magic header
    for exch, pattern in _DAILY_CACHE_SPECS:
        exch_dir = os.path.join(cache_dir, exch)
        if not os.path.isdir(exch_dir):
            continue
        bad: List[str] = []
        for name in sorted(os.listdir(exch_dir)):
            if not pattern.match(name):
                continue
            full = os.path.join(exch_dir, name)
            try:
                if os.path.getsize(full) < _MIN_GZIP_BYTES:
                    bad.append(name)
                    continue
                with open(full, 'rb') as fh:
                    magic = fh.read(2)
                if magic != b'\x1f\x8b':
                    bad.append(name)
                    continue
                # Verify gzip footer/stream decodes cleanly on suspiciously small files (<128B)
                if os.path.getsize(full) < 128:
                    with gzip.open(full, 'rb') as gz:
                        gz.read()
            except OSError:
                bad.append(name)
        if bad:
            corrupt[exch] = bad

    # 2. CZCE yearly text files: header + >=1 row check
    czce_dir = os.path.join(cache_dir, 'CZCE')
    if os.path.isdir(czce_dir):
        bad_czce = [
            name for name in sorted(os.listdir(czce_dir))
            if _CZCE_FILE_RE.match(name) and not _is_valid_czce_file(os.path.join(czce_dir, name))
        ]
        if bad_czce:
            corrupt['CZCE'] = bad_czce

    # 3. GFEX yearly ZIP archives: valid zip check
    gfex_dir = os.path.join(cache_dir, 'GFEX')
    if os.path.isdir(gfex_dir):
        bad_gfex: List[str] = []
        for name in sorted(os.listdir(gfex_dir)):
            if not _GFEX_FILE_RE.match(name):
                continue
            full = os.path.join(gfex_dir, name)
            try:
                if os.path.getsize(full) < _GFEX_MIN_BYTES or not zipfile.is_zipfile(full):
                    bad_gfex.append(name)
            except OSError:
                bad_gfex.append(name)
        if bad_gfex:
            corrupt['GFEX'] = bad_gfex

    return corrupt


def validate_dataset(
    symbols: Optional[Iterable[str]] = None,
    *,
    data_dir: Optional[str] = None,
    cache_dir: Optional[str] = None,
    check_cache: bool = True,
) -> dict:
    """Validate on-disk futures CSVs and exchange caches for completeness and
    cross-exchange calendar consistency.

    Parameters
    ----------
    symbols : iterable[str], optional
        Products to report on. Defaults to every registered product that has
        data on disk (or every registered product if none have data yet).
        Cross-exchange reference calendars are always built across all
        available exchanges in ``data_dir`` so checking a single symbol still
        detects exchange-wide calendar holes.
    data_dir, cache_dir : str, optional
        Override default ``data/`` and ``cache/`` paths.
    check_cache : bool
        When True (default), also inspects cached exchange files for obvious
        corruption (empty/non-gzip files, invalid CZCE headers, invalid ZIPs).
    """
    d_dir = data_dir or DEFAULT_DATA_DIR
    c_dir = cache_dir or DEFAULT_CACHE_DIR

    all_registered = list_products()
    target_symbols = (
        require_products(list(symbols))
        if symbols is not None
        else [
            s for s in all_registered
            if os.path.exists(os.path.join(d_dir, f'{s}_weighted.csv'))
        ]
    )

    # Scan all available products across all exchanges to build reference calendars.
    scan_symbols = list(dict.fromkeys(list(target_symbols) + [
        s for s in all_registered
        if os.path.exists(os.path.join(d_dir, f'{s}_weighted.csv'))
    ]))
    target_set = set(target_symbols)

    weighted_dates_map: Dict[str, List[str]] = {}
    ohlc_issues_map: Dict[str, List[str]] = {}
    dates_by_exchange: Dict[str, Set[str]] = {}
    exch_symbol_counts: Dict[str, int] = {}

    for sym in scan_symbols:
        exch = str(get_product(sym)['exchange']).upper()
        w_path = os.path.join(d_dir, f'{sym}_weighted.csv')
        if not os.path.exists(w_path):
            continue
        if sym in target_set:
            dts, issues = _read_weighted_dates_and_check_ohlc(w_path)
            ohlc_issues_map[sym] = issues
        else:
            # Non-target peer symbol: fast date-only scan for reference calendar
            dts = []
            try:
                with open(w_path, encoding='utf-8') as fh:
                    next(fh, None)
                    for line in fh:
                        head = line.split(',', 1)[0].strip()
                        if _ISO_DATE_RE.match(head):
                            dts.append(head)
            except OSError:
                pass
        weighted_dates_map[sym] = dts
        if dts:
            dates_by_exchange.setdefault(exch, set()).update(dts)
            exch_symbol_counts[exch] = exch_symbol_counts.get(exch, 0) + 1

    spans_by_exchange: Dict[str, Tuple[str, str]] = {
        exch: (min(dts), max(dts))
        for exch, dts in dates_by_exchange.items()
        if dts
    }
    peer_ok_by_exchange: Dict[str, Set[str]] = {
        exch: _peer_confirmed_dates(exch, dates_by_exchange, spans_by_exchange)
        for exch in dates_by_exchange
    }

    # Exchange-level calendar holes (peer-confirmed dates missing from the ENTIRE exchange).
    exchange_gaps: Dict[str, List[str]] = {}
    for exch, exch_dates in sorted(dates_by_exchange.items()):
        if not exch_dates:
            continue
        first_d, last_d = spans_by_exchange[exch]
        peer_ok = peer_ok_by_exchange[exch]
        missing = sorted(
            d for d in peer_ok
            if first_d <= d <= last_d and d not in exch_dates
        )
        if missing:
            exchange_gaps[exch] = missing

    poisoned_calendar = _inspect_poisoned_calendars(
        c_dir, dates_by_exchange, spans_by_exchange,
    )
    corrupt_cache = _inspect_corrupt_cache(c_dir) if check_cache else {}

    product_reports: List[dict] = []
    products_with_issues = 0
    for sym in target_symbols:
        exch = str(get_product(sym)['exchange']).upper()
        w_path = os.path.join(d_dir, f'{sym}_weighted.csv')
        r_path = os.path.join(d_dir, f'{sym}.csv')
        has_data = os.path.exists(w_path)
        dts = weighted_dates_map.get(sym, [])
        dt_set = set(dts)
        first_d = dts[0] if dts else None
        last_d = dts[-1] if dts else None
        ohlc_issues = ohlc_issues_map.get(sym, [])
        stale_keys = _read_stale_keys(c_dir, sym)

        raw_issues: List[str] = []
        if has_data:
            raw_dates, raw_issues = _read_raw_dates(r_path)
            if raw_dates and dt_set:
                orphan = sorted(dt_set - raw_dates)
                if orphan:
                    raw_issues.append(
                        f'{len(orphan)} weighted date(s) absent from raw CSV '
                        f'(e.g. {", ".join(orphan[:3])})'
                    )

        peer_ok = peer_ok_by_exchange.get(exch) or _peer_confirmed_dates(
            exch, dates_by_exchange, spans_by_exchange,
        )
        missing_dates: List[str] = []
        lagging_dates: List[str] = []
        if first_d and last_d and peer_ok:
            missing_dates = sorted(
                d for d in peer_ok
                if first_d <= d <= last_d and d not in dt_set
            )
            lagging_dates = sorted(d for d in peer_ok if d > last_d)

        prod_ok = (
            has_data
            and not missing_dates
            and not lagging_dates
            and not ohlc_issues
            and not raw_issues
            and not stale_keys
        )
        if not prod_ok:
            products_with_issues += 1

        product_reports.append({
            'symbol': sym,
            'exchange': exch,
            'ok': prod_ok,
            'has_data': has_data,
            'n_rows': len(dts),
            'first_date': first_d,
            'last_date': last_d,
            'missing_dates': missing_dates,
            'lagging_dates': lagging_dates,
            'ohlc_issues': ohlc_issues,
            'raw_issues': raw_issues,
            'stale_keys': stale_keys,
        })

    exchanges_summary = {
        exch: {
            'symbols': exch_symbol_counts.get(exch, 0),
            'first_date': spans_by_exchange[exch][0],
            'last_date': spans_by_exchange[exch][1],
            'n_days': len(dates_by_exchange[exch]),
        }
        for exch in sorted(dates_by_exchange)
    }

    overall_ok = (
        not exchange_gaps
        and not poisoned_calendar
        and not corrupt_cache
        and products_with_issues == 0
    )

    if overall_ok:
        summary = f'OK: {len(product_reports)} product(s) validated across {len(exchanges_summary)} exchange(s); no gaps or errors.'
    else:
        parts = []
        if poisoned_calendar:
            parts.append(
                'poisoned _calendar.json: '
                + ', '.join(f'{e}({len(ds)})' for e, ds in sorted(poisoned_calendar.items()))
            )
        if exchange_gaps:
            parts.append(
                'exchange calendar gaps: '
                + ', '.join(f'{e}({len(ds)})' for e, ds in sorted(exchange_gaps.items()))
            )
        if corrupt_cache:
            parts.append(
                'corrupt cache files: '
                + ', '.join(f'{e}({len(fs)})' for e, fs in sorted(corrupt_cache.items()))
            )
        if products_with_issues:
            parts.append(f'{products_with_issues}/{len(product_reports)} product(s) with issues')
        summary = 'Issues found: ' + '; '.join(parts)

    return {
        'ok': overall_ok,
        'checked_symbols': len(product_reports),
        'exchanges': exchanges_summary,
        'poisoned_calendar': poisoned_calendar,
        'exchange_gaps': exchange_gaps,
        'corrupt_cache': corrupt_cache,
        'products': product_reports,
        'summary': summary,
    }


def purge_poisoned_calendar(
    *,
    cache_dir: Optional[str] = None,
    data_dir: Optional[str] = None,
) -> Dict[str, List[str]]:
    """Remove peer-confirmed trading days from ``cache/{SHFE,DCE}/_calendar.json``.

    Returns ``{exchange: [removed_iso_dates]}``. Safe to call before an
    incremental update to heal falsely blacklisted trading days.
    """
    c_dir = cache_dir or DEFAULT_CACHE_DIR
    d_dir = data_dir or DEFAULT_DATA_DIR
    report = validate_dataset(data_dir=d_dir, cache_dir=c_dir, check_cache=False)
    poisoned = report.get('poisoned_calendar') or {}
    removed: Dict[str, List[str]] = {}

    for exch, bad_dates in sorted(poisoned.items()):
        cal_path = os.path.join(c_dir, exch, '_calendar.json')
        if not os.path.exists(cal_path):
            continue
        bad_set = set(bad_dates)
        with _calendar_lock(cal_path):
            try:
                with open(cal_path, encoding='utf-8') as fh:
                    state = json.load(fh)
            except (OSError, json.JSONDecodeError):
                continue
            orig = list(state.get('no_data') or ())
            cleaned = [d for d in orig if d not in bad_set]
            if len(cleaned) != len(orig):
                state['no_data'] = cleaned
                with _atomic_path(cal_path) as tmp_path:
                    with open(tmp_path, 'w', encoding='utf-8') as fh:
                        json.dump(state, fh, ensure_ascii=False, indent=2)
                removed[exch] = sorted(bad_set & set(orig))
    return removed


def format_validation_report(report: dict) -> str:
    """Format a :func:`validate_dataset` dict for human-readable CLI output."""
    lines = [report.get('summary') or '']
    exchanges = report.get('exchanges') or {}
    if exchanges:
        lines.append('Exchanges:')
        for exch, info in sorted(exchanges.items()):
            lines.append(
                f'  {exch:4s}: {info["symbols"]:2d} products, '
                f'{info["n_days"]} days ({info["first_date"]} .. {info["last_date"]})'
            )

    poisoned = report.get('poisoned_calendar') or {}
    if poisoned:
        lines.append('Poisoned _calendar.json no_data entries:')
        for exch, dts in sorted(poisoned.items()):
            preview = ', '.join(dts[:10]) + (' ...' if len(dts) > 10 else '')
            lines.append(f'  {exch}: {len(dts)} date(s) [{preview}]')

    gaps = report.get('exchange_gaps') or {}
    if gaps:
        lines.append('Exchange-wide missing trading days:')
        for exch, dts in sorted(gaps.items()):
            preview = ', '.join(dts[:10]) + (' ...' if len(dts) > 10 else '')
            lines.append(f'  {exch}: {len(dts)} date(s) [{preview}]')

    corrupt = report.get('corrupt_cache') or {}
    if corrupt:
        lines.append('Corrupt cache files:')
        for exch, files in sorted(corrupt.items()):
            preview = ', '.join(files[:10]) + (' ...' if len(files) > 10 else '')
            lines.append(f'  {exch}: {len(files)} file(s) [{preview}]')

    bad_products = [p for p in (report.get('products') or []) if not p.get('ok')]
    if bad_products:
        lines.append(f'Products with issues ({len(bad_products)}):')
        for p in bad_products:
            details = []
            if not p['has_data']:
                details.append('no weighted CSV')
            if p['missing_dates']:
                preview = ', '.join(p['missing_dates'][:5])
                more = f' (+{len(p["missing_dates"]) - 5})' if len(p['missing_dates']) > 5 else ''
                details.append(f'missing {len(p["missing_dates"])} day(s): {preview}{more}')
            if p['lagging_dates']:
                preview = ', '.join(p['lagging_dates'][:5])
                details.append(f'lagging {len(p["lagging_dates"])} day(s): {preview}')
            if p['stale_keys']:
                details.append(f'stale_keys={len(p["stale_keys"])}')
            if p['ohlc_issues']:
                details.append(f'ohlc_issues={len(p["ohlc_issues"])} ({p["ohlc_issues"][0]})')
            if p['raw_issues']:
                details.append(f'raw_issues={"; ".join(p["raw_issues"])}')
            lines.append(f'  {p["symbol"]:4s} ({p["exchange"]}): ' + '; '.join(details))

    return '\n'.join(lines)
