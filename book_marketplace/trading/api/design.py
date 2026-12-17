"""Design Studio: how a business's letterhead and bill look on paper.

Saved per business (BusinessProfile.print_design, JSON). Every print reads it: purchase orders, bills, packing
slips and website order bills. Only the owner changes it; the print pages get it with the document.
"""
import json
import re

import frappe
from frappe import _

from book_marketplace.auth.api.auth import _assert_profile_owner

FONTS = ("sans", "serif", "mono")
LAYOUTS = ("classic", "centered", "band")
LOGO_SIZES = ("small", "medium", "large")
LOGO_POS = ("left", "right", "top", "none")
PAPERS = ("A4", "A5", "Letter", "80mm", "58mm")
# how the business name is drawn (also a text logo when there is no picture), its size, and its place by the logo
NAME_STYLES = ("plain", "monogram", "boxed", "underline", "pill", "stacked")
NAME_SIZES = ("small", "medium", "large")
NAME_POS = ("beside", "below")
# the document block (title, number, date, customer): where it sits, how it is framed, how big
DOC_POS = ("side", "below")
DOC_STYLES = ("plain", "boxed", "filled")
# the columns of a bill / quotation, in the order the owner arranged them
COLUMNS = ("serial", "desc", "qty", "price", "rate", "disc", "amount")
COL_ORDER = ",".join(COLUMNS)

LETTERHEAD = {
    "layout": "classic", "accent": "#0f766e", "font": "sans",
    "logo": "left", "logo_size": "medium",
    "name_text": "", "tagline": "",
    "show_city": True, "show_address": True, "show_phone": True, "show_email": True, "show_ntn": True,
    "top_line": True, "bottom_line": True, "footer_text": "",
    "show_name": True, "name_style": "plain", "name_size": "medium", "name_pos": "beside",
    "doc_pos": "side", "doc_style": "plain", "doc_size": "medium",
}
BILL = {
    "accent": "#0f766e", "font": "sans",
    "header_note": "", "show_rate": True, "show_amount_column": True,
    # counter bill columns: the general (list) price, the discount on it, and a description line
    "show_list_price": True, "show_discount": True, "show_description": False,
    "show_serial": True, "show_counts": True, "col_order": COL_ORDER,
    "terms": "", "show_bank": False, "bank_text": "", "bank_ids": "",
    "signature_label": "دستخط / Signature", "show_stamp_box": True, "footer_text": "",
    "paper": "A4", "show_stamp_image": True, "show_signature_image": True,
}
# quotation and proforma invoice: columns serial no., description, quantity, list price, amount;
# a line with how many kinds of items and how many items in all; their own paper size
QUOTE = {
    "accent": "#0f766e", "font": "sans", "title_text": "", "header_note": "",
    "show_serial": True, "show_details": True, "show_list_price": True, "show_amount": True,
    "show_rate": False, "show_discount": False, "col_order": COL_ORDER,
    "show_counts": True, "show_validity": True,
    "terms": "", "show_bank": False, "bank_text": "", "bank_ids": "",
    "signature_label": "دستخط / Signature", "show_stamp_box": True, "footer_text": "", "paper": "A4",
    "show_stamp_image": True, "show_signature_image": True,
}
DEFAULT = {"letterhead": LETTERHEAD, "bill": BILL, "quotation": QUOTE, "proforma": QUOTE}
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _clean_section(raw, base):
    out = dict(base)
    if not isinstance(raw, dict):
        return out
    for k, default in base.items():
        if k not in raw:
            continue
        v = raw[k]
        if isinstance(default, bool):
            out[k] = bool(v)
        elif k == "accent":
            out[k] = v if isinstance(v, str) and HEX.match(v) else default
        elif k == "font":
            out[k] = v if v in FONTS else default
        elif k == "layout":
            out[k] = v if v in LAYOUTS else default
        elif k == "logo_size":
            out[k] = v if v in LOGO_SIZES else default
        elif k == "logo":
            out[k] = v if v in LOGO_POS else default
        elif k == "paper":
            out[k] = v if v in PAPERS else default
        elif k == "name_style":
            out[k] = v if v in NAME_STYLES else default
        elif k == "name_size":
            out[k] = v if v in NAME_SIZES else default
        elif k == "name_pos":
            out[k] = v if v in NAME_POS else default
        elif k == "doc_pos":
            out[k] = v if v in DOC_POS else default
        elif k == "doc_style":
            out[k] = v if v in DOC_STYLES else default
        elif k == "doc_size":
            out[k] = v if v in NAME_SIZES else default
        elif k == "col_order":
            keys = [x.strip() for x in str(v or "").split(",") if x.strip() in COLUMNS]
            keys = list(dict.fromkeys(keys))
            out[k] = ",".join(keys + [c for c in COLUMNS if c not in keys])
        elif k == "bank_ids":
            ids = [x.strip() for x in str(v or "").split(",") if x.strip()]
            out[k] = ",".join(ids[:10])
        elif k in ("terms", "bank_text", "footer_text"):
            out[k] = str(v or "").strip()[:1000]
        else:
            out[k] = str(v or "").strip()[:140]
    return out


