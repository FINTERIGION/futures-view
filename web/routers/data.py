"""Data download manager: coverage table + a job that runs
``datafeed.data_update.DataUpdate`` per symbol.
"""

from __future__ import annotations

import logging
import threading

from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from datafeed.data_update import DataUpdate
from datafeed.products import list_products, normalize_symbol, require_products
from datafeed.validation import validate_dataset

from web.barscache import cache as bars_cache
from web.data_status import coverage_for
from web.data_sync import acquire_symbol
from web.jobs import manager as job_manager
from web.marketcache import cache as market_cache
from web.schemas import DataUpdateRequest
from web.serialize import jsonable

router = APIRouter(prefix='/api/data', tags=['data'])
logger = logging.getLogger('futuresview.web')

# Symbols with a download in flight. Two updates of the same product write the
# same `{sym}.csv` / `{sym}_weighted.csv` / `{sym}.meta.json`: each file lands
# atomically on its own, but the pair is fetched and rebuilt independently, so
# the loser overwrites the winner with a frame built from a different fetch.
# The pool runs two jobs at once, so clicking Update twice is enough to hit it.
_inflight: set = set()
_inflight_lock = threading.Condition()


@router.get('/coverage')
def coverage():
    return jsonable([coverage_for(code) for code in list_products()])


@router.get('/validate')
def validate_data(symbols: Optional[str] = Query(default=None)):
    target = None
    if symbols:
        raw = [s.strip() for s in symbols.split(',') if s.strip()]
        if raw:
            try:
                target = require_products(raw)
            except (KeyError, ValueError) as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
    return jsonable(validate_dataset(target))


@router.post('/update')
def start_update(body: DataUpdateRequest):
    if body.symbols is None:
        symbols = list_products()
    else:
        # An explicit empty list reaches `require_products` and comes back a
        # 422, which is the point: it is a caller who selected nothing, not a
        # caller asking for the whole catalogue.
        try:
            symbols = require_products(body.symbols)
        except (KeyError, ValueError) as e:
            raise HTTPException(status_code=422, detail=str(e)) from e

    # Claim the symbols before submitting, so the check and the claim cannot
    # be interleaved by a second request arriving between them.
    with _inflight_lock:
        clash = sorted(set(symbols) & _inflight)
        if clash:
            raise HTTPException(
                status_code=409,
                detail=f'Already downloading {", ".join(clash)}; wait for that job '
                       f'to finish or cancel it before starting another for the '
                       f'same product.',
            )
        _inflight.update(symbols)

    def run(job):
        n = len(symbols)
        stale = []
        try:
            cancel_event = getattr(job, '_cancel_event', None)
            for i, sym in enumerate(symbols):
                if job.cancel_requested:
                    job.message = f'Cancelled before {sym}'
                    break
                job.message = f'Updating {sym} ({i + 1}/{n})'
                job.progress = i / n
                try:
                    with acquire_symbol(sym, cancel_event=cancel_event):
                        try:
                            update = DataUpdate(normalize_symbol(sym))
                            update.update(force=body.force, rebuild_only=body.rebuild_only)
                            if update.stale_keys:
                                stale.append(sym)
                        finally:
                            # Invalidate per symbol right after its files land (or on
                            # partial-write error) so concurrent requests do not see
                            # stale caches during long multi-symbol batches.
                            market_cache.invalidate()
                            bars_cache.invalidate()
                except Exception as exc:
                    logger.error('Data update failed for %s: %s', sym, exc)
                    raise
        finally:
            with _inflight_lock:
                _inflight.difference_update(symbols)
                _inflight_lock.notify_all()
        job.progress = 1.0
        return {'symbols': symbols, 'stale': stale}

    try:
        job = job_manager.submit('data_update', run)
    except Exception:
        with _inflight_lock:
            _inflight.difference_update(symbols)
            _inflight_lock.notify_all()
        raise
    return {'job_id': job.id}
