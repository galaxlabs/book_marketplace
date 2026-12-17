import frappe
from frappe import _
from frappe.utils import flt


BUYER_FIELDS = ["name", "user", "avatar", "full_name", "phone", "email", "default_address", "city", "country", "status"]
SELLER_FIELDS = ["name", "user", "profile_type", "business_name", "business_name_local", "business_name_spelling", "status", "logo", "banner_image", "business_description", "public_message", "phone", "email", "address", "city", "country", "fbr_ntn", "whatsapp", "website", "facebook", "instagram", "youtube", "tiktok"]
PAYMENT_FIELDS = ["name", "order", "buyer_profile", "seller_profile", "amount", "payment_method", "reference_no", "payment_date", "screenshot", "notes", "status", "creation"]


def _get_owned_business_profile(profile_id):
    doc = frappe.get_doc("BusinessProfile", profile_id)
    if doc.user != frappe.session.user and "System Manager" not in frappe.get_roles():
        from book_marketplace.auth.permissions import assert_access
        assert_access(profile_id, "settings.manage")
    return doc


def _get_or_create_buyer_profile():
    if frappe.session.user == "Guest":
        frappe.throw(_("Login is required."), frappe.PermissionError)
    existing = frappe.db.get_value("BuyerProfile", {"user": frappe.session.user}, "name")
    if existing:
        return frappe.get_doc("BuyerProfile", existing)
    user = frappe.get_doc("User", frappe.session.user)
    doc = frappe.get_doc({
        "doctype": "BuyerProfile",
        "user": frappe.session.user,
        "full_name": user.full_name or user.first_name or frappe.session.user,
        "email": user.email,
        "status": "Active",
    })
    doc.insert(ignore_permissions=True)
    return doc


@frappe.whitelist()
def get_my_buyer_profile():
    doc = _get_or_create_buyer_profile()
    return {field: doc.get(field) for field in BUYER_FIELDS}


@frappe.whitelist()
def update_buyer_profile(full_name=None, phone=None, email=None, default_address=None, city=None, country=None, avatar=None):
    doc = _get_or_create_buyer_profile()
    for field, value in {
        "full_name": full_name,
        "phone": phone,
        "email": email,
        "default_address": default_address,
        "city": city,
        "country": country,
        "avatar": avatar,
    }.items():
        if value is not None:
            setattr(doc, field, value)
    doc.save(ignore_permissions=True)
    return {field: doc.get(field) for field in BUYER_FIELDS}


def _social_value(field, value):
    """A social link as the store page will open it: a WhatsApp number as digits (03xx… becomes 923xx…), anything
    else as a full https:// address. An empty value clears it."""
    import re
    v = (value or "").strip()
    if not v:
        return None
    if field == "whatsapp":
        digits = re.sub(r"\D", "", v)
        if digits.startswith("0") and len(digits) == 11:
            digits = "92" + digits[1:]
        if not 10 <= len(digits) <= 15:
            frappe.throw(_("Write the WhatsApp number with digits, for example 03001234567."))
        return digits
    if len(v) > 140:
        frappe.throw(_("The link is too long."))
    if not re.match(r"^https?://", v, re.I):
        v = "https://" + v.lstrip("/")
    if not re.match(r"^https?://[^\s/$.?#].[^\s]*$", v, re.I):
        frappe.throw(_("This does not look like a link: {0}").format(value))
    return v


@frappe.whitelist()
def update_business_profile(profile_id, business_name=None, business_name_local=None, business_name_spelling=None, logo=None, banner_image=None, business_description=None, public_message=None, phone=None, email=None, address=None, city=None, country=None, fbr_ntn=None,
                            whatsapp=None, website=None, facebook=None, instagram=None, youtube=None, tiktok=None,
                            stamp_image=None, signature_image=None):
    doc = _get_owned_business_profile(profile_id)
    for field, value in {"whatsapp": whatsapp, "website": website, "facebook": facebook,
                         "instagram": instagram, "youtube": youtube, "tiktok": tiktok}.items():
        if value is not None:
            doc.set(field, _social_value(field, value))
    if fbr_ntn is not None:
        # the tax number (NTN): printed on the letterhead whenever it is filled in
        import re
        ntn = (fbr_ntn or "").strip()
        if ntn and not re.fullmatch(r"[0-9][0-9-]{5,19}", ntn):
            frappe.throw(_("Write the NTN as digits, for example 1234567-8."))
        doc.fbr_ntn = ntn or None
    for field, value in {
        "business_name": business_name,
        "business_name_local": business_name_local,
        "business_name_spelling": business_name_spelling,
        "logo": logo,
        "banner_image": banner_image,
        # stamp and signature pictures for prints (uploaded in the Design Studio)
        "stamp_image": stamp_image,
        "signature_image": signature_image,
        "business_description": business_description,
        "public_message": public_message,
        "phone": phone,
        "email": email,
        "address": address,
        "city": city,
        "country": country,
    }.items():
        if value is not None:
            setattr(doc, field, value)
    doc.save(ignore_permissions=True)
    return {field: doc.get(field) for field in SELLER_FIELDS}


# Bank accounts are managed in auth/api/auth.py (list_bank_accounts, add_bank_account, ...).


@frappe.whitelist()
def create_payment_transaction(amount, payment_method, seller_profile=None, order=None, reference_no=None, payment_date=None, screenshot=None, notes=None):
    buyer = _get_or_create_buyer_profile()
    if not flt(amount) > 0:
        frappe.throw(_("Payment amount must be greater than zero."))
    if seller_profile and not frappe.db.exists("BusinessProfile", seller_profile):
        frappe.throw(_("Seller profile not found."))
    doc = frappe.get_doc({
        "doctype": "PaymentTransaction",
        "order": order,
        "buyer_profile": buyer.name,
        "seller_profile": seller_profile,
        "amount": amount,
        "payment_method": payment_method,
        "reference_no": reference_no,
        "payment_date": payment_date or frappe.utils.today(),
        "screenshot": screenshot,
        "notes": notes,
        "status": "Pending",
    })
    doc.insert(ignore_permissions=True)
    return {field: doc.get(field) for field in PAYMENT_FIELDS}


@frappe.whitelist()
def list_my_payments():
    buyer = _get_or_create_buyer_profile()
    return frappe.get_all("PaymentTransaction", filters={"buyer_profile": buyer.name}, fields=PAYMENT_FIELDS, order_by="creation desc")
