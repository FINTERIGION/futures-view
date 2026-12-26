"""Parsing, calendar bookkeeping, and auth retries for datafeed.sources.

Everything here runs offline against inline fixtures -- no exchange is contacted,
matching the "synthetic data, no real CSVs" convention in conftest.py.
"""

import gzip
import http.client
import io
import json
import os
import threading
import urllib.error
import zipfile
from datetime import date, timedelta

import pandas as pd
import pytest

from datafeed import sources
from datafeed.data_update import DataUpdate
from datafeed.products import PRODUCTS, parse_product
from datafeed.roll_calendar import parse_contract_expiry
from datafeed.sources import (
    NoDataForDate,
    UnsettledDataForDate,
    _clean_contract_bars,
    _DailyFileSource,
    _DceAuth,
    _DceSource,
    _GfexSource,
    _ShfeSource,
    _text,
    get_source,
)

TODAY = date.today()


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

def shfe_payload():
    """One SHFE day: two rb contracts, a subtotal, a foreign product, a total."""
    return {
        'report_date': '20260828',
        'o_curinstrument': [
            {'PRODUCTID': 'rb_f', 'DELIVERYMONTH': '2610', 'OPENPRICE': 3100,
             'HIGHESTPRICE': 3150, 'LOWESTPRICE': 3080, 'CLOSEPRICE': 3120,
             'SETTLEMENTPRICE': 3110, 'VOLUME': 250000, 'OPENINTEREST': 1800000},
            # listed but untraded: the exchange sends empty strings, not nulls
            {'PRODUCTID': 'rb_f', 'DELIVERYMONTH': '2707', 'OPENPRICE': '',
             'HIGHESTPRICE': '', 'LOWESTPRICE': '', 'CLOSEPRICE': '',
             'SETTLEMENTPRICE': 3115, 'VOLUME': 0, 'OPENINTEREST': 12},
            {'PRODUCTID': 'rb_f', 'DELIVERYMONTH': '小计', 'OPENPRICE': '',
             'VOLUME': 1554680, 'OPENINTEREST': 2860293},
            {'PRODUCTID': 'hc_f', 'DELIVERYMONTH': '2610', 'OPENPRICE': 3400,
             'HIGHESTPRICE': 3420, 'LOWESTPRICE': 3390, 'CLOSEPRICE': 3410,
             'SETTLEMENTPRICE': 3405, 'VOLUME': 90000, 'OPENINTEREST': 700000},
            {'PRODUCTID': 'auefp', 'DELIVERYMONTH': '2610', 'OPENPRICE': 1,
             'CLOSEPRICE': 1, 'VOLUME': 1, 'OPENINTEREST': 1},
            {'PRODUCTID': '总计', 'DELIVERYMONTH': '', 'VOLUME': 9, 'OPENINTEREST': 9},
        ],
    }


def dce_payload():
    """One DCE day: corn beside corn starch, coking coal beside coke, an option."""
    def row(cid, **kw):
        base = {'contractId': cid, 'variety': 'x', 'open': '1', 'high': '2',
                'low': '3', 'close': '4', 'clearPrice': '5', 'volumn': 6,
                'openInterest': 7}
        base.update(kw)
        return base

    return {
        'success': True,
        'code': 200,
        'data': [
            row('c2601', open='2251', high='2271', low='2245', close='2255',
                clearPrice='2257', volumn=2931, openInterest=3753),
            row('c2603'),
            row('cs2601'),          # corn starch -- must not land in C
            row('jm2601'),
            row('j2601'),           # coke -- must not land in JM
            row('v2601'),
            row('c2607-C-2040'),    # option -- must not land anywhere
            {'variety': '总计', 'contractId': None, 'open': None, 'close': None,
             'volumn': 0, 'openInterest': 0},
        ],
    }


def make_source(cls, symbol, cache_dir, start_year=2015):
    meta = dict(PRODUCTS[symbol], start_year=start_year)
    return cls(symbol, meta, str(cache_dir))


# --------------------------------------------------------------------------
# SHFE extraction
# --------------------------------------------------------------------------

def test_shfe_keeps_only_the_requested_product(tmp_path):
    src = make_source(_ShfeSource, 'RB', tmp_path)
    rows = src._extract(shfe_payload(), date(2026, 8, 28))
    assert [r['contract'] for r in rows] == ['RB2610', 'RB2707']


def test_shfe_drops_subtotal_and_total_rows(tmp_path):
    src = make_source(_ShfeSource, 'RB', tmp_path)
    rows = src._extract(shfe_payload(), date(2026, 8, 28))
    assert all(r['contract'][2:].isdigit() for r in rows)
    assert not any('小计' in r['contract'] or '总计' in r['contract'] for r in rows)


def test_shfe_maps_the_price_fields(tmp_path):
    src = make_source(_ShfeSource, 'RB', tmp_path)
    row = src._extract(shfe_payload(), date(2026, 8, 28))[0]
    assert row == {
        'date': '2026-08-28', 'contract': 'RB2610', 'open': '3100',
        'high': '3150', 'low': '3080', 'close': '3120', 'settle': '3110',
        'oi': '1800000', 'volume': '250000',
    }


def test_shfe_empty_instrument_list_is_a_non_trading_day(tmp_path, monkeypatch):
    """New Year's Day answers 200 with a 31-byte body, not 404.

    Treating that as a short/failed transfer would leave the day unclassified
    and re-requested on every future sync.
    """
    body = b'{    "o_curinstrument": []}'
    monkeypatch.setattr(sources, '_http_bytes', lambda *a, **k: body)
    src = make_source(_ShfeSource, 'RB', tmp_path)
    with pytest.raises(NoDataForDate):
        src._fetch_day(date(2016, 1, 1))


def test_shfe_trading_day_is_not_mistaken_for_a_holiday(tmp_path, monkeypatch):
    payload = json.dumps(shfe_payload()).encode('utf-8')
    monkeypatch.setattr(sources, '_http_bytes', lambda *a, **k: payload)
    src = make_source(_ShfeSource, 'RB', tmp_path)
    assert src._fetch_day(date(2026, 8, 28)) == payload


def test_shfe_pre_close_payload_with_blank_closes_raises_unsettled(tmp_path, monkeypatch):
    """During the night session / before close, SHFE serves rows with empty CLOSEPRICE."""
    pre_close = json.dumps({
        'o_curinstrument': [
            {'PRODUCTID': 'cu_f', 'DELIVERYMONTH': '2610', 'OPENPRICE': 110010,
             'HIGHESTPRICE': 110510, 'LOWESTPRICE': 109900, 'CLOSEPRICE': '',
             'SETTLEMENTPRICE': '', 'VOLUME': 5635, 'OPENINTEREST': 71516},
            {'PRODUCTID': 'rb_f', 'DELIVERYMONTH': '2610', 'OPENPRICE': 3100,
             'CLOSEPRICE': '', 'SETTLEMENTPRICE': '', 'VOLUME': 100, 'OPENINTEREST': 1000},
        ],
    }).encode('utf-8')
    monkeypatch.setattr(sources, '_http_bytes', lambda *a, **k: pre_close)
    src = make_source(_ShfeSource, 'RB', tmp_path)
    with pytest.raises(UnsettledDataForDate):
        src._fetch_day(date(2026, 9, 30))


