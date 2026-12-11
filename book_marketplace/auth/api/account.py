"""Account claim and login email change.

Account claim: many businesses were set up by the administrator with a stand-in login (placeholder-...@example.com).
The administrator makes a one-time link for such a business and sends it to the business (for example on WhatsApp).
The person who opens it writes their real email and a password, and the login becomes theirs: the stand-in user is
renamed to the real email, so every book, list and record already linked to the business stays with it.

Login email change: a signed-in person gives their password and the new email. When the site can send email, a code
goes to the new address and the change waits for it; until email sending is set up, the password is the proof.
Both changes are written as comments on the business profile and the user, so there is a record of who changed what.
"""
import random
import secrets

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import now_datetime, validate_email_address
from frappe.utils.password import check_password

PLACEHOLDER_PREFIX = "placeholder-"
CLAIM_PATH = "/claim?token={0}"
CODE_MINUTES = 15


def _is_admin():
    return "System Manager" in frappe.get_roles()


def _assert_admin():
    if not _is_admin():
        frappe.throw(_("Only an administrator can do this."), frappe.PermissionError)


def _is_placeholder(user):
    return bool(user) and user.lower().startswith(PLACEHOLDER_PREFIX)


def _clean_email(email):
    email = (email or "").strip().lower()
    if not email or not validate_email_address(email) or _is_placeholder(email):
        frappe.throw(_("Write a correct email address."))
    return email


def _note(doctype, name, text):
    """A comment on the record: the audit trail of account changes."""
    frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": doctype,
                    "reference_name": name, "content": text}).insert(ignore_permissions=True)


def _move_login(old_user, new_email):
    """Rename the user to the new email. Every link to the user (business, team, orders, owner fields) follows."""
    from frappe.model.rename_doc import rename_doc
    # Frappe's own after_rename of User also renames Notification Settings and checks the session's write right,
    # which a guest (claim link) or the user themself does not have: the rename runs as Administrator.
    current = frappe.session.user
    frappe.set_user("Administrator")
    try:
        rename_doc("User", old_user, new_email, force=True, ignore_permissions=True, show_alert=False)
    finally:
        frappe.set_user(new_email if current == old_user else current)
    frappe.db.set_value("User", new_email, "email", new_email)
    for p in frappe.get_all("BusinessProfile", filters={"user": new_email}, fields=["name", "email"], limit_page_length=0):
        if not p.email or p.email.lower() == old_user.lower():
            frappe.db.set_value("BusinessProfile", p.name, "email", new_email)
    frappe.db.sql("update `tabBuyerProfile` set email=%s where user=%s", (new_email, new_email))
    frappe.db.sql("update `tabBusinessMember` set email=%s where user=%s", (new_email, new_email))


# ---------- account claim ----------

def _claim_row(profile_id):
    return frappe.db.get_value("BusinessProfile", profile_id,
                               ["name", "business_name", "profile_type", "user", "phone", "whatsapp", "claim_token",
                                "claim_link_created_on", "claimed_on"], as_dict=True)


@frappe.whitelist()
def create_claim_link(profile_id, renew=0):
    """Administrator: the one-time link for a business that still has a stand-in login.
    The same link is returned again unless renew is set; renewing makes the old link stop working."""
    _assert_admin()
    row = _claim_row(profile_id)
    if not row:
        frappe.throw(_("Business not found."), frappe.DoesNotExistError)
    if not _is_placeholder(row.user):
        frappe.throw(_("This business already has its own login: {0}").format(row.user))
    token = row.claim_token
    if not token or str(renew) in ("1", "true", "True"):
        token = secrets.token_urlsafe(32)
        frappe.db.set_value("BusinessProfile", profile_id, {"claim_token": token, "claim_link_created_on": now_datetime()})
        _note("BusinessProfile", profile_id, f"Account claim link made by {frappe.session.user}.")
    return {"profile": profile_id, "business_name": row.business_name, "claim_path": CLAIM_PATH.format(token)}


@frappe.whitelist()
def claim_links(profile_type="Publisher", make_missing=0):
    """Administrator: every business of this type that still has a stand-in login, with its phone and link.
    make_missing=1 makes a link for those that have none yet."""
    _assert_admin()
    filters = {"user": ["like", PLACEHOLDER_PREFIX + "%"]}
    if profile_type:
        filters["profile_type"] = profile_type
    rows = frappe.get_all("BusinessProfile", filters=filters,
                          fields=["name", "business_name", "profile_type", "phone", "whatsapp", "claim_token",
                                  "claim_link_created_on"], order_by="business_name asc", limit_page_length=0)
    make = str(make_missing) in ("1", "true", "True")
    out = []
    for r in rows:
        token = r.claim_token
        if not token and make:
            token = create_claim_link(r.name)["claim_path"].split("token=", 1)[1]
        out.append({"profile": r.name, "business_name": r.business_name, "profile_type": r.profile_type,
                    "phone": r.phone or "", "whatsapp": r.whatsapp or "",
                    "claim_path": CLAIM_PATH.format(token) if token else "",
                    "books": frappe.db.count("Book", {"publisher": r.name})})
    return out


