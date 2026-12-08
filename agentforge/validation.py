from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .process_tree import ProcessTree

STATES = ('not_requested','passed','failed','timed_out','skipped')
TEST_MODULE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")
PYTEST_ARG = re.compile(r"^[\w./\\:\[\]-]+$")
NPM_SCRIPT = re.compile(r"^[A-Za-z0-9:_-]{1,40}$")
DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
MAX_TIMEOUT = 180


def parse_spec(spec) -> tuple[str,str]:
    """Allow-listed validation spec -> (adapter, argument)."""
    if isinstance(spec,str):
        if TEST_MODULE.fullmatch(spec):
            return 'unittest',spec
        kind,_,arg = spec.partition(':')
        if kind == 'pytest' and PYTEST_ARG.fullmatch(arg) and not arg.startswith(('-','/','\\')) \
                and '..' not in arg and not DRIVE.match(arg):
            return 'pytest',arg
        if kind == 'npm' and NPM_SCRIPT.fullmatch(arg):
            return 'npm',arg
    raise ValueError("Validation targets must be a unittest module name, 'pytest:<relative path>' or 'npm:<script>'")


def validate_test_modules(modules: list[str]) -> list[str]:
    values = []
    for module in modules[:10]:
        parse_spec(module)
        values.append(module)
    return values


def validation_environment(source: dict[str,str] | None = None) -> dict[str,str]:
    source = source if source is not None else os.environ
    return {key:value for key,value in source.items()
            if key.casefold() in {"path","systemroot","windir","comspec","temp","tmp"}}


def _execute(command, worktree: Path, timeout, on_start=None) -> subprocess.CompletedProcess:
    tree = ProcessTree()
    process = tree.launch(command,cwd=worktree,env=validation_environment(),stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,errors='replace')
    process.agentforge_tree = tree
    try:
        if on_start:
            on_start(process)
        stdout,stderr = process.communicate(timeout=max(1,min(MAX_TIMEOUT,int(timeout))))
        return subprocess.CompletedProcess(command,process.returncode,stdout,stderr)
    finally:
        tree.close()
        if process.poll() is None:
            process.wait(timeout=5)


def run_validation(worktree: Path, modules: list[str], timeout: int = 180, on_start=None) -> subprocess.CompletedProcess:
    safe = validate_test_modules(modules)
    if not safe:
        return subprocess.CompletedProcess([],0,"","No validation requested")
    return _execute([sys.executable,'-m','unittest',*safe,'-v'],worktree,timeout,on_start)


def _plan(worktree: Path, specs: list[str]):
    """(label, command or None, skip reason) per adapter; plain unittest modules share one process."""
    parsed = [parse_spec(spec) for spec in specs]
    modules = [arg for kind,arg in parsed if kind == 'unittest']
    if modules:
        yield 'unittest',[sys.executable,'-m','unittest',*modules,'-v'],None
    for kind,arg in parsed:
        if kind == 'pytest':
            if importlib.util.find_spec('pytest') is None:
                yield f'pytest:{arg}',None,'pytest is not installed'
            else:
                yield f'pytest:{arg}',[sys.executable,'-m','pytest','-q',arg],None
        elif kind == 'npm':
            npm = shutil.which('npm',path=next((v for k,v in validation_environment().items() if k.casefold() == 'path'),None))
            if npm is None:
                yield f'npm:{arg}',None,'npm is not installed'
            elif not (worktree/'package.json').is_file():
                yield f'npm:{arg}',None,'no package.json in the worktree'
            else:
                yield f'npm:{arg}',[npm,'run',arg,'--silent'],None


def run_specs(worktree: Path, specs: list[str], timeout: int = 180, on_start=None) -> tuple[str,str]:
    """Run every adapter; returns (state, output). failed > timed_out > skipped > passed."""
    states, output = [], []
    for label,command,skip in _plan(worktree,specs):
        if command is None:
            states.append('skipped')
            output.append(f'[{label}] SKIPPED: {skip}; not verified')
            continue
        try:
            result = _execute(command,worktree,timeout,on_start)
        except subprocess.TimeoutExpired:
            states.append('timed_out')
            output.append(f'[{label}] TIMED OUT after {max(1,min(MAX_TIMEOUT,int(timeout)))}s')
            continue
        states.append('failed' if result.returncode else 'passed')
        output.append(f'[{label}] exit {result.returncode}\n{(result.stdout+chr(10)+result.stderr).strip()}')
    for state in ('failed','timed_out','skipped','passed'):
        if state in states:
            return state,'\n'.join(output)
    return 'not_requested','No validation requested'
