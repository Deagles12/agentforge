"""Opt-in local diagnostics. Callers pass only explicitly selected metadata."""
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from threading import Lock


DEBUG_DIR = 'AGENTFORGE_DEBUG_DIR'
_lock = Lock()
_logger = logging.getLogger('agentforge.diagnostics')
_logger.setLevel(logging.INFO)
_logger.propagate = False


def trace(event, **fields):
    directory = os.environ.get(DEBUG_DIR)
    if not directory:
        return
    try:
        with _lock:
            if not _logger.handlers:
                folder = Path(directory)
                folder.mkdir(parents=True,exist_ok=True)
                handler = RotatingFileHandler(folder/f'debug-{os.getpid()}.log',maxBytes=512*1024,
                                              backupCount=1,encoding='utf-8')
                handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
                _logger.addHandler(handler)
        _logger.info(json.dumps({'event':event,**fields},ensure_ascii=False))
    except OSError:
        # A diagnostic disk failure must not interrupt a running session.
        pass