def test_shfe_empty_prices_survive_as_nan(tmp_path):
    src = make_source(_ShfeSource, 'RB', tmp_path)
    rows = src._extract(shfe_payload(), date(2026, 8, 28))
    frame = _clean_contract_bars(pd.DataFrame(rows, columns=sources.REQUIRED_COLUMNS))
    untraded = frame[frame['contract'] == 'RB2707'].iloc[0]
    assert pd.isna(untraded['close'])
    assert untraded['oi'] == 12


# --------------------------------------------------------------------------
# DCE extraction
# --------------------------------------------------------------------------

@pytest.mark.parametrize('symbol, expected', [
    ('C', ['C2601', 'C2603']),      # not cs2601, not the c2607-C-2040 option
    ('JM', ['JM2601']),             # not j2601
])
def test_dce_contract_regex_is_anchored(tmp_path, symbol, expected):
    src = make_source(_DceSource, symbol, tmp_path)
    rows = src._extract(dce_payload(), date(2026, 1, 5))
    assert [r['contract'] for r in rows] == expected


def test_dce_maps_clear_price_and_the_misspelled_volume(tmp_path):
    src = make_source(_DceSource, 'C', tmp_path)
    row = src._extract(dce_payload(), date(2026, 1, 5))[0]
    assert row == {
        'date': '2026-01-05', 'contract': 'C2601', 'open': '2251',
        'high': '2271', 'low': '2245', 'close': '2255', 'settle': '2257',
        'oi': '3753', 'volume': '2931',
    }


def test_dce_summary_only_payload_is_a_non_trading_day(tmp_path, monkeypatch):
    """A holiday answers 200 with a lone 总计 row, not an empty array."""
    src = make_source(_DceSource, 'C', tmp_path)
    holiday = {'success': True, 'code': 200, 'data': [
        {'variety': '总计', 'contractId': None, 'volumn': 0, 'openInterest': 0},
    ]}
    monkeypatch.setattr(src, '_call', lambda *a, **k: holiday)
    with pytest.raises(NoDataForDate):
        src._fetch_day(date(2015, 1, 3))


def test_dce_trading_day_is_not_mistaken_for_a_holiday(tmp_path, monkeypatch):
    src = make_source(_DceSource, 'C', tmp_path)
    monkeypatch.setattr(src, '_call', lambda *a, **k: dce_payload())
    assert src._fetch_day(date(2026, 1, 5))


def test_dce_pre_close_payload_with_blank_closes_raises_unsettled(tmp_path, monkeypatch):
    src = make_source(_DceSource, 'C', tmp_path)
    pre_close = {'success': True, 'code': 200, 'data': [
        {'contractId': 'c2601', 'open': '2251', 'high': '2271', 'low': '2245',
         'close': '', 'clearPrice': '', 'volumn': 100, 'openInterest': 500},
    ]}
    monkeypatch.setattr(src, '_call', lambda *a, **k: pre_close)
    with pytest.raises(UnsettledDataForDate):
        src._fetch_day(date(2026, 9, 30))


# --------------------------------------------------------------------------
# Contract codes round-trip into the roll calendar
# --------------------------------------------------------------------------

@pytest.mark.parametrize('code, expiry', [
    ('RB1505', (2015, 5)),      # 4-digit YYMM in 2015, not 2005
    ('RB2612', (2026, 12)),
    ('C2601', (2026, 1)),
    ('JM2605', (2026, 5)),
    ('SI2308', (2023, 8)),
    ('LC2601', (2026, 1)),
])
def test_codes_parse_into_the_roll_calendar(code, expiry):
    assert parse_contract_expiry(code, '2015-01-05') == expiry
    assert parse_product(code) == ''.join(c for c in code if c.isalpha())


# --------------------------------------------------------------------------
# The string contract between sources and _clean_contract_bars
# --------------------------------------------------------------------------

def test_text_renders_scalars_as_strings():
    assert _text(None) == ''
    assert _text(0) == '0'
    assert _text('') == ''
    assert _text(3.5) == '3.5'


def test_mixed_int_and_blank_column_would_be_wiped_without_text():
    """Guards the reason _text exists.

    SHFE sends a traded contract's price as a JSON int and an untraded one's as
    ``''``. Those land in one object-dtype column, and ``_clean_contract_bars``
    strips object columns with ``.str.strip()`` -- an accessor that turns every
    non-string element into NaN. Stringifying first is what keeps the 3100.
    """
    rows = [
        {'date': '2026-01-05', 'contract': 'RB2610', 'open': 3100, 'high': 3100,
         'low': 3100, 'close': 3100, 'settle': 3100, 'oi': 1, 'volume': 1},
        {'date': '2026-01-05', 'contract': 'RB2707', 'open': '', 'high': '',
         'low': '', 'close': '', 'settle': '', 'oi': 1, 'volume': 1},
    ]
    raw = pd.DataFrame(rows, columns=sources.REQUIRED_COLUMNS)
    assert raw['open'].dtype == object                       # int next to ''
    assert pd.isna(_clean_contract_bars(raw)['open'].iloc[0])

    stringified = pd.DataFrame(
        [{k: _text(v) for k, v in row.items()} for row in rows],
        columns=sources.REQUIRED_COLUMNS,
    )
    assert _clean_contract_bars(stringified)['open'].iloc[0] == 3100


# --------------------------------------------------------------------------
# Trading-calendar bookkeeping
# --------------------------------------------------------------------------

class _FakeDaily(_DailyFileSource):
    exchange = 'FAKE'
    prefix = 'fake'
    throttle = 0.0

    def __init__(self, symbol, meta, cache_dir, available=(), broken=(), version='a'):
        super().__init__(symbol, meta, cache_dir)
        self.available = set(available)
        self.broken = set(broken)
        self.version = version
        self.requested = []

    def _fetch_day(self, day):
        key = day.isoformat()
        self.requested.append(key)
        if key in self.broken:
            raise RuntimeError('transient network failure')
        if key not in self.available:
            raise NoDataForDate(key)
        return json.dumps(
            {'v': self.version, 'rows': [{'contract': f'X{key[2:4]}01'}]}
        ).encode('utf-8')

    def _extract(self, payload, day):
        return [{'date': day.strftime('%Y-%m-%d'), 'contract': r['contract'],
                 'open': '1', 'high': '1', 'low': '1', 'close': '1',
                 'settle': '1', 'oi': '1', 'volume': '1'}
                for r in payload['rows']]


