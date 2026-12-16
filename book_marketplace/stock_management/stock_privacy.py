"""A shop or publisher may hide how many copies it holds (BusinessProfile.hide_stock_qty, 2026-12-17).

The server still counts every copy (orders, stock ledger, sold out). Other people only see «دستیاب»
(in stock) or «دستیاب نہیں» (out of stock). The shop's own owner and team, and System Managers,
still see the number.
"""
import frappe

CACHE_KEY = "kb_hidden_stock_profiles"


def hidden_profiles():
	names = frappe.cache.get_value(CACHE_KEY)
	if names is None:
		names = []
		if frappe.db.has_column("BusinessProfile", "hide_stock_qty"):
			names = [n for (n,) in frappe.db.sql("select name from `tabBusinessProfile` where hide_stock_qty = 1")]
		frappe.cache.set_value(CACHE_KEY, names, expires_in_sec=600)
	return set(names)


def clear_cache(doc=None, method=None):
	frappe.cache.delete_value(CACHE_KEY)


def _viewer_profiles():
	"""Profiles the signed-in user belongs to; None means every profile (System Manager)."""
	if hasattr(frappe.local, "kb_viewer_profiles"):
		return frappe.local.kb_viewer_profiles
	session = getattr(frappe.local, "session", None)
	user = getattr(session, "user", None) or "Guest"
	if user == "Guest":
		out = set()
	elif "System Manager" in frappe.get_roles(user):
		out = None
	else:
		out = {n for (n,) in frappe.db.sql("select name from `tabBusinessProfile` where user = %s", user)}
		out |= {n for (n,) in frappe.db.sql(
			"select business_profile from `tabBusinessMember` where user = %s and is_active = 1 and status = %s",
			(user, "Active"))}
	frappe.local.kb_viewer_profiles = out
	return out


def is_hidden(profile):
	"""True when this profile hides its stock number from the person asking."""
	if not profile or profile not in hidden_profiles():
		return False
	mine = _viewer_profiles()
	return mine is not None and profile not in mine


def public_qty(profile, qty):
	"""The quantity to show: the number, or None (in stock, number hidden) / 0 (out of stock)."""
	if qty is None or not is_hidden(profile):
		return qty
	return None if qty > 0 else 0
