# ------------------------------------------------------------
# FILE: apps/dairy_ladak/dairy_ladak/budget_control/fixed_asset_account_budget.py
# ------------------------------------------------------------

import frappe
from frappe.utils import flt
from erpnext.accounts.utils import get_fiscal_year
from erpnext.stock.doctype.material_request.material_request import make_purchase_order as erp_make_purchase_order



# -------------------------
# Fiscal Year helpers
# -------------------------

def _get_fy(date, company):
    return get_fiscal_year(date, company=company)[0]


def _get_fy_dates(fy_name):
    fy = frappe.db.get_value(
        "Fiscal Year",
        fy_name,
        ["year_start_date", "year_end_date"],
        as_dict=True
    )
    return (fy.year_start_date, fy.year_end_date) if fy else (None, None)


# -------------------------
# Budget dimension helpers
# -------------------------

def _get_budget_against_fields():
    return {
        "Cost Center": "cost_center",
        "Project": "project",
        "Department": "department",
    }


def _get_dimension_value(doc, row, dim_field):
    return getattr(row, dim_field, None) or getattr(doc, dim_field, None)


def _find_matching_budget(company, fiscal_year, dim_field, dim_value, account):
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
    Enforce budget if found. Priority:
      1) Project
      2) Department
      3) Cost Center
    """
    mapping = _get_budget_against_fields()
    priority = ["Project", "Department", "Cost Center"]

    for against in priority:
        dim_field = mapping.get(against)
        if not dim_field:
            continue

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

    return None


# -------------------------
# Committed Amount (MR only)
# -------------------------

def _mr_committed(company, fy_start, fy_end, dim_field, dim_value, fa_account, exclude_mr=None):
    """
    Sum ONLY submitted Material Requests (docstatus=1).
    This will enforce MR budget separately.
    """
    if not frappe.db.has_column("Material Request Item", "custom_fixed_asset_account"):
        return 0

    cond = ""
    params = [fa_account, company, fy_start, fy_end, dim_value]

    if exclude_mr:
        cond = " AND mri.parent != %s "
        params.append(exclude_mr)

    item_has_dim = frappe.db.has_column("Material Request Item", dim_field)
    dim_expr = f"mri.{dim_field}" if item_has_dim else f"mr.{dim_field}"

    used = frappe.db.sql(
        f"""
        SELECT SUM(mri.amount)
        FROM `tabMaterial Request Item` mri
        INNER JOIN `tabMaterial Request` mr ON mr.name = mri.parent
        WHERE mr.docstatus = 1
          AND mri.custom_fixed_asset_account = %s
          AND mr.company = %s
          AND mr.transaction_date BETWEEN %s AND %s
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
# Committed Amount (PO only)
# -------------------------

def _po_committed(company, fy_start, fy_end, dim_field, dim_value, fa_account, exclude_po=None):
    """
    Sum ONLY submitted Purchase Orders (docstatus=1).
    This will enforce PO budget separately.
    """
    use_custom = frappe.db.has_column("Purchase Order Item", "custom_fixed_asset_account")
    fieldname = "custom_fixed_asset_account" if use_custom else "expense_account"

    cond = ""
    params = [fa_account, company, fy_start, fy_end, dim_value]

    if exclude_po:
        cond = " AND poi.parent != %s "
        params.append(exclude_po)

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


# -------------------------
# Workflow trigger helpers
# -------------------------

def _is_draft_to_pending(doc, pending_state="Pending for Approval"):
    if doc.docstatus != 0:
        return False

    prev = doc.get_doc_before_save()
    prev_state = getattr(prev, "workflow_state", None) if prev else None
    curr_state = getattr(doc, "workflow_state", None)

    return (prev_state == "Draft" and curr_state == pending_state)


def validate_mr_on_send_for_approval(doc, method=None):
    if _is_draft_to_pending(doc, pending_state="Pending for Approval"):
        validate_mr(doc, method)


def validate_po_on_send_for_approval(doc, method=None):
    if _is_draft_to_pending(doc, pending_state="Pending for Approval"):
        validate_po(doc, method)


# -------------------------
# Validators (MR / PO separately)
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
            continue

        budget_info = _get_budget_amount(doc.company, fy, fa_acc, doc, row)
        if not budget_info:
            continue

        committed_mr = _mr_committed(
            company=doc.company,
            fy_start=fy_start,
            fy_end=fy_end,
            dim_field=budget_info["dim_field"],
            dim_value=budget_info["dim_value"],
            fa_account=fa_acc,
            exclude_mr=doc.name,  # don't count current MR
        )

        current = _mr_line_amount(row)
        after = committed_mr + current
        remaining = budget_info["budget_amount"] - committed_mr

        if after > budget_info["budget_amount"]:
            frappe.throw(
                f"""
                <b>MR Fixed Asset Budget Exceeded</b><br><br>
                Budget: <b>{budget_info["budget_name"]}</b><br>
                Budget Against: <b>{budget_info["against"]}</b> = <b>{budget_info["dim_value"]}</b><br>
                Fixed Asset Account: <b>{fa_acc}</b><br>
                Fiscal Year: <b>{fy}</b><br><br>

                Budget Amount: <b>{budget_info["budget_amount"]}</b><br>
                Remaining Budget (MR): <b>{remaining}</b><br><br>

                Committed (Submitted MR): <b>{committed_mr}</b><br>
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

        committed_po = _po_committed(
            company=doc.company,
            fy_start=fy_start,
            fy_end=fy_end,
            dim_field=budget_info["dim_field"],
            dim_value=budget_info["dim_value"],
            fa_account=fa_acc,
            exclude_po=doc.name,  # don't count current PO
        )

        current = flt(row.base_net_amount)
        after = committed_po + current
        remaining = budget_info["budget_amount"] - committed_po

        if after > budget_info["budget_amount"]:
            frappe.throw(
                f"""
                <b>PO Fixed Asset Budget Exceeded</b><br><br>
                Budget: <b>{budget_info["budget_name"]}</b><br>
                Budget Against: <b>{budget_info["against"]}</b> = <b>{budget_info["dim_value"]}</b><br>
                Fixed Asset Account: <b>{fa_acc}</b><br>
                Fiscal Year: <b>{fy}</b><br><br>

                Budget Amount: <b>{budget_info["budget_amount"]}</b><br>
                Remaining Budget (PO): <b>{remaining}</b><br><br>

                Committed (Submitted PO): <b>{committed_po}</b><br>
                This PO Line: <b>{current}</b><br>
                After Submit: <b>{after}</b><br>
                """
            )
            
@frappe.whitelist()
def make_purchase_order(source_name, target_doc=None):
    """
    Override standard 'Create → Purchase Order' from Material Request.
    Force PO Item rate to match MR Item rate.
    """
    from erpnext.stock.doctype.material_request.material_request import make_purchase_order as erp_make_purchase_order

    po = erp_make_purchase_order(source_name, target_doc)

    mr_items = frappe.get_all(
        "Material Request Item",
        filters={"parent": source_name},
        fields=["name", "rate"]
    )
    mr_rate_by_row = {d.name: flt(d.rate) for d in mr_items}

    for item in (po.get("items") or []):
        mr_row = getattr(item, "material_request_item", None)
        if mr_row and mr_row in mr_rate_by_row:
            item.rate = mr_rate_by_row[mr_row]
            if hasattr(item, "price_list_rate"):
                item.price_list_rate = item.rate

    po.set_missing_values()
    po.calculate_taxes_and_totals()
    return po