def _early_weekdays(n):
    """The first ``n`` weekdays of the current year -- safely outside the tail."""
    out, day = [], date(TODAY.year, 1, 1)
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def _fake(tmp_path, available, broken=(), version='a'):
    meta = dict(PRODUCTS['RB'], start_year=TODAY.year)
    return _FakeDaily('RB', meta, str(tmp_path), available=available,
                      broken=broken, version=version)


def _recent_weekday():
    """The latest weekday, which is always inside the re-fetch tail."""
    day = TODAY
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def test_holidays_are_remembered_and_failures_are_not(tmp_path):
    traded, holiday, flaky = _early_weekdays(3)
    src = _fake(tmp_path, available=[traded.isoformat()], broken=[flaky.isoformat()])
    src.sync()

    state = src._read_calendar()
    assert holiday.isoformat() in state['no_data']
    # a transient failure must stay retryable, not be cached as "no session"
    assert flaky.isoformat() not in state['no_data']
    assert state['last_checked'] == TODAY.isoformat()
    assert src.cache_path(traded).endswith(f'fake{traded:%Y%m%d}.json.gz')


def test_second_sync_reuses_cache_but_retries_failures(tmp_path):
    traded, holiday, flaky = _early_weekdays(3)
    src = _fake(tmp_path, available=[traded.isoformat()], broken=[flaky.isoformat()])
    src.sync()

    again = _fake(tmp_path, available=[traded.isoformat()], broken=[flaky.isoformat()])
    again.sync()
    assert traded.isoformat() not in again.requested      # cache hit
    assert holiday.isoformat() not in again.requested     # known holiday
    assert flaky.isoformat() in again.requested           # still worth a retry


def test_unchanged_tail_refetch_is_not_reported_as_refreshed(tmp_path):
    """The tail is always re-fetched; only moved bytes should force a rebuild."""
    recent = _recent_weekday()
    src = _fake(tmp_path, available=[recent.isoformat()])
    assert recent.isoformat() in src.sync()

    again = _fake(tmp_path, available=[recent.isoformat()])
    refreshed = again.sync()
    assert recent.isoformat() in again.requested      # re-fetched, as designed
    assert recent.isoformat() not in refreshed        # but nothing changed


def test_revised_tail_day_is_reported_as_refreshed(tmp_path):
    recent = _recent_weekday()
    _fake(tmp_path, available=[recent.isoformat()], version='a').sync()

    revised = _fake(tmp_path, available=[recent.isoformat()], version='b')
    assert recent.isoformat() in revised.sync()
    assert revised._cached_payload(recent) is not None
    assert b'"v": "b"' in revised._cached_payload(recent)


def test_concurrent_writers_cannot_corrupt_a_shared_day_cache(tmp_path):
    """Two products on one venue may be updated at the same time.

    A day payload is shared by every product on the exchange, so both writers
    resolve the same ``cache_path``. The web panel runs two update jobs at once
    and de-duplicates only by product (``web/routers/data.py``), which puts
    this one extra click away rather than in the realm of theory. With the
    fixed ``f'{path}.tmp'`` this used to be, both writers opened the *same*
    temp file: the loser either spliced its tail into the winner's
    already-renamed inode or died on ``FileNotFoundError`` partway through its
    own job. Eight writers here, because the failure is a race and one pass
    proves nothing.
    """
    src = _fake(tmp_path, available=[])
    path = src.cache_path(_recent_weekday())
    errors = []
    barrier = threading.Barrier(8)

    def writer(tag: bytes):
        try:
            barrier.wait()
            for _ in range(15):
                src._write_day(path, tag * 5000)
        except Exception as exc:      # noqa: BLE001 -- that there are none is the assertion
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(bytes([c]),))
               for c in b'ABCDEFGH']
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    with gzip.open(path, 'rb') as fh:
        payload = fh.read()
    # Exactly one writer's bytes, whole -- not a splice of several.
    assert len(payload) == 5000
    assert len(set(payload)) == 1
    # And nothing left over for `_cached_days` to walk past on the next sync.
    assert os.listdir(src.dir) == [os.path.basename(path)]


def test_weekends_are_never_requested(tmp_path):
    src = _fake(tmp_path, available=[])
    src.sync()
    assert all(date.fromisoformat(k).weekday() < 5 for k in src.requested)


def test_load_bars_reads_every_cached_day(tmp_path):
    days = _early_weekdays(4)
    src = _fake(tmp_path, available=[d.isoformat() for d in days])
    src.sync()

    bars = src.load_bars()
    assert list(bars.columns) == sources.REQUIRED_COLUMNS
    assert len(bars) == len(days)
    assert src.head_key() == days[-1].isoformat()
    assert src.fingerprint()


def test_load_bars_without_cache_is_an_actionable_error(tmp_path):
    src = _fake(tmp_path, available=[])
    with pytest.raises(ValueError, match='data_update'):
        src.load_bars()


# --------------------------------------------------------------------------
# DCE auth
# --------------------------------------------------------------------------

def test_missing_credentials_name_both_variables(monkeypatch):
    monkeypatch.delenv('DCE_API_KEY', raising=False)
    monkeypatch.delenv('DCE_SECRET', raising=False)
    with pytest.raises(RuntimeError, match='DCE_API_KEY.*DCE_SECRET'):
        _DceAuth.credentials()


def test_missing_credentials_fail_the_sync_immediately(tmp_path, monkeypatch):
    """A config error must not degrade into per-day warnings and a quiet exit."""
    monkeypatch.delenv('DCE_API_KEY', raising=False)
    monkeypatch.delenv('DCE_SECRET', raising=False)
    src = make_source(_DceSource, 'C', tmp_path)
    src._auth = _DceAuth()

    def explode(day):
        raise AssertionError('sync must bail before requesting any day')

    monkeypatch.setattr(src, '_fetch_day', explode)
    with pytest.raises(RuntimeError, match='DCE_API_KEY'):
        src.sync()


@pytest.fixture
def dce_env(monkeypatch):
    monkeypatch.setenv('DCE_API_KEY', 'key')
    monkeypatch.setenv('DCE_SECRET', 'secret')


def test_auth_reuses_a_live_token(dce_env, monkeypatch):
    calls = []

    def fake_post(url, payload, headers=None):
        calls.append(url)
        return {'success': True, 'code': 200,
                'data': {'token': 'T', 'tokenType': 'Bearer', 'expiresIn': 28800}}

    monkeypatch.setattr(sources, '_post_json', fake_post)
    auth = _DceAuth()
    assert auth.token() == 'T'
    assert auth.token() == 'T'
    assert len(calls) == 1


