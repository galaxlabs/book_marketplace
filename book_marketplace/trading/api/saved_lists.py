"""Book lists a business saves under a name (new books, syllabus books ...) to print again. Only the books are kept:
titles, authors and prices are read fresh each time the list is opened."""
import frappe
from frappe import _
from frappe.utils import cint, flt

MAX_BOOKS = 1000
MAX_LISTS = 100


def _own(name, permission):
    from book_marketplace.auth.permissions import assert_access
    doc = frappe.get_doc("Saved Book List", name)
    assert_access(doc.business_profile, permission)
    return doc


@frappe.whitelist()
def list_saved(profile_id):
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.view")
    rows = frappe.get_all("Saved Book List", filters={"business_profile": profile_id},
                          fields=["name", "list_name", "book_count", "modified"], order_by="modified desc",
                          limit_page_length=MAX_LISTS)
    return [{**r, "modified": str(r.modified)[:10]} for r in rows]


@frappe.whitelist()
def get_saved(name):
    doc = _own(name, "catalog.view")
    ids = list({i.book for i in doc.items}) or [""]
    pubs = list({i.publisher for i in doc.items if i.publisher}) or [""]
    books = {b.name: b for b in frappe.get_all(
        "Book", filters={"name": ["in", ids]},
        fields=["name", "title", "author", "publisher", "owner_profile", "set_mrp", "global_visibility"], limit_page_length=0)}
    titles = {(v.parent, v.variant_name): v.variant_name_urdu for v in frappe.get_all(
        "BookVariant", filters={"parent": ["in", ids]}, fields=["parent", "variant_name", "variant_name_urdu"],
        limit_page_length=0)}
    prices = {(o.business_profile, o.book, o.variant_name or ""): o.selling_price for o in frappe.get_all(
        "Business Catalog Item", filters={"business_profile": ["in", pubs], "book": ["in", ids]},
        fields=["business_profile", "book", "variant_name", "selling_price"], limit_page_length=0)}
    names = {p.name: p.business_name for p in frappe.get_all(
        "BusinessProfile", filters={"name": ["in", pubs]}, fields=["name", "business_name"], limit_page_length=0)}
    out = []
    for i in doc.items:
        b = books.get(i.book)
        # a book that was hidden or removed since then is left out, unless it is this business's own
        if not b or not (cint(b.global_visibility) or doc.business_profile in (b.publisher, b.owner_profile)):
            continue
        v = i.variant_name or ""
        out.append({"name": i.book, "variant_name": v, "title": titles.get((i.book, v)) or b.title, "author": b.author or "",
                    "publisher": i.publisher or "", "publisher_name": names.get(i.publisher, ""),
                    "price": flt(prices.get((i.publisher, i.book, v)) or b.set_mrp)})
    return {"name": doc.name, "list_name": doc.list_name, "heading": doc.heading or "", "layout": doc.layout or "",
            "show_price": cint(doc.show_price), "books": out, "missing": len(doc.items) - len(out)}


@frappe.whitelist(methods=["POST"])
def save_list(profile_id, list_name, items, name=None, heading="", layout="", show_price=0):
    """Save the chosen books under a name; with `name`, that list is replaced."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.edit")
    list_name = (list_name or "").strip()[:140]
    if not list_name:
        frappe.throw(_("Write a name for the list."))
    same = frappe.db.get_value("Saved Book List", {"business_profile": profile_id, "list_name": list_name})
    if same and same != name:
        frappe.throw(_("You already have a list named {0}. Choose another name.").format(list_name))
    rows, seen = [], set()
    for it in frappe.parse_json(items) or []:
        key = (it.get("book"), (it.get("variant_name") or "")[:140])
        if key[0] and key not in seen:
            seen.add(key)
            rows.append({"book": key[0], "variant_name": key[1], "publisher": it.get("publisher") or None})
    if not rows:
        frappe.throw(_("Choose at least one book."))
    if len(rows) > MAX_BOOKS:
        frappe.throw(_("A list can hold {0} books at most.").format(MAX_BOOKS))
    if name:
        doc = _own(name, "catalog.edit")
        if doc.business_profile != profile_id:
            frappe.throw(_("This list belongs to another business."), frappe.PermissionError)
    else:
        if frappe.db.count("Saved Book List", {"business_profile": profile_id}) >= MAX_LISTS:
            frappe.throw(_("You already have {0} lists. Delete one first.").format(MAX_LISTS))
        doc = frappe.new_doc("Saved Book List")
    doc.update({"business_profile": profile_id, "list_name": list_name, "book_count": len(rows),
                "heading": (heading or "").strip()[:140], "layout": (layout or "")[:40], "show_price": cint(show_price)})
    doc.set("items", rows)
    doc.save(ignore_permissions=True)
    return {"name": doc.name, "list_name": doc.list_name, "book_count": doc.book_count}


@frappe.whitelist(methods=["POST"])
def delete_saved(name):
    _own(name, "catalog.edit")
    frappe.delete_doc("Saved Book List", name, ignore_permissions=True)
    return {"name": name}
