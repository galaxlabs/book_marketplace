"""A seller's whole list for the order form, read with a few queries instead of several for each book.
The prices follow the same rule as purchase_order._price_info, which still decides the price of the order itself."""
import frappe
from frappe.utils import flt

from book_marketplace.catalog.api import item_options as io
from book_marketplace.catalog.api.catalog import shop_general_price

BOOK_FIELDS = "b.name, b.title, b.author, b.publisher, b.set_mrp, b.owner_profile"


def _first(rows, key):
    """One row for each key: the first, as frappe.db.get_value takes it (rows come newest first)."""
    out = {}
    for r in rows:
        out.setdefault(key(r), r)
    return out


def seller_books(seller):
    """Each row: title, author, MRP, the discount rate that applies, the net price, and the sizes or colours."""
    books = {b.name: b for b in frappe.db.sql(
        f"select {BOOK_FIELDS} from tabBook b where b.publisher=%s", seller, as_dict=True)}
    listed = _first(frappe.db.sql(
        """select book, selling_price, trade_price, discount_percent from `tabBusiness Catalog Item`
           where business_profile=%s and is_active=1 order by modified desc""", seller, as_dict=True), lambda r: r.book)
    # books of other publishers which this seller holds, and the list price each of those publishers sets
    others, prices = [b for b in listed if b not in books], {}
    for n in range(0, len(others), 1000):
        part = (others[n:n + 1000],)
        books.update({b.name: b for b in frappe.db.sql(
            f"select {BOOK_FIELDS} from tabBook b where b.name in %s", part, as_dict=True)})
        for r in frappe.db.sql("""select business_profile, book, selling_price from `tabBusiness Catalog Item`
                                  where book in %s order by modified desc""", part, as_dict=True):
            prices.setdefault((r.business_profile, r.book), r.selling_price)
    sized = set(frappe.db.sql_list(
        """select distinct o.parent from `tabItem Option` o join tabBook b on b.name=o.parent
           where o.parenttype='Book' and ifnull(nullif(b.owner_profile, ''), b.publisher)=%s""", seller))
    general = flt(frappe.db.get_value("BusinessProfile", seller, "default_discount_percent"))
    out = []
    for name, b in books.items():
        mrp, row = flt(b.set_mrp), listed.get(name)
        if row:
            net = flt(row.trade_price) or shop_general_price(seller, b.publisher, mrp, row.selling_price, name, prices) or mrp
            disc = flt(row.discount_percent) or (round((1 - net / mrp) * 100, 2) if mrp and net < mrp else 0)
        else:
            disc, net = general, round(mrp * (1 - general / 100), 2)
        line = {"book": name, "title": b.title, "author": b.author, "mrp": mrp, "discount_percent": disc, "price": net,
                "discount_amount": round(mrp - net, 2)}
        if name in sized:
            line["options"] = [{**o, "net_price": round((o["price"] or mrp) * (1 - flt(disc) / 100), 2)}
                               for o in io.options_of(name)]
        out.append(line)
    return sorted(out, key=lambda x: (x["title"] or "").lower())


def on_hand_of(profile):
    """{book: copies this shop has now}, all branches, Available."""
    if not profile:
        return {}
    return {r[0]: flt(r[1]) for r in frappe.db.sql(
        """select book, sum(quantity) from tabStockLedger
           where business_profile=%s and state='Available' group by book""", profile)}
