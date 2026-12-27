"""
core/transcriber.py
Worker QThread per la trascrizione con faster-whisper.
Supporta: file audio, file video (estrazione audio via FFmpeg),
range temporale (start_sec / end_sec), dizionario parole personalizzate.
"""

import os
import shutil
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import Optional

from PyQt5.QtCore import QThread, pyqtSignal

from core.logger import get_logger

logger = get_logger("Transcriber")


SUPPORTED_AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".wma"}
SUPPORTED_VIDEO = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".ts"}

LANGUAGE_CODES = {
    "auto": None,
    "Italiano": "it",
    "English": "en",
    "Français": "fr",
    "Português": "pt",
    "Español": "es",
}

ENGINE_WHISPER = "faster-whisper"
ENGINE_PARAKEET = "parakeet-v3"
ENGINE_GEMINI = "gemini-transcribe"

AVAILABLE_ENGINES = {
    ENGINE_WHISPER: "faster-whisper (Locale)",
    ENGINE_PARAKEET: "Parakeet TDT 0.6B v3 (Locale ONNX CPU)",
    ENGINE_GEMINI: "Gemini Transcribe 1 (Cloud API)",
}

GEMINI_LANGUAGE_CODES = {
    "it": "it-IT",
    "en": "en-US",
    "fr": "fr-FR",
    "pt": "pt-PT",
    "es": "es-ES",
}


def detect_cuda_available() -> bool:
    """Rileva se CTranslate2 dispone di almeno una GPU CUDA utilizzabile."""
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


class TranscriptionSegment:
    """Rappresenta un segmento di testo trascritto."""

    def __init__(self, text: str, start: float, end: float):
        self.text = text.strip()
        self.start = start
        self.end = end

    def __repr__(self):
        return f"[{self.start:.1f}s→{self.end:.1f}s] {self.text}"


class _TranscriptionAborted(Exception):
    """Eccezione interna per l'interruzione richiesta dall'utente."""


