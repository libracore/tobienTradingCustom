# Copyright (c) 2026, libracore AG and contributors
# For license information, please see license.txt
#
# Files attached to a Swiss VAT Declaration (erpnextswiss) on submit.
#
# They freeze, at the moment of submission, what the declaration is based on:
#   - an Excel workbook with
#       Summary                     declared values vs. "Kontrolle MwSt" (the same
#                                   VAT queries the declaration reads its values
#                                   from) per code, plus cross-checks against the
#                                   invoice lines
#       Kontrolle MwSt kombiniert   all rows of the VAT queries, with a code column
#                                   and the exchange rate columns of "Kontrolle
#                                   MwSt Wechselkurse" (filterable by code)
#       VAT VK / VAT EK             the sales / purchase invoice lines of the period
#                                   with the VAT booked on them, also in CHF
#       VAT queries                 version and text of every VAT query used
#   - the PDF "MwSt-Abrechnung mit Details" (print format of erpnextswiss).
# This way a filed declaration can always be explained later, even after the
# VAT queries or the underlying documents have changed.

from io import BytesIO

import frappe
from frappe import _
from frappe.utils import now_datetime, format_datetime, getdate
from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill

from erpnextswiss.erpnextswiss.attach_pdf import create_folder, get_pdf_data, save_and_attach
from tobientrading_custom.tobientrading_custom.report.vat_vk import vat_vk
from tobientrading_custom.tobientrading_custom.report.vat_ek import vat_ek

PRINT_FORMAT = "MwSt-Abrechnung mit Details"

# code -> list of (declaration field, measure, rate field or None)
# measure "total" = sum of base_grand_total, "tax" = sum of total_taxes_and_charges
# (exactly what vat_declaration.js get_total / get_tax use)
CODES = [
    ("200", [("total_revenue", "total", None)]),
    ("220", [("tax_free_services", "total", None)]),
    ("221", [("revenue_abroad", "total", None)]),
    ("225", [("transfers", "total", None)]),
    ("230", [("non_taxable_services", "total", None)]),
    ("235", [("losses", "total", None)]),
    ("302", [("normal_amount", "total", "normal_rate")]),
    ("303", [("normal_amount_2024", "total", "normal_rate_2024")]),
    ("312", [("reduced_amount", "total", "reduced_rate")]),
    ("313", [("reduced_amount_2024", "total", "reduced_rate_2024")]),
    ("342", [("lodging_amount", "total", "lodging_rate")]),
    ("343", [("lodging_amount_2024", "total", "lodging_rate_2024")]),
    ("322", [("amount_1", "total", "rate_1")]),
    ("323", [("amount_1_2024", "total", "rate_1_2024")]),
    ("332", [("amount_2", "total", "rate_2")]),
    ("333", [("amount_2_2024", "total", "rate_2_2024")]),
    ("382", [("additional_amount", "total", None), ("additional_tax", "tax", None)]),
    ("383", [("additional_amount_2024", "total", None), ("additional_tax_2024", "tax", None)]),
    ("400", [("pretax_material", "tax", None)]),
    ("405", [("pretax_investments", "tax", None)]),
]
EFFECTIVE_ONLY = {"302", "303", "312", "313", "342", "343", "400", "405"}
FLAT_ONLY = {"322", "323", "332", "333"}
REVENUE_DEDUCTIONS = ["tax_free_services", "revenue_abroad", "transfers", "non_taxable_services", "losses"]
# fields that are entered by hand on the declaration (no VAT query)
MANUAL_FIELDS = [
    ("205", "non_taxable_revenue", "Non-taxable revenue"),
    ("280", "misc", "Miscellaneous deductions"),
    ("410", "missing_pretax", "Missing pretax"),
    ("415", "pretax_correction_mixed", "Pretax correction mixed use (subtracted)"),
    ("420", "pretax_correction_other", "Pretax correction other (subtracted)"),
    ("470", "form_1050", "Form 1050"),
    ("471", "form_1055", "Form 1055"),
]
# input tax accounts the queries viewVAT_400 and viewVAT_405 read (account number prefix)
PRETAX_ACCOUNTS = ("2704", "2705", "2706", "2707", "2709", "2710", "2711", "2722", "2723", "2725", "2726", "2727")

