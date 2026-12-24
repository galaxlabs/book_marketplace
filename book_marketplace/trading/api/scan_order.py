"""Scan to order: the shop scans the codes of a publisher's printed list and gets, for each book, who sells it and at
what price. The order itself is made by create_purchase_order, which works out the prices again."""
import frappe
from frappe import _
from frappe.utils import flt

MAX_SELLERS = 12


def _find(code):
    code = (code or "").strip()
    if not code:
        frappe.throw(_("Please scan or enter a barcode/ISBN."))
    if frappe.db.exists("Book", code):
        return code
    from book_marketplace.catalog.api.catalog import lookup_by_barcode
    found = lookup_by_barcode(code)
    book = (found or {}).get("book")
    return book.get("name") if book else None


@frappe.whitelist()
def scan_book(buyer_profile, code):
    """One scanned book: its title, the copies the buyer has, and its sellers (the publisher first) with their prices."""
    from book_marketplace.auth.permissions import assert_access
    from book_marketplace.catalog.api import item_options as io
    from book_marketplace.trading.api.purchase_order import _on_hand, _price_info
    assert_access(buyer_profile, "purchases.manage")
    name = _find(code)
    book = name and frappe.db.get_value("Book", name, ["name", "title", "author", "publisher", "global_visibility"], as_dict=True)
    if not book or not book.global_visibility:
        frappe.throw(_("Book not found."), frappe.DoesNotExistError)
    ids = [book.publisher] if book.publisher else []
    ids += [s for s in frappe.get_all("Business Catalog Item", filters={"book": name, "is_active": 1},
                                      order_by="creation asc", pluck="business_profile") if s not in ids]
    ids = list(dict.fromkeys(i for i in ids if i and i != buyer_profile))
    names = {p.name: p.business_name for p in frappe.get_all(
        "BusinessProfile", filters={"name": ["in", ids or [""]], "status": "Approved"}, fields=["name", "business_name"])}
    owner = io.owner_of(name)
    sellers = []
    for s in [i for i in ids if i in names][:MAX_SELLERS]:
        mrp, disc, net = _price_info(s, name)
        options = []
        if s == owner and io.has_options(name):
            options = [{"id": o["id"], "label": o["label"], "price": round((flt(o["price"]) or mrp) * (1 - flt(disc) / 100), 2)}
                       for o in io.options_of(name)]
        sellers.append({"seller": s, "seller_name": names[s] or s, "mrp": flt(mrp), "discount_percent": flt(disc),
                        "price": flt(net), "options": options})
    return {"book": name, "title": book.title, "author": book.author or "", "own": book.publisher == buyer_profile,
            "on_hand": _on_hand(buyer_profile, name), "sellers": sellers}
