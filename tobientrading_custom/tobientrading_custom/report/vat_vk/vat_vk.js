// Copyright (c) 2026, libracore AG and contributors
// For license information, please see license.txt
/* eslint-disable */

frappe.query_reports["VAT VK"] = {
    "filters": [
        {
            "fieldname": "company",
            "label": __("Company"),
            "fieldtype": "Link",
            "options": "Company",
            "default": frappe.defaults.get_default("Company"),
            "reqd": 1
        },
        {
            "fieldname": "start_date",
            "label": __("Start Date"),
            "fieldtype": "Date",
            "reqd": 1
        },
        {
            "fieldname": "end_date",
            "label": __("End Date"),
            "fieldtype": "Date",
            "reqd": 1
        },
        {
            "fieldname": "delivery_date_from",
            "label": __("Lieferdatum Von"),
            "fieldtype": "Date"
        },
        {
            "fieldname": "delivery_date_to",
            "label": __("Lieferdatum Bis"),
            "fieldtype": "Date"
        }
    ]
};
