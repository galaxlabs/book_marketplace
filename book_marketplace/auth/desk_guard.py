"""Keep shop owners, publishers and buyers out of the Frappe desk (/app).

Public sign-ups get desk-enabled roles (Seller Applicant, Bookseller, Publisher),
so Frappe treats them as System Users.  Their real home is the business panel
or the store, so a desk visit sends them there.  Staff keep the desk:
Administrator and anyone holding a role from site config "desk_allowed_roles"
(default: System Manager).
"""

import frappe

SELLER_ROLES = {"Seller Applicant", "Bookseller", "Publisher"}
PANEL_URL = "https://panel.bookbaazaar.com"
STORE_URL = "https://bookbaazaar.com"


def _may_use_desk(user):
	if user in ("Guest", "Administrator"):
		return True  # Guest goes on to the normal login page
	allowed = set(frappe.conf.get("desk_allowed_roles") or ["System Manager"])
	return bool(allowed & set(frappe.get_roles(user)))


def resolve(path):
	"""website_path_resolver hook: same as Frappe, but a desk visit by a
	non-staff user is sent to the panel (sellers) or the store (others)."""
	from frappe.website.path_resolver import resolve_path

	endpoint = resolve_path(path)
	if endpoint != "app":
		return endpoint

	user = getattr(getattr(frappe.local, "session", None), "user", None) or "Guest"
	if _may_use_desk(user):
		return endpoint

	roles = set(frappe.get_roles(user))
	target = frappe.conf.get("business_panel_url") or PANEL_URL
	if not roles & SELLER_ROLES:
		target = frappe.conf.get("public_store_url") or STORE_URL
	frappe.flags.redirect_location = target
	raise frappe.Redirect(302)
