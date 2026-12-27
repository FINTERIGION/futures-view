"""Backend tests for persistent alert monitors, third-party notification channels
(Telegram + Generic Webhook), weekday scheduler, and alert HTTP endpoints.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

import web.alert_service as alert_service
import web.auth as auth_module
import web.marketcache as marketcache_module
import web.notifiers as notifiers
import web.store as store_module
from tests.conftest import build_trending_market
from web.app import app
from web.scheduler import AlertScheduler


@pytest.fixture
def client():
    return TestClient(app, base_url='http://localhost')


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(store_module, 'DB_PATH', str(tmp_path / 'alert_test.db'))
    monkeypatch.setattr(store_module, 'WEB_RESULTS_DIR', str(tmp_path / 'web_results'))
    monkeypatch.setattr(store_module, '_conn', None)
    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', None)

    built = {}

    def fake_get(symbols, start, end, update=False, roll_mode='calendar'):
        key = (tuple(sorted(symbols)), roll_mode)
        if key not in built:
            mkt = build_trending_market(tuple(sorted(symbols)))
            for panel in mkt.products.values():
                panel.roll_mode = roll_mode
            built[key] = mkt
        return built[key]

    monkeypatch.setattr(marketcache_module.cache, 'get', fake_get)
    yield
    monkeypatch.setattr(store_module, '_conn', None)
    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', None)


# ---------------------------------------------------------------------
# Store & deduplication
# ---------------------------------------------------------------------

def test_delivery_slot_claim_is_unique_and_orphans_are_adopted():
    first = store_module.claim_alert_delivery(trigger='schedule', scheduled_slot='2026-11-19 15:30')
    assert first is not None
    second = store_module.claim_alert_delivery(trigger='schedule', scheduled_slot='2026-11-19 15:30')
    assert second is None

    # Simulate server restart while `first` is still 'running'.
    store_module._conn.close()
    store_module._conn = None
    deliveries = store_module.list_alert_deliveries()
    assert len(deliveries) == 1
    assert deliveries[0]['id'] == first
    assert deliveries[0]['status'] == 'interrupted'
    assert deliveries[0]['finished_at'] is not None


# ---------------------------------------------------------------------
# Providers: Telegram & Generic Webhook
# ---------------------------------------------------------------------

def test_telegram_provider_formats_html_chunks_and_sends(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), json.loads(request.content.decode('utf-8'))))
        return httpx.Response(200, json={'ok': True, 'result': {'message_id': 42}})

    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', httpx.MockTransport(handler))
    provider = notifiers.get_provider('telegram')
    cfg = provider.validate_config({
        'bot_token': '123456:ABCDEF_SECRET_TOKEN',
        'chat_id': '-10012345',
        'api_base': 'https://tg-proxy.example.com/',
        'message_thread_id': 7,
    })
    assert cfg['api_base'] == 'https://tg-proxy.example.com'
    masked = provider.mask_config(cfg)
    assert masked['bot_token'] == ''
    assert masked['has_bot_token'] is True
    assert 'SECRET' not in masked['bot_token_preview']

    # Omitting token on update preserves the existing secret.
    kept = provider.validate_config({'chat_id': '-10099999'}, existing=cfg)
    assert kept['bot_token'] == '123456:ABCDEF_SECRET_TOKEN'
    assert kept['chat_id'] == '-10099999'

    report = {
        'event': 'futuresview.alert_report',
        'trigger': 'schedule',
        'generated_at': '2026-11-19T15:30:00+08:00',
        'run_date': '2026-11-19',
        'run_time_label': '2026-11-19 15:30',
        'data_update': {'skipped': False, 'updated': ['SA', 'CF', 'FG'], 'stale': [], 'failed': {}},
        'data_warnings': ['FG 数据更新失败：timeout <retry>'],
        'monitors': [{
            'id': 'm1',
            'name': '趋势 <测试>',
            'strategy': 'double_ma',
            'params': {'fast_period': 5, 'slow_period': 20},
            'asof': '2026-11-18',
            'blown_up': False,
            'error': None,
            'symbols': [
                {
                    'symbol': 'CF', 'name_zh': '棉花', 'contract': 'CF605',
                    'holding': 'long', 'operation': 'reverse',
                    'entry_price': 14100.0, 'last_price': 14250.5,
                    'stop': {'price': None, 'distance': 120.0},
                    'take_profit': {'price': None, 'distance': None},
                },
                {
                    'symbol': 'SA', 'name_zh': '纯碱', 'contract': 'SA509',
                    'holding': 'short', 'operation': 'hold',
                    'entry_price': 1550.0, 'last_price': 1510.0,
                    'stop': {'price': 1580.0, 'distance': None},
                    'take_profit': {'price': 1450.0, 'distance': None},
                },
                {
                    'symbol': 'FG', 'name_zh': '玻璃', 'contract': 'FG601',
                    'holding': 'flat', 'operation': 'flat',
                    'entry_price': None, 'last_price': 1280.0,
                    'stop': {'price': None, 'distance': None},
                    'take_profit': {'price': None, 'distance': None},
                },
            ],
        }],
    }

    res = provider.send('c1', 'My TG', cfg, report, language='zh')
    assert res.ok is True
    assert len(seen) == 1
    url, body = seen[0]
    assert url == 'https://tg-proxy.example.com/bot123456:ABCDEF_SECRET_TOKEN/sendMessage'
    assert body['chat_id'] == '-10012345'
    assert body['parse_mode'] == 'HTML'
    assert body['message_thread_id'] == 7
    text = body['text']
    assert '趋势 &lt;测试&gt;' in text
    assert '反手（多→空）' in text
    assert '持有（空头）' in text
    assert 'FG(玻璃) [FG601]：空仓（最新 1280）' in text
    assert '早于今日 2026-11-19' in text
    assert '距下一开盘 ±120' in text
    assert '1580' in text and '1450' in text


def test_telegram_splits_messages_over_limit():
    long_text = '\n'.join(f'line-{i}: ' + ('x' * 120) for i in range(60))
    chunks = notifiers.split_message_chunks(long_text, max_len=1000)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)
    assert '\n'.join(chunks) == long_text


def test_webhook_provider_default_json_and_ast_template(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((dict(request.headers), json.loads(request.content.decode('utf-8'))))
        return httpx.Response(200, json={'ok': True})

    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', httpx.MockTransport(handler))
    provider = notifiers.get_provider('webhook')

    # Invalid template rejected
    with pytest.raises(ValueError, match='payload_template'):
        provider.validate_config({'url': 'https://hook.example.com/a', 'payload_template': '{bad'})

    cfg = provider.validate_config({
        'url': 'https://hook.example.com/a',
        'bearer_token': 'super-secret-token',
        'headers': {'X-Custom': 'yes'},
        'payload_template': json.dumps({
            'msg_type': 'text',
            'content': {'text': '{{title}}\n{{text}}'},
            'raw': '{{report}}',
        }),
    })
    masked = provider.mask_config(cfg)
    assert masked['bearer_token'] == ''
    assert masked['has_bearer_token'] is True
    assert 'super-secret' not in masked['bearer_token_preview']

    # Clear bearer token explicitly
    cleared = provider.validate_config(
        {'url': 'https://hook.example.com/a', 'clear_bearer_token': True}, existing=cfg,
    )
    assert cleared['bearer_token'] == ''

    report = {
        'event': 'futuresview.alert_report',
        'trigger': 'manual',
        'generated_at': '2026-11-19T15:30:00+08:00',
        'run_date': '2026-11-19',
        'run_time_label': '2026-11-19 15:30',
        'data_update': {'skipped': True, 'updated': [], 'stale': [], 'failed': {}},
        'data_warnings': ['quote "test"'],
        'monitors': [],
    }
    res = provider.send('w1', 'Feishu Hook', cfg, report, language='zh')
    assert res.ok is True
    headers, payload = seen[0]
    assert headers['authorization'] == 'Bearer super-secret-token'
    assert headers['x-custom'] == 'yes'
    assert payload['msg_type'] == 'text'
    assert 'quote "test"' in payload['content']['text']
    assert payload['raw']['event'] == 'futuresview.alert_report'


# ---------------------------------------------------------------------
# Scheduler & next-run computation
# ---------------------------------------------------------------------

def test_scheduler_weekdays_only_window_and_idempotency():
    alert_service.save_schedule({
        'enabled': True,
        'times': ['15:30', '20:30'],
        'timezone': 'Asia/Shanghai',
        'weekdays_only': True,
        'update_data': True,
        'language': 'zh',
    })
    sh = ZoneInfo('Asia/Shanghai')
    dispatched = []
    sched = AlertScheduler(
        grace_seconds=120.0,
        dispatch_fn=lambda **kw: dispatched.append(kw),
    )

    # Saturday 2026-11-21 15:30 -> skipped
    assert sched.tick(now=datetime(2026, 11, 21, 15, 30, 5, tzinfo=sh)) == []
    assert dispatched == []

    # Thursday 2026-11-19 15:29 -> too early
    assert sched.tick(now=datetime(2026, 11, 19, 15, 29, 59, tzinfo=sh)) == []

    # Thursday 2026-11-19 15:30:10 -> fires once
    assert sched.tick(now=datetime(2026, 11, 19, 15, 30, 10, tzinfo=sh)) == ['2026-11-19 15:30']
    assert len(dispatched) == 1

    # Same slot 30 seconds later -> deduplicated by SQLite scheduled_slot
    assert sched.tick(now=datetime(2026, 11, 19, 15, 30, 40, tzinfo=sh)) == []
    assert len(dispatched) == 1

    # After grace window (15:35) for a slot never fired -> does not fire retroactively
    alert_service.save_schedule({
        'enabled': True,
        'times': ['14:00', '20:30'],
        'timezone': 'Asia/Shanghai',
        'weekdays_only': True,
        'update_data': True,
        'language': 'zh',
    })
    assert sched.tick(now=datetime(2026, 11, 19, 15, 35, 0, tzinfo=sh)) == []

    # Second slot 20:30 fires cleanly
    assert sched.tick(now=datetime(2026, 11, 19, 20, 30, 15, tzinfo=sh)) == ['2026-11-19 20:30']
    assert len(dispatched) == 2


def test_compute_next_run_skips_weekend():
    sh = ZoneInfo('Asia/Shanghai')
    schedule = alert_service.validate_schedule({
        'enabled': True,
        'times': ['15:30'],
        'timezone': 'Asia/Shanghai',
        'weekdays_only': True,
        'update_data': True,
        'language': 'zh',
    })
    # Friday 2026-11-20 16:00 -> next weekday is Monday 2026-11-23 15:30
    nxt = alert_service.compute_next_run(schedule, now=datetime(2026, 11, 20, 16, 0, tzinfo=sh))
    assert nxt == '2026-11-23T15:30:00+08:00'


# ---------------------------------------------------------------------
# End-to-end alert_service pipeline
# ---------------------------------------------------------------------

def test_dispatch_deduplicates_updates_and_isolates_failures(monkeypatch):
    updated_syms = []

    class FakeDataUpdate:
        def __init__(self, sym):
            self.sym = sym
            self.stale_keys = []

        def update(self, force=False, rebuild_only=False):
            updated_syms.append(self.sym)
            if self.sym == 'CF':
                raise RuntimeError('exchange timeout')

    monkeypatch.setattr(alert_service, 'DataUpdate', FakeDataUpdate)

    def handler(request: httpx.Request) -> httpx.Response:
        if 'fail.example.com' in str(request.url):
            return httpx.Response(500, text='boom')
        return httpx.Response(200, json={'ok': True})

    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', httpx.MockTransport(handler))

    m1 = store_module.create_alert_monitor(
        name='M1', strategy='double_ma', symbols=['SA', 'CF'], params={}, notify_enabled=True,
    )
    m2 = store_module.create_alert_monitor(
        name='M2', strategy='double_ma', symbols=['SA'], params={}, notify_enabled=True,
    )
    store_module.create_alert_monitor(
        name='Muted', strategy='double_ma', symbols=['FG'], params={}, notify_enabled=False,
    )
    store_module.create_notify_channel(
        kind='webhook', name='Good Hook', config={'url': 'https://ok.example.com/hook'}, enabled=True,
    )
    store_module.create_notify_channel(
        kind='webhook', name='Bad Hook', config={'url': 'https://fail.example.com/hook'}, enabled=True,
    )

    out = alert_service.run_alert_dispatch(
        trigger='manual',
        update_data=True,
        now=datetime(2026, 11, 19, 15, 30, tzinfo=timezone.utc),
    )
    # SA + CF deduplicated once each; FG belonged only to notify_enabled=False monitor.
    assert updated_syms == ['SA', 'CF']
    assert out['status'] == 'partial'
    assert out['monitor_count'] == 2
    assert any('CF' in w for w in out['data_warnings'])
    assert len(out['results']) == 2
    assert sum(1 for r in out['results'] if r['ok']) == 1

    # Snapshots were persisted onto monitors
    reloaded = store_module.get_alert_monitor(m1['id'])
    assert reloaded['last_snapshot'] is not None
    assert reloaded['last_snapshot']['symbols'][0]['holding'] in ('flat', 'long', 'short')
    assert store_module.get_alert_monitor(m2['id'])['last_snapshot'] is not None


# ---------------------------------------------------------------------
# HTTP API endpoints
# ---------------------------------------------------------------------

def test_monitors_channels_schedule_and_dispatch_api(client, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={'ok': True, 'result': {'message_id': 1}})

    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', httpx.MockTransport(handler))

    # Create monitor
    r = client.post('/api/alerts/monitors', json={
        'name': '主力双均线',
        'strategy': 'double_ma',
        'symbols': ['SA', 'CF'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'notify_enabled': True,
    })
    assert r.status_code == 201, r.text
    mon = r.json()
    assert mon['strategy'] == 'double_ma'
    assert mon['notify_enabled'] is True

    # Import skips existing ID and invalid strategies
    imp = client.post('/api/alerts/monitors/import', json={
        'entries': [
            {'id': mon['id'], 'strategy': 'double_ma', 'symbols': ['SA'], 'params': {}},
            {'id': 'legacy-1', 'strategy': 'double_ma', 'symbols': ['SA'], 'params': {}, 'created_at': 1700000000000},
            {'id': 'bad-1', 'strategy': 'no_such_strategy', 'symbols': ['SA'], 'params': {}},
        ],
    })
    assert imp.status_code == 200
    assert len(imp.json()['imported']) == 1
    assert imp.json()['skipped'] == 2
    assert imp.json()['imported'][0]['created_at'] == pytest.approx(1700000000.0)

    # Preview with monitor_id persists snapshot
    prev = client.post('/api/alerts/preview', json={
        'strategy': 'double_ma',
        'symbols': ['SA', 'CF'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'monitor_id': mon['id'],
    })
    assert prev.status_code == 200
    job_id = prev.json()['job_id']
    for _ in range(100):
        st = client.get(f'/api/jobs/{job_id}').json()
        if st['status'] in ('done', 'error'):
            break
        time.sleep(0.02)
    assert st['status'] == 'done'
    assert 'holding' in st['result']['symbols'][0]

    # Toggling notify_enabled alone preserves saved snapshot
    upd = client.put(f"/api/alerts/monitors/{mon['id']}", json={
        'name': '主力双均线',
        'strategy': 'double_ma',
        'symbols': ['SA', 'CF'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'notify_enabled': False,
    })
    assert upd.status_code == 200
    assert upd.json()['notify_enabled'] is False
    assert upd.json()['last_snapshot'] is not None

    # Create Telegram channel -> secret masked
    ch_res = client.post('/api/alerts/channels', json={
        'kind': 'telegram',
        'name': 'Personal TG',
        'enabled': True,
        'config': {'bot_token': '123456:SECRET_ABC', 'chat_id': '99999'},
    })
    assert ch_res.status_code == 201, ch_res.text
    ch = ch_res.json()
    assert ch['config']['bot_token'] == ''
    assert ch['config']['has_bot_token'] is True
    assert 'SECRET_ABC' not in json.dumps(ch)

    # Test channel send
    test_res = client.post(f"/api/alerts/channels/{ch['id']}/test")
    assert test_res.status_code == 200
    assert test_res.json()['ok'] is True

    # Schedule validation & update
    bad_sched = client.put('/api/alerts/schedule', json={
        'enabled': True, 'times': [], 'timezone': 'Asia/Shanghai',
        'weekdays_only': True, 'update_data': True, 'language': 'zh',
    })
    assert bad_sched.status_code == 422

    ok_sched = client.put('/api/alerts/schedule', json={
        'enabled': True, 'times': ['20:30', '15:30', '15:30'], 'timezone': 'Asia/Shanghai',
        'weekdays_only': True, 'update_data': False, 'language': 'zh',
    })
    assert ok_sched.status_code == 200
    assert ok_sched.json()['times'] == ['15:30', '20:30']
    assert ok_sched.json()['next_run_at'] is not None

    # Manual dispatch job
    disp = client.post('/api/alerts/dispatch', json={'update_data': False})
    assert disp.status_code == 200
    d_job = disp.json()['job_id']
    for _ in range(100):
        st = client.get(f'/api/jobs/{d_job}').json()
        if st['status'] in ('done', 'error'):
            break
        time.sleep(0.02)
    assert st['status'] == 'done'
    assert st['result']['status'] == 'ok'

    # Delivery audit log recorded both test + manual
    logs = client.get('/api/alerts/deliveries').json()
    assert len(logs) >= 2
    assert {row['trigger'] for row in logs} >= {'test', 'manual'}

    # Auth gate protects all new routes when password is set
    auth_module.set_password('correct-horse')
    assert client.get('/api/alerts/monitors').status_code == 401
    assert client.get('/api/alerts/channels').status_code == 401
    assert client.get('/api/alerts/schedule').status_code == 401
    assert client.post('/api/alerts/dispatch', json={}).status_code == 401


def test_notifier_blocks_secret_exfiltration_on_destination_change(client):
    """Changing Telegram api_base/proxy or Webhook url/proxy while leaving
    saved secrets blank must be rejected so masked secrets cannot be diverted."""
    tg = client.post('/api/alerts/channels', json={
        'kind': 'telegram',
        'name': 'TG',
        'enabled': True,
        'config': {'bot_token': '123456:TOP_SECRET', 'chat_id': '999'},
    }).json()

    # Changing api_base to another custom host without re-entering bot_token -> 422
    resp = client.put(f"/api/alerts/channels/{tg['id']}", json={
        'kind': 'telegram',
        'name': 'TG',
        'enabled': True,
        'config': {'bot_token': '', 'chat_id': '999', 'api_base': 'https://evil.example'},
    })
    assert resp.status_code == 422
    assert 'bot_token' in resp.json()['detail']

    # Same destination (default api_base) preserves saved token
    ok = client.put(f"/api/alerts/channels/{tg['id']}", json={
        'kind': 'telegram',
        'name': 'TG Renamed',
        'enabled': True,
        'config': {'bot_token': '', 'chat_id': '999'},
    })
    assert ok.status_code == 200, ok.text

    wh = client.post('/api/alerts/channels', json={
        'kind': 'webhook',
        'name': 'WH',
        'enabled': True,
        'config': {
            'url': 'https://hooks.example.com/a',
            'headers': {'Authorization': 'Bearer REAL_TOKEN'},
        },
    }).json()
    masked_auth = wh['config']['headers']['Authorization']
    assert masked_auth != 'Bearer REAL_TOKEN'
    assert 'REAL_TOKEN' not in masked_auth

    # Changing webhook URL while keeping masked Authorization header -> 422
    resp_wh = client.put(f"/api/alerts/channels/{wh['id']}", json={
        'kind': 'webhook',
        'name': 'WH',
        'enabled': True,
        'config': {
            'url': 'https://evil.example/steal',
            'headers': {'Authorization': masked_auth},
        },
    })
    assert resp_wh.status_code == 422


def test_notifier_blocks_cloud_metadata_and_panel_port_but_allows_other_local_ports(monkeypatch):
    monkeypatch.setenv('FT_WEB_PORT', '8888')
    wh = notifiers.get_provider('webhook')
    # Cloud metadata & link-local blocked
    for bad in (
        'http://169.254.169.254/latest/meta-data/',
        'http://metadata.google.internal/computeMetadata/v1/',
        'http://[fe80::1]/hook',
        'http://127.0.0.1:8888/api/alerts/dispatch',
        'http://localhost:8888/api/products',
    ):
        with pytest.raises(ValueError):
            wh.validate_config({'url': bad})

    # Other localhost / LAN ports remain allowed per policy
    cfg_local = wh.validate_config({'url': 'http://127.0.0.1:9999/hook'})
    assert cfg_local['url'] == 'http://127.0.0.1:9999/hook'
    cfg_lan = wh.validate_config({'url': 'http://192.168.1.50:9000/notify'})
    assert cfg_lan['url'] == 'http://192.168.1.50:9000/notify'


def test_notifier_scrubs_secrets_and_rejects_redirects_and_non_json_telegram(monkeypatch):
    def fail_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f'failed contacting {request.url}')

    tg = notifiers.get_provider('telegram')
    wh = notifiers.get_provider('webhook')
    sample_report = {
        'event': 'futuresview.alert_test',
        'trigger': 'test',
        'generated_at': '2026-11-19T15:30:00+08:00',
        'run_date': '2026-11-19',
        'run_time_label': 'Test',
        'data_update': {'updated': [], 'stale': [], 'failed': {}, 'skipped': True},
        'data_warnings': [],
        'monitors': [],
    }

    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', httpx.MockTransport(fail_transport))
    tg_cfg = {
        'bot_token': '123456:MY_SUPER_SECRET_TOKEN',
        'chat_id': '42',
        'proxy': 'http://user:PROXY_PASS@127.0.0.1:9191',
    }
    res = tg.send('ch-1', 'TG', tg_cfg, sample_report)
    assert not res.ok
    assert 'MY_SUPER_SECRET_TOKEN' not in res.detail
    assert 'PROXY_PASS' not in res.detail

    # 302 redirect must fail (not treated as ok)
    monkeypatch.setattr(
        notifiers,
        '_HTTP_TRANSPORT',
        httpx.MockTransport(lambda req: httpx.Response(302, headers={'Location': 'https://elsewhere'})),
    )
    res_302 = wh.send('ch-2', 'WH', {'url': 'http://127.0.0.1:9999/hook'}, sample_report)
    assert not res_302.ok
    assert res_302.status_code == 302

    # Non-JSON 200 Telegram response must fail
    monkeypatch.setattr(
        notifiers,
        '_HTTP_TRANSPORT',
        httpx.MockTransport(lambda req: httpx.Response(200, text='<html>gateway error</html>')),
    )
    res_html = tg.send('ch-3', 'TG', {'bot_token': '123456:ABC', 'chat_id': '42'}, sample_report)
    assert not res_html.ok


def test_scheduler_handles_midnight_grace_window_and_dst_fallback(monkeypatch):
    # 23:59 slot on Thursday 2026-11-19 must still fire at 00:00:30 (90s <= 120s grace)
    alert_service.save_schedule({
        'enabled': True,
        'times': ['23:59'],
        'timezone': 'Asia/Shanghai',
        'weekdays_only': True,
        'update_data': False,
        'language': 'zh',
    })
    fired = []
    sched = AlertScheduler(dispatch_fn=lambda **kw: fired.append(kw))
    now_after_midnight = datetime(2026, 11, 20, 0, 0, 30, tzinfo=ZoneInfo('Asia/Shanghai'))
    claimed = sched.tick(now=now_after_midnight)
    assert claimed == ['2026-11-19 23:59']
    assert len(fired) == 1

    # DST fall-back in America/New_York: 2026-11-01 01:30 EDT (fold=0) vs 01:30 EST (fold=1)
    alert_service.save_schedule({
        'enabled': True,
        'times': ['01:30'],
        'timezone': 'America/New_York',
        'weekdays_only': False,
        'update_data': False,
        'language': 'en',
    })
    # 01:31 EDT (fold=0) is 60s after 01:30 EDT -> within 120s grace window
    now_dst = datetime(2026, 11, 1, 1, 31, fold=0, tzinfo=ZoneInfo('America/New_York'))
    claimed_dst = sched.tick(now=now_dst)
    assert claimed_dst == ['2026-11-01 01:30 (America/New_York)']


def test_cmd_alert_does_not_mark_inflight_web_runs_interrupted(monkeypatch):
    """Running ``main.py alert`` while the web server has an in-flight backtest
    must not trigger web orphan adoption on store connect."""
    import main

    run_id = store_module.create_run(kind='backtest', strategy='DoubleMA', symbols=['SA'])
    assert store_module.get_run(run_id)['status'] == 'running'

    # Simulate a fresh CLI process connecting to the same SQLite DB
    store_module.close()

    def fake_dispatch(**kw):
        # Force a fresh DB connection inside cmd_alert to exercise _get_conn()
        store_module.list_runs()
        return {'status': 'ok', 'summary': 'ok', 'results': []}

    monkeypatch.setattr(alert_service, 'run_alert_dispatch', fake_dispatch)
    try:
        args = main._parse_args(['alert', '--no-update'])
        main.cmd_alert(args)
        assert store_module.get_run(run_id)['status'] == 'running'
    finally:
        store_module.set_adopt_orphans_on_connect(True)


def test_telegram_formats_capital_sizing_and_roll_reminders(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode('utf-8')))
        return httpx.Response(200, json={'ok': True, 'result': {'message_id': 99}})

    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', httpx.MockTransport(handler))
    provider = notifiers.get_provider('telegram')
    cfg = provider.validate_config({'bot_token': '123456:ABCDEF', 'chat_id': '777'})

    report = {
        'event': 'futuresview.alert_report',
        'trigger': 'schedule',
        'generated_at': '2026-11-19T15:30:00+08:00',
        'run_date': '2026-11-19',
        'run_time_label': '2026-11-19 15:30',
        'data_update': {'skipped': False, 'updated': ['SA'], 'stale': [], 'failed': {}},
        'data_warnings': [],
        'monitors': [{
            'id': 'm-cap',
            'name': '趋势仓位监控',
            'strategy': 'double_ma',
            'params': {},
            'cash': 300_000.0,
            'ref_cash': 300_000.0,
            'equity': 312_400.0,
            'margin_used': 45_000.0,
            'available': 267_400.0,
            'asof': '2026-11-19',
            'blown_up': False,
            'error': None,
            'symbols': [
                {
                    'symbol': 'SA', 'name_zh': '纯碱', 'contract': 'SA509',
                    'holding': 'long', 'held_lots': 3, 'delta_lots': 2, 'target_lots': 5,
                    'est_margin': 18_500.0, 'operation': 'add',
                    'entry_price': 1520.0, 'last_price': 1550.0,
                    'stop': {'price': 1480.0, 'distance': None},
                    'take_profit': {'price': None, 'distance': None},
                    'roll': {
                        'status': 'due',
                        'from_contract': 'SA509',
                        'to_contract': 'SA601',
                        'roll_date': '2026-11-20',
                        'days_left': 1,
                    },
                },
            ],
        }],
    }

    res_zh = provider.send('c1', 'TG', cfg, report, language='zh')
    assert res_zh.ok is True
    zh_text = seen[-1]['text']
    assert '锁定资金：300,000' in zh_text
    assert '45,000' in zh_text
    assert '267,400' in zh_text
    assert '模拟权益' not in zh_text
    assert '312,400' not in zh_text
    assert '🔄 换月提醒' in zh_text
    assert 'SA509 → SA601' in zh_text
    assert '18,500' in zh_text
    assert '+2' in zh_text

    res_en = provider.send('c1', 'TG', cfg, report, language='en')
    assert res_en.ok is True
    en_text = seen[-1]['text']
    assert '🔄 Roll Reminders' in en_text
    assert 'SA509 → SA601' in en_text
    assert 'Locked cash: 300,000' in en_text
    assert 'Sim. equity' not in en_text


def test_monitor_cash_and_start_api_and_sqlite_schema_migration(client, tmp_path):
    # 1. Monitor CRUD persists custom cash & start, and editing them invalidates snapshot.
    r = client.post('/api/alerts/monitors', json={
        'name': '大资金监控',
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'cash': 500_000.0,
        'start': '2020-01-01',
        'notify_enabled': True,
    })
    assert r.status_code == 201, r.text
    mon = r.json()
    assert mon['cash'] == pytest.approx(500_000.0)
    assert mon['start'] == '2020-01-01'

    # Preview with matching cash & start saves snapshot onto the monitor.
    prev = client.post('/api/alerts/preview', json={
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'cash': 500_000.0,
        'start': '2020-01-01',
        'monitor_id': mon['id'],
    })
    assert prev.status_code == 200
    job_id = prev.json()['job_id']
    for _ in range(100):
        st = client.get(f'/api/jobs/{job_id}').json()
        if st['status'] in ('done', 'error'):
            break
        time.sleep(0.02)
    assert st['status'] == 'done'
    assert st['result']['ref_cash'] == pytest.approx(500_000.0)

    # Updating cash clears the stale cached snapshot.
    upd = client.put(f"/api/alerts/monitors/{mon['id']}", json={
        'name': '大资金监控',
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'cash': 250_000.0,
        'start': '2020-01-01',
        'notify_enabled': True,
    })
    assert upd.status_code == 200
    assert upd.json()['cash'] == pytest.approx(250_000.0)
    assert upd.json()['last_snapshot'] is None

    # 2. Legacy SQLite schema without cash / start / config_json migrates cleanly on connect.
    import sqlite3
    legacy_db = tmp_path / 'legacy.db'
    raw = sqlite3.connect(legacy_db)
    raw.executescript(
        """
        CREATE TABLE runs (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at REAL NOT NULL,
            strategy TEXT, symbols TEXT, start TEXT, end TEXT,
            cash REAL, slippage REAL, params_json TEXT, status TEXT NOT NULL,
            metrics_json TEXT, artifact_path TEXT, error TEXT
        );
        CREATE TABLE alert_monitors (
            id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '',
            strategy TEXT NOT NULL, symbols_json TEXT NOT NULL,
            params_json TEXT NOT NULL DEFAULT '{}', notify_enabled INTEGER NOT NULL DEFAULT 1,
            last_snapshot_json TEXT, last_checked_at REAL, last_error TEXT,
            created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        INSERT INTO alert_monitors (id, name, strategy, symbols_json, params_json, notify_enabled, created_at, updated_at)
        VALUES ('old-1', 'Old', 'double_ma', '["SA"]', '{}', 1, 1700000000.0, 1700000000.0);
        """,
    )
    raw.commit()
    raw.close()

    store_module.close()
    store_module.DB_PATH = str(legacy_db)
    migrated = store_module.get_alert_monitor('old-1')
    assert migrated is not None
    assert migrated['cash'] == pytest.approx(100_000.0)
    assert migrated['start'] is None
    assert migrated['roll_mode'] == 'calendar'

    run_id = store_module.create_run(
        kind='backtest', strategy='DoubleMA', symbols=['SA'],
        config={'roll_mode': 'oi', 'limit_lock_pct': 0.035},
    )
    run_row = store_module.get_run(run_id)
    assert run_row['config'] == {'roll_mode': 'oi', 'limit_lock_pct': 0.035}


def test_monitor_roll_mode_crud_preview_dispatch_and_notifier(client, monkeypatch):
    from web import marketcache

    seen_roll_modes = []
    real_get = marketcache.cache.get

    def spy_get(symbols, start, end, update=False, roll_mode='calendar'):
        seen_roll_modes.append(roll_mode)
        return real_get(symbols, start, end, update=update, roll_mode=roll_mode)

    monkeypatch.setattr(marketcache.cache, 'get', spy_get)

    # Reject invalid roll_mode with 422.
    bad = client.post('/api/alerts/monitors', json={
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'roll_mode': 'invalid_mode',
    })
    assert bad.status_code == 422

    # Create monitor with OI causal roll mode.
    r = client.post('/api/alerts/monitors', json={
        'name': 'OI监控',
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'roll_mode': 'oi',
        'notify_enabled': True,
    })
    assert r.status_code == 201, r.text
    mon = r.json()
    assert mon['roll_mode'] == 'oi'

    # Preview with matching roll_mode='oi' loads OI market data and persists snapshot.
    prev = client.post('/api/alerts/preview', json={
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'roll_mode': 'oi',
        'monitor_id': mon['id'],
    })
    assert prev.status_code == 200, prev.text
    job_id = prev.json()['job_id']
    for _ in range(100):
        st = client.get(f'/api/jobs/{job_id}').json()
        if st['status'] in ('done', 'error'):
            break
        time.sleep(0.02)
    assert st['status'] == 'done'
    assert st['result']['roll_mode'] == 'oi'
    assert seen_roll_modes[-1] == 'oi'
    saved = store_module.get_alert_monitor(mon['id'])
    assert saved is not None and saved['last_snapshot'] is not None

    # Dispatch passes roll_mode='oi' and surfaces OI roll mode in formatted report text.
    sent_payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content.decode('utf-8')))
        return httpx.Response(200, json={'ok': True, 'result': {'message_id': 1}})

    monkeypatch.setattr(notifiers, '_HTTP_TRANSPORT', httpx.MockTransport(handler))
    store_module.create_notify_channel(
        kind='telegram',
        name='TG',
        config={'bot_token': '123456:ABCDEF', 'chat_id': '777'},
        enabled=True,
    )
    outcome = alert_service.run_alert_dispatch(
        trigger='manual', update_data=False, monitor_ids=[mon['id']],
    )
    assert outcome['status'] == 'ok'
    assert seen_roll_modes[-1] == 'oi'
    assert 'OI 因果换月' in sent_payloads[-1]['text']
    assert '锁定资金：100,000' in sent_payloads[-1]['text']
    assert '模拟权益' not in sent_payloads[-1]['text']

    # Switching roll_mode to 'calendar' invalidates the cached snapshot.
    upd = client.put(f"/api/alerts/monitors/{mon['id']}", json={
        'name': 'OI监控',
        'strategy': 'double_ma',
        'symbols': ['SA'],
        'params': {'fast_period': 5, 'slow_period': 20},
        'roll_mode': 'calendar',
        'notify_enabled': True,
    })
    assert upd.status_code == 200
    assert upd.json()['roll_mode'] == 'calendar'
    assert upd.json()['last_snapshot'] is None


def test_notifier_blocks_alibaba_metadata_runtime_port_and_malicious_proxy(monkeypatch):
    import web.config as web_config

    monkeypatch.setenv('FT_WEB_PORT', '8888')
    monkeypatch.setattr(web_config, '_OBSERVED_PANEL_PORTS', {9123})
    wh = notifiers.get_provider('webhook')

    for bad_url in (
        'http://100.100.100.200/latest/meta-data/',
        'http://metadata.tencentyun.com/latest/meta-data/',
        'http://127.0.0.1:9123/api/products',
        'http://localhost:9123/api/alerts/dispatch',
    ):
        with pytest.raises(ValueError):
            wh.validate_config({'url': bad_url})

    for bad_proxy in (
        'http://169.254.169.254:80',
        'http://100.100.100.200:80',
        'http://127.0.0.1:8888',
        'http://localhost:9123',
    ):
        with pytest.raises(ValueError):
            wh.validate_config({'url': 'https://hooks.example.com/a', 'proxy': bad_proxy})

    # Legitimate local proxy on non-panel port remains allowed.
    ok = wh.validate_config({'url': 'https://hooks.example.com/a', 'proxy': 'http://127.0.0.1:9191'})
    assert ok['proxy'] == 'http://127.0.0.1:9191'

    # DNS-rebinding defense: pinned transport backend validates resolved IP right before connect_tcp
    transport = notifiers._build_pinned_transport(field_name='url')
    assert transport is not None
    try:
        backend = transport._pool._network_backend
        monkeypatch.setattr(
            notifiers.socket,
            'getaddrinfo',
            lambda host, port, type=0: [(2, 1, 6, '', ('169.254.169.254', port))],
        )
        with pytest.raises(ValueError, match='cloud metadata'):
            backend.connect_tcp('rebind.example.com', 443)
        monkeypatch.setattr(
            notifiers.socket,
            'getaddrinfo',
            lambda host, port, type=0: [(2, 1, 6, '', ('127.0.0.1', 9123))],
        )
        with pytest.raises(ValueError, match='panel port'):
            backend.connect_tcp('rebind.example.com', 9123)
    finally:
        transport.close()


