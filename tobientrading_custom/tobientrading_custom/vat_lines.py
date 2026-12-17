# Copyright (c) 2026, libracore AG and contributors
# For license information, please see license.txt
#
# Invoice lines with the VAT that was actually booked on them, for the
# reports "VAT VK" (Sales Invoice) and "VAT EK" (Purchase Invoice).
#
# ERPNext stores the tax per invoice (one row per tax account), not per line.
# Each tax row is split over the invoice lines that it belongs to:
#   - the lines whose Item Tax Template uses the row's tax account, weighted by
#     net amount x template rate (for "On Net Total" this gives exactly the
#     tax ERPNext calculated per line; for an "Actual" import VAT row on a
#     placeholder line with net 0 the whole amount goes to that line),
#   - otherwise all lines of the invoice, weighted by net amount.
# So the lines of an invoice always add up to its booked tax, including
# credit notes (negative amounts) and invoices without any tax.

import frappe

SETTINGS = {
    "Sales Invoice": {
        "item": "Sales Invoice Item",
        "taxes": "Sales Taxes and Charges",
        "party": "customer",
        "party_name": "customer_name",
        "address": "customer_address",
        "extra": "",
    },
    "Purchase Invoice": {
        "item": "Purchase Invoice Item",
        "taxes": "Purchase Taxes and Charges",
        "party": "supplier",
        "party_name": "supplier_name",
        "address": "supplier_address",
        "extra": ", `inv`.`bill_no`, `inv`.`bill_date`",
    },
}


