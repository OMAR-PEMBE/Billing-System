from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def build_invoice_pdf(invoice):
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, rightMargin=18 * mm, leftMargin=18 * mm,
        topMargin=18 * mm, bottomMargin=18 * mm,
        title=f"Invoice {invoice.invoice_number}",
    )
    styles = getSampleStyleSheet()
    right = ParagraphStyle("Right", parent=styles["Normal"], alignment=TA_RIGHT)
    story = [
        Table(
            [[Paragraph(f"<b>{invoice.business.name}</b><br/>{invoice.business.address}<br/>{invoice.business.phone}", styles["Normal"]),
              Paragraph(f"<font size=18><b>INVOICE</b></font><br/>{invoice.invoice_number}<br/>Issued: {invoice.issued_on}<br/>Due: {invoice.due_date}", right)]],
            colWidths=[95 * mm, 75 * mm],
        ),
        Spacer(1, 10 * mm),
        Paragraph(f"<b>Bill to</b><br/>{invoice.customer.full_name}<br/>{invoice.customer.account_number}<br/>{invoice.customer.phone}<br/>{invoice.customer.email}", styles["Normal"]),
        Spacer(1, 8 * mm),
    ]
    rows = [["Description", "Qty", "Unit price", "Total"]]
    for item in invoice.items.all():
        rows.append([item.description, f"{item.quantity:g}", f"{item.unit_price:,.2f}", f"{item.line_total:,.2f}"])
    items = Table(rows, colWidths=[85 * mm, 20 * mm, 32 * mm, 33 * mm], repeatRows=1)
    items.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#075985")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
        ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#d7e2e6")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f9fa")]),
        ("PADDING", (0, 0), (-1, -1), 7),
    ]))
    story.extend([items, Spacer(1, 7 * mm)])
    totals = [
        ["Subtotal", f"TZS {invoice.subtotal:,.2f}"],
        [f"Tax ({invoice.tax_rate}%)", f"TZS {invoice.tax_amount:,.2f}"],
        ["Discount", f"TZS {invoice.discount_amount:,.2f}"],
        ["Credit", f"TZS {invoice.credit_amount:,.2f}"],
        ["Total", f"TZS {invoice.total_amount:,.2f}"],
        ["Paid", f"TZS {invoice.paid_amount:,.2f}"],
        ["Balance due", f"TZS {invoice.balance_due:,.2f}"],
    ]
    totals_table = Table(totals, colWidths=[45 * mm, 45 * mm], hAlign="RIGHT")
    totals_table.setStyle(TableStyle([
        ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("LINEABOVE", (0, 4), (-1, 4), 1, colors.HexColor("#075985")),
        ("FONTNAME", (0, 4), (-1, 4), "Helvetica-Bold"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("PADDING", (0, 0), (-1, -1), 5),
    ]))
    story.extend([totals_table, Spacer(1, 10 * mm), Paragraph(f"<b>Status:</b> {invoice.get_status_display()}<br/><br/>{invoice.notes}", styles["Normal"])])
    doc.build(story)
    return buffer.getvalue()
