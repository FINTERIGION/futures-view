"""Run history: list/get/delete over ``web.store``'s SQLite index.

Equity curves and trade logs live in the per-run JSON artifact
(``results/web/{id}.json``), not in a response model here -- see
``web/store.py`` for why they are split out of the index.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from web import store
from web.routers.mining import evict_mine_run_cache, get_mined_candidate_series
from web.schemas import BatchDeleteRunsRequest
from web.serialize import annotate_inf_metrics, jsonable

router = APIRouter(prefix='/api/runs', tags=['runs'])


def _run_summary(row: dict) -> dict:
    out = dict(row)
    if out.get('metrics'):
        out['metrics'] = annotate_inf_metrics(out['metrics'])
    return jsonable(out)


@router.get('')
def list_runs(kind: str = None, limit: int = Query(100, ge=1, le=1000)):
    """``ge=1`` is load-bearing, not decoration: SQLite reads a negative
    ``LIMIT`` as no limit at all, so ``?limit=-1`` walked straight past the cap
    this endpoint appeared to have and returned every row in the table, metrics
    and params included. ``le`` bounds the honest end of the same request.
    """
    return [_run_summary(r) for r in store.list_runs(kind=kind, limit=limit)]


@router.post('/batch-delete')
def batch_delete_runs(body: BatchDeleteRunsRequest):
    result = store.delete_runs(body.ids)
    for rid in result['deleted']:
        evict_mine_run_cache(rid)
    if not result['deleted'] and result['skipped_running']:
        raise HTTPException(
            status_code=409,
            detail='Selected run(s) are still running; wait for them to finish before deleting.',
        )
    return result


@router.get('/{run_id}')
def get_run(run_id: str):
    row = store.get_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f'Unknown run {run_id!r}')
    artifact = store.get_artifact(run_id) or {}
    out = _run_summary(row)
    out['equity_records'] = jsonable(artifact.get('equity_records', []))
    out['trade_logs'] = jsonable(artifact.get('trade_logs', []))
    out['deferred'] = jsonable(artifact.get('deferred', {}))
    out['symbols_with_price'] = sorted((artifact.get('price') or {}).keys())
    if row.get('kind') == 'factor':
        out['factor_report'] = jsonable(artifact.get('factor_report'))
        out['symbols_with_factor'] = sorted((artifact.get('series_by_symbol') or {}).keys())
    if row.get('kind') == 'mine':
        out['mine_report'] = jsonable(artifact.get('mine_report'))
    return out


@router.get('/{run_id}/mine/{candidate_id}/series/{symbol}')
def get_run_mine_candidate_series(run_id: str, candidate_id: str, symbol: str):
    row = store.get_run(run_id)
    if row is None or row.get('kind') != 'mine':
        raise HTTPException(status_code=404, detail=f'Unknown mining run {run_id!r}')
    artifact = store.get_artifact(run_id) or {}
    return jsonable(get_mined_candidate_series(row, artifact, candidate_id, symbol))


@router.get('/{run_id}/factor/{symbol}')
def get_run_factor_series(run_id: str, symbol: str):
    row = store.get_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f'Unknown run {run_id!r}')
    artifact = store.get_artifact(run_id) or {}
    sym = symbol.upper()
    series = (artifact.get('series_by_symbol') or {}).get(sym)
    if series is None:
        raise HTTPException(status_code=404, detail=f'No factor series for {symbol!r} in run {run_id!r}')
    return jsonable({'symbol': sym, **series})


@router.get('/{run_id}/price/{symbol}')
def get_run_price(run_id: str, symbol: str):
    row = store.get_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f'Unknown run {run_id!r}')
    artifact = store.get_artifact(run_id) or {}
    price = (artifact.get('price') or {}).get(symbol.upper())
    if price is None:
        raise HTTPException(status_code=404, detail=f'No price data for {symbol!r} in run {run_id!r}')
    signals = (artifact.get('signal_log_by_symbol') or {}).get(symbol.upper(), [])
    return jsonable({'symbol': symbol.upper(), **price, 'signals': signals})


@router.delete('/{run_id}')
def delete_run(run_id: str):
    try:
        ok = store.delete_run(run_id)
    except store.RunInFlight as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if not ok:
        raise HTTPException(status_code=404, detail=f'Unknown run {run_id!r}')
    evict_mine_run_cache(run_id)
    return {'deleted': run_id}
