/* Copyright (C) libracore, 2026
 * https://www.libracore.com or https://git.libracore.io/libracore
 */

frappe.ui.form.on('VAT Declaration', {
    refresh: function(frm) {
        // the files are created automatically on submit; this creates them again
        // (e.g. if that failed, or for declarations submitted before)
        if (frm.doc.docstatus === 1
            && (frappe.user.has_role("System Manager") || frappe.user.has_role("Accounts Manager"))) {
            frm.add_custom_button(__("Create VAT report"), function() {
                frappe.confirm(
                    __("Create the VAT report (Excel) and the PDF again, with today's data and VAT queries? The existing files are kept."),
                    function() {
                        frappe.call({
                            method: "tobientrading_custom.tobientrading_custom.vat_declaration_report.regenerate_report",
                            args: { name: frm.doc.name },
                            freeze: true,
                            freeze_message: __("Creating VAT report..."),
                            callback: function(r) {
                                if (!r.exc) {
                                    frappe.show_alert({ message: __("VAT report created"), indicator: "green" });
                                    frm.reload_doc();
                                }
                            }
                        });
                    }
                );
            });
        }
    }
});