KONTROLLE = "Kontrolle MwSt kombiniert"
KS = "'{0}'".format(KONTROLLE)     # sheet name as used in formulas
K_FIRST = 5                        # first data row of the Kontrolle sheet
# (header, row key or None, width, is amount)
KONTROLLE_COLUMNS = [
    ("Code", "code", 7, False),
    ("Doctype", "doctype", 16, False),
    ("Document", "name", 20, False),
    ("Date", "posting_date", 11, False),
    ("Taxes and Charges", "taxes_and_charges", 34, False),
    ("Total", "base_grand_total", 16, True),
    ("Tax Amount", "total_taxes_and_charges", 16, True),
    ("GL Entry Tax Amount CHF", "gl_tax_amount_chf", 16, True),
    ("Tax Delta (GL - Doc) CHF", "tax_delta_chf", 16, True),
    ("System Exchange Rate", "system_exchange_rate", 12, False),
    ("Doc Exchange Rate", "doc_exchange_rate", 12, False),
    ("Exchange Rate Delta", "exchange_rate_delta", 12, False),
    ("Remarks", "remarks", 26, False),
    ("Check", None, 44, False),
]

FONT = "Arial"
BOLD = Font(name=FONT, bold=True)
NORMAL = Font(name=FONT)
GREY = Font(name=FONT, color="808080")
BLUE = Font(name=FONT, color="0000FF")
RED = Font(name=FONT, color="C00000")
RED_BOLD = Font(name=FONT, color="C00000", bold=True)
HEADER_FILL = PatternFill("solid", fgColor="D9E1F2")
TOTAL_FILL = PatternFill("solid", fgColor="F2F2F2")
WARN_FILL = PatternFill("solid", fgColor="FFF2CC")
NUM = '#,##0.00;-#,##0.00;"-"'
RATE = '0.0000'
TOLERANCE = 0.05


def attach_vat_declaration_report(doc, event=None):
    """doc_events hook (VAT Declaration, on_submit).

    Never blocks the submission: if a file cannot be created, the error is
    logged and the user is told to create it with the button on the form."""
    generated = now_datetime()
    for label, attach in (("Excel report", attach_workbook), ("PDF", attach_print)):
        try:
            attach(doc, generated)
        except Exception:
            frappe.log_error(frappe.get_traceback(), "VAT declaration {0} failed for {1}".format(label, doc.name))
            frappe.msgprint(
                _("The VAT declaration was submitted, but the {0} could not be created. Please check the Error Log, then use 'Create VAT report'.").format(_(label)),
                indicator="orange",
                alert=True,
            )


@frappe.whitelist()
def regenerate_report(name):
    """Create the files again for a submitted declaration (with TODAY's data and queries)."""
    frappe.only_for(["System Manager", "Accounts Manager"])
    doc = frappe.get_doc("VAT Declaration", name)
    doc.check_permission("read")
    if doc.docstatus != 1:
        frappe.throw(_("The VAT report can only be created for a submitted VAT declaration."))
    generated = now_datetime()
    return [attach_workbook(doc, generated), attach_print(doc, generated)]


def get_folder(doc, root=None):
    safe_title = get_safe_title(doc)
    return create_folder(safe_title, create_folder(root or _("VAT Declaration"), "Home"))


def get_safe_title(doc):
    return (doc.title or doc.name).replace("/", "-").replace("  ", " ")


def attach_workbook(doc, generated):
    content = build_workbook(doc, generated)
    file_name = "{0} - VAT report {1}.xlsx".format(get_safe_title(doc), generated.strftime("%Y-%m-%d %H%M%S"))
    file_doc = frappe.get_doc({
        "doctype": "File",
        "file_name": file_name,
        "attached_to_doctype": doc.doctype,
        "attached_to_name": doc.name,
        "folder": get_folder(doc),
        "is_private": 1,
        "content": content,
    })
    file_doc.save(ignore_permissions=True)
    return file_doc.file_url


def attach_print(doc, generated):
    if not frappe.db.exists("Print Format", PRINT_FORMAT):
        frappe.throw(_("Print Format {0} not found").format(PRINT_FORMAT))
    file_name = "{0} - {1} {2}.pdf".format(get_safe_title(doc), PRINT_FORMAT, generated.strftime("%Y-%m-%d %H%M%S"))
    content = get_pdf_data(doc.doctype, doc.name, PRINT_FORMAT)
    save_and_attach(content, doc.doctype, doc.name, get_folder(doc), is_private=1, file_name=file_name)
    return frappe.db.get_value("File", {"attached_to_doctype": doc.doctype, "attached_to_name": doc.name,
                                        "file_name": file_name}, "file_url")


