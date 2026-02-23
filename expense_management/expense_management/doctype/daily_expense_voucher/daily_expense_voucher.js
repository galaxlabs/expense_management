// Copyright (c) 2026, Galaxy Labs and contributors
// For license information, please see license.txt

// frappe.ui.form.on("Daily Expense Voucher", {
// 	refresh(frm) {

// 	},
// });
frappe.ui.form.on("Daily Expense Voucher", {
  async onload(frm) {
    await frm.events.apply_policy_defaults(frm);
  },

  async refresh(frm) {
    // also run on refresh to handle new docs / reload
    if (frm.is_new()) {
      await frm.events.apply_policy_defaults(frm);
    }
  },

  async apply_policy_defaults(frm) {
    if (!frm.doc.company) return;

    // fetch single policy or first policy record (works with Single and non-single)
    const pol = await frm.events.get_policy(frm);
    if (!pol) return;

    // set header defaults (only if empty)
    if (!frm.doc.funding_account && pol.default_funding_account) {
      await frm.set_value("funding_account", pol.default_funding_account);
    }
    if (!frm.doc.cost_center && pol.default_cost_center) {
      await frm.set_value("cost_center", pol.default_cost_center);
    }
    if (!frm.doc.mode_of_payment && pol.default_mode_of_payment) {
      await frm.set_value("mode_of_payment", pol.default_mode_of_payment);
    }

    // push cost center into lines if empty
    if (frm.doc.cost_center && Array.isArray(frm.doc.items)) {
      frm.doc.items.forEach(row => {
        if (!row.cost_center) row.cost_center = frm.doc.cost_center;
      });
      frm.refresh_field("items");
    }
  },

  async get_policy(frm) {
    // 1) Try SINGLE doctype first
    try {
      const r1 = await frappe.call("frappe.client.get_single", { doctype: "Expense Policy" });
      return r1.message || null;
    } catch (e) {
      // ignore -> not single
    }

    // 2) Otherwise fetch first record
    const r2 = await frappe.call("frappe.client.get_list", {
      doctype: "Expense Policy",
      fields: ["name", "default_funding_account", "default_cost_center", "default_mode_of_payment"],
      limit_page_length: 1
    });

    if (r2.message && r2.message.length) {
      const name = r2.message[0].name;
      const r3 = await frappe.call("frappe.client.get", { doctype: "Expense Policy", name });
      return r3.message || null;
    }

    return null;
  }
});