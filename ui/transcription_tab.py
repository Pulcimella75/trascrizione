"""
ui/transcription_tab.py
Tab principale: drop zone, URL YouTube, selezione modello/lingua,
range temporale, avvio trascrizione, barra di avanzamento.
"""

import os
from pathlib import Path

from PyQt5.QtCore import Qt, pyqtSignal, QThread, QTimer
from PyQt5.QtGui import QDragEnterEvent, QDropEvent
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QComboBox, QLineEdit, QGroupBox, QProgressBar, QSizePolicy,
    QMessageBox, QSpinBox, QFormLayout, QFileDialog, QCheckBox, QSplitter,
)

from config.settings import AppSettings
from core.transcriber import (
    TranscriberWorker, LANGUAGE_CODES, SUPPORTED_AUDIO, SUPPORTED_VIDEO,
    ENGINE_WHISPER, ENGINE_PARAKEET, ENGINE_GEMINI, AVAILABLE_ENGINES,
)
from core.exporter import build_text, save_transcription
from core.downloader import YouTubeDownloaderWorker
from core.model_manager import get_local_models
from core.ytdlp_updater import YtDlpCheckWorker, YtDlpUpdateWorker
from ui.live_panel import LivePanel
from ui.queue_panel import QueuePanel, QueueItem, FileStatus


def _sec_to_mmss(sec: float) -> tuple[int, int]:
    s = int(sec)
    return s // 60, s % 60


def _mmss_to_sec(minutes: int, seconds: int) -> float:
    return float(minutes * 60 + seconds)


