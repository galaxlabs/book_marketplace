import frappe
from frappe import _
from frappe.utils import now_datetime
from frappe.utils.password import check_password

from book_marketplace.auth.doctype.marketplace_settings.marketplace_settings import (
    enabled_profile_types,
    is_profile_type_enabled,
)

PROFILE_TYPES = ["Publisher", "Bookseller", "Distributor", "Agent"]


@frappe.whitelist(allow_guest=True)
def get_marketplace_settings():
    """Business types the app currently offers. Used by signup and the business panel."""
    return {"enabled_profile_types": enabled_profile_types()}


@frappe.whitelist(allow_guest=True)
def get_active_terms():
    terms = frappe.get_all(
        "SignupTerms",
        filters={"is_active": 1},
        fields=["name", "title", "version", "content"],
        limit=1,
    )
    return terms[0] if terms else None


@frappe.whitelist(allow_guest=True)
def get_me():
    user = frappe.session.user
    if user == "Guest":
        return {"is_authenticated": False, "user": None, "account_type": "visitor", "profiles": []}
    profiles = frappe.get_all(
        "BusinessProfile",
        filters={"user": user},
        fields=["name", "profile_type", "business_name", "status"],
    )
    for pr in profiles:
        pr["role"] = "Owner"
    # businesses where this user works as a team member (Approved ones only)
    profiles += _member_profiles(user)
    buyer_profile = frappe.db.get_value("BuyerProfile", {"user": user}, "name")
    approved = [profile for profile in profiles if profile.status == "Approved"]
    pending = [profile for profile in profiles if profile.status == "Pending"]
    rejected = [profile for profile in profiles if profile.status == "Rejected"]
    if approved:
        account_type = "seller"
        home = "/dashboard"
    elif pending:
        account_type = "seller_pending"
        home = "/dashboard"
    elif rejected:
        account_type = "seller_rejected"
        home = "/dashboard"
    elif "Seller Applicant" in frappe.get_roles(user):
        # signed up to sell, shop not made yet: it is made on first entry to the business panel
        account_type = "seller_setup"
        home = "/dashboard"
    elif buyer_profile:
        account_type = "buyer"
        home = "/account/profile"
    else:
        account_type = "user"
        home = "/account/profile"
    return {
        "is_authenticated": True,
        "user": user,
        "account_type": account_type,
        "is_admin": _is_admin(),
        "home": home,
        "buyer_profile": buyer_profile,
        "profiles": profiles,
    }


def _browser_of_request():
    """The browser's User-Agent of this request; empty outside a web request."""
    if not getattr(frappe.local, "request", None):
        return ""
    return frappe.get_request_header("User-Agent", "") or ""


@frappe.whitelist(allow_guest=True)
def login_with_token(usr, pwd, device_name=None, purpose=None):
    if not usr or not pwd:
        frappe.throw(_("Email and password are required."))
    user = frappe.db.get_value("User", {"email": usr}, "name") or frappe.db.get_value("User", usr, "name")
    if not user:
        frappe.throw(_("Invalid email or password."))
    check_password(user, pwd)
    if not frappe.db.get_value("User", user, "enabled"):
        frappe.throw(_("This account is disabled. Contact the administrator."))
    if purpose == "sale":
        _ensure_default_bookseller(user)
    return new_device_session(user, device_name)


def _ensure_default_bookseller(user_name):
    """A seller who signs in to the business panel without a shop profile gets the default bookseller profile now."""
    if user_name == "Administrator" or "System Manager" in frappe.get_roles(user_name):
        return
    if frappe.db.exists("BusinessProfile", {"user": user_name}):
        return
    full_name = frappe.db.get_value("User", user_name, "full_name") or ""
    email = frappe.db.get_value("User", user_name, "email") or user_name
    _ensure_buyer(user_name, full_name, email)
    frappe.get_doc({"doctype": "BusinessProfile", "user": user_name, "profile_type": "Bookseller",
                    "business_name": full_name or email, "status": "Approved"}).insert(ignore_permissions=True)
    _grant_profile_role(user_name, "Bookseller")


