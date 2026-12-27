"""
ui/settings_dialog.py
Dialog impostazioni generali dell'applicazione.
"""

from pathlib import Path
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QFormLayout, QHBoxLayout,
    QPushButton, QLabel, QLineEdit, QFileDialog,
    QComboBox, QGroupBox, QDialogButtonBox, QCheckBox,
    QMessageBox,
)

from config.settings import AppSettings
from core.transcriber import LANGUAGE_CODES, AVAILABLE_ENGINES, detect_cuda_available
from core.model_manager import AVAILABLE_MODELS
from core.ytdlp_updater import (
    get_installed_version, YtDlpCheckWorker, YtDlpUpdateWorker,
)


class SettingsDialog(QDialog):
    """Dialog impostazioni: cartelle, modello default, lingua default."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._settings = AppSettings()
        self._ytdlp_check_worker: YtDlpCheckWorker | None = None
        self._ytdlp_update_worker: YtDlpUpdateWorker | None = None
        self.setWindowTitle("Impostazioni")
        self.setMinimumWidth(560)
        self._build_ui()
        self._load()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(14)

        # ── Cartelle ──────────────────────────────────────────────────────
        folder_box = QGroupBox("📁  Cartelle")
        form = QFormLayout(folder_box)
        form.setSpacing(10)

        self.edit_output = self._dir_row(form, "Cartella output trascrizioni:")
        self.edit_models = self._dir_row(form, "Cartella modelli faster-whisper:")
        self.edit_temp   = self._dir_row(form, "Cartella temp YouTube:")
        layout.addWidget(folder_box)

        # ── Trascrizione ──────────────────────────────────────────────────
        tx_box = QGroupBox("🎙  Trascrizione")
        tx_form = QFormLayout(tx_box)
        tx_form.setSpacing(10)

        self.combo_engine = QComboBox()
        for key, label in AVAILABLE_ENGINES.items():
            self.combo_engine.addItem(label, key)
        tx_form.addRow("Motore default:", self.combo_engine)

        self.combo_model = QComboBox()
        self.combo_model.addItems(list(AVAILABLE_MODELS.keys()))
        tx_form.addRow("Modello default:", self.combo_model)

        self.combo_device = QComboBox()
        self.combo_device.addItem("Auto (GPU CUDA se disponibile)", "auto")
        self.combo_device.addItem("GPU (CUDA)", "cuda")
        self.combo_device.addItem("CPU", "cpu")
        tx_form.addRow("Dispositivo Whisper:", self.combo_device)

        if detect_cuda_available():
            self.lbl_cuda_status = QLabel("✅ GPU CUDA rilevata")
            self.lbl_cuda_status.setStyleSheet("color: #16a34a;")
        else:
            self.lbl_cuda_status = QLabel("ℹ️ Nessuna GPU CUDA — uso CPU")
            self.lbl_cuda_status.setStyleSheet("color: #6b738f;")
        tx_form.addRow("Stato hardware:", self.lbl_cuda_status)

        self.combo_lang = QComboBox()
        for display in LANGUAGE_CODES.keys():
            self.combo_lang.addItem(display)
        tx_form.addRow("Lingua default:", self.combo_lang)

        self.combo_live = QComboBox()
        for sec in (30, 45, 60):
            self.combo_live.addItem(f"Ogni {sec} secondi", sec)
        tx_form.addRow("Aggiorna testo in diretta:", self.combo_live)

        layout.addWidget(tx_box)

        # ── Gemini API ────────────────────────────────────────────────────
        gemini_box = QGroupBox("☁️  Gemini API")
        gemini_form = QFormLayout(gemini_box)
        gemini_form.setSpacing(10)

        key_row = QHBoxLayout()
        self.edit_gemini_key = QLineEdit()
        self.edit_gemini_key.setEchoMode(QLineEdit.Password)
        self.edit_gemini_key.setPlaceholderText(
            "Inserisci API key (o usa variabile GEMINI_API_KEY)")
        self.btn_toggle_gemini_key = QPushButton("👁")
        self.btn_toggle_gemini_key.setFixedWidth(34)
        self.btn_toggle_gemini_key.setObjectName("btn_flat")
        self.btn_toggle_gemini_key.setCheckable(True)
        self.btn_toggle_gemini_key.setToolTip("Mostra/nascondi API key")
        self.btn_toggle_gemini_key.toggled.connect(self._toggle_gemini_key_visibility)
        key_row.addWidget(self.edit_gemini_key)
        key_row.addWidget(self.btn_toggle_gemini_key)
        gemini_form.addRow("API Key:", key_row)

        self.combo_gemini_mode = QComboBox()
        self.combo_gemini_mode.addItem("Smart (punteggiatura e pulizia automatica)", "smart")
        self.combo_gemini_mode.addItem("Verbatim (trascrizione letterale)", "verbatim")
        gemini_form.addRow("Modalità:", self.combo_gemini_mode)

        layout.addWidget(gemini_box)

        # ── yt-dlp ────────────────────────────────────────────────────────
        ytdlp_box = QGroupBox("⬇️  yt-dlp (YouTube Downloader)")
        ytdlp_layout = QVBoxLayout(ytdlp_box)
        ytdlp_layout.setSpacing(8)

        ver_form = QFormLayout()
        ver_form.setSpacing(6)
        self.lbl_ytdlp_installed = QLabel(get_installed_version())
        self.lbl_ytdlp_status = QLabel("Non verificato")
        self.lbl_ytdlp_status.setStyleSheet("color: #6b738f;")
        ver_form.addRow("Versione installata:", self.lbl_ytdlp_installed)
        ver_form.addRow("Stato aggiornamenti:", self.lbl_ytdlp_status)
        ytdlp_layout.addLayout(ver_form)

        ytdlp_btn_row = QHBoxLayout()
        self.btn_ytdlp_check = QPushButton("🔍  Verifica aggiornamenti")
        self.btn_ytdlp_check.clicked.connect(self._check_ytdlp_version)
        self.btn_ytdlp_update = QPushButton("⬆️  Aggiorna yt-dlp")
        self.btn_ytdlp_update.clicked.connect(self._update_ytdlp)
        self.btn_ytdlp_update.setEnabled(False)
        ytdlp_btn_row.addWidget(self.btn_ytdlp_check)
        ytdlp_btn_row.addWidget(self.btn_ytdlp_update)
        ytdlp_btn_row.addStretch()
        ytdlp_layout.addLayout(ytdlp_btn_row)

        layout.addWidget(ytdlp_box)

        # ── Bottoni ───────────────────────────────────────────────────────
        btns = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._save_and_close)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _dir_row(self, form: QFormLayout, label: str) -> QLineEdit:
        row = QHBoxLayout()
        edit = QLineEdit()
        edit.setReadOnly(True)
        btn = QPushButton("📁")
        btn.setFixedWidth(34)
        btn.setObjectName("btn_flat")
        btn.clicked.connect(lambda _, e=edit: self._browse(e))
        row.addWidget(edit)
        row.addWidget(btn)
        form.addRow(label, row)
        return edit

    def _browse(self, edit: QLineEdit):
        path = QFileDialog.getExistingDirectory(
            self, "Seleziona cartella", edit.text() or "")
        if path:
            edit.setText(path)

    def _toggle_gemini_key_visibility(self, visible: bool):
        self.edit_gemini_key.setEchoMode(
            QLineEdit.Normal if visible else QLineEdit.Password
        )

    def _load(self):
        self.edit_output.setText(self._settings.output_dir)
        self.edit_models.setText(self._settings.model_dir)
        self.edit_temp.setText(self._settings.temp_dir)

        eng_idx = self.combo_engine.findData(self._settings.engine)
        if eng_idx >= 0:
            self.combo_engine.setCurrentIndex(eng_idx)

        model_idx = self.combo_model.findText(self._settings.default_model)
        if model_idx >= 0:
            self.combo_model.setCurrentIndex(model_idx)

        dev_idx = self.combo_device.findData(self._settings.whisper_device)
        if dev_idx >= 0:
            self.combo_device.setCurrentIndex(dev_idx)

        lang_idx = self.combo_lang.findText(self._settings.default_language)
        if lang_idx >= 0:
            self.combo_lang.setCurrentIndex(lang_idx)

        live_idx = self.combo_live.findData(self._settings.live_update_sec)
        if live_idx >= 0:
            self.combo_live.setCurrentIndex(live_idx)

        self.edit_gemini_key.setText(self._settings.gemini_api_key)

        gmode_idx = self.combo_gemini_mode.findData(self._settings.gemini_mode)
        if gmode_idx >= 0:
            self.combo_gemini_mode.setCurrentIndex(gmode_idx)

    def _save_and_close(self):
        self._settings.output_dir   = self.edit_output.text()
        self._settings.model_dir    = self.edit_models.text()
        self._settings.temp_dir     = self.edit_temp.text()
        self._settings.engine           = self.combo_engine.currentData() or self._settings.engine
        self._settings.default_model    = self.combo_model.currentText()
        self._settings.whisper_device   = self.combo_device.currentData() or "auto"
        self._settings.default_language = self.combo_lang.currentText()
        self._settings.live_update_sec  = self.combo_live.currentData() or 30
        self._settings.gemini_api_key   = self.edit_gemini_key.text().strip()
        self._settings.gemini_mode      = self.combo_gemini_mode.currentData() or "smart"
        self._settings.ensure_dirs()
        self.accept()

    # ── yt-dlp ────────────────────────────────────────────────────────────

    def _check_ytdlp_version(self):
        if self._ytdlp_check_worker and self._ytdlp_check_worker.isRunning():
            return
        self.btn_ytdlp_check.setEnabled(False)
        self.btn_ytdlp_update.setEnabled(False)
        self.lbl_ytdlp_status.setText("Verifica in corso...")
        self.lbl_ytdlp_status.setStyleSheet("color: #2a5cbf;")

        self._ytdlp_check_worker = YtDlpCheckWorker(self)
        self._ytdlp_check_worker.result.connect(self._on_ytdlp_check_result)
        self._ytdlp_check_worker.start()

    def _on_ytdlp_check_result(self, info: dict):
        self.btn_ytdlp_check.setEnabled(True)
        installed = info.get("installed", "sconosciuta")
        latest = info.get("latest")
        available = info.get("update_available", False)
        error = info.get("error")

        self.lbl_ytdlp_installed.setText(installed)

        if error or not latest:
            self.lbl_ytdlp_status.setText(f"Errore verifica: {error or 'risposta non valida'}")
            self.lbl_ytdlp_status.setStyleSheet("color: #c0392b;")
            self.btn_ytdlp_update.setEnabled(True)
        elif available:
            self.lbl_ytdlp_status.setText(f"Aggiornamento disponibile: {latest}")
            self.lbl_ytdlp_status.setStyleSheet("color: #d97706; font-weight: bold;")
            self.btn_ytdlp_update.setEnabled(True)
        else:
            self.lbl_ytdlp_status.setText(f"Aggiornato (ultima: {latest})")
            self.lbl_ytdlp_status.setStyleSheet("color: #16a34a;")
            self.btn_ytdlp_update.setEnabled(False)

    def _update_ytdlp(self):
        if self._ytdlp_update_worker and self._ytdlp_update_worker.isRunning():
            return
        self.btn_ytdlp_check.setEnabled(False)
        self.btn_ytdlp_update.setEnabled(False)
        self.lbl_ytdlp_status.setText("Aggiornamento in corso...")
        self.lbl_ytdlp_status.setStyleSheet("color: #2a5cbf;")

        self._ytdlp_update_worker = YtDlpUpdateWorker(self)
        self._ytdlp_update_worker.status.connect(self.lbl_ytdlp_status.setText)
        self._ytdlp_update_worker.finished.connect(self._on_ytdlp_update_finished)
        self._ytdlp_update_worker.start()

    def _on_ytdlp_update_finished(self, ok: bool, msg: str):
        self.btn_ytdlp_check.setEnabled(True)
        self.lbl_ytdlp_installed.setText(get_installed_version())
        if ok:
            self.lbl_ytdlp_status.setText("Aggiornato con successo")
            self.lbl_ytdlp_status.setStyleSheet("color: #16a34a;")
            self.btn_ytdlp_update.setEnabled(False)
            QMessageBox.information(self, "Aggiornamento yt-dlp", msg)
        else:
            self.lbl_ytdlp_status.setText("Aggiornamento fallito")
            self.lbl_ytdlp_status.setStyleSheet("color: #c0392b;")
            self.btn_ytdlp_update.setEnabled(True)
            QMessageBox.warning(
                self, "Errore aggiornamento yt-dlp",
                f"Impossibile aggiornare yt-dlp:\n{msg}",
            )
