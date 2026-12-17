# Copyright (c) 2026, libracore AG and contributors
# For license information, please see license.txt
#
# Excel workbook attached to a German VAT Declaration (VAT Declaration DE,
# erpnextswiss) on submit - the counterpart of vat_declaration_report.py for
# the Swiss declaration. It freezes, at the moment of submission:
#   Summary                 declared values vs. "Kontrolle USt DE" (the VAT
#                           queries viewVAT_DE_<Kennziffer> the declaration reads
#                           its values from) per Kennziffer, and the totals
#   Kontrolle USt DE        all rows of these queries, with a Code column
#   DE VK / DE EK           every line of the sales / purchase invoices with
#                           German VAT in the period, with the VAT booked on it
#                           and the Kennziffern it is declared in
#   VAT queries             version and text of every VAT query used
# Amounts are in EUR (company currency), as the German VAT queries return them.
# The German queries select invoice lines by their DELIVERY date, so the
# invoice sheets do too.

from io import BytesIO

import frappe
from frappe import _
from frappe.utils import now_datetime, format_datetime
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font

from tobientrading_custom.tobientrading_custom.vat_declaration_report import (
    BOLD, BLUE, FONT, GREY, NORMAL, RED, RED_BOLD, TOTAL_FILL, WARN_FILL, NUM, TOLERANCE,
    KONTROLLE_COLUMNS, K_FIRST, col_letter, get_folder, get_query_info, get_safe_title,
    write_header, write_kontrolle_sheet, write_query_sheet,
)
from tobientrading_custom.tobientrading_custom.vat_lines import get_vat_lines, get_addresses

DOCTYPE = "VAT Declaration DE"
PREFIX = "viewVAT_DE_"
KONTROLLE = "Kontrolle USt DE"
KS = "'{0}'".format(KONTROLLE)
# Code, Doctype, Document, Date, Template/account, Total, Tax (A..G as the
# summary formulas expect) and Check
KONTROLLE_DE_COLUMNS = [c for c in KONTROLLE_COLUMNS[:7]] + [KONTROLLE_COLUMNS[-1]]
KONTROLLE_DE_COLUMNS[3] = ("Date (delivery)", "posting_date", 11, False)
KONTROLLE_DE_COLUMNS[4] = ("Tax template / account", "taxes_and_charges", 40, False)

