"""
core/exporter.py
Esportazione del testo trascritto in TXT, SRT e DOCX.
"""

import os
from pathlib import Path

# Un silenzio così lungo fra due segmenti apre un nuovo paragrafo
PARAGRAPH_PAUSE_SEC = 1.5
# Oltre questa lunghezza il paragrafo si chiude alla prima fine frase
PARAGRAPH_MAX_CHARS = 700


def _clock(seconds: float) -> str:
    s = int(seconds)
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60:02d}:{s % 60:02d}"


def build_text(segments: list, timestamps: bool = False) -> str:
    """Unisce i segmenti in paragrafi, con minutaggio iniziale opzionale."""
    paragraphs = []   # [inizio, testo]
    prev_end = None
    for seg in segments:
        if not seg.text:
            continue
        current = paragraphs[-1][1] if paragraphs else ""
        new_paragraph = (
            prev_end is None
            or seg.start - prev_end >= PARAGRAPH_PAUSE_SEC
            or (len(current) >= PARAGRAPH_MAX_CHARS and current.endswith((".", "?", "!", "…")))
        )
        if new_paragraph:
            paragraphs.append([seg.start, seg.text])
        else:
            paragraphs[-1][1] = f"{current} {seg.text}"
        prev_end = seg.end
    return "\n\n".join(
        f"[{_clock(start)}] {text}" if timestamps else text
        for start, text in paragraphs)


def build_srt(segments: list) -> str:
    """Crea i sottotitoli in formato SRT."""
    def stamp(seconds: float) -> str:
        ms = round(seconds * 1000)
        return (f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:"
                f"{ms // 1000 % 60:02d},{ms % 1000:03d}")

    return "\n".join(
        f"{i}\n{stamp(seg.start)} --> {stamp(seg.end)}\n{seg.text}\n"
        for i, seg in enumerate((s for s in segments if s.text), start=1))


def save_transcription(text: str, timed_segments: list, output_dir: str, stem: str) -> str:
    """
    Salva il testo in TXT e, se ci sono segmenti con i tempi, anche in SRT.
    Non sovrascrive mai file esistenti. Restituisce il percorso del TXT.
    """
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    name, n = stem, 1
    while (folder / f"{name}.txt").exists() or (folder / f"{name}.srt").exists():
        n += 1
        name = f"{stem} ({n})"
    txt_path = folder / f"{name}.txt"
    txt_path.write_text(text, encoding="utf-8")
    if timed_segments:
        (folder / f"{name}.srt").write_text(build_srt(timed_segments), encoding="utf-8")
    return str(txt_path)


def export_txt(html_text: str, output_path: str) -> str:
    """
    Salva il testo in formato TXT (testo semplice, senza tag HTML).
    Restituisce il percorso del file salvato.
    """
    from PyQt5.QtGui import QTextDocument
    doc = QTextDocument()
    doc.setHtml(html_text)
    plain_text = doc.toPlainText()

    output_path = _ensure_extension(output_path, ".txt")
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(plain_text)
    return output_path


def export_docx(html_text: str, output_path: str) -> str:
    """
    Salva il testo in formato DOCX preservando la formattazione
    (grassetto, corsivo, sottolineato, allineamento, dimensione font).
    Restituisce il percorso del file salvato.
    """
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from PyQt5.QtGui import QTextDocument, QTextBlock, QTextCharFormat, QTextBlockFormat
    from PyQt5.QtCore import Qt

    qt_doc = QTextDocument()
    qt_doc.setHtml(html_text)

    word_doc = Document()
    # Margini ridotti per un look più pulito
    for section in word_doc.sections:
        section.top_margin = _cm(2)
        section.bottom_margin = _cm(2)
        section.left_margin = _cm(2.5)
        section.right_margin = _cm(2.5)

    block = qt_doc.begin()
    while block.isValid():
        block_fmt: QTextBlockFormat = block.blockFormat()
        paragraph = word_doc.add_paragraph()

        # Allineamento
        alignment = block_fmt.alignment()
        if alignment & Qt.AlignRight:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        elif alignment & Qt.AlignHCenter:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif alignment & Qt.AlignJustify:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        else:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT

        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            if fragment.isValid():
                char_fmt: QTextCharFormat = fragment.charFormat()
                text = fragment.text()
                if not text:
                    it += 1
                    continue

                run = paragraph.add_run(text)

                # Grassetto
                run.bold = char_fmt.fontWeight() >= 700
                # Corsivo
                run.italic = char_fmt.fontItalic()
                # Sottolineato
                run.underline = char_fmt.fontUnderline()

                # Dimensione font
                font_size = char_fmt.fontPointSize()
                if font_size > 0:
                    run.font.size = Pt(font_size)

                # Colore testo (ignora nero/default)
                color = char_fmt.foreground().color()
                if color.isValid() and color.name() not in ("#000000", "#000", ""):
                    run.font.color.rgb = RGBColor(color.red(), color.green(), color.blue())

            it += 1

        block = block.next()

    output_path = _ensure_extension(output_path, ".docx")
    word_doc.save(output_path)
    return output_path


def _ensure_extension(path: str, ext: str) -> str:
    p = Path(path)
    if p.suffix.lower() != ext:
        p = p.with_suffix(ext)
    return str(p)


def _cm(value: float):
    from docx.shared import Cm
    return Cm(value)
