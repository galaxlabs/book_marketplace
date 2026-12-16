"""Password reset for store and panel users (2026-12-17).

- request_reset(email): a link to bookbaazaar.com/reset-password is emailed. The answer is the same whether
  the email is registered or not, so nobody can test which emails have accounts.
- reset_with_key(key, new_password): sets the new password with the key from that link and ends every
  sign-in of the account (cookie sessions and Login Device keys), in case the old password was known to someone.
- staff_reset_link(user): System Manager only. The same link, to send to a shop owner on WhatsApp when
  email does not reach them. The link works once and for the time set in System Settings.
"""
import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import now_datetime, today
from frappe.utils.data import sha256_hash

STORE_URL = "https://bookbaazaar.com"


def _store_url():
	return (frappe.conf.get("public_store_url") or STORE_URL).rstrip("/")


def _find_user(email):
	email = (email or "").strip().lower()
	if not email:
		return None
	user = frappe.db.get_value("User", {"name": email, "enabled": 1}) or frappe.db.get_value(
		"User", {"email": email, "enabled": 1}
	)
	return None if user in (None, "Administrator", "Guest") else user


def _new_link(user):
	key = frappe.generate_hash()
	frappe.db.set_value(
		"User",
		user,
		{"reset_password_key": sha256_hash(key), "last_reset_password_key_generated_on": now_datetime()},
		update_modified=False,
	)
	return f"{_store_url()}/reset-password?key={key}"


def _minutes_valid():
	secs = frappe.db.get_single_value("System Settings", "reset_password_link_expiry_duration") or 0
	return int(secs) // 60 if secs else 0


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=5, seconds=3600)
def request_reset(email):
	user = _find_user(email)
	if user:
		try:
			link = _new_link(user)
			minutes = _minutes_valid()
			full_name = frappe.db.get_value("User", user, "full_name") or ""
			valid = f"<p>یہ لنک {minutes} منٹ تک اور صرف ایک بار کام کرے گا۔</p>" if minutes else ""
			message = (
				f'<div dir="rtl" style="font-family:Tahoma,Arial,sans-serif;font-size:15px">'
				f"<p>السلام علیکم {frappe.utils.escape_html(full_name)}،</p>"
				f"<p>کتاب بازار پر آپ کے اکاؤنٹ کا نیا پاس ورڈ بنانے کی درخواست آئی ہے۔ نیچے والے لنک پر کلک کریں:</p>"
				f'<p><a href="{link}" style="background:#047857;color:#fff;padding:10px 18px;border-radius:8px;'
				f'text-decoration:none">نیا پاس ورڈ بنائیں</a></p>{valid}'
				f"<p>اگر یہ درخواست آپ نے نہیں کی تو یہ ای میل نظر انداز کر دیں؛ آپ کا پاس ورڈ نہیں بدلے گا۔</p>"
				f"<p>کتاب بازار</p></div>"
			)
			frappe.sendmail(
				recipients=[frappe.db.get_value("User", user, "email") or user],
				subject="کتاب بازار: نیا پاس ورڈ بنائیں",
				message=message,
				now=True,
			)
		except Exception:
			frappe.clear_messages()
			frappe.log_error(title="Password reset email could not be sent", message=frappe.get_traceback())
	return {"ok": True}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=10, seconds=3600)
def reset_with_key(key, new_password):
	from frappe.core.doctype.user.user import (
		MAX_PASSWORD_SIZE,
		_get_user_for_update_password,
		handle_password_test_fail,
		test_password_strength,
	)
	from frappe.utils.password import update_password

	if not key or not new_password:
		frappe.throw(_("نیا پاس ورڈ لکھیں۔"))
	if len(new_password) > MAX_PASSWORD_SIZE:
		frappe.throw(_("پاس ورڈ بہت لمبا ہے۔"))
	res = _get_user_for_update_password(key, None)
	if res.get("message") or not res.get("user"):
		frappe.clear_messages()
		frappe.throw(_("یہ لنک پرانا ہو چکا ہے یا پہلے استعمال ہو چکا ہے۔ نیا لنک منگوائیں۔"))
	user = res["user"]
	feedback = (test_password_strength(new_password) or {}).get("feedback")
	if feedback and not feedback.get("password_policy_validation_passed", False):
		handle_password_test_fail(feedback)

	update_password(user, new_password, logout_all_sessions=True)
	frappe.db.set_value(
		"User", user, {"reset_password_key": "", "last_password_reset_date": today()}, update_modified=False
	)
	# end key sign-ins too (the store and panel keep one Login Device per sign-in)
	frappe.db.sql("update `tabLogin Device` set enabled = 0 where user = %s", user)
	frappe.db.commit()
	return {"ok": True, "email": frappe.db.get_value("User", user, "email") or user}


@frappe.whitelist(methods=["POST"])
def staff_reset_link(user):
	frappe.only_for("System Manager")
	user = _find_user(user)
	if not user:
		frappe.throw(_("یہ صارف نہیں ملا یا بند ہے۔"))
	return {"link": _new_link(user), "minutes": _minutes_valid()}