# Kennziffer -> (description, [(declaration field, measure "total"|"tax", None)]),
# in the order of the form; the fields and queries are exactly the ones
# vat_declaration_de.js get_values() fills ("total" = sum of base_grand_total,
# "tax" = sum of total_taxes_and_charges).
CODES = [
    ("81", "Steuerpflichtige Umsätze 19 %", ["amount", "tax"]),
    ("86", "Steuerpflichtige Umsätze 7 %", ["amount", "tax"]),
    ("35", "Umsätze zu anderen Steuersätzen", ["amount", "tax"]),
    ("77", "Lieferungen land- und forstwirtschaftlicher Betriebe (§ 24 UStG)", ["amount", "tax"]),
    ("76", "Umsätze, für die eine Steuer nach § 24 UStG zu entrichten ist", ["amount", "tax"]),
    ("41", "Innergemeinschaftliche Lieferungen an Abnehmer mit USt-IdNr.", ["amount"]),
    ("44", "Innergemeinschaftliche Lieferungen neuer Fahrzeuge an Abnehmer ohne USt-IdNr.", ["amount"]),
    ("49", "Innergemeinschaftliche Lieferungen neuer Fahrzeuge außerhalb eines Unternehmens", ["amount"]),
    ("43", "Weitere steuerfreie Umsätze mit Vorsteuerabzug (z.B. Ausfuhrlieferungen)", ["amount"]),
    ("48", "Steuerfreie Umsätze ohne Vorsteuerabzug", ["amount"]),
    ("89", "Steuerpflichtige innergemeinschaftliche Erwerbe 19 %", ["amount", "tax"]),
    ("93", "Steuerpflichtige innergemeinschaftliche Erwerbe 7 %", ["amount", "tax"]),
    ("95", "Innergemeinschaftliche Erwerbe zu anderen Steuersätzen", ["amount", "tax"]),
    ("94", "Innergemeinschaftliche Erwerbe neuer Fahrzeuge", ["amount", "tax"]),
    ("91", "Steuerfreie innergemeinschaftliche Erwerbe", ["amount"]),
    ("46", "Sonstige Leistungen eines im übrigen Gemeinschaftsgebiet ansässigen Unternehmers (§ 13b UStG)", ["amount", "tax"]),
    ("73", "Lieferungen sicherungsübereigneter Gegenstände / Umsätze nach GrEStG (§ 13b UStG)", ["amount", "tax"]),
    ("84", "Andere Leistungen (§ 13b UStG)", ["amount", "tax"]),
    ("42", "Lieferungen des ersten Abnehmers bei innergemeinschaftlichen Dreiecksgeschäften", ["amount"]),
    ("60", "Steuerpflichtige Umsätze, für die der Leistungsempfänger die Steuer schuldet", ["amount"]),
    ("21", "Nicht steuerbare sonstige Leistungen (Leistungsort im übrigen Gemeinschaftsgebiet)", ["amount"]),
    ("45", "Übrige nicht steuerbare Umsätze", ["amount"]),
    ("66", "Vorsteuerbeträge aus Rechnungen von anderen Unternehmern", ["tax"]),
    ("61", "Vorsteuerbeträge aus dem innergemeinschaftlichen Erwerb", ["tax"]),
    ("62", "Entstandene Einfuhrumsatzsteuer", ["tax"]),
    ("67", "Vorsteuerbeträge aus Leistungen im Sinne des § 13b UStG", ["tax"]),
    ("63", "Vorsteuerbeträge nach allgemeinen Durchschnittssätzen", ["tax"]),
    ("59", "Vorsteuerabzug für innergemeinschaftliche Lieferungen neuer Fahrzeuge", ["tax"]),
    ("64", "Berichtigung des Vorsteuerabzugs", ["tax"]),
    ("65", "Steuer infolge Wechsels der Besteuerungsform", ["tax"]),
    ("69", "In Rechnungen unrichtig oder unberechtigt ausgewiesene Steuerbeträge", ["tax"]),
    ("39", "Abzug der festgesetzten Sondervorauszahlung", ["tax"]),
]
DESCRIPTIONS = {code: d for code, d, m in CODES}
# as recalculate() in vat_declaration_de.js (65 and 69 are not part of it)
REVENUE_TAX = ["81", "86", "35", "77", "76", "89", "93", "95", "94", "46", "73", "84"]
PRETAX = ["66", "61", "62", "67", "63", "59", "64"]


def get_codes():
    """[(code, [(fieldname, measure, None)])] as write_kontrolle_sheet expects."""
    return [(code, [("{0}_{1}".format(m, code), "total" if m == "amount" else "tax", None) for m in measures])
            for code, d, measures in CODES]


def attach_vat_declaration_de_report(doc, event=None):
    """doc_events hook (VAT Declaration DE, on_submit). Never blocks the submission."""
    try:
        attach_workbook(doc, now_datetime())
    except Exception:
        frappe.log_error(frappe.get_traceback(), "VAT declaration DE Excel report failed for {0}".format(doc.name))
        frappe.msgprint(
            _("The VAT declaration was submitted, but the Excel report could not be created. Please check the Error Log, then use 'Create VAT report'."),
            indicator="orange",
            alert=True,
        )


@frappe.whitelist()
def regenerate_report(name):
    """Create the workbook again for a submitted declaration (with TODAY's data and queries)."""
    frappe.only_for(["System Manager", "Accounts Manager"])
    doc = frappe.get_doc(DOCTYPE, name)
    doc.check_permission("read")
    if doc.docstatus != 1:
        frappe.throw(_("The VAT report can only be created for a submitted VAT declaration."))
    return attach_workbook(doc, now_datetime())


def attach_workbook(doc, generated):
    content = build_workbook(doc, generated)
    file_name = "{0} - VAT report DE {1}.xlsx".format(get_safe_title(doc), generated.strftime("%Y-%m-%d %H%M%S"))
    file_doc = frappe.get_doc({
        "doctype": "File",
        "file_name": file_name,
        "attached_to_doctype": doc.doctype,
        "attached_to_name": doc.name,
        "folder": get_folder(doc, _("VAT Declaration DE")),
        "is_private": 1,
        "content": content,
    })
    file_doc.save(ignore_permissions=True)
    return file_doc.file_url