def new_device_session(user, device_name=None):
    """One key and secret per sign-in: another browser or phone does not sign this one out.
    The secret is kept in plain text only for this reply: Frappe stores it encrypted and masks it on read."""
    api_key = frappe.generate_hash(length=20)
    api_secret = frappe.generate_hash(length=40)
    frappe.get_doc({
        "doctype": "Login Device", "user": user,
        "device_name": (device_name or "")[:140] or None,
        "user_agent": _browser_of_request()[:200] or None,
        "api_key": api_key, "api_secret": api_secret,
        "created_on": now_datetime(), "last_used": now_datetime(), "enabled": 1,
    }).insert(ignore_permissions=True)
    frappe.set_user(user)
    return {"api_key": api_key, "api_secret": api_secret, "token": f"{api_key}:{api_secret}", "me": get_me()}


def _grant_profile_role(user_name, profile_type):
    """An approved business profile needs the matching Frappe role to save its store and catalog."""
    if not user_name or not profile_type:
        return
    ensure_role(profile_type)
    user = frappe.get_doc("User", user_name)
    if not any(r.role == profile_type for r in user.roles):
        user.append("roles", {"role": profile_type})
        user.save(ignore_permissions=True)


def _ensure_buyer(user_name, full_name, email):
    name = frappe.db.get_value("BuyerProfile", {"user": user_name}, "name")
    if not name:
        name = frappe.get_doc({"doctype": "BuyerProfile", "user": user_name, "full_name": full_name,
                               "email": email, "status": "Active"}).insert(ignore_permissions=True).name
    return name


def _setup_new_account(user_name, full_name, email, auto_business=True):
    """Buyer profile for everyone; an approved Bookseller shop unless the signup made its own business;
    then an in-app notification that the account is ready."""
    from frappe.utils import now_datetime
    buyer = _ensure_buyer(user_name, full_name, email)
    if auto_business and not frappe.db.exists("BusinessProfile", {"user": user_name}):
        frappe.get_doc({"doctype": "BusinessProfile", "user": user_name, "profile_type": "Bookseller",
                        "business_name": full_name or email, "status": "Approved"}).insert(ignore_permissions=True)
        _grant_profile_role(user_name, "Bookseller")
    frappe.get_doc({"doctype": "Customer Notification", "buyer_profile": buyer, "kind": "Account",
                    "message": "آپ کا اکاؤنٹ بن گیا ہے، اور آپ کی دکان کی پروفائل تیار ہے۔ / Your account is ready and your shop profile is set up.",
                    "is_read": 0, "created_on": now_datetime()}).insert(ignore_permissions=True)


GMAIL_DOMAINS = ("gmail.com", "googlemail.com")


def _gmail_inbox(email):
    """The real Gmail inbox of an address (dots and +tags removed), or None for other providers."""
    local, _, domain = (email or "").strip().lower().partition("@")
    if domain not in GMAIL_DOMAINS:
        return None
    return local.split("+", 1)[0].replace(".", "") + "@gmail.com"


def _signup_guard(email):
    """Refuses the bot patterns seen on live and limits signups per address."""
    fail = _("Signup failed. Please try again later.")
    local = (email or "").split("@", 1)[0]
    inbox = _gmail_inbox(email)
    if inbox:
        if local.count(".") >= 4:
            frappe.throw(fail)
        existing = frappe.db.sql(
            """select name from `tabUser` where lower(email) like %s or lower(email) like %s""",
            ("%@gmail.com", "%@googlemail.com"), pluck=True)
        if any(_gmail_inbox(e) == inbox for e in existing):
            frappe.throw(_("User already exists."))
    request_ip = getattr(frappe.local, "request_ip", None) or ""
    client_ip = (frappe.get_request_header("X-Signup-Client-IP") or "").strip()[:64] if getattr(frappe.local, "request", None) else ""
    cache = frappe.cache()
    for key, limit in ((f"signup_ip:{request_ip}", 30), (f"signup_client:{request_ip}:{client_ip}", 5)):
        if not request_ip:
            break
        key = cache.make_key(key)  # per site: test and live share one cache server
        count = cache.incr(key)
        if count == 1:
            cache.expire(key, 3600)
        if count > limit:
            frappe.throw(_("Too many signups from this connection. Try again in an hour."))


