"""Paid Pro feature checks for Kitab Bazaar Business Panel."""
import frappe
from frappe import _

WHATSAPP_CONTACT = "03003764818"


def has_paid_feature(profile_id, feature_field=None):
    """True when admin enabled the specific paid flag OR BusinessProfile.verified_badge (full Pro)."""
    if not profile_id or not frappe.db.exists("BusinessProfile", profile_id):
        return False
    if "System Manager" in frappe.get_roles():
        return True
    cols = ["verified_badge"]
    if feature_field and feature_field not in cols and frappe.db.has_column("BusinessProfile", feature_field):
        cols.append(feature_field)
    row = frappe.db.get_value("BusinessProfile", profile_id, cols, as_dict=True) or {}
    if int(row.get("verified_badge") or 0) == 1:
        return True
    if feature_field and int(row.get(feature_field) or 0) == 1:
        return True
    return False


def assert_paid_feature(profile_id, feature_field, label_ur, label_en):
    """Block access for unpaid accounts with a clear bilingual upgrade message."""
    if not has_paid_feature(profile_id, feature_field):
        frappe.throw(
            _("{0} ({1}) ایک پیڈ (Pro) سہولت ہے۔ فعال کروانے کے لیے ایڈمن سے رابطہ کریں (WhatsApp: {2})۔").format(
                label_ur, label_en, WHATSAPP_CONTACT
            ),
            frappe.PermissionError,
        )


@frappe.whitelist()
def get_paid_features(profile_id):
    """Return paid feature entitlements for the active business profile."""
    from book_marketplace.auth.api.auth import _assert_profile_access

    _assert_profile_access(profile_id, "catalog.view")
    is_pro = has_paid_feature(profile_id)
    ai_photo_import = has_paid_feature(profile_id, "enable_ai_photo_import")
    price_sync = has_paid_feature(profile_id, "enable_price_sync")
    ai_configured = False
    try:
        if frappe.db.exists("DocType", "AI Import Settings"):
            s = frappe.get_single("AI Import Settings")
            ai_configured = bool(int(s.get("enabled") or 0) and s.get_password("api_key", raise_exception=False))
    except Exception:
        ai_configured = False
    return {
        "is_pro": bool(is_pro),
        "ai_photo_import": bool(ai_photo_import),
        "price_sync": bool(price_sync),
        "ai_configured": bool(ai_configured),
        "contact_whatsapp": WHATSAPP_CONTACT,
    }