def test_expired_token_triggers_one_relogin_and_retry(tmp_path, dce_env, monkeypatch):
    responses = [
        {'success': True, 'code': 200, 'data': {'token': 'T1', 'expiresIn': 28800}},
        {'success': False, 'code': 402, 'msg': 'token 过期'},
        {'success': True, 'code': 200, 'data': {'token': 'T2', 'expiresIn': 28800}},
        {'success': True, 'code': 200, 'data': [{'contractId': 'c2601'}]},
    ]
    seen = []

    def fake_post(url, payload, headers=None):
        seen.append(url)
        return responses.pop(0)

    monkeypatch.setattr(sources, '_post_json', fake_post)
    src = make_source(_DceSource, 'C', tmp_path)
    src._auth = _DceAuth()

    body = src._call('/forward/publicweb/dailystat/dayQuotes', {})
    assert body['data'] == [{'contractId': 'c2601'}]
    assert sum('accessToken' in u for u in seen) == 2      # initial + one re-login


def test_rate_limiting_backs_off_and_slows_the_throttle(tmp_path, dce_env, monkeypatch):
    slept = []
    monkeypatch.setattr(sources.time, 'sleep', slept.append)
    responses = [
        {'success': True, 'code': 200, 'data': {'token': 'T', 'expiresIn': 28800}},
        {'success': False, 'code': 501, 'msg': '访问过于频繁'},
        {'success': True, 'code': 200, 'data': [{'contractId': 'c2601'}]},
    ]
    monkeypatch.setattr(sources, '_post_json',
                        lambda url, payload, headers=None: responses.pop(0))

    src = make_source(_DceSource, 'C', tmp_path)
    src._auth = _DceAuth()
    before = src._throttle

    src._call('/forward/publicweb/dailystat/dayQuotes', {})
    assert slept == [5]
    assert src._throttle > before


def test_throttle_eases_back_after_a_clean_streak(tmp_path, dce_env, monkeypatch):
    """One burst of 501s must not slow every remaining day of a backfill."""
    monkeypatch.setattr(sources.time, 'sleep', lambda *_: None)
    ok = {'success': True, 'code': 200, 'data': [{'contractId': 'c2601'}]}
    monkeypatch.setattr(sources, '_post_json', lambda url, payload, headers=None:
                        {'success': True, 'code': 200,
                         'data': {'token': 'T', 'expiresIn': 28800}}
                        if 'accessToken' in url else ok)

    src = make_source(_DceSource, 'C', tmp_path)
    src._auth = _DceAuth()
    src._throttle = sources._DCE_MAX_THROTTLE
    for _ in range(sources._DCE_RECOVER_AFTER):
        src._call('/forward/publicweb/dailystat/dayQuotes', {})

    assert src._throttle < sources._DCE_MAX_THROTTLE
    assert src._throttle >= src.throttle          # never below the base rate


def test_a_failed_call_reports_the_exchange_message(tmp_path, dce_env, monkeypatch):
    responses = [
        {'success': True, 'code': 200, 'data': {'token': 'T', 'expiresIn': 28800}},
        {'success': False, 'code': 400, 'msg': '参数错误'},
    ]
    monkeypatch.setattr(sources, '_post_json',
                        lambda url, payload, headers=None: responses.pop(0))
    src = make_source(_DceSource, 'C', tmp_path)
    src._auth = _DceAuth()
    with pytest.raises(RuntimeError, match='参数错误'):
        src._call('/forward/publicweb/dailystat/dayQuotes', {})


# --------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------

@pytest.mark.parametrize('symbol, cls', [
    ('SA', sources._CzceSource),
    ('RB', _ShfeSource),
    ('C', _DceSource),
    ('SI', _GfexSource),
])
def test_get_source_dispatches_on_exchange(tmp_path, symbol, cls):
    assert isinstance(get_source(symbol, PRODUCTS[symbol], str(tmp_path)), cls)


def test_get_source_rejects_an_unknown_exchange(tmp_path):
    meta = dict(PRODUCTS['SA'], exchange='CFFEX')
    with pytest.raises(NotImplementedError, match='CFFEX'):
        get_source('IF', meta, str(tmp_path))


def test_shfe_and_dce_share_one_cache_dir_across_products(tmp_path):
    rb = make_source(_ShfeSource, 'RB', tmp_path)
    ag = make_source(_ShfeSource, 'AG', tmp_path)
    assert rb.cache_path(date(2026, 1, 5)) == ag.cache_path(date(2026, 1, 5))

    corn = make_source(_DceSource, 'C', tmp_path)
    coal = make_source(_DceSource, 'JM', tmp_path)
    assert corn.cache_path(date(2026, 1, 5)) == coal.cache_path(date(2026, 1, 5))
    assert corn.cache_path(date(2026, 1, 5)) != rb.cache_path(date(2026, 1, 5))

    si = make_source(_GfexSource, 'SI', tmp_path)
    lc = make_source(_GfexSource, 'LC', tmp_path)
    assert si.cache_path(2026) == lc.cache_path(2026)


def test_every_exchange_caches_under_its_own_subfolder(tmp_path):
    """No venue writes into the top of ``cache/`` -- that holds only meta files."""
    soda = make_source(sources._CzceSource, 'SA', tmp_path)
    cotton = make_source(sources._CzceSource, 'CF', tmp_path)
    assert soda.cache_path(2026) == str(tmp_path / 'CZCE' / 'SA2026.txt')
    assert cotton.cache_path(2026) == str(tmp_path / 'CZCE' / 'CF2026.txt')

    si = make_source(_GfexSource, 'SI', tmp_path)
    assert si.cache_path(2026) == str(tmp_path / 'GFEX' / 'ALLFUTURES2026_CSV.zip')

    rb = make_source(_ShfeSource, 'RB', tmp_path)
    corn = make_source(_DceSource, 'C', tmp_path)
    assert rb.cache_path(date(2026, 1, 5)) == str(
        tmp_path / 'SHFE' / 'kx20260105.json.gz')
    assert corn.cache_path(date(2026, 1, 5)) == str(
        tmp_path / 'DCE' / 'dayQuotes20260105.json.gz')


# --------------------------------------------------------------------------
# Truncated bodies are transient, not fatal
# --------------------------------------------------------------------------

class _FakeHttpResp:
    """A context-manager stand-in for ``urlopen``'s response."""

    def __init__(self, body=None, error=None):
        self.body = body
        self.error = error

    def read(self):
        if self.error is not None:
            raise self.error
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_http_bytes_retries_a_truncated_body(monkeypatch):
    """IncompleteRead is raised from resp.read() after urlopen succeeded.

    urllib does not wrap that as URLError, so it used to skip the retry loop
    and kill a CZCE year-file sync.
    """
    payload = b'x' * 80
    n = {'calls': 0}

    def fake_open(*_a, **_k):
        n['calls'] += 1
        if n['calls'] < sources._RETRIES:
            return _FakeHttpResp(error=http.client.IncompleteRead(b'x' * 10, 70))
        return _FakeHttpResp(body=payload)

    monkeypatch.setattr(sources.urllib.request, 'urlopen', fake_open)
    monkeypatch.setattr(sources.time, 'sleep', lambda *_: None)
    assert sources._http_bytes('http://example.test/f.txt', min_bytes=64) == payload
    assert n['calls'] == sources._RETRIES


