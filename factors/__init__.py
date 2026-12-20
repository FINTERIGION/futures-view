"""Factors package: base class, registry discovery, spec parser, and built-in CTA factors.

Drop private research factor modules into this folder (gitignored). They are
picked up automatically by :func:`discover_factors` -- no manual registration.
"""

from __future__ import annotations

import importlib
import inspect
import json
import logging
import math
from typing import Any

from core.params import validated_overrides
from core.registry import discover_subclasses, snake_name

from .base import Factor, FactorContext
from .basis_momentum import BasisMomentumFactor
from .ewmac import Ewmac
from .my_factor import MyFactor
from .oi_inflow import OiInflowFactor
from .return_skewness import ReturnSkewnessFactor
from .term_structure_carry import TermStructureCarryFactor
from .vol_adj_momentum import VolAdjMomentumFactor
from .vol_compression import VolCompressionFactor

__all__ = [
    'Factor',
    'FactorContext',
    'VolAdjMomentumFactor',
    'TermStructureCarryFactor',
    'BasisMomentumFactor',
    'OiInflowFactor',
    'VolCompressionFactor',
    'ReturnSkewnessFactor',
    'Ewmac',
    'MyFactor',
    'discover_factors',
    'load_factor',
    'load_registered_factor',
    'name_for',
    'parse_factor_spec',
    'format_factor_spec',
    'validate_factor_spec',
]

logger = logging.getLogger(__name__)


def name_for(cls: type) -> str:
    """``TermStructureCarryFactor`` -> ``'term_structure_carry'``."""
    return snake_name(cls, 'factor')


def discover_factors(errors: dict | None = None) -> dict:
    """Scan every module in ``factors/`` and return ``{short_name: cls}``."""
    if errors is None:
        return discover_subclasses(__name__, Factor, 'factor')

    def record(mod_name: str, exc: Exception) -> None:
        message = f'{type(exc).__name__}: {exc}'
        logger.warning('factors: %s -- %s', mod_name, message)
        errors[mod_name] = f'{errors[mod_name]}\n{message}' if mod_name in errors else message

    return discover_subclasses(__name__, Factor, 'factor', on_error=record)


def load_registered_factor(name: str) -> type:
    """Resolve ``name`` strictly against :func:`discover_factors` (HTTP-safe)."""
    failed: dict = {}
    registry = discover_factors(errors=failed)
    if name in registry:
        return registry[name]
    message = f"Unknown factor {name!r}. Available: {', '.join(sorted(registry))}"
    if failed:
        message += '. Failed to load: ' + '; '.join(
            f"{mod} ({msg.replace(chr(10), '; ')})" for mod, msg in sorted(failed.items())
        )
    raise KeyError(message)


def load_factor(spec: str) -> type:
    """Resolve ``spec`` (short name or direct Python ``'module.path:ClassName'``) to a Factor class.

    HTTP endpoints and :func:`validate_factor_spec` intentionally call
    :func:`load_registered_factor` instead so untrusted specs cannot import
    arbitrary modules.
    """
    if ':' in spec:
        module_name, class_name = spec.split(':', 1)
        module = importlib.import_module(module_name)
        cls = getattr(module, class_name)
        if not (inspect.isclass(cls) and issubclass(cls, Factor)):
            raise TypeError(f"{spec!r} is not a Factor subclass")
        return cls
    return load_registered_factor(spec)


# ---------------------------------------------------------------------
# Canonical factor_spec parsing / formatting / validation
# ---------------------------------------------------------------------

def parse_factor_spec(raw: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse a single or composite factor specification into normalized items.

    Accepts:
    - a list of dicts ``[{'key': '...', 'weight': 1.0, 'params': {...}}, ...]``
    - a JSON string encoding that list (or a single dict)
    - CLI shorthand strings: ``'term_structure_carry'`` or
      ``'vol_adj_momentum:1,term_structure_carry:0.5'``
    """
    if isinstance(raw, list):
        raw_items = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError('factor_spec must not be empty')
        if text.startswith('[') or text.startswith('{'):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as e:
                raise ValueError(f'Invalid JSON in factor_spec: {e}') from e
            raw_items = [parsed] if isinstance(parsed, dict) else parsed
            if not isinstance(raw_items, list):
                raise ValueError('factor_spec JSON must be a list of factor objects')
        else:
            raw_items = []
            for token in text.split(','):
                part = token.strip()
                if not part:
                    continue
                if ':' in part:
                    key, w_str = part.rsplit(':', 1)
                    try:
                        weight = float(w_str.strip())
                    except ValueError as e:
                        raise ValueError(
                            f'Invalid weight {w_str!r} in factor token {part!r}'
                        ) from e
                    raw_items.append({'key': key.strip(), 'weight': weight, 'params': {}})
                else:
                    raw_items.append({'key': part, 'weight': 1.0, 'params': {}})
    else:
        raise ValueError(f'Unsupported factor_spec type: {type(raw).__name__}')

    if not raw_items:
        raise ValueError('factor_spec must specify at least one factor')
    if len(raw_items) > 12:
        raise ValueError('factor_spec supports at most 12 factors')

    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f'factor_spec[{idx}] must be an object')
        key = str(item.get('key', '')).strip()
        if not key:
            raise ValueError(f'factor_spec[{idx}] is missing a non-empty "key"')
        weight = item.get('weight', 1.0)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ValueError(f'factor_spec[{idx}].weight must be a finite non-zero number')
        weight_f = float(weight)
        if not math.isfinite(weight_f) or weight_f == 0.0:
            raise ValueError(f'factor_spec[{idx}].weight must be finite and non-zero, got {weight!r}')
        params = item.get('params', {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ValueError(f'factor_spec[{idx}].params must be a dict')
        out.append({'key': key, 'weight': weight_f, 'params': dict(params)})
    return out


def format_factor_spec(items: list[dict[str, Any]]) -> str:
    """Serialize normalized factor items into a compact canonical string."""
    if len(items) == 1 and not items[0].get('params') and float(items[0].get('weight', 1.0)) == 1.0:
        return str(items[0]['key'])
    payload = [
        {
            'key': str(it['key']),
            'weight': float(it.get('weight', 1.0)),
            **({'params': it['params']} if it.get('params') else {}),
        }
        for it in items
    ]
    return json.dumps(payload, separators=(',', ':'), sort_keys=True)


def validate_factor_spec(raw: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse and strictly validate every factor key, declaration, & param against registered factors."""
    from .base import describe_errors

    items = parse_factor_spec(raw)
    validated: list[dict[str, Any]] = []
    for item in items:
        try:
            cls = load_registered_factor(item['key'])
        except KeyError as e:
            raise ValueError(e.args[0]) from e
        decl_errs = describe_errors(cls)
        if decl_errs:
            raise ValueError('; '.join(decl_errs))
        params = validated_overrides(cls, item['params']) if item['params'] else {}
        validated.append({
            'key': item['key'],
            'weight': item['weight'],
            'params': params,
        })
    return validated
