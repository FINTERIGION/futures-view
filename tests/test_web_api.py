"""Web panel backend: JSON serialization safety, product registry CRUD
through the API, the job manager's lifecycle, and one real end-to-end
backtest run through the HTTP surface.

Two isolation fixtures below matter more than they look: without them, a
test posting to ``/api/products`` would overwrite the repo's real
``datafeed/products.json`` and leave every other test in the session (and
the working tree) looking at throwaway data. See each fixture's docstring
for the mechanism -- it relies on how ``save_registry``/``web.store``
resolve their default paths as module globals at *call* time, not at
function-definition time, which is what makes monkeypatching the module
attribute (rather than passing an explicit path through five layers of
router code) actually take effect.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

import datafeed.products as products_module
import web.jobs as jobs_module
import web.marketcache as marketcache_module
import web.store as store_module
from tests.conftest import build_trending_market
from web.app import app
from web.config import STATIC_DIR
from web.jobs import JobManager
from web.schemas import BacktestRequest, DataUpdateRequest
from web.serialize import annotate_inf_metrics, jsonable

_VALID_PRODUCT = {
    'exchange': 'CZCE',
    'name': 'test_product',
    'name_zh': '测试品种',
    'start_year': 2020,
    'main_months': [1, 5, 9],
    'multiplier': 10,
    'tick_size': 1.0,
    'margin_rate': 0.12,
    'commission_rate': 0.0001,
}


@pytest.fixture
def client():
    """``base_url`` names a host the app will actually answer to.

    ``TestClient``'s own default is ``http://testserver``, and the app refuses
    a Host header outside ``web.config.allowed_hosts`` -- so leaving it at the
    default would have every test in this module exercise the rejection path
    rather than the endpoint it means to. A browser reaching the panel sends
    one of these names too, so this is the realistic header, not a workaround.
    """
    return TestClient(app, base_url='http://localhost')


@pytest.fixture(autouse=True)
def isolated_registry(tmp_path, monkeypatch):
    """Redirect every ``save_registry``/``reload_registry`` call made during
    a test at a throwaway copy of the registry, and restore the real
    in-memory ``PRODUCTS`` afterward.

    ``save_registry`` resolves its default write path as ``path or
    REGISTRY_PATH``, with ``REGISTRY_PATH`` looked up as a bare name in
    ``datafeed.products``'s own globals at call time -- so monkeypatching
    the module attribute here redirects every caller (the products router
    included), regardless of how each imported the function.
    """
    registry_path = tmp_path / 'products.json'
    registry_path.write_text(
        json.dumps({code: dict(meta) for code, meta in products_module.PRODUCTS.items()}),
        encoding='utf-8',
    )
    monkeypatch.setattr(products_module, 'REGISTRY_PATH', str(registry_path))

    snapshot = {code: dict(meta) for code, meta in products_module.PRODUCTS.items()}
    order = list(products_module.PRODUCTS)
    yield
    products_module.PRODUCTS.clear()
    products_module.PRODUCTS.update({code: snapshot[code] for code in order})


@pytest.fixture(autouse=True)
def synthetic_market(monkeypatch):
    """Serve every run in this module a synthetic market instead of reading
    `data/*.csv`.

    Those CSVs are gitignored, so they exist on the machine that downloaded
    them and nowhere else -- a fresh clone and CI both have an empty `data/`,
    which used to make the two end-to-end tests below pass locally and fail
    on checkout. What they actually cover is the HTTP surface and the
    job/store/serialization plumbing above the engine, none of which cares
    whether the bars are real; the feed itself is covered by
    `test_data_update` and `test_sources`.

    Patched on the cache singleton the routers already hold a reference to,
    which is the one seam every run type funnels through.
    """
    built = {}

    def fake_get(symbols, start, end, update=False):
        key = tuple(sorted(symbols))
        if key not in built:
            built[key] = build_trending_market(key)
        return built[key]

    monkeypatch.setattr(marketcache_module.cache, 'get', fake_get)


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Point the run-history SQLite index and artifact directory at a tmp
    path, and drop the cached connection so the next call reconnects there.
    """
    monkeypatch.setattr(store_module, 'DB_PATH', str(tmp_path / 'webpanel_test.db'))
    monkeypatch.setattr(store_module, 'WEB_RESULTS_DIR', str(tmp_path / 'web_results'))
    monkeypatch.setattr(store_module, '_conn', None)
    yield
    monkeypatch.setattr(store_module, '_conn', None)


# ---------------------------------------------------------------------
# Serialization safety
# ---------------------------------------------------------------------

def test_jsonable_produces_valid_json_for_inf_nan_dates_and_numpy():
    import datetime

    import numpy as np

    payload = {
        'inf': float('inf'), 'neg_inf': float('-inf'), 'nan': float('nan'),
        'date': datetime.date(2024, 1, 1),
        'np_float': np.float64(1.5), 'np_int': np.int64(3), 'np_arr': np.array([1, 2]),
        'nested': [1, {'x': float('nan')}],
    }
    text = json.dumps(jsonable(payload))       # must not raise, must be strict-JSON
    back = json.loads(text)
    assert back['inf'] is None
    assert back['neg_inf'] is None
    assert back['nan'] is None
    assert back['date'] == '2024-01-01'
    assert back['np_float'] == 1.5
    assert back['np_arr'] == [1, 2]


def test_annotate_inf_metrics_flags_positive_infinity_only():
    metrics = {'calmar_ratio': float('inf'), 'profit_factor': 2.0, 'profit_loss_ratio': float('-inf')}
    out = annotate_inf_metrics(metrics)
    json.dumps(out)  # must be strict-JSON-safe
    assert out['calmar_ratio'] is None and out['calmar_ratio_is_inf'] is True
    assert out['profit_factor'] == 2.0 and out['profit_factor_is_inf'] is False
    assert out['profit_loss_ratio'] is None and out['profit_loss_ratio_is_inf'] is False  # -inf, not +inf


# ---------------------------------------------------------------------
# Product registry CRUD through the API
# ---------------------------------------------------------------------

def test_list_products_matches_registry(client):
    resp = client.get('/api/products')
    assert resp.status_code == 200
    codes = {row['code'] for row in resp.json()}
    assert codes == set(products_module.PRODUCTS)


def test_create_get_update_delete_product_round_trip(client):
    resp = client.post('/api/products/ZZ', json=_VALID_PRODUCT)
    assert resp.status_code == 201, resp.text
    assert resp.json()['code'] == 'ZZ'

    resp = client.get('/api/products/ZZ')
    assert resp.status_code == 200
    assert resp.json()['name_zh'] == '测试品种'

    updated = dict(_VALID_PRODUCT, margin_rate=0.20)
    resp = client.put('/api/products/ZZ', json=updated)
    assert resp.status_code == 200
    assert resp.json()['margin_rate'] == pytest.approx(0.20)

    resp = client.delete('/api/products/ZZ')
    assert resp.status_code == 200
    assert resp.json()['deleted'] == 'ZZ'

    resp = client.get('/api/products/ZZ')
    assert resp.status_code == 404


def test_create_duplicate_product_is_rejected(client):
    resp = client.post('/api/products/SA', json=_VALID_PRODUCT)
    assert resp.status_code == 409


def test_create_product_with_bad_tick_size_is_422(client):
    bad = dict(_VALID_PRODUCT, tick_size=-1)
    resp = client.post('/api/products/YY', json=bad)
    assert resp.status_code == 422
    assert 'tick_size' in resp.json()['detail']


def test_create_product_with_neither_commission_mode_is_422(client):
    bad = dict(_VALID_PRODUCT)
    bad.pop('commission_rate')
    resp = client.post('/api/products/YY', json=bad)
    assert resp.status_code == 422


def test_update_unknown_product_is_404(client):
    resp = client.put('/api/products/NOPE', json=_VALID_PRODUCT)
    assert resp.status_code == 404


def test_product_write_is_refused_while_a_job_is_running(client):
    import threading

    from web.jobs import manager as job_manager

    release = threading.Event()

    def blocking(job):
        release.wait(timeout=5)
        return None

    job = job_manager.submit('test_lock', blocking)
    try:
        for _ in range(50):
            if job.status == 'running':
                break
            time.sleep(0.02)
        assert job.status == 'running'

        resp = client.post('/api/products/YY', json=_VALID_PRODUCT)
        assert resp.status_code == 409
    finally:
        release.set()
        for _ in range(50):
            if job.status != 'running':
                break
            time.sleep(0.02)


# ---------------------------------------------------------------------
# Job manager
# ---------------------------------------------------------------------

def test_job_manager_runs_to_completion_and_reports_result():
    mgr = JobManager(max_workers=1)
    job = mgr.submit('unit', lambda j: {'ok': True})
    for _ in range(100):
        if job.status in ('done', 'error'):
            break
        time.sleep(0.02)
    assert job.status == 'done'
    assert job.result == {'ok': True}


def test_job_manager_captures_exceptions_as_error_status():
    mgr = JobManager(max_workers=1)

    def boom(job):
        raise ValueError('kaboom')

    job = mgr.submit('unit', boom)
    for _ in range(100):
        if job.status in ('done', 'error'):
            break
        time.sleep(0.02)
    assert job.status == 'error'
    assert 'kaboom' in job.error


def test_job_manager_cancel_sets_flags_and_rejects_unknown_job():
    import threading

    mgr = JobManager(max_workers=1)
    started = threading.Event()
    release = threading.Event()

    def blocking(job):
        started.set()
        release.wait(timeout=5)
        return job.cancel_requested

    job = mgr.submit('unit', blocking)
    assert started.wait(timeout=2)
    assert mgr.cancel(job.id) is True
    assert job.cancel_requested is True
    release.set()

    for _ in range(100):
        if job.status in ('done', 'error', 'cancelled'):
            break
        time.sleep(0.02)
    assert job.result is True  # the callable observed cancel_requested

    assert mgr.cancel('unknown-job-id') is False


def test_get_unknown_job_via_api_is_404(client):
    resp = client.get('/api/jobs/does-not-exist')
    assert resp.status_code == 404


# ---------------------------------------------------------------------
# End-to-end: one real backtest through the HTTP surface
# ---------------------------------------------------------------------

