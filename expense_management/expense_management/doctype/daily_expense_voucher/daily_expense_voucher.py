# Copyright (c) 2026, Galaxy Labs and contributors
# For license information, please see license.txt

# apps/expense_management/expense_management/expense_management/doctype/daily_expense_voucher/daily_expense_voucher.py
# (Use the path of the ACTIVE app/controller)

import frappe
from frappe.model.document import Document
from frappe.utils import flt, getdate, now_datetime


class DailyExpenseVoucher(Document):
    def validate(self):
        # IMPORTANT: apply policy defaults first (so cost_center/funding_account auto-fill)
        self._apply_policy_defaults()

        self._set_defaults_to_lines()
        self._set_expense_accounts()
        self._validate_required_dimensions()
        self._calculate_total()
        self._validate_budget_daily()

    def on_submit(self):
        # Auto post if enabled on voucher
        if flt(getattr(self, "post_on_submit", 0)) == 1:
            self._create_and_submit_journal_entry()

    def on_cancel(self):
        self._cancel_linked_journal_entry()

    # --------------------------
    # Policy
    # --------------------------

    def _policy(self):
        """Return Expense Policy doc if exists.
        Supports:
        - Single Expense Policy
        - Non-single Expense Policy without company field
        - Per-company policy if company field exists later
        """
        if not frappe.db.exists("DocType", "Expense Policy"):
            return None

        meta = frappe.get_meta("Expense Policy")
        fields = {df.fieldname for df in meta.fields}

        # per-company policy (if later you add company field)
        if "company" in fields and getattr(self, "company", None):
            name = frappe.db.get_value("Expense Policy", {"company": self.company}, "name")
            return frappe.get_doc("Expense Policy", name) if name else None

        # single doctype policy
        try:
            if meta.issingle:
                return frappe.get_single("Expense Policy")
        except Exception:
            pass

        # non-single (no company field) -> first record
        name = frappe.db.get_value("Expense Policy", {}, "name")
        return frappe.get_doc("Expense Policy", name) if name else None

    def _apply_policy_defaults(self):
        """Auto-fill defaults so accountant does not set them manually every time."""
        pol = self._policy()
        if not pol:
            return

        # funding_account default
        if not getattr(self, "funding_account", None) and getattr(pol, "default_funding_account", None):
            self.funding_account = pol.default_funding_account

        # mode_of_payment default
        if not getattr(self, "mode_of_payment", None) and getattr(pol, "default_mode_of_payment", None):
            self.mode_of_payment = pol.default_mode_of_payment

        # default cost_center on voucher (then lines inherit)
        if not getattr(self, "cost_center", None) and getattr(pol, "default_cost_center", None):
            self.cost_center = pol.default_cost_center

        # default post_on_submit (optional)
        if getattr(self, "post_on_submit", None) is None and getattr(pol, "default_post_on_submit", None) is not None:
            self.post_on_submit = pol.default_post_on_submit

    # --------------------------
    # Line defaults + mapping
    # --------------------------

    def _set_defaults_to_lines(self):
        if not getattr(self, "items", None):
            return

        for d in self.items:
            # voucher defaults -> line
            if not getattr(d, "cost_center", None) and getattr(self, "cost_center", None):
                d.cost_center = self.cost_center

            if not getattr(d, "branch", None) and getattr(self, "branch", None):
                d.branch = self.branch

            if not getattr(d, "department", None) and getattr(self, "department", None):
                d.department = self.department

            if not getattr(d, "project", None) and getattr(self, "project", None):
                d.project = self.project

    def _get_category_account_for_company(self, category_name: str, company: str) -> str:
        # IMPORTANT: This assumes the child table doctype is "Expense Category Account"
        # and stored on "Expense Category" with Table field "accounts"
        # In child rows: parent = Expense Category name

        rows = frappe.get_all(
            "Expense Category Account",
            filters={"parent": category_name, "company": company},
            fields=["expense_account"],
            limit=1,
        )

        if rows and rows[0].get("expense_account"):
            return rows[0]["expense_account"]

        frappe.throw(f"Expense Category '{category_name}' has no Account mapping for company '{company}'.")

    def _set_expense_accounts(self):
        if not getattr(self, "company", None):
            frappe.throw("Company is required.")

        if not getattr(self, "items", None):
            frappe.throw("Add at least one expense line.")

        for d in self.items:
            if not getattr(d, "expense_category", None):
                frappe.throw(f"Row {d.idx}: Expense Category is required.")

            d.expense_account = self._get_category_account_for_company(d.expense_category, self.company)

    # --------------------------
    # Validations
    # --------------------------

    def _validate_required_dimensions(self):
        # Category-level dimension enforcement
        for d in self.items:
            cat = frappe.get_cached_doc("Expense Category", d.expense_category)

            def _req(flag_field, label, value):
                if flt(getattr(cat, flag_field, 0)) and not value:
                    frappe.throw(f"Row {d.idx}: {label} is required for category '{cat.category_name}'.")

            _req("cost_center_required", "Cost Center", getattr(d, "cost_center", None))
            _req("branch_required", "Branch", getattr(d, "branch", None))
            _req("department_required", "Department", getattr(d, "department", None))
            _req("project_required", "Project", getattr(d, "project", None))

        # Optional attachment threshold from policy
        pol = self._policy()
        if pol and flt(getattr(pol, "require_attachment_over", 0)) > 0:
            threshold = flt(pol.require_attachment_over)
            for d in self.items:
                if flt(getattr(d, "amount", 0)) > threshold and not getattr(d, "attachment", None):
                    frappe.throw(f"Row {d.idx}: Attachment is required for amount > {threshold}.")

    def _calculate_total(self):
        self.total_amount = sum(flt(getattr(d, "amount", 0)) for d in (self.items or []))

    # --------------------------
    # Budget validation (DAILY)
    # --------------------------

    def _find_best_budget(self, line):
        vdate = getdate(self.voucher_date)

        budgets = frappe.get_all(
            "Expense Budget",
            filters={
                "company": self.company,
                "is_active": 1,
                "period_type": "Daily",
                "start_date": ("<=", vdate),
                "end_date": (">=", vdate),
            },
            fields=["name", "cost_center", "branch", "department", "project"],
        )

        if not budgets:
            return None

        def score(b):
            s = 0
            for key in ["cost_center", "branch", "department", "project"]:
                if b.get(key):
                    s += 1
            return s

        candidates = []
        for b in budgets:
            if b.get("cost_center") and b["cost_center"] != getattr(line, "cost_center", None):
                continue
            if b.get("branch") and b["branch"] != getattr(line, "branch", None):
                continue
            if b.get("department") and b["department"] != getattr(line, "department", None):
                continue
            if b.get("project") and b["project"] != getattr(line, "project", None):
                continue
            candidates.append(b)

        if not candidates:
            return None

        candidates.sort(key=score, reverse=True)
        return candidates[0]["name"]

    def _budget_amount_for_category(self, budget_name: str, category: str) -> float:
        amt = frappe.db.get_value(
            "Expense Budget Line",
            {"parent": budget_name, "expense_category": category},
            "budget_amount",
        )
        return flt(amt)

    def _used_amount_today(self, category: str, line) -> float:
        vdate = getdate(self.voucher_date)

        cost_center = getattr(line, "cost_center", None)
        branch = getattr(line, "branch", None)
        department = getattr(line, "department", None)
        project = getattr(line, "project", None)

        used = frappe.db.sql(
            """
            SELECT COALESCE(SUM(l.amount), 0)
            FROM `tabDaily Expense Voucher` p
            INNER JOIN `tabDaily Expense Line` l ON l.parent = p.name
            WHERE p.docstatus = 1
              AND p.company = %s
              AND p.voucher_date = %s
              AND l.expense_category = %s
              AND COALESCE(l.cost_center, '') = COALESCE(%s, '')
              AND COALESCE(l.branch, '') = COALESCE(%s, '')
              AND COALESCE(l.department, '') = COALESCE(%s, '')
              AND COALESCE(l.project, '') = COALESCE(%s, '')
              AND p.name != %s
            """,
            (self.company, vdate, category, cost_center, branch, department, project, self.name or ""),
        )[0][0]

        return flt(used)

    def _validate_budget_daily(self):
        pol = self._policy()
        if pol and getattr(pol, "enforcement_mode", "") == "No Budget Check":
            return

        enforcement = getattr(pol, "enforcement_mode", "Warn + Override") if pol else "Warn + Override"

        override_roles = set()
        if pol and getattr(pol, "override_roles", None):
            override_roles = {r.role for r in pol.override_roles if r.role}

        for d in self.items or []:
            budget_name = self._find_best_budget(d)
            if not budget_name:
                continue

            budget_amt = self._budget_amount_for_category(budget_name, d.expense_category)
            if budget_amt <= 0:
                continue

            used = self._used_amount_today(d.expense_category, d)
            new_total = used + flt(getattr(d, "amount", 0))

            if new_total > budget_amt:
                msg = (
                    f"Row {d.idx}: Daily budget exceeded for '{d.expense_category}'. "
                    f"Budget={budget_amt}, Used={used}, This={flt(d.amount)}, After={new_total}. "
                    f"(Budget: {budget_name})"
                )

                if enforcement == "Hard Stop":
                    frappe.throw(msg)

                # Warn + Override
                user_roles = set(frappe.get_roles(frappe.session.user))
                can_override = bool(override_roles.intersection(user_roles))

                if not can_override:
                    frappe.throw(msg + " Only authorized roles can override.")

                if not getattr(self, "budget_override_reason", None):
                    frappe.throw(msg + " Enter Budget Override Reason to proceed.")

                self.budget_override_by = frappe.session.user
                self.budget_override_on = now_datetime()

    # --------------------------
    # Posting (Journal Entry)
    # --------------------------

    def _create_and_submit_journal_entry(self):
        if getattr(self, "journal_entry", None) and frappe.db.exists("Journal Entry", self.journal_entry):
            return

        # ensure policy defaults applied (funding_account)
        if not getattr(self, "funding_account", None):
            self._apply_policy_defaults()

        if not getattr(self, "funding_account", None):
            frappe.throw("Funding Account is required (set it in Expense Policy default_funding_account).")

        je = frappe.new_doc("Journal Entry")
        je.voucher_type = "Journal Entry"
        je.company = self.company
        je.posting_date = self.voucher_date
        je.user_remark = f"Daily Expense Voucher: {self.name}"

        total = 0.0
        for d in self.items or []:
            amt = flt(getattr(d, "amount", 0))
            if amt <= 0:
                continue
            total += amt

            je.append(
                "accounts",
                {
                    "account": d.expense_account,
                    "debit_in_account_currency": amt,
                    "credit_in_account_currency": 0,
                    "cost_center": getattr(d, "cost_center", None),
                    "branch": getattr(d, "branch", None),
                    "department": getattr(d, "department", None),
                    "project": getattr(d, "project", None),
                    "user_remark": (getattr(d, "description", None) or getattr(d, "notes", None) or "")[:140],
                },
            )

        # credit funding account
        je.append(
            "accounts",
            {
                "account": self.funding_account,
                "debit_in_account_currency": 0,
                "credit_in_account_currency": total,
                "cost_center": getattr(self, "cost_center", None) or (self.items[0].cost_center if self.items else None),
            },
        )

        je.insert(ignore_permissions=True)
        je.submit()

        self.db_set("journal_entry", je.name)
        self.db_set("posting_status", "Posted")

    def _cancel_linked_journal_entry(self):
        if not getattr(self, "journal_entry", None):
            return

        if not frappe.db.exists("Journal Entry", self.journal_entry):
            self.db_set("posting_status", "Not Posted")
            return

        je = frappe.get_doc("Journal Entry", self.journal_entry)
        if je.docstatus == 1:
            je.cancel()

        self.db_set("posting_status", "Not Posted")