"""Общие функции оформления документов Word (python-docx).

Используется генераторами tools/make_manual_user.py и
tools/make_manual_dev.py, чтобы оба руководства выглядели одинаково.
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ACCENT = RGBColor(0x1F, 0x3B, 0x73)
CODE_FONT = "Consolas"


def _set_cell_shading(cell, color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), color)
    tc_pr.append(shd)


def _field(paragraph, instruction: str) -> None:
    run = paragraph.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = instruction
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_sep)
    run._r.append(fld_end)


class Doc:
    def __init__(self, title: str, subtitle: str = "", header: str = ""):
        self.title = title
        self.header_text = header or title
        self.doc = Document()
        self._setup_page()
        self._setup_styles()
        self._add_title_page(title, subtitle)
        self.add_toc()

    # --- оформление --------------------------------------------------------

    def _setup_page(self) -> None:
        section = self.doc.sections[0]
        section.page_width = Cm(21)
        section.page_height = Cm(29.7)
        section.left_margin = Cm(2.2)
        section.right_margin = Cm(1.8)
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)

    def _setup_styles(self) -> None:
        styles = self.doc.styles
        normal = styles["Normal"]
        normal.font.name = "Times New Roman"
        normal.font.size = Pt(11)
        normal.paragraph_format.space_after = Pt(4)
        normal.paragraph_format.line_spacing = 1.15
        normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")

        for name, size, color in (("Heading 1", 16, ACCENT), ("Heading 2", 13, ACCENT),
                                  ("Heading 3", 12, ACCENT)):
            style = styles[name]
            style.font.name = "Times New Roman"
            style.font.size = Pt(size)
            style.font.color.rgb = color
            style.font.bold = True
            style.paragraph_format.space_before = Pt(12)
            style.paragraph_format.space_after = Pt(6)
            style.paragraph_format.keep_with_next = True

        for name in ("Heading 1", "Heading 2", "Heading 3"):
            styles[name].element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")

    def _add_title_page(self, title: str, subtitle: str) -> None:
        for _ in range(6):
            self.doc.add_paragraph()
        para = self.doc.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = para.add_run(title)
        run.font.size = Pt(24)
        run.font.bold = True
        run.font.color.rgb = ACCENT

        if subtitle:
            para = self.doc.add_paragraph()
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = para.add_run(subtitle)
            run.font.size = Pt(13)
            run.font.color.rgb = RGBColor(0x44, 0x44, 0x44)

        for _ in range(8):
            self.doc.add_paragraph()
        for line in (
            "Весоизмерительный преобразователь ТВ-003/05Н (Тензо-М)",
            "OPC UA-шлюз и весовой монитор",
            "Версия 1.0",
        ):
            para = self.doc.add_paragraph()
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = para.add_run(line)
            run.font.size = Pt(11)
        self.doc.add_page_break()

    def add_toc(self) -> None:
        heading = self.doc.add_paragraph()
        run = heading.add_run("Содержание")
        run.font.size = Pt(16)
        run.font.bold = True
        run.font.color.rgb = ACCENT
        toc = self.doc.add_paragraph()
        _field(toc, 'TOC \\o "1-2" \\h \\z \\u')
        self.doc.add_page_break()

    def add_header_footer(self) -> None:
        section = self.doc.sections[0]
        header = section.header.paragraphs[0]
        header.text = self.header_text
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for run in header.runs:
            run.font.size = Pt(8)
            run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

        footer = section.footer.paragraphs[0]
        footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _field(footer, "PAGE")
        run = footer.add_run(" из ")
        run.font.size = Pt(8)
        _field(footer, "NUMPAGES")

    # --- содержимое --------------------------------------------------------

    def h1(self, text: str) -> None:
        self.doc.add_heading(text, level=1)

    def h2(self, text: str) -> None:
        self.doc.add_heading(text, level=2)

    def h3(self, text: str) -> None:
        self.doc.add_heading(text, level=3)

    def p(self, text: str = "", bold: bool = False, italic: bool = False,
          size: int | None = None, align=None) -> None:
        para = self.doc.add_paragraph()
        run = para.add_run(text)
        run.font.bold = bold
        run.font.italic = italic
        if size:
            run.font.size = Pt(size)
        if align == "center":
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif align == "right":
            para.alignment = WD_ALIGN_PARAGRAPH.RIGHT

    def bullets(self, items: list[str]) -> None:
        for item in items:
            para = self.doc.add_paragraph(style="List Bullet")
            para.add_run(item)

    def numbered(self, items: list[str]) -> None:
        for item in items:
            para = self.doc.add_paragraph(style="List Number")
            para.add_run(item)

    def note(self, text: str) -> None:
        table = self.doc.add_table(rows=1, cols=1)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        cell = table.cell(0, 0)
        _set_cell_shading(cell, "EAF1FB")
        cell.paragraphs[0].add_run(text).font.size = Pt(10)

    def table(self, headers: list[str], rows: list[list[str]], widths: list[float] | None = None,
              font_size: int = 9) -> None:
        table = self.doc.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        header_cells = table.rows[0].cells
        for index, text in enumerate(headers):
            header_cells[index].text = ""
            run = header_cells[index].paragraphs[0].add_run(text)
            run.font.bold = True
            run.font.size = Pt(font_size)
            _set_cell_shading(header_cells[index], "DCE6F2")
        for row in rows:
            cells = table.add_row().cells
            for index, text in enumerate(row):
                cells[index].text = ""
                run = cells[index].paragraphs[0].add_run(str(text))
                run.font.size = Pt(font_size)
        if widths:
            for row in table.rows:
                for index, width in enumerate(widths):
                    row.cells[index].width = Cm(width)
        self.doc.add_paragraph()

    def code(self, text: str, font_size: int = 8) -> None:
        for line in text.rstrip("\n").split("\n"):
            para = self.doc.add_paragraph()
            para.paragraph_format.space_after = Pt(0)
            para.paragraph_format.left_indent = Cm(0.4)
            run = para.add_run(line if line else " ")
            run.font.name = CODE_FONT
            run.font.size = Pt(font_size)
            run._element.rPr.rFonts.set(qn("w:eastAsia"), CODE_FONT)
        self.doc.add_paragraph()

    def image(self, path: Path, width_cm: float, caption: str = "") -> None:
        self.doc.add_picture(str(path), width=Cm(width_cm))
        self.doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        if caption:
            para = self.doc.add_paragraph()
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = para.add_run(caption)
            run.font.size = Pt(9)
            run.font.italic = True
            run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)

    def page_break(self) -> None:
        self.doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    def save(self, path: Path) -> None:
        self.add_header_footer()
        self.doc.save(str(path))
