"""FastAPI integration tests for factor mining, expression sandbox, candidate preview, and export."""

from __future__ import annotations

import os
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from web import config as web_config
from web import store
from web.app import app
from web.jobs import manager as job_manager
from web.marketcache import cache as market_cache
from tests.test_factor_eval import _monotonic_trend_market


@pytest.fixture()
def api_client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'DB_PATH', str(tmp_path / 'test.db'))
    monkeypatch.setattr(store, 'WEB_RESULTS_DIR', str(tmp_path / 'results'))
    monkeypatch.setattr(web_config, 'FACTORS_DIR', str(tmp_path / 'factors'))
    store.close()
    client = TestClient(app, base_url='http://127.0.0.1:8888')
    yield client
    store.close()


def _wait_job(client: TestClient, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f'/api/jobs/{job_id}')
        assert r.status_code == 200
        data = r.json()
        if data['status'] in ('done', 'error', 'cancelled'):
            return data
        time.sleep(0.05)
    raise AssertionError(f'Job {job_id} did not finish within {timeout}s')


def test_mining_meta_and_validation_errors(api_client: TestClient):
    r = api_client.get('/api/mining/meta')
    assert r.status_code == 200
    meta = r.json()
    assert len(meta['feature_groups']) == 3
    assert len(meta['op_groups']) == 5
    assert 'ewmac' in meta['protected_keys']

    # CS with 1 symbol -> 422
    r1 = api_client.post('/api/mining/run', json={
        'symbols': ['SA'],
        'start': '2024-01-01',
        'end': '2024-12-31',
        'mode': 'cs',
    })
    assert r1.status_code == 422

    # Invalid custom seed syntax -> 422
    r2 = api_client.post('/api/mining/run', json={
        'symbols': ['SA', 'FG'],
        'start': '2024-01-01',
        'end': '2024-12-31',
        'mode': 'ts',
        'custom_seeds': ['cs_rank(carry)'],
    })
    assert r2.status_code == 422


def test_mining_run_and_lazy_candidate_chart_series(api_client: TestClient):
    market = _monotonic_trend_market(220)
    with patch.object(market_cache, 'get', return_value=market):
        r = api_client.post('/api/mining/run', json={
            'symbols': list(market.symbols),
            'start': '2024-01-01',
            'end': '2024-08-15',
            'mode': 'cs',
            'method': 'hybrid',
            'horizon': 5,
            'rebalance_days': 5,
            'windows': [5, 10, 20],
            'population_size': 24,
            'generations': 2,
            'exclude_library_redundant': False,
            'top_k': 6,
        })
        assert r.status_code == 200
        payload = r.json()
        job = _wait_job(api_client, payload['job_id'])
        assert job['status'] == 'done'

        run_id = payload['run_id']
        run_r = api_client.get(f'/api/runs/{run_id}')
        assert run_r.status_code == 200
        run_data = run_r.json()
        assert run_data['kind'] == 'mine'
        report = run_data['mine_report']
        assert report is not None
        assert len(report['candidates']) >= 1

        # Lazy candidate series for temporary main-chart sub-pane overlay
        cand_id = report['candidates'][0]['id']
        s_r = api_client.get(f'/api/runs/{run_id}/mine/{cand_id}/series/SA')
        assert s_r.status_code == 200
        s_data = s_r.json()
        assert s_data['symbol'] == 'SA'
        assert s_data['candidate_id'] == cand_id
        assert len(s_data['dates']) == market.n_bars
        assert len(s_data['signal']) == market.n_bars
        assert s_data['splits']['oos_start']

        # Missing candidate / symbol -> 404
        assert api_client.get(f'/api/runs/{run_id}/mine/no_such/series/SA').status_code == 404
        assert api_client.get(f'/api/runs/{run_id}/mine/{cand_id}/series/ZZ').status_code == 404

        # Filter runs by kind=mine
        listed = api_client.get('/api/runs?kind=mine')
        assert listed.status_code == 200
        assert any(item['id'] == run_id for item in listed.json())


