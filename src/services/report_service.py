"""Typeset a report as a PDF with the bundled fonts and no external tools."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import unicodedata

from fpdf import FPDF
from fpdf.fonts import FontFace

FONTS = Path(__file__).resolve().parents[1] / "static" / "fonts"
INK, MUTED, RULE, PEN = (23, 48, 59), (85, 105, 111), (201, 213, 212), (181, 19, 95)


class _Report(FPDF):
    def footer(self) -> None:
        self.set_y(-14)
        self.set_font("Sans", "", 8)
        self.set_text_color(*MUTED)
        self.cell(0, 5, f"Noevra research report    {self.page_no()}/{{nb}}", align="C")


class ReportService:
    def markdown_to_pdf(self, markdown_text: str) -> bytes:
        pdf = _Report()
        for style, weight in (("", 400), ("B", 650)):
            pdf.add_font(
                "Serif",
                style,
                FONTS / "Newsreader.ttf",
                variations={"wght": weight, "opsz": 12},
            )
            pdf.add_font(
                "Serif",
                style + "I",
                FONTS / "Newsreader-Italic.ttf",
                variations={"wght": weight, "opsz": 12},
            )
            pdf.add_font("Sans", style, FONTS / "Manrope.ttf", variations={"wght": weight})
        pdf.set_fallback_fonts(["Sans"], exact_match=False)
        pdf.set_margins(24, 22, 24)
        pdf.set_auto_page_break(auto=True, margin=22)
        pdf.add_page()

        lines = self._printable(markdown_text, pdf).split("\n")
        index, first_heading = 0, True
        while index < len(lines):
            line = lines[index].strip()
            index += 1
            if not line:
                continue
            heading = re.match(r"^(#{1,6})\s+(.*)", line)
            if line.startswith("|") and index < len(lines) and self._is_rule(lines[index]):
                rows = [self._cells(line)]
                index += 1
                while index < len(lines) and lines[index].strip().startswith("|"):
                    rows.append(self._cells(lines[index]))
                    index += 1
                self._table(pdf, rows)
            elif heading:
                level = 1 if first_heading else max(2, len(heading.group(1)))
                self._heading(pdf, self._plain(heading.group(2)), level)
                first_heading = False
            elif line.startswith(">"):
                pdf.set_font("Serif", "I", 10.5)
                self._block(pdf, line.lstrip("> "), indent=7, color=MUTED)
            elif re.match(r"^(?:[-*+]|\d+[.)])\s+", line):
                marker, text = re.match(r"^([-*+]|\d+[.)])\s+(.*)", line).groups()
                pdf.set_font("Serif", "", 11)
                pdf.set_text_color(*INK)
                pdf.set_x(pdf.l_margin + 1)
                pdf.cell(6, 5.6, "•" if marker in "-*+" else marker)
                self._block(pdf, text, indent=7, gap=1.2)
            elif re.fullmatch(r"[-*_]{3,}|```.*", line):
                pdf.ln(2)
            else:
                pdf.set_font("Serif", "", 11)
                self._block(pdf, line)

        pdf.ln(4)
        pdf.set_font("Sans", "", 8)
        pdf.set_text_color(*MUTED)
        stamp = datetime.now(timezone.utc).strftime("%d %B %Y, %H:%M UTC")
        pdf.multi_cell(
            0, 4.5, f"Generated {stamp}. Check the original sources before relying on a finding."
        )
        return bytes(pdf.output())

    def _heading(self, pdf: FPDF, text: str, level: int) -> None:
        size, before = {1: (19, 0), 2: (13, 5)}.get(level, (11, 3))
        # Never leave a heading alone at the foot of a page.
        if pdf.will_page_break(before + 22):
            pdf.add_page()
        pdf.ln(before)
        pdf.set_font("Sans", "B", size)
        pdf.set_text_color(*INK)
        pdf.multi_cell(0, size * 0.48, text, align="L", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(5 if level == 1 else 2)

    def _block(self, pdf: FPDF, text: str, indent=0, gap=2.6, color=INK) -> None:
        pdf.set_text_color(*color)
        pdf.set_x(pdf.l_margin + indent)
        pdf.multi_cell(
            pdf.epw - indent,
            5.6,
            self._inline(text),
            align="L",
            markdown=True,
            new_x="LMARGIN",
            new_y="NEXT",
        )
        pdf.ln(gap)

    def _table(self, pdf: FPDF, rows: list[list[str]]) -> None:
        width = max(map(len, rows))
        pdf.ln(1)
        pdf.set_font("Sans", "", 8 if width > 4 else 8.5)
        pdf.set_text_color(*INK)
        pdf.set_draw_color(*RULE)
        with pdf.table(
            borders_layout="HORIZONTAL_LINES",
            headings_style=FontFace(emphasis="BOLD", color=INK),
            line_height=4.6,
            padding=1.2,
            text_align="LEFT",
        ) as table:
            for row in rows:
                cells = table.row()
                for value in (row + [""] * width)[:width]:
                    cells.cell(self._plain(value))
        pdf.ln(4)

    @staticmethod
    def _is_rule(line: str) -> bool:
        return bool(re.fullmatch(r"\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*", line))

    @staticmethod
    def _cells(line: str) -> list[str]:
        cells = re.split(r"(?<!\\)\|", line.strip().strip("|"))
        return [cell.replace("\\|", "|").strip() for cell in cells]

    @staticmethod
    def _links(text: str) -> str:
        return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", text)

    def _plain(self, text: str) -> str:
        text = re.sub(r"(\*{1,3}|`)(\S(?:.*?\S)?)\1", r"\2", self._links(text))
        return re.sub(r"\\([^\w\s])", r"\1", re.sub(r"<br\s*/?>", "\n", text))

    def _inline(self, text: str) -> str:
        """Translate Markdown emphasis to fpdf2's dialect, keeping literal characters."""
        text = re.sub(r"\\([^\w\s])", r"\1", self._links(text))
        text = re.sub(r"(__|--|~~)", lambda m: "\\" + m.group(), text)
        text = re.sub(r"`([^`]+)`", r"\1", text)
        return re.sub(r"(?<![*\w])\*(?![*\s])([^*]+?)(?<!\s)\*(?!\*)", r"__\1__", text)

    @staticmethod
    def _printable(text: str, pdf: FPDF) -> str:
        """Spell out symbols neither typeface can draw instead of dropping them."""
        glyphs = set()
        for font in pdf.fonts.values():
            glyphs |= set(getattr(font, "cmap", {}))

        def script(match: re.Match, marker: str) -> str:
            run = match.group()
            if all(ord(char) in glyphs for char in run):
                return run
            return f"{marker}({unicodedata.normalize('NFKC', run).replace('−', '-')})"

        text = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+", lambda m: script(m, "^"), text)
        text = re.sub(r"[₀₁₂₃₄₅₆₇₈₉₊₋]+", lambda m: script(m, "_"), text)
        text = text.translate({0x2011: "-", 0x2010: "-", 0x00AD: None, 0x200B: None})
        missing = {
            ord(char): " "
            if char.isspace()
            else "[" + unicodedata.name(char, f"U+{ord(char):04X}").lower() + "]"
            for char in set(text)
            if ord(char) not in glyphs and char not in "\r\n\t"
        }
        return text.translate(missing)