def _profile_by_token(token):
    name = frappe.db.get_value("BusinessProfile", {"claim_token": token}, "name") if token else None
    row = _claim_row(name) if name else None
    if not row or not _is_placeholder(row.user):
        frappe.throw(_("This link is not valid or was already used."), frappe.DoesNotExistError)
    return row


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=30, seconds=600)
def claim_info(token):
    """What the claim page shows: the business and how many books carry its name."""
    row = _profile_by_token(token)
    return {"business_name": row.business_name, "profile_type": row.profile_type,
            "books": frappe.db.count("Book", {"publisher": row.name}),
            "signed_in_as": "" if frappe.session.user == "Guest" else frappe.session.user}


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=10, seconds=600)
def accept_claim(token, email=None, full_name=None, password=None):
    """Take over the business.
    A new email: the stand-in login becomes this email with this name and password.
    An email that already has an account: that person must be signed in; the business moves to their login and the
    stand-in login is switched off."""
    row = _profile_by_token(token)
    old_user = row.user
    if frappe.session.user != "Guest" and not email:
        email = frappe.session.user
    email = _clean_email(email)

    if frappe.db.exists("User", email):
        if frappe.session.user != email:
            frappe.throw(_("{0} already has an account. Sign in with it first, then open this link again.").format(email),
                         frappe.PermissionError)
        frappe.db.set_value("BusinessProfile", row.name, "user", email)
        if not frappe.db.get_value("BusinessProfile", row.name, "email"):
            frappe.db.set_value("BusinessProfile", row.name, "email", email)
        if not frappe.db.exists("BusinessProfile", {"user": old_user}):
            frappe.db.set_value("User", old_user, "enabled", 0)
        user = email
    else:
        name = (full_name or "").strip()
        if not name or not password:
            frappe.throw(_("Write your name and choose a password."))
        others = frappe.get_all("BusinessProfile", filters={"user": old_user, "name": ["!=", row.name]}, pluck="name")
        if others:
            frappe.throw(_("This stand-in login is shared with other businesses. Ask the administrator."))
        _move_login(old_user, email)
        u = frappe.get_doc("User", email)
        u.first_name = name[:80]
        u.last_name = ""
        u.enabled = 1
        u.new_password = password
        u.save(ignore_permissions=True)
        user = email

    from book_marketplace.auth.api.auth import _ensure_buyer, _grant_profile_role
    _ensure_buyer(user, frappe.db.get_value("User", user, "full_name") or "", user)
    _grant_profile_role(user, row.profile_type)
    frappe.db.set_value("BusinessProfile", row.name, {"claim_token": "", "claimed_on": now_datetime(), "claimed_by": user})
    _note("BusinessProfile", row.name, f"Account claimed: login {old_user} → {user}.")
    _note("User", user, f"Claimed the business {row.business_name} ({row.name}).")
    return {"profile": row.name, "business_name": row.business_name, "user": user}


# ---------- login email change ----------

def _can_send_email():
    return bool(frappe.db.exists("Email Account", {"enable_outgoing": 1, "default_outgoing": 1}))


def _code_key(user):
    return f"bm:email_change:{user}"


@frappe.whitelist()
@rate_limit(limit=5, seconds=600)
def request_email_change(new_email, password):
    """Step 1. The password proves the person; the new email must be free.
    When the site can send email, a 6-digit code goes to the new address (step 2: confirm_email_change).
    Until then the change is made at once."""
    user = frappe.session.user
    if user in ("Guest", "Administrator"):
        frappe.throw(_("Sign in first."), frappe.PermissionError)
    check_password(user, password)
    new_email = _clean_email(new_email)
    if new_email == user.lower():
        frappe.throw(_("This is already your email."))
    if frappe.db.exists("User", new_email):
        frappe.throw(_("Another account already uses this email."))
    if not _can_send_email():
        return _change_email(user, new_email, "password")
    code = f"{random.SystemRandom().randint(0, 999999):06d}"
    frappe.cache().set_value(_code_key(user), {"email": new_email, "code": code, "tries": 0},
                             expires_in_sec=CODE_MINUTES * 60)
    frappe.sendmail(recipients=[new_email], subject="Kitab Bazaar: email change code / ای میل بدلنے کا کوڈ",
                    message=f"<p>Your code: <b>{code}</b></p><p>آپ کا کوڈ: <b>{code}</b></p>"
                            f"<p>It works for {CODE_MINUTES} minutes. If you did not ask for this, ignore this email.</p>",
                    now=True)
    return {"status": "code_sent", "email": new_email, "minutes": CODE_MINUTES}


@frappe.whitelist()
@rate_limit(limit=10, seconds=600)
def confirm_email_change(code):
    """Step 2: the code from the new address. Five wrong codes end the request."""
    user = frappe.session.user
    key = _code_key(user)
    data = frappe.cache().get_value(key)
    if not data:
        frappe.throw(_("No email change is waiting, or the code has expired. Start again."))
    if str(code or "").strip() != data["code"]:
        data["tries"] += 1
        if data["tries"] >= 5:
            frappe.cache().delete_value(key)
            frappe.throw(_("Too many wrong codes. Start again."))
        frappe.cache().set_value(key, data, expires_in_sec=CODE_MINUTES * 60)
        frappe.throw(_("The code is not right."))
    frappe.cache().delete_value(key)
    if frappe.db.exists("User", data["email"]):
        frappe.throw(_("Another account already uses this email."))
    return _change_email(user, data["email"], "code")


def _change_email(old_user, new_email, proof):
    _move_login(old_user, new_email)
    _note("User", new_email, f"Login email changed from {old_user} to {new_email} (proof: {proof}).")
    for p in frappe.get_all("BusinessProfile", filters={"user": new_email}, pluck="name"):
        _note("BusinessProfile", p, f"Owner login email changed from {old_user} to {new_email}.")
    return {"status": "changed", "email": new_email}
