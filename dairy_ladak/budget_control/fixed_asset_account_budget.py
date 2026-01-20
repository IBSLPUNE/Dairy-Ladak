import frappe
from frappe.utils import flt
from erpnext.accounts.utils import get_fiscal_year


# -------------------------
# Fiscal Year helpers
# -------------------------

def _get_fy(date, company):
    return get_fiscal_year(date, company=company)[0]


def _get_fy_dates(fy_name):
    fy = frappe.db.get_value("Fiscal Year", fy_name, ["year_start_date", "year_end_date"], as_dict=True)
    return (fy.year_start_date, fy.year_end_date) if fy else (None, None)


# -------------------------
# Budget dimension helpers
# -------------------------

def _get_budget_against_fields():
    """
    Budget.budget_against values vary by setup.
    We'll map common options to actual Budget fields.
    """
    return {
        "Cost Center": "cost_center",
        "Project": "project",
        "Department": "department",
    }


def _get_dimension_value(doc, row, dim_field):
    """
    Fetch dimension value from row first, then doc.
    """
    return getattr(row, dim_field, None) or getattr(doc, dim_field, None)


def _find_matching_budget(company, fiscal_year, dim_field, dim_value, account):
    """
    Find a submitted Budget for:
      company + fiscal_year + {dim_field} + account
    Return (budget_name, budget_amount) or (None, None)
    """
    if not dim_field or not dim_value:
        return (None, None)

    rows = frappe.db.sql(
        f"""
        SELECT b.name AS budget_name, ba.budget_amount
        FROM `tabBudget` b
        INNER JOIN `tabBudget Account` ba ON ba.parent = b.name
        WHERE b.docstatus = 1
          AND b.company = %s
          AND b.fiscal_year = %s
          AND b.{dim_field} = %s
          AND ba.account = %s
        ORDER BY b.modified DESC
        LIMIT 1
        """,
        (company, fiscal_year, dim_value, account),
        as_dict=True,
    )

    if not rows:
        return (None, None)

    return rows[0].budget_name, flt(rows[0].budget_amount)


def _get_budget_amount(company, fiscal_year, account, doc, row):
    """
    If budget exists for any of the supported budget_against dimensions,
    restrict. Priority:
      1) Project
      2) Department
      3) Cost Center
    (You can change priority easily.)
    """
    mapping = _get_budget_against_fields()

    # Preferred order you asked to support
    priority = ["Project", "Department", "Cost Center"]

    for against in priority:
        dim_field = mapping[against]
        dim_value = _get_dimension_value(doc, row, dim_field)
        if not dim_value:
            continue

        budget_name, budget_amount = _find_matching_budget(
            company=company,
            fiscal_year=fiscal_year,
            dim_field=dim_field,
            dim_value=dim_value,
            account=account,
        )

        if budget_amount is not None:
            return {
                "against": against,
                "dim_field": dim_field,
                "dim_value": dim_value,
                "budget_name": budget_name,
                "budget_amount": budget_amount,
            }

    return None  # no budget found => do not restrict


# -------------------------
# Committed Amount (PO)
# -------------------------

def _po_committed(company, fy_start, fy_end, dim_field, dim_value, fa_account, exclude_po=None):
    """
    Sum of submitted PO items in FY for same:
      custom_fixed_asset_account (or expense_account fallback)
      + dimension (project/department/cost_center)
    """
    use_custom = frappe.db.has_column("Purchase Order Item", "custom_fixed_asset_account")
    fieldname = "custom_fixed_asset_account" if use_custom else "expense_account"

    cond = ""
    params = [fa_account, company, fy_start, fy_end, dim_value]

    if exclude_po:
        cond = " AND poi.parent != %s "
        params.append(exclude_po)

    # Dimension may be in PO Item or in PO header depending on field
    # cost_center usually in item; project sometimes in item; department can be in item
    # We'll try in item first; if item column missing, fall back to header.
    item_has_dim = frappe.db.has_column("Purchase Order Item", dim_field)
    dim_expr = f"poi.{dim_field}" if item_has_dim else f"po.{dim_field}"

    used = frappe.db.sql(
        f"""
        SELECT SUM(poi.base_net_amount)
        FROM `tabPurchase Order Item` poi
        INNER JOIN `tabPurchase Order` po ON po.name = poi.parent
        WHERE po.docstatus = 1
          AND poi.{fieldname} = %s
          AND po.company = %s
          AND po.transaction_date BETWEEN %s AND %s
          AND {dim_expr} = %s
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


# -------------------------
# Validators
# -------------------------

def validate_mr(doc, method=None):
    posting_date = getattr(doc, "transaction_date", None) or getattr(doc, "posting_date", None)
    if not posting_date:
        return

    fy = _get_fy(posting_date, doc.company)
    fy_start, fy_end = _get_fy_dates(fy)
    if not fy_start or not fy_end:
        return

    for row in doc.items:
        fa_acc = getattr(row, "custom_fixed_asset_account", None)
        if not fa_acc:
            continue  # only enforce for fixed-asset rows

        budget_info = _get_budget_amount(doc.company, fy, fa_acc, doc, row)
        if not budget_info:
            continue  # no budget => no restriction

        committed = _po_committed(
            company=doc.company,
            fy_start=fy_start,
            fy_end=fy_end,
            dim_field=budget_info["dim_field"],
            dim_value=budget_info["dim_value"],
            fa_account=fa_acc,
            exclude_po=None,
        )

        current = _mr_line_amount(row)
        after = committed + current

        if after > budget_info["budget_amount"]:
            frappe.throw(
                f"""
                <b>Fixed Asset Budget Exceeded</b><br><br>
                Budget: <b>{budget_info["budget_name"]}</b><br>
                Budget Against: <b>{budget_info["against"]}</b> = <b>{budget_info["dim_value"]}</b><br>
                Fixed Asset Account: <b>{fa_acc}</b><br>
                Fiscal Year: <b>{fy}</b><br><br>
                Budget Amount: <b>{budget_info["budget_amount"]}</b><br>
                Committed (Submitted PO): <b>{committed}</b><br>
                This MR Est.: <b>{current}</b><br>
                After Submit: <b>{after}</b><br>
                """
            )


def validate_po(doc, method=None):
    fy = _get_fy(doc.transaction_date, doc.company)
    fy_start, fy_end = _get_fy_dates(fy)
    if not fy_start or not fy_end:
        return

    for row in doc.items:
        fa_acc = getattr(row, "custom_fixed_asset_account", None)
        if not fa_acc:
            continue

        budget_info = _get_budget_amount(doc.company, fy, fa_acc, doc, row)
        if not budget_info:
            continue

        committed = _po_committed(
            company=doc.company,
            fy_start=fy_start,
            fy_end=fy_end,
            dim_field=budget_info["dim_field"],
            dim_value=budget_info["dim_value"],
            fa_account=fa_acc,
            exclude_po=doc.name,
        )

        current = flt(row.base_net_amount)
        after = committed + current

        if after > budget_info["budget_amount"]:
            frappe.throw(
                f"""
                <b>Fixed Asset Budget Exceeded</b><br><br>
                Budget: <b>{budget_info["budget_name"]}</b><br>
                Budget Against: <b>{budget_info["against"]}</b> = <b>{budget_info["dim_value"]}</b><br>
                Fixed Asset Account: <b>{fa_acc}</b><br>
                Fiscal Year: <b>{fy}</b><br><br>
                Budget Amount: <b>{budget_info["budget_amount"]}</b><br>
                Committed (Submitted PO): <b>{committed}</b><br>
                This PO Line: <b>{current}</b><br>
                After Submit: <b>{after}</b><br>
                """
            )
