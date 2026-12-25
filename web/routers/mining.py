"""Factor mining endpoints: metadata, background mining jobs, expression sandbox,
lazy candidate series caching for temporary chart overlays, and safe Factor plugin export.
"""

from __future__ import annotations

from collections import OrderedDict
import logging
import os
import tempfile
import threading
from typing import Any, Optional, Tuple

import numpy as np
from fastapi import APIRouter, HTTPException

from core.factor_eval import _safe_series
from core.factor_expr import (
    ExprError,
    evaluate_expr,
    generate_factor_code,
    mining_metadata,
    parse_expr,
    validate_export_key,
)
from core.factor_mine import MineConfig, evaluate_single_expression, run_factor_mining
from core.factor_ops import preprocess_factor
from core.registry import REGISTRY_LOCK, reload_package
from datafeed.products import require_products
from factors import Factor, discover_factors
from factors.base import FactorContext

from web import config as web_config
from web import store
from web.jobs import manager as job_manager
from web.marketcache import cache as market_cache
from web.schemas import ExprEvalRequest, FactorMineRequest, MiningExportRequest
from web.serialize import annotate_inf_metrics, jsonable

router = APIRouter(prefix='/api/mining', tags=['mining'])
logger = logging.getLogger('futuresview.web')

# Bounded in-memory LRU cache for lazily computed candidate series matrices so
# switching symbols on the main chart during temporary overlay preview is instant.
_SERIES_CACHE_MAX = 16
_series_cache: "OrderedDict[Tuple[str, str], dict[str, Any]]" = OrderedDict()
_series_cache_lock = threading.Lock()


def evict_mine_run_cache(run_id: str) -> None:
    """Drop cached candidate series belonging to a deleted run."""
    with _series_cache_lock:
        for key in [k for k in _series_cache if k[0] == run_id]:
            _series_cache.pop(key, None)


def get_mined_candidate_series(
    run_row: dict[str, Any],
    artifact: dict[str, Any],
    candidate_id: str,
    symbol: str,
) -> dict[str, Any]:
    """Lazily evaluate and cache a mined candidate's full-universe matrix for chart preview."""
    report = artifact.get('mine_report') or {}
    candidates = report.get('candidates') or []
    cand = next((c for c in candidates if c.get('id') == candidate_id), None)
    if cand is None:
        raise HTTPException(
            status_code=404,
            detail=f'Unknown candidate {candidate_id!r} in mining run {run_row["id"]!r}',
        )

    sym = symbol.upper()
    symbols = list(run_row.get('symbols') or [])
    if sym not in symbols:
        raise HTTPException(
            status_code=404,
            detail=f'Symbol {sym!r} was not part of mining run {run_row["id"]!r}',
        )

    cache_key = (str(run_row['id']), str(candidate_id))
    with _series_cache_lock:
        entry = _series_cache.get(cache_key)
        if entry is not None:
            _series_cache.move_to_end(cache_key)

    if entry is None:
        cfg = run_row.get('config') or {}
        roll_mode = cfg.get('roll_mode', 'calendar')
        start = run_row.get('start')
        end = run_row.get('end')
        if roll_mode == 'calendar':
            market = market_cache.get(symbols, start, end)
        else:
            market = market_cache.get(symbols, start, end, roll_mode=roll_mode)

        mode = report.get('mode', cfg.get('mode', 'cs'))
        preprocess = report.get('preprocess', cfg.get('preprocess', 'auto'))
        ts_threshold = float(report.get('ts_threshold', cfg.get('ts_threshold', 0.0)) or 0.0)
        direction = int(cand.get('direction', 1))
        expr = str(cand['expr'])

        ctx = FactorContext(market)
        raw_mat = evaluate_expr(expr, ctx, mode=mode, direction=direction)
        sig_mat = preprocess_factor(raw_mat, mode=mode, method=preprocess)
        if mode == 'ts' and ts_threshold > 0.0:
            sig_mat = np.where(np.isfinite(sig_mat), np.where(np.abs(sig_mat) > ts_threshold, sig_mat, 0.0), np.nan)

        dates_str = [str(d) for d in market.dates]
        entry = {
            'dates': dates_str,
            'symbols': list(market.symbols),
            'raw': raw_mat,
            'signal': sig_mat,
            'expr': expr,
            'direction': direction,
            'splits': report.get('splits'),
        }
        with _series_cache_lock:
            _series_cache[cache_key] = entry
            _series_cache.move_to_end(cache_key)
            while len(_series_cache) > _SERIES_CACHE_MAX:
                _series_cache.popitem(last=False)

    si = entry['symbols'].index(sym)
    return {
        'symbol': sym,
        'candidate_id': candidate_id,
        'expr': entry['expr'],
        'direction': entry['direction'],
        'dates': entry['dates'],
        'raw': _safe_series(entry['raw'][si]),
        'signal': _safe_series(entry['signal'][si]),
        'splits': entry['splits'],
    }


