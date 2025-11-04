import frappe
from erpnext.accounts.doctype.budget.budget import Budget

class CustomBudget(Budget):
    def validate_accounts(self):
        account_list = []
        for d in self.get("accounts"):
            if d.account:
                account_details = frappe.get_cached_value(
                    "Account", d.account, ["is_group", "company", "report_type"], as_dict=1
                )
                if account_details.is_group:
                    frappe.throw(_("Budget cannot be assigned against Group Account {0}").format(d.account))
                elif account_details.company != self.company:
                    frappe.throw(
                        _("Account {0} does not belongs to company {1}").format(d.account, self.company)
                    )
                elif account_details.report_type != "Profit and Loss":
                    pass
                if d.account in account_list:
                    frappe.throw(_("Account {0} has been entered multiple times").format(d.account))
                else:
                    account_list.append(d.account)