def test_http_bytes_reraises_when_the_body_stays_truncated(monkeypatch):
    monkeypatch.setattr(
        sources.urllib.request, 'urlopen',
        lambda *_a, **_k: _FakeHttpResp(
            error=http.client.IncompleteRead(b'x' * 10, 70)
        ),
    )
    monkeypatch.setattr(sources.time, 'sleep', lambda *_: None)
    with pytest.raises(http.client.IncompleteRead):
        sources._http_bytes('http://example.test/f.txt')


# --------------------------------------------------------------------------
# Download failures must be reported, never swallowed
# --------------------------------------------------------------------------

def test_a_failed_day_is_reported_as_a_failure(tmp_path):
    """A fetch error leaves the product behind the exchange, so it is named.

    Holidays are not failures: the exchange answering "no session" is a
    complete answer, and treating it as one would flag every run.
    """
    traded, holiday, flaky = _early_weekdays(3)
    src = _fake(tmp_path, available=[traded.isoformat()], broken=[flaky.isoformat()])
    src.sync()
    assert src.failures == [flaky.isoformat()]


def test_a_clean_sync_reports_no_failures(tmp_path):
    traded, holiday, _ = _early_weekdays(3)
    src = _fake(tmp_path, available=[traded.isoformat()])
    src.sync()
    assert src.failures == []


def test_failures_do_not_accumulate_across_syncs(tmp_path):
    """``failures`` describes the last sync, not every sync ever run."""
    traded, _, flaky = _early_weekdays(3)
    src = _fake(tmp_path, available=[traded.isoformat()], broken=[flaky.isoformat()])
    src.sync()
    assert src.failures == [flaky.isoformat()]

    src.broken = set()
    src.available = {traded.isoformat(), flaky.isoformat()}
    src.sync()
    assert src.failures == []


@pytest.mark.parametrize('error', [
    urllib.error.URLError('down'),
    http.client.IncompleteRead(b'partial', 100),
])
def test_czce_reports_a_failed_year_but_keeps_the_cache(tmp_path, monkeypatch, error):
    src = make_source(sources._CzceSource, 'SA', tmp_path)
    src.year = src.start_year                     # one year to try, and it fails
    path = src.cache_path(src.year)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as fh:
        fh.write(b'x' * 128)                      # a usable cache already on disk

    def boom(url, dest, headers=None):
        raise error

    monkeypatch.setattr(sources, '_http_download', boom)
    assert src.sync() == []
    assert src.failures == [str(src.year)]
    assert os.path.getsize(path) == 128           # stale bytes kept, not truncated


def test_czce_current_year_not_yet_published_is_not_a_failure(tmp_path, monkeypatch):
    """In early January the new year's file 404s before the first settlement.

    Nothing is cached for it, so nothing is stale -- the previous years are
    complete and the run should not report a problem.
    """
    src = make_source(sources._CzceSource, 'SA', tmp_path)
    src.year = src.start_year

    def missing(url, dest, headers=None):
        raise NoDataForDate(url)

    monkeypatch.setattr(sources, '_http_download', missing)
    assert src.sync() == []
    assert src.failures == []


def test_czce_missing_history_year_is_a_failure(tmp_path, monkeypatch):
    """A past year with nothing cached is a hole in the history, not a non-event."""
    src = make_source(sources._CzceSource, 'SA', tmp_path)
    src.year = src.start_year + 1                 # start_year is now a past year

    def missing(url, dest, headers=None):
        raise NoDataForDate(url)

    monkeypatch.setattr(sources, '_http_download', missing)
    src.sync()
    assert str(src.start_year) in src.failures


def test_unsettled_no_data_day_is_not_permanently_blacklisted(tmp_path, monkeypatch):
    """An unpublished trading day inside the refetch tail must NOT be recorded
    in ``no_data`` when the exchange returns NoDataForDate."""
    class _RecentStub(_DailyFileSource):
        exchange = 'STUB_RECENT'
        throttle = 0.0

        def _fetch_day(self, day):
            raise NoDataForDate(day.isoformat())

        def _extract(self, payload, day):
            return []

    src = _RecentStub(
        symbol='SA',
        meta={'exchange': 'STUB_RECENT', 'start_year': TODAY.year},
        cache_dir=str(tmp_path),
    )
    src.sync()
    cal = src._read_calendar()
    assert TODAY.isoformat() not in cal.get('no_data', [])


def test_unsettled_payload_is_never_cached_or_blacklisted(tmp_path):
    """Pre-close payloads must not be written to disk or added to ``no_data``;
    recent days skip quietly while settled historical days record a failure."""
    old_day = _early_weekdays(1)[0]
    recent_day = _recent_weekday()

    class _UnsettledStub(_DailyFileSource):
        exchange = 'STUB_UNSETTLED'
        prefix = 'stub'
        throttle = 0.0

        def _fetch_day(self, day):
            if day in (old_day, recent_day):
                raise UnsettledDataForDate(day.isoformat())
            raise NoDataForDate(day.isoformat())

        def _extract(self, payload, day):
            return []

    src = _UnsettledStub(
        symbol='RB',
        meta={'exchange': 'STUB_UNSETTLED', 'start_year': TODAY.year},
        cache_dir=str(tmp_path),
    )
    refreshed = src.sync()
    cal = src._read_calendar()
    assert refreshed == []
    assert not os.path.exists(src.cache_path(recent_day))
    assert not os.path.exists(src.cache_path(old_day))
    assert recent_day.isoformat() not in cal.get('no_data', [])
    assert old_day.isoformat() not in cal.get('no_data', [])
    assert recent_day.isoformat() not in src.failures
    if old_day < TODAY - timedelta(days=sources._REFETCH_TAIL_DAYS):
        assert old_day.isoformat() in src.failures


def test_daily_source_fingerprint_changes_when_earlier_day_is_backfilled(tmp_path):
    """If another product backfills an earlier day into the shared daily cache,
    the fingerprint must change so CSVs get rebuilt."""
    class _FpStub(_DailyFileSource):
        exchange = 'STUB_FP'
        throttle = 0.0

        def _fetch_day(self, day):
            return b'{}'

        def _extract(self, payload, day):
            return []

    src = _FpStub(
        symbol='SA',
        meta={'exchange': 'STUB_FP', 'start_year': 2024},
        cache_dir=str(tmp_path),
    )
    src._write_day(src.cache_path(date(2024, 1, 5)), b'{"a": 1}')
    fp_before = src.fingerprint()

    # Backfill an earlier day (e.g. from another product sharing the exchange dir)
    src._write_day(src.cache_path(date(2024, 1, 3)), b'{"a": 2}')
    fp_after = src.fingerprint()
    assert fp_after != fp_before


