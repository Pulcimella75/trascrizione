import os
import json
import datetime
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QTreeWidget, QTreeWidgetItem, QLabel, QProgressBar,
    QMessageBox, QHeaderView, QComboBox, QSpinBox, QSplitter,
    QFormLayout, QLineEdit, QTextEdit, QDateEdit, QGroupBox, QStackedWidget, QDialog
)
from PyQt5.QtCore import Qt, pyqtSignal, QDate, QThread
from PyQt5.QtGui import QColor, QFont

from config.settings import AppSettings
from core.database import PrayerDatabase
from core.logger import get_logger
from core.downloader import YouTubeDownloaderWorker
from core.cei_scraper import fetch_cei_text
from core.prayer_agent import PrayerAgentWorker
from ui.editor_panel import EditorDialog

HISTORY_FILE = "video_history.json"

class LibrarySyncWorker(QThread):
    """Sincronizza un intervallo di tempo specifico scaricando i dati da YouTube finché non completa il mese."""
    video_found = pyqtSignal(dict)
    finished = pyqtSignal()
    status = pyqtSignal(str)

    def __init__(self, target_month_range, settings):
        """target_month_range: (year, month)"""
        super().__init__()
        self.target_year, self.target_month = target_month_range
        self.settings = settings
        self._is_aborted = False

    def abort(self): self._is_aborted = True

    def run(self):
        self.status.emit(f"Sincronizzazione {self.target_month}/{self.target_year}...")
        
        import yt_dlp
        ydl_opts = {
            'quiet': True,
            'extract_flat': False,
            'playlistend': 500,
            'headers': { 'Accept-Language': 'it-IT,it;q=0.9' }
        }
        if self.settings.cookies_file and os.path.exists(self.settings.cookies_file):
            ydl_opts['cookiefile'] = self.settings.cookies_file

        url = "https://www.youtube.com/@santegidio/streams"
        
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            flat_opts = ydl_opts.copy()
            flat_opts['extract_flat'] = 'in_playlist'
            
            with yt_dlp.YoutubeDL(flat_opts) as ydl_flat:
                res = ydl_flat.extract_info(url, download=False)
                entries = res.get('entries', [])
                
            old_videos_count = 0
            for v in entries:
                if self._is_aborted: break
                
                v_id = v.get('id')
                try:
                    info = ydl.extract_info(f"https://www.youtube.com/watch?v={v_id}", download=False)
                    u_date = info.get('upload_date')
                    if u_date:
                        dt = datetime.datetime.strptime(u_date, "%Y%m%d")
                        
                        if dt.year == self.target_year and dt.month == self.target_month:
                            self.video_found.emit(info)
                        
                        if dt.year < self.target_year or (dt.year == self.target_year and dt.month < self.target_month):
                            old_videos_count += 1
                            if old_videos_count > 10:
                                self.status.emit("Raggiunto limite temporale. Stop.")
                                break
                        else:
                            old_videos_count = 0
                except Exception as e:
                    logger.warning(f"Errore sync video {v_id}: {e}")

        self.finished.emit()


logger = get_logger("SantEgidioTab")

