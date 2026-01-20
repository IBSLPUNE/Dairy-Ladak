import frappe
from frappe import _
from frappe.exceptions import ValidationError
from erpnext.accounts.doctype.budget.budget import Budget


ALLOWED_ASSET_TYPES = {"Fixed Asset", "Capital Work in Progress"}  # keep only Fixed Asset if you want


def _is_allowed_asset_account(account: str) -> bool:
    """
    Allow if this account OR any parent has account_type Fixed Asset / CWIP,
    and belongs to Asset root tree.
    """
    current = account
    for _ in range(30):
        if not current:
            break

        data = frappe.db.get_value(
            "Account",
            current,
            ["root_type", "account_type", "parent_account"],
            as_dict=True,
        ) or {}

        root_type = data.get("root_type")
        account_type = data.get("account_type")
        parent = data.get("parent_account")

        if root_type and root_type != "Asset":
            return False

        if account_type in ALLOWED_ASSET_TYPES:
            return True

        current = parent

    return False


def _custom_validate_budget_accounts(doc: Budget):
    """
    Our rule:
      - Income / Expense => OK
      - Asset => OK only if Fixed Asset/CWIP (self or parent)
      - Else => throw custom message
    """
    for row in doc.accounts:
        if not row.account:
            continue

        info = frappe.db.get_value(
            "Account",
            row.account,
            ["root_type", "account_type"],
            as_dict=True,
        ) or {}

        root_type = info.get("root_type")
        account_type = info.get("account_type")

        if root_type in ("Income", "Expense"):
            continue

        if root_type == "Asset" and _is_allowed_asset_account(row.account):
            continue

        frappe.throw(
            _(
                "Budget cannot be assigned against {0}. "
                "Allowed only: Income, Expense, Fixed Asset and CWIP accounts. "
                "(Detected Root Type: {1}, Account Type: {2})"
            ).format(
                frappe.bold(row.account),
                frappe.bold(root_type or "-"),
                frappe.bold(account_type or "-"),
            )
        )


class CustomBudget(Budget):
    def validate(self):
        """
        ERPNext v15.84 throws 'not an Income or Expense account' inside validate().
        We catch ONLY that and apply our custom validation.
        """
        try:
            super().validate()
        except ValidationError as e:
            msg = str(e)

            # Only intercept the specific ERPNext restriction
            if "not an Income or Expense account" in msg:
                _custom_validate_budget_accounts(self)
                return

            raise