class TranscriberWorker(QThread):
    """
    Worker thread per la trascrizione.

    Segnali:
        progress(int)                  0–100
        status_message(str)            messaggio descrittivo corrente
        segment_ready(object)          TranscriptionSegment appena trascritto
        finished(list[TranscriptionSegment], str)  segmenti + percorso file sorgente
        error(str)                     messaggio di errore
    """

    progress = pyqtSignal(int)
    status_message = pyqtSignal(str)
    segment_ready = pyqtSignal(object)
    finished = pyqtSignal(list, str)
    error = pyqtSignal(str)

    def __init__(
        self,
        file_path: str,
        model_dir: str,
        model_name: str = "large-v2",
        language: str = "auto",
        custom_words: Optional[list] = None,
        start_sec: float = 0.0,
        end_sec: float = 0.0,
        engine: str = ENGINE_WHISPER,
        device: str = "auto",
        gemini_api_key: str = "",
        gemini_mode: str = "smart",
        parent=None,
    ):
        if parent:
            super().__init__(parent)
        else:
            super().__init__() # Non passiamo parent se siamo chiamati da un altro thread senza parent esplicito
        self.file_path = file_path
        self.model_dir = model_dir
        self.model_name = model_name
        self.language = language
        self.custom_words = custom_words or []
        self.start_sec = start_sec
        self.end_sec = end_sec  # 0 = fino alla fine
        self.engine = engine
        self.device = device
        self.gemini_api_key = gemini_api_key
        self.gemini_mode = gemini_mode
        self._abort = False
        self._process: Optional[subprocess.Popen] = None
        self._process_lock = threading.Lock()
        self.result_segments = []

    def abort(self):
        """Interrompe subito: termina anche il processo esterno in corso."""
        with self._process_lock:
            self._abort = True
            if self._process and self._process.poll() is None:
                try:
                    self._process.kill()
                except OSError:
                    pass

    def _spawn(self, cmd: list, **kwargs) -> subprocess.Popen:
        """Avvia un processo esterno in modo che abort() possa terminarlo."""
        with self._process_lock:
            if self._abort:
                raise _TranscriptionAborted()
            self._process = subprocess.Popen(
                cmd,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                **kwargs,
            )
            return self._process

    def run(self):
        try:
            self._transcribe()
        except _TranscriptionAborted:
            logger.info("Trascrizione interrotta dall'utente.")
        except Exception as e:
            self.error.emit(str(e))

    def _transcribe(self):
        file_path = Path(self.file_path)
        suffix = file_path.suffix.lower()
        temp_audio = None
        outputs_to_clean = []

        if self._abort:
            return

        # ── 1. Estrazione audio (FFmpeg funziona benissimo nel QThread) ──
        need_extraction = (suffix in SUPPORTED_VIDEO or self.start_sec > 0 or self.end_sec > 0)

        if self.engine == ENGINE_PARAKEET and not need_extraction:
            if suffix == ".wav":
                try:
                    with wave.open(str(file_path), "rb") as wf:
                        if not (wf.getnchannels() == 1 and wf.getframerate() == 16000 and wf.getsampwidth() == 2):
                            need_extraction = True
                except Exception:
                    need_extraction = True
            else:
                need_extraction = True
        
        if need_extraction:
            logger.info(f"Avvio estrazione audio per {file_path.name}")
            self.status_message.emit("Estrazione audio dal file...")
            self.progress.emit(5)
            temp_audio = self._extract_audio(str(file_path))
            audio_path = temp_audio
            outputs_to_clean.append(temp_audio)
        else:
            audio_path = str(file_path)

        if self._abort:
            self._cleanup_files(outputs_to_clean)
            return

        # ── 2. Lancio Sottoprocesso Isolato per l'AI ───────────────────────
        import json
        import sys
        
        # Generiamo due file temporanei: uno per il config e uno per il risultato
        fd_cfg, cfg_file = tempfile.mkstemp(suffix=".json")
        os.close(fd_cfg)
        fd_res, res_file = tempfile.mkstemp(suffix=".json")
        os.close(fd_res)
        
        outputs_to_clean.extend([cfg_file, res_file])
        
        resolved_language = LANGUAGE_CODES.get(self.language, self.language)
        config = {
            "audio_path": audio_path,
            "model_dir": self.model_dir,
            "model_name": self.model_name,
            "language": resolved_language,
            "custom_words": self.custom_words,
            "output_file": res_file,
            "engine": self.engine,
            "device": self.device,
            "gemini_api_key": self.gemini_api_key,
            "gemini_mode": self.gemini_mode,
        }
        
        with open(cfg_file, "w", encoding="utf-8") as f:
            json.dump(config, f)
            
        script_path = str(Path(__file__).parent / "transcribe_subprocess.py")
        
        # Eseguiamo tramite subprocess catturando lo standard output JSON
        logger.info(f"Lancio sottoprocesso isolato per il modello da: {script_path}")
        
        try:
            logger.debug(f"Esecuzione: {sys.executable} {script_path}")
            process = self._spawn(
                [sys.executable, script_path, cfg_file],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding='utf-8',
                errors='replace',
                bufsize=1 # Line buffered
            )
        except _TranscriptionAborted:
            self._cleanup_files(outputs_to_clean)
            raise
        except Exception as e:
            logger.error(f"Impossibile avviare il sottoprocesso: {e}")
            self.error.emit(f"Errore avvio motore: {e}")
            self._cleanup_files(outputs_to_clean)
            return
        
        segments = []
        engine_error = ""
        # Leggiamo in loop gli aggiornamenti dal processo separato
        try:
            while True:
                line = process.stdout.readline()
                if not line:
                    break
                    
                if self._abort:
                    break

                line = line.strip()
                if not line: continue
                
                try:
                    msg = json.loads(line)
                    mtype = msg.get("type")
                    
                    if mtype == "status":
                        self.status_message.emit(msg["msg"])
                    elif mtype == "progress":
                        self.progress.emit(msg["val"])
                    elif mtype == "segment":
                        self.segment_ready.emit(self._make_segment(msg))
                        self.progress.emit(msg["pct"])
                    elif mtype == "error":
                        engine_error = f"Errore processo AI: {msg['msg']}"
                        break
                    elif mtype == "done":
                        break
                except json.JSONDecodeError:
                    # Se il sottoprocesso stampa roba nativa (es. warning librerie C), loggala
                    logger.debug(f"[SubProcess]: {line}")
        except Exception as e:
            logger.error(f"Errore durante la lettura del sottoprocesso: {e}")
            engine_error = f"Errore comunicazione motore: {e}"
            process.kill()

        process.stdout.close()
        ret_code = process.wait()

        if self._abort:
            self._cleanup_files(outputs_to_clean)
            raise _TranscriptionAborted()

        if engine_error:
            self._cleanup_files(outputs_to_clean)
            self.error.emit(engine_error)
            return

        if ret_code != 0:
            logger.error("Il sottoprocesso è andato in crash anomalo.")
            self.error.emit(f"Arresto anomalo del motore di trascrizione.\nAssicurati che la memoria sia sufficiente.")
            self._cleanup_files(outputs_to_clean)
            return

        # Recuperiamo il file JSON finale con tutti i timestamp
        if not os.path.exists(res_file) or os.path.getsize(res_file) == 0:
            logger.error("Il file dei risultati della trascrizione è mancante o vuoto.")
            self._cleanup_files(outputs_to_clean)
            if not self._abort:
                self.error.emit("Il motore di trascrizione non ha prodotto risultati validi.")
            return []

        try:
            with open(res_file, "r", encoding="utf-8") as f:
                final_data = json.load(f)
            if not isinstance(final_data, list):
                raise ValueError("Formato risultati non valido (attesa una lista).")
            segments = [self._make_segment(d) for d in final_data]
        except Exception as e:
            logger.error(f"Impossibile leggere il file dei risultati: {e}")
            self._cleanup_files(outputs_to_clean)
            if not self._abort:
                self.error.emit(f"Errore lettura risultati trascrizione: {e}")
            return []

        self._cleanup_files(outputs_to_clean)

        if not self._abort:
            self.progress.emit(100)
            self.status_message.emit("Trascrizione completata.")
            self.result_segments = segments
            self.finished.emit(segments, self.file_path)
            return segments
        return []

    def _make_segment(self, data: dict) -> TranscriptionSegment:
        """Crea un segmento con i tempi riferiti al file originale, non all'intervallo estratto."""
        return TranscriptionSegment(
            data["text"], data["start"] + self.start_sec, data["end"] + self.start_sec)

    def _cleanup_files(self, paths: list):
        for path in paths:
            if path and os.path.exists(path):
                try: os.unlink(path)
                except OSError: pass

    def _extract_audio(self, input_path: str) -> str:
        """Estrae l'audio in WAV temporaneo usando FFmpeg."""
        if not shutil.which("ffmpeg"):
            raise RuntimeError(
                "FFmpeg non trovato nel sistema. Installa FFmpeg e assicurati che sia nel PATH."
            )
        if self.end_sec > 0 and self.end_sec <= self.start_sec:
            raise ValueError(
                f"Intervallo temporale non valido: fine ({self.end_sec}s) <= inizio ({self.start_sec}s)."
            )

        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp.close()
        output_path = tmp.name

        cmd = ["ffmpeg", "-y", "-i", input_path]

        if self.start_sec > 0:
            cmd += ["-ss", str(self.start_sec)]
        if self.end_sec > 0:
            duration_sec = self.end_sec - self.start_sec
            if duration_sec > 0:
                cmd += ["-t", str(duration_sec)]

        cmd += [
            "-vn",           # nessun video
            "-acodec", "pcm_s16le",
            "-ar", "16000",  # 16kHz ottimale per Whisper
            "-ac", "1",      # mono
            output_path,
        ]

        try:
            process = self._spawn(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            _, stderr = process.communicate()
            if self._abort:
                raise _TranscriptionAborted()
            if process.returncode != 0:
                raise RuntimeError(f"FFmpeg error:\n{stderr}")
        except Exception:
            self._cleanup_files([output_path])
            raise

        return output_path

    @staticmethod
    def _cleanup(temp_path: Optional[str]):
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass
