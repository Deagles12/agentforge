"""Store each Windows user's OpenRouter credential outside the repository."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import http.client
import os
import re

from .config import SECRET_PATTERN

TARGET = "AgentForge/OpenRouter"
PATTERN = re.compile(r"sk-or-v1-[A-Za-z0-9_-]{20,}")
PEM = re.compile(r"(?is)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)")
REDACT = re.compile(r"sk-(?:or-v1-|proj-|ant-)?[A-Za-z0-9_-]{20,}")


class CredentialError(RuntimeError):
    pass


class Credential(c.Structure):
    _fields_ = [("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
                ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME),
                ("CredentialBlobSize", w.DWORD), ("CredentialBlob", c.POINTER(c.c_ubyte)),
                ("Persist", w.DWORD), ("AttributeCount", w.DWORD),
                ("Attributes", c.c_void_p), ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)]


def api():
    if os.name != "nt":
        raise CredentialError("Windows Credential Manager is required.")
    lib = c.WinDLL("advapi32", use_last_error=True)
    lib.CredReadW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(c.POINTER(Credential))]
    lib.CredReadW.restype = w.BOOL
    lib.CredWriteW.argtypes = [c.POINTER(Credential), w.DWORD]
    lib.CredWriteW.restype = w.BOOL
    lib.CredFree.argtypes = [c.c_void_p]
    lib.CredFree.restype = None
    return lib


def read_key():
    if os.name != "nt":
        return None
    lib = api()
    ptr = c.POINTER(Credential)()
    if not lib.CredReadW(TARGET, 1, 0, c.byref(ptr)):
        if c.get_last_error() == 1168:
            return None
        raise CredentialError("Could not read Windows credentials.")
    try:
        key = c.string_at(ptr.contents.CredentialBlob, ptr.contents.CredentialBlobSize).decode("utf-8")
        return key if PATTERN.fullmatch(key) and len(key) <= 256 else None
    except UnicodeError:
        raise CredentialError("Invalid stored credential.") from None
    finally:
        lib.CredFree(ptr)


def probe_openrouter(key=None):
    conn = http.client.HTTPSConnection("openrouter.ai", timeout=10)
    try:
        headers = {"Authorization": "Bearer " + key} if key else {}
        conn.request("GET", "/api/v1/key" if key else "/api/v1/models", headers=headers)
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        raise CredentialError("Не вдалося підключитися до OpenRouter.") from None
    finally:
        conn.close()


def save_key(key):
    if not isinstance(key, str) or len(key) > 256 or not PATTERN.fullmatch(key):
        raise CredentialError("Invalid OpenRouter API key format.")
    lib = api()
    if probe_openrouter(key) != 200:
        raise CredentialError("OpenRouter rejected the key or is unavailable.")
    data = bytearray(key.encode("utf-8"))
    blob = (c.c_ubyte * len(data)).from_buffer(data)
    cred = Credential()
    cred.Type = 1
    cred.TargetName = TARGET
    cred.UserName = "OpenRouter"
    cred.Persist = 2
    cred.CredentialBlobSize = len(data)
    cred.CredentialBlob = c.cast(blob, c.POINTER(c.c_ubyte))
    try:
        if not lib.CredWriteW(c.byref(cred), 0):
            raise CredentialError("Could not save the key.")
    finally:
        c.memset(blob, 0, len(data))


def redact(text):
    return SECRET_PATTERN.sub("[REDACTED KEY]", PEM.sub("[REDACTED KEY]", REDACT.sub("[REDACTED KEY]", str(text))))
