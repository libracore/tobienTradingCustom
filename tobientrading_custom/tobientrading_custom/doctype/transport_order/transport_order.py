# Copyright (c) 2025, libracore AG and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt
from tobientrading_custom.tobientrading_custom.utils import get_batch_info
from frappe.model.mapper import map_child_doc
from erpnext.stock.get_item_details import get_conversion_factor

# Same item mapping as erpnext.selling.doctype.sales_order.sales_order.make_delivery_note
SO_ITEM_TO_DN_ITEM = {
    "doctype": "Delivery Note Item",
    "field_map": {
        "rate": "rate",
        "name": "so_detail",
        "parent": "against_sales_order",
    },
}

# Per-unit pricing fields of a Delivery Note Item that must match the Sales Order
PRICING_FIELDS = (
    "price_list_rate", "base_price_list_rate",
    "margin_type", "margin_rate_or_amount", "rate_with_margin", "base_rate_with_margin",
    "discount_percentage", "discount_amount",
    "rate", "base_rate", "pricing_rules", "is_free_item",
)
PER_UNIT_FIELDS = (
    "price_list_rate", "base_price_list_rate", "rate_with_margin", "base_rate_with_margin",
    "discount_amount", "rate", "base_rate",
)

class TransportOrder(Document):
	pass

@frappe.whitelist()
def get_matching_batches(sales_order, sales_order_item):
    so_item_doc = frappe.get_doc("Sales Order Item", sales_order_item)
    item_doc = frappe.get_doc("Item", so_item_doc.item_code)
    batch_info = get_batch_info(so_item_doc.item_code, False)
    status = 'OK'
    # Get the required qty in the Item's stock UOM
    remaining_qty = so_item_doc.qty
    if so_item_doc.uom != item_doc.stock_uom:
        conv_factor = get_conversion_factor(so_item_doc.item_code, so_item_doc.uom)
        remaining_qty *= conv_factor
    # Starting with the oldest Batch, use as much as required
    batches = []
    for batch in batch_info:
        if batch.stock_uom != item_doc.stock_uom:
            conv_factor = get_conversion_factor(so_item_doc.item_code, batch.stock_uom)
            batch.qty *= conv_factor
        qty_to_use = min(batch.qty, remaining_qty)
        batches.append({
            'batch_no': batch.batch_no,
            'qty': qty_to_use,
            'uom': item_doc.stock_uom
        })
        remaining_qty -= qty_to_use
        if remaining_qty == 0:
            break
    if remaining_qty > 0:
        status = 'insufficient_stock'
    return {'status': status, 'batches': batches}

def set_uom_keep_pricing(dn_item, uom):
    """Switch a mapped DN item to another UOM (the Transport Order works in stock UOM),
    converting the per-unit prices so the price per stock unit stays as agreed."""
    old_factor = flt(dn_item.conversion_factor) or 1
    new_factor = flt(get_conversion_factor(dn_item.item_code, uom).get("conversion_factor")) or 1
    ratio = new_factor / old_factor
    dn_item.uom = uom
    dn_item.conversion_factor = new_factor
    for f in PER_UNIT_FIELDS:
        dn_item.set(f, flt(dn_item.get(f)) * ratio)
    if dn_item.margin_type == "Amount":
        dn_item.margin_rate_or_amount = flt(dn_item.margin_rate_or_amount) * ratio

@frappe.whitelist()
def create_delivery_note(transport_order):
    from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
    from erpnext.stock.doctype.packed_item.packed_item import make_packing_list

    to_doc = frappe.get_doc("Transport Order", transport_order)
    if to_doc.docstatus != 1:
        frappe.throw(_("The Transport Order must be submitted before creating a Delivery Note."))

    # A Transport Order may reference several Sales Orders (all for the same customer)
    # through the po_so_links table.
    sales_orders = [l.link_name for l in to_doc.po_so_links if l.link_doctype == "Sales Order"]
    if not sales_orders:
        frappe.throw(_("This Transport Order is not linked to a Sales Order."))

    # Build the Delivery Note header from the first Sales Order, but skip the item
    # mapping: we supply our own line items from the Transport Order instead.
    dn = make_delivery_note(sales_orders[0], kwargs={"skip_item_mapping": True})
    dn.transport_order = to_doc.name

    # Look up the items of every linked Sales Order so each Delivery Note line can be
    # mapped from its originating Sales Order Item.
    so_items = {}
    for so_name in sales_orders:
        so_doc = frappe.get_doc("Sales Order", so_name)
        for row in so_doc.items:
            so_items[row.name] = (row, so_doc)

    for item in to_doc.items:
        so_item, so_doc = so_items.get(item.sales_order_item) or (None, None)
        if so_item:
            # Map the Sales Order Item exactly like ERPNext's own SO -> DN mapping does:
            # every field the two child tables share is copied (price list rate, discount
            # and margin, pricing rules, description, tax template, warehouse, cost center,
            # project, weights, customer item code, ...), plus the SO back references.
            dn_item = map_child_doc(so_item, dn, SO_ITEM_TO_DN_ITEM, so_doc)
            # Quantity, UOM and batch come from the Transport Order
            dn_item.qty = flt(item.quantity)
            if item.uom and item.uom != so_item.uom:
                set_uom_keep_pricing(dn_item, item.uom)
        else:
            dn_item = dn.append("items", {})
            dn_item.item_code = item.item_code
            dn_item.qty = flt(item.quantity)
            dn_item.uom = item.uom
            dn_item.rate = item.rate
        # Per-item delivery date comes from the Transport Order
        dn_item.delivery_date = to_doc.delivery_date
        if item.batch:
            dn_item.use_serial_batch_fields = 1
            dn_item.batch_no = item.batch

    # Flesh out the manually added items (conversion factor, accounts, descriptions, ...)
    # and recompute totals now that the items are in place.
    dn.delivery_date = to_doc.delivery_date
    # Remember the pricing taken over from the Sales Order: set_missing_values may
    # overwrite the rate of rows with a batch (get_item_details re-prices by batch).
    pricing = {d.idx: {f: d.get(f) for f in PRICING_FIELDS} for d in dn.items if d.so_detail}
    dn.run_method("set_missing_values")
    for d in dn.items:
        if d.idx in pricing:
            d.update(pricing[d.idx])
    dn.run_method("calculate_taxes_and_totals")
    make_packing_list(dn)

    dn.insert(ignore_permissions=True)
    return dn.name