@frappe.whitelist(allow_guest=True)
def signup(email, password, full_name, business_name=None, profile_type=None, terms_accepted=0, purpose="sale"):
    if not terms_accepted:
        frappe.throw(_("You must accept the terms and conditions to sign up."))
    purpose = purpose or "sale"
    if purpose not in ["sale", "purchase"]:
        frappe.throw(_("Invalid signup purpose."))
    if frappe.db.exists("User", email):
        frappe.throw(_("User already exists."))
    _signup_guard(email)
    if purpose == "sale" and business_name and profile_type not in PROFILE_TYPES:
        frappe.throw(_("Invalid seller type."))
    if purpose == "sale" and business_name and not profile_type:
        frappe.throw(_("Business name and profile type are required."))
    if purpose == "sale" and business_name and not is_profile_type_enabled(profile_type):
        frappe.throw(_("This business type is not enabled in Marketplace Settings."))

    # Validate everything before creating the user, so a failed signup never leaves an orphan User.
    roles = [{"role": "Website User"}]
    if purpose == "sale":
        ensure_role("Seller Applicant")
        roles.append({"role": "Seller Applicant"})
    user = frappe.get_doc({
        "doctype": "User",
        "email": email,
        "first_name": full_name,
        "new_password": password,
        "roles": roles,
    })
    user.insert(ignore_permissions=True)

    if purpose == "purchase":
        ensure_role("Customer")
        user.add_roles("Customer")
        buyer = frappe.get_doc({
            "doctype": "BuyerProfile",
            "user": user.name,
            "full_name": full_name,
            "email": email,
            "status": "Active",
        })
        buyer.insert(ignore_permissions=True)
        _setup_new_account(user.name, full_name, email, auto_business=False)
        return {"user": user.name, "profile": None, "status": "Active", "purpose": "purchase"}

    if not business_name or not profile_type:
        # no shop was asked for: the account gets its buyer profile only, no shop
        _setup_new_account(user.name, full_name, email, auto_business=False)
        return {"user": user.name, "profile": None, "status": "Setup Required", "purpose": "sale"}

    profile = frappe.get_doc({
        "doctype": "BusinessProfile",
        "user": user.name,
        "profile_type": profile_type,
        "business_name": business_name,
        "status": "Pending",
    })
    profile.insert(ignore_permissions=True)
    active_terms = frappe.get_all("SignupTerms", filters={"is_active": 1}, fields=["name"], limit=1)
    if active_terms:
        frappe.db.set_value("BusinessProfile", profile.name, "accepted_terms", active_terms[0].name)
    _setup_new_account(user.name, full_name, email, auto_business=False)
    return {"user": user.name, "profile": profile.name, "status": "Pending", "purpose": "sale"}


def ensure_role(role_name):
    if not frappe.db.exists("Role", role_name):
        frappe.get_doc({"doctype": "Role", "role_name": role_name}).insert(ignore_permissions=True)


@frappe.whitelist()
def create_business_profile(business_name, profile_type, terms_accepted=0):
    if frappe.session.user == "Guest":
        frappe.throw(_("Login is required to create a business profile."), frappe.PermissionError)
    if not terms_accepted:
        frappe.throw(_("You must accept the terms and conditions."))
    # A user may hold one profile per business type (publisher, bookseller, distributor).
    if frappe.db.exists("BusinessProfile", {"user": frappe.session.user, "profile_type": profile_type}):
        frappe.throw(_("You already have a {0} profile.").format(profile_type))
    if profile_type not in PROFILE_TYPES:
        frappe.throw(_("Invalid seller type."))
    if not is_profile_type_enabled(profile_type):
        frappe.throw(_("This business type is not enabled in Marketplace Settings."))
    profile = frappe.get_doc({
        "doctype": "BusinessProfile",
        "user": frappe.session.user,
        "profile_type": profile_type,
        "business_name": business_name,
        "status": "Pending",
    })
    profile.insert(ignore_permissions=True)
    active_terms = frappe.get_all("SignupTerms", filters={"is_active": 1}, fields=["name"], limit=1)
    if active_terms:
        frappe.db.set_value("BusinessProfile", profile.name, "accepted_terms", active_terms[0].name)
    return {"name": profile.name, "status": profile.status, "profile_type": profile.profile_type, "business_name": profile.business_name}


@frappe.whitelist()
def list_bank_accounts(profile_id):
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "finance.view")
    return frappe.get_all(
        "BusinessBankAccount",
        filters={"business_profile": profile_id},
        fields=[
            "name", "business_profile", "bank_name", "account_title", "account_number",
            "iban", "branch_code", "payment_instructions", "is_default", "is_active"
        ],
        order_by="is_default desc, modified desc",
    )