def test_czce_previous_year_cached_in_same_year_refreshes_after_new_year(tmp_path, monkeypatch):
    """A CZCE year file last modified during that same year (e.g., Dec 20)
    was only partial and must be re-fetched once the new year begins."""
    src = make_source(sources._CzceSource, 'SA', tmp_path)
    src.start_year = 2024
    src.year = 2025
    path_2024 = src.cache_path(2024)
    os.makedirs(os.path.dirname(path_2024), exist_ok=True)
    with open(path_2024, 'wb') as fh:
        fh.write(b'partial-dec-2024')
    # Set mtime to Dec 20, 2024
    dec_2024 = pd.Timestamp('2024-12-20').timestamp()
    os.utime(path_2024, (dec_2024, dec_2024))

    fetched = []

    def fake_download(url, dest, headers=None):
        fetched.append(url)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, 'wb') as fh:
            fh.write(b'full-year-data')

    monkeypatch.setattr(sources, '_http_download', fake_download)
    src.sync()
    assert any('2024' in u for u in fetched)


# --------------------------------------------------------------------------
# GFEX extraction & yearly ZIP caching
# --------------------------------------------------------------------------

def _gfex_csv_bytes(rows, title='广州期货交易所期货历史行情表(2022SI)', encoding='utf-8-sig') -> bytes:
    header = (
        '交易日期,品种名称,交割月份,合约代码,前结算价,开盘价,最高价,最低价,'
        '收盘价,结算价,涨跌,涨跌1,成交量,持仓量,持仓量变化,成交额'
    )
    lines = [title, header, *rows]
    return ('\r\n'.join(lines) + '\r\n').encode(encoding)


def _gfex_zip_bytes(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _write_zip(path: str, members: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as fh:
        fh.write(_gfex_zip_bytes(members))


def test_gfex_url_matches_exchange_history_archive_pattern():
    assert (
        sources._gfex_url(2022)
        == 'http://www.gfex.com.cn/gfex/gfexfile/history/ALLFUTURES2022_CSV.zip'
    )


def test_gfex_csv_parsing_normalizes_codes_dates_and_blank_ohlc():
    raw = _gfex_csv_bytes([
        '20221222,工业硅,2308,si2308,18500.00,19100.00,19720.00,18160.00,18310.00,18540.00,-190.00,40.00,28742,4710,4710,2664569100',
        # untraded / EFP contract: open/high/low blank, close/settle populated
        '20221222,工业硅,2312,si2312,18500.00,,,,18355.00,18780.00,-145.00,280.00,0,507,0,0',
        # option, subtotal, and another product must be ignored
        '20221222,工业硅,2308,si2308-C-18000,100,100,100,100,100,100,0,0,10,10,0,1000',
        '20221222,碳酸锂,2401,lc2401,200000,200000,200000,200000,200000,200000,0,0,10,10,0,2000000',
        '20221222,工业硅,小计,小计,,,,,,,,0,28742,5217,4710,2664569100',
    ])
    frame = _clean_contract_bars(sources._read_gfex_csv(raw, 'SI', 'SIFUTURES2022.csv'))
    assert list(frame.columns) == sources.REQUIRED_COLUMNS
    assert list(frame['contract']) == ['SI2308', 'SI2312']

    traded = frame.iloc[0]
    assert traded['date'] == pd.Timestamp('2022-12-22')
    assert traded['open'] == pytest.approx(19100.0)
    assert traded['high'] == pytest.approx(19720.0)
    assert traded['low'] == pytest.approx(18160.0)
    assert traded['close'] == pytest.approx(18310.0)
    assert traded['settle'] == pytest.approx(18540.0)
    assert traded['volume'] == pytest.approx(28742.0)
    assert traded['oi'] == pytest.approx(4710.0)

    untraded = frame.iloc[1]
    assert pd.isna(untraded['open'])
    assert pd.isna(untraded['high'])
    assert pd.isna(untraded['low'])
    assert untraded['close'] == pytest.approx(18355.0)
    assert untraded['oi'] == pytest.approx(507.0)


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'gb18030'])
def test_gfex_csv_handles_encodings_and_quoted_numbers(encoding):
    raw = _gfex_csv_bytes(
        ['20230721,碳酸锂,2401,lc2401,"246,000.00","240,000.00","242,000.00","215,100.00","215,100.00","224,900.00",-30900,-21100,"65,432","20,000",20000,14715656800'],
        title='广州期货交易所期货历史行情表(2023LC)',
        encoding=encoding,
    )
    frame = _clean_contract_bars(sources._read_gfex_csv(raw, 'LC', 'LCFUTURES2023.csv'))
    assert len(frame) == 1
    row = frame.iloc[0]
    assert row['contract'] == 'LC2401'
    assert row['open'] == pytest.approx(240000.0)
    assert row['close'] == pytest.approx(215100.0)
    assert row['volume'] == pytest.approx(65432.0)


def test_gfex_load_bars_reads_multiple_years_and_skips_prelisting_years(tmp_path):
    """LC listed in 2023; if start_year=2022, a 2022 ZIP without LC is skipped cleanly."""
    src = make_source(_GfexSource, 'LC', tmp_path, start_year=2022)
    src.year = 2023
    _write_zip(src.cache_path(2022), {
        'SIFUTURES2022.csv': _gfex_csv_bytes([
            '20221222,工业硅,2308,si2308,18500,19100,19720,18160,18310,18540,-190,40,28742,4710,4710,2664569100',
        ]),
    })
    _write_zip(src.cache_path(2023), {
        'LCFUTURES2023.csv': _gfex_csv_bytes([
            '20230721,碳酸锂,2401,lc2401,246000,240000,242000,215100,215100,224900,-30900,-21100,65432,20000,20000,14715656800',
        ], title='广州期货交易所期货历史行情表(2023LC)'),
    })

    bars = src.load_bars()
    assert len(bars) == 1
    assert bars.iloc[0]['contract'] == 'LC2401'
    assert bars.iloc[0]['date'] == pd.Timestamp('2023-07-21')


def test_gfex_load_bars_without_cache_is_an_actionable_error(tmp_path):
    src = make_source(_GfexSource, 'SI', tmp_path, start_year=2022)
    src.year = 2022
    with pytest.raises(ValueError, match='data_update'):
        src.load_bars()


