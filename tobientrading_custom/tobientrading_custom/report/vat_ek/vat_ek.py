# Copyright (c) 2026, libracore AG and contributors
# For license information, please see license.txt
#
# Purchase invoice lines of a period with the VAT booked on them
# (see tobientrading_custom.tobientrading_custom.vat_lines).

import frappe
from frappe import _

from tobientrading_custom.tobientrading_custom.vat_lines import get_vat_lines, get_addresses


def execute(filters=None):
    filters = frappe._dict(filters or {})
    return get_columns(), get_data(filters)


def get_columns():
    return [
        {"label": _("ID"), "fieldname": "invoice", "fieldtype": "Link", "options": "Purchase Invoice", "width": 150},
        {"label": _("Delivery Date"), "fieldname": "delivery_date", "fieldtype": "Date", "width": 110},
        {"label": _("Currency"), "fieldname": "currency", "fieldtype": "Link", "options": "Currency", "width": 80},
        {"label": _("Net Amount"), "fieldname": "net_amount", "fieldtype": "Currency", "options": "currency", "width": 120},
        {"label": _("Base Net Amount"), "fieldname": "base_net_amount", "fieldtype": "Currency", "width": 130},
        {"label": _("Tax Rate"), "fieldname": "tax_rate", "fieldtype": "Float", "width": 80},
        {"label": _("MwSt"), "fieldname": "tax_amount", "fieldtype": "Currency", "options": "currency", "width": 110},
        {"label": _("Base MwSt"), "fieldname": "base_tax_amount", "fieldtype": "Currency", "width": 110},
        {"label": _("Grand Total"), "fieldname": "base_grand_total", "fieldtype": "Currency", "width": 120},
        {"label": _("Tax Template"), "fieldname": "item_tax_template", "fieldtype": "Link", "options": "Item Tax Template", "width": 200},
        {"label": _("Tax Category"), "fieldname": "tax_category", "fieldtype": "Data", "width": 200},
        {"label": _("Item"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 100},
        {"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 200},
        {"label": _("Tax ID"), "fieldname": "tax_id", "fieldtype": "Data", "width": 150},
        {"label": _("Invoice"), "fieldname": "bill_no", "fieldtype": "Data", "width": 150},
        {"label": _("Invoice Date"), "fieldname": "bill_date", "fieldtype": "Date", "width": 150},
        {"label": _("Address"), "fieldname": "address", "fieldtype": "Data", "width": 300},
        {"label": _("Supplier Name"), "fieldname": "party_name", "fieldtype": "Data", "width": 200},
        {"label": _("Supplier"), "fieldname": "party", "fieldtype": "Link", "options": "Supplier", "width": 150},
        {"label": _("Pos"), "fieldname": "idx", "fieldtype": "Int", "width": 50},
    ]


def get_data(filters):
    lines = get_vat_lines("Purchase Invoice", filters)
    addresses = get_addresses(l.address_name for l in lines)
    for l in lines:
        l.address = addresses.get(l.address_name)
    return lines