def test_backtest_end_to_end_through_the_api(client):
    resp = client.post('/api/backtest', json={
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'start': '2024-01-01',
        'end': '2024-06-01',
        'cash': 200_000.0,
        'slippage': 0.0,
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    job_id, run_id = body['job_id'], body['run_id']

    job = None
    for _ in range(200):
        job = client.get(f'/api/jobs/{job_id}').json()
        if job['status'] in ('done', 'error'):
            break
        time.sleep(0.1)
    assert job['status'] == 'done', job

    text = json.dumps(job)               # the whole job payload must be strict JSON
    json.loads(text)
    metrics = job['result']['metrics']
    assert 'sharpe_ratio' in metrics
    assert metrics['calmar_ratio_is_inf'] in (True, False)

    run = client.get(f'/api/runs/{run_id}').json()
    assert run['status'] == 'done'
    assert isinstance(run['equity_records'], list) and len(run['equity_records']) > 0
    assert 'SA' in run['symbols_with_price']

    price = client.get(f'/api/runs/{run_id}/price/SA').json()
    assert len(price['dates']) == len(price['close']) > 0

    listing = client.get('/api/runs').json()
    assert any(r['id'] == run_id for r in listing)

    resp = client.delete(f'/api/runs/{run_id}')
    assert resp.status_code == 200
    assert client.get(f'/api/runs/{run_id}').status_code == 404


def _wait_job(client, job_id, timeout_ticks=200):
    job = None
    for _ in range(timeout_ticks):
        job = client.get(f'/api/jobs/{job_id}').json()
        if job['status'] in ('done', 'error'):
            break
        time.sleep(0.1)
    return job


def test_alert_preview_end_to_end_through_the_api(client):
    before = len(store_module.list_runs(limit=1000))
    resp = client.post('/api/alerts/preview', json={
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'start': '2024-01-01',
        'end': '2024-06-01',
    })
    assert resp.status_code == 200, resp.text
    assert 'run_id' not in resp.json()
    job_id = resp.json()['job_id']

    job = _wait_job(client, job_id)
    assert job['status'] == 'done', job
    snap = job['result']
    json.dumps(job)
    assert snap['asof'] and len(snap['asof']) == 10
    assert snap['blown_up'] is False
    assert len(snap['symbols']) == 1
    row = snap['symbols'][0]
    assert row['symbol'] == 'SA'
    assert row['contract']
    assert row['operation'] in (
        'flat', 'hold', 'open_long', 'open_short',
        'close', 'reverse', 'add', 'reduce',
    )
    assert set(row['stop']) == {'price', 'distance'}
    assert set(row['take_profit']) == {'price', 'distance'}
    assert snap['ref_cash'] == pytest.approx(100_000.0)
    assert isinstance(snap['equity'], (int, float))
    assert isinstance(row['held_lots'], int)
    assert isinstance(row['delta_lots'], int)
    assert isinstance(row['target_lots'], int)
    assert 'est_margin' in row
    assert 'roll' in row
    assert len(store_module.list_runs(limit=1000)) == before


def test_alert_preview_refuses_params_outside_space_and_does_not_create_a_run(client):
    before = len(store_module.list_runs(limit=1000))
    resp = client.post('/api/alerts/preview', json={
        'strategy': 'double_ma', 'symbols': ['SA'],
        'params': {'fast_period': 999},
    })
    assert resp.status_code == 422, resp.text
    assert 'outside its declared range' in resp.json()['detail']
    assert len(store_module.list_runs(limit=1000)) == before


def test_alert_preview_refuses_a_module_path_strategy_without_importing_it(client, tmp_path, monkeypatch):
    before = len(store_module.list_runs(limit=1000))
    marker = _import_probe(tmp_path, monkeypatch, 'ftk_probe_alert')
    resp = client.post('/api/alerts/preview', json={
        'strategy': 'ftk_probe_alert:NotAStrategy',
        'symbols': ['SA'],
    })
    assert resp.status_code == 422, resp.text
    assert not marker.exists(), 'the request body got to import a module'
    assert 'ftk_probe_alert' not in sys.modules
    assert len(store_module.list_runs(limit=1000)) == before


@pytest.mark.parametrize('path, model, extra', [
    ('/api/backtest', BacktestRequest, {}),
])
def test_negative_slippage_is_refused(client, path, model, extra):
    """Slippage is a cost, so it can only move a fill against you. A negative
    one moves it *for* you and does not fail -- it just inflates the result and
    records it in history looking like any other run, which is worse than an
    error.

    The rejection goes through HTTP because a 422 is what the form has to
    render; the accepted values are checked on the model instead, so this test
    does not leave a real run on the shared job manager for whatever runs next.
    """
    base = {
        'strategy': 'double_ma', 'symbols': ['SA'],
        'start': '2024-01-01', 'end': '2024-06-01', 'cash': 200_000.0,
    }
    resp = client.post(path, json={**base, **extra, 'slippage': -1.0})
    assert resp.status_code == 422, resp.text
    assert 'greater than or equal to 0' in json.dumps(resp.json())

    # Zero is the documented default and stays valid, as does any real cost.
    assert model(**base, **extra, slippage=0.0).slippage == 0.0
    assert model(**base, **extra, slippage=1.5).slippage == 1.5
    assert model(**base, **extra).slippage == 0.0


@pytest.mark.parametrize('path', ['/api/backtest', '/api/alerts/preview'])
def test_an_empty_symbol_list_is_a_422_not_a_500(client, path):
    """``require_products`` reports an unknown product as ``KeyError`` but an
    empty list as ``ValueError``, and both handlers used to catch only the
    first.

    An empty universe is exactly what the form posts when the symbol
    multi-select is submitted with nothing picked, so the likeliest bad
    submission on the page was the one that came back as an unhandled 500 --
    which the panel can only render as "Internal Server Error", with none of
    the field-level detail a 422 carries.

    Neither router reaches ``store.create_run`` before validating, so a
    rejected submission must also leave no run behind: a row stuck at
    ``running`` is never pruned (see the run-history tests below) and would
    outlive the mistake that made it.
    """
    before = len(store_module.list_runs(limit=1000))
    body = {'strategy': 'double_ma', 'start': '2024-01-01', 'end': '2024-06-01'}

    resp = client.post(path, json={**body, 'symbols': []})
    assert resp.status_code == 422, resp.text
    assert 'No products specified' in json.dumps(resp.json())

    # The KeyError path it shares the handler with is untouched.
    resp = client.post(path, json={**body, 'symbols': ['ZZZ']})
    assert resp.status_code == 422, resp.text
    assert 'ZZZ' in json.dumps(resp.json())

    assert len(store_module.list_runs(limit=1000)) == before


@pytest.mark.parametrize('override, fragment', [
    ({'cash': 0.0}, 'greater than 0'),
    ({'cash': -5_000.0}, 'greater than 0'),
    ({'start': '2024/01/01'}, 'YYYY-MM-DD'),
    ({'end': '2024-02-30'}, 'YYYY-MM-DD'),
    ({'start': '2024-06-01', 'end': '2024-01-01'}, 'is after end'),
])
def test_a_backtest_that_could_only_fail_is_refused_before_it_is_queued(client, override, fragment):
    """Each of these used to be accepted, queued and recorded in history:
    zero cash as a run "blown up" on bar 0, a bad date as a job error from
    deep in pandas, a reversed window as "filtered data is empty"."""
    before = len(store_module.list_runs(limit=1000))
    resp = client.post('/api/backtest', json={
        'strategy': 'double_ma', 'symbols': ['SA'],
        'start': '2024-01-01', 'end': '2024-06-01', 'cash': 200_000.0, **override,
    })
    assert resp.status_code == 422, resp.text
    assert fragment in json.dumps(resp.json())
    assert len(store_module.list_runs(limit=1000)) == before


def test_backtest_refuses_params_outside_space_before_a_run_exists(client):
    """A period the class did not allow used to be queued and stored. The
    same check the indicator URL uses now runs before ``create_run``."""
    before = len(store_module.list_runs(limit=1000))
    resp = client.post('/api/backtest', json={
        'strategy': 'double_ma', 'symbols': ['SA'],
        'start': '2024-01-01', 'end': '2024-06-01',
        'params': {'fast_period': 999},
    })
    assert resp.status_code == 422, resp.text
    assert 'outside its declared range' in resp.json()['detail']
    assert len(store_module.list_runs(limit=1000)) == before


def test_a_run_with_nothing_recorded_still_carries_the_engines_blown_up_flag(client, monkeypatch):
    """``compute_metrics`` returns ``{}`` for a run with no recorded bars,
    dropping the ``blown_up`` it was handed; the router carries the engine's
    own flag across that gap. Zero cash was the way to reach it through the
    API and is now a 422, so the engine's answer is stood in for here."""
    import web.routers.backtest as backtest_router

    def empty_blown_up_run(*_args, **_kwargs):
        return {
            'result': {'blown_up': True, 'equity_records': [], 'trade_logs': [],
                       'signal_log': [], 'deferred': {}},
            'metrics': {},
        }

    monkeypatch.setattr(backtest_router, 'run_single_backtest', empty_blown_up_run)
    body = client.post('/api/backtest', json={
        'strategy': 'double_ma', 'symbols': ['SA'],
        'start': '2024-01-01', 'end': '2024-06-01', 'cash': 200_000.0, 'slippage': 0.0,
    }).json()

    for _ in range(200):
        job = client.get(f"/api/jobs/{body['job_id']}").json()
        if job['status'] in ('done', 'error'):
            break
        time.sleep(0.05)
    assert job['status'] == 'done'
    assert job['result']['metrics']['blown_up'] is True

    run = client.get(f"/api/runs/{body['run_id']}").json()
    assert run['metrics']['blown_up'] is True

    # The history list is where the badge is drawn from, so the flag has to
    # survive the summary projection too, not just the detail endpoint.
    row = next(r for r in client.get('/api/runs?kind=backtest').json() if r['id'] == body['run_id'])
    assert row['status'] == 'done' and row['metrics']['blown_up'] is True


def test_a_solvent_run_is_not_flagged_blown_up(client):
    ok = client.post('/api/backtest', json={
        'strategy': 'double_ma', 'symbols': ['SA'],
        'start': '2024-01-01', 'end': '2024-06-01', 'cash': 200_000.0, 'slippage': 0.0,
    }).json()
    for _ in range(200):
        job = client.get(f"/api/jobs/{ok['job_id']}").json()
        if job['status'] in ('done', 'error'):
            break
        time.sleep(0.1)
    assert job['status'] == 'done'
    assert job['result']['metrics']['blown_up'] is False


# ---------------------------------------------------------------------
# Path confinement
#
# The SPA catch-all's URL reaches the filesystem, and used to do so
# unfiltered. It is not reachable through the UI -- a browser collapses
# `..` before the request leaves -- which is exactly why the guard needs a
# test rather than manual checking.
# ---------------------------------------------------------------------

def _raw_get(path: str) -> tuple:
    """Drive the ASGI app with the scope uvicorn builds for ``path``.

    ``TestClient``/httpx normalises ``..`` out of a URL client-side, so it
    cannot express this attack at all -- but uvicorn only percent-decodes
    the request line, it does not collapse segments, so a raw client
    (``curl --path-as-is``, a proxy, anything non-browser) reaches the
    handler with the dot segments intact. Building the scope by hand is the
    only way to reproduce what the server actually sees.
    """
    import asyncio
    from urllib.parse import unquote

    # uvicorn percent-decodes the request line into scope['path'] and stops
    # there -- so `%2e%2e%2f` arrives at the handler as `../`, already
    # decoded but never collapsed. Decoding here is what makes the encoded
    # cases below test the same code path a real request would.
    scope = {
        'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'},
        'http_version': '1.1', 'method': 'GET', 'scheme': 'http',
        'path': unquote(path), 'raw_path': path.encode(), 'query_string': b'',
        'root_path': '', 'headers': [(b'host', b'127.0.0.1:8000')],
        'client': ('127.0.0.1', 1234), 'server': ('127.0.0.1', 8000),
    }
    captured = {'status': None, 'body': b''}

    async def receive():
        return {'type': 'http.request', 'body': b'', 'more_body': False}

    async def send(message):
        if message['type'] == 'http.response.start':
            captured['status'] = message['status']
        elif message['type'] == 'http.response.body':
            captured['body'] += message.get('body', b'')

    asyncio.run(app(scope, receive, send))
    return captured['status'], captured['body']


@pytest.mark.skipif(not os.path.isdir(STATIC_DIR), reason='no built frontend in web/static')
@pytest.mark.parametrize('path,marker', [
    ('/../../datafeed/products.json', b'"exchange"'),
    ('/../../results/webpanel.db', b'SQLite format'),
    ('/../../../../../../etc/passwd', b'root:'),
    ('/../../pyproject.toml', b'futuresview'),
    ('/%2e%2e/%2e%2e/%2e%2e/%2e%2e/%2e%2e/%2e%2e/etc/passwd', b'root:'),
    ('/assets/../../../../../../../../etc/passwd', b'root:'),
])
def test_spa_route_refuses_to_serve_anything_outside_the_build_dir(path, marker):
    """Assert on the response *body*, not on a status code or a handler.

    ``/assets/...`` is claimed by the ``StaticFiles`` mount rather than the
    SPA route and is refused with a 404, while everything else falls through
    to the index.html shell with a 200 -- both are safe, and pinning either
    one would make this test about which handler matched instead of about
    whether a file escaped. What must hold in every case is that the target
    file's content never appears in the response.
    """
    status, body = _raw_get(path)
    assert status in (200, 404), status
    assert marker not in body, f'{path} leaked {body[:80]!r}'


@pytest.mark.skipif(not os.path.isdir(STATIC_DIR), reason='no built frontend in web/static')
def test_spa_route_still_serves_real_build_files():
    status, body = _raw_get('/favicon.svg')
    assert status == 200
    assert b'<svg' in body


# ---------------------------------------------------------------------
# Job log streaming
#
# Both defects below only appear on the long runs the SSE stream exists for
# (a 16-symbol data update, say) and neither shows up
# as an error -- the log just stops, or arrives 15 seconds late. Short tests
# reproduce them by shrinking the buffer instead of by running long.
# ---------------------------------------------------------------------

def _collect_stream(manager, job_id, *, timeout=60.0):
    """Drain one job's SSE stream to completion, returning (log messages,
    state frame count). Runs its own loop, the way the endpoint's
    ``StreamingResponse`` would."""
    import asyncio

    async def drain():
        messages, states = [], 0
        async for chunk in manager.stream(job_id):
            for raw in chunk.split('\n'):
                if not raw.startswith('data: '):
                    continue
                payload = json.loads(raw[len('data: '):])
                if payload['type'] == 'log':
                    messages.append(payload['message'])
                else:
                    states += 1
        return messages, states

    return asyncio.run(asyncio.wait_for(drain(), timeout))


@pytest.fixture
def job_logger():
    """The engine loggers the manager listens on default to the root level;
    pin INFO so a test's log lines actually reach the handler."""
    log = logging.getLogger('futuresview')
    previous = log.level
    log.setLevel(logging.INFO)
    yield log
    log.setLevel(previous)


def test_stream_keeps_delivering_after_the_log_buffer_wraps(job_logger, monkeypatch):
    """A job emitting more than JOB_LOG_BUFFER lines used to go silent.

    The stream tracked how many lines it had sent as a running count and
    sliced the buffer with it. That buffer is a ring: once it starts
    evicting, its length stops growing while the count does not, so the
    slice was empty from then on and every later line vanished with no
    error. Sequence numbers survive eviction; counts do not.
    """
    monkeypatch.setattr(jobs_module, 'JOB_LOG_BUFFER', 8)
    manager = JobManager(max_workers=1)
    n_lines = 120
    gate = threading.Event()

    def work(job):
        gate.wait(5)
        for i in range(n_lines):
            job_logger.info('line-%d', i)
            time.sleep(0.001)
        return 'ok'

    job = manager.submit('test', work)
    gate.set()
    messages, _ = _collect_stream(manager, job.id)

    delivered = [m for m in messages if m.startswith('line-')]
    notices = [m for m in messages if not m.startswith('line-')]
    indices = [int(m.split('-')[1]) for m in delivered]

    assert len(delivered) > jobs_module.JOB_LOG_BUFFER, (
        f'only {len(delivered)} lines got through a buffer of '
        f'{jobs_module.JOB_LOG_BUFFER} -- the stream stopped at the wrap'
    )
    assert indices == sorted(indices), 'lines arrived out of order'
    assert len(set(indices)) == len(indices), 'lines were sent twice'
    # Whatever did not arrive must have been announced, not silently dropped.
    announced = sum(int(n.split()[0].lstrip('[')) for n in notices)
    assert len(delivered) + announced == n_lines


def test_stream_announces_lines_that_scrolled_out_before_it_attached(job_logger, monkeypatch):
    """A client attaching to a job that already overflowed its buffer is told
    how much it missed, rather than being handed a log that looks whole."""
    monkeypatch.setattr(jobs_module, 'JOB_LOG_BUFFER', 5)
    manager = JobManager(max_workers=1)
    n_lines = 40

    def work(job):
        for i in range(n_lines):
            job_logger.info('line-%d', i)
        return 'ok'

    job = manager.submit('test', work)
    for _ in range(200):                      # let it finish before attaching
        if job.status in ('done', 'error'):
            break
        time.sleep(0.01)
    assert job.status == 'done'

    messages, _ = _collect_stream(manager, job.id)
    delivered = [m for m in messages if m.startswith('line-')]
    notices = [m for m in messages if not m.startswith('line-')]

    assert len(delivered) == jobs_module.JOB_LOG_BUFFER    # only the tail survived
    assert len(notices) == 1
    assert int(notices[0].split()[0].lstrip('[')) == n_lines - jobs_module.JOB_LOG_BUFFER


def test_stream_is_woken_by_a_log_line_not_by_its_own_timeout(job_logger):
    """`_notify` hands off from a worker thread to the loop serving the SSE
    response. Poking the asyncio.Queue directly did not wake that loop, so
    every update waited out the stream's 15s idle timeout -- "live" progress
    that was up to 15 seconds stale, and a cancel that took as long to show.
    """
    import asyncio

    manager = JobManager(max_workers=1)
    gate, release = threading.Event(), threading.Event()
    emitted = {}

    def work(job):
        gate.wait(5)
        emitted['at'] = time.monotonic()
        job_logger.info('THE-LINE')
        release.wait(30)          # hold the job open so the stream cannot end
        return 'ok'

    job = manager.submit('test', work)

    async def wait_for_line():
        async for chunk in manager.stream(job.id):
            for raw in chunk.split('\n'):
                if raw.startswith('data: '):
                    payload = json.loads(raw[len('data: '):])
                    if payload['type'] == 'log' and 'THE-LINE' in payload['message']:
                        return time.monotonic()
        return None

    async def main():
        task = asyncio.create_task(wait_for_line())
        await asyncio.sleep(0.3)              # let the stream reach its await
        gate.set()
        try:
            return await asyncio.wait_for(task, timeout=10.0)
        finally:
            release.set()

    received = asyncio.run(main())
    assert received is not None, 'log line never reached the stream'
    latency = received - emitted['at']
    # The bug parked this at ~15s (the idle timeout). Assert well under it
    # rather than near-zero, so a loaded CI box does not make this flaky.
    assert latency < 5.0, f'took {latency:.1f}s -- the stream waited out its timeout'


# ---------------------------------------------------------------------
# Guards around shared mutable state
# ---------------------------------------------------------------------

def test_unknown_api_path_is_a_json_404_not_the_spa_shell(client):
    """The SPA catch-all used to swallow these, so a misspelled endpoint came
    back 200 text/html and the frontend's fetch wrapper died on JSON.parse
    instead of surfacing the 404."""
    for method, path in [('get', '/api/nope'), ('get', '/api/runs/x/nope'),
                         ('post', '/api/nope'), ('delete', '/api/nope')]:
        resp = getattr(client, method)(path)
        assert resp.status_code == 404, f'{method.upper()} {path} -> {resp.status_code}'
        assert resp.headers['content-type'].startswith('application/json')
        assert 'No such endpoint' in resp.json()['detail']


def test_real_api_routes_still_win_over_the_catch_all(client):
    assert client.get('/api/health').json() == {'status': 'ok'}
    assert client.get('/api/products').status_code == 200


def test_second_update_of_the_same_symbol_is_refused(client, monkeypatch):
    """Two updates of one product write the same CSVs from independent
    fetches, so the loser silently overwrites the winner. Two pool workers
    means clicking Update twice is enough to reach it."""
    import web.routers.data as data_router

    class _NoopUpdate:
        """Stands in for the real downloader: this is about the claim/refuse
        logic, and the accepted request below must not go to the network."""
        stale_keys = ()

        def __init__(self, symbol):
            self.symbol = symbol

        def update(self, force=False, rebuild_only=False):
            return None

    monkeypatch.setattr(data_router, 'DataUpdate', _NoopUpdate)
    monkeypatch.setattr(data_router, '_inflight', {'SA'})

    resp = client.post('/api/data/update', json={'symbols': ['SA', 'CF']})
    assert resp.status_code == 409
    assert 'SA' in resp.json()['detail']

    # A disjoint set is unaffected.
    started = client.post('/api/data/update', json={'symbols': ['CF']})
    assert started.status_code == 200

    # Drain it before returning: a job left running is one `any_active()`
    # reports to every later test, which then sees its product writes refused.
    job_id = started.json()['job_id']
    for _ in range(300):
        if client.get(f'/api/jobs/{job_id}').json()['status'] in ('done', 'error'):
            break
        time.sleep(0.01)
    assert not data_router.job_manager.any_active()


def test_a_failed_update_still_invalidates_the_caches(client, monkeypatch):
    """SA is rewritten before CF fails, so SA's cached frames are already
    stale. The invalidation used to sit after the ``finally`` and was skipped
    by the raise, leaving the panel on pre-update data until a restart."""
    import web.routers.data as data_router

    class _FailsOnCF:
        stale_keys = ()

        def __init__(self, symbol):
            self.symbol = symbol

        def update(self, force=False, rebuild_only=False):
            if self.symbol == 'CF':
                raise RuntimeError('exchange said no')

    invalidated = []
    monkeypatch.setattr(data_router, 'DataUpdate', _FailsOnCF)
    monkeypatch.setattr(data_router.market_cache, 'invalidate', lambda: invalidated.append('market'))
    monkeypatch.setattr(data_router.bars_cache, 'invalidate', lambda: invalidated.append('bars'))

    started = client.post('/api/data/update', json={'symbols': ['SA', 'CF']})
    assert started.status_code == 200, started.text
    job_id = started.json()['job_id']
    for _ in range(300):
        status = client.get(f'/api/jobs/{job_id}').json()['status']
        if status in ('done', 'error'):
            break
        time.sleep(0.01)

    assert status == 'error'
    assert set(invalidated) == {'bars', 'market'}
    assert not ({'SA', 'CF'} & data_router._inflight), 'the failed run kept its claim'


def test_update_refuses_force_together_with_rebuild_only(client):
    """The CLI puts these two in a mutually exclusive group; the API used to
    accept both, and ``DataUpdate`` then skipped the sync and dropped
    ``force`` silently -- a request to re-download that never downloaded."""
    resp = client.post(
        '/api/data/update',
        json={'symbols': ['SA'], 'force': True, 'rebuild_only': True},
    )
    assert resp.status_code == 422
    assert 'mutually exclusive' in str(resp.json()['detail'])

    # Each mode on its own is still a valid request body.
    for body in ({'force': True}, {'rebuild_only': True}, {}):
        assert DataUpdateRequest(symbols=['SA'], **body).symbols == ['SA']


def test_run_history_write_does_not_deadlock_on_a_cold_connection():
    """`create_run` calls `_get_conn` while already holding the write lock, so
    building the connection under that same non-reentrant lock hangs the very
    first write of the process -- silently, with no error.

    Run on a worker thread with a bounded join: the regression is a hang, and
    a test that reproduced it by hanging would take CI down with it instead of
    reporting a failure.
    """
    store_module._conn = None
    result = {}

    def write():
        result['id'] = store_module.create_run(kind='backtest', strategy='X', symbols=['SA'])

    worker = threading.Thread(target=write, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), 'create_run deadlocked while building its connection'
    assert store_module.get_run(result['id'])['strategy'] == 'X'


def test_product_create_addresses_the_code_in_the_path(client):
    """POST used to take the code as a query parameter while PUT and DELETE
    took it in the path -- one identifier, two spellings depending on verb."""
    resp = client.post('/api/products/QQ', json=_VALID_PRODUCT)
    assert resp.status_code == 201
    assert resp.json()['code'] == 'QQ'
    # The old spelling is not a route any more, and lands on the /api 404.
    assert client.post('/api/products', json=_VALID_PRODUCT).status_code == 404


# ---------------------------------------------------------------------
# A strategy name arriving over HTTP never reaches importlib
# ---------------------------------------------------------------------

def _import_probe(tmp_path, monkeypatch, name: str):
    """Put an importable module on ``sys.path`` that leaves a file behind if
    it is ever imported, and return that marker path.

    Asserting on the marker rather than on the response alone is the point:
    ``load_strategy``'s ``'module:Class'`` form imports first and checks the
    result is a ``Strategy`` second, so a 4xx is perfectly compatible with
    the module's top-level code having already run.
    """
    marker = tmp_path / f'{name}.imported'
    (tmp_path / f'{name}.py').write_text(
        'import pathlib\n'
        f'pathlib.Path({str(marker)!r}).write_text("imported")\n'
        'class NotAStrategy:\n'
        '    pass\n',
        encoding='utf-8',
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    return marker


def test_backtest_refuses_a_module_path_strategy_without_importing_it(client, tmp_path, monkeypatch):
    marker = _import_probe(tmp_path, monkeypatch, 'ftk_probe_backtest')
    resp = client.post('/api/backtest', json={
        'strategy': 'ftk_probe_backtest:NotAStrategy',
        'symbols': ['SA'], 'start': '2024-01-01', 'end': '2024-06-01',
    })
    assert resp.status_code == 422, resp.text
    assert not marker.exists(), 'the request body got to import a module'
    assert 'ftk_probe_backtest' not in sys.modules


def test_strategy_detail_refuses_a_module_path_key_without_importing_it(client, tmp_path, monkeypatch):
    marker = _import_probe(tmp_path, monkeypatch, 'ftk_probe_detail')
    resp = client.get('/api/strategies/ftk_probe_detail:NotAStrategy')
    assert resp.status_code == 404, resp.text
    assert not marker.exists(), 'the URL path got to import a module'
    assert 'ftk_probe_detail' not in sys.modules


def test_registry_only_loader_rejects_what_the_cli_loader_still_accepts():
    """The two loaders are deliberately not interchangeable.

    ``main.py`` keeps the ``'module:Class'`` escape hatch -- an argv is already
    running as the user -- while every web entry point is restricted to names
    the registry actually discovered.
    """
    from strategies import load_registered_strategy, load_strategy

    assert load_strategy('strategies.double_ma:DoubleMaStrategy') is load_strategy('double_ma')
    assert load_registered_strategy('double_ma') is load_strategy('double_ma')
    with pytest.raises(KeyError):
        load_registered_strategy('strategies.double_ma:DoubleMaStrategy')


# ---------------------------------------------------------------------
# Run history is bounded, on disk as well as in the index
# ---------------------------------------------------------------------

def test_run_history_prunes_oldest_rows_and_their_artifact_files(monkeypatch):
    """Rows *and* files: an artifact left behind after its row is gone is
    unreachable from the panel, so it would leak megabytes per backtest with
    nothing able to find it again."""
    monkeypatch.setattr(store_module, 'RUN_RETENTION', 3)

    ids = []
    for i in range(6):
        run_id = store_module.create_run(kind='backtest', strategy=f'S{i}', symbols=['SA'])
        store_module.finish_run(run_id, status='done', metrics={'sharpe_ratio': i},
                                artifact={'equity_records': [{'date': '2024-01-01', 'equity': i}]})
        ids.append(run_id)

    kept = {r['id'] for r in store_module.list_runs(limit=100)}
    # Pruning happens after the INSERT and inside its transaction, so the new
    # row is already among the newest N: the table settles at exactly the cap.
    assert kept == set(ids[-3:]), kept
    for run_id in ids[:3]:
        assert store_module.get_run(run_id) is None
        assert not os.path.exists(os.path.join(store_module.WEB_RESULTS_DIR, 'backtest', f'{run_id}.json'))
    for run_id in ids[-3:]:
        assert os.path.exists(os.path.join(store_module.WEB_RESULTS_DIR, 'backtest', f'{run_id}.json'))


def test_run_history_stores_and_prunes_each_kind_separately(monkeypatch):
    """Each run kind (backtest, factor, mine) writes artifacts into its own
    subdirectory and keeps its own ``RUN_RETENTION`` window so heavy usage of
    one tab never evicts history from another."""
    monkeypatch.setattr(store_module, 'RUN_RETENTION', 2)

    bt_ids = []
    for i in range(2):
        rid = store_module.create_run(kind='backtest', strategy=f'BT{i}', symbols=['SA'])
        store_module.finish_run(rid, status='done', metrics={'sharpe_ratio': i}, artifact={'bt': i})
        bt_ids.append(rid)

    mine_id = store_module.create_run(kind='mine', strategy='GP (CS)', symbols=['SA', 'CF'])
    store_module.finish_run(mine_id, status='done', metrics={'passed_count': 1}, artifact={'mine': True})

    # Adding 4 factor runs exceeds RUN_RETENTION=2 for `factor` only.
    fac_ids = []
    for i in range(4):
        rid = store_module.create_run(kind='factor', strategy=f'fac_{i}', symbols=['SA'])
        store_module.finish_run(rid, status='done', metrics={'rank_ic_mean': 0.05}, artifact={'fac': i})
        fac_ids.append(rid)

    # Backtest and mining histories are completely untouched.
    assert {r['id'] for r in store_module.list_runs(kind='backtest', limit=100)} == set(bt_ids)
    assert {r['id'] for r in store_module.list_runs(kind='mine', limit=100)} == {mine_id}
    assert {r['id'] for r in store_module.list_runs(kind='factor', limit=100)} == set(fac_ids[-2:])

    # Artifacts live in separate per-kind directories.
    for rid in bt_ids:
        assert store_module.get_run(rid)['artifact_path'] == f'backtest/{rid}.json'
        assert os.path.exists(os.path.join(store_module.WEB_RESULTS_DIR, 'backtest', f'{rid}.json'))
    assert store_module.get_run(mine_id)['artifact_path'] == f'mine/{mine_id}.json'
    assert os.path.exists(os.path.join(store_module.WEB_RESULTS_DIR, 'mine', f'{mine_id}.json'))
    for rid in fac_ids[:2]:
        assert not os.path.exists(os.path.join(store_module.WEB_RESULTS_DIR, 'factor', f'{rid}.json'))
    for rid in fac_ids[-2:]:
        assert store_module.get_run(rid)['artifact_path'] == f'factor/{rid}.json'
        assert os.path.exists(os.path.join(store_module.WEB_RESULTS_DIR, 'factor', f'{rid}.json'))


def test_legacy_flat_run_artifacts_migrate_into_per_kind_directories(tmp_path):
    """Existing flat ``results/web/<id>.json`` files are moved into
    ``results/web/<kind>/<id>.json`` when opening an older database."""
    import json as _json
    import sqlite3

    db_file = tmp_path / 'legacy_runs.db'
    web_dir = tmp_path / 'web_artifacts'
    web_dir.mkdir()
    (web_dir / 'bt-old.json').write_text(_json.dumps({'equity_records': [{'equity': 10}]}), encoding='utf-8')
    (web_dir / 'fac-old.json').write_text(_json.dumps({'factor_report': {'mode': 'cs'}}), encoding='utf-8')

    raw = sqlite3.connect(db_file)
    raw.executescript(
        """
        CREATE TABLE runs (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at REAL NOT NULL,
            strategy TEXT, symbols TEXT, start TEXT, end TEXT,
            cash REAL, slippage REAL, params_json TEXT, status TEXT NOT NULL,
            metrics_json TEXT, artifact_path TEXT, error TEXT
        );
        INSERT INTO runs (id, kind, created_at, strategy, symbols, status, artifact_path)
        VALUES ('bt-old', 'backtest', 1700000001.0, 'DoubleMA', '["SA"]', 'done', 'bt-old.json');
        INSERT INTO runs (id, kind, created_at, strategy, symbols, status, artifact_path)
        VALUES ('fac-old', 'factor', 1700000002.0, 'ewmac', '["SA"]', 'done', 'fac-old.json');
        """
    )
    raw.commit()
    raw.close()

    store_module.close()
    store_module.DB_PATH = str(db_file)
    store_module.WEB_RESULTS_DIR = str(web_dir)

    assert store_module.get_run('bt-old')['artifact_path'] == 'backtest/bt-old.json'
    assert store_module.get_run('fac-old')['artifact_path'] == 'factor/fac-old.json'
    assert (web_dir / 'backtest' / 'bt-old.json').exists()
    assert (web_dir / 'factor' / 'fac-old.json').exists()
    assert not (web_dir / 'bt-old.json').exists()
    assert not (web_dir / 'fac-old.json').exists()
    assert store_module.get_artifact('bt-old') == {'equity_records': [{'equity': 10}]}
    assert store_module.get_artifact('fac-old') == {'factor_report': {'mode': 'cs'}}


def test_run_history_prune_spares_a_run_still_in_flight(monkeypatch):
    """A slow run outlived by a few hundred quick ones must keep its row:
    `finish_run` updates by id, so a pruned row would turn that write into a
    silent no-op and lose the result."""
    monkeypatch.setattr(store_module, 'RUN_RETENTION', 2)

    long_run = store_module.create_run(kind='backtest', strategy='Slow', symbols=['SA'])
    for i in range(5):
        quick = store_module.create_run(kind='backtest', strategy=f'S{i}', symbols=['SA'])
        store_module.finish_run(quick, status='done', metrics={'sharpe_ratio': i})

    assert store_module.get_run(long_run) is not None, 'a running job was pruned'
    store_module.finish_run(long_run, status='done', metrics={'sharpe_ratio': 9.0})
    assert store_module.get_run(long_run)['metrics']['sharpe_ratio'] == 9.0


def test_run_history_limit_cannot_be_widened_past_its_cap(client):
    """SQLite reads a negative ``LIMIT`` as *no* limit, so ``?limit=-1`` walked
    straight past the 100 the signature advertised and returned the whole
    table: every stored run's metrics and params, from one query string.
    """
    for i in range(3):
        run_id = store_module.create_run(kind='backtest', strategy=f'S{i}', symbols=['SA'])
        store_module.finish_run(run_id, status='done', metrics={'sharpe_ratio': i})

    for rejected in (-1, 0, 1001):
        resp = client.get(f'/api/runs?limit={rejected}')
        assert resp.status_code == 422, (rejected, resp.text)

    # The honest range still works, default included.
    assert len(client.get('/api/runs?limit=2').json()) == 2
    assert len(client.get('/api/runs').json()) == 3


def test_run_artifacts_follow_the_project_directory_when_it_moves(tmp_path, monkeypatch):
    """The index used to store each artifact's absolute path, so moving the
    project left every run in history opening with no equity curve or trades
    -- and its file beyond the reach of pruning and Delete."""
    import shutil

    run_id = store_module.create_run(kind='backtest', strategy='S', symbols=['SA'])
    store_module.finish_run(run_id, status='done', metrics={}, artifact={'equity_records': [{'equity': 1.0}]})
    assert store_module.get_run(run_id)['artifact_path'] == f'backtest/{run_id}.json'

    moved = tmp_path / 'moved' / 'web_results'
    shutil.move(store_module.WEB_RESULTS_DIR, moved)
    monkeypatch.setattr(store_module, 'WEB_RESULTS_DIR', str(moved))
    assert store_module.get_artifact(run_id) == {'equity_records': [{'equity': 1.0}]}

    # A row written by an older version, holding the absolute path of a
    # checkout that is no longer there.
    conn = store_module._get_conn()
    conn.execute('UPDATE runs SET artifact_path=? WHERE id=?', (f'/gone/checkout/results/web/{run_id}.json', run_id))
    conn.commit()
    assert store_module.get_artifact(run_id) == {'equity_records': [{'equity': 1.0}]}

    assert store_module.delete_run(run_id)
    assert not (moved / 'backtest' / f'{run_id}.json').exists(), 'Delete could not find the file to remove'


def test_a_run_still_in_flight_cannot_be_deleted(client):
    """Deleting a running row used to succeed, and its job then wrote
    ``results/web/{id}.json`` for a row that no longer existed -- a file that
    neither pruning nor any delete button could ever reach again."""
    run_id = store_module.create_run(kind='backtest', strategy='Slow', symbols=['SA'])

    with pytest.raises(store_module.RunInFlight):
        store_module.delete_run(run_id)
    resp = client.delete(f'/api/runs/{run_id}')
    assert resp.status_code == 409, resp.text
    assert store_module.get_run(run_id) is not None

    store_module.finish_run(run_id, status='done', metrics={'sharpe_ratio': 1.0},
                            artifact={'equity_records': []})
    artifact = os.path.join(store_module.WEB_RESULTS_DIR, 'backtest', f'{run_id}.json')
    assert os.path.exists(artifact)

    assert client.delete(f'/api/runs/{run_id}').status_code == 200
    assert store_module.get_run(run_id) is None
    assert not os.path.exists(artifact)
    assert client.delete(f'/api/runs/{run_id}').status_code == 404


def test_batch_delete_runs_removes_finished_artifacts_and_skips_running(client):
    done_a = store_module.create_run(kind='backtest', strategy='A', symbols=['SA'])
    store_module.finish_run(done_a, status='done', metrics={'sharpe_ratio': 1.2}, artifact={'a': 1})
    done_b = store_module.create_run(kind='factor', strategy='ewmac', symbols=['SA'])
    store_module.finish_run(done_b, status='done', metrics={'rank_ic_mean': 0.05}, artifact={'b': 2})
    running = store_module.create_run(kind='mine', strategy='GP (CS)', symbols=['SA', 'CF'])

    # Empty or blank selection is rejected with 422.
    assert client.post('/api/runs/batch-delete', json={'ids': []}).status_code == 422
    assert client.post('/api/runs/batch-delete', json={'ids': ['   ']}).status_code == 422

    # Selecting only in-flight runs returns 409 and leaves them untouched.
    only_running = client.post('/api/runs/batch-delete', json={'ids': [running]})
    assert only_running.status_code == 409
    assert store_module.get_run(running) is not None

    # Mixed batch deletes finished runs + their files, skips running, reports unknown IDs.
    resp = client.post(
        '/api/runs/batch-delete',
        json={'ids': [done_a, done_b, done_a, running, 'missing-id']},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['deleted'] == [done_a, done_b]
    assert body['skipped_running'] == [running]
    assert body['not_found'] == ['missing-id']

    assert store_module.get_run(done_a) is None
    assert store_module.get_run(done_b) is None
    assert not os.path.exists(os.path.join(store_module.WEB_RESULTS_DIR, 'backtest', f'{done_a}.json'))
    assert not os.path.exists(os.path.join(store_module.WEB_RESULTS_DIR, 'factor', f'{done_b}.json'))
    assert store_module.get_run(running) is not None


def test_market_cache_hands_back_the_symbol_order_that_was_asked_for(monkeypatch):
    """The engine fills products in load order and margin goes first come,
    first served, so ``[SA, CF]`` and ``[CF, SA]`` are different backtests. A
    sorted cache key served whichever order happened to be loaded first."""
    class _Market:
        def __init__(self, symbols):
            self.symbols = list(symbols)

    loads = []

    def fake_load(symbols, start, end, update=False):
        loads.append(list(symbols))
        return _Market(symbols)

    monkeypatch.setattr(marketcache_module, 'load_market', fake_load)
    cache = marketcache_module.MarketCache(maxsize=4)

    first = cache.get(['SA', 'CF'], '2020-01-01', '2021-01-01')
    second = cache.get(['CF', 'SA'], '2020-01-01', '2021-01-01')
    assert first.symbols == ['SA', 'CF']
    assert second.symbols == ['CF', 'SA']
    # The same order still hits the cache.
    assert cache.get(['SA', 'CF'], '2020-01-01', '2021-01-01') is first
    assert loads == [['SA', 'CF'], ['CF', 'SA']]


# ---------------------------------------------------------------------
# Host header
# ---------------------------------------------------------------------

def test_a_foreign_host_header_is_refused():
    """The panel binds to loopback, which stops another *machine* but not
    another *page*: a site the user has open can resolve a name it controls
    to 127.0.0.1 and drive this API from inside their browser, where
    DELETE /api/products/{code}?purge_data=true deletes real files. An
    optional access password does not close this -- the browser would send
    the cookie too. Same-origin policy does not prevent the request, only
    the reading of its response, so the write lands either way.

    The Host header is the part such a request cannot forge -- it carries the
    attacker's own hostname -- so refusing anything the panel is not served
    under is what actually closes it.
    """
    attacker = TestClient(app, base_url='http://rebound.example.com')
    resp = attacker.get('/api/health')
    assert resp.status_code == 400, resp.text

    # A destructive verb is refused before it reaches any handler.
    resp = attacker.delete('/api/products/SA?purge_data=true')
    assert resp.status_code == 400, resp.text

    for allowed in ('http://localhost', 'http://127.0.0.1'):
        assert TestClient(app, base_url=allowed).get('/api/health').status_code == 200


def test_a_cross_site_write_is_refused_even_with_the_panels_own_host(client):
    """The route the Host check leaves open: a page on another site POSTs
    straight to the panel's own address, so the Host header is legitimate.
    Sent as a type-less Blob the body has no Content-Type, so there is no CORS
    preflight, and FastAPI still parses it as JSON -- this request used to
    reach the handler (here, the strategy lookup behind /api/backtest).
    """
    body = json.dumps({
        'strategy': '__nope__', 'symbols': ['SA'], 'start': '2020-01-01', 'end': '2020-02-01',
    }).encode()

    for origin in ('https://evil.example', 'null', 'http://localhost:9999'):
        resp = client.post('/api/backtest', content=body, headers={'origin': origin})
        assert resp.status_code == 403, (origin, resp.text)

    # A browser request that leaves Origin out still says it is cross-site.
    resp = client.post('/api/backtest', content=body, headers={'sec-fetch-site': 'cross-site'})
    assert resp.status_code == 403, resp.text

    resp = client.delete('/api/runs/abc', headers={'origin': 'https://evil.example'})
    assert resp.status_code == 403, resp.text

    # The panel's own pages, the dev server, and non-browser clients all reach
    # the handler, which then turns the unknown strategy away on its own terms.
    for headers in (
        {'origin': 'http://localhost'}, {'origin': 'http://localhost:5173'},
        {'sec-fetch-site': 'same-origin'}, {},
    ):
        resp = client.post('/api/backtest', content=body, headers=headers)
        assert resp.status_code == 422, (headers, resp.text)
        assert 'Unknown strategy' in resp.text

    # Reads are not gated: CORS already keeps another origin from seeing them.
    assert client.get('/api/health', headers={'origin': 'https://evil.example'}).status_code == 200


def test_write_origin_matching_and_the_environment(monkeypatch):
    from web.config import ALLOWED_ORIGINS_ENV, DEV_ORIGINS, allowed_origins, write_origin_allowed

    assert write_origin_allowed('http://127.0.0.1:8000', None, '127.0.0.1:8000', [])
    assert write_origin_allowed('HTTP://LocalHost:8000/', None, 'localhost:8000', [])
    # Same host, another port, is another origin -- any local app on it.
    assert not write_origin_allowed('http://127.0.0.1:3000', None, '127.0.0.1:8000', [])
    assert not write_origin_allowed('file://', None, '', [])
    # A reverse proxy's public origin, listed explicitly.
    assert write_origin_allowed('https://panel.example', None, '127.0.0.1:8000', ['https://Panel.example/'])
    assert write_origin_allowed(None, 'none', 'localhost', [])
    assert not write_origin_allowed(None, 'same-site', 'localhost', [])

    monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)
    assert allowed_origins() == list(DEV_ORIGINS)
    monkeypatch.setenv(ALLOWED_ORIGINS_ENV, 'https://Panel.example/, ,')
    assert allowed_origins() == [*DEV_ORIGINS, 'https://panel.example']


def test_allowed_hosts_reads_the_environment(monkeypatch):
    """`main.py web` widens the list through this variable when asked to bind
    somewhere other than loopback, where no default could guess the name the
    operator reaches the box by."""
    from web.config import ALLOWED_HOSTS_ENV, DEFAULT_ALLOWED_HOSTS, allowed_hosts

    monkeypatch.delenv(ALLOWED_HOSTS_ENV, raising=False)
    assert allowed_hosts() == list(DEFAULT_ALLOWED_HOSTS)

    monkeypatch.setenv(ALLOWED_HOSTS_ENV, 'panel.internal, 10.0.0.5 ,')
    assert allowed_hosts() == ['panel.internal', '10.0.0.5']

    monkeypatch.setenv(ALLOWED_HOSTS_ENV, '   ')
    assert allowed_hosts() == list(DEFAULT_ALLOWED_HOSTS)


def test_an_ipv6_literal_host_header_keeps_its_brackets():
    """Splitting a Host header on its first colon leaves ``[`` for every IPv6
    literal, so the ``[::1]`` entry the config ships answered 400 to the one
    name it exists to allow -- the panel was unreachable at
    ``http://[::1]:8000``."""
    from web.config import host_allowed, normalize_host

    assert normalize_host('[::1]:8000') == '[::1]'
    assert normalize_host('[::1]') == '[::1]'
    assert normalize_host('127.0.0.1:8000') == '127.0.0.1'
    assert normalize_host('Localhost') == 'localhost'
    assert normalize_host('[::1') == ''          # unterminated: matches nothing

    assert host_allowed('[::1]:8000', ['localhost', '127.0.0.1', '[::1]'])
    assert not host_allowed('[2001:db8::1]:8000', ['localhost', '127.0.0.1', '[::1]'])


def test_host_matching_is_case_insensitive_and_honours_the_wildcards():
    from web.config import host_allowed

    assert host_allowed('PANEL.Internal:8000', ['panel.internal'])
    assert host_allowed('anything.at.all', ['*'])
    assert host_allowed('box.panel.internal', ['*.panel.internal'])
    # The bare domain is not a subdomain of itself -- same rule as before.
    assert not host_allowed('panel.internal', ['*.panel.internal'])
    assert not host_allowed('', ['localhost'])


def test_binding_off_loopback_derives_an_allowlist_rather_than_disabling_the_check():
    """The Host check used to be switched off (`FT_WEB_ALLOWED_HOSTS='*'`) for
    exactly the bind that exposes the panel to other machines. A concrete bind
    address *is* the Host a browser sends, so it needs no guessing; a wildcard
    bind falls back to this machine's own names, none of which an attacker's
    rebinding page can present."""
    import main

    assert main._panel_allowed_hosts('192.168.1.5') == ['192.168.1.5']
    assert main._panel_allowed_hosts('fe80::1') == ['[fe80::1]']

    wildcard = main._panel_allowed_hosts('0.0.0.0')
    assert '*' not in wildcard
    assert 'localhost' in wildcard and '127.0.0.1' in wildcard
    assert main._panel_allowed_hosts('::') == wildcard


def test_a_run_left_running_by_a_dead_server_is_adopted_on_reconnect(tmp_path, monkeypatch):
    """The job registry behind a ``running`` row is an in-memory dict, so a
    server that is killed mid-backtest leaves a row nothing can ever finish.

    That row was also the one status `_prune_locked` deliberately never
    deletes, so it was permanently ``running`` *and* permanently unprunable,
    while still occupying a slot in the newest-N window that keeps real
    history alive. Adopting it at connect time is safe precisely because of
    that in-memory registry: anything still ``running`` when a process first
    opens the index belongs to a process that is gone.
    """
    monkeypatch.setattr(store_module, 'DB_PATH', str(tmp_path / 'orphans.db'))
    monkeypatch.setattr(store_module, '_conn', None)

    stranded = store_module.create_run(kind='backtest', strategy='Killed', symbols=['SA'])
    finished = store_module.create_run(kind='backtest', strategy='Fine', symbols=['SA'])
    store_module.finish_run(finished, status='done', metrics={'sharpe_ratio': 1.0})
    assert store_module.get_run(stranded)['status'] == 'running'

    # Drop the connection the way a restart does, then reopen the same file.
    store_module._conn = None
    row = store_module.get_run(stranded)
    assert row['status'] == 'interrupted'
    assert 'never written' in row['error']

    # A row that already had a terminal status is left exactly as it was.
    assert store_module.get_run(finished)['status'] == 'done'
    assert store_module.get_run(finished)['error'] is None

    # And the adopted row is now prunable, which is the leak this closes.
    monkeypatch.setattr(store_module, 'RUN_RETENTION', 1)
    newest = store_module.create_run(kind='backtest', strategy='New', symbols=['SA'])
    store_module.finish_run(newest, status='done', metrics={'sharpe_ratio': 2.0})
    assert store_module.get_run(stranded) is None


def test_data_update_refuses_an_empty_selection_but_omitting_it_means_all(client, monkeypatch):
    """``[]`` and "the field is absent" used to be the same request.

    The panel's picker always posts an explicit array, so submitting it with
    nothing selected fell through to `list_products()` and started a download
    of the entire catalogue -- close to an hour on a cold cache, off a click
    that asked for no products at all. Omitting the field is still how a
    caller asks for everything, because that is a request someone can only
    make on purpose.
    """
    import web.routers.data as data_router

    class _NoopUpdate:
        stale_keys = ()

        def __init__(self, symbol):
            self.symbol = symbol

        def update(self, force=False, rebuild_only=False):
            return None

    monkeypatch.setattr(data_router, 'DataUpdate', _NoopUpdate)

    resp = client.post('/api/data/update', json={'symbols': []})
    assert resp.status_code == 422, resp.text
    assert 'No products specified' in json.dumps(resp.json())

    resp = client.post('/api/data/update', json={'symbols': ['ZZZ']})
    assert resp.status_code == 422, resp.text

    started = client.post('/api/data/update', json={})
    assert started.status_code == 200, started.text
    job_id = started.json()['job_id']
    for _ in range(500):
        if client.get(f'/api/jobs/{job_id}').json()['status'] in ('done', 'error'):
            break
        time.sleep(0.01)
    result = client.get(f'/api/jobs/{job_id}').json()
    assert result['status'] == 'done', result
    assert result['result']['symbols'] == products_module.list_products()

    # Same rule on the model itself, so the CLI-shaped call reads the same way.
    assert DataUpdateRequest().symbols is None
    assert DataUpdateRequest(symbols=['SA']).symbols == ['SA']

    assert not data_router.job_manager.any_active()


# ---------------------------------------------------------------------
# Indicators: catalog, values, and param overrides from a URL
# ---------------------------------------------------------------------

@pytest.fixture
def synthetic_bars(monkeypatch):
    """Serve the indicator/bars routes a frame instead of a CSV.

    Patches the cache rather than ``DataManager``, because that is the seam
    both ``product_bars`` and the indicator route actually go through -- and
    it keeps the suite runnable with no downloaded data, the way every other
    fixture here does.
    """
    from tests.test_indicators_pkg import build_frame
    import web.barscache as barscache_module

    frame = build_frame(n_bars=300)
    monkeypatch.setattr(barscache_module.cache, 'get', lambda *a, **kw: frame)
    return frame


def test_indicator_catalog_describes_the_drawing_contract(client):
    resp = client.get('/api/indicators')
    assert resp.status_code == 200, resp.text
    catalog = {e['key']: e for e in resp.json()}

    assert {'ma', 'ema', 'macd', 'rsi', 'bollinger', 'atr'} <= set(catalog)

    rsi = catalog['rsi']
    assert rsi['pane'] == 'sub'
    assert rsi['value_range'] == {'min': 0, 'max': 100}
    assert rsi['guides'] == [30, 70]
    assert rsi['precision'] == 1
    assert rsi['errors'] == []
    assert rsi['space']['period'] == {'kind': 'int', 'low': 2, 'high': 100, 'step': 1, 'log': False}

    # Colour travels as the declaration, never a resolved hex: the panel picks
    # light/dark at render time with no refetch.
    hist = next(o for o in catalog['macd']['outputs'] if o['key'] == 'hist')
    assert hist['kind'] == 'bar'
    assert hist['color'] == ['up', 'down']
    assert catalog['ma']['pane'] == 'main'


def test_indicator_detail_and_unknown_key(client):
    assert client.get('/api/indicators/macd').json()['class_name'] == 'Macd'
    assert client.get('/api/indicators/nope').status_code == 404


def test_indicator_values_carry_dates_and_the_warmup(client, synthetic_bars):
    resp = client.get('/api/products/SA/indicators/macd')
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body['symbol'] == 'SA'
    assert body['indicator'] == 'macd'
    assert body['params'] == {'fast': 12, 'slow': 26, 'signal': 9}
    assert len(body['dates']) == len(synthetic_bars)
    assert body['dates'][0] == '2020-01-01'

    for key in ('macd', 'signal', 'hist'):
        series = body['outputs'][key]
        assert len(series['values']) == len(synthetic_bars)
        # NaN serializes as null, and `valid_from` says where the line starts
        # so a window longer than the range reads as "needs more bars" rather
        # than as an unexplained blank pane.
        assert series['valid_from'] == 33
        assert series['values'][:33] == [None] * 33
        assert series['values'][33] is not None


def test_indicator_values_report_an_all_nan_output_as_no_warmup(client, synthetic_bars):
    """A 250-period MA over 300 bars is fine; over a short range it is not,
    and `valid_from: null` is what lets the UI say so."""
    resp = client.get('/api/products/SA/indicators/rsi?p=period=100')
    assert resp.status_code == 200, resp.text
    assert resp.json()['outputs']['rsi']['valid_from'] == 100


def test_indicator_param_overrides_are_applied_and_echoed(client, synthetic_bars):
    body = client.get('/api/products/SA/indicators/macd?p=fast=5&p=slow=40').json()
    assert body['params'] == {'fast': 5, 'slow': 40, 'signal': 9}
    # The override actually reached the computation, not just the echo.
    assert body['outputs']['macd']['valid_from'] != 33


@pytest.mark.parametrize('query, why', [
    ('p=bogus=3', 'a param the class never declared'),
    ('p=period=99999', 'outside the declared space'),
    ('p=period=1e400', 'non-finite'),
    ('p=period=nan', 'not a number'),
    ('p=period', 'malformed token'),
    ('p=period=2.5', 'not an integer'),
])
def test_indicator_rejects_a_hostile_param(client, synthetic_bars, query, why):
    resp = client.get(f'/api/products/SA/indicators/rsi?{query}')
    assert resp.status_code == 422, f'{why}: {resp.text}'


def test_indicator_rejects_params_violating_a_declared_constraint(client, synthetic_bars):
    """``Macd`` declares ``fast < slow``; reuse of ``check_constraints`` means
    the class says so once and both the CLI and the URL honour it."""
    resp = client.get('/api/products/SA/indicators/macd?p=fast=30&p=slow=10')
    assert resp.status_code == 422, resp.text
    assert 'constraint' in resp.json()['detail']


def test_indicator_rejects_too_many_overrides(client, synthetic_bars):
    query = '&'.join('p=period=14' for _ in range(40))
    assert client.get(f'/api/products/SA/indicators/rsi?{query}').status_code == 422


def test_indicator_values_for_an_unknown_product_or_key(client, synthetic_bars):
    assert client.get('/api/products/ZZZ/indicators/rsi').status_code == 404
    assert client.get('/api/products/SA/indicators/nope').status_code == 404


def test_bars_and_indicators_accept_series_parameter(client, monkeypatch):
    from tests.test_indicators_pkg import build_frame
    import web.barscache as barscache_module

    seen = []
    frame = build_frame(n_bars=60)

    def fake_get(symbol, start=None, end=None, series='weighted'):
        seen.append((symbol, series))
        return frame

    monkeypatch.setattr(barscache_module.cache, 'get', fake_get)

    resp = client.get('/api/products/SA/bars?series=main')
    assert resp.status_code == 200, resp.text
    assert resp.json()['series'] == 'main'

    resp = client.get('/api/products/SA/indicators/rsi?series=m01')
    assert resp.status_code == 200, resp.text
    assert resp.json()['series'] == 'm01'
    assert seen == [('SA', 'main'), ('SA', 'm01')]

    assert client.get('/api/products/SA/bars?series=invalid').status_code == 400
    assert client.get('/api/products/SA/indicators/rsi?series=m13').status_code == 400


def _write_indicator(tmp_path, monkeypatch, name: str, body: str):
    """Drop a module into a throwaway directory appended to the package path,
    so a test can register an indicator without writing into ``indicators/``.

    Any module already imported under the same name is dropped first -- a
    parametrized test reuses the name, and would otherwise be handed the
    previous case's module straight out of ``sys.modules``.
    """
    import indicators

    sys.modules.pop(f'indicators.{name}', None)
    (tmp_path / f'{name}.py').write_text(body, encoding='utf-8')
    monkeypatch.setattr(indicators, '__path__', [*indicators.__path__, str(tmp_path)])


def test_a_raising_compute_is_the_users_error_not_a_500(client, synthetic_bars, tmp_path, monkeypatch):
    """The user wrote that code seconds ago; the exception message is their
    feedback loop, so it comes back as a 422 naming the class."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_raises', (
        'from indicators.base import Indicator, Output\n'
        'class FtkRaises(Indicator):\n'
        '    outputs = (Output("x"),)\n'
        '    def compute(self, ctx, sym):\n'
        '        raise RuntimeError("boom from user code")\n'
    ))
    resp = client.get('/api/products/SA/indicators/ftk_raises')
    assert resp.status_code == 422, resp.text
    assert 'FtkRaises' in resp.json()['detail']
    assert 'boom from user code' in resp.json()['detail']


def test_a_wrong_length_output_is_rejected(client, synthetic_bars, tmp_path, monkeypatch):
    _write_indicator(tmp_path, monkeypatch, 'ftk_short', (
        'import numpy as np\n'
        'from indicators.base import Indicator, Output\n'
        'class FtkShort(Indicator):\n'
        '    outputs = (Output("x"),)\n'
        '    def compute(self, ctx, sym):\n'
        '        return {"x": np.zeros(7)}\n'
    ))
    resp = client.get('/api/products/SA/indicators/ftk_short')
    assert resp.status_code == 422, resp.text
    assert 'expected (300,)' in resp.json()['detail']


def test_a_missing_declared_output_is_rejected(client, synthetic_bars, tmp_path, monkeypatch):
    _write_indicator(tmp_path, monkeypatch, 'ftk_missing', (
        'import numpy as np\n'
        'from indicators.base import Indicator, Output\n'
        'class FtkMissing(Indicator):\n'
        '    outputs = (Output("declared"),)\n'
        '    def compute(self, ctx, sym):\n'
        '        return {"returned": np.zeros(300)}\n'
    ))
    resp = client.get('/api/products/SA/indicators/ftk_missing')
    assert resp.status_code == 422, resp.text
    assert 'declared' in resp.json()['detail']


def test_an_unimportable_module_costs_one_catalog_entry(client, tmp_path, monkeypatch):
    """One typo mid-edit must not blank the picker."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_syntax', 'this is not python (\n')

    catalog = {e['key']: e for e in client.get('/api/indicators').json()}
    assert 'macd' in catalog and catalog['macd']['errors'] == []
    broken = catalog['ftk_syntax']
    assert broken['errors'] and 'SyntaxError' in broken['errors'][0]
    assert broken['outputs'] == []


def test_indicator_detail_refuses_a_module_path_key_without_importing_it(client, tmp_path, monkeypatch):
    """Same invariant the strategy routes hold: a key from a URL never
    reaches ``importlib``. Asserting on the marker rather than the status
    alone is the point -- a 404 is compatible with the module having already
    run its top-level code."""
    marker = _import_probe(tmp_path, monkeypatch, 'ftk_probe_indicator')
    resp = client.get('/api/indicators/ftk_probe_indicator:NotAStrategy')
    assert resp.status_code == 404, resp.text
    assert not marker.exists(), 'the URL path got to import a module'
    assert 'ftk_probe_indicator' not in sys.modules


def test_indicator_values_refuse_a_module_path_key_without_importing_it(client, tmp_path, monkeypatch):
    marker = _import_probe(tmp_path, monkeypatch, 'ftk_probe_values')
    resp = client.get('/api/products/SA/indicators/ftk_probe_values:NotAStrategy')
    assert resp.status_code == 404, resp.text
    assert not marker.exists(), 'the URL path got to import a module'
    assert 'ftk_probe_values' not in sys.modules


def test_indicator_reload_is_not_blocked_by_a_running_job(client, monkeypatch):
    """Unlike ``strategies/reload``: that 409 exists because a running
    backtest holds a ``Strategy`` class object, and nothing holds an
    ``Indicator`` across a request."""
    import web.routers.indicators as indicators_router

    monkeypatch.setattr(jobs_module.manager, 'any_active', lambda: True)
    resp = client.post('/api/indicators/reload')
    assert resp.status_code == 200, resp.text
    assert resp.json()['reloaded'] is True
    assert 'macd' in resp.json()['indicators']
    assert resp.json()['failed'] == {}
    assert indicators_router is not None


def test_indicator_reload_leaves_the_base_class_alone(client):
    """Reloading ``indicators.base`` would swap in a new ``Indicator`` object
    that every already-defined subclass no longer descends from, silently
    emptying the registry."""
    from indicators import Indicator as before

    assert client.post('/api/indicators/reload').status_code == 200

    from indicators import Indicator as after
    assert before is after
    assert client.get('/api/indicators').json(), 'the registry emptied on reload'


def test_a_badly_declared_class_costs_one_entry_not_the_catalog(client, tmp_path, monkeypatch):
    """Imports fine, declares nonsense. Every field `_describe` reads is one a
    user typed, so none of them may raise past it."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_nonsense', (
        'from indicators.base import Indicator, Output\n'
        'class FtkNonsense(Indicator):\n'
        '    pane = 3\n'
        '    precision = "two"\n'
        '    guides = 30\n'
        '    outputs = Output("x")\n'  # missing trailing comma
    ))
    resp = client.get('/api/indicators')
    assert resp.status_code == 200, resp.text
    catalog = {e['key']: e for e in resp.json()}
    assert catalog['macd']['errors'] == [], 'one bad class took a healthy one down'
    assert catalog['ftk_nonsense']['errors']


def test_a_failed_reload_does_not_leave_the_old_class_registered(client, tmp_path, monkeypatch):
    """The stale module would otherwise stay in `sys.modules`, so the catalog
    would report the indicator as healthy and the chart would go on drawing
    pre-edit code -- the opposite of what clicking Reload asks for."""
    module = tmp_path / 'ftk_edited.py'
    module.write_text(
        'from indicators.base import Indicator, Output\n'
        'class FtkEdited(Indicator):\n'
        '    outputs = (Output("x"),)\n',
        encoding='utf-8',
    )
    import indicators
    monkeypatch.setattr(indicators, '__path__', [*indicators.__path__, str(tmp_path)])

    assert 'ftk_edited' in {e['key'] for e in client.get('/api/indicators').json()}

    # The user now saves a version that does not compile.
    module.write_text('def broken(\n', encoding='utf-8')
    reloaded = client.post('/api/indicators/reload')
    assert reloaded.status_code == 200, reloaded.text
    assert any('ftk_edited' in mod for mod in reloaded.json()['failed'])

    entry = next(e for e in client.get('/api/indicators').json() if e['key'] == 'ftk_edited')
    assert entry['errors'], 'the catalog still reports the pre-edit class as healthy'
    monkeypatch.delitem(sys.modules, 'ftk_edited', raising=False)
    sys.modules.pop('indicators.ftk_edited', None)


def test_reload_drops_a_renamed_indicator_class(client, tmp_path, monkeypatch):
    """``importlib.reload`` re-executes into the module's existing namespace,
    so a class renamed in the edit used to survive under its old name: listed
    in the catalog, and still computable with pre-edit code."""
    module = tmp_path / 'ftk_renamed.py'
    module.write_text(
        'from indicators.base import Indicator, Output\n'
        'class FtkBefore(Indicator):\n'
        '    outputs = (Output("x"),)\n',
        encoding='utf-8',
    )
    import indicators
    monkeypatch.setattr(indicators, '__path__', [*indicators.__path__, str(tmp_path)])
    assert 'ftk_before' in {e['key'] for e in client.get('/api/indicators').json()}

    # A different length as well as a different name, so a same-second rewrite
    # cannot be served from the bytecode cache (it validates mtime *and* size).
    module.write_text(
        'from indicators.base import Indicator, Output\n'
        'class FtkAfterRename(Indicator):\n'
        '    outputs = (Output("x"),)\n',
        encoding='utf-8',
    )
    reloaded = client.post('/api/indicators/reload')
    assert reloaded.status_code == 200, reloaded.text
    assert 'ftk_after_rename' in reloaded.json()['indicators']
    assert 'ftk_before' not in reloaded.json()['indicators'], 'the pre-edit class survived the reload'
    assert client.get('/api/indicators/ftk_before').status_code == 404
    sys.modules.pop('indicators.ftk_renamed', None)


def test_strategy_reload_drops_a_renamed_class(client, tmp_path, monkeypatch):
    """Same ``importlib.reload`` trap on the strategy side, where the stale
    class would stay selectable for a backtest."""
    module = tmp_path / 'ftk_renamed_strategy.py'
    module.write_text(
        'from strategies.base import Strategy\n'
        'class FtkBeforeStrategy(Strategy):\n'
        '    pass\n',
        encoding='utf-8',
    )
    import strategies
    monkeypatch.setattr(strategies, '__path__', [*strategies.__path__, str(tmp_path)])
    assert 'ftk_before' in {e['key'] for e in client.get('/api/strategies').json()}

    module.write_text(
        'from strategies.base import Strategy\n'
        'class FtkAfterRenameStrategy(Strategy):\n'
        '    pass\n',
        encoding='utf-8',
    )
    reloaded = client.post('/api/strategies/reload')
    assert reloaded.status_code == 200, reloaded.text
    assert 'ftk_after_rename' in reloaded.json()['strategies']
    assert 'ftk_before' not in reloaded.json()['strategies'], 'the pre-edit class survived the reload'
    sys.modules.pop('strategies.ftk_renamed_strategy', None)


def test_reload_keeps_the_strategy_base_class(client):
    """The strategy-side twin of
    ``test_indicator_reload_leaves_the_base_class_alone``."""
    from strategies import Strategy as before

    assert client.post('/api/strategies/reload').status_code == 200

    from strategies import Strategy as after
    assert before is after
    assert client.get('/api/strategies').json(), 'the registry emptied on reload'


def _write_strategy(tmp_path, monkeypatch, name: str, body: str):
    """The strategy-side ``_write_indicator``: a module in a throwaway
    directory appended to the package path, never in ``strategies/``."""
    import strategies

    sys.modules.pop(f'strategies.{name}', None)
    (tmp_path / f'{name}.py').write_text(body, encoding='utf-8')
    monkeypatch.setattr(strategies, '__path__', [*strategies.__path__, str(tmp_path)])


def test_strategy_catalog_space_is_only_what_the_class_declared(client, tmp_path, monkeypatch):
    """The backtest form edits exactly ``space``; a param left out of it, or
    a class with nothing tunable, is not an error."""
    _write_strategy(tmp_path, monkeypatch, 'ftk_declared_strategy', (
        'from core.params import Int\n'
        'from strategies.base import Strategy\n'
        'class FtkDeclaredStrategy(Strategy):\n'
        '    params = {"period": 14, "window": 20, "lots": 1}\n'
        '    space = {"window": Int(5, 60)}\n'
        'class FtkPlainStrategy(Strategy):\n'
        '    params = {"lots": 1}\n'
    ))
    entry = client.get('/api/strategies/ftk_declared').json()
    assert list(entry['space']) == ['window']
    assert entry['errors'] == []
    plain = client.get('/api/strategies/ftk_plain').json()
    assert plain['space'] == {} and plain['space_error'] is None and plain['errors'] == []
    sys.modules.pop('strategies.ftk_declared_strategy', None)


def test_a_space_key_that_is_not_a_param_is_reported_and_refused(client, tmp_path, monkeypatch):
    """A typo in ``space`` pins the param the author meant to tune. It is
    listed in ``errors`` -- the one field the form shows -- and no override
    is accepted against a ``space`` that does not match ``params``."""
    _write_strategy(tmp_path, monkeypatch, 'ftk_typo_space_strategy', (
        'from core.params import Int\n'
        'from strategies.base import Strategy\n'
        'class FtkTypoSpaceStrategy(Strategy):\n'
        '    params = {"window": 20}\n'
        '    space = {"windwo": Int(5, 60)}\n'
    ))
    catalog = {e['key']: e for e in client.get('/api/strategies').json()}
    assert catalog['double_ma']['errors'] == []
    entry = catalog['ftk_typo_space']
    assert entry['space'] == {}
    assert any("'windwo', not in `params`" in e for e in entry['errors']), entry['errors']

    resp = client.post('/api/backtest', json={
        'strategy': 'ftk_typo_space', 'symbols': ['SA'],
        'start': '2024-01-01', 'end': '2024-06-01',
        'params': {'window': 30},
    })
    assert resp.status_code == 422, resp.text
    assert 'windwo' in resp.json()['detail']
    sys.modules.pop('strategies.ftk_typo_space_strategy', None)


def test_backtest_refuses_a_param_left_out_of_space(client):
    """``lots`` is declared on every strategy but tuned by none; over HTTP it
    stays at its default instead of being bounded by a guess."""
    before = len(store_module.list_runs(limit=1000))
    resp = client.post('/api/backtest', json={
        'strategy': 'double_ma', 'symbols': ['SA'],
        'start': '2024-01-01', 'end': '2024-06-01',
        'params': {'lots': 5},
    })
    assert resp.status_code == 422, resp.text
    assert 'not in its `space`' in resp.json()['detail']
    assert len(store_module.list_runs(limit=1000)) == before


def test_an_unimportable_strategy_costs_one_entry_not_the_panel(client, tmp_path, monkeypatch):
    """One private file saved mid-edit used to 500 the list, the reload and
    every backtest -- whichever strategy was asked for -- with no message."""
    _write_strategy(tmp_path, monkeypatch, 'ftk_syntax_strategy', 'def broken(\n')

    listed = client.get('/api/strategies')
    assert listed.status_code == 200, listed.text
    catalog = {e['key']: e for e in listed.json()}
    assert catalog['double_ma']['errors'] == []
    assert 'SyntaxError' in catalog['ftk_syntax_strategy']['errors'][0]

    assert client.get('/api/strategies/double_ma').status_code == 200

    reloaded = client.post('/api/strategies/reload')
    assert reloaded.status_code == 200, reloaded.text
    assert 'double_ma' in reloaded.json()['strategies']
    assert 'SyntaxError' in reloaded.json()['failed']['strategies.ftk_syntax_strategy']

    # Asked for by name, the broken one says why rather than "unknown".
    missing = client.get('/api/strategies/ftk_syntax')
    assert missing.status_code == 404
    assert 'ftk_syntax_strategy' in missing.json()['detail']
    assert 'SyntaxError' in missing.json()['detail']


@pytest.mark.parametrize('declaration', [
    '    space = {"period": (2, 100)}\n',   # a bare tuple where Int(2, 100) belongs
    '    space = 5\n',                      # not iterable
])
def test_a_malformed_strategy_space_costs_one_entry_not_the_catalog(client, tmp_path, monkeypatch, declaration):
    """``resolve_space`` raises ``TypeError`` for these, which the strategy
    ``_describe`` let through just as the indicator one once did."""
    _write_strategy(tmp_path, monkeypatch, 'ftk_badspace_strategy', (
        'from strategies.base import Strategy\n'
        'class FtkBadspaceStrategy(Strategy):\n'
        '    params = {"period": 14}\n'
        + declaration
    ))
    resp = client.get('/api/strategies')
    assert resp.status_code == 200, resp.text
    catalog = {e['key']: e for e in resp.json()}
    assert catalog['double_ma']['errors'] == [], 'one bad class took a healthy one down'
    assert catalog['ftk_badspace']['space_error']
    assert catalog['ftk_badspace']['space_error'] in catalog['ftk_badspace']['errors']
    sys.modules.pop('strategies.ftk_badspace_strategy', None)


def test_strategy_reload_checks_for_jobs_inside_hold_starts(client, monkeypatch):
    """Checked outside it, a backtest could be submitted between the check and
    the reload -- the race ``hold_starts`` exists to close for registry
    writes."""
    import contextlib

    import web.routers.strategies as strategies_router

    inside = []
    checked_inside = []

    @contextlib.contextmanager
    def spy_hold_starts():
        inside.append(True)
        try:
            yield
        finally:
            inside.pop()

    def spy_any_active():
        checked_inside.append(bool(inside))
        return False

    monkeypatch.setattr(strategies_router.job_manager, 'hold_starts', spy_hold_starts)
    monkeypatch.setattr(strategies_router.job_manager, 'any_active', spy_any_active)
    assert client.post('/api/strategies/reload').status_code == 200
    assert checked_inside == [True]

    monkeypatch.setattr(strategies_router.job_manager, 'any_active', lambda: True)
    assert client.post('/api/strategies/reload').status_code == 409


@pytest.mark.parametrize('declaration', [
    '    space = {"period": (2, 100)}\n',   # a bare tuple where Int(2, 100) belongs
    '    space = 5\n',                      # not iterable
    '    space = {"perod": Int(2, 100)}\n', # a typo: not a key of `params`
])
def test_a_malformed_space_costs_one_entry_not_the_catalog(client, tmp_path, monkeypatch, declaration):
    """``resolve_space`` raises ``TypeError`` for the first two, which
    ``_describe`` used to let through -- 500ing the catalog and blanking the
    picker for every healthy indicator. Each lands in ``errors``, which is
    what the picker shows."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_badspace', (
        'from indicators.base import Indicator, Int, Output\n'
        'class FtkBadspace(Indicator):\n'
        '    params = {"period": 14}\n'
        + declaration +
        '    outputs = (Output("x"),)\n'
    ))
    resp = client.get('/api/indicators')
    assert resp.status_code == 200, resp.text
    catalog = {e['key']: e for e in resp.json()}
    assert catalog['macd']['errors'] == [], 'one bad class took a healthy one down'
    assert catalog['ftk_badspace']['space_error']
    assert catalog['ftk_badspace']['space_error'] in catalog['ftk_badspace']['errors']
    assert client.get('/api/indicators/ftk_badspace').status_code == 200


