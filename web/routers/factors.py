"""Factor catalog, hot-reload, and background factor evaluation endpoints."""

from __future__ import annotations

import inspect
import logging

from fastapi import APIRouter, HTTPException

from core.factor_eval import run_factor_evaluation
from core.params import check_constraints, resolve_space, spec_to_json, validated_overrides
from core.registry import REGISTRY_LOCK, reload_package
from datafeed.products import PRODUCTS, normalize_symbol, require_products
from factors import Factor, discover_factors, load_registered_factor
from factors.base import describe_errors

from web import store
from web.config import display_path
from web.jobs import manager as job_manager
from web.marketcache import cache as market_cache
from web.schemas import FactorEvaluateRequest
from web.serialize import annotate_inf_metrics, jsonable

router = APIRouter(prefix='/api/factors', tags=['factors'])
logger = logging.getLogger('futuresview.web')


def _describe(key: str, cls: type) -> dict:
    """One factor catalog entry; never raises on a malformed private class."""
    try:
        space = {k: spec_to_json(v) for k, v in resolve_space(cls).items()}
        space_error = None
    except ValueError as e:
        space, space_error = {}, str(e)
    except Exception as e:  # noqa: BLE001
        space, space_error = {}, f'{cls.__name__}.space: {type(e).__name__}: {e}'

    errors: list[str] = []
    try:
        errors = describe_errors(cls)
    except Exception as e:  # noqa: BLE001
        errors = [f'{cls.__name__}: {type(e).__name__}: {e}']
    if space_error:
        errors.append(space_error)

    def _safe(label: str, fn, fallback):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            errors.append(f'{cls.__name__}.{label}: {type(e).__name__}: {e}')
            return fallback

    def _recommended_symbols() -> list[str]:
        raw = getattr(cls, 'recommended_symbols', None)
        if not raw or isinstance(raw, (str, bytes)):
            return []
        seen: set[str] = set()
        out: list[str] = []
        for item in raw:
            code = normalize_symbol(item)
            if code in PRODUCTS and code not in seen:
                seen.add(code)
                out.append(code)
        return out

    return {
        'key': key,
        'label': _safe('label', lambda: str(getattr(cls, 'label', '') or '') or key.replace('_', ' ').upper(), key),
        'category': _safe('category', lambda: str(getattr(cls, 'category', 'custom')), 'custom'),
        'mode': _safe('mode', lambda: str(getattr(cls, 'mode', 'both')), 'both'),
        'direction': _safe('direction', lambda: int(getattr(cls, 'direction', 1)), 1),
        'class_name': cls.__name__,
        'module': cls.__module__,
        'file': _safe('file', lambda: display_path(inspect.getfile(cls)), ''),
        'docstring': inspect.getdoc(cls) or '',
        'params': _safe('params', lambda: dict(getattr(cls, 'params', {}) or {}), {}),
        'space': space,
        'space_error': space_error,
        'recommended_symbols': _safe('recommended_symbols', _recommended_symbols, []),
        'errors': errors,
    }


def _broken_entry(module_name: str, message: str, taken: set) -> dict:
    short = module_name.rsplit('.', 1)[-1]
    return {
        'key': module_name if short in taken else short,
        'label': short.replace('_', ' ').upper(),
        'category': 'custom',
        'mode': 'both',
        'direction': 1,
        'class_name': '',
        'module': module_name,
        'file': '',
        'docstring': '',
        'params': {},
        'space': {},
        'space_error': None,
        'recommended_symbols': [],
        'errors': [message],
    }


@router.get('')
def list_factors():
    import_errors: dict = {}
    found = discover_factors(errors=import_errors)
    entries = [_describe(key, cls) for key, cls in sorted(found.items())]
    entries.extend(
        _broken_entry(mod, msg, set(found)) for mod, msg in sorted(import_errors.items())
    )
    return jsonable(entries)


@router.get('/{key}')
def get_factor(key: str):
    try:
        cls = load_registered_factor(key)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return jsonable(_describe(key, cls))


@router.post('/reload')
def reload_factors():
    """Re-import every module under ``factors/`` while no background job is active."""
    failed: dict = {}

    def record(mod_name: str, exc: Exception) -> None:
        failed[mod_name] = f'{type(exc).__name__}: {exc}'

    with job_manager.hold_starts():
        if job_manager.any_active():
            raise HTTPException(
                status_code=409,
                detail='A job is running; reloading factor modules mid-run could '
                       'swap the class object out from under it.',
            )
        with REGISTRY_LOCK:
            reload_package('factors', Factor, on_error=record)
            discovery_errors: dict = {}
            found = discover_factors(errors=discovery_errors)
    for mod_name, message in discovery_errors.items():
        failed.setdefault(mod_name, message)
    return jsonable({'reloaded': True, 'factors': sorted(found), 'failed': failed})