class SantEgidioTab(QWidget):
    """
    Vista unificata per il Canale Sant'Egidio.
    Master: Lista video mensile
    Detail: Dettaglio del video (da elaborare o già elaborato)
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = AppSettings()
        self.db = PrayerDatabase(self.settings.db_path)
        self.library_data = self._load_library()
        self.sync_worker = None
        self.agent_worker = None
        
        self.current_video_info = None
        self.current_prayer_data = None
        
        self._build_ui()
        self._populate_full_tree()

    def _load_library(self):
        if os.path.exists(HISTORY_FILE):
            try:
                with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except: return {}
        return {}

    def _save_library(self):
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(self.library_data, f, indent=4, ensure_ascii=False)

    def _build_ui(self):
        main_layout = QVBoxLayout(self)

        # Header 
        header = QHBoxLayout()
        title = QLabel("Canale Preghiera Sant'Egidio")
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: #d32f2f;")
        header.addWidget(title)
        
        self.btn_sync_current = QPushButton("🔄 Aggiorna Mese Corrente")
        self.btn_sync_current.setStyleSheet("background-color: #2196F3; color: white; font-weight: bold; padding: 6px 12px; border-radius: 4px;")
        self.btn_sync_current.clicked.connect(self.sync_current_month)
        header.addWidget(self.btn_sync_current)
        header.addStretch()
        
        self.status_lbl = QLabel("Pronto.")
        header.addWidget(self.status_lbl)
        main_layout.addLayout(header)

        # Picker Row
        picker_row = QHBoxLayout()
        picker_row.addWidget(QLabel("Anno:"))
        self.spin_year = QSpinBox()
        now = datetime.datetime.now()
        self.spin_year.setRange(2015, now.year)
        self.spin_year.setValue(now.year)
        self.spin_year.setFixedWidth(70)
        picker_row.addWidget(self.spin_year)

        picker_row.addWidget(QLabel("Mese:"))
        self.combo_month_name = QComboBox()
        MONTH_NAMES = ["Gennaio","Febbraio","Marzo","Aprile","Maggio","Giugno",
                       "Luglio","Agosto","Settembre","Ottobre","Novembre","Dicembre"]
        for i, m in enumerate(MONTH_NAMES, 1):
            self.combo_month_name.addItem(m, i)
        self.combo_month_name.setCurrentIndex(now.month - 1)
        self.combo_month_name.setFixedWidth(120)
        picker_row.addWidget(self.combo_month_name)

        self.btn_sync_selected_month = QPushButton("🔄 Sincronizza Mese")
        self.btn_sync_selected_month.setStyleSheet("background-color: #455a64; color: white; font-weight: bold; padding: 6px 12px; border-radius: 4px;")
        self.btn_sync_selected_month.clicked.connect(self.sync_selected_month)
        picker_row.addWidget(self.btn_sync_selected_month)

        self.btn_run_agent_month = QPushButton("▶ Avvia Agente su Mese")
        self.btn_run_agent_month.setStyleSheet("background-color: #1a7340; color: white; font-weight: bold; padding: 6px 12px; border-radius: 4px;")
        self.btn_run_agent_month.clicked.connect(self.on_run_agent_on_month)
        picker_row.addWidget(self.btn_run_agent_month)
        picker_row.addStretch()
        main_layout.addLayout(picker_row)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        main_layout.addWidget(self.progress)

        # Splitter Master-Detail
        self.splitter = QSplitter(Qt.Horizontal)
        
        # --- MASTER ---
        master_widget = QWidget()
        master_layout = QVBoxLayout(master_widget)
        master_layout.setContentsMargins(0, 0, 0, 0)
        
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Mese / Titolo Video", "Data", "Stato"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setStyleSheet("QTreeWidget::item { padding: 5px; }")
        self.tree.itemSelectionChanged.connect(self._on_tree_selection)
        master_layout.addWidget(self.tree)
        
        # --- DETAIL ---
        self.detail_widget = QStackedWidget()
        
        # Pagina 0: Vuoto
        page_empty = QWidget()
        pe_layout = QVBoxLayout(page_empty)
        lbl_empty = QLabel("Seleziona un video dalla lista per vederne i dettagli.")
        lbl_empty.setAlignment(Qt.AlignCenter)
        lbl_empty.setStyleSheet("color: #666; font-size: 14px;")
        pe_layout.addWidget(lbl_empty)
        self.detail_widget.addWidget(page_empty)
        
        # Pagina 1: Da Elaborare
        page_pending = QWidget()
        pp_layout = QVBoxLayout(page_pending)
        self.lbl_pending_title = QLabel()
        self.lbl_pending_title.setWordWrap(True)
        self.lbl_pending_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #333;")
        self.lbl_pending_date = QLabel()
        
        self.btn_process_single = QPushButton("▶ Trascrivi e Analizza questo Video")
        self.btn_process_single.setStyleSheet("background-color: #2196F3; color: white; padding: 10px; font-size: 14px;")
        self.btn_process_single.clicked.connect(self._process_single_video)
        
        pp_layout.addWidget(self.lbl_pending_title)
        pp_layout.addWidget(self.lbl_pending_date)
        pp_layout.addStretch()
        pp_layout.addWidget(self.btn_process_single)
        pp_layout.addStretch()
        self.detail_widget.addWidget(page_pending)
        
        # Pagina 2: Elaborato (Form Preghiera)
        page_done = QWidget()
        pd_layout = QVBoxLayout(page_done)
        
        group_box = QGroupBox("Dettagli Preghiera")
        g_layout = QFormLayout(group_box)
        
        self.date_edit = QDateEdit()
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        self.combo_type = QComboBox()
        self.combo_type.addItems(["Lodi", "Vespri", "Compieta", "Ufficio delle Letture", "Meditazione", "Altro"])
        self.combo_type.setEditable(True)
        
        ref_layout = QHBoxLayout()
        self.le_scripture_ref = QLineEdit()
        self.btn_fetch_cei = QPushButton("📖 Cerca Testo")
        self.btn_fetch_cei.clicked.connect(self._on_fetch_cei)
        ref_layout.addWidget(self.le_scripture_ref)
        ref_layout.addWidget(self.btn_fetch_cei)
        
        self.te_scripture_text = QTextEdit()
        self.te_scripture_text.setMaximumHeight(80)
        self.le_author = QLineEdit()
        
        # Testo meditazione con bottone apri editor
        med_layout = QVBoxLayout()
        self.te_meditation = QTextEdit()
        self.btn_open_editor = QPushButton("✏️ Apri Editor Completo")
        self.btn_open_editor.clicked.connect(self._open_full_editor)
        med_layout.addWidget(self.btn_open_editor)
        med_layout.addWidget(self.te_meditation)
        
        g_layout.addRow("Data:", self.date_edit)
        g_layout.addRow("Tipo:", self.combo_type)
        g_layout.addRow("Riferimento:", ref_layout)
        g_layout.addRow("Testo Scrittura:", self.te_scripture_text)
        g_layout.addRow("Autore:", self.le_author)
        g_layout.addRow("Testo Meditazione:", med_layout)
        
        pd_layout.addWidget(group_box)
        
        btn_layout = QHBoxLayout()
        self.btn_delete = QPushButton("🗑 Elimina dal DB")
        self.btn_delete.setStyleSheet("color: #b71c1c;")
        self.btn_delete.clicked.connect(self._delete_prayer)
        
        self.btn_adjust = QPushButton("📏 Aggiusta Timing")
        self.btn_adjust.clicked.connect(self._adjust_meditation)
        
        self.btn_save = QPushButton("💾 Salva Modifiche")
        self.btn_save.setStyleSheet("font-weight: bold;")
        self.btn_save.clicked.connect(self._save_prayer)
        
        btn_layout.addWidget(self.btn_delete)
        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_adjust)
        btn_layout.addWidget(self.btn_save)
        
        pd_layout.addLayout(btn_layout)
        self.detail_widget.addWidget(page_done)
        
        self.splitter.addWidget(master_widget)
        self.splitter.addWidget(self.detail_widget)
        self.splitter.setSizes([450, 550])
        main_layout.addWidget(self.splitter)
        
        self.detail_widget.setCurrentIndex(0)

    # ── Mesi e Tree ──────────────────────────────────────────────────────
    def _populate_full_tree(self):
        self.tree.clear()
        self.month_items = {}

        month_keys = self._get_recent_month_keys(24)
        for year, month in month_keys:
            self._ensure_month_in_tree(year, month)

        for _, info in sorted(self.library_data.items(), key=lambda kv: kv[1].get('upload_date', ''), reverse=True):
            u_date = info.get('upload_date')
            if u_date:
                dt = datetime.datetime.strptime(u_date, "%Y%m%d")
                self._add_video_to_tree(info, dt)

        self._update_month_badges()

    def _ensure_month_in_tree(self, year, month):
        key = (year, month)
        if key in self.month_items:
            return self.month_items[key]
        m_item = QTreeWidgetItem(self.tree)
        m_item.setText(0, f"{self._get_month_name(month)} {year}")
        m_item.setText(2, "0 video")
        m_item.setFont(0, QFont("Segoe UI", 11, QFont.Bold))
        m_item.setBackground(0, QColor("#fef2f2"))
        m_item.setForeground(2, QColor("#6b738f"))
        self.month_items[key] = m_item
        return m_item

    def _add_video_to_tree(self, info, dt):
        key = (dt.year, dt.month)
        if key not in self.month_items:
            return

        title = info.get('title', '')
        title_low = title.lower()

        if not any(k in title_low for k in ["preghiera", "memoria", "liturgia", "veglia"]):
            return
        if any(k in title_low for k in ["prayer", "prière", "oração", "english", "français"]):
            return
        if self.settings.is_title_blacklisted(title):
            return

        parent = self.month_items[key]
        for i in range(parent.childCount()):
            child_data = parent.child(i).data(0, Qt.UserRole)
            if child_data and child_data.get('id') == info.get('id'):
                return

        v_item = QTreeWidgetItem(parent)
        v_item.setText(0, title)
        v_item.setText(1, dt.strftime("%d/%m/%Y"))
        v_item.setData(0, Qt.UserRole, info)

        self._update_video_status_ui(v_item, info)

    def _update_video_status_ui(self, v_item, info):
        v_id = info.get('id')
        url = f"https://www.youtube.com/watch?v={v_id}"
        is_downloaded = bool(YouTubeDownloaderWorker.check_if_downloaded(url, self.settings.temp_dir))
        is_processed = self.db.is_video_processed(v_id)

        if is_processed:
            v_item.setText(2, "✅ Trascritto")
            v_item.setForeground(2, QColor("#34a853"))
        elif is_downloaded:
            v_item.setText(2, "⬇️ Scaricato")
            v_item.setForeground(2, QColor("#2a5cbf"))
        else:
            v_item.setText(2, "⏳ Da fare")
            v_item.setForeground(2, QColor("#ea4335"))
            
        f = v_item.font(0)
        f.setBold(True)
        v_item.setFont(0, f)

    def _update_month_badges(self):
        for _, item in self.month_items.items():
            count = item.childCount()
            item.setText(2, "1 video" if count == 1 else f"{count} video")

    # ── Sincronizzazione ────────────────────────────────────────────────
    def sync_month(self, key):
        if self.sync_worker and self.sync_worker.isRunning():
            QMessageBox.warning(self, "Occupato", "Una sincronizzazione è già in corso.")
            return
            
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.sync_worker = LibrarySyncWorker(key, self.settings)
        self.sync_worker.video_found.connect(self._on_video_found)
        self.sync_worker.status.connect(self.status_lbl.setText)
        self.sync_worker.finished.connect(self._on_sync_finished)
        self.sync_worker.start()

    def _on_video_found(self, info):
        v_id = info.get('id')
        self.library_data[v_id] = info
        u_date = info.get('upload_date')
        if u_date:
            dt = datetime.datetime.strptime(u_date, "%Y%m%d")
            self._ensure_month_in_tree(dt.year, dt.month)
            self._add_video_to_tree(info, dt)
            self._update_month_badges()
        self._save_library()

    def sync_current_month(self):
        now = datetime.datetime.now()
        self.sync_month((now.year, now.month))

    def sync_selected_month(self):
        year = self.spin_year.value()
        month = self.combo_month_name.currentData()
        if month:
            self._ensure_month_in_tree(year, month)
            self.sync_month((year, month))

    def _on_sync_finished(self):
        self.progress.setVisible(False)
        self.status_lbl.setText("Sincronizzazione completata.")

    # ── Detail View ──────────────────────────────────────────────────────
    def _on_tree_selection(self):
        selected = self.tree.selectedItems()
        if not selected:
            self.detail_widget.setCurrentIndex(0)
            return
            
        item = selected[0]
        info = item.data(0, Qt.UserRole)
        if not info:
            self.detail_widget.setCurrentIndex(0)
            return
            
        self.current_video_info = info
        v_id = info.get('id')
        
        prayer = self.db.get_prayer_by_video_id(v_id)
        if prayer:
            # Video trascritto
            self.current_prayer_data = prayer
            self._load_prayer_details()
            self.detail_widget.setCurrentIndex(2)
        else:
            # Video da elaborare
            self.current_prayer_data = None
            title = info.get("title", "")
            date_str = item.text(1)
            self.lbl_pending_title.setText(title)
            self.lbl_pending_date.setText(f"Pubblicato: {date_str}")
            self.detail_widget.setCurrentIndex(1)

    # ── Gestione Preghiera (Detail Page 2) ──────────────────────────────
    def _load_prayer_details(self):
        prayer = self.current_prayer_data
        if not prayer: return
        self.date_edit.setDate(QDate.fromString(prayer["date"], "yyyy-MM-dd"))
        self.combo_type.setCurrentText(prayer.get("prayer_type", ""))
        self.le_scripture_ref.setText(prayer.get("scripture_ref", ""))
        self.te_scripture_text.setPlainText(prayer.get("scripture_text", ""))
        self.le_author.setText(prayer.get("meditation_author", ""))
        self.te_meditation.setPlainText(prayer.get("meditation_text", ""))
        self.btn_adjust.setEnabled(prayer.get("full_data_json") is not None)

    def _on_fetch_cei(self):
        reference = self.le_scripture_ref.text().strip()
        if not reference: return
        self.te_scripture_text.setHtml("<i>Ricerca in corso...</i>")
        self.btn_fetch_cei.setEnabled(False)
        try:
            text = fetch_cei_text(reference)
            self.te_scripture_text.setPlainText(text)
        except Exception as e:
            QMessageBox.critical(self, "Errore", f"Impossibile recuperare il testo:\n{e}")
        finally:
            self.btn_fetch_cei.setEnabled(True)

    def _save_prayer(self):
        if not self.current_prayer_data: return
        p_id = self.current_prayer_data.get("id")
        
        date_str = self.date_edit.date().toString("yyyy-MM-dd")
        p_type = self.combo_type.currentText().strip()
        ref = self.le_scripture_ref.text().strip()
        s_text = self.te_scripture_text.toPlainText().strip()
        author = self.le_author.text().strip()
        meditation = self.te_meditation.toPlainText().strip()
        
        try:
            self.db.update_prayer_details(p_id, date_str, p_type, ref, s_text, author, meditation)
            QMessageBox.information(self, "Salvato", "Modifiche salvate correttamente.")
        except Exception as e:
            QMessageBox.critical(self, "Errore Database", f"Impossibile salvare:\n{e}")

    def _delete_prayer(self):
        if not self.current_prayer_data: return
        p_id = self.current_prayer_data.get("id")
        if QMessageBox.question(self, "Conferma", "Eliminare questa trascrizione dal database?") == QMessageBox.Yes:
            self.db.delete_prayer(p_id)
            # Ricarica lo stato nel tree
            self._update_all_tree_states()
            self.detail_widget.setCurrentIndex(1) # torna alla vista "Da elaborare"

    def _adjust_meditation(self):
        if not self.current_prayer_data: return
        dialog = MeditationAdjustDialog(self.current_prayer_data, self)
        if dialog.exec_() == dialog.Accepted:
            new_start = dialog.start_spin.value()
            new_end = dialog.end_spin.value()
            new_text = dialog.get_meditation_text()
            
            p_id = self.current_prayer_data.get("id")
            self.db.update_prayer_bounds(p_id, new_start, new_end, new_text)
            self.te_meditation.setPlainText(new_text)
            self.current_prayer_data["meditation_text"] = new_text
            self.current_prayer_data["video_start"] = new_start
            self.current_prayer_data["video_end"] = new_end
            QMessageBox.information(self, "Successo", "Porzione meditazione aggiornata!")

    def _open_full_editor(self):
        text = self.te_meditation.toPlainText()
        dlg = EditorDialog(self, title="Editor Meditazione")
        dlg.set_text(text)
        dlg.exec_()
        # Non modifichiamo automaticamente il campo di testo per evitare sovrascritture involontarie
        # L'editor permette di salvare come txt/docx separatamente.

    # ── Agente ───────────────────────────────────────────────────────────
    def _process_single_video(self):
        if not self.current_video_info: return
        self._run_agent([self.current_video_info])

    def on_run_agent_on_month(self):
        year = self.spin_year.value()
        month = self.combo_month_name.currentData()
        month_name = f"{self._get_month_name(month)} {year}"

        m_item = self.month_items.get((year, month))
        videos = []
        if m_item:
            for i in range(m_item.childCount()):
                child = m_item.child(i)
                info = child.data(0, Qt.UserRole)
                if info:
                    if not self.db.is_video_processed(info.get('id', '')):
                        videos.append(info)

        if not videos:
            reply = QMessageBox.question(
                self, f"Nessun video — {month_name}",
                f"Non ci sono video da trascrivere per {month_name}.\nVuoi sincronizzare il mese?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes
            )
            if reply == QMessageBox.Yes:
                self.sync_month((year, month))
            return

        reply = QMessageBox.question(
            self, f"Avvia Agente",
            f"Verranno trascritti {len(videos)} video di {month_name}. Continuare?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes
        )
        if reply == QMessageBox.Yes:
            self._run_agent(videos)

    def _run_agent(self, video_list):
        if not video_list: return
            
        dlg = AgentLogDialog(self)
        self.agent_worker = PrayerAgentWorker(manual_videos=video_list, parent=self)
        
        self.agent_worker.status_message.connect(dlg.status_label.setText)
        self.agent_worker.log_message.connect(dlg.append_log)
        self.agent_worker.finished.connect(lambda c: self._on_agent_finished(dlg, c))
        self.agent_worker.error.connect(lambda e: self._on_agent_error(dlg, e))
        dlg.rejected.connect(self.agent_worker.abort)
        
        self.agent_worker.start()
        dlg.exec_()

    def _on_agent_finished(self, dlg, count):
        self._update_all_tree_states()
        if self.current_video_info:
            self._on_tree_selection() # Ricarica il dettaglio
        QMessageBox.information(self, "Agente", f"Elaborazione completata! Preghiere aggiunte: {count}")
        dlg.accept()

    def _on_agent_error(self, dlg, err):
        QMessageBox.critical(self, "Errore", err)
        dlg.reject()

    def _update_all_tree_states(self):
        for year, month in self.month_items.keys():
            m_item = self.month_items[(year, month)]
            for i in range(m_item.childCount()):
                child = m_item.child(i)
                info = child.data(0, Qt.UserRole)
                self._update_video_status_ui(child, info)

    # ── Utils ────────────────────────────────────────────────────────────
    def _get_month_name(self, n):
        return ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
                "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"][n-1]

    def _get_recent_month_keys(self, n):
        now = datetime.datetime.now()
        year = now.year
        month = now.month
        keys = []
        for _ in range(max(0, n)):
            keys.append((year, month))
            month -= 1
            if month == 0:
                month = 12
                year -= 1
        return keys


class AgentOptionsDialog(QDialog):
    """Dialog per impostare le opzioni dell'agente prima dell'avvio."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Opzioni Agente")
        self.setFixedWidth(300)
        
        layout = QVBoxLayout(self)
        
        form_layout = QFormLayout()
        self.spin_count = QSpinBox()
        self.spin_count.setRange(1, 100)
        self.spin_count.setValue(5)
        form_layout.addRow("Numero video da elaborare:", self.spin_count)
        
        layout.addLayout(form_layout)
        
        buttons = QHBoxLayout()
        self.btn_ok = QPushButton("Avvia")
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel = QPushButton("Annulla")
        self.btn_cancel.clicked.connect(self.reject)
        
        buttons.addStretch()
        buttons.addWidget(self.btn_cancel)
        buttons.addWidget(self.btn_ok)
        layout.addLayout(buttons)

    def get_count(self):
        return self.spin_count.value()