@pytest.mark.parametrize('declaration', [
    '    space = {"period": (2, 100)}\n',   # reaches `_overrides` as a tuple, not a Spec
    '    space = 5\n',                      # makes `resolve_space` itself raise
])
def test_an_override_against_a_malformed_space_is_refused(
    client, synthetic_bars, tmp_path, monkeypatch, declaration,
):
    """Not a 500, and not accepted either: the author tried to bound the
    param, and a range that cannot be read bounds nothing."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_badspace_values', (
        'from indicators.base import Indicator, Output\n'
        'class FtkBadspaceValues(Indicator):\n'
        '    params = {"period": 14}\n'
        + declaration +
        '    outputs = (Output("x"),)\n'
        '    def compute(self, ctx, sym):\n'
        '        return {"x": ctx.close(sym)}\n'
    ))
    # Defaults still compute -- only overriding needs the space.
    assert client.get('/api/products/SA/indicators/ftk_badspace_values').status_code == 200
    resp = client.get('/api/products/SA/indicators/ftk_badspace_values?p=period=20')
    assert resp.status_code == 422, resp.text
    assert 'space' in resp.json()['detail']


def test_a_param_left_out_of_space_cannot_be_overridden(client, synthetic_bars, tmp_path, monkeypatch):
    """No declared range, no override: the param stays at its default rather
    than being bounded by a guess."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_offset', (
        'from indicators.base import Indicator, Output\n'
        'class FtkOffset(Indicator):\n'
        '    params = {"offset": 0}\n'
        '    outputs = (Output("x"),)\n'
        '    def compute(self, ctx, sym):\n'
        '        return {"x": ctx.close(sym) + self.p["offset"]}\n'
    ))
    assert client.get('/api/products/SA/indicators/ftk_offset').status_code == 200
    resp = client.get('/api/products/SA/indicators/ftk_offset?p=offset=5')
    assert resp.status_code == 422, resp.text
    assert 'not in its `space`' in resp.json()['detail']


