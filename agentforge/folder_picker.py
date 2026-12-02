"""Local Windows folder selection and explicit project-path validation."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import threading

from .config import validate_workspace

_PICK_LOCK = threading.Lock()


def desktop_path() -> Path:
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                value, _ = winreg.QueryValueEx(key, "Desktop")
            return Path(os.path.expandvars(value))
        except OSError:
            pass
    return Path.home() / "Desktop"


def resolve_project(value: str) -> Path:
    raw = value.strip().strip('"').strip()
    if not raw:
        raise ValueError("Вибери папку проєкту.")
    path = Path(os.path.expandvars(raw)).expanduser()
    if not path.is_absolute():
        parts = path.parts
        if parts and parts[0].casefold() in {"desktop", "робочий стіл"}:
            path = desktop_path().joinpath(*parts[1:])
        else:
            raise ValueError("Вибери папку через кнопку «Огляд» або встав повний шлях до неї.")
    if not path.is_dir():
        raise ValueError("Папку не знайдено. Вибери наявну папку через «Огляд».")
    try:
        root = validate_workspace(path)
    except ValueError:
        raise ValueError("Ця папка не є Git-проєктом. Вибери кореневу папку наявного репозиторію.") from None
    except FileNotFoundError:
        raise ValueError("Git недоступний або папку було переміщено. Перевір шлях та встановлення Git.") from None
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Не вдалося перевірити Git-проєкт. Перевір доступ до папки.") from None
    if root != path.resolve():
        raise ValueError("Вибери корінь Git-проєкту: " + str(root))
    return root


def browse_folder() -> str | None:
    if os.name != "nt":
        raise ValueError("Вибір папки доступний на Windows. Встав повний шлях вручну.")
    if not _PICK_LOCK.acquire(blocking=False):
        raise ValueError("Вікно вибору папки вже відкрите.")
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Select your Git project folder'
$dialog.ShowNewFolderButton = $false
$dialog.SelectedPath = [Environment]::GetFolderPath('DesktopDirectory')
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
try {
    $owner.Show()
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($dialog.SelectedPath)
    }
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}
"""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-STA", "-Command", script],
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
            errors="replace", timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise ValueError("Не вдалося відкрити провідник. Встав повний шлях до папки.")
        return result.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Не вдалося відкрити провідник. Встав повний шлях до папки.") from None
    finally:
        _PICK_LOCK.release()
