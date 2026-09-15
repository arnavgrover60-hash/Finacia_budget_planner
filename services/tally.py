"""
TallyPrime integration
======================
1. Import customers + outstanding ledgers via TallyPrime's XML gateway
   (http://localhost:9000 by default, enabled in Tally under
   F1 > Advanced Configuration > ODBC / XML port).
2. Push payment vouchers back into Tally (Receipt voucher) so paid EMIs
   update the books automatically.
3. A DEMO XML importer so the flow works end-to-end without a running
   Tally instance (seeded demo data + paste-your-own-XML option).

Tally request format (export): TallyXmlRequest with EXPORTDATA...
Response is Tally XML with <ENVELOPE><BODY><IMPORTDATA><REQUESTDATA>
... rows of ledger data.
"""

import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import requests

from models import db, Customer, Loan, Installment, Receipt


# ---------------------------------------------------------------------------
# Live Tally XML gateway
# ---------------------------------------------------------------------------

DEFAULT_TALLY_URL = "http://localhost:9000"

EXPORT_REQUEST = """<ENVELOPE>
 <HEADER>
  <TALLYREQUEST>Export Data</TALLYREQUEST>
 </HEADER>
 <BODY>
  <EXPORTDATA>
   <REQUESTDESC>
    <REPORTNAME>List of Accounts</REPORTNAME>
    <STATICVARIABLES>
     <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
     <ACCOUNTTYPE>Ledger</ACCOUNTTYPE>
     <EXPLODEFLAG>Yes</EXPLODEFLAG>
    </STATICVARIABLES>
   </REQUESTDESC>
  </EXPORTDATA>
 </BODY>
</ENVELOPE>"""


def fetch_tally_ledgers(url=None, timeout=10):
    """Ask Tally for its ledgers; returns (ok, parsed_rows_or_error)."""
    url = (url or DEFAULT_TALLY_URL).rstrip("/")
    try:
        r = requests.post(url + "/", data=EXPORT_REQUEST.encode("utf-8"),
                          headers={"Content-Type": "text/xml;charset=utf-8"},
                          timeout=timeout)
    except Exception as e:                                  # connection refused etc.
        return False, str(e)
    if r.status_code != 200 or not r.text.strip():
        return False, f"Tally responded HTTP {r.status_code}"
    try:
        return True, parse_ledgers_xml(r.text)
    except ET.ParseError as e:
        return False, f"Bad XML from Tally: {e}"


def parse_ledgers_xml(xml_text):
    """Extract ledger names + closing balances from a Tally export XML."""
    root = ET.fromstring(xml_text)
    rows = []
    for ledger in root.iter("LEDGER"):
        name = (ledger.findtext("NAME") or ledger.get("NAME", "") or "").strip()
        balance = (ledger.findtext("CLOSINGBALANCE") or "0").strip()
        if name:
            rows.append({"name": name, "closing_balance": parse_money(balance)})
    return rows


def parse_money(text):
    """Tally balances look like '-12,345.60 Dr' / '1,000.00 Cr'."""
    t = (text or "").replace(",", "").strip()
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*(Dr|Cr)?\.*$", t, re.I)
    if not m:
        return 0.0
    val = float(m.group(1))
    if m.group(2) and m.group(2).lower() == "dr":
        val = -val          # receivable convention inside this app
    return abs(val) if val == 0 else abs(val)


# ---------------------------------------------------------------------------
# Import into local DB
# ---------------------------------------------------------------------------

def import_ledger_rows(user, rows):
    """Create/update Customer records (and a starter loan) from ledger rows."""
    created, updated = 0, 0
    for row in rows:
        name = (row.get("name") or "").strip()
        if not name:
            continue
        cust = next((c for c in user.customers if c.tally_ledger == name), None)
        if cust is None:
            cust = Customer(user_id=user.id, name=name, tally_ledger=name,
                            imported_from_tally=True)
            db.session.add(cust)
            db.session.flush()          # so later rows can find it
            created += 1
        else:
            updated += 1
        outstanding = float(row.get("closing_balance") or 0)
        if outstanding > 0 and not cust.loans:
            start = date.today() - timedelta(days=90)
            months = 6
            emi = round(outstanding / 3, 2) if outstanding >= 3000 else round(outstanding, 2)
            loan = Loan(customer_id=cust.id, principal=outstanding,
                        interest_rate=0.0, tenure_months=months, emi_amount=emi,
                        start_date=start)
            cust.loans.append(loan)
            # schedule the first instalments from today onwards
            for seq in range(1, months + 1):
                loan.installments.append(Installment(
                    seq=seq,
                    due_date=add_months(start, seq),
                    amount=emi,
                ))
    db.session.commit()
    return created, updated


def add_months(d, months):
    import calendar
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


# ---------------------------------------------------------------------------
# Push a Receipt voucher back into Tally
# ---------------------------------------------------------------------------

RECEIPT_VOUCHER = """<ENVELOPE>
 <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
 <BODY><IMPORTDATA>
  <REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>
   <STATICVARIABLES><SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY></STATICVARIABLES>
  </REQUESTDESC>
  <REQUESTDATA>
   <TALLYMESSAGE xmlns:UDF="TallyUDF">
    <VOUCHER VCHTYPE="Receipt" ACTION="Create" OBJVIEW="Accounting Voucher View">
     <DATE>{date}</DATE>
     <NARRATION>{narration}</NARRATION>
     <VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>
     <PARTYLEDGERNAME>{party}</PARTYLEDGERNAME>
     <ALLLEDGERENTRIES.LIST>
      <LEDGERNAME>{party}</LEDGERNAME>
      <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
      <AMOUNT>-{amount}</AMOUNT>
     </ALLLEDGERENTRIES.LIST>
     <ALLLEDGERENTRIES.LIST>
      <LEDGERNAME>{bank}</LEDGERNAME>
      <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
      <AMOUNT>{amount}</AMOUNT>
     </ALLLEDGERENTRIES.LIST>
    </VOUCHER>
   </TALLYMESSAGE>
  </REQUESTDATA>
 </IMPORTDATA></BODY>
</ENVELOPE>"""


def push_receipt_to_tally(receipt, customer, company="", bank="Cash",
                          url=None, timeout=10):
    """Send a Receipt voucher to TallyPrime; records success/failure on the receipt."""
    url = (url or DEFAULT_TALLY_URL).rstrip("/")
    xml = RECEIPT_VOUCHER.format(
        company=company, date=receipt.received_on.isoformat(),
        narration=f"EMI receipt {receipt.number}",
        party=customer.tally_ledger or customer.name,
        bank=bank, amount=f"{receipt.amount:.2f}",
    )
    try:
        r = requests.post(url + "/", data=xml.encode("utf-8"),
                          headers={"Content-Type": "text/xml;charset=utf-8"},
                          timeout=timeout)
        ok = r.status_code == 200 and "CREATED" in r.text.upper()
        receipt.tally_pushed = ok
        receipt.tally_response = (r.text[:280] if not ok
                                  else f"HTTP {r.status_code} created")
    except Exception as e:                                  # noqa: BLE001
        receipt.tally_pushed = False
        receipt.tally_response = str(e)[:280]
    db.session.commit()
    return receipt.tally_pushed