@frappe.whitelist()
def add_bank_account(
    business_profile,
    bank_name,
    account_title,
    account_number,
    iban=None,
    branch_code=None,
    payment_instructions=None,
    is_default=0,
):
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(business_profile, "finance.manage")
    doc = frappe.get_doc({
        "doctype": "BusinessBankAccount",
        "business_profile": business_profile,
        "bank_name": bank_name,
        "account_title": account_title,
        "account_number": account_number,
        "iban": iban,
        "branch_code": branch_code,
        "payment_instructions": payment_instructions,
        "is_default": is_default,
        "is_active": 1,
    })
    doc.insert(ignore_permissions=True)
    if doc.is_default:
        _clear_other_default_bank_accounts(doc.business_profile, doc.name)
    return doc.as_dict()


@frappe.whitelist()
def set_default_bank_account(account_id):
    doc = frappe.get_doc("BusinessBankAccount", account_id)
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(doc.business_profile, "finance.manage")
    _clear_other_default_bank_accounts(doc.business_profile, doc.name)
    doc.is_default = 1
    doc.is_active = 1
    doc.save(ignore_permissions=True)
    return {"name": doc.name, "is_default": doc.is_default}


@frappe.whitelist()
def toggle_bank_account(account_id, is_active):
    doc = frappe.get_doc("BusinessBankAccount", account_id)
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(doc.business_profile, "finance.manage")
    doc.is_active = 1 if int(is_active) else 0
    if not doc.is_active:
        doc.is_default = 0
    doc.save(ignore_permissions=True)
    return {"name": doc.name, "is_active": doc.is_active}


def _clear_other_default_bank_accounts(profile_id, keep_account=None):
    filters = {"business_profile": profile_id, "is_default": 1}
    if keep_account:
        filters["name"] = ["!=", keep_account]
    for account in frappe.get_all("BusinessBankAccount", filters=filters, pluck="name"):
        frappe.db.set_value("BusinessBankAccount", account, "is_default", 0)


def _is_admin():
    return "System Manager" in frappe.get_roles()


def _assert_admin():
    if not _is_admin():
        frappe.throw(_("Only an administrator can do this."), frappe.PermissionError)


def _member_profiles(user):
    """Approved businesses where the user is an active team member, each with the member's role."""
    return frappe.db.sql(
        """select p.name, p.profile_type, p.business_name, p.status, m.role from `tabBusinessMember` m
           join `tabBusinessProfile` p on p.name = m.business_profile
           where m.user = %s and m.is_active = 1 and m.status = 'Active' and p.status = 'Approved'""", user, as_dict=True)


