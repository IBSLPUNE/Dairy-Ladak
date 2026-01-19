import frappe
from frappe import _
from frappe.exceptions import ValidationError
from erpnext.accounts.doctype.budget.budget import Budget


class CustomBudget(Budget):
    def validate(self):
        """
        ERPNext blocks Budget accounts unless root_type is Income/Expense.
        We allow ONLY Fixed Asset accounts also.
        """
        try:
            super().validate()
        except ValidationError as e:
            msg = str(e)

            # If error is the standard "not an Income or Expense account" one,
            # allow it only when ALL non-income/expense accounts are Fixed Asset.
            if "not an Income or Expense account" in msg:
                self._allow_only_fixed_asset_accounts()
                # if our check passes, return without rethrowing
                return

            # any other validation error must be raised
            raise

    def _allow_only_fixed_asset_accounts(self):
        """
        If user added Asset root_type accounts, only allow when account_type == Fixed Asset.
        Otherwise throw same ERP error.
        """
        for row in self.accounts:
            if not row.account:
                continue

            root_type, account_type = frappe.db.get_value(
                "Account", row.account, ["root_type", "account_type"]
            ) or (None, None)

            # ERP standard allowed
            if root_type in ("Income", "Expense"):
                continue

            # Our extra allowed case
            if root_type == "Asset" and account_type == "Fixed Asset":
                continue

            frappe.throw(
                _("Budget cannot be assigned against {0}, as it's not an Income or Expense account").format(
                    frappe.bold(row.account)
                )
            )