def test_gfex_sync_caches_settled_past_years_and_refreshes_partial_or_corrupt_ones(tmp_path, monkeypatch):
    src = make_source(_GfexSource, 'SI', tmp_path, start_year=2022)
    src.year = 2025

    # 2022: settled (valid zip, mtime in 2024 > 2022) -> cache hit
    p2022 = src.cache_path(2022)
    _write_zip(p2022, {'SIFUTURES2022.csv': b'ok'})
    ts_2024 = pd.Timestamp('2024-02-01').timestamp()
    os.utime(p2022, (ts_2024, ts_2024))

    # 2023: partial (mtime in Dec 2023 == 2023) -> must refresh
    p2023 = src.cache_path(2023)
    _write_zip(p2023, {'SIFUTURES2023.csv': b'partial'})
    ts_dec2023 = pd.Timestamp('2023-12-20').timestamp()
    os.utime(p2023, (ts_dec2023, ts_dec2023))

    # 2024: corrupt non-zip file (even with mtime in 2025) -> must refresh
    p2024 = src.cache_path(2024)
    with open(p2024, 'wb') as fh:
        fh.write(b'not-a-valid-zip-archive-at-all')
    ts_2025 = pd.Timestamp('2025-02-01').timestamp()
    os.utime(p2024, (ts_2025, ts_2025))

    fetched = []

    def fake_download(url, dest, headers=None):
        fetched.append(url)
        _write_zip(dest, {'SIFUTURES.csv': b'fresh'})

    monkeypatch.setattr(sources, '_gfex_download', fake_download)
    refreshed = src.sync()

    assert '2022' not in refreshed
    assert refreshed == ['2023', '2024', '2025']
    assert not any('2022' in u for u in fetched)
    assert src.failures == []


def test_gfex_current_year_not_yet_published_is_not_a_failure(tmp_path, monkeypatch):
    src = make_source(_GfexSource, 'SI', tmp_path, start_year=2026)
    src.year = 2026

    def missing(url, dest, headers=None):
        raise NoDataForDate(url)

    monkeypatch.setattr(sources, '_gfex_download', missing)
    assert src.sync() == []
    assert src.failures == []


def test_gfex_missing_history_year_is_a_failure(tmp_path, monkeypatch):
    src = make_source(_GfexSource, 'SI', tmp_path, start_year=2022)
    src.year = 2023

    def missing(url, dest, headers=None):
        raise NoDataForDate(url)

    monkeypatch.setattr(sources, '_gfex_download', missing)
    src.sync()
    assert src.failures == ['2022']


def test_gfex_rejects_invalid_zip_and_preserves_existing_cache(tmp_path, monkeypatch):
    src = make_source(_GfexSource, 'SI', tmp_path, start_year=2026)
    src.year = 2026
    path = src.cache_path(2026)
    good_bytes = _gfex_zip_bytes({'SIFUTURES2026.csv': b'good'})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as fh:
        fh.write(good_bytes)

    # Server answers 200 with an HTML error page instead of a ZIP
    monkeypatch.setattr(sources, '_http_bytes', lambda *a, **k: b'<html>maintenance</html>')
    assert src.sync() == []
    assert src.failures == ['2026']
    with open(path, 'rb') as fh:
        assert fh.read() == good_bytes


def test_gfex_fingerprint_detects_backfilled_year_and_ignores_identical_refetch(tmp_path):
    src = make_source(_GfexSource, 'SI', tmp_path, start_year=2022)
    src.year = 2023
    _write_zip(src.cache_path(2023), {'SIFUTURES2023.csv': b'y2023'})
    fp_only_2023 = src.fingerprint()
    assert fp_only_2023 is not None

    # Re-writing identical 2023 bytes keeps the fingerprint unchanged
    _write_zip(src.cache_path(2023), {'SIFUTURES2023.csv': b'y2023'})
    assert src.fingerprint() == fp_only_2023

    # Backfilling 2022 into the shared GFEX cache changes the fingerprint
    _write_zip(src.cache_path(2022), {'SIFUTURES2022.csv': b'y2022'})
    assert src.fingerprint() != fp_only_2023


def test_gfex_concurrent_writers_cannot_corrupt_shared_year_zip(tmp_path):
    """Two GFEX products updating at the same time write the same yearly ZIP."""
    src = make_source(_GfexSource, 'SI', tmp_path, start_year=2026)
    path = src.cache_path(2026)
    zips = {
        tag: _gfex_zip_bytes({f'{tag}FUTURES2026.csv': (tag * 4000).encode('ascii')})
        for tag in ('SI', 'LC', 'PS', 'PT', 'PD', 'LI')
    }
    errors = []
    barrier = threading.Barrier(len(zips))

    def writer(tag: str, payload: bytes):
        try:
            barrier.wait()
            for _ in range(10):
                sources._validate_zip_bytes(payload, tag)
                with sources._atomic_path(path) as tmp_file:
                    with open(tmp_file, 'wb') as fh:
                        fh.write(payload)
        except Exception as exc:      # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(tag, payload))
               for tag, payload in zips.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    with zipfile.ZipFile(path) as zf:
        assert zf.testzip() is None
        assert len(zf.namelist()) == 1
    assert os.listdir(src.dir) == [os.path.basename(path)]


def test_gfex_end_to_end_data_update_builds_raw_and_weighted_csvs(tmp_path, monkeypatch):
    payload_2026 = _gfex_zip_bytes({
        'SIFUTURES2026.csv': _gfex_csv_bytes([
            '20260105,工业硅,2605,si2605,8700,8710,8800,8650,8750,8740,40,30,40000,80000,1000,1748000000',
            '20260105,工业硅,2609,si2609,8800,8810,8900,8750,8850,8840,40,30,10000,20000,500,442000000',
            # untraded blank-OHLC row: kept in SI.csv, excluded from SI_weighted.csv
            '20260105,工业硅,2612,si2612,8900,,,,8900,8900,0,0,0,50,0,0',
        ], title='广州期货交易所期货历史行情表(2026SI)'),
    })

    def fake_http(url, headers=None, min_bytes=0):
        return payload_2026

    monkeypatch.setattr(sources, '_http_bytes', fake_http)
    job = DataUpdate('SI', data_dir=str(tmp_path / 'data'), cache_dir=str(tmp_path / 'cache'))
    job.source.start_year = 2026
    job.source.year = 2026

    raw = job.update()
    assert job.stale_keys == []
    assert list(raw['contract']) == ['SI2605', 'SI2609', 'SI2612']

    weighted = pd.read_csv(job.weighted_path)
    assert len(weighted) == 1
    assert weighted.loc[0, 'close'] == pytest.approx((8750 * 80000 + 8850 * 20000) / 100000)
    assert weighted.loc[0, 'oi'] == pytest.approx(100000)
    assert weighted.loc[0, 'volume'] == pytest.approx(50000)

    # A second run with identical bytes skips rebuild cleanly
    calls = {'load': 0}
    orig_load = job.source.load_bars

    def counted_load():
        calls['load'] += 1
        return orig_load()

    monkeypatch.setattr(job.source, 'load_bars', counted_load)
    job.update()
    assert calls['load'] == 0