def clean(design):
    design = design if isinstance(design, dict) else {}
    return {"letterhead": _clean_section(design.get("letterhead"), LETTERHEAD),
            "bill": _clean_section(design.get("bill"), BILL),
            "quotation": _clean_section(design.get("quotation"), QUOTE),
            "proforma": _clean_section(design.get("proforma"), QUOTE)}


def _banks(profile_id, ids):
    """The chosen saved bank accounts of this business (active ones), in the chosen order."""
    names = [x for x in (ids or "").split(",") if x]
    if not names:
        return []
    rows = frappe.get_all("BusinessBankAccount", filters={"business_profile": profile_id, "name": ["in", names], "is_active": 1},
                          fields=["name", "bank_name", "account_title", "account_number", "iban", "branch_code"])
    by = {r.name: r for r in rows}
    return [by[n] for n in names if n in by]


def design_of(profile_id):
    """The saved design of a business (defaults when it has none). No owner check: prints show it to both parties.
    Each section also carries banks: the saved bank accounts the owner ticked, so nobody types them."""
    raw = frappe.db.get_value("BusinessProfile", profile_id, "print_design") if profile_id else None
    try:
        saved = json.loads(raw) if raw else None
    except ValueError:
        saved = None
    out = clean(saved)
    imgs = frappe.db.get_value("BusinessProfile", profile_id, ["stamp_image", "signature_image"], as_dict=True) if profile_id else None
    for key in ("bill", "quotation", "proforma"):
        out[key]["banks"] = _banks(profile_id, out[key].get("bank_ids")) if profile_id else []
        # the saved stamp and signature pictures (shown when switched on)
        out[key]["stamp_url"] = (imgs or {}).get("stamp_image") or ""
        out[key]["signature_url"] = (imgs or {}).get("signature_image") or ""
    return out


@frappe.whitelist()
def get_design(profile_id):
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "sales.view")
    return design_of(profile_id)


@frappe.whitelist()
def save_design(profile_id, design):
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "settings.manage")
    data = clean(frappe.parse_json(design) if isinstance(design, str) else design)
    frappe.db.set_value("BusinessProfile", profile_id, "print_design", json.dumps(data), update_modified=False)
    return design_of(profile_id)


@frappe.whitelist()
def presets():
    """Ready designs to start from. The owner changes any part afterwards."""
    return {
        "classic": {"letterhead": {**LETTERHEAD, "layout": "classic", "accent": "#0f766e"}, "bill": {**BILL, "accent": "#0f766e"},
                    "quotation": {**QUOTE, "accent": "#0f766e"}, "proforma": {**QUOTE, "accent": "#0f766e"}},
        "centered": {"letterhead": {**LETTERHEAD, "layout": "centered", "logo": "top", "accent": "#7c3aed", "font": "serif"},
                     "bill": {**BILL, "accent": "#7c3aed", "font": "serif"},
                     "quotation": {**QUOTE, "accent": "#7c3aed", "font": "serif"}, "proforma": {**QUOTE, "accent": "#7c3aed", "font": "serif"}},
        "band": {"letterhead": {**LETTERHEAD, "layout": "band", "logo": "left", "accent": "#1e3a8a"},
                 "bill": {**BILL, "accent": "#1e3a8a", "show_stamp_box": True},
                 "quotation": {**QUOTE, "accent": "#1e3a8a"}, "proforma": {**QUOTE, "accent": "#1e3a8a"}},
    }
