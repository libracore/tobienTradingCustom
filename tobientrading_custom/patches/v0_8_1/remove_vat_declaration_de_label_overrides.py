# Copyright (c) 2026, libracore AG and contributors
# For license information, please see license.txt
#
# Removes the label overrides on "VAT Declaration DE" (erpnextswiss) that were
# made in Customize Form in 2024. They only added the Kennzahl to the old,
# partly wrong English labels (e.g. "Pretax with UID 41" for Kz 41). erpnextswiss
# now labels every field after the official form USt 1 A, including the
# Kennzahl, and translates the labels to the official German wording; the
# overrides would hide both.
#
# A setter is only removed while it still holds its 2024 value, so a label
# changed since then is kept. Removed setters stay recoverable in Deleted
# Document.

import frappe

DOCTYPE = "VAT Declaration DE"
# field -> label set in 2024
OVERRIDES = {
    "amount_41": "Pretax with UID 41",
    "amount_43": "Pretax export 43",
    "amount_48": "Revenue without pretax 48",
    "amount_89": "IGE at 19%",
    "amount_93": "IGE at 7%",
    "amount_95": "IGE other rate",
    "tax_61": "Pretax IGE 61",
    "tax_62": "Pretax on import 62",
    "tax_66": "Pretax 66",
}


def execute():
    if not frappe.db.exists("DocType", DOCTYPE):
        return

    setters = frappe.db.sql("""
        SELECT `name`, `field_name`, `value`
        FROM `tabProperty Setter`
        WHERE `doc_type` = %s AND `property` = 'label'
    """, (DOCTYPE,), as_dict=True)

    removed = 0
    for s in setters:
        expected = OVERRIDES.get(s.field_name)
        if expected is None:
            continue
        if s.value != expected:
            print("Keeping label override {0}: {1!r} (changed since 2024)".format(s.name, s.value))
            continue
        frappe.delete_doc("Property Setter", s.name, ignore_permissions=True, force=True)
        removed += 1
        print("Removed label override {0}: {1!r}".format(s.name, s.value))

    if removed:
        frappe.clear_cache(doctype=DOCTYPE)
    print("Removed {0} label override(s) on {1}".format(removed, DOCTYPE))
