"""Tests for cross-exchange calendar consistency and data integrity validation."""

from __future__ import annotations

import gzip
import json
import os
import zipfile

import pytest

from datafeed import data_update
from datafeed.validation import (
    format_validation_report,
    purge_poisoned_calendar,
    validate_dataset,
)


def _write_csv(path, header: str, rows: list[str]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='') as fh:
        fh.write(header + '\n')
        for r in rows:
            fh.write(r + '\n')


def _write_product_data(data_dir, symbol: str, dates: list[str], *, bad_ohlc_date: str | None = None) -> None:
    w_rows = []
    r_rows = []
    for dt in dates:
        if dt == bad_ohlc_date:
            w_rows.append(f'{dt},100,90,110,105,104,1000,500')
        else:
            w_rows.append(f'{dt},100,110,90,105,104,1000,500')
        r_rows.append(f'{dt},{symbol}2605,100,110,90,105,1000,500,104')
    _write_csv(
        os.path.join(data_dir, f'{symbol}_weighted.csv'),
        'date,open,high,low,close,settle,oi,volume',
        w_rows,
    )
    _write_csv(
        os.path.join(data_dir, f'{symbol}.csv'),
        'date,contract,open,high,low,close,oi,volume,settle',
        r_rows,
    )


def _write_calendar(cache_dir, exchange: str, no_data: list[str]) -> str:
    cal_dir = os.path.join(cache_dir, exchange)
    os.makedirs(cal_dir, exist_ok=True)
    path = os.path.join(cal_dir, '_calendar.json')
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump({'no_data': no_data, 'last_checked': '2026-12-25'}, fh)
    return path


def test_validate_clean_multi_exchange_dataset(tmp_path):
    data_dir = str(tmp_path / 'data')
    cache_dir = str(tmp_path / 'cache')
    days = ['2026-11-04', '2026-11-05', '2026-11-06']
    _write_product_data(data_dir, 'RB', days)   # SHFE
    _write_product_data(data_dir, 'MA', days)   # CZCE
    _write_product_data(data_dir, 'EG', days)   # DCE
    _write_product_data(data_dir, 'SI', days)   # GFEX

    report = validate_dataset(data_dir=data_dir, cache_dir=cache_dir)
    assert report['ok'] is True
    assert report['exchange_gaps'] == {}
    assert report['poisoned_calendar'] == {}
    assert report['corrupt_cache'] == {}
    assert report['checked_symbols'] == 4
    assert all(p['ok'] for p in report['products'])


def test_validate_detects_dce_missing_day_and_poisoned_calendar(tmp_path):
    """Exact regression test for the 2026-11-05 VPS DCE incident."""
    data_dir = str(tmp_path / 'data')
    cache_dir = str(tmp_path / 'cache')
    full_days = ['2026-11-04', '2026-11-05', '2026-11-06']
    dce_days = ['2026-11-04', '2026-11-06']

    _write_product_data(data_dir, 'RB', full_days)   # SHFE
    _write_product_data(data_dir, 'MA', full_days)   # CZCE
    _write_product_data(data_dir, 'EG', dce_days)    # DCE
    _write_product_data(data_dir, 'V', dce_days)     # DCE
    cal_path = _write_calendar(cache_dir, 'DCE', ['2026-10-01', '2026-11-05'])

    # Even validating a single DCE symbol consults peer exchanges on disk.
    report = validate_dataset(['EG'], data_dir=data_dir, cache_dir=cache_dir)
    assert report['ok'] is False
    assert report['exchange_gaps'] == {'DCE': ['2026-11-05']}
    assert report['poisoned_calendar'] == {'DCE': ['2026-11-05']}
    eg_rep = report['products'][0]
    assert eg_rep['symbol'] == 'EG'
    assert eg_rep['missing_dates'] == ['2026-11-05']
    assert eg_rep['ok'] is False

    text = format_validation_report(report)
    assert '2026-11-05' in text
    assert 'DCE' in text

    # Purging removes only the peer-confirmed trading day, keeping real holiday 2026-10-01.
    removed = purge_poisoned_calendar(cache_dir=cache_dir, data_dir=data_dir)
    assert removed == {'DCE': ['2026-11-05']}
    with open(cal_path, encoding='utf-8') as fh:
        assert json.load(fh)['no_data'] == ['2026-10-01']


def test_validate_detects_lagging_exchange_and_ohlc_errors(tmp_path):
    data_dir = str(tmp_path / 'data')
    cache_dir = str(tmp_path / 'cache')
    _write_product_data(data_dir, 'RB', ['2026-11-04', '2026-11-05', '2026-11-06'])
    _write_product_data(data_dir, 'MA', ['2026-11-04', '2026-11-05', '2026-11-06'])
    _write_product_data(data_dir, 'SI', ['2026-11-04', '2026-11-05'], bad_ohlc_date='2026-11-04')

    report = validate_dataset(['RB', 'MA', 'SI'], data_dir=data_dir, cache_dir=cache_dir)
    assert report['ok'] is False
    si_rep = next(p for p in report['products'] if p['symbol'] == 'SI')
    assert si_rep['lagging_dates'] == ['2026-11-06']
    assert len(si_rep['ohlc_issues']) == 1
    assert '2026-11-04' in si_rep['ohlc_issues'][0]


