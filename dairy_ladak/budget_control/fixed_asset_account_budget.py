import frappe
from frappe.utils import flt
from erpnext.accounts.utils import get_fiscal_year


def _get_fy(date, company):
    return get_fiscal_year(date, company=company)[0]


def _get_fy_dates(fy_name):
    fy = frappe.db.get_value("Fiscal Year", fy_name, ["year_start_date", "year_end_date"], as_dict=True)
    return (fy.year_start_date, fy.year_end_date) if fy else (None, None)


def _get_budget(company, fiscal_year, cost_center, account):
    res = frappe.db.sql(
        """
        SELECT ba.budget_amount
        FROM `tabBudget` b
        INNER JOIN `tabBudget Account` ba ON ba.parent = b.name
        WHERE b.docstatus=1
          AND b.company=%s
          AND b.fiscal_year=%s
          AND b.cost_center=%s
          AND ba.account=%s
        LIMIT 1
        """,
        (company, fiscal_year, cost_center, account),
        as_dict=True,
    )
    return flt(res[0].budget_amount) if res else None


def _po_committed(company, fy_start, fy_end, cost_center, account, exclude_po=None):
    cond = ""
    params = [account, cost_center, company, fy_start, fy_end]
    if exclude_po:
        cond = " AND poi.parent != %s "
        params.append(exclude_po)

    used = frappe.db.sql(
        f"""
        SELECT SUM(poi.base_net_amount)
        FROM `tabPurchase Order Item` poi
        INNER JOIN `tabPurchase Order` po ON po.name = poi.parent
        WHERE po.docstatus=1
          AND poi.custom_fixed_asset_account=%s
          AND poi.cost_center=%s
          AND po.company=%s
          AND po.transaction_date BETWEEN %s AND %s
          {cond}
        """,
        params,
    )[0][0] or 0
    return flt(used)


def _mr_line_amount(row):
    amount = flt(getattr(row, "amount", 0))
    if amount:
        return amount
    qty = flt(getattr(row, "qty", 0))
    rate = flt(getattr(row, "rate", 0)) or flt(getattr(row, "estimated_rate", 0))
    return qty * rate


def validate_mr(doc, method=None):
    posting_date = getattr(doc, "transaction_date", None) or getattr(doc, "posting_date", None)
    fy = _get_fy(posting_date, doc.company)
    fy_start, fy_end = _get_fy_dates(fy)

    for row in doc.items:
        fa_acc = getattr(row, "custom_fixed_asset_account", None)
        if not fa_acc:
            continue  # only enforce if field is filled

        cost_center = getattr(row, "cost_center", None) or getattr(doc, "cost_center", None)
        if not cost_center:
            continue

        budget = _get_budget(doc.company, fy, cost_center, fa_acc)
        if budget is None:
            continue  # only restrict if budget exists

        committed = _po_committed(doc.company, fy_start, fy_end, cost_center, fa_acc)
        current = _mr_line_amount(row)
        after = committed + current

        if after > budget:
            frappe.throw(
                f"""
                <b>Fixed Asset Budget Exceeded</b><br><br>
                Fixed Asset Account: <b>{fa_acc}</b><br>
                Cost Center: <b>{cost_center}</b><br>
                Fiscal Year: <b>{fy}</b><br><br>
                Budget: <b>{budget}</b><br>
                Committed (Submitted PO): <b>{committed}</b><br>
                This MR Est.: <b>{current}</b><br>
                After Submit: <b>{after}</b><br>
                """
            )


def validate_po(doc, method=None):
    fy = _get_fy(doc.transaction_date, doc.company)
    fy_start, fy_end = _get_fy_dates(fy)

    for row in doc.items:
        fa_acc = getattr(row, "custom_fixed_asset_account", None)
        if not fa_acc:
            continue

        cost_center = getattr(row, "cost_center", None) or getattr(doc, "cost_center", None)
        if not cost_center:
            continue

        budget = _get_budget(doc.company, fy, cost_center, fa_acc)
        if budget is None:
            continue

        committed = _po_committed(doc.company, fy_start, fy_end, cost_center, fa_acc, exclude_po=doc.name)
        current = flt(row.base_net_amount)
        after = committed + current

        if after > budget:
            frappe.throw(
                f"""
                <b>Fixed Asset Budget Exceeded</b><br><br>
                Fixed Asset Account: <b>{fa_acc}</b><br>
                Cost Center: <b>{cost_center}</b><br>
                Fiscal Year: <b>{fy}</b><br><br>
                Budget: <b>{budget}</b><br>
                Committed (Submitted PO): <b>{committed}</b><br>
                This PO Line: <b>{current}</b><br>
                After Submit: <b>{after}</b><br>
                """
            )