@router.get('/meta')
def get_mining_meta():
    return jsonable(mining_metadata())


@router.post('/run')
def start_mining_job(body: FactorMineRequest):
    """Validate and submit a background CTA factor mining job."""
    try:
        symbols = require_products(body.symbols)
        if body.mode == 'cs' and len(symbols) < 2:
            raise ValueError('Cross-sectional (cs) mining requires at least 2 symbols')
        # Pre-validate custom seeds so malformed syntax fails immediately with 422
        for raw_seed in body.custom_seeds:
            if raw_seed.strip():
                parse_expr(raw_seed.strip(), mode=body.mode)
    except (KeyError, ValueError, ExprError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    display_name = f'{body.method.upper()} ({body.mode.upper()})'
    run_config = {
        'roll_mode': body.roll_mode,
        'mode': body.mode,
        'method': body.method,
        'split_mode': body.split_mode,
        'train_ratio': body.train_ratio,
        'val_ratio': body.val_ratio,
        'val_start': body.val_start,
        'oos_start': body.oos_start,
        'feature_groups': list(body.feature_groups),
        'op_groups': list(body.op_groups),
        'windows': list(body.windows),
        'horizon': body.horizon,
        'rebalance_days': body.rebalance_days,
        'preprocess': body.preprocess,
        'cost_bps': body.cost_bps,
        'vol_window': body.vol_window,
        'ts_threshold': body.ts_threshold if body.mode == 'ts' else 0.0,
        'objective': body.objective,
        'max_corr': body.max_corr,
        'exclude_library_redundant': body.exclude_library_redundant,
        'use_pool_orthogonal': body.use_pool_orthogonal,
        'max_depth': body.max_depth,
        'max_nodes': body.max_nodes,
        'max_turnover': body.max_turnover,
        'parsimony': body.parsimony,
        'population_size': body.population_size,
        'generations': body.generations,
        'seed': body.seed,
        'top_k': body.top_k,
        'custom_seeds': [s.strip() for s in body.custom_seeds if s.strip()],
    }

    run_id = store.create_run(
        kind='mine',
        strategy=display_name,
        symbols=symbols,
        start=body.start,
        end=body.end,
        cash=None,
        slippage=None,
        params={'method': body.method, 'mode': body.mode},
        config=run_config,
    )

    cfg = MineConfig(
        mode=body.mode,
        method=body.method,
        split_mode=body.split_mode,
        train_ratio=body.train_ratio,
        val_ratio=body.val_ratio,
        val_start=body.val_start,
        oos_start=body.oos_start,
        feature_groups=tuple(body.feature_groups),
        op_groups=tuple(body.op_groups),
        windows=tuple(body.windows),
        horizon=body.horizon,
        rebalance_days=body.rebalance_days,
        preprocess=body.preprocess,
        cost_bps=body.cost_bps,
        vol_window=body.vol_window,
        ts_threshold=body.ts_threshold if body.mode == 'ts' else 0.0,
        objective=body.objective,
        max_corr=body.max_corr,
        exclude_library_redundant=body.exclude_library_redundant,
        use_pool_orthogonal=body.use_pool_orthogonal,
        max_depth=body.max_depth,
        max_nodes=body.max_nodes,
        max_turnover=body.max_turnover,
        parsimony=body.parsimony,
        population_size=body.population_size,
        generations=body.generations,
        seed=body.seed,
        top_k=body.top_k,
        custom_seeds=tuple(run_config['custom_seeds']),
    )

    def run(job):
        if job.cancel_requested:
            store.finish_run(run_id, status='cancelled')
            return {'run_id': run_id, 'cancelled': True}

        job.progress = 0.03
        job.message = 'Loading market data'
        job_manager.notify(job.id)
        if body.roll_mode == 'calendar':
            market = market_cache.get(symbols, body.start, body.end)
        else:
            market = market_cache.get(symbols, body.start, body.end, roll_mode=body.roll_mode)

        if job.cancel_requested:
            store.finish_run(run_id, status='cancelled')
            return {'run_id': run_id, 'cancelled': True}

        def on_progress(pct: float, msg: str, _snap: Optional[dict[str, Any]]) -> None:
            job.progress = round(0.05 + 0.90 * pct, 4)
            job.message = msg
            job_manager.notify(job.id)

        outcome = run_factor_mining(
            market,
            cfg,
            progress_cb=on_progress,
            cancel_check=lambda: job.cancel_requested,
        )
        summary = outcome['summary']
        artifact = {'mine_report': outcome['report']}
        final_status = 'cancelled' if job.cancel_requested else 'done'
        store.finish_run(run_id, status=final_status, metrics=summary, artifact=artifact)
        job.progress = 1.0
        return {
            'run_id': run_id,
            'early_stopped': bool(summary.get('early_stopped')),
            'candidates_count': int(summary.get('candidates_count') or 0),
            'metrics': annotate_inf_metrics(summary),
        }

    def run_wrapped(job):
        try:
            return run(job)
        except Exception as exc:
            store.finish_run(run_id, status='error', error=str(exc))
            raise

    try:
        job = job_manager.submit('mine', run_wrapped)
    except Exception as exc:
        store.finish_run(run_id, status='error', error=str(exc))
        raise
    return {'job_id': job.id, 'run_id': run_id}


@router.post('/eval-expr')
def eval_expression_sandbox(body: ExprEvalRequest):
    """Synchronously validate and evaluate a single formula on Train/Val/OOS + optional preview series."""
    try:
        symbols = require_products(body.symbols)
        if body.mode == 'cs' and len(symbols) < 2:
            raise ValueError('Cross-sectional (cs) evaluation requires at least 2 symbols')
        parse_expr(body.expr, mode=body.mode)
    except ExprError as e:
        raise HTTPException(status_code=422, detail=e.to_dict()) from e
    except (KeyError, ValueError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    try:
        if body.roll_mode == 'calendar':
            market = market_cache.get(symbols, body.start, body.end)
        else:
            market = market_cache.get(symbols, body.start, body.end, roll_mode=body.roll_mode)
        result = evaluate_single_expression(
            market,
            body.expr,
            mode=body.mode,
            split_mode=body.split_mode,
            train_ratio=body.train_ratio,
            val_ratio=body.val_ratio,
            val_start=body.val_start,
            oos_start=body.oos_start,
            horizon=body.horizon,
            rebalance_days=body.rebalance_days,
            preprocess=body.preprocess,
            cost_bps=body.cost_bps,
            vol_window=body.vol_window,
            ts_threshold=body.ts_threshold if body.mode == 'ts' else 0.0,
            direction_override=body.direction,
            preview_symbol=body.preview_symbol,
        )
    except ExprError as e:
        raise HTTPException(status_code=422, detail=e.to_dict()) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return jsonable(result)


def _export_target_path(clean_key: str) -> str:
    factors_dir = os.path.realpath(web_config.FACTORS_DIR)
    target = os.path.realpath(os.path.join(factors_dir, f'{clean_key}.py'))
    if not web_config.is_within(target, factors_dir):
        raise ValueError(f'Invalid factor destination path for key {clean_key!r}')
    return target


@router.post('/export/preview')
def preview_factor_export(body: MiningExportRequest):
    """Dry-run code generation and collision check without writing to disk."""
    try:
        clean_key = validate_export_key(body.key)
        gen = generate_factor_code(
            key=clean_key,
            expr=body.expr,
            label=body.label,
            category=body.category,
            mode=body.mode,
            direction=body.direction,
            parameterize_windows=body.parameterize_windows,
            description=body.description,
        )
        target = _export_target_path(clean_key)
    except (ExprError, ValueError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    return jsonable({
        **gen,
        'exists': os.path.exists(target),
    })


@router.post('/export')
def export_mined_factor(body: MiningExportRequest):
    """Atomically write a mined factor to ``factors/<key>.py`` and hot-reload ``factors/``."""
    try:
        clean_key = validate_export_key(body.key)
        gen = generate_factor_code(
            key=clean_key,
            expr=body.expr,
            label=body.label,
            category=body.category,
            mode=body.mode,
            direction=body.direction,
            parameterize_windows=body.parameterize_windows,
            description=body.description,
        )
        target = _export_target_path(clean_key)
    except (ExprError, ValueError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    mod_fullname = f'factors.{clean_key}'
    failed: dict[str, str] = {}

    def record(mod_name: str, exc: Exception) -> None:
        failed[mod_name] = f'{type(exc).__name__}: {exc}'

    with job_manager.hold_starts():
        if job_manager.any_active():
            raise HTTPException(
                status_code=409,
                detail='A background job is running; wait for it to finish before exporting and reloading factors.',
            )
        if os.path.exists(target) and not body.overwrite_custom:
            raise HTTPException(
                status_code=409,
                detail=f'Custom factor module factors/{clean_key}.py already exists; enable overwrite to replace it.',
            )
        factors_dir = os.path.dirname(target)
        os.makedirs(factors_dir, exist_ok=True)
        with REGISTRY_LOCK:
            prior_bytes: bytes | None = None
            if os.path.exists(target):
                with open(target, 'rb') as existing_f:
                    prior_bytes = existing_f.read()
            fd, tmp_path = tempfile.mkstemp(dir=factors_dir, prefix=f'.{clean_key}.', suffix='.py.tmp')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    f.write(gen['code'])
                os.replace(tmp_path, target)
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                raise

            reload_package('factors', Factor, on_error=record)
            if mod_fullname in failed:
                err_msg = failed[mod_fullname]
                if prior_bytes is not None:
                    fd_rb, rb_tmp = tempfile.mkstemp(dir=factors_dir, prefix=f'.{clean_key}.rb.', suffix='.py.tmp')
                    try:
                        with os.fdopen(fd_rb, 'wb') as f:
                            f.write(prior_bytes)
                        os.replace(rb_tmp, target)
                    except Exception:
                        if os.path.exists(rb_tmp):
                            try:
                                os.remove(rb_tmp)
                            except OSError:
                                pass
                else:
                    try:
                        os.remove(target)
                    except OSError:
                        pass
                reload_package('factors', Factor, on_error=lambda _m, _e: None)
                raise HTTPException(
                    status_code=422,
                    detail=f'Exported factor module failed to load and was rolled back: {err_msg}',
                )

            discovery_errors: dict[str, str] = {}
            found = discover_factors(errors=discovery_errors)
    for mod_name, msg in discovery_errors.items():
        failed.setdefault(mod_name, msg)

    return jsonable({
        'exported': True,
        'key': clean_key,
        'class_name': gen['class_name'],
        'filename': gen['filename'],
        'params': gen['params'],
        'factors': sorted(found),
        'failed': failed,
    })