def test_validate_detects_corrupt_cache_files_across_exchanges(tmp_path):
    data_dir = str(tmp_path / 'data')
    cache_dir = str(tmp_path / 'cache')
    days = ['2026-11-04', '2026-11-05']
    _write_product_data(data_dir, 'RB', days)
    _write_product_data(data_dir, 'MA', days)

    # Corrupt DCE gzip (zero bytes), corrupt CZCE txt (HTML), corrupt GFEX zip
    os.makedirs(os.path.join(cache_dir, 'DCE'), exist_ok=True)
    with open(os.path.join(cache_dir, 'DCE', 'dayQuotes20261105.json.gz'), 'wb') as fh:
        fh.write(b'')
    # Healthy SHFE gzip must not be flagged
    os.makedirs(os.path.join(cache_dir, 'SHFE'), exist_ok=True)
    with gzip.open(os.path.join(cache_dir, 'SHFE', 'kx20261105.json.gz'), 'wb') as fh:
        fh.write(b'{"o_curinstrument": [{"PRODUCTID": "rb_f"}]}')

    os.makedirs(os.path.join(cache_dir, 'CZCE'), exist_ok=True)
    with open(os.path.join(cache_dir, 'CZCE', 'MA2026.txt'), 'wb') as fh:
        fh.write(b'<html><body>502 Bad Gateway - Maintenance Page</body></html>' * 3)

    os.makedirs(os.path.join(cache_dir, 'GFEX'), exist_ok=True)
    with open(os.path.join(cache_dir, 'GFEX', 'ALLFUTURES2026_CSV.zip'), 'wb') as fh:
        fh.write(b'not-a-zip')
    with zipfile.ZipFile(os.path.join(cache_dir, 'GFEX', 'ALLFUTURES2025_CSV.zip'), 'w') as zf:
        zf.writestr('SIFUTURES2025.csv', 'ok')

    report = validate_dataset(['RB', 'MA'], data_dir=data_dir, cache_dir=cache_dir)
    assert report['ok'] is False
    assert report['corrupt_cache'] == {
        'DCE': ['dayQuotes20261105.json.gz'],
        'CZCE': ['MA2026.txt'],
        'GFEX': ['ALLFUTURES2026_CSV.zip'],
    }


def test_cli_verify_exits_zero_when_clean_and_nonzero_on_gap(tmp_path, monkeypatch, capsys):
    data_dir = str(tmp_path / 'data')
    cache_dir = str(tmp_path / 'cache')
    monkeypatch.setattr(data_update, 'DATA_DIR', data_dir)
    monkeypatch.setattr(data_update, 'CACHE_DIR', cache_dir)

    _write_product_data(data_dir, 'RB', ['2026-11-04', '2026-11-05', '2026-11-06'])
    _write_product_data(data_dir, 'MA', ['2026-11-04', '2026-11-05', '2026-11-06'])
    _write_product_data(data_dir, 'EG', ['2026-11-04', '2026-11-05', '2026-11-06'])

    data_update.main(['--verify'])
    assert 'OK:' in capsys.readouterr().out

    # Break EG by removing 2026-11-05
    _write_product_data(data_dir, 'EG', ['2026-11-04', '2026-11-06'])
    with pytest.raises(SystemExit):
        data_update.main(['--verify'])
    assert '2026-11-05' in capsys.readouterr().out


def test_web_api_data_validate_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from web.app import app
    from web.routers import data as data_router

    data_dir = str(tmp_path / 'data')
    cache_dir = str(tmp_path / 'cache')
    _write_product_data(data_dir, 'RB', ['2026-11-04', '2026-11-05', '2026-11-06'])
    _write_product_data(data_dir, 'MA', ['2026-11-04', '2026-11-05', '2026-11-06'])
    _write_product_data(data_dir, 'EG', ['2026-11-04', '2026-11-06'])

    monkeypatch.setattr(
        data_router,
        'validate_dataset',
        lambda target=None: validate_dataset(target, data_dir=data_dir, cache_dir=cache_dir),
    )
    client = TestClient(app, base_url='http://localhost')
    resp = client.get('/api/data/validate?symbols=EG')
    assert resp.status_code == 200
    body = resp.json()
    assert body['ok'] is False
    assert body['exchange_gaps'] == {'DCE': ['2026-11-05']}
    assert body['products'][0]['missing_dates'] == ['2026-11-05']