# --------------------------------------------------------------------------
# Cross-exchange calendar protection, confirmation retries & CZCE validation
# --------------------------------------------------------------------------

def test_daily_sync_auto_heals_poisoned_no_data_using_peer_exchange_cache(tmp_path):
    """A date falsely saved in DCE's ``no_data`` must be re-fetched and healed
    automatically when SHFE already has a cached trading day for that date."""
    traded, poisoned_day = _early_weekdays(2)

    # Peer exchange (SHFE) has a valid cached bar on poisoned_day
    shfe_dir = tmp_path / 'SHFE'
    shfe_dir.mkdir(parents=True, exist_ok=True)
    with gzip.open(shfe_dir / f'kx{poisoned_day:%Y%m%d}.json.gz', 'wb') as fh:
        fh.write(b'{"o_curinstrument": [{"PRODUCTID": "rb_f"}]}')

    # Pre-seed FAKE's _calendar.json with poisoned_day blacklisted in no_data
    src = _fake(tmp_path, available=[traded.isoformat(), poisoned_day.isoformat()])
    os.makedirs(src.dir, exist_ok=True)
    src._write_calendar({'no_data': [poisoned_day.isoformat()], 'last_checked': TODAY.isoformat()})

    refreshed = src.sync()
    assert poisoned_day.isoformat() in refreshed
    assert poisoned_day.isoformat() not in src._read_calendar()['no_data']
    assert os.path.exists(src.cache_path(poisoned_day))


def test_daily_sync_never_blacklists_peer_confirmed_trading_day_on_empty_response(tmp_path):
    """If an exchange still returns NoDataForDate on a peer-confirmed trading
    day after confirmation retry, record a failure instead of blacklisting it."""
    traded, glitch_day = _early_weekdays(2)

    shfe_dir = tmp_path / 'SHFE'
    shfe_dir.mkdir(parents=True, exist_ok=True)
    with gzip.open(shfe_dir / f'kx{glitch_day:%Y%m%d}.json.gz', 'wb') as fh:
        fh.write(b'{"o_curinstrument": [{"PRODUCTID": "rb_f"}]}')

    src = _fake(tmp_path, available=[traded.isoformat()])
    src.sync()

    assert glitch_day.isoformat() in src.failures
    assert glitch_day.isoformat() not in src._read_calendar()['no_data']
    # Initial attempt + 1 confirmation retry on the peer-confirmed day
    assert src.requested.count(glitch_day.isoformat()) == 2


def test_ambiguous_empty_response_recovers_on_confirmation_retry(tmp_path):
    """DCE / SHFE HTTP-200 empty responses are retried once before blacklisting."""
    flaky_day = _early_weekdays(1)[0]
    attempts = {'n': 0}

    class _AmbiguousStub(_DailyFileSource):
        exchange = 'DCE'
        prefix = 'dayQuotes'
        throttle = 0.0

        def _fetch_day(self, day):
            if day == flaky_day:
                attempts['n'] += 1
                if attempts['n'] == 1:
                    raise NoDataForDate(day.isoformat(), ambiguous=True)
                return b'{"success": true, "data": [{"contractId": "eg2605"}]}'
            raise NoDataForDate(day.isoformat())

        def _extract(self, payload, day):
            return []

    src = _AmbiguousStub(
        symbol='EG',
        meta={'exchange': 'DCE', 'start_year': TODAY.year},
        cache_dir=str(tmp_path),
    )
    refreshed = src.sync()
    assert attempts['n'] == 2
    assert flaky_day.isoformat() in refreshed
    assert flaky_day.isoformat() not in src._read_calendar()['no_data']


def test_czce_rejects_html_error_page_and_preserves_existing_cache(tmp_path, monkeypatch):
    """An HTTP 200 HTML error page (> 64 bytes) must not overwrite a good CZCE file."""
    src = make_source(sources._CzceSource, 'SA', tmp_path)
    src.year = src.start_year
    path = src.cache_path(src.year)
    good = (
        '郑州商品交易所期货历史行情\n'
        '交易日期|合约代码|昨结算|今开盘|最高价|最低价|今收盘|今结算|成交量(手)|持仓量\n'
        '2026-01-05|SA605|1500|1510|1520|1490|1505|1506|10000|50000\n'
    ).encode('utf-8')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as fh:
        fh.write(good)

    monkeypatch.setattr(
        sources, '_http_bytes',
        lambda *a, **k: b'<html><body><h1>503 Service Unavailable</h1></body></html>' * 3,
    )
    assert src.sync() == []
    assert src.failures == [str(src.year)]
    with open(path, 'rb') as fh:
        assert fh.read() == good


def test_czce_corrupt_past_year_cache_is_refreshed_and_fingerprint_tracks_all_years(tmp_path, monkeypatch):
    src = make_source(sources._CzceSource, 'SA', tmp_path)
    src.start_year = 2024
    src.year = 2025
    p2024 = src.cache_path(2024)
    os.makedirs(os.path.dirname(p2024), exist_ok=True)

    # Corrupt 2024 file even with mtime in 2025 -> must NOT be a cache hit
    with open(p2024, 'wb') as fh:
        fh.write(b'<html>corrupt html page longer than sixty-four bytes for test</html>')
    ts_2025 = pd.Timestamp('2025-02-01').timestamp()
    os.utime(p2024, (ts_2025, ts_2025))

    valid_2024 = (
        '交易日期|合约代码|今开盘|最高价|最低价|今收盘|今结算|成交量(手)|持仓量\n'
        '2024-01-05|SA405|1500|1510|1490|1505|1506|10000|50000\n'
    ).encode('utf-8')
    valid_2025 = (
        '交易日期|合约代码|今开盘|最高价|最低价|今收盘|今结算|成交量(手)|持仓量\n'
        '2025-01-05|SA505|1500|1510|1490|1505|1506|10000|50000\n'
    ).encode('utf-8')

    fetched = []

    def fake_bytes(url, headers=None, min_bytes=0):
        fetched.append(url)
        return valid_2024 if '2024' in url else valid_2025

    monkeypatch.setattr(sources, '_http_bytes', fake_bytes)
    refreshed = src.sync()
    assert refreshed == ['2024', '2025']
    assert src.failures == []

    # Fingerprint must change if a past year changes even when current year is unchanged
    fp_before = src.fingerprint()
    with open(p2024, 'wb') as fh:
        fh.write(valid_2024 + b'2024-01-08|SA405|1510|1520|1500|1515|1516|12000|51000\n')
    assert src.fingerprint() != fp_before



