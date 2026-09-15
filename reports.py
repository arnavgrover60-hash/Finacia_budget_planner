"""
Reports: CSV (stdlib), Excel (openpyxl), PDF (stdlib-only, using an
embedded Helvetica base-14 font — no extra dependencies).

  * customer statement  (per-customer EMI schedule + payments)
  * collection report   (this month: expected vs collected)
  * overdue report      (all overdue instalments, aged)
"""

import io
import csv
from datetime import date

from flask import Response


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

def csv_response(filename, headers, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    w.writerows(rows)
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------------------------------------------------------
# Minimal PDF writer (Helvetica base-14, no external deps)
# ---------------------------------------------------------------------------

class SimplePDF:
    """A tiny multi-page text PDF writer good enough for A4 reports."""

    def __init__(self, title="Report"):
        self.pages = []          # list[list[str]] lines per page
        self.current = []
        self.title = title
        self.page_no = 1

    def line(self, text=""):
        if len(self.current) >= 46:
            self.new_page()
        self.current.append(text[:110])

    def new_page(self):
        self.pages.append(self.current)
        self.current = []
        self.page_no += 1

    def build(self):
        self.pages.append(self.current)
        out = [b"%PDF-1.4"]
        offsets = []

        def add(obj_bytes):
            offsets.append(sum(len(p) for p in out))
            out.append(obj_bytes)

        add(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
        kids = " ".join(f"{3 + i * 2} 0 R" for i in range(len(self.pages)))
        add(f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(self.pages)} >>\nendobj\n".encode())

        for i, lines in enumerate(self.pages):
            content = [
                "BT /F1 16 Tf 50 800 Td (" + esc(self.title) + ") Tj ET",
                "BT /F1 9 Tf 50 786 Td (Generated " + esc(str(date.today())) +
                "   Page " + str(i + 1) + "/" + str(len(self.pages)) + ") Tj ET",
            ]
            y = 762
            for ln in lines:
                content.append(f"BT /F1 10 Tf 50 {y} Td (" + esc(ln) + ") Tj ET")
                y -= 16
            stream = "\n".join(content).encode("latin-1", "replace")
            add(f"{3 + i * 2} 0 obj\n<< /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 595 842] /Contents {4 + i * 2} 0 R "
                f"/Resources << /Font << /F1 {3 + len(self.pages) * 2} 0 R >> >> >>\nendobj\n".encode())
            add(f"{4 + i * 2} 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode() +
                stream + b"\nendstream\nendobj\n")

        font_obj = len(self.pages) * 2 + 3
        add(f"{font_obj} 0 obj\n<< /Type /Font /Subtype /Type1 "
            f"/BaseFont /Helvetica /Encoding /WinAnsiEncoding >>\nendobj\n".encode())

        xref_pos = sum(len(p) for p in out)
        n_objs = font_obj
        xref = [f"xref\n0 {n_objs + 1}\n0000000000 65535 f \n"]
        for off in offsets:
            xref.append(f"{off:010d} 00000 n \n")
        xref.append(f"trailer\n<< /Size {n_objs + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF")
        out.append("".join(xref).encode())
        return b"".join(out)


def esc(s):
    return (s.replace("\\", r"\\").replace("(", r"\(")
             .replace(")", r"\)").encode("ascii", "replace").decode())


def pdf_response(filename, title, lines):
    pdf = SimplePDF(title)
    for ln in lines:
        pdf.line(ln)
    data = pdf.build()
    return Response(
        data, mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------------------------------------------------------
# Report builders (data -> lines/rows)
# ---------------------------------------------------------------------------

def customer_statement_lines(user, customer):
    lines = [f"Customer : {customer.name}",
             f"Phone    : {customer.phone or '-'}    Email: {customer.email or '-'}",
             f"Tally    : {customer.tally_ledger or '-'}",
             ""]
    for loan in customer.loans:
        lines.append(f"Loan #{loan.id}: principal Rs.{loan.principal:,.0f}  "
                     f"EMI Rs.{loan.emi_amount:,.0f} x {loan.tenure_months} months  "
                     f"from {loan.start_date}")
        lines.append(f"{'#':>3} {'Due date':<12} {'Amount':>10} {'Paid':>10} {'Status':>8}")
        for i in sorted(loan.installments, key=lambda x: x.seq):
            paid = i.paid_amount
            lines.append(f"{i.seq:>3} {str(i.due_date):<12} {i.amount:>10,.0f} "
                         f"{paid:>10,.0f} {i.status:>8}")
        lines.append("")
    return lines


def collection_rows(user):
    from ai import monthly_expected, monthly_collected
    rows = []
    for c in user.customers:
        for l in c.loans:
            for i in l.installments:
                rows.append([c.name, str(i.due_date),
                             round(i.amount, 2), round(i.paid_amount, 2),
                             i.status, c.tally_ledger or ""])
    return monthly_expected(user), monthly_collected(user), rows


def overdue_rows(user):
    today = date.today()
    rows = []
    for c in user.customers:
        for l in c.loans:
            for i in l.installments:
                if i.status != "paid" and i.due_date < today:
                    rows.append([c.name, c.phone or "", str(i.due_date),
                                 f"{i.amount - i.paid_amount:.2f}",
                                 str((today - i.due_date).days),
                                 f"{i.seq}/{l.tenure_months}"])
    rows.sort(key=lambda r: -int(r[4]))
    return rows
