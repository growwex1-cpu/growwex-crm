"""Invoice PDF, following the Growwex template supplied by the owner (A4, navy and gold, no gradients)."""
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

NAVY, GOLD, TEAL = colors.HexColor("#17243d"), colors.HexColor("#d9ae63"), colors.HexColor("#0f7a63")
MUTED, LINE, CREAM = colors.HexColor("#6b7280"), colors.HexColor("#e2e5ea"), colors.HexColor("#faf6ec")
BASE = Path(settings.BASE_DIR) / "static"
BLANK = "________________"
NOT_REGISTERED = "Growwex is currently not registered under GST. GST is not charged on this invoice."


def _fonts():
    if "GwxInter" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("GwxInter", str(BASE / "fonts" / "Inter-Regular.ttf")))
        pdfmetrics.registerFont(TTFont("GwxInter-Bold", str(BASE / "fonts" / "Inter-Bold.ttf")))
        pdfmetrics.registerFontFamily("GwxInter", normal="GwxInter", bold="GwxInter-Bold", italic="GwxInter", boldItalic="GwxInter-Bold")


def inr(value):
    """Indian digit grouping: 1234567.5 -> ₹12,34,567.50"""
    sign = "-" if value < 0 else ""
    whole, frac = f"{abs(value):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{sign}₹{','.join(groups + [tail])}.{frac}"


ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen "
        "Nineteen").split()
TENS = ["", ""] + "Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _words(n):
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + (" " + ONES[n % 10] if n % 10 else "")
    for size, name in ((10_000_000, "Crore"), (100_000, "Lakh"), (1000, "Thousand"), (100, "Hundred")):
        if n >= size:
            return _words(n // size) + " " + name + (" " + _words(n % size) if n % size else "")


def amount_in_words(value):
    rupees, paise = divmod(int(value * 100), 100)
    return f"Rupees {_words(rupees)}" + (f" and {_words(paise)} Paise" if paise else "") + " Only"


def render_pdf(invoice):
    _fonts()
    who, to = invoice.issuer, invoice.bill_to
    out = BytesIO()
    width = A4[0] - 30 * mm

    def p(text, size=8.6, color=NAVY, bold=False, align=0, lead=1.45, raw=False):
        body = text if raw else escape(str(text)).replace("\n", "<br/>")
        return Paragraph(body, ParagraphStyle("s", fontName="GwxInter-Bold" if bold else "GwxInter", fontSize=size, leading=size * lead,
                                              textColor=color, alignment=align))

    def table(data, widths, style=(), **kw):
        t = Table(data, colWidths=widths, **kw)
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                               ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5), *style]))
        return t

    def boxed(height=None):
        return [("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("BOX", (0, 0), (-1, -1), 0.7, LINE),
                ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]

    day = lambda d: d.strftime("%d/%m/%Y")
    logo = Image(str(BASE / "img" / "growwex-invoice-logo.png"), width=38 * mm, height=38 * mm * 141 / 679)
    logo.hAlign = "LEFT"
    left = [logo, Spacer(1, 3), p(f"Business address: {who.get('address') or BLANK}"),
            p(" · ".join(x for x in (who.get("phone"), who.get("email")) if x))]
    if who.get("gstin"):
        left.append(p(f"GSTIN: {who['gstin']}", bold=True))
    title = "TAX INVOICE" if who.get("gstin") else "INVOICE"
    right = [p(title, 24 if len(title) < 9 else 20, bold=True, align=TA_RIGHT, lead=1.2)]
    if who.get("header_badge"):
        right.append(p(who["header_badge"], 7.5, colors.HexColor("#8a6a24"), True, TA_RIGHT))
    story = [table([[left, right]], [width * .56, width * .44]), Spacer(1, 6)]

    def fact(label, value):
        return [p(label, 7, MUTED), p(value, 9.5, bold=True)]

    status = invoice.status_label
    story.append(table([[fact("Invoice number", invoice.number), fact("Invoice date", day(invoice.issue_date)), fact("Due date", day(invoice.due_date))],
                        [fact("Payment status", status), fact("Invoice type", invoice.get_invoice_type_display()), fact("Customer ID", to.get("code", ""))]],
                       [width / 3] * 3, boxed()[:2] + [("BOX", (0, 0), (-1, -1), 0.7, LINE), ("TOPPADDING", (0, 0), (-1, -1), 5),
                                                       ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story += [Spacer(1, 7), p("BILL TO", 8, TEAL, True), Spacer(1, 3), p(to.get("name", ""), 11, bold=True)]
    if to.get("contact_person"):
        story.append(p(f"Attn: {to['contact_person']}"))
    story += [p(f"Billing address: {to.get('address') or BLANK}"), p(f"Email: {to.get('email') or BLANK}"),
              p(f"Phone: {to.get('phone') or BLANK}"), Spacer(1, 7)]

    head = [p(h, 7.2, colors.white, True, TA_RIGHT if i >= 4 else 0) for i, h in
            enumerate(["#", "Description", "Plan / Package", "Duration", "Qty", "Unit price", "Discount", "Amount"])]
    rows = [head]
    for n, item in enumerate(invoice.items.all(), 1):
        rows.append([p(n), p(item.description), p(item.plan), p(item.duration), p(f"{item.quantity.normalize():f}", align=TA_RIGHT),
                     p(inr(item.unit_price), align=TA_RIGHT), p(inr(item.discount), align=TA_RIGHT), p(inr(item.amount), bold=True, align=TA_RIGHT)])
    widths = [w * width for w in (.04, .25, .13, .11, .06, .14, .12, .15)]
    story.append(table(rows, widths, [("BACKGROUND", (0, 0), (-1, 0), NAVY), ("LINEBELOW", (0, 1), (-1, -1), 0.7, LINE),
                                      ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                                      ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)], repeatRows=1))
    story.append(Spacer(1, 6))

    if who.get("gstin"):
        note = f"GST at {invoice.tax_rate.normalize():f}% is charged on this invoice."
    else:
        note = NOT_REGISTERED
    words = [p("AMOUNT IN WORDS", 8, TEAL, True), Spacer(1, 2), p(amount_in_words(invoice.total), 9, bold=True), Spacer(1, 7),
             table([[p(note, 8, bold=True)]], [width * .60], [("BACKGROUND", (0, 0), (-1, -1), CREAM), ("LINEBEFORE", (0, 0), (0, -1), 2.5, GOLD),
                                                              ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 6),
                                                              ("BOTTOMPADDING", (0, 0), (-1, -1), 6)])]
    if invoice.notes:
        words += [Spacer(1, 5), p(f"Note: {invoice.notes}", 8)]
    lines = [("Subtotal", inr(invoice.subtotal)), ("Discount", "− " + inr(invoice.discount_total))]
    if invoice.tax_amount:
        lines.append((f"GST ({invoice.tax_rate.normalize():f}%)", inr(invoice.tax_amount)))
    lines += [("Total payable", inr(invoice.total)), ("Amount paid", inr(invoice.amount_paid)), ("Balance due", inr(invoice.balance))]
    sums, style = [], []
    for i, (label, value) in enumerate(lines):
        big, strong = label == "Total payable", label == "Balance due"
        color = colors.white if big else NAVY
        sums.append([p(label, 11 if big else 8.6, color, big or strong), p(value, 11 if big else 8.6, color, big or strong, TA_RIGHT)])
        if big or strong:
            style.append(("BACKGROUND", (0, i), (-1, i), NAVY if big else CREAM))
    totals = table(sums, [width * .18, width * .18], style + [("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                                                            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])
    story += [table([[words, totals]], [width * .64, width * .36]), Spacer(1, 7)]

    refs = [x.reference for x in invoice.payments.all() if x.reference and not x.reversed_at]
    pay = [p("PAYMENT DETAILS · UPI", 8, TEAL, True), p(f"Bank: {who.get('bank_name') or BLANK}"),
           p(f"Account holder: {who.get('account_holder') or BLANK}"),
           p(f"Account no.: {who.get('account_number') or BLANK}    IFSC: {who.get('ifsc') or BLANK}"),
           p(f"UPI ID: {who.get('upi_id') or BLANK}"), p(f"Transaction ref.: {', '.join(refs) or BLANK}")]
    if who.get("accepted_methods"):
        pay.append(p(f"Accepted: {who['accepted_methods']}", color=MUTED))
    qr = []
    if who.get("upi_id") and invoice.balance > 0 and not invoice.cancelled_at:
        import qrcode
        uri = f"upi://pay?pa={quote(who['upi_id'], safe='@')}&pn={quote(who.get('business_name', ''))}&am={invoice.balance:.2f}&cu=INR&tn={quote(invoice.number)}"
        png = BytesIO()
        qrcode.make(uri, border=1).get_image().save(png, "PNG")
        png.seek(0)
        qr = [Image(png, width=26 * mm, height=26 * mm), p("Scan to pay by UPI", 7, MUTED, align=TA_CENTER)]
    story.append(table([[pay, qr]], [width * .76, width * .24], boxed()))
    story.append(Spacer(1, 7))
    story.append(table([[[p(t, 7.8, TEAL, True), p(who.get(k, ""), 7.5)] for t, k in
                         (("PAYMENT TERMS", "payment_terms"), ("TERMS & CONDITIONS", "terms"), ("REFUND / CANCELLATION", "refund_policy"))]],
                       [width / 3] * 3, [("RIGHTPADDING", (0, 0), (-1, -1), 8)]))
    dashed = [("BOX", (0, 0), (-1, -1), 0.7, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
    stamp = table([[p("Company stamp", 7, MUTED, align=TA_CENTER)]], [width * .2], dashed, rowHeights=[13 * mm])
    sign = [p(f"For {who.get('business_name', 'Growwex')}", align=TA_CENTER),
            table([[p("Signature", 7, MUTED, align=TA_CENTER)]], [width * .2], dashed, rowHeights=[13 * mm]),
            p("Authorized Signatory", bold=True, align=TA_CENTER)]
    story.append(KeepTogether([Spacer(1, 4), table([[stamp, "", sign]], [width * .2, width * .6, width * .2], [("VALIGN", (0, 0), (-1, -1), "BOTTOM")]),
                               Spacer(1, 4), table([[p("Thank you for choosing Growwex. Let's grow your business smarter.", 9.5, bold=True, align=TA_CENTER)]],
                                                   [width], [("LINEABOVE", (0, 0), (-1, 0), 1.5, GOLD), ("TOPPADDING", (0, 0), (-1, -1), 7)])]))

    def frame(canvas, doc):
        canvas.saveState()
        top = A4[1] - 12 * mm
        canvas.setFillColor(NAVY)
        canvas.rect(15 * mm, top, width, 1.4 * mm, stroke=0, fill=1)
        canvas.setFillColor(GOLD)
        canvas.rect(15 * mm, top - 0.8 * mm, width, 0.8 * mm, stroke=0, fill=1)
        canvas.setFont("GwxInter", 7)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"{invoice.number} · Page {doc.page}")
        if invoice.cancelled_at:
            canvas.setFillColor(colors.Color(0.6, 0.1, 0.1, alpha=0.12))
            canvas.setFont("GwxInter-Bold", 80)
            canvas.translate(A4[0] / 2, A4[1] / 2)
            canvas.rotate(35)
            canvas.drawCentredString(0, 0, "CANCELLED")
        canvas.restoreState()

    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=15 * mm - 6, rightMargin=15 * mm - 6,     # 6pt = the frame's own padding topMargin=17 * mm, bottomMargin=14 * mm,
                            title=f"Invoice {invoice.number}", author=who.get("business_name", "Growwex"))
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return out.getvalue()