@pytest.mark.parametrize('declaration, query, why', [
    ('    space = {"period": Int(2, 100)}\n', 'p=period=99999999999', 'a number for a None default skipped the bound'),
    ('    space = {"period": Int(2, 100)}\n', 'p=period=nan', 'nor was it checked for being finite'),
    ('    space = {"period": Int(2, 100)}\n', 'p=period=500', 'or against its declared range'),
    ('    space = {"period": Int(2, 100)}\n', 'p=period=abc', 'a string against a numeric space'),
])
def test_a_param_with_a_none_default_is_still_bounded(
    client, synthetic_bars, tmp_path, monkeypatch, declaration, query, why,
):
    """``period = None`` -- "pick a sensible window yourself" -- gives
    ``_coerce`` no type to pin to, and it used to return whatever arrived."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_nonedefault', (
        'from indicators.base import Indicator, Int, Output\n'
        'class FtkNonedefault(Indicator):\n'
        '    params = {"period": None}\n'
        + declaration +
        '    outputs = (Output("x"),)\n'
        '    def compute(self, ctx, sym):\n'
        '        return {"x": ctx.close(sym)}\n'
    ))
    assert client.get('/api/products/SA/indicators/ftk_nonedefault?p=period=20').status_code == 200
    resp = client.get(f'/api/products/SA/indicators/ftk_nonedefault?{query}')
    assert resp.status_code == 422, f'{why}: {resp.text}'


def test_a_raising_constraint_is_the_users_error_not_a_500(client, synthetic_bars, tmp_path, monkeypatch):
    _write_indicator(tmp_path, monkeypatch, 'ftk_badconstraint', (
        'from indicators.base import Indicator, Int, Output\n'
        'class FtkBadconstraint(Indicator):\n'
        '    params = {"period": 14}\n'
        '    space = {"period": Int(2, 100)}\n'
        '    constraints = (lambda p: p["no_such_param"] > 0,)\n'
        '    outputs = (Output("x"),)\n'
        '    def compute(self, ctx, sym):\n'
        '        return {"x": ctx.close(sym)}\n'
    ))
    resp = client.get('/api/products/SA/indicators/ftk_badconstraint?p=period=20')
    assert resp.status_code == 422, resp.text
    assert 'KeyError' in resp.json()['detail']


def test_a_name_clash_shows_both_modules_as_errors_in_the_catalog(client, synthetic_bars, tmp_path, monkeypatch):
    source = (
        'from indicators.base import Indicator, Output\n'
        'class FtkWebClash(Indicator):\n'
        '    outputs = (Output("x"),)\n'
    )
    _write_indicator(tmp_path, monkeypatch, 'ftk_web_clash_a', source)
    _write_indicator(tmp_path, monkeypatch, 'ftk_web_clash_b', source)

    catalog = {e['key']: e for e in client.get('/api/indicators').json()}
    assert 'ftk_web_clash' not in catalog
    for key in ('ftk_web_clash_a', 'ftk_web_clash_b'):
        assert 'share the short name' in catalog[key]['errors'][0]
    assert client.get('/api/products/SA/indicators/ftk_web_clash').status_code == 404


def test_a_broken_entry_never_shares_a_key_with_a_working_class(client, tmp_path, monkeypatch):
    """``ftk_keyed.py`` holds a healthy ``FtkKeyed`` *and* one side of a
    clash, so its module-level error entry would otherwise take the key
    ``ftk_keyed`` too -- and the picker would tick both rows as one."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_keyed', (
        'from indicators.base import Indicator, Output\n'
        'class FtkKeyed(Indicator):\n'
        '    outputs = (Output("x"),)\n'
        'class FtkKeyedDup(Indicator):\n'
        '    outputs = (Output("x"),)\n'
    ))
    _write_indicator(tmp_path, monkeypatch, 'ftk_keyed_elsewhere', (
        'from indicators.base import Indicator, Output\n'
        'class FtkKeyedDup(Indicator):\n'
        '    outputs = (Output("x"),)\n'
    ))

    entries = client.get('/api/indicators').json()
    keys = [e['key'] for e in entries]
    assert len(keys) == len(set(keys)), f'duplicate catalog keys: {sorted(keys)}'

    by_key = {e['key']: e for e in entries}
    assert by_key['ftk_keyed']['errors'] == [], 'the healthy class lost its entry'
    assert by_key['indicators.ftk_keyed']['errors']
    # A module with no healthy class of that name keeps the short key.
    assert by_key['ftk_keyed_elsewhere']['errors']