from PyQt5.QtWidgets import QPlainTextEdit
class AgentLogDialog(QDialog):
    """Finestra di log per l'attività dell'agente."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Agente di Trascrizione Preghiere")
        self.resize(600, 400)
        
        layout = QVBoxLayout(self)
        
        self.status_label = QLabel("Inizializzazione...")
        self.status_label.setStyleSheet("font-weight: bold; color: #2a5cbf;")
        layout.addWidget(self.status_label)
        
        self.log_area = QPlainTextEdit()
        self.log_area.setReadOnly(True)
        self.log_area.setPlaceholderText("I log dell'agente appariranno qui...")
        layout.addWidget(self.log_area)
        
        self.btn_close = QPushButton("Chiudi / Interrompi")
        self.btn_close.clicked.connect(self.reject)
        layout.addWidget(self.btn_close)

    def append_log(self, text):
        self.log_area.appendPlainText(text)
        self.log_area.verticalScrollBar().setValue(self.log_area.verticalScrollBar().maximum())


from PyQt5.QtWidgets import QDoubleSpinBox, QSlider
class MeditationAdjustDialog(QDialog):
    def __init__(self, prayer_data, parent=None):
        super().__init__(parent)
        self.prayer_data = prayer_data
        try:
            self.segments = json.loads(prayer_data["full_data_json"])
        except:
            self.segments = []
        
        # Mappa per trovare rapidamente i segmenti dai caratteri (indicativo)
        self.char_map = [] 
        
        self.setWindowTitle("📏 Aggiusta Porzione Meditazione")
        self.resize(1000, 700)
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        
        info = QLabel(f"<b>Istruzioni:</b> Trascina gli slider o <b>clicca col tasto destro</b> sulle parole del testo per fissare i punti!")
        info.setStyleSheet("color: #2a5cbf; padding: 5px; background: #eef2ff; border-radius: 4px;")
        layout.addWidget(info)
        
        # Transcript visualizer (INTERATTIVO)
        self.text_preview = QTextEdit()
        self.text_preview.setReadOnly(True)
        self.text_preview.setContextMenuPolicy(Qt.CustomContextMenu)
        self.text_preview.customContextMenuRequested.connect(self._show_context_menu)
        layout.addWidget(self.text_preview)
        
        # Controls
        controls = QGroupBox("Limiti Temporali (Secondi)")
        c_layout = QFormLayout(controls)
        
        max_time = 3600
        if self.segments:
            max_time = self.segments[-1]["end"]
            
        # Slider Inizio
        self.slider_start = QSlider(Qt.Horizontal)
        self.slider_start.setRange(0, int(max_time))
        self.slider_start.setValue(int(self.prayer_data.get("video_start", 0)))
        self.slider_start.valueChanged.connect(self._on_slider_start_changed)
        
        self.start_spin = QDoubleSpinBox()
        self.start_spin.setRange(0, max_time)
        self.start_spin.setValue(self.prayer_data.get("video_start", 0))
        self.start_spin.setSingleStep(1.0)
        self.start_spin.valueChanged.connect(self._on_spin_start_changed)
        
        # Slider Fine
        self.slider_end = QSlider(Qt.Horizontal)
        self.slider_end.setRange(0, int(max_time))
        self.slider_end.setValue(int(self.prayer_data.get("video_end", max_time)))
        self.slider_end.valueChanged.connect(self._on_slider_end_changed)

        self.end_spin = QDoubleSpinBox()
        self.end_spin.setRange(0, max_time)
        self.end_spin.setValue(self.prayer_data.get("video_end", max_time))
        self.end_spin.setSingleStep(1.0)
        self.end_spin.valueChanged.connect(self._on_spin_end_changed)
        
        c_layout.addRow("Inizio Meditazione:", self.slider_start)
        c_layout.addRow("", self.start_spin)
        c_layout.addRow("Fine Meditazione:", self.slider_end)
        c_layout.addRow("", self.end_spin)
        layout.addWidget(controls)
        
        btns = QHBoxLayout()
        btn_ok = QPushButton("Applica Modifiche")
        btn_ok.clicked.connect(self.accept)
        btn_cancel = QPushButton("Annulla")
        btn_cancel.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        layout.addLayout(btns)
        
        self._update_preview()

    def _on_slider_start_changed(self, val):
        self.start_spin.blockSignals(True)
        self.start_spin.setValue(float(val))
        self.start_spin.blockSignals(False)
        self._update_preview()

    def _on_spin_start_changed(self, val):
        self.slider_start.blockSignals(True)
        self.slider_start.setValue(int(val))
        self.slider_start.blockSignals(False)
        self._update_preview()

    def _on_slider_end_changed(self, val):
        self.end_spin.blockSignals(True)
        self.end_spin.setValue(float(val))
        self.end_spin.blockSignals(False)
        self._update_preview()

    def _on_spin_end_changed(self, val):
        self.slider_end.blockSignals(True)
        self.slider_end.setValue(int(val))
        self.slider_end.blockSignals(False)
        self._update_preview()

    def _update_preview(self):
        start = self.start_spin.value()
        end = self.end_spin.value()
        
        full_html = ""
        current_pos = 0
        self.char_map = []
        
        for i, s in enumerate(self.segments):
            text = s["text"]
            token = f"seg_{i}"
            
            color = "#64748b"
            bg = "transparent"
            weight = "normal"
            
            if s["start"] >= start and s["end"] <= end:
                color = "#166534"
                bg = "#dcfce7"
                weight = "bold"
            
            segment_html = f"<span id='{token}' style='background-color:{bg}; color:{color}; font-weight:{weight};'>{text}</span> "
            full_html += segment_html
        
        self.text_preview.setHtml(full_html)

    def _show_context_menu(self, pos):
        cursor = self.text_preview.cursorForPosition(pos)
        char_idx = cursor.position()
        
        plain_text = ""
        seg_indices = []
        for s in self.segments:
            start_idx = len(plain_text)
            plain_text += s["text"] + " "
            end_idx = len(plain_text)
            seg_indices.append((start_idx, end_idx, s))
            
        target_seg = None
        for start, end, s in seg_indices:
            if start <= char_idx <= end:
                target_seg = s
                break
                
        if not target_seg: return

        from PyQt5.QtWidgets import QMenu
        menu = QMenu(self)
        act_start = menu.addAction(f"Inizia qui ({int(target_seg['start'])}s)")
        act_end = menu.addAction(f"Finisci qui ({int(target_seg['end'])}s)")
        
        action = menu.exec_(self.text_preview.mapToGlobal(pos))
        if action == act_start:
            self.start_spin.setValue(target_seg["start"])
        elif action == act_end:
            self.end_spin.setValue(target_seg["end"])

    def get_meditation_text(self):
        start = self.start_spin.value()
        end = self.end_spin.value()
        pieces = [s["text"] for s in self.segments if s["start"] >= start and s["end"] <= end]
        return " ".join(pieces).strip()