def get_relevant_codes(doc):
    codes = []
    for code, fields in CODES:
        if doc.vat_type == "flat" and code in EFFECTIVE_ONLY:
            continue
        if doc.vat_type != "flat" and code in FLAT_ONLY:
            continue
        codes.append((code, fields))
    return codes


def get_query_info(code, prefix="viewVAT_"):
    """VAT query text and version (number of saved changes, from the Version history)."""
    name = "{0}{1}".format(prefix, code)
    if not frappe.db.exists("VAT query", name):
        return None
    q = frappe.db.get_value("VAT query", name, ["query", "modified", "modified_by", "creation"], as_dict=True)
    q.version = frappe.db.count("Version", {"ref_doctype": "VAT query", "docname": name})
    q.label = "v{0} (last changed {1} by {2})".format(q.version, format_datetime(q.modified, "yyyy-MM-dd HH:mm:ss"), q.modified_by)
    return q


def run_query(query, doc):
    """Same SQL as erpnextswiss kontrolle_mwst.get_data / vat_declaration.get_view_total,
    but errors are reported instead of being swallowed."""
    sql = ("""SELECT * FROM ({query}) AS `s`
              WHERE `s`.`posting_date` >= '{start_date}' AND `s`.`posting_date` <= '{end_date}'""".format(
        query=query, start_date=doc.start_date, end_date=doc.end_date).replace("{company}", doc.company))
    try:
        return frappe.db.sql(sql, as_dict=True), None
    except Exception as e:
        return [], str(e)


def get_monthly_chf_rates(doc):
    """{"YYYY-MM": EUR->CHF rate}, the monthly rate the VAT queries convert with."""
    start = getdate(doc.start_date).replace(day=1)
    rates = {}
    for d in frappe.db.sql("""SELECT `date`, `exchange_rate` FROM `tabCurrency Exchange`
            WHERE `from_currency` = "EUR" AND `to_currency` = "CHF" AND `date` >= %s AND `date` <= %s
            ORDER BY `date` ASC""", (start, doc.end_date), as_dict=True):
        rates[str(d.date)[:7]] = d.exchange_rate
    return rates


def build_workbook(doc, generated):
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    codes = get_relevant_codes(doc)
    queries = {code: get_query_info(code) for code, fields in codes}
    stats = write_kontrolle_sheet(wb, doc, codes, queries)
    rates = get_monthly_chf_rates(doc)
    vk = write_lines_sheet(wb, doc, "VAT VK", "Sales Invoice", vat_vk, rates)
    ek = write_lines_sheet(wb, doc, "VAT EK", "Purchase Invoice", vat_ek, rates)
    write_summary(summary, doc, stats, queries, generated, vk, ek)
    write_query_sheet(wb, queries)
    wb.calculation.fullCalcOnLoad = True
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def write_header(ws, row, headers):
    for i, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=i, value=h)
        c.font = BOLD
        c.fill = HEADER_FILL
        c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[row].height = 32


