# Copyright (c) 2026, Galaxy Labs and contributors
# For license information, please see license.txt

# apps/galaxy/galaxy/doctype/expense_category/expense_category.py

import frappe
from frappe.model.document import Document


class ExpenseCategory(Document):
    def validate(self):
        # auto-create expense accounts for each company mapping row
        self._ensure_company_accounts()

    def _ensure_company_accounts(self):
        if not getattr(self, "accounts", None):
            return

        for row in self.accounts:
            if not row.company or not row.expense_root_account:
                continue

            # If already linked, ensure it exists
            if row.expense_account and frappe.db.exists("Account", row.expense_account):
                continue

            parent = frappe.get_doc("Account", row.expense_root_account)

            if parent.company != row.company:
                frappe.throw(
                    f"Expense Root Account company mismatch for row {row.idx}. "
                    f"Root Account company is {parent.company}, row company is {row.company}."
                )

            if not parent.is_group:
                frappe.throw(
                    f"Expense Root Account must be a Group account. "
                    f"'{row.expense_root_account}' is not a group."
                )

            account_name = self.category_name.strip()

            # Try to find an existing account under the same parent+company with same account_name
            existing = frappe.db.get_value(
                "Account",
                {
                    "account_name": account_name,
                    "parent_account": row.expense_root_account,
                    "company": row.company,
                },
                "name",
            )

            if existing:
                row.expense_account = existing
                continue

            acc = frappe.new_doc("Account")
            acc.account_name = account_name
            acc.company = row.company
            acc.parent_account = row.expense_root_account
            acc.is_group = 0
            # account_type is optional, but helps:
            acc.account_type = "Expense Account"

            acc.insert(ignore_permissions=True)
            row.expense_account = acc.name
