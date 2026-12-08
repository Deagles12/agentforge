"""Path, git-config and environment checks around worker worktrees.

These are verification checks, NOT an OS sandbox: a worker process can still read or write anything the user account can.
isolation_report() states exactly what is and is not enforced.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

ISOLATION_MODES = ('best_effort', 'strict')
ACCESS_MODES = ('workspace', 'custom', 'full')
FORBIDDEN = {'.git', '.agentforge'}
RESERVED = re.compile(r'^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$', re.I)
HARDEN = ('-c', 'core.hooksPath=' + os.devnull, '-c', 'core.fsmonitor=false')
_LINK_TAGS = tuple(getattr(stat, name, None) for name in ('IO_REPARSE_TAG_SYMLINK', 'IO_REPARSE_TAG_MOUNT_POINT'))
# Config that makes git run code or reach other files/hosts; local repo config is attacker-controlled once a worker ran.
_UNSAFE_CONFIG = re.compile(
    r'^(core\.(hookspath|sshcommand|pager|editor|askpass|gitproxy|attributesfile|excludesfile)|alias\..+|credential\..+'
    r'|extensions\.(?!(objectformat|worktreeconfig|noop|compatobjectformat|preciousobjects|partialclone|refstorage)$).+'
    r'|filter\..+\.(clean|smudge|process)|diff\..+\.(textconv|command)|merge\..+\.driver|include\.path|includeif\..+\.path'
    r'|sequence\.editor|gpg\.(.+\.)?program)$')


def is_link(path) -> bool:
    """Symlink or NTFS junction. Other reparse points (OneDrive placeholders) are deliberately not counted."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0) in _LINK_TAGS


def within(path, root) -> bool:
    try:
        a, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
        return os.path.commonpath([a, b]) == b
    except ValueError:
        return False


def bad_part(part: str) -> bool:
    """Path component that names git/AgentForge internals or a Windows device; trailing dots/spaces are ignored by NTFS."""
    plain = part.rstrip('. ').casefold()
    return plain in FORBIDDEN or bool(RESERVED.match(plain))


def workspace_problem(root) -> str | None:
    path = Path(root)
    if is_link(path):
        return 'path is a symlink or junction'
    real = Path(os.path.realpath(path))
    home = Path(os.path.realpath(Path.home()))
    if real == Path(real.anchor):
        return 'path is a drive root'
    if real == home or real in home.parents:
        return 'path is the home directory or one of its parents'
    return None


def walk_files(start):
    """Files under start in sorted order; links are never followed or listed."""
    stack = [Path(start)]
    while stack:
        try:
            entries = sorted(os.scandir(stack.pop()), key=lambda e: e.name, reverse=True)
        except OSError:
            continue
        for entry in entries:
            if is_link(entry.path):
                continue
            if entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                yield Path(entry.path)


def escaping_links(root, limit: int = 20) -> list[str]:
    """Relative paths of symlinks/junctions under root (outside .git) whose target is not inside root."""
    base, found, stack = Path(root), [], [Path(root)]
    while stack and len(found) < limit:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for entry in entries:
            if entry.name == '.git' and Path(entry.path).parent == base:
                continue
            if is_link(entry.path):
                if not within(entry.path, base):
                    found.append(Path(entry.path).relative_to(base).as_posix())
            elif entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
    return found


def git_env(env: dict | None = None) -> dict:
    """Env for git/worker processes: no user/system config, no hooks, no fsmonitor, no prompts, no inherited GIT_* state."""
    out = {k: v for k, v in (os.environ if env is None else env).items() if not k.upper().startswith('GIT_')}
    out.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0', GIT_CONFIG_COUNT='2',
               GIT_CONFIG_KEY_0='core.hooksPath', GIT_CONFIG_VALUE_0=os.devnull,
               GIT_CONFIG_KEY_1='core.fsmonitor', GIT_CONFIG_VALUE_1='false',
               GIT_AUTHOR_NAME='AgentForge Worker', GIT_AUTHOR_EMAIL='worker@agentforge.invalid',
               GIT_COMMITTER_NAME='AgentForge Worker', GIT_COMMITTER_EMAIL='worker@agentforge.invalid')
    return out


def git_run(repo, *args, **kwargs) -> subprocess.CompletedProcess:
    kwargs.setdefault('env', git_env())
    return subprocess.run(['git', *HARDEN, '-C', str(repo), *args], **kwargs)


def unsafe_git_config(repo) -> list[str]:
    """Keys of repo-local (and worktree-local) git config that would execute code or redirect credentials."""
    keys = set()
    for scope in ('--local', '--worktree'):
        result = git_run(repo, 'config', scope, '--list', '-z', capture_output=True, text=True, encoding='utf-8',
                         errors='replace', timeout=10)
        for item in result.stdout.split('\0'):
            key, _, value = item.partition('\n')
            low = key.casefold()
            if low == 'core.fsmonitor' and value.strip().casefold() in ('false', '0', 'no', 'off'):
                continue
            if low == 'core.fsmonitor' or _UNSAFE_CONFIG.match(low):
                keys.add(key)
    return sorted(keys)


def worktree_problem(worktree) -> str | None:
    """Reason a worktree must not be used or trusted, else None. Run before an attempt and after the worker exits."""
    path = Path(worktree)
    if not path.is_dir():
        return 'worktree is missing'
    if is_link(path):
        return 'worktree is a symlink or junction'
    if links := escaping_links(path):
        return 'symlink/junction pointing outside the worktree: ' + ', '.join(links[:5])
    if keys := unsafe_git_config(path):
        return 'git config that can execute code: ' + ', '.join(keys[:5])
    return None


def blocker(settings, kind: str, *, confined: bool = False) -> str | None:
    """'worker' or 'validation' run on the host. No OS sandbox exists, so strict mode can only allow a worker whose
    tools are confined by path checks (no shell); worker-supplied test code is always refused."""
    if kind == 'validation' and settings.access_mode not in ACCESS_MODES:
        return 'access_mode_not_allowed: validation needs a known access_mode'
    if settings.worker_isolation == 'strict' and not (kind == 'worker' and confined):
        return ('isolation_unavailable: worker_isolation=strict needs an OS-level sandbox for this step and none is available; '
                'run it yourself or set worker_isolation=best_effort')
    return None


def isolation_report(mode: str = 'best_effort', *, confined_tools: bool = False, home_scrubbed: bool = False,
                     validation: bool = False) -> dict:
    enforced = [
        'worktree is not a symlink/junction and holds no link pointing outside it (checked before and after each attempt)',
        'git hooks, fsmonitor and user/system git config disabled for AgentForge git commands and the worker env',
        'worktree refused when repo config sets code-executing keys (hooksPath, alias, credential, filter, extensions...)',
        'worker env is an allowlist: no API keys or tokens are forwarded (except the one model key for direct workers)',
    ]
    if confined_tools:
        enforced.append('file tools resolve real paths: no .., absolute, drive, 8.3/case variants, symlink, junction, '
                        'hardlinked-write, .git or secret-file access; there is no shell tool')
    if home_scrubbed:
        enforced.append('HOME/USERPROFILE/APPDATA point to an empty scratch directory')
    if validation:
        enforced.append('validation runs with an allowlisted env, cwd=worktree, a timeout and an allow-listed command form')
    not_enforced = [
        'no OS-level file or network sandbox: the worker process can read and write any file the user account can',
        'path checks are not atomic (a race between check and use is possible)',
        'no CPU/memory/process quota beyond the kill-on-close job object',
    ]
    if not confined_tools:
        not_enforced.append('harness file and shell tools are not confined to the worktree')
    if not home_scrubbed:
        not_enforced.append('credential stores under the real user profile are reachable by this harness')
    if validation:
        not_enforced.append('validation commands run test code on the host with the user account rights')
    return {'mode': mode, 'os_sandbox': False, 'enforced': enforced, 'not_enforced': not_enforced}