def test_eval_expr_sandbox_success_and_structured_error(api_client: TestClient):
    market = _monotonic_trend_market(200)
    with patch.object(market_cache, 'get', return_value=market):
        ok = api_client.post('/api/mining/eval-expr', json={
            'expr': 'cs_rank(ts_returns(close, 10))',
            'symbols': list(market.symbols),
            'start': '2024-01-01',
            'end': '2024-08-01',
            'mode': 'cs',
            'horizon': 5,
            'preview_symbol': 'SA',
        })
        assert ok.status_code == 200
        body = ok.json()
        assert body['candidate']['oos']['rank_ic_mean'] > 0.5
        assert body['preview_series']['symbol'] == 'SA'

        bad = api_client.post('/api/mining/eval-expr', json={
            'expr': 'ts_sma(close, volume)',
            'symbols': list(market.symbols),
            'start': '2024-01-01',
            'end': '2024-08-01',
            'mode': 'cs',
        })
        assert bad.status_code == 422
        detail = bad.json()['detail']
        assert detail['kind'] == 'type'


def test_export_preview_write_guards_and_conflict(api_client: TestClient, tmp_path):
    # Protected built-in key -> 422
    r_prot = api_client.post('/api/mining/export/preview', json={
        'key': 'ewmac',
        'expr': 'ts_returns(close, 20)',
        'mode': 'both',
    })
    assert r_prot.status_code == 422

    # Path traversal key -> 422
    r_trav = api_client.post('/api/mining/export', json={
        'key': '../evil',
        'expr': 'ts_returns(close, 20)',
        'mode': 'both',
    })
    assert r_trav.status_code == 422

    # Dry-run preview works cleanly
    prev = api_client.post('/api/mining/export/preview', json={
        'key': 'gp_demo_carry',
        'expr': 'cs_rank(ts_zscore(carry, 30))',
        'label': 'GP Demo Carry',
        'category': 'carry',
        'mode': 'cs',
        'direction': 1,
        'parameterize_windows': True,
    })
    assert prev.status_code == 200
    pdata = prev.json()
    assert pdata['exists'] is False
    assert pdata['class_name'] == 'GpDemoCarryFactor'
    assert 'class GpDemoCarryFactor(Factor):' in pdata['code']
    assert pdata['params'] == {'w1': 30}

    # Active job blocks export with 409
    with patch.object(job_manager, 'any_active', return_value=True):
        r409 = api_client.post('/api/mining/export', json={
            'key': 'gp_demo_carry',
            'expr': 'cs_rank(ts_zscore(carry, 30))',
            'mode': 'cs',
        })
        assert r409.status_code == 409

    # Real export writes to monkeypatched tmp_path/factors/gp_demo_carry.py
    with patch('web.routers.mining.reload_package') as mock_reload:
        exp = api_client.post('/api/mining/export', json={
            'key': 'gp_demo_carry',
            'expr': 'cs_rank(ts_zscore(carry, 30))',
            'label': 'GP Demo Carry',
            'category': 'carry',
            'mode': 'cs',
            'direction': 1,
            'parameterize_windows': True,
        })
        assert exp.status_code == 200
        assert exp.json()['exported'] is True
        mock_reload.assert_called_once()
        written = tmp_path / 'factors' / 'gp_demo_carry.py'
        assert os.path.isfile(written)

        # Duplicate export without overwrite_custom -> 409
        dup = api_client.post('/api/mining/export', json={
            'key': 'gp_demo_carry',
            'expr': 'cs_rank(ts_zscore(carry, 20))',
            'mode': 'cs',
            'overwrite_custom': False,
        })
        assert dup.status_code == 409

        # With overwrite_custom=True -> 200
        ov = api_client.post('/api/mining/export', json={
            'key': 'gp_demo_carry',
            'expr': 'cs_rank(ts_zscore(carry, 20))',
            'mode': 'cs',
            'overwrite_custom': True,
        })
        assert ov.status_code == 200

    # Failed module load after write must roll back the newly written file and return 422
    calls = 0

    def _fail_first_reload(_pkg, _base, on_error=None):
        nonlocal calls
        calls += 1
        if calls == 1 and on_error is not None:
            on_error('factors.gp_broken_export', RuntimeError('boom'))

    with patch('web.routers.mining.reload_package', side_effect=_fail_first_reload):
        fail_res = api_client.post('/api/mining/export', json={
            'key': 'gp_broken_export',
            'expr': 'cs_rank(ts_zscore(carry, 20))',
            'mode': 'cs',
        })
        assert fail_res.status_code == 422
        assert calls == 2
        assert not os.path.exists(tmp_path / 'factors' / 'gp_broken_export.py')