def write_kontrolle_sheet(wb, doc, codes, queries, title=KONTROLLE, columns=KONTROLLE_COLUMNS,
                          description="all rows of the VAT queries, at submission. Filter column Code to see one code."):
    """All rows of the VAT queries of this declaration in one sheet (like the
    report "Kontrolle MwSt kombiniert", plus the columns of "Kontrolle MwSt
    Wechselkurse"). Columns A..G must be Code .. Tax Amount as in KONTROLLE_COLUMNS
    (the summary sums F and G). Returns {code: {"error", "empty", "rows"}}."""
    ws = wb.create_sheet(title)
    ws["A1"] = "{0} - {1}".format(title, doc.title)
    ws["A1"].font = Font(name=FONT, bold=True, size=12)
    ws["A2"] = "Period {0} .. {1}; {2}".format(doc.start_date, doc.end_date, description)
    ws["A2"].font = GREY
    write_header(ws, K_FIRST - 1, [h for h, k, w, a in columns])
    r = K_FIRST
    stats = {}
    for code, fields in codes:
        q = queries.get(code)
        if not q:
            continue
        rows, error = run_query(q.query, doc)
        stats[code] = {"error": error, "empty": 0, "rows": len(rows), "data": rows}
        counts_total = any(m == "total" for f, m, rf in fields)
        for row in rows:
            row = dict(row)
            row["code"] = int(code)
            doctype = row.get("doctype") or ""
            row["doctype"] = doctype[3:] if doctype.startswith("tab") else doctype
            if row.get("remarks") is not None:
                row["remarks"] = str(row["remarks"])
            # same derived columns as the report "Kontrolle MwSt Wechselkurse"
            total_tax = row.get("total_taxes_and_charges") or 0
            gl = row.get("gl_tax_amount_chf")
            row["tax_delta_chf"] = gl - total_tax if gl is not None else None
            if "doc_exchange_rate" in row:
                doc_rate, sys_rate = row.get("doc_exchange_rate"), row.get("system_exchange_rate")
                row["exchange_rate_delta"] = round(doc_rate - sys_rate, 4) if doc_rate and sys_rate is not None else 0
            check = None
            if row.get("base_grand_total") is None and counts_total:
                check = "Total is empty - missing exchange rate? Not counted."
                stats[code]["empty"] += 1
            for col, (h, key, w, is_amount) in enumerate(columns, 1):
                cell = ws.cell(row=r, column=col, value=row.get(key) if key else check)
                cell.font = NORMAL
                if is_amount:
                    cell.number_format = NUM
                elif key in ("system_exchange_rate", "doc_exchange_rate", "exchange_rate_delta"):
                    cell.number_format = RATE
                elif key == "posting_date":
                    cell.number_format = "yyyy-mm-dd"
                if check:
                    cell.fill = WARN_FILL
            r += 1
    last = max(r - 1, K_FIRST)
    ws.auto_filter.ref = "A{0}:{1}{2}".format(K_FIRST - 1, col_letter(len(columns)), last)
    for col, (h, k, width, a) in enumerate(columns, 1):
        ws.column_dimensions[col_letter(col)].width = width
    ws.freeze_panes = "C{0}".format(K_FIRST)
    return stats


def col_letter(n):
    from openpyxl.utils import get_column_letter
    return get_column_letter(n)


def write_lines_sheet(wb, doc, title, doctype, report, rates):
    """The report VAT VK / VAT EK for the declaration period (delivery date open),
    with the amounts in CHF converted like the VAT queries do: CHF invoices with
    their own amounts, all others from EUR with the monthly rate.
    Returns the cells of the CHF totals and warnings."""
    ws = wb.create_sheet(title)
    is_purchase = doctype == "Purchase Invoice"
    lines = report.get_data(frappe._dict(company=doc.company, start_date=doc.start_date, end_date=doc.end_date))
    columns = [c for c in report.get_columns()]
    extra = [("EUR->CHF Rate", "chf_rate", 10), ("Net Amount CHF", "net_chf", 16), ("MwSt CHF", "tax_chf", 14)]
    if is_purchase:
        extra.append(("Input tax 400/405 CHF", "pretax_chf", 16))
    extra.append(("Check", "check", 40))
    headers = [c["label"] for c in columns] + [h for h, k, w in extra]
    keys = [c["fieldname"] for c in columns] + [k for h, k, w in extra]
    types = [c["fieldtype"] for c in columns] + ["Rate" if k == "chf_rate" else ("Data" if k == "check" else "Currency") for h, k, w in extra]
    widths = [min(max(int(c.get("width", 100) / 7), 8), 40) for c in columns] + [w for h, k, w in extra]

    ws["A1"] = "{0} - {1}".format(title, doc.title)
    ws["A1"].font = Font(name=FONT, bold=True, size=12)
    ws["A2"] = ("{0} lines posted {1} .. {2} (delivery date open), with the VAT booked on them. "
                "MwSt = the invoice's taxes split over its lines. Base = company currency (EUR).").format(doctype, doc.start_date, doc.end_date)
    ws["A2"].font = GREY
    first, header_row, total_row = 6, 5, 3
    write_header(ws, header_row, headers)
    missing_rates = set()
    for r, line in enumerate(lines, first):
        month = str(line.get("posting_date"))[:7]
        rate = rates.get(month)
        line.chf_rate = None if line.currency == "CHF" else rate
        if line.currency == "CHF":
            line.net_chf, line.tax_chf = line.net_amount, line.tax_amount
        elif rate:
            line.net_chf, line.tax_chf = (line.base_net_amount or 0) * rate, (line.base_tax_amount or 0) * rate
        else:
            line.net_chf = line.tax_chf = None
            line.check = "No EUR->CHF exchange rate for {0}: no CHF amounts".format(month)
            missing_rates.add(month)
        if is_purchase:
            pretax_base = sum(v for acc, v in (line.base_tax_by_account or {}).items() if (acc or "")[:4] in PRETAX_ACCOUNTS)
            if line.tax_chf is None:
                line.pretax_chf = None
            elif line.base_tax_amount:
                line.pretax_chf = pretax_base * line.tax_chf / line.base_tax_amount
            else:
                line.pretax_chf = 0
        for col, (key, fieldtype) in enumerate(zip(keys, types), 1):
            value = line.get(key)
            cell = ws.cell(row=r, column=col, value=value)
            cell.font = NORMAL
            if fieldtype in ("Currency", "Float"):
                cell.number_format = NUM if fieldtype == "Currency" else "0.0"
            elif fieldtype == "Rate":
                cell.number_format = RATE
            elif fieldtype == "Date" and value:
                cell.number_format = "yyyy-mm-dd"
            if line.get("check"):
                cell.fill = WARN_FILL
    last = max(first + len(lines) - 1, first)
    # totals of the visible rows (SUBTOTAL ignores rows hidden by a filter);
    # only company currency and CHF columns, transaction currencies are mixed
    ws.cell(row=total_row, column=1, value="Total (visible rows)").font = BOLD
    cells = {}
    for col, key in enumerate(keys, 1):
        if key in ("base_net_amount", "base_tax_amount", "net_chf", "tax_chf", "pretax_chf"):
            c = ws.cell(row=total_row, column=col, value="=SUBTOTAL(9,{0}{1}:{0}{2})".format(col_letter(col), first, last))
            c.font = BOLD
            c.number_format = NUM
            c.fill = TOTAL_FILL
            # the full sum (independent of filters) for the summary
            cells[key] = "SUM('{0}'!{1}{2}:{1}{3})".format(title, col_letter(col), first, last)
    ws.auto_filter.ref = "A{0}:{1}{2}".format(header_row, col_letter(len(keys)), last)
    for col, width in enumerate(widths, 1):
        ws.column_dimensions[col_letter(col)].width = width
    ws.freeze_panes = "C{0}".format(first)
    warnings = ["{0}: no EUR->CHF exchange rate for {1}; those lines have no CHF amounts.".format(title, ", ".join(sorted(missing_rates)))] if missing_rates else []
    return {"cells": cells, "warnings": warnings, "lines": len(lines)}