def test_an_all_nan_output_reports_no_warmup_at_all(client, synthetic_bars, tmp_path, monkeypatch):
    """`valid_from: null` is what the "needs more bars" banner keys off; with
    a number there instead, the UI would draw an empty pane and say nothing."""
    _write_indicator(tmp_path, monkeypatch, 'ftk_allnan', (
        'import numpy as np\n'
        'from indicators.base import Indicator, Output\n'
        'class FtkAllnan(Indicator):\n'
        '    outputs = (Output("x"),)\n'
        '    def compute(self, ctx, sym):\n'
        '        return {"x": np.full(len(ctx), np.nan)}\n'
    ))
    resp = client.get('/api/products/SA/indicators/ftk_allnan')
    assert resp.status_code == 200, resp.text
    series = resp.json()['outputs']['x']
    assert series['valid_from'] is None
    assert set(series['values']) == {None}


def test_bars_and_market_cache_invalidate_blocks_stale_concurrent_load(monkeypatch):
    """If invalidate() runs while a slow load is computing bars/market data,
    the stale result must NOT be stored back into the cache."""
    import web.barscache as barscache_mod
    import web.marketcache as marketcache_mod

    bc = barscache_mod.BarsCache(maxsize=4)
    calls = 0

    class _FakeDM:
        def __init__(self, symbols):
            self.symbols = symbols

        def load_series_dataframe(
            self, series='weighted', start_date=None, end_date=None, symbol=None
        ):
            nonlocal calls
            calls += 1
            if calls == 1:
                bc.invalidate()
                return {'version': 1}
            return {'version': 2}

    monkeypatch.setattr(barscache_mod, 'DataManager', _FakeDM)
    assert bc.get('SA', None, None) == {'version': 1}
    # Stale result must not have been cached; second call loads fresh data.
    assert bc.get('SA', None, None) == {'version': 2}
    assert calls == 2

    mc = marketcache_mod.MarketCache(maxsize=4)
    m_calls = 0

    def fake_load_market(symbols, start, end, update=False):
        nonlocal m_calls
        m_calls += 1
        if m_calls == 1:
            mc.invalidate()
            return {'version': 1}
        return {'version': 2}

    monkeypatch.setattr(marketcache_mod, 'load_market', fake_load_market)
    assert mc.get(['SA'], None, None) == {'version': 1}
    assert mc.get(['SA'], None, None) == {'version': 2}
    assert m_calls == 2


