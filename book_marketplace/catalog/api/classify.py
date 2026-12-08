"""Community classification: readers, publishers and shopkeepers vote on a book's subject, book type and department.
When one category has enough distinct votes and clearly leads, it is written to the book. The catch-all subject
«متفرق» or the default book type is replaced; a real classification is never overwritten."""
import re

import frappe
from frappe import _
from frappe.utils import cint

AXES = ("Subject", "Book Type", "Department")
PLACEHOLDER = {"Subject": "متفرق", "Book Type": "جرائد و دیگر"}
ROOTS = {"کتابوں کی اقسام", "شعبہ جات"}
MIN_VOTES = 3  # distinct voters needed before a category is written to the book
LEAD = 2  # the leader needs at least this many times the votes of the next category


def _role(user):
    profiles = frappe.get_all("BusinessProfile", filters={"user": user}, fields=["profile_type"], limit_page_length=0)
    if any(p.profile_type == "Publisher" for p in profiles):
        return "Publisher"
    if profiles:
        return "Shopkeeper"
    return "Reader"


def _summary(book):
    out = {a: {} for a in AXES}
    for axis, cat, n in frappe.db.sql(
        "select axis, category, count(*) from `tabCategory Vote` where book=%s group by axis, category", (book,)
    ):
        out[axis][cat] = int(n)
    return out


def _mine(book, user):
    if user == "Guest":
        return {}
    return {axis: cat for axis, cat in frappe.db.sql(
        "select axis, category from `tabCategory Vote` where book=%s and voter=%s", (book, user))}


def _current(book, axis):
    return [r[0] for r in frappe.db.sql(
        """select bc.category from `tabBookClassification` bc join `tabBook Category` c on c.name = bc.category
           where bc.parent=%s and bc.parenttype='Book' and c.category_type=%s""", (book, axis))]


def _maybe_apply(book, axis):
    rows = frappe.db.sql(
        "select category, count(*) n from `tabCategory Vote` where book=%s and axis=%s group by category order by n desc",
        (book, axis))
    if not rows:
        return None
    top, n = rows[0][0], int(rows[0][1])
    second = int(rows[1][1]) if len(rows) > 1 else 0
    if n < MIN_VOTES or n < LEAD * second:
        return None
    placeholder = PLACEHOLDER.get(axis)
    if any(c != placeholder for c in _current(book, axis)):
        return None  # a real value is already there: votes never overwrite it
    if placeholder:
        frappe.db.sql("delete from `tabBookClassification` where parent=%s and parenttype='Book' and category=%s",
                      (book, placeholder))
    idx = int(frappe.db.sql("select ifnull(max(idx),0) from `tabBookClassification` where parent=%s and parenttype='Book'",
                            book)[0][0]) + 1
    now = frappe.utils.now()
    frappe.get_doc({"doctype": "BookClassification", "name": frappe.generate_hash("BookClassification", 10),
                    "parent": book, "parenttype": "Book", "parentfield": "classifications", "category": top,
                    "idx": idx, "creation": now, "modified": now, "owner": "Administrator",
                    "modified_by": "Administrator", "docstatus": 0}).db_insert()
    return top


@frappe.whitelist(allow_guest=True)
def classify_options(axis):
    if axis not in AXES:
        frappe.throw(_("Unknown axis"))
    filters = {"category_type": axis}
    if axis == "Subject":
        filters.update(is_group=0, name=["!=", "متفرق"])
    rows = frappe.get_all("Book Category", filters=filters,
                          fields=["name", "category_name_ur", "parent_book_category"], order_by="name asc", limit_page_length=0)
    return [{"name": r.name, "label": r.category_name_ur or r.name, "group": r.parent_book_category or ""}
            for r in rows if r.name not in ROOTS]


@frappe.whitelist(allow_guest=True)
def classify_queue(limit=20, offset=0):
    """Books still under the catch-all subject, with the votes so far and this user's own votes."""
    user = frappe.session.user
    limit, offset = min(cint(limit) or 20, 100), cint(offset)
    rows = frappe.db.sql(
        """select b.name, b.title, b.author from `tabBook` b
           where exists (select 1 from `tabBookClassification` bc where bc.parent=b.name and bc.parenttype='Book'
                         and bc.category=%s)
           order by b.name limit %s offset %s""", (PLACEHOLDER["Subject"], limit, offset), as_dict=True)
    total = frappe.db.sql(
        """select count(*) from `tabBook` b where exists (select 1 from `tabBookClassification` bc
           where bc.parent=b.name and bc.parenttype='Book' and bc.category=%s)""", PLACEHOLDER["Subject"])[0][0]
    # skip rows whose title has no readable letters (broken import text): nothing to vote on
    rows = [r for r in rows if re.search(r"[؀-ۿA-Za-z]{2}", r.title or "")]
    for r in rows:
        r["votes"] = _summary(r.name)
        r["mine"] = _mine(r.name, user)
    return {"books": rows, "total": int(total), "min_votes": MIN_VOTES}


@frappe.whitelist()
def vote(book, axis, category):
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Please log in to vote."))
    if axis not in AXES:
        frappe.throw(_("Unknown axis"))
    if not frappe.db.exists("Book", book):
        frappe.throw(_("Book not found"))
    if frappe.db.get_value("Book Category", category, "category_type") != axis:
        frappe.throw(_("This category is not in this list."))
    role = _role(user)
    existing = frappe.db.get_value("Category Vote", {"book": book, "axis": axis, "voter": user}, "name")
    if existing:
        frappe.db.set_value("Category Vote", existing, {"category": category, "voter_role": role})
    else:
        frappe.get_doc({"doctype": "Category Vote", "book": book, "axis": axis, "category": category,
                        "voter": user, "voter_role": role}).insert(ignore_permissions=True)
    applied = _maybe_apply(book, axis)
    return {"applied": applied, "votes": _summary(book), "mine": _mine(book, user)}
