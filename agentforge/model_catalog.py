"""Public OpenRouter metadata, enriched with local task history."""
import json
import threading
import time
from urllib.request import urlopen
from .diagnostics import trace

CATALOG_URL = 'https://openrouter.ai/api/v1/models'
_lock = threading.Lock()
_cache: dict = {'at': None, 'value': None}


def _is_zero(value) -> bool:
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False


def fetch_openrouter_catalog(ttl: float = 3600, opener=urlopen):
    """Public OpenRouter model metadata keyed by id (no auth, nothing sent); None when unavailable."""
    with _lock:
        if _cache['value'] is not None and time.monotonic() - _cache['at'] < ttl:
            return _cache['value']
        try:
            with opener(CATALOG_URL, timeout=10) as response:
                rows = json.load(response)['data']
            catalog = {}
            for row in rows:
                pricing = row.get('pricing') or {}
                parameters = row.get('supported_parameters')
                catalog[row['id']] = {
                    'free': all(_is_zero(pricing.get(key)) for key in ('prompt', 'completion', 'request')),
                    'tools': 'tools' in parameters if isinstance(parameters, list) else False,
                    'context': row.get('context_length')}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            trace('openrouter.catalog.failed', error=type(exc).__name__)
            return None
        _cache.update(at=time.monotonic(), value=catalog)
        return catalog


def verify_models(ids, catalog) -> dict:
    """Per model id: {free, tools, context} from the catalog, or {unknown: True} (never treated as verified)."""
    result = {}
    for model_id in ids:
        info = catalog.get(model_id.removeprefix('openrouter/')) if catalog else None
        result[model_id] = dict(info) if info else {'unknown': True}
    return result


def free_catalog(stats):
    started = time.monotonic()
    try:
        with urlopen('https://openrouter.ai/api/v1/models',timeout=12) as response:
            rows = json.load(response)['data']
    except (OSError,ValueError,KeyError) as exc:
        trace('openrouter.catalog.failed',error=type(exc).__name__,status=getattr(exc,'code',None),
              ms=round((time.monotonic()-started)*1000))
        raise ValueError('Не вдалося завантажити каталог OpenRouter.') from exc
    models = []
    for row in rows:
        identifier = row.get('id','')
        pricing = row.get('pricing') or {}
        if not identifier.endswith(':free') or any(str(pricing.get(key)) not in ('0','0.0') for key in ('prompt','completion')):
            continue
        modalities = (row.get('architecture') or {}).get('input_modalities')
        parameters = row.get('supported_parameters')
        tools = 'tools' in parameters if isinstance(parameters,list) else None
        vision = 'image' in modalities if isinstance(modalities,list) else None
        models.append({'id':'openrouter/'+identifier,'name':row.get('name') or identifier,
                       'developer':identifier.partition('/')[0],'context':row.get('context_length'),
                       'tools':tools,'vision':vision,'stats':stats.get('openrouter/'+identifier)})
    trace('openrouter.catalog.result',models=len(models),ms=round((time.monotonic()-started)*1000))
    return sorted(models,key=lambda model:model['name'].casefold())