@router.post('/evaluate')
def start_factor_evaluation(body: FactorEvaluateRequest):
    """Validate and submit a background vectorized factor evaluation job."""
    try:
        symbols = require_products(body.symbols)
        if body.mode == 'cs' and len(symbols) < 2:
            raise ValueError('Cross-sectional (cs) evaluation requires at least 2 symbols')
        validated_items: list[dict] = []
        for item in body.factors:
            cls = load_registered_factor(item.key)
            decl_errs = describe_errors(cls)
            if decl_errs:
                raise ValueError('; '.join(decl_errs))
            fac_mode = getattr(cls, 'mode', 'both')
            if fac_mode not in ('both', body.mode):
                raise ValueError(
                    f"Factor {item.key!r} declares mode={fac_mode!r} and cannot be run in {body.mode!r} mode"
                )
            clean_params = validated_overrides(cls, item.params) if item.params else {}
            if not clean_params:
                merged = dict(getattr(cls, 'params', {}) or {})
                if not check_constraints(cls, merged):
                    raise ValueError(f'{cls.__name__}: default params violate declared constraints')
            validated_items.append({
                'key': item.key,
                'weight': float(item.weight),
                'params': clean_params,
            })
    except (KeyError, ValueError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    if len(validated_items) == 1:
        display_name = validated_items[0]['key']
    else:
        display_name = '+'.join(it['key'] for it in validated_items[:3])
        if len(validated_items) > 3:
            display_name += f'+{len(validated_items) - 3}'

    run_config = {
        'roll_mode': body.roll_mode,
        'mode': body.mode,
        'preprocess': body.preprocess,
        'combine_method': body.combine_method,
        'horizons': body.horizons,
        'rebalance_days': body.rebalance_days,
        'n_quantiles': body.n_quantiles,
        'weighting': body.weighting,
        'vol_window': body.vol_window,
        'cost_bps': body.cost_bps,
        'buffer': body.buffer,
        'ts_threshold': body.ts_threshold if body.mode == 'ts' else 0.0,
        'check_library_corr': body.check_library_corr,
    }
    run_id = store.create_run(
        kind='factor',
        strategy=display_name,
        symbols=symbols,
        start=body.start,
        end=body.end,
        cash=None,
        slippage=None,
        params={'factors': validated_items},
        config=run_config,
    )

    def run(job):
        if job.cancel_requested:
            store.finish_run(run_id, status='cancelled')
            return {'run_id': run_id, 'cancelled': True}
        job.message = 'Loading market data'
        if body.roll_mode == 'calendar':
            market = market_cache.get(symbols, body.start, body.end)
        else:
            market = market_cache.get(symbols, body.start, body.end, roll_mode=body.roll_mode)
        if job.cancel_requested:
            store.finish_run(run_id, status='cancelled')
            return {'run_id': run_id, 'cancelled': True}
        job.progress = 0.35
        job.message = f'Evaluating {display_name} ({body.mode.upper()})'
        outcome = run_factor_evaluation(
            market,
            validated_items,
            mode=body.mode,
            preprocess=body.preprocess,
            combine_method=body.combine_method,
            horizons=body.horizons,
            rebalance_days=body.rebalance_days,
            n_quantiles=body.n_quantiles,
            weighting=body.weighting,
            vol_window=body.vol_window,
            cost_bps=body.cost_bps,
            buffer=body.buffer,
            ts_threshold=body.ts_threshold,
            check_library_corr=body.check_library_corr,
            cancel_check=lambda: job.cancel_requested,
        )
        if job.cancel_requested or outcome.get('cancelled'):
            store.finish_run(run_id, status='cancelled')
            return {'run_id': run_id, 'cancelled': True}
        job.progress = 0.9
        summary = outcome['summary']
        artifact = {
            'factor_report': outcome['report'],
            'series_by_symbol': outcome['series_by_symbol'],
        }
        store.finish_run(run_id, status='done', metrics=summary, artifact=artifact)
        job.progress = 1.0
        return {'run_id': run_id, 'metrics': annotate_inf_metrics(summary)}

    def run_wrapped(job):
        try:
            return run(job)
        except Exception as exc:
            store.finish_run(run_id, status='error', error=str(exc))
            raise

    try:
        job = job_manager.submit('factor', run_wrapped)
    except Exception as exc:
        store.finish_run(run_id, status='error', error=str(exc))
        raise
    return {'job_id': job.id, 'run_id': run_id}
