"""Quick adding for shops with thousands of books: find a book and add it with one click (and its quantity),
or paste a whole list of names (with quantities) and add every match at once. Little or no typing."""
import re

import frappe
from frappe import _
from frappe.utils import cint

MAX_LINES = 300


def _publisher_names(books):
    """Display name of each book's publisher (the business that listed it)."""
    owners = {b.owner_profile or b.publisher for b in books if (b.owner_profile or b.publisher)}
    if not owners:
        return {}
    return dict(frappe.get_all("BusinessProfile", filters={"name": ["in", list(owners)]}, fields=["name", "business_name"], as_list=True))


def _rows(profile_id, books, q=""):
    if not books:
        return []
    names = [b.book for b in books]
    listed = set(frappe.get_all("Business Catalog Item", filters={"business_profile": profile_id, "book": ["in", names]}, pluck="book"))
    qty = dict(frappe.db.sql(
        """select book, sum(quantity) from `tabStockLedger` where business_profile=%s and state='Available' and book in %s group by book""",
        (profile_id, tuple(names)),
    ))
    pubs = _publisher_names(books)
    qn = q.strip().casefold()
    out = []
    for b in books:
        owner = b.owner_profile or b.publisher
        out.append({
            "book": b.book, "title": b.title, "author": b.author or "", "isbn": b.isbn or "",
            "article_number": b.get("article_number") or "",
            "publisher": pubs.get(owner, "") if owner else "", "price": b.set_mrp or 0,
            "in_shop": b.book in listed or b.publisher == profile_id,
            "my_qty": cint(qty[b.book]) if b.book in qty else None,
            "exact": bool(qn) and qn in {(b.title or "").strip().casefold(), (b.title_ur or "").strip().casefold(), (b.title_en or "").strip().casefold(),
                                    (b.get("article_number") or "").strip().casefold()},
        })
    return out


def _search(q, limit):
    """Same matching as the counter bill: names, authors, ISBN, article numbers and publisher names."""
    from book_marketplace.catalog.api.bill_search import ORDER, TEXT_MATCH, search_args
    q = " ".join((q or "").split())
    return frappe.db.sql(
        f"""select b.name as book, b.title, b.title_ur, b.title_en, b.author, b.isbn, b.set_mrp, b.publisher, b.owner_profile,
            b.article_number
        from `tabBook` b
        where b.global_visibility=1 and {TEXT_MATCH.format(extra="")}
        {ORDER.format(exact_extra="", pre_extra="")}
        limit %(lim)s""",
        search_args(q, {"lim": limit}), as_dict=True,
    )


@frappe.whitelist()
def catalog_find(profile_id, q, limit=30):
    """Books of the whole catalogue matching what was typed, every publisher's edition on its own row,
    marked when already in this shop (with the shop's recorded quantity)."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.edit")
    q = " ".join((q or "").split())
    if len(q) < 2:
        return []
    return _rows(profile_id, _search(q, max(1, min(cint(limit) or 30, 60))), q)


def _add_one(profile_id, book_id, quantity):
    from book_marketplace.catalog.api.catalog import add_to_catalog
    from book_marketplace.stock_management.api.stock import set_catalog_quantity
    if not frappe.db.exists("Book", book_id):
        return "missing"
    added = False
    if not frappe.db.exists("Business Catalog Item", {"business_profile": profile_id, "book": book_id}) \
            and frappe.db.get_value("Book", book_id, "publisher") != profile_id:
        add_to_catalog(profile_id, book_id, storage_place="Shop")
        added = True
    if quantity not in (None, ""):
        set_catalog_quantity(profile_id, book_id, cint(quantity))
    return "added" if added else "updated"


@frappe.whitelist(methods=["POST"])
def quick_add(profile_id, book_id, quantity=None):
    """One click: the book goes into the shop's catalog (if not there) and gets its quantity (when given)."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.edit")
    if quantity not in (None, ""):
        assert_access(profile_id, "stock.edit")
        if cint(quantity) < 0:
            frappe.throw(_("Quantity cannot be negative."))
    res = _add_one(profile_id, book_id, quantity)
    if res == "missing":
        frappe.throw(_("Book not found."))
    return {"book": book_id, "result": res, "quantity": None if quantity in (None, "") else cint(quantity)}


_QTY_TAIL = re.compile(r"^(.*?)[\s,،\t:\-–]+(\d{1,6})\s*$")


def _parse(line):
    """'name<TAB>qty', 'name, qty', 'name - qty' or just 'name'."""
    line = " ".join(line.replace("\t", " \t ").split()) if "\t" not in line else line.strip()
    if "\t" in line:
        parts = [p.strip() for p in line.split("\t") if p.strip()]
        if len(parts) >= 2 and parts[-1].isdigit():
            return " ".join(parts[:-1]), cint(parts[-1])
        return " ".join(parts), None
    m = _QTY_TAIL.match(line)
    if m and m.group(1).strip():
        return m.group(1).strip(), cint(m.group(2))
    return line.strip(), None


@frappe.whitelist(methods=["POST"])
def match_list(profile_id, text):
    """A pasted list (one book per line, optional quantity at the end): the best matches of each line."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.edit")
    lines = [l for l in (text or "").splitlines() if l.strip()][:MAX_LINES]
    out = []
    for i, raw in enumerate(lines):
        name, qty = _parse(raw)
        if len(name) < 2:
            continue
        cands = _rows(profile_id, _search(name, 5), name)
        out.append({"line": i + 1, "text": raw.strip(), "name": name, "qty": qty, "matches": cands})
    return out


@frappe.whitelist(methods=["POST"])
def quick_add_many(profile_id, items):
    """Add many at once: items = [{book, quantity}] (quantity optional)."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.edit")
    if isinstance(items, str):
        items = frappe.parse_json(items)
    items = (items or [])[:MAX_LINES]
    if any(it.get("quantity") not in (None, "") for it in items):
        assert_access(profile_id, "stock.edit")
    counts = {"added": 0, "updated": 0, "missing": 0}
    for it in items:
        if not it.get("book"):
            continue
        q = it.get("quantity")
        if q not in (None, "") and cint(q) < 0:
            q = None
        counts[_add_one(profile_id, it["book"], q)] += 1
    return counts
