"""Super-admin operations: users, PRO entitlements, scheduler & server status."""
import frappe
from frappe import _
from frappe.utils import get_url
from frappe.utils.scheduler import disable_scheduler, enable_scheduler, is_scheduler_disabled

from book_marketplace.auth.api.auth import _assert_admin


@frappe.whitelist()
def list_users_and_profiles(q="", kind="", status="", pro_only=0, limit=100):
    """Admin only: list users with their business profiles, roles and PRO flags."""
    _assert_admin()
    limit = max(1, min(int(limit or 100), 300))
    q_like = f"%{(q or '').strip()}%"

    conds = ["u.name != 'Guest'"]
    params = {}
    if (q or "").strip():
        conds.append(
            "(u.name LIKE %(q)s OR u.full_name LIKE %(q)s OR u.email LIKE %(q)s "
            "OR EXISTS (SELECT 1 FROM `tabBusinessProfile` bp WHERE bp.user = u.name "
            "AND (bp.business_name LIKE %(q)s OR bp.name LIKE %(q)s OR bp.city LIKE %(q)s)))"
        )
        params["q"] = q_like
    if kind:
        conds.append("EXISTS (SELECT 1 FROM `tabBusinessProfile` bp WHERE bp.user = u.name AND bp.profile_type = %(kind)s)")
        params["kind"] = kind
    if status:
        conds.append("EXISTS (SELECT 1 FROM `tabBusinessProfile` bp WHERE bp.user = u.name AND bp.status = %(status)s)")
        params["status"] = status
    if int(pro_only or 0) == 1:
        conds.append(
            "EXISTS (SELECT 1 FROM `tabBusinessProfile` bp WHERE bp.user = u.name "
            "AND (IFNULL(bp.verified_badge,0)=1 OR IFNULL(bp.enable_ai_photo_import,0)=1 OR IFNULL(bp.enable_price_sync,0)=1))"
        )

    where = " AND ".join(conds)
    users = frappe.db.sql(
        f"""
        SELECT u.name, u.email, u.full_name, u.enabled, u.user_type, u.creation, u.last_active
        FROM `tabUser` u
        WHERE {where}
        ORDER BY u.creation DESC
        LIMIT {limit}
        """,
        params,
        as_dict=True,
    )
    if not users:
        return []

    user_ids = [u.name for u in users]
    sm_rows = frappe.db.sql(
        "SELECT parent FROM `tabHas Role` WHERE role='System Manager' AND parenttype='User' AND parent IN %(u)s",
        {"u": user_ids},
    )
    sm_set = {r[0] for r in sm_rows}

    bp_rows = frappe.db.sql(
        """
        SELECT name, user, business_name, profile_type, status, city,
               IFNULL(verified_badge, 0) AS verified_badge,
               IFNULL(enable_ai_photo_import, 0) AS enable_ai_photo_import,
               IFNULL(enable_price_sync, 0) AS enable_price_sync
        FROM `tabBusinessProfile`
        WHERE user IN %(u)s
        ORDER BY creation DESC
        """,
        {"u": user_ids},
        as_dict=True,
    )
    by_user = {}
    for bp in bp_rows:
        by_user.setdefault(bp.user, []).append(bp)

    for u in users:
        u["is_admin"] = u.name == "Administrator" or u.name in sm_set
        u["profiles"] = by_user.get(u.name, [])
    return users


@frappe.whitelist()
def toggle_user_enabled(user, enabled):
    """Admin only: enable or disable a user account (never Administrator or current caller)."""
    _assert_admin()
    if not user or user in ("Administrator", "Guest", frappe.session.user):
        frappe.throw(_("This account cannot be disabled here."))
    val = 1 if int(enabled) else 0
    frappe.db.set_value("User", user, "enabled", val)
    frappe.db.commit()
    return {"user": user, "enabled": val}


@frappe.whitelist()
def set_profile_pro(profile_id, verified_badge=0, enable_ai_photo_import=0, enable_price_sync=0):
    """Admin only: update PRO / paid entitlements on a BusinessProfile."""
    _assert_admin()
    if not frappe.db.exists("BusinessProfile", profile_id):
        frappe.throw(_("Business profile not found."))
    vals = {
        "verified_badge": 1 if int(verified_badge) else 0,
        "enable_ai_photo_import": 1 if int(enable_ai_photo_import) else 0,
        "enable_price_sync": 1 if int(enable_price_sync) else 0,
    }
    frappe.db.set_value("BusinessProfile", profile_id, vals)
    frappe.db.commit()
    return {"profile_id": profile_id, **vals}


@frappe.whitelist()
def system_status():
    """Admin only: live site counts, scheduler state, key background jobs and recent errors."""
    _assert_admin()
    counts = {
        "books": frappe.db.count("Book"),
        "works": frappe.db.count("Work") if frappe.db.exists("DocType", "Work") else 0,
        "editions": frappe.db.count("Edition") if frappe.db.exists("DocType", "Edition") else 0,
        "publishers_approved": frappe.db.count("BusinessProfile", {"profile_type": "Publisher", "status": "Approved"}),
        "booksellers_approved": frappe.db.count("BusinessProfile", {"profile_type": "Bookseller", "status": "Approved"}),
        "profiles_pending": frappe.db.count("BusinessProfile", {"status": "Pending"}),
        "catalog_items": frappe.db.count("Business Catalog Item", {"is_active": 1}),
        "purchase_orders": frappe.db.count("Purchase Order Request"),
        "customer_orders": frappe.db.count("Customer Order"),
        "sales_orders": frappe.db.count("InternalOrder"),
        "users_enabled": frappe.db.count("User", {"enabled": 1, "name": ["not in", ["Guest", "Administrator"]]}),
        "users_disabled": frappe.db.count("User", {"enabled": 0, "name": ["not in", ["Guest", "Administrator"]]}),
    }
    jobs = frappe.db.sql(
        """
        SELECT name, method, frequency, stopped, last_execution
        FROM `tabScheduled Job Type`
        WHERE method LIKE '%book_marketplace%'
        ORDER BY last_execution DESC
        LIMIT 25
        """,
        as_dict=True,
    )
    errors = frappe.db.sql(
        """
        SELECT name, method, creation, LEFT(error, 300) AS error
        FROM `tabError Log`
        ORDER BY creation DESC
        LIMIT 15
        """,
        as_dict=True,
    )
    return {
        "site": frappe.local.site,
        "scheduler_enabled": not bool(is_scheduler_disabled()),
        "desk_url": f"{get_url()}/app",
        "counts": counts,
        "jobs": jobs,
        "recent_errors": errors,
    }


@frappe.whitelist()
def toggle_scheduler(enabled):
    """Admin only: enable or disable the Frappe background scheduler."""
    _assert_admin()
    if int(enabled):
        enable_scheduler()
    else:
        disable_scheduler()
    frappe.db.commit()
    return {"scheduler_enabled": not bool(is_scheduler_disabled())}