def get_vat_lines(doctype, filters):
    """All lines of submitted invoices of `doctype` posted in the period, with
    `tax_amount` (transaction currency), `base_tax_amount` (company currency)
    as booked, and `base_tax_by_account` ({tax account: company currency}). Filters: company, start_date, end_date (posting date, required),
    delivery_date_from, delivery_date_to (optional, on the line).
    With by_delivery_date, start_date/end_date select the lines by their delivery date
    instead (as the German VAT queries do); the tax is still split over all lines of
    each invoice."""
    s = SETTINGS[doctype]
    values = {"company": filters.get("company"), "start_date": filters.get("start_date"),
              "end_date": filters.get("end_date"), "doctype": doctype}
    if filters.get("by_delivery_date"):
        invoice_conditions = """`inv`.`docstatus` = 1
            AND `inv`.`company` = %(company)s
            AND `inv`.`name` IN (SELECT `parent` FROM `tab{item}`
                                 WHERE `delivery_date` >= %(start_date)s AND `delivery_date` <= %(end_date)s)""".format(item=s["item"])
        filters = frappe._dict(filters, delivery_date_from=filters.get("start_date"), delivery_date_to=filters.get("end_date"))
    else:
        invoice_conditions = """`inv`.`docstatus` = 1
            AND `inv`.`company` = %(company)s
            AND `inv`.`posting_date` >= %(start_date)s
            AND `inv`.`posting_date` <= %(end_date)s"""

    lines = frappe.db.sql("""
        SELECT
            `inv`.`name` AS `invoice`,
            `inv`.`posting_date`,
            `inv`.`currency`,
            `inv`.`base_grand_total`,
            `inv`.`tax_category`,
            `inv`.`tax_id`,
            `inv`.`{party}` AS `party`,
            `inv`.`{party_name}` AS `party_name`,
            `inv`.`{address}` AS `address_name`,
            `item`.`idx`,
            `item`.`delivery_date`,
            `item`.`item_code`,
            `item`.`item_name`,
            `item`.`item_tax_template`,
            `item`.`net_amount`,
            `item`.`base_net_amount`
            {extra}
        FROM `tab{item}` AS `item`
        JOIN `tab{doctype}` AS `inv` ON `inv`.`name` = `item`.`parent`
        WHERE {conditions}
        ORDER BY `inv`.`posting_date`, `inv`.`name`, `item`.`idx`
    """.format(party=s["party"], party_name=s["party_name"], address=s["address"], extra=s["extra"],
               item=s["item"], doctype=doctype, conditions=invoice_conditions), values, as_dict=True)
    if not lines:
        return []

    is_purchase = doctype == "Purchase Invoice"
    taxes = frappe.db.sql("""
        SELECT
            `tax`.`parent`,
            `tax`.`account_head`,
            {purchase_fields}
            `tax`.`tax_amount_after_discount_amount` AS `tax_amount`,
            `tax`.`base_tax_amount_after_discount_amount` AS `base_tax_amount`
        FROM `tab{taxes}` AS `tax`
        JOIN `tab{doctype}` AS `inv` ON `inv`.`name` = `tax`.`parent`
        WHERE `tax`.`parenttype` = %(doctype)s
          AND {conditions}
    """.format(taxes=s["taxes"], doctype=doctype, conditions=invoice_conditions,
               purchase_fields="`tax`.`category`, `tax`.`add_deduct_tax`," if is_purchase else ""),
        values, as_dict=True)

    templates = {}
    for d in frappe.db.sql("""SELECT `parent`, `tax_type`, `tax_rate` FROM `tabItem Tax Template Detail`""", as_dict=True):
        templates.setdefault(d.parent, {})[d.tax_type] = d.tax_rate or 0

    by_invoice = {}
    for line in lines:
        line.tax_amount = 0
        line.base_tax_amount = 0
        line.base_tax_by_account = {}
        rates = templates.get(line.item_tax_template) or {}
        line.tax_rate = max(rates.values()) if rates else 0
        by_invoice.setdefault(line.invoice, []).append(line)

    for tax in taxes:
        if is_purchase and tax.category == "Valuation":
            continue        # not part of the invoice's taxes total
        sign = -1 if is_purchase and tax.add_deduct_tax == "Deduct" else 1
        invoice_lines = by_invoice.get(tax.parent)
        if not invoice_lines:
            continue
        for line, share in get_shares(invoice_lines, tax.account_head, templates):
            line.tax_amount += sign * (tax.tax_amount or 0) * share
            line.base_tax_amount += sign * (tax.base_tax_amount or 0) * share
            line.base_tax_by_account[tax.account_head] = (line.base_tax_by_account.get(tax.account_head, 0)
                                                          + sign * (tax.base_tax_amount or 0) * share)

    date_from, date_to = filters.get("delivery_date_from"), filters.get("delivery_date_to")
    if date_from or date_to:
        date_from = date_from and frappe.utils.getdate(date_from)
        date_to = date_to and frappe.utils.getdate(date_to)
        lines = [l for l in lines if l.delivery_date
                 and (not date_from or l.delivery_date >= date_from)
                 and (not date_to or l.delivery_date <= date_to)]
    return lines


def get_shares(lines, account, templates):
    """[(line, share)] with shares summing up to 1."""
    candidates = [l for l in lines if account in (templates.get(l.item_tax_template) or {})]
    if candidates:
        weights = [(l.base_net_amount or 0) * templates[l.item_tax_template][account] for l in candidates]
        if not any(weights):
            weights = [l.base_net_amount or 0 for l in candidates]
    else:
        candidates = lines
        weights = [l.base_net_amount or 0 for l in candidates]
    total = sum(weights)
    if abs(total) < 1e-9:
        # nothing to weight by (e.g. all zero, or + and - cancelling out): split evenly
        weights = [1] * len(candidates)
        total = len(candidates)
    return [(l, w / total) for l, w in zip(candidates, weights)]


def get_addresses(names):
    """Address name -> one-line address (as the old query reports showed it)."""
    names = list({n for n in names if n})
    if not names:
        return {}
    return {a.name: ", ".join(p for p in (a.address_line1, a.address_line2, a.city, a.state, a.country, a.pincode) if p)
            for a in frappe.get_all("Address", filters={"name": ["in", names]},
                                    fields=["name", "address_line1", "address_line2", "city", "state", "country", "pincode"])}
