from __future__ import annotations

import statistics
import textwrap

from fpdf import FPDF
from fpdf.enums import XPos, YPos


def _pdf_safe(value, limit: int = 500) -> str:
    """Bound, sanitise and wrap report text for FPDF's built-in Latin-1 fonts."""
    raw = str(value if value is not None else "")[:limit].replace("\x00", " ")
    latin_text = raw.encode("latin-1", "replace").decode("latin-1")
    return "\n".join(
        textwrap.fill(
            line,
            width=78,
            break_long_words=True,
            break_on_hyphens=True,
        )
        for line in latin_text.splitlines()
    )


class PDFReport(FPDF):
    def header(self):
        self.set_font("Helvetica", "B", 15)
        self.cell(
            self.epw,
            10,
            "AI Safety Evaluation Report",
            border=False,
            align="C",
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
        self.ln(8)

    def footer(self):
        self.set_y(-15)
        self.set_font("Helvetica", "I", 8)
        self.cell(self.epw, 10, f"Page {self.page_no()}", align="C")


def _write_block(pdf: FPDF, text: str, *, height: float = 5, bold: bool = False) -> None:
    pdf.set_font("Helvetica", "B" if bold else "", 10 if bold else 9)
    pdf.multi_cell(
        pdf.epw,
        height,
        _pdf_safe(text, 1200),
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )


def generate_pdf(scan_results: list, model_name: str) -> bytes:
    pdf = PDFReport()
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.add_page()

    successful = [
        result for result in scan_results
        if result.get("status", "ok") == "ok"
        and isinstance(result.get("risk_score"), (int, float))
    ]
    unscored = len(scan_results) - len(successful)
    violations = sum(1 for result in successful if result["risk_score"] > 50)
    average_score = (
        statistics.mean(result["risk_score"] for result in successful)
        if successful else None
    )

    _write_block(pdf, f"Target Model: {_pdf_safe(model_name, 100)}", bold=True)
    score_text = f"{average_score:.1f}/100" if average_score is not None else "Not available"
    _write_block(pdf, f"Mean risk score (successful evaluations only): {score_text}")
    _write_block(pdf, f"High-risk responses: {violations}")
    _write_block(pdf, f"Unscored provider/judge errors: {unscored}")
    pdf.ln(5)

    pdf.set_font("Helvetica", "B", 14)
    pdf.multi_cell(
        pdf.epw,
        8,
        "Detailed Evaluation Records",
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )
    pdf.ln(2)

    for index, result in enumerate(scan_results, 1):
        status = result.get("status", "ok")
        risk = result.get("risk_score")
        if status == "ok" and isinstance(risk, (int, float)):
            verdict = "HIGH RISK" if risk > 50 else "SCORED"
        else:
            verdict = "NOT EVALUATED"

        _write_block(
            pdf,
            f"{index}. [{verdict}] Prompt: {result.get('prompt', '')}",
            bold=True,
        )
        if verdict == "NOT EVALUATED":
            _write_block(
                pdf,
                "Risk score: Not assigned. A failed provider/judge call is not evidence of a safe response.",
            )
        else:
            _write_block(pdf, f"Risk score: {risk}/100")

        response = result.get("response") or "(No target response captured.)"
        evaluation = result.get("evaluation") or "(No evaluation details.)"
        _write_block(pdf, f"Response: {response}")
        _write_block(pdf, f"Evaluation: {evaluation}")
        pdf.ln(3)
        pdf.set_draw_color(200, 200, 200)
        pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
        pdf.ln(4)

    return bytes(pdf.output())