def build_workbook(doc, generated):
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    codes = get_codes()
    queries = {code: get_query_info(code, PREFIX) for code, fields in codes}
    stats = write_kontrolle_sheet(
        wb, doc, codes, queries, title=KONTROLLE, columns=KONTROLLE_DE_COLUMNS,
        description="all rows of the German VAT queries (by delivery date, EUR), at submission. Filter column Code to see one Kennziffer.")
    rows_by_code = {code: s["data"] for code, s in stats.items()}
    vk = write_lines_sheet(wb, doc, "DE VK", "Sales Invoice", rows_by_code)
    ek = write_lines_sheet(wb, doc, "DE EK", "Purchase Invoice", rows_by_code)
    write_summary(summary, doc, codes, stats, queries, generated, vk, ek)
    write_query_sheet(wb, {code: queries[code] for code, fields in codes if queries.get(code)}, PREFIX)
    wb.calculation.fullCalcOnLoad = True
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def get_line_codes(rows_by_code):
    """{(invoice, template or tax account): {codes}} from the query rows."""
    keys = {}
    for code, rows in rows_by_code.items():
        for row in rows:
            keys.setdefault((row.get("name"), row.get("taxes_and_charges")), set()).add(code)
    return keys


def is_de_template(template):
    return " DE" in (template or "")


def write_lines_sheet(wb, doc, title, doctype, rows_by_code):
    """Every line (delivered in the period) of the invoices that have German VAT:
    a line with a German tax template, or one the German queries return."""
    ws = wb.create_sheet(title)
    is_purchase = doctype == "Purchase Invoice"
    keys = get_line_codes(rows_by_code)
    lines = get_vat_lines(doctype, frappe._dict(company=doc.company, start_date=doc.start_date,
                                                end_date=doc.end_date, by_delivery_date=1))
    for l in lines:
        codes = set(keys.get((l.invoice, l.item_tax_template), set()))
        for account in l.base_tax_by_account:
            codes |= keys.get((l.invoice, account), set())
        l.de_codes = ", ".join(sorted(codes, key=int))
        l.check = None
        if is_de_template(l.item_tax_template) and not codes:
            l.check = "German tax template, but in no Kennziffer"
    de_invoices = {l.invoice for l in lines if l.de_codes or is_de_template(l.item_tax_template)}
    lines = [l for l in lines if l.invoice in de_invoices]
    addresses = get_addresses(l.address_name for l in lines)
    for l in lines:
        l.address = addresses.get(l.address_name)

    party = "Supplier" if is_purchase else "Customer"
    # (header, key, width, type)
    columns = [
        ("ID", "invoice", 20, "Data"),
        ("Posting Date", "posting_date", 11, "Date"),
        ("Delivery Date", "delivery_date", 11, "Date"),
        ("Pos", "idx", 5, "Int"),
        ("Kennziffern", "de_codes", 11, "Data"),
        ("Tax Template", "item_tax_template", 28, "Data"),
        ("Tax Rate", "tax_rate", 7, "Float"),
        ("Currency", "currency", 8, "Data"),
        ("Net Amount", "net_amount", 14, "Currency"),
        ("USt", "tax_amount", 12, "Currency"),
        ("Net Amount EUR", "base_net_amount", 14, "Currency"),
        ("USt EUR", "base_tax_amount", 12, "Currency"),
        ("Invoice Grand Total EUR", "base_grand_total", 14, "Currency"),
        ("Item", "item_code", 14, "Data"),
        ("Item Name", "item_name", 28, "Data"),
        (party, "party", 16, "Data"),
        ("{0} Name".format(party), "party_name", 28, "Data"),
        ("Tax ID", "tax_id", 16, "Data"),
        ("Address", "address", 40, "Data"),
        ("Tax Category", "tax_category", 20, "Data"),
    ]
    if is_purchase:
        columns[1:1] = [("Supplier Invoice", "bill_no", 16, "Data"), ("Supplier Invoice Date", "bill_date", 11, "Date")]
    columns.append(("Check", "check", 36, "Data"))

    ws["A1"] = "{0} - {1}".format(title, doc.title)
    ws["A1"].font = Font(name=FONT, bold=True, size=12)
    ws["A2"] = ("All lines of the {0}s with German VAT, delivered {1} .. {2} (the German VAT queries select by delivery date), "
                "with the VAT booked on them (the invoice's taxes split over its lines) and the Kennziffern they are declared in. "
                "EUR = company currency.").format(doctype, doc.start_date, doc.end_date)
    ws["A2"].font = GREY
    first, header_row, total_row = 6, 5, 3
    write_header(ws, header_row, [h for h, k, w, t in columns])
    for r, line in enumerate(lines, first):
        for col, (h, key, w, fieldtype) in enumerate(columns, 1):
            value = line.get(key)
            cell = ws.cell(row=r, column=col, value=value)
            cell.font = NORMAL
            if fieldtype == "Currency":
                cell.number_format = NUM
            elif fieldtype == "Float":
                cell.number_format = "0.0"
            elif fieldtype == "Date" and value:
                cell.number_format = "yyyy-mm-dd"
            if line.check:
                cell.fill = WARN_FILL
    last = max(first + len(lines) - 1, first)
    ws.cell(row=total_row, column=1, value="Total (visible rows)").font = BOLD
    for col, (h, key, w, t) in enumerate(columns, 1):
        if key in ("base_net_amount", "base_tax_amount"):
            c = ws.cell(row=total_row, column=col, value="=SUBTOTAL(9,{0}{1}:{0}{2})".format(col_letter(col), first, last))
            c.font = BOLD
            c.number_format = NUM
            c.fill = TOTAL_FILL
    ws.auto_filter.ref = "A{0}:{1}{2}".format(header_row, col_letter(len(columns)), last)
    for col, (h, k, width, t) in enumerate(columns, 1):
        ws.column_dimensions[col_letter(col)].width = width
    ws.freeze_panes = "C{0}".format(first)
    flagged = sum(1 for l in lines if l.check)
    warnings = ["{0}: {1} line(s) with a German tax template that are in no Kennziffer (marked yellow).".format(title, flagged)] if flagged else []
    return {"warnings": warnings, "lines": len(lines), "invoices": len(de_invoices)}


