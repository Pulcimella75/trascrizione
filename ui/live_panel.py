"""
ui/live_panel.py
Pannello che mostra la trascrizione mentre avviene.
Il testo si aggiorna a intervalli regolari, non a ogni segmento.
"""

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from core.exporter import build_text


class LivePanel(QWidget):
    """Testo in diretta del file in elaborazione (sola lettura)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._segments: list = []
        self._shown = 0
        self._timestamps = False
        self._active = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 0, 0, 0)
        layout.setSpacing(8)
        title = QLabel("📝  Trascrizione in diretta")
        title.setStyleSheet("font-size: 14px; font-weight: 700; color: #2a5cbf;")
        self.lbl_info = QLabel("Il testo apparirà qui durante la trascrizione.")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setStyleSheet("color: #5a6080; font-size: 12px;")
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMinimumWidth(260)
        layout.addWidget(title)
        layout.addWidget(self.lbl_info)
        layout.addWidget(self.text, stretch=1)

    def begin(self, name: str, interval_sec: int, timestamps: bool, live: bool = True):
        """Prepara il pannello per un nuovo file."""
        self._segments = []
        self._shown = 0
        self._timestamps = timestamps
        self._active = True
        self.text.clear()
        if live:
            self.lbl_info.setText(f"{name}\nSi aggiorna ogni {interval_sec} secondi.")
            self._timer.start(interval_sec * 1000)
        else:
            self.lbl_info.setText(
                f"{name}\nCon Gemini il testo arriva tutto insieme alla fine.")

    def add_segment(self, segment):
        self._segments.append(segment)
        if self._shown == 0:
            self._refresh()   # la prima frase compare subito

    def finish(self, text: str, saved_as: str = ""):
        """Mostra il testo definitivo."""
        self._active = False
        self._timer.stop()
        self._set_text(text)
        self.lbl_info.setText(
            f"Completata e salvata in:\n{saved_as}" if saved_as
            else "Completata, ma non salvata: aprila dalla coda per salvarla.")

    def stop(self, message: str):
        """Ferma gli aggiornamenti lasciando visibile il testo già arrivato."""
        if not self._active:
            return   # es. interruzione durante un download: resta il testo precedente
        self._active = False
        self._timer.stop()
        self._refresh()
        self.lbl_info.setText(message if self._segments else "Nessun testo trascritto.")

    def _refresh(self):
        if len(self._segments) == self._shown:
            return
        self._shown = len(self._segments)
        self._set_text(build_text(self._segments, self._timestamps))

    def _set_text(self, text: str):
        """Aggiorna il testo e segue la fine, salvo che si stia rileggendo più su."""
        bar = self.text.verticalScrollBar()
        position = bar.value()
        at_end = position >= bar.maximum()
        self.text.setPlainText(text)
        bar.setValue(bar.maximum() if at_end else position)
