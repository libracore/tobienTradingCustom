# -*- coding: utf-8 -*-
# Copyright (c) 2026, libracore AG and contributors
# For license information, please see license.txt
"""Company-specific values for a purchase document whose company was changed.

ERPNext only partly follows a company change on a draft purchase document: it
swaps the naming series (our tobien_common.js), the party account and, in
theory, the billing/shipping address, but item rows keep the warehouse, cost
center, expense account and item tax template of the previous company, and the
tax table keeps the previous company's tax rows. Saving or submitting then
fails (or posts to the wrong company). See issue #95.

``get_company_switch_values`` returns, for the document's (new) company, the
values to apply; the client (tobien_common.js ``apply_company_defaults``) only
sets them. Values that already belong to the new company are kept, so a
deliberate choice of the user survives.
"""

import json

import frappe
from erpnext.setup.doctype.company.company import get_default_company_address
from erpnext.stock.get_item_details import get_item_details

# header and item fields that carry a company-bound value
HEADER_WAREHOUSE_FIELDS = ("set_warehouse", "rejected_warehouse", "set_from_warehouse")
ITEM_WAREHOUSE_FIELDS = ("warehouse", "rejected_warehouse", "from_warehouse")


def _company_of(doctype, name):
	if not name:
		return None
	return frappe.get_cached_value(doctype, name, "company")


def _is_foreign(doctype, name, company):
	"""True if ``name`` is set and belongs to another company than ``company``."""
	value_company = _company_of(doctype, name)
	return bool(value_company) and value_company != company


def _is_company_address(address):
	return bool(
		address
		and frappe.db.exists(
			"Dynamic Link",
			{"parenttype": "Address", "parent": address, "link_doctype": "Company"},
		)
	)


@frappe.whitelist()
def get_company_switch_values(doc):
	"""Return ``{"header": {field: value}, "items": {row_name: {field: value}},
	"remove_taxes": [row_name, ...]}`` with the changes that make the draft ``doc``
	consistent with ``doc.company``."""
	if isinstance(doc, str):
		doc = json.loads(doc)
	doc = frappe._dict(doc)
	company = doc.company
	meta = frappe.get_meta(doc.doctype)
	header = {}

	# billing address: always our own (new) company's primary address. Do not keep
	# the current one just because it is (also) linked to the new company.
	if meta.has_field("billing_address"):
		billing = get_default_company_address(company, "is_primary_address") or ""
		if billing != (doc.billing_address or ""):
			header["billing_address"] = billing

	# shipping address: replace our own company addresses (and an empty field) by
	# the new company's shipping address; a third-party stock location stays
	if meta.has_field("shipping_address"):
		current = doc.shipping_address
		if not current or _is_company_address(current):
			shipping = get_default_company_address(company, "is_shipping_address") or ""
			if shipping != (current or ""):
				header["shipping_address"] = shipping

	# header warehouses of another company: clear, the item rows get their own
	for field in HEADER_WAREHOUSE_FIELDS:
		if meta.has_field(field) and _is_foreign("Warehouse", doc.get(field), company):
			header[field] = ""

	# a tax template of another company: clear it (the rows are handled below)
	if meta.has_field("taxes_and_charges") and _is_foreign(
		meta.get_options("taxes_and_charges"), doc.taxes_and_charges, company
	):
		header["taxes_and_charges"] = ""

	company_cost_center = frappe.get_cached_value("Company", company, "cost_center")
	if meta.has_field("cost_center") and _is_foreign("Cost Center", doc.cost_center, company):
		header["cost_center"] = company_cost_center or ""

	# what the header looks like once the changes above are applied
	effective = dict(doc)
	effective.update(header)

	items = {}
	for row in doc.get("items") or []:
		row = frappe._dict(row)
		row_meta = frappe.get_meta(row.doctype)
		changes = {}
		defaults = _get_item_defaults(row, effective) if row.item_code else {}

		# rejected/from warehouses have no company default: clear them if foreign
		for field in ITEM_WAREHOUSE_FIELDS[1:]:
			if row_meta.has_field(field) and _is_foreign("Warehouse", row.get(field), company):
				changes[field] = ""

		# warehouse, cost center, expense account: replace a foreign value by the new
		# company's default; also fill an empty one (e.g. emptied by an earlier switch
		# to a company without a default) when there is a default
		for field, link_doctype, fallback in (
			("warehouse", "Warehouse", None),
			("cost_center", "Cost Center", company_cost_center),
			("expense_account", "Account", None),
			# setting it makes ERPNext add the matching tax rows of the new company
			("item_tax_template", "Item Tax Template", None),
		):
			if not row_meta.has_field(field):
				continue
			current = row.get(field)
			new_value = defaults.get(field) or fallback or ""
			if _is_foreign(link_doctype, current, company) or (not current and new_value):
				if new_value != (current or ""):
					changes[field] = new_value

		if changes:
			items[row.name] = changes

	# tax rows booked on another company's account (from the old tax template or
	# from the old item tax templates) cannot be saved: remove them
	remove_taxes = [
		row.get("name")
		for row in doc.get("taxes") or []
		if _is_foreign("Account", row.get("account_head"), company)
	]

	return {"header": header, "items": items, "remove_taxes": remove_taxes}


def _get_item_defaults(row, doc):
	"""Warehouse, cost center and expense account ERPNext would pick for this item
	if it were added now, to a document of ``doc.company``."""
	args = {
		"item_code": row.item_code,
		"company": doc.get("company"),
		"doctype": doc.get("doctype"),
		"name": doc.get("name"),
		"child_doctype": row.doctype,
		"child_docname": row.name,
		"supplier": doc.get("supplier"),
		"currency": doc.get("currency"),
		"conversion_rate": doc.get("conversion_rate") or 1,
		"price_list": doc.get("buying_price_list"),
		"price_list_currency": doc.get("price_list_currency"),
		"plc_conversion_rate": doc.get("plc_conversion_rate") or 1,
		"qty": row.qty or 1,
		"uom": row.uom,
		"stock_uom": row.stock_uom,
		"conversion_factor": row.conversion_factor or 1,
		"set_warehouse": doc.get("set_warehouse"),
		"cost_center": doc.get("cost_center"),
		"project": doc.get("project"),
		"is_subcontracted": doc.get("is_subcontracted"),
		"update_stock": doc.get("update_stock"),
		# the item tax template is chosen by tax category, date and net rate
		"tax_category": doc.get("tax_category"),
		"bill_date": doc.get("bill_date"),
		"net_rate": row.net_rate or row.rate,
		"base_net_rate": row.base_net_rate or row.base_rate,
		"posting_date": doc.get("posting_date"),
		"transaction_date": doc.get("transaction_date") or doc.get("posting_date"),
		"ignore_pricing_rule": 1,
	}
	try:
		details = get_item_details(args)
	except Exception:
		# e.g. a disabled item: leave its values to the user (and the save validation)
		frappe.clear_messages()
		return {}
	return {
		k: details.get(k) for k in ("warehouse", "cost_center", "expense_account", "item_tax_template")
	}
