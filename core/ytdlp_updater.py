"""
core/ytdlp_updater.py
Verifica versione e aggiornamento di yt-dlp (PyPI + pip).
"""

import importlib.metadata
import subprocess
import sys
import requests
from PyQt5.QtCore import QThread, pyqtSignal

from core.logger import get_logger

logger = get_logger("YtDlpUpdater")

PYPI_YTDLP_URL = "https://pypi.org/pypi/yt-dlp/json"


def parse_version(version_str: str) -> tuple[int, ...]:
    """Converte una stringa versione (es. '2026.03.17') in tupla di interi."""
    parts = []
    for p in version_str.strip().split("."):
        num = ""
        for ch in p:
            if ch.isdigit():
                num += ch
            else:
                break
        if num:
            parts.append(int(num))
    return tuple(parts)


def get_installed_version() -> str:
    """Ritorna la versione installata di yt-dlp (letta dai metadati del pacchetto)."""
    try:
        return importlib.metadata.version("yt-dlp")
    except importlib.metadata.PackageNotFoundError:
        pass
    try:
        import yt_dlp
        return getattr(yt_dlp.version, "__version__", "sconosciuta")
    except Exception:
        return "non installato"


def get_latest_version(timeout: int = 8) -> tuple[str | None, str | None]:
    """
    Interroga PyPI per ottenere l'ultima versione di yt-dlp.
    Ritorna (versione, errore).
    """
    try:
        resp = requests.get(PYPI_YTDLP_URL, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        latest = data.get("info", {}).get("version")
        if not latest:
            return None, "Risposta PyPI non valida."
        return str(latest), None
    except requests.RequestException as e:
        logger.warning(f"Errore controllo versione yt-dlp su PyPI: {e}")
        return None, str(e)
    except Exception as e:
        logger.warning(f"Errore imprevisto controllo versione yt-dlp: {e}")
        return None, str(e)


def is_update_available(installed: str, latest: str) -> bool:
    """Ritorna True se latest è più recente di installed."""
    if not installed or installed in ("non installato", "sconosciuta") or not latest:
        return False
    return parse_version(latest) > parse_version(installed)


def reload_ytdlp() -> bool:
    """Rimuove i moduli yt_dlp dalla cache per usare subito la nuova versione."""
    try:
        to_remove = [k for k in sys.modules if k == "yt_dlp" or k.startswith("yt_dlp.")]
        for k in to_remove:
            sys.modules.pop(k, None)
        importlib.invalidate_caches()
        return True
    except Exception as e:
        logger.warning(f"Impossibile ricaricare yt_dlp in memoria: {e}")
        return False


def upgrade_ytdlp(timeout: int = 180) -> tuple[bool, str]:
    """
    Aggiorna yt-dlp usando pip dell'interprete Python corrente.
    Ritorna (successo, messaggio).
    """
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"]
    logger.info(f"Avvio aggiornamento yt-dlp: {' '.join(cmd)}")
    try:
        creationflags = 0
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=creationflags,
        )
        if proc.returncode == 0:
            reload_ytdlp()
            new_ver = get_installed_version()
            logger.info(f"yt-dlp aggiornato alla versione {new_ver}")
            return True, f"yt-dlp aggiornato con successo alla versione {new_ver}."
        err = (proc.stderr or proc.stdout or "").strip()
        logger.error(f"Errore aggiornamento yt-dlp (code {proc.returncode}): {err}")
        return False, err or f"pip è terminato con codice {proc.returncode}."
    except subprocess.TimeoutExpired:
        logger.error("Timeout durante l'aggiornamento di yt-dlp.")
        return False, "Timeout durante l'aggiornamento di yt-dlp."
    except Exception as e:
        logger.error(f"Eccezione durante l'aggiornamento di yt-dlp: {e}")
        return False, str(e)


class YtDlpCheckWorker(QThread):
    """Worker asincrono per verificare se esiste una nuova versione di yt-dlp."""

    result = pyqtSignal(dict)

    def run(self):
        installed = get_installed_version()
        latest, error = get_latest_version()
        available = is_update_available(installed, latest) if latest else False
        self.result.emit({
            "installed": installed,
            "latest": latest,
            "update_available": available,
            "error": error,
        })


class YtDlpUpdateWorker(QThread):
    """Worker asincrono per aggiornare yt-dlp via pip."""

    status = pyqtSignal(str)
    finished = pyqtSignal(bool, str)

    def run(self):
        self.status.emit("Aggiornamento di yt-dlp in corso...")
        ok, msg = upgrade_ytdlp()
        self.finished.emit(ok, msg)
