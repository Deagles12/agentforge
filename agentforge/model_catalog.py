"""Public OpenRouter metadata, enriched with local task history."""
import json
import time
from urllib.request import urlopen
from .diagnostics import trace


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