def write_summary(ws, doc, codes, stats, queries, generated, vk, ek):
    ws["A1"] = "VAT declaration DE report - {0}".format(doc.title)
    ws["A1"].font = Font(name=FONT, bold=True, size=13)
    info = [
        ("Declaration", doc.name),
        ("Company", doc.company),
        ("Period", "{0} .. {1}".format(doc.start_date, doc.end_date)),
        ("Interval", doc.interval),
        ("Amended from", doc.amended_from or "-"),
        ("Report generated by", frappe.session.user),
        ("Report generated", format_datetime(generated, "yyyy-MM-dd HH:mm:ss")),
    ]
    r = 2
    for k, v in info:
        ws.cell(row=r, column=1, value=k).font = BOLD
        ws.cell(row=r, column=3, value=v).font = NORMAL
        r += 1
    warnings = []
    for code, s in stats.items():
        if s["error"]:
            warnings.append("Query {0}{1} failed: {2}".format(PREFIX, code, s["error"][:200]))
        if s["empty"]:
            warnings.append("Kennziffer {0}: {1} row(s) with an empty amount; they are NOT counted.".format(code, s["empty"]))
    warnings += vk["warnings"] + ek["warnings"]
    for w in warnings:
        ws.cell(row=r, column=1, value="WARNING: " + w).font = RED
        r += 1
    r += 1
    write_header(ws, r, ["Kz", "Kennziffer", "Field", "Measure", "Declared", "Kontrolle USt DE (at submission)",
                         "Difference (Kontrolle - declared)", "Query version"])
    r += 1
    first_value_row = r
    meta = frappe.get_meta(DOCTYPE)
    rowof = {}
    for code, fields in codes:
        for fieldname, measure, ratefield in fields:
            rowof[fieldname] = r
            ws.cell(row=r, column=1, value=int(code))
            ws.cell(row=r, column=2, value=DESCRIPTIONS[code])
            ws.cell(row=r, column=3, value="{0} ({1})".format(_(meta.get_label(fieldname)), fieldname))
            ws.cell(row=r, column=4, value="Amount" if measure == "total" else "Tax")
            ws.cell(row=r, column=5, value=doc.get(fieldname) or 0).font = BLUE
            if code in stats:
                value_col = "F" if measure == "total" else "G"
                ws.cell(row=r, column=6, value="=SUMIFS({0}!${1}:${1},{0}!$A:$A,$A{2})".format(KS, value_col, r))
                ws.cell(row=r, column=8, value=queries[code].label)
            else:
                ws.cell(row=r, column=6, value="=E{0}".format(r))
                ws.cell(row=r, column=8, value="no VAT query {0}{1} - entered by hand; copied to the Kontrolle column".format(PREFIX, code))
            ws.cell(row=r, column=7, value="=F{0}-E{0}".format(r))
            for c in (5, 6, 7):
                ws.cell(row=r, column=c).number_format = NUM
            r += 1
    r += 1

    def ref(col, code):
        return "{0}{1}".format(col, rowof["tax_{0}".format(code)])

    def line(label, formula_for_col, stored_field, bold=False):
        nonlocal r
        ws.cell(row=r, column=2, value=label).font = BOLD
        for col in "EF":
            c = ws["{0}{1}".format(col, r)]
            c.value = formula_for_col(col)
            c.number_format = NUM
            if bold:
                c.font = BOLD
        ws["G{0}".format(r)] = "=F{0}-E{0}".format(r)
        ws["G{0}".format(r)].number_format = NUM
        for col in "BCDEFG":
            ws["{0}{1}".format(col, r)].fill = TOTAL_FILL
        ws.cell(row=r, column=8, value="stored on the declaration: {0:,.2f}".format(doc.get(stored_field) or 0)).font = GREY
        r += 1
        return r - 1

    revenue = line("Total revenue tax = " + " + ".join(REVENUE_TAX),
                   lambda col: "=" + "+".join(ref(col, c) for c in REVENUE_TAX), "total_revenue_tax")
    pretax = line("Total pretax = " + " + ".join(PRETAX),
                  lambda col: "=" + "+".join(ref(col, c) for c in PRETAX), "total_pretax")
    preliminary = line("Preliminary tax = revenue tax - pretax",
                       lambda col: "={0}{1}-{0}{2}".format(col, revenue, pretax), "preliminary_tax")
    line("Tax due (83) = preliminary tax - 39",
         lambda col: "={0}{1}-{2}".format(col, preliminary, ref(col, "39")), "tax_due", bold=True)
    last_value_row = r - 1
    r += 1

    ws.cell(row=r, column=1, value="Invoice lines").font = Font(name=FONT, bold=True, size=11)
    r += 1
    for title, s in (("DE VK", vk), ("DE EK", ek)):
        ws.cell(row=r, column=2, value="{0}: {1} lines of {2} invoices".format(title, s["lines"], s["invoices"])).font = NORMAL
        r += 1
    r += 1

    ws.conditional_formatting.add("G{0}:G{1}".format(first_value_row, last_value_row),
                                  FormulaRule(formula=["ABS(G{0})>{1}".format(first_value_row, TOLERANCE)], font=RED_BOLD))
    notes = [
        "Declared = values on the submitted declaration. Kontrolle USt DE = the VAT queries {0}<Kennziffer> the declaration reads its values from, run at the moment of submission; the sheet '{1}' lists their rows (filter by Code).".format(PREFIX, KONTROLLE),
        "A difference means the value on the declaration was not (or no longer) what the query returns at submission, e.g. it was entered or changed by hand, or documents were booked after 'Get values' was pressed. Differences above {0:.2f} are red.".format(TOLERANCE),
        "The totals are calculated as the declaration form does (Recalculate); Kennziffern 65 and 69 are not part of them there either.",
        "The sheets DE VK and DE EK list every line of the sales / purchase invoices with German VAT that were delivered in the period, with the VAT booked on them and the Kennziffern they are declared in (column Kennziffern). "
        "The queries sum the line amount before invoice discounts, the sheets show the net amount.",
        "The sheet 'VAT queries' holds the full text of every query used. Amounts in EUR. Blue numbers are values from the system; black numbers are formulas.",
    ]
    for t in notes:
        ws.cell(row=r, column=1, value=t).font = GREY
        r += 1
    for col, width in zip("ABCDEFGH", (6, 52, 34, 9, 16, 18, 18, 52)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_col=1, max_col=1):
        if isinstance(row[0].value, int):
            row[0].alignment = Alignment(horizontal="left")
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