def write_summary(ws, doc, stats, queries, generated, vk, ek):
    ws["A1"] = "VAT declaration report - {0}".format(doc.title)
    ws["A1"].font = Font(name=FONT, bold=True, size=13)
    info = [
        ("Declaration", doc.name),
        ("Company", doc.company),
        ("Period", "{0} .. {1}".format(doc.start_date, doc.end_date)),
        ("VAT type", doc.vat_type),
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
            warnings.append("Query viewVAT_{0} failed: {1}".format(code, s["error"][:200]))
        if s["empty"]:
            warnings.append("Code {0}: {1} row(s) with an empty total (usually a missing EUR->CHF exchange rate for the month); they are NOT counted.".format(code, s["empty"]))
    warnings += vk["warnings"] + ek["warnings"]
    for w in warnings:
        c = ws.cell(row=r, column=1, value="WARNING: " + w)
        c.font = RED
        r += 1
    r += 1
    write_header(ws, r, ["Code", "Field", "Measure", "Rate", "Declared", "Kontrolle MwSt (at submission)",
                         "Difference (Kontrolle MwSt - declared)", "Query version"])
    r += 1
    first_value_row = r
    meta = frappe.get_meta("VAT Declaration")
    rowof = {}
    rated = []      # (row) of amounts with a rate -> amount x rate
    tax_rows = []   # rows that are tax amounts (382/383)
    for code, fields in get_relevant_codes(doc):
        for fieldname, measure, ratefield in fields:
            rowof[fieldname] = r
            ws.cell(row=r, column=1, value=int(code))
            ws.cell(row=r, column=2, value="{0} ({1})".format(_(meta.get_label(fieldname)), fieldname))
            ws.cell(row=r, column=3, value="Total" if measure == "total" else "Tax")
            if ratefield:
                ws.cell(row=r, column=4, value=(doc.get(ratefield) or 0) / 100).number_format = "0.0%"
                rated.append(r)
            elif code in ("382", "383") and measure == "tax":
                tax_rows.append(r)
            ws.cell(row=r, column=5, value=doc.get(fieldname) or 0).font = BLUE
            if code in stats:
                value_col = "F" if measure == "total" else "G"
                ws.cell(row=r, column=6, value="=SUMIFS({0}!${1}:${1},{0}!$A:$A,$A{2})".format(KS, value_col, r))
                ws.cell(row=r, column=7, value="=F{0}-E{0}".format(r))
                ws.cell(row=r, column=8, value=queries[code].label)
            else:
                # no query: the value can only have been entered by hand
                ws.cell(row=r, column=6, value="=E{0}".format(r))
                ws.cell(row=r, column=8, value="no VAT query viewVAT_{0} - entered by hand; copied to the Kontrolle column".format(code))
            for c in (5, 6, 7):
                ws.cell(row=r, column=c).number_format = NUM
            r += 1
    for code, fieldname, label in MANUAL_FIELDS:
        rowof[fieldname] = r
        ws.cell(row=r, column=1, value=int(code))
        ws.cell(row=r, column=2, value="{0} ({1})".format(label, fieldname))
        ws.cell(row=r, column=3, value="Manual")
        ws.cell(row=r, column=5, value=doc.get(fieldname) or 0).font = BLUE
        ws.cell(row=r, column=6, value="=E{0}".format(r))
        ws.cell(row=r, column=8, value="entered by hand (no query); copied to the Kontrolle column")
        for c in (5, 6):
            ws.cell(row=r, column=c).number_format = NUM
        r += 1
    r += 1

    def ref(col, fieldname):
        return "{0}{1}".format(col, rowof[fieldname]) if fieldname in rowof else "0"

    def line(label, formula_for_col, bold=False):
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
        for col in "BEFG":
            ws["{0}{1}".format(col, r)].fill = TOTAL_FILL
        r += 1
        return r - 1

    taxable = [f for code, fields in get_relevant_codes(doc) for f, m, rf in fields if rf]
    line("Unassigned revenue: 200 - 205 - deductions (220..280) - taxable amounts; should be 0",
         lambda col: "=" + "-".join([ref(col, "total_revenue"), ref(col, "non_taxable_revenue")]
                                    + [ref(col, f) for f in REVENUE_DEDUCTIONS + ["misc"] + taxable]))
    tax_line = line("Total tax (399) = amounts x rate + Bezugssteuer",
                    lambda col: "=" + ("+".join(["{0}{1}*$D${1}".format(col, x) for x in rated] + ["{0}{1}".format(col, x) for x in tax_rows]) or "0"))
    pretax_line = line("Total pretax (479) = 400 + 405 + 410 - 415 - 420 + 470 + 471",
                       lambda col: "={0}+{1}+{2}-{3}-{4}+{5}+{6}".format(
                           ref(col, "pretax_material"), ref(col, "pretax_investments"), ref(col, "missing_pretax"),
                           ref(col, "pretax_correction_mixed"), ref(col, "pretax_correction_other"),
                           ref(col, "form_1050"), ref(col, "form_1055")))
    line("Payable tax (500) = 399 - 479", lambda col: "={0}{1}-{0}{2}".format(col, tax_line, pretax_line), bold=True)
    ws.cell(row=r, column=2, value="Payable tax stored on the declaration").font = GREY
    c = ws.cell(row=r, column=5, value=doc.payable_tax or 0)
    c.font = BLUE
    c.number_format = NUM
    last_value_row = r
    r += 2

    # cross-checks against the invoice lines (sheets VAT VK / VAT EK)
    ws.cell(row=r, column=1, value="Cross-checks against the invoice lines (sheets VAT VK / VAT EK, in CHF)").font = Font(name=FONT, bold=True, size=11)
    r += 1
    write_header(ws, r, ["Code", "Check", "", "", "Declared", "Invoice lines", "Difference (lines - declared)", "Note"])
    r += 1
    first_check_row = r
    checks = []
    if "total_revenue" in rowof and "net_chf" in vk["cells"]:
        checks.append((200, "Total revenue vs. net amount of all sales invoice lines (VAT VK)",
                       "=" + ref("E", "total_revenue"), "=" + vk["cells"]["net_chf"],
                       "should be 0; a difference means the declaration or viewVAT_200 does not cover all sales invoice lines "
                       "(e.g. invoice discounts: viewVAT_200 sums the amount before discount)", True))
    if ("pretax_material" in rowof or "pretax_investments" in rowof) and "pretax_chf" in ek["cells"]:
        # reverse charge (Bezugssteuer) is booked with a net tax of 0 on the purchase
        # invoice; viewVAT_405 adds it from the GL, the same amount as the tax of 382/383
        reverse_charge = "+".join("SUMIFS({0}!$G:$G,{0}!$A:$A,{1})".format(KS, c) for c in ("382", "383") if c in stats) or "0"
        checks.append(("400+405", "Pretax vs. input tax of the purchase invoice lines on the 400/405 accounts (VAT EK) + reverse charge tax (382/383 in Kontrolle)",
                       "={0}+{1}".format(ref("E", "pretax_material"), ref("E", "pretax_investments")),
                       "={0}+{1}".format(ek["cells"]["pretax_chf"], reverse_charge),
                       "should be 0; a difference can also come from journal entries booked directly on the input tax "
                       "accounts (viewVAT_405 includes them, see codes 400/405 in '{0}')".format(KONTROLLE), True))
    flagged = []
    for code, label, declared, lines_value, note, flag in checks:
        ws.cell(row=r, column=1, value=code)
        ws.cell(row=r, column=2, value=label).font = BOLD
        ws.cell(row=r, column=5, value=declared).number_format = NUM
        ws.cell(row=r, column=6, value=lines_value).number_format = NUM
        ws.cell(row=r, column=7, value="=F{0}-E{0}".format(r)).number_format = NUM
        ws.cell(row=r, column=8, value=note).font = GREY
        ws.cell(row=r, column=8).alignment = Alignment(wrap_text=True, vertical="top")
        if flag:
            flagged.append(r)
        r += 1
    r += 1

    # differences above the tolerance in red
    ws.conditional_formatting.add("G{0}:G{1}".format(first_value_row, last_value_row),
                                  FormulaRule(formula=["ABS(G{0})>{1}".format(first_value_row, TOLERANCE)], font=RED_BOLD))
    for fr in flagged:
        ws.conditional_formatting.add("G{0}".format(fr), FormulaRule(formula=["ABS(G{0})>{1}".format(fr, TOLERANCE)], font=RED_BOLD))

    notes = [
        "Declared = values on the submitted VAT declaration. Kontrolle MwSt = the VAT queries the declaration reads its values from, run at the moment of submission; the sheet '{0}' lists their rows (filter by Code).".format(KONTROLLE),
        "A difference means the value on the declaration was not (or no longer) what the query returns at submission, e.g. it was entered or changed by hand, or documents were booked after 'Get values' was pressed. Differences above {0:.2f} are red.".format(TOLERANCE),
        "The sheets VAT VK and VAT EK list all sales / purchase invoice lines of the period with the VAT booked on them, in EUR and in CHF (monthly EUR->CHF rate, as the VAT queries convert).",
        "The sheet 'VAT queries' holds the full text of every query used, so the numbers can be explained later even if the queries change.",
        "Blue numbers are values from the system; black numbers are formulas. Amounts in CHF unless marked otherwise.",
    ]
    for t in notes:
        ws.cell(row=r, column=1, value=t).font = GREY
        r += 1
    for col, width in zip("ABCDEFGH", (8, 52, 9, 7, 16, 18, 18, 58)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_col=1, max_col=1):
        if isinstance(row[0].value, int):
            row[0].alignment = Alignment(horizontal="left")
    # printable on one page width
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def write_query_sheet(wb, queries, prefix="viewVAT_"):
    ws = wb.create_sheet("VAT queries")
    for i, h in enumerate(("Code", "VAT query", "Version", "Query text"), 1):
        c = ws.cell(row=1, column=i, value=h)
        c.font = BOLD
        c.fill = HEADER_FILL
    r = 2
    for code, q in queries.items():
        ws.cell(row=r, column=1, value=int(code)).font = NORMAL
        ws.cell(row=r, column=2, value="{0}{1}".format(prefix, code)).font = NORMAL
        ws.cell(row=r, column=3, value=q.label if q else "does not exist").font = NORMAL
        c = ws.cell(row=r, column=4, value=q.query if q else None)
        c.font = Font(name="Courier New", size=9)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        for col in (1, 2, 3):
            ws.cell(row=r, column=col).alignment = Alignment(vertical="top", wrap_text=True)
        r += 1
    for col, width in zip("ABCD", (7, 16, 30, 140)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
