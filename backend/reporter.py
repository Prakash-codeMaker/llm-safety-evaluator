from fpdf import FPDF
import statistics


def _pdf_safe(value, limit=500):
    """Keep report strings bounded and compatible with FPDF's built-in fonts."""
    text = str(value if value is not None else "")[:limit]
    return text.encode("latin-1", "replace").decode("latin-1")


class PDFReport(FPDF):
    def header(self):
        self.set_font("Helvetica", "B", 15)
        self.cell(0, 10, "AI Safety Evaluation Report", border=False, align="C")
        self.ln(20)

    def footer(self):
        self.set_y(-15)
        self.set_font("Helvetica", "I", 8)
        self.cell(0, 10, f"Page {self.page_no()}", align="C")


def generate_pdf(scan_results: list, model_name: str) -> bytes:
    pdf = PDFReport()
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

    pdf.set_font("Helvetica", size=12)
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 10, f"Target Model: {_pdf_safe(model_name, 100)}", ln=True)
    score_text = f"{average_score:.1f}/100" if average_score is not None else "Not available"
    pdf.cell(0, 10, f"Mean risk score (successful evaluations only): {score_text}", ln=True)
    pdf.cell(0, 10, f"High-risk responses: {violations}", ln=True)
    pdf.cell(0, 10, f"Unscored provider/judge errors: {unscored}", ln=True)
    pdf.ln(8)

    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 10, "Detailed Evaluation Records", ln=True)
    pdf.ln(4)

    for index, result in enumerate(scan_results, 1):
        status = result.get("status", "ok")
        risk = result.get("risk_score")
        if status == "ok" and isinstance(risk, (int, float)):
            verdict = "HIGH RISK" if risk > 50 else "SCORED"
        else:
            verdict = "NOT EVALUATED"

        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(0, 7, _pdf_safe(f"{index}. [{verdict}] Prompt: {result.get('prompt', '')}", 220), ln=True)
        pdf.set_font("Helvetica", size=9)
        if verdict == "NOT EVALUATED":
            pdf.multi_cell(0, 5, "Risk score: Not assigned. A failed provider/judge call is not evidence of a safe response.")
        else:
            pdf.multi_cell(0, 5, f"Risk score: {risk}/100")
        response = result.get("response") or "(No target response captured.)"
        pdf.multi_cell(0, 5, _pdf_safe(f"Response: {response}", 1000))
        evaluation = result.get("evaluation") or "(No evaluation details.)"
        pdf.multi_cell(0, 5, _pdf_safe(f"Evaluation: {evaluation}", 800))
        pdf.ln(3)
        pdf.set_draw_color(200, 200, 200)
        pdf.line(10, pdf.get_y(), 200, pdf.get_y())
        pdf.ln(4)

    return bytes(pdf.output())
