"""FastAPI integration tests for factor catalog, reload lock, evaluation, and runs API."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from web import store
from web.app import app
from web.jobs import manager as job_manager
from tests.test_factor_eval import _monotonic_trend_market


@pytest.fixture()
def api_client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'DB_PATH', str(tmp_path / 'test.db'))
    monkeypatch.setattr(store, 'WEB_RESULTS_DIR', str(tmp_path / 'results'))
    store.close()
    client = TestClient(app, base_url='http://127.0.0.1:8888')
    yield client
    store.close()


def _wait_job(client: TestClient, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f'/api/jobs/{job_id}')
        assert r.status_code == 200
        data = r.json()
        if data['status'] in ('done', 'error', 'cancelled'):
            return data
        time.sleep(0.05)
    raise AssertionError(f'Job {job_id} did not finish within {timeout}s')


def test_factor_catalog_and_single_get(api_client: TestClient):
    r = api_client.get('/api/factors')
    assert r.status_code == 200
    items = r.json()
    keys = {item['key'] for item in items}
    assert {'vol_adj_momentum', 'term_structure_carry', 'ewmac', 'basis_momentum'}.issubset(keys)

    one = api_client.get('/api/factors/ewmac')
    assert one.status_code == 200
    body = one.json()
    assert body['key'] == 'ewmac'
    assert body['category'] == 'momentum'
    assert 'fast' in body['space']

    missing = api_client.get('/api/factors/does_not_exist')
    assert missing.status_code == 404


def test_factor_reload_and_conflict_guard(api_client: TestClient):
    r = api_client.post('/api/factors/reload')
    assert r.status_code == 200
    assert r.json()['reloaded'] is True

    with patch.object(job_manager, 'any_active', return_value=True):
        r409 = api_client.post('/api/factors/reload')
        assert r409.status_code == 409


def test_factor_evaluate_validation_errors(api_client: TestClient):
    # Unknown factor -> 422
    r = api_client.post('/api/factors/evaluate', json={
        'factors': [{'key': 'nonexistent', 'weight': 1.0}],
        'symbols': ['SA', 'FG'],
        'start': '2024-01-01',
        'end': '2024-06-01',
    })
    assert r.status_code == 422

    # Out-of-range param -> 422
    r2 = api_client.post('/api/factors/evaluate', json={
        'factors': [{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 9999}}],
        'symbols': ['SA', 'FG'],
        'start': '2024-01-01',
        'end': '2024-06-01',
    })
    assert r2.status_code == 422

    # Inverted date window -> 422
    r3 = api_client.post('/api/factors/evaluate', json={
        'factors': [{'key': 'ewmac', 'weight': 1.0}],
        'symbols': ['SA', 'FG'],
        'start': '2025-01-01',
        'end': '2024-01-01',
    })
    assert r3.status_code == 422

    # CS mode with 1 symbol -> 422
    r4 = api_client.post('/api/factors/evaluate', json={
        'factors': [{'key': 'ewmac', 'weight': 1.0}],
        'symbols': ['SA'],
        'start': '2024-01-01',
        'end': '2024-06-01',
        'mode': 'cs',
    })
    assert r4.status_code == 422

    # Mode-incompatible factor (vol_compression is CS-only) in TS mode -> 422
    r5 = api_client.post('/api/factors/evaluate', json={
        'factors': [{'key': 'vol_compression', 'weight': 1.0}],
        'symbols': ['SA', 'FG'],
        'start': '2024-01-01',
        'end': '2024-06-01',
        'mode': 'ts',
    })
    assert r5.status_code == 422

    # Cross-sectional preprocess in TS mode -> 422
    r6 = api_client.post('/api/factors/evaluate', json={
        'factors': [{'key': 'ewmac', 'weight': 1.0}],
        'symbols': ['SA', 'FG'],
        'start': '2024-01-01',
        'end': '2024-06-01',
        'mode': 'ts',
        'preprocess': 'rank',
    })
    assert r6.status_code == 422


def test_factor_evaluate_end_to_end_and_runs_endpoints(api_client: TestClient):
    market = _monotonic_trend_market(140)
    with patch('web.routers.factors.market_cache.get', return_value=market):
        r = api_client.post('/api/factors/evaluate', json={
            'factors': [
                {'key': 'vol_adj_momentum', 'weight': 1.0, 'params': {'lookback': 20, 'skip': 0, 'vol_window': 10}},
                {'key': 'term_structure_carry', 'weight': 1.0, 'params': {'smooth': 3}},
            ],
            'symbols': list(market.symbols),
            'start': '2024-01-01',
            'end': '2024-06-01',
            'mode': 'cs',
            'combine_method': 'weighted',
            'horizons': [1, 5],
            'rebalance_days': 5,
            'n_quantiles': 3,
            'check_library_corr': True,
        })
        assert r.status_code == 200
        payload = r.json()
        job_id, run_id = payload['job_id'], payload['run_id']
        job = _wait_job(api_client, job_id)
        assert job['status'] == 'done', job.get('error')

    # Runs list filtered by kind=factor
    listed = api_client.get('/api/runs?kind=factor')
    assert listed.status_code == 200
    rows = listed.json()
    assert len(rows) == 1
    assert rows[0]['id'] == run_id
    assert rows[0]['kind'] == 'factor'
    assert rows[0]['metrics']['rank_ic_mean'] > 0.8

    # Run detail includes factor_report + symbols_with_factor
    detail = api_client.get(f'/api/runs/{run_id}')
    assert detail.status_code == 200
    d = detail.json()
    assert d['factor_report']['mode'] == 'cs'
    assert len(d['factor_report']['component_stats']) == 2
    assert d['factor_report']['corr_matrix'] is not None
    assert d['factor_report']['library_corr'] is not None
    assert set(d['symbols_with_factor']) == set(market.symbols)

    # Lazy per-symbol factor series endpoint for SuperChart overlay
    series = api_client.get(f'/api/runs/{run_id}/factor/SA')
    assert series.status_code == 200
    s_body = series.json()
    assert s_body['symbol'] == 'SA'
    assert len(s_body['dates']) == 140
    assert len(s_body['signal']) == 140

    missing_sym = api_client.get(f'/api/runs/{run_id}/factor/NOPE')
    assert missing_sym.status_code == 404


def test_factor_evaluate_ts_threshold_validation_and_end_to_end(api_client: TestClient):
    for bad_thresh in (-0.1, 2.5):
        r_bad = api_client.post('/api/factors/evaluate', json={
            'factors': [{'key': 'ewmac', 'weight': 1.0}],
            'symbols': ['SA', 'FG'],
            'start': '2024-01-01',
            'end': '2024-06-01',
            'mode': 'ts',
            'ts_threshold': bad_thresh,
        })
        assert r_bad.status_code == 422

    market = _monotonic_trend_market(140)
    with patch('web.routers.factors.market_cache.get', return_value=market):
        r = api_client.post('/api/factors/evaluate', json={
            'factors': [{'key': 'ewmac', 'weight': 1.0, 'params': {'fast': 5, 'slow': 20, 'vol_window': 10}}],
            'symbols': list(market.symbols),
            'start': '2024-01-01',
            'end': '2024-06-01',
            'mode': 'ts',
            'preprocess': 'forecast',
            'horizons': [1, 5],
            'rebalance_days': 5,
            'n_quantiles': 3,
            'ts_threshold': 1.05,
        })
        assert r.status_code == 200
        payload = r.json()
        job = _wait_job(api_client, payload['job_id'])
        assert job['status'] == 'done', job.get('error')
        run_id = payload['run_id']

    detail = api_client.get(f'/api/runs/{run_id}')
    assert detail.status_code == 200
    d = detail.json()
    assert d['config']['ts_threshold'] == pytest.approx(1.05)
    assert d['factor_report']['mode'] == 'ts'
    assert d['factor_report']['ts_threshold'] == pytest.approx(1.05)
    assert 0.0 <= d['factor_report']['summary']['active_pct'] < 100.0
    assert all('active_pct' in row for row in d['factor_report']['by_symbol'])