def _assert_profile_access(profile_id, permission):
    """The owner and administrators may do everything; a team member only what the role gives for this permission."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, permission)


def _assert_profile_owner(profile_id):
    if _is_admin():
        return
    owner = frappe.db.get_value("BusinessProfile", profile_id, "user")
    if owner != frappe.session.user:
        frappe.throw(_("Not permitted for this business profile."), frappe.PermissionError)


@frappe.whitelist()
def get_my_profiles(user=None):
    # Users see only their own profiles. Admins may pass another user to inspect it.
    if user and user != frappe.session.user:
        _assert_admin()
    target = user or frappe.session.user
    fields = ["name", "profile_type", "business_name", "status", "logo", "banner_image", "business_description", "public_message", "phone", "email", "address", "city", "country",
              "whatsapp", "website", "facebook", "instagram", "youtube", "tiktok"]
    rows = frappe.get_all("BusinessProfile", filters={"user": target}, fields=fields)
    if target == frappe.session.user:
        # businesses where this account works as an active team member
        theirs = _member_profiles(target)
        if theirs:
            rows += frappe.get_all("BusinessProfile", filters={"name": ["in", [t.name for t in theirs]]}, fields=fields)
    return rows


@frappe.whitelist()
def approve_profile(profile_id):
    _assert_admin()
    doc = frappe.get_doc("BusinessProfile", profile_id)
    doc.status = "Approved"
    doc.approved_by = frappe.session.user
    doc.approved_on = frappe.utils.today()
    doc.save()
    user = frappe.get_doc("User", doc.user)
    user.add_roles(doc.profile_type)
    return {"name": doc.name, "status": doc.status}


@frappe.whitelist()
def reject_profile(profile_id):
    _assert_admin()
    doc = frappe.get_doc("BusinessProfile", profile_id)
    doc.status = "Rejected"
    doc.save()
    return {"name": doc.name, "status": doc.status}


@frappe.whitelist()
def get_pending_profiles():
    _assert_admin()
    return frappe.get_all(
        "BusinessProfile",
        filters={"status": "Pending"},
        fields=["name", "business_name", "profile_type", "user", "creation"],
    )


# ---------- Google sign-in for the front end (store and business panel) ----------
# The button sends Google's ID token; only the public client ID is needed to check it.
GOOGLE_CLIENT_ID = "623684162545-jlvms9dc10h46j9988d33povs9jglbmg.apps.googleusercontent.com"


def _google_client_id():
    return frappe.conf.get("google_client_id") or GOOGLE_CLIENT_ID


def _verify_google_credential(credential):
    """Google checks the ID token. Returns (email, full_name). It must be for our client, from Google, with a verified email."""
    import requests

    fail = _("Google sign-in failed. Try again.")
    if not credential or len(str(credential)) > 4096:
        frappe.throw(fail)
    try:
        res = requests.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": credential}, timeout=10)
    except requests.RequestException:
        frappe.throw(fail)
    if res.status_code != 200:
        frappe.throw(fail)
    info = res.json()
    if info.get("aud") != _google_client_id():
        frappe.throw(fail)
    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        frappe.throw(fail)
    if str(info.get("email_verified")).lower() != "true":
        frappe.throw(_("Your Google email is not verified."))
    email = (info.get("email") or "").strip().lower()
    if not email:
        frappe.throw(fail)
    return email, (info.get("name") or email.split("@")[0])


@frappe.whitelist(allow_guest=True, methods=["POST"])
def google_login(credential, purpose="sale", business_name=None, profile_type=None, terms_accepted=0, device_name=None):
    """Sign in, or create an account, with a Google ID token. An existing account just signs in.
    A new account follows the email signup rules: purchase -> buyer; sale -> seller applicant, with a
    pending business profile when a business name and type are given (the default shop is made on first
    entry to the business panel). Returns the same per-device key as login_with_token."""
    email, full_name = _verify_google_credential(credential)
    user = frappe.db.get_value("User", {"email": email}, "name")
    if user:
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("This account is disabled. Contact the administrator."))
        _ensure_buyer(user, frappe.db.get_value("User", user, "full_name") or full_name, email)
        if purpose == "sale":
            # same as login_with_token from the business panel: a seller without a shop gets its default one
            _ensure_default_bookseller(user)
        return new_device_session(user, device_name)

    if not frappe.utils.cint(terms_accepted):
        frappe.throw(_("You must accept the terms and conditions to sign up."))
    purpose = purpose or "sale"
    if purpose not in ["sale", "purchase"]:
        frappe.throw(_("Invalid signup purpose."))
    if purpose == "sale" and business_name and profile_type not in PROFILE_TYPES:
        frappe.throw(_("Invalid seller type."))
    if purpose == "sale" and business_name and not is_profile_type_enabled(profile_type):
        frappe.throw(_("This business type is not enabled in Marketplace Settings."))

    # validate first, then create: a failed sign-up never leaves an orphan User
    role = "Customer" if purpose == "purchase" else "Seller Applicant"
    ensure_role(role)
    user_doc = frappe.get_doc({
        "doctype": "User",
        "email": email,
        "first_name": full_name,
        # random password: the account is used through Google; "forgot password" can set one later
        "new_password": frappe.generate_hash(length=32),
        "send_welcome_email": 0,
        "roles": [{"role": "Website User"}, {"role": role}],
    })
    user_doc.flags.no_welcome_mail = True
    user_doc.insert(ignore_permissions=True)
    user = user_doc.name

    if purpose == "sale" and business_name:
        profile = frappe.get_doc({"doctype": "BusinessProfile", "user": user, "profile_type": profile_type,
                                  "business_name": business_name, "status": "Pending"})
        profile.insert(ignore_permissions=True)
        active_terms = frappe.get_all("SignupTerms", filters={"is_active": 1}, fields=["name"], limit=1)
        if active_terms:
            frappe.db.set_value("BusinessProfile", profile.name, "accepted_terms", active_terms[0].name)
    _setup_new_account(user, full_name, email, auto_business=False)
    return new_device_session(user, device_name)