def test_backtest_api_persists_execution_config_and_product_close_today_fee(client, monkeypatch):
    seen_roll_modes = []

    def fake_get(symbols, start, end, update=False, roll_mode='calendar'):
        seen_roll_modes.append(roll_mode)
        return build_trending_market(tuple(symbols))

    monkeypatch.setattr(marketcache_module.cache, 'get', fake_get)

    resp = client.post('/api/backtest', json={
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'start': '2024-01-01',
        'end': '2024-06-01',
        'cash': 100_000.0,
        'slippage': 1.0,
        'roll_mode': 'oi',
        'limit_lock_pct': 0.035,
        'min_volume': 50.0,
    })
    assert resp.status_code == 200, resp.text
    job = _wait_job(client, resp.json()['job_id'])
    assert job['status'] == 'done', job
    assert seen_roll_modes == ['oi']
    assert 'n_limit_blocks' in job['result']['metrics']
    assert 'n_liquidity_skips' in job['result']['metrics']

    run_detail = client.get(f"/api/runs/{resp.json()['run_id']}").json()
    assert run_detail['config'] == {
        'roll_mode': 'oi',
        'compound': True,
        'limit_lock_pct': 0.035,
        'min_volume': 50.0,
    }

    # Invalid execution config rejected with 422 before creating a run.
    bad = client.post('/api/backtest', json={
        'strategy': 'double_ma', 'symbols': ['SA'],
        'start': '2024-01-01', 'end': '2024-06-01',
        'limit_lock_pct': 1.5,
    })
    assert bad.status_code == 422

    # Product close-today commission round-trips through POST / GET / DELETE.
    created = client.post('/api/products/ZZCT', json={
        'exchange': 'SHFE', 'name': 'CloseTodayTest', 'name_zh': '平今测试',
        'start_year': 2020, 'multiplier': 10, 'tick_size': 1, 'margin_rate': 0.1,
        'commission_rate': 0.0001, 'close_today_rate': 0.0,
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body['close_today_rate'] == 0.0
    assert body['costs']['close_today_rate'] == 0.0
    assert body['costs']['close_today_per_lot'] is None
    client.delete('/api/products/ZZCT')


def test_annotate_inf_metrics_includes_annualized_return():
    out = annotate_inf_metrics({'annualized_return': float('inf'), 'calmar_ratio': 1.0})
    assert out['annualized_return'] is None
    assert out['annualized_return_is_inf'] is True
    assert out['calmar_ratio_is_inf'] is False


def test_catalog_file_paths_are_relative_not_absolute(client):
    for ep in ('/api/strategies', '/api/factors', '/api/indicators'):
        rows = client.get(ep).json()
        for row in rows:
            if row.get('file'):
                assert not os.path.isabs(row['file']), f'{ep} leaked absolute path: {row["file"]}'


def test_product_bars_and_indicator_pass_roll_mode_to_bars_cache(client, monkeypatch):
    import pandas as pd
    import web.barscache as barscache_mod

    seen = []
    dates = pd.bdate_range('2024-01-02', periods=5)
    frame = pd.DataFrame({
        'open': [100.0] * 5, 'high': [101.0] * 5, 'low': [99.0] * 5,
        'close': [100.0] * 5, 'settle': [100.0] * 5,
        'oi': [1000.0] * 5, 'volume': [500.0] * 5,
    }, index=dates)

    def fake_get(symbol, start=None, end=None, series='weighted', roll_mode='calendar'):
        seen.append((symbol, series, roll_mode))
        return frame

    monkeypatch.setattr(barscache_mod.cache, 'get', fake_get)
    r_bars = client.get('/api/products/SA/bars?series=main&roll_mode=oi')
    assert r_bars.status_code == 200
    r_ind = client.get('/api/products/SA/indicators/ma?series=main_adj&roll_mode=oi')
    assert r_ind.status_code == 200
    assert seen == [('SA', 'main', 'oi'), ('SA', 'main_adj', 'oi')]


