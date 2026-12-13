from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from barcode import Code128
from barcode.writer import ImageWriter
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _
from reportlab.graphics.barcode.code128 import Code128 as PrintBarcode
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph


def barcode_payload(loan):
    return (loan.transaction_code or loan.borrow_token.hex).strip().upper()


def render_barcode_png(payload):
    buffer = BytesIO()
    Code128(payload, writer=ImageWriter()).write(buffer, {"write_text": False, "quiet_zone": 4})
    return buffer.getvalue()


def slip_summary(loan):
    def when(moment):
        return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M")

    book = loan.copy.book
    lines = [
        f"{_('Title')}: {book.title}",
        f"{_('Author')}: {book.author}",
        f"{_('Copy location')}: {loan.copy.location}",
        f"{_('Transaction code')}: {barcode_payload(loan)}",
    ]
    if loan.is_pending:
        if loan.hold_expires_at:
            lines.append(f"{_('Pick up by')}: {when(loan.hold_expires_at)}")
        return (
            _("Reservation slip - NOT a loan yet"),
            lines,
            _("Bring this slip and a photo ID to the circulation desk."),
        )
    if loan.is_on_loan:
        lines.append(f"{_('Due date')}: {loan.due_date}")
        return _("Your borrow slip"), lines, _("Show this barcode when returning the book.")
    if loan.is_returned:
        lines.append(f"{_('Returned')}: {loan.return_date}")
        return _("Returned"), lines, _("This loan is closed.")
    return _(loan.state_label), lines, _("This reservation is closed.")


def render_borrow_slip_pdf(loan):
    font = "Folio Sans"
    if font not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font, str(Path(__file__).parent / "fonts" / "DejaVuSans.ttf")))
    stream = BytesIO()
    paper = canvas.Canvas(stream, pagesize=A4)
    width, height = A4
    left = 21 * mm
    usable = width - 2 * left
    heading, lines, note = slip_summary(loan)
    paper.setTitle(heading)
    paper.setFillColor(colors.HexColor("#193b35"))
    paper.rect(0, height - 32 * mm, width, 32 * mm, fill=1, stroke=0)
    paper.setFillColor(colors.white)
    paper.setFont(font, 25)
    paper.drawString(left, height - 21 * mm, "Folio")
    y = height - 48 * mm

    def paragraph(value, size, gap):
        nonlocal y
        style = ParagraphStyle(
            "slip",
            fontName=font,
            fontSize=size,
            leading=size * 1.45,
            alignment=TA_LEFT,
            textColor=colors.HexColor("#21312d"),
            splitLongWords=True,
        )
        para = Paragraph(escape(value), style)
        _, used = para.wrap(usable, height)
        y -= used
        para.drawOn(paper, left, y)
        y -= gap

    paragraph(heading, 19, 15)
    for line in lines:
        paragraph(line, 11, 6)
    y -= 12
    barcode = PrintBarcode(barcode_payload(loan), barWidth=0.45 * mm, barHeight=19 * mm, quiet=True)
    barcode.drawOn(paper, left, y - barcode.height)
    y -= barcode.height + 18
    paragraph(note, 10, 10)
    if settings.DEMO_MODE:
        paragraph(_("Portfolio demo · sample data"), 9, 0)
    paper.showPage()
    paper.save()
    return stream.getvalue()