class TimeRangeWidget(QWidget):
    """Widget coppia mm:ss per start e end time."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        layout.addWidget(QLabel("Da:"))
        self.spin_start_m = self._spin()
        self.spin_start_s = self._spin(59)
        layout.addWidget(self.spin_start_m)
        layout.addWidget(QLabel("m"))
        layout.addWidget(self.spin_start_s)
        layout.addWidget(QLabel("s"))

        layout.addSpacing(14)
        layout.addWidget(QLabel("A:"))
        self.spin_end_m = self._spin()
        self.spin_end_s = self._spin(59)
        layout.addWidget(self.spin_end_m)
        layout.addWidget(QLabel("m"))
        layout.addWidget(self.spin_end_s)
        layout.addWidget(QLabel("s"))
        layout.addWidget(QLabel("(0:00 = fine file)"))

        layout.addStretch()

    @staticmethod
    def _spin(max_val: int = 999) -> QSpinBox:
        sp = QSpinBox()
        sp.setRange(0, max_val)
        sp.setFixedWidth(56)
        return sp

    def get_start_sec(self) -> float:
        return _mmss_to_sec(self.spin_start_m.value(), self.spin_start_s.value())

    def get_end_sec(self) -> float:
        return _mmss_to_sec(self.spin_end_m.value(), self.spin_end_s.value())

    def set_range(self, start_sec: float, end_sec: float):
        m, s = _sec_to_mmss(start_sec)
        self.spin_start_m.setValue(m)
        self.spin_start_s.setValue(s)
        m, s = _sec_to_mmss(end_sec)
        self.spin_end_m.setValue(m)
        self.spin_end_s.setValue(s)


class DropZone(QLabel):
    """Area drag & drop per file audio/video."""

    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("drop_zone")
        self.setAlignment(Qt.AlignCenter)
        self.setText(
            "🎵  Trascina qui file audio o video\n"
            "MP3 · WAV · M4A · AAC · OGG · FLAC · MP4 · MKV · AVI · MOV · WEBM"
        )
        self.setAcceptDrops(True)
        self.setMinimumHeight(76)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setObjectName("drop_zone_active")
            self._refresh_style()

    def dragLeaveEvent(self, event):
        self.setObjectName("drop_zone")
        self._refresh_style()

    def dropEvent(self, event: QDropEvent):
        self.setObjectName("drop_zone")
        self._refresh_style()
        paths = []
        for url in event.mimeData().urls():
            p = url.toLocalFile()
            if p:
                paths.append(p)
        if paths:
            self.files_dropped.emit(paths)

    def _refresh_style(self):
        self.style().unpolish(self)
        self.style().polish(self)


class TranscriptionTab(QWidget):
    """
    Tab principale di trascrizione.

    Segnali:
        open_requested(QueueItem)       aprire una trascrizione completata
        status_update(str)              messaggio per la status bar
    """

    open_requested = pyqtSignal(object)
    status_update = pyqtSignal(str)
    MAX_DOWNLOAD_RETRIES = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self._settings = AppSettings()
        self._worker: TranscriberWorker | None = None
        self._yt_worker: YouTubeDownloaderWorker | None = None
        self._ytdlp_check_worker: YtDlpCheckWorker | None = None
        self._ytdlp_update_worker: YtDlpUpdateWorker | None = None
        self._ytdlp_auto_retry_used: set[str] = set()
        self._ytdlp_retry_items: list[QueueItem] = []
        self._ytdlp_versions = ("", "")
        self._run_items: list[QueueItem] = []
        self._run_id = 0
        self._is_running = False
        self._build_ui()

    # ── UI ────────────────────────────────────────────────────────────────

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        outer.addWidget(splitter)

        controls = QWidget()
        layout = QVBoxLayout(controls)
        layout.setSpacing(8)
        layout.setContentsMargins(0, 0, 6, 0)
        splitter.addWidget(controls)

        # ─ Testo in diretta ──────────────────────────────────────────────
        self.live_panel = LivePanel()
        splitter.addWidget(self.live_panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        # ─ Drop zone ─────────────────────────────────────────────────────
        self.drop_zone = DropZone()
        self.drop_zone.files_dropped.connect(self._on_files_dropped)
        layout.addWidget(self.drop_zone)

        # ─ YouTube URL ───────────────────────────────────────────────────
        yt_box = QGroupBox("🎬  YouTube")
        yt_outer = QVBoxLayout(yt_box)
        yt_outer.setSpacing(6)

        yt_url_row = QHBoxLayout()
        self.edit_yt_url = QLineEdit()
        self.edit_yt_url.setPlaceholderText("Incolla URL YouTube (es. https://www.youtube.com/watch?v=...)")
        self.btn_add_yt = QPushButton("➕  Aggiungi alla coda")
        self.btn_add_yt.clicked.connect(self._on_add_youtube)
        yt_url_row.addWidget(self.edit_yt_url)
        yt_url_row.addWidget(self.btn_add_yt)
        yt_outer.addLayout(yt_url_row)

        # Riga cookies
        yt_cookies_row = QHBoxLayout()
        lbl_cookies = QLabel("🍪  Cookies YouTube:")
        lbl_cookies.setStyleSheet("color: #6b738f; font-size: 12px;")
        self.edit_cookies_path = QLineEdit()
        self.edit_cookies_path.setPlaceholderText(
            "File cookies.txt (opzionale — usato se il download fallisce)")
        self.edit_cookies_path.setReadOnly(True)
        self.edit_cookies_path.setText(self._settings.cookies_file)
        self.btn_cookies_browse = QPushButton("📂")
        self.btn_cookies_browse.setObjectName("btn_flat")
        self.btn_cookies_browse.setFixedWidth(36)
        self.btn_cookies_browse.setToolTip("Seleziona file cookies.txt esportato dal browser")
        self.btn_cookies_browse.clicked.connect(self._browse_cookies)
        self.btn_cookies_clear = QPushButton("✕")
        self.btn_cookies_clear.setObjectName("btn_flat")
        self.btn_cookies_clear.setFixedWidth(28)
        self.btn_cookies_clear.setToolTip("Rimuovi file cookies")
        self.btn_cookies_clear.clicked.connect(self._clear_cookies)
        yt_cookies_row.addWidget(lbl_cookies)
        yt_cookies_row.addWidget(self.edit_cookies_path)
        yt_cookies_row.addWidget(self.btn_cookies_browse)
        yt_cookies_row.addWidget(self.btn_cookies_clear)
        yt_outer.addLayout(yt_cookies_row)

        layout.addWidget(yt_box)

        # ─ Opzioni ───────────────────────────────────────────────────────
        opt_box = QGroupBox("⚙️  Opzioni trascrizione")
        opt_layout = QFormLayout(opt_box)
        opt_layout.setSpacing(10)

        # Motore
        self.combo_engine = QComboBox()
        for key, label in AVAILABLE_ENGINES.items():
            self.combo_engine.addItem(label, key)
        eng_idx = self.combo_engine.findData(self._settings.engine)
        if eng_idx >= 0:
            self.combo_engine.setCurrentIndex(eng_idx)
        self.combo_engine.currentIndexChanged.connect(self._on_engine_changed)
        opt_layout.addRow("Motore:", self.combo_engine)

        # Modello
        self.combo_model = QComboBox()
        opt_layout.addRow("Modello:", self.combo_model)
        self._on_engine_changed()

        # Lingua
        self.combo_lang = QComboBox()
        for lang in LANGUAGE_CODES.keys():
            self.combo_lang.addItem(lang)
        lang_idx = self.combo_lang.findText(self._settings.default_language)
        if lang_idx >= 0:
            self.combo_lang.setCurrentIndex(lang_idx)
        opt_layout.addRow("Lingua:", self.combo_lang)

        # Range temporale
        self.time_range = TimeRangeWidget()

        range_row = QHBoxLayout()
        range_row.addWidget(self.time_range)
        opt_layout.addRow("Intervallo:", range_row)

        self.chk_timestamps = QCheckBox("Minutaggio nei paragrafi")
        self.chk_timestamps.setChecked(self._settings.include_timestamps)
        self.chk_timestamps.toggled.connect(
            lambda on: setattr(self._settings, "include_timestamps", on))
        self.live_panel.layout().addWidget(self.chk_timestamps)

        layout.addWidget(opt_box)

        # ─ Coda ──────────────────────────────────────────────────────────
        self.queue_panel = QueuePanel()
        self.queue_panel.open_requested.connect(self.open_requested)
        layout.addWidget(self.queue_panel, stretch=1)

        # ─ Avanzamento + controlli ────────────────────────────────────────
        progress_box = QGroupBox()
        progress_box.setFlat(True)
        prog_layout = QVBoxLayout(progress_box)
        prog_layout.setContentsMargins(0, 4, 0, 0)

        self.lbl_status = QLabel("Pronto.")
        self.lbl_status.setStyleSheet("color: #2a5cbf; font-size: 12px;")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)

        bottom_row = QHBoxLayout()
        self.btn_start = QPushButton("▶  Avvia Trascrizione")
        self.btn_start.setObjectName("btn_success")
        self.btn_start.setMinimumHeight(40)
        self.btn_start.clicked.connect(self._start_queue)

        self.btn_stop = QPushButton("⏹  Interrompi")
        self.btn_stop.setObjectName("btn_danger")
        self.btn_stop.setMinimumHeight(40)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop_transcription)

        bottom_row.addWidget(self.btn_start)
        bottom_row.addWidget(self.btn_stop)

        prog_layout.addWidget(self.lbl_status)
        prog_layout.addWidget(self.progress_bar)
        prog_layout.addLayout(bottom_row)
        layout.addWidget(progress_box)

    # ── Modelli ───────────────────────────────────────────────────────────

    def _populate_models(self):
        self.combo_model.clear()
        local = get_local_models(self._settings.model_dir)
        if local:
            self.combo_model.addItems(local)
            default = self._settings.default_model
            idx = self.combo_model.findText(default)
            if idx >= 0:
                self.combo_model.setCurrentIndex(idx)
        else:
            self.combo_model.addItem("(nessun modello — scarica dal menu Modelli)")

    def _on_engine_changed(self):
        engine = self.combo_engine.currentData() or ENGINE_WHISPER
        if engine == ENGINE_PARAKEET:
            self.combo_model.clear()
            self.combo_model.addItem("nemo-parakeet-tdt-0.6b-v3 (ONNX int8)")
            self.combo_model.setEnabled(False)
        elif engine == ENGINE_GEMINI:
            self.combo_model.clear()
            self.combo_model.addItem("gemini-transcribe-1 (Cloud)")
            self.combo_model.setEnabled(False)
        else:
            self.combo_model.setEnabled(True)
            self._populate_models()

    def refresh_models(self):
        """Ricarica la lista modelli (dopo download/eliminazione o cambio impostazioni)."""
        self.combo_engine.blockSignals(True)
        eng_idx = self.combo_engine.findData(self._settings.engine)
        if eng_idx >= 0:
            self.combo_engine.setCurrentIndex(eng_idx)
        self.combo_engine.blockSignals(False)
        self._on_engine_changed()

    # ── Drop / YouTube ────────────────────────────────────────────────────

    def _on_files_dropped(self, paths: list[str]):
        for path in paths:
            ext = Path(path).suffix.lower()
            if ext not in SUPPORTED_AUDIO and ext not in SUPPORTED_VIDEO:
                QMessageBox.warning(
                    self, "Formato non supportato",
                    f"Il file '{Path(path).name}' non è un file audio/video supportato.")
                continue
            self._add_to_queue(path)

    def _on_add_youtube(self):
        url = self.edit_yt_url.text().strip()
        if not url.startswith("http"):
            QMessageBox.warning(self, "URL non valido",
                                "Inserisci un URL YouTube valido.")
            return
        # Il download avviene prima della trascrizione
        self._add_to_queue(url, is_youtube=True)
        self.edit_yt_url.clear()

    def _add_to_queue(self, path: str, is_youtube: bool = False):
        model = self.combo_model.currentText()
        lang  = self.combo_lang.currentText()
        start = self.time_range.get_start_sec()
        end   = self.time_range.get_end_sec()

        if end > 0 and end <= start:
            QMessageBox.warning(
                self, "Intervallo non valido",
                "L'istante di fine deve essere maggiore dell'istante di inizio "
                "(oppure 0:00 per arrivare fino a fine file).")
            return

        is_local = False
        if is_youtube:
            local_path = YouTubeDownloaderWorker.check_if_downloaded(path, self._settings.temp_dir)
            if local_path:
                is_local = True

        item = QueueItem(
            file_path=path,
            model=model,
            language=lang,
            start_sec=start,
            end_sec=end,
            is_local=is_local,
            source_url=path if is_youtube else "",
            engine=self.combo_engine.currentData() or ENGINE_WHISPER,
        )
        self.queue_panel.add_item(item)


    # ── Trascrizione ──────────────────────────────────────────────────────

    def _start_queue(self):
        pending = self.queue_panel.get_pending()
        if not pending:
            QMessageBox.information(self, "Coda vuota",
                                    "Aggiungi file alla coda prima di avviare.")
            return

        whisper_items = [it for it in pending if it.engine == ENGINE_WHISPER]
        if whisper_items:
            local_models = get_local_models(self._settings.model_dir)
            if not local_models:
                QMessageBox.warning(
                    self, "Nessun modello",
                    "Nessun modello faster-whisper trovato.\n"
                    "Scarica un modello dal menu Modelli → Gestione Modelli.")
                return

            local_set = set(local_models)
            missing = sorted({
                it.model for it in whisper_items
                if it.model not in local_set
            })
            if missing:
                QMessageBox.warning(
                    self, "Modello non disponibile",
                    "Alcuni file in coda usano un modello non installato:\n"
                    + "\n".join(f"• {m}" for m in missing)
                    + "\n\nScarica il modello mancante o rimuovi e riaggiungi i file.")
                return

        gemini_items = [it for it in pending if it.engine == ENGINE_GEMINI]
        if gemini_items:
            api_key = self._settings.gemini_api_key or os.environ.get("GEMINI_API_KEY")
            if not api_key:
                QMessageBox.warning(
                    self, "API Key Gemini mancante",
                    "Alcuni file in coda usano Gemini Transcribe 1, ma non è stata configurata alcuna API key.\n\n"
                    "Inserisci la chiave in File → Impostazioni oppure imposta la variabile d'ambiente GEMINI_API_KEY.")
                return

        self._is_running = True
        self._run_id += 1
        self._run_items = []
        self._ytdlp_retry_items = []
        self._set_ui_running(True)
        self._process_next()

    def _process_next(self):
        if not self._is_running:
            return

        pending = self.queue_panel.get_pending()
        if not pending:
            self._on_all_done()
            return

        item = pending[0]
        if not any(it is item for it in self._run_items):
            self._run_items.append(item)
        self.queue_panel.update_status(item, FileStatus.RUNNING)

        # YouTube: prima scarica, poi trascrive
        if item.file_path.startswith("http"):
            self._download_youtube(item)
        else:
            self._start_transcription(item)

    def _download_youtube(self, item: QueueItem, run_id: int | None = None):
        run_id = self._run_id if run_id is None else run_id
        if not self._is_running or run_id != self._run_id:
            return
        if self._yt_worker and self._yt_worker.isRunning():
            # Un download appena interrotto può impiegare qualche secondo a fermarsi:
            # partire subito farebbe scrivere due download sugli stessi file.
            self._update_status("Attendo la chiusura del download precedente...")
            QTimer.singleShot(300, lambda: self._download_youtube(item, run_id))
            return
        cookies = self._settings.cookies_file
        worker = self._yt_worker = YouTubeDownloaderWorker(
            item.file_path, self._settings.temp_dir,
            cookies_file=cookies, parent=self)
        # I segnali di un worker già interrotto vanno ignorati
        guard = self._only_current(run_id)
        worker.progress.connect(guard(self.progress_bar.setValue))
        worker.status.connect(guard(self._update_status))
        worker.finished.connect(
            guard(lambda url, local_path: self._on_yt_downloaded(item, local_path)))
        worker.error.connect(guard(lambda e: self._on_item_error(item, e)))
        worker.start()

    def _only_current(self, run_id: int):
        """Crea slot che agiscono solo finché l'elaborazione run_id è attiva."""
        def guard(slot):
            def call(*args):
                if self._is_running and run_id == self._run_id:
                    slot(*args)
            return call
        return guard

    def _on_yt_downloaded(self, item: QueueItem, local_path: str):
        if not YouTubeDownloaderWorker.is_audio_file_valid(local_path):
            if os.path.exists(local_path):
                try:
                    os.remove(local_path)
                except OSError:
                    pass
            if item.download_retries < self.MAX_DOWNLOAD_RETRIES:
                item.download_retries += 1
                self.queue_panel.update_item_path(item, item.source_url or item.file_path)
                self.queue_panel.update_status(item, FileStatus.WAITING)
                self._update_status(f"File audio non valido, nuovo download (tentativo {item.download_retries}/{self.MAX_DOWNLOAD_RETRIES})...")
                QTimer.singleShot(200, lambda it=item: self._download_youtube(it))
                return
            self._on_item_error(item, "Download completato ma file WAV corrotto/non valido.")
            return
        self.queue_panel.update_item_path(item, local_path)
        self._start_transcription(item)

    def _start_transcription(self, item: QueueItem):
        worker = self._worker = TranscriberWorker(
            file_path=item.file_path,
            model_dir=self._settings.model_dir,
            model_name=item.model,
            language=item.language,
            custom_words=self._settings.custom_words,
            start_sec=item.start_sec,
            end_sec=item.end_sec,
            engine=item.engine,
            device=self._settings.whisper_device,
            gemini_api_key=self._settings.gemini_api_key,
            gemini_mode=self._settings.gemini_mode,
            parent=self,
        )
        guard = self._only_current(self._run_id)
        worker.progress.connect(guard(self.progress_bar.setValue))
        worker.status_message.connect(guard(self._update_status))
        worker.segment_ready.connect(guard(self.live_panel.add_segment))
        worker.finished.connect(guard(lambda segs, path: self._on_item_done(item, segs, path)))
        worker.error.connect(guard(lambda e: self._on_item_error(item, e)))
        self.live_panel.begin(
            Path(item.file_path).name,
            interval_sec=self._settings.live_update_sec,
            timestamps=self._settings.include_timestamps and item.engine != ENGINE_GEMINI,
            live=item.engine != ENGINE_GEMINI,
        )
        worker.start()

    def _on_item_done(self, item: QueueItem, segments, path: str):
        # Gemini restituisce un unico blocco di testo, senza tempi utilizzabili
        timed = item.engine != ENGINE_GEMINI
        item.result_text = build_text(
            segments, timestamps=timed and self._settings.include_timestamps)
        save_error = ""
        try:
            item.output_path = save_transcription(
                item.result_text, segments if timed else [],
                self._settings.output_dir, Path(path).stem)
        except OSError as e:
            save_error = f"Testo trascritto ma non salvato: {e}"
        self.queue_panel.update_status(item, FileStatus.DONE, save_error)
        self.live_panel.finish(item.result_text, saved_as=item.output_path)
        self.status_update.emit(
            save_error or f"Salvato: {item.output_path}")
        # Prosegui con il prossimo
        QTimer.singleShot(200, self._process_next)

    def _on_item_error(self, item: QueueItem, error: str):
        is_youtube_item = bool(item.source_url)
        current_local_exists = (not item.file_path.startswith("http")) and os.path.exists(item.file_path)
        current_local_valid = YouTubeDownloaderWorker.is_audio_file_valid(item.file_path) if current_local_exists else True

        if is_youtube_item and current_local_exists and not current_local_valid and item.download_retries < self.MAX_DOWNLOAD_RETRIES:
            try:
                os.remove(item.file_path)
            except OSError:
                pass
            item.download_retries += 1
            self.queue_panel.update_item_path(item, item.source_url)
            self.queue_panel.update_status(item, FileStatus.WAITING)
            self._update_status(f"Audio corrotto rilevato, nuovo download (tentativo {item.download_retries}/{self.MAX_DOWNLOAD_RETRIES})...")
            QTimer.singleShot(200, lambda it=item: self._download_youtube(it))
            return

        # Errore in fase di download YouTube: verifica automaticamente la versione di yt-dlp
        if is_youtube_item and item.file_path.startswith("http"):
            self._update_status("Errore download — verifica versione yt-dlp in corso...")
            guard = self._only_current(self._run_id)
            self._ytdlp_check_worker = YtDlpCheckWorker(self)
            self._ytdlp_check_worker.result.connect(
                guard(lambda info: self._on_ytdlp_check_after_error(item, error, info)))
            self._ytdlp_check_worker.start()
            return

        # Nessuna finestra qui: bloccherebbe la coda. Il riepilogo arriva alla fine.
        self.live_panel.stop("Errore: il testo qui sotto è parziale.")
        self.queue_panel.update_status(item, FileStatus.ERROR, error)
        QTimer.singleShot(200, self._process_next)

    def _on_ytdlp_check_after_error(self, item: QueueItem, error: str, info: dict):
        installed = info.get("installed", "sconosciuta")
        latest = info.get("latest")
        available = info.get("update_available", False)
        retry_key = item.source_url or item.file_path

        if available and latest and retry_key not in self._ytdlp_auto_retry_used:
            # L'aggiornamento viene proposto a fine coda, per non fermarla
            self._ytdlp_retry_items.append(item)
            self._ytdlp_versions = (installed, latest)

        extra = f"\n(yt-dlp installato: {installed}"
        if latest:
            extra += f", ultima disponibile: {latest}"
        extra += ")"
        self.queue_panel.update_status(item, FileStatus.ERROR, error + extra)
        QTimer.singleShot(200, self._process_next)

    def _on_all_done(self):
        self._is_running = False
        self._set_ui_running(False)
        self.progress_bar.setValue(100)
        problems = [it for it in self._run_items if it.error_msg]
        if not problems:
            self._update_status("✅ Tutti i file elaborati e salvati.")
            return

        self._update_status(f"Coda terminata: {len(problems)} file con problemi.")
        if self._ytdlp_retry_items and self._offer_ytdlp_update():
            return
        QMessageBox.warning(
            self, "Coda terminata con problemi",
            "\n\n".join(
                f"• {Path(it.file_path).name}\n{it.error_msg}" for it in problems))

    def _offer_ytdlp_update(self) -> bool:
        """Propone di aggiornare yt-dlp e riprovare i download falliti."""
        items = self._ytdlp_retry_items
        self._ytdlp_retry_items = []
        installed, latest = self._ytdlp_versions
        reply = QMessageBox.question(
            self,
            "Download YouTube falliti — aggiornamento disponibile",
            f"Download non riusciti: {len(items)}.\n\n"
            f"La versione di yt-dlp installata ({installed}) è obsoleta: "
            f"è disponibile la {latest}.\n\n"
            "Vuoi aggiornare yt-dlp ora e riprovare?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return False
        self._ytdlp_auto_retry_used.update(it.source_url or it.file_path for it in items)
        self.btn_start.setEnabled(False)
        self._ytdlp_update_worker = YtDlpUpdateWorker(self)
        self._ytdlp_update_worker.status.connect(self._update_status)
        self._ytdlp_update_worker.finished.connect(
            lambda ok, msg: self._on_ytdlp_updated(items, ok, msg))
        self._ytdlp_update_worker.start()
        return True

    def _on_ytdlp_updated(self, items: list[QueueItem], ok: bool, msg: str):
        self.btn_start.setEnabled(True)
        if not ok:
            self._update_status("Aggiornamento di yt-dlp non riuscito.")
            QMessageBox.warning(
                self, "Errore aggiornamento yt-dlp", f"Aggiornamento fallito:\n{msg}")
            return
        self._update_status(msg)
        for item in items:
            self.queue_panel.update_status(item, FileStatus.WAITING)
        if self.queue_panel.get_pending():
            self._start_queue()

    def _stop_transcription(self):
        self._is_running = False
        if self._worker and self._worker.isRunning():
            self._worker.abort()
        if self._yt_worker and self._yt_worker.isRunning():
            self._yt_worker.abort()
        self.queue_panel.reset_running_to_waiting()
        self._set_ui_running(False)
        self.live_panel.stop("Interrotta: il testo qui sotto è parziale e non è stato salvato.")
        self._update_status("Trascrizione interrotta.")

    def shutdown(self):
        """Interrompe in sicurezza eventuali thread attivi prima della chiusura."""
        self._is_running = False
        running = self._running_workers()
        for worker in running:
            if hasattr(worker, "abort"):
                worker.abort()
        for worker in running:
            worker.wait(3000)

    def _running_workers(self) -> list:
        return [
            w for w in self.findChildren(QThread) if w.isRunning()
        ]

    def has_running_workers(self) -> bool:
        return bool(self._running_workers())

    def _set_ui_running(self, running: bool):
        self.btn_start.setEnabled(not running)
        self.btn_stop.setEnabled(running)
        self.btn_add_yt.setEnabled(not running)

    def _update_status(self, msg: str):
        self.lbl_status.setText(msg)
        self.status_update.emit(msg)

    # ── Cookies ───────────────────────────────────────────────────────────

    def _browse_cookies(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Seleziona file cookies.txt",
            self._settings.cookies_file or "",
            "Cookies file (*.txt);;Tutti i file (*)",
        )
        if path:
            self._settings.cookies_file = path
            self.edit_cookies_path.setText(path)

    def _clear_cookies(self):
        self._settings.cookies_file = ""
        self.edit_cookies_path.clear()