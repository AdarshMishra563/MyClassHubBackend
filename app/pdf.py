"""A member's bill and history as a plain PDF."""

import datetime as dt

from fpdf import FPDF

from .dates import inr, today


def latin(value) -> str:
    """The built-in font only has Latin letters; anything else becomes '?'."""
    return str(value).encode("latin-1", "replace").decode("latin-1")


def day(value: dt.date | None) -> str:
    return f"{value:%d %b %Y}" if value else "-"


def table(pdf: FPDF, title: str, head: list[str], widths: list[int], rows: list[list]) -> None:
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
    for style, cells in [("B", head)] + [("", r) for r in rows]:
        pdf.set_font("Helvetica", style, 9)
        for text, width in zip(cells, widths):
            text = latin(text)
            while text and pdf.get_string_width(text) > width - 2:
                text = text[:-1]
            pdf.cell(width, 7, text, border="B")
        pdf.ln()
    if not rows:
        pdf.set_font("Helvetica", "", 9)
        pdf.cell(0, 7, "None yet", new_x="LMARGIN", new_y="NEXT")


def statement(business: str, member, group: str | None, outstanding: int, invoices: list[dict], payments) -> bytes:
    pdf = FPDF()
    pdf.set_auto_page_break(True, 15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, latin(business), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    for line in (
        f"Fee statement for {member.name}",
        f"Phone: {member.phone}" + (f"   Group: {group}" if group else ""),
        f"Monthly fee: Rs. {inr(member.monthly_fee)}   Joined: {day(member.joined_on)}   Date: {day(today())}",
    ):
        pdf.cell(0, 6, latin(line), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 9, f"Outstanding: Rs. {inr(outstanding)}", new_x="LMARGIN", new_y="NEXT")
    table(
        pdf,
        "Invoices",
        ["Month", "Amount", "Paid", "Status", "Due on", "Paid on"],
        [42, 30, 30, 26, 31, 31],
        [
            [
                i["label"],
                f"Rs. {inr(i['amount'])}",
                f"Rs. {inr(i['paidAmount'])}",
                i["status"].capitalize(),
                day(i["dueOn"]),
                day(i["paidOn"]),
            ]
            for i in invoices
        ],
    )
    table(
        pdf,
        "Payments",
        ["Date", "Amount", "Method", "Note"],
        [42, 36, 26, 86],
        [[day(p.paid_on), f"Rs. {inr(p.amount)}", p.method.upper(), p.note or "-"] for p in payments],
    )
    return bytes(pdf.output())
