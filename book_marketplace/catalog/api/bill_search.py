"""Fast item search for the counter bill, and the list of items sold without a stock count.

bill_search: answers while the seller types (title, author, article code, ISBN, barcode), own shop first.
stock_to_count: items sold before their quantity was known; the seller counts them and fills the number.
fill_count: put the counted quantity (adds the book to the catalog first when it is not there)."""
import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, nowdate

BILL_IN = "Added at billing, count later"
MANUAL = "Quantity set by hand"


def _net(list_price, pct):
    return round(flt(list_price) * (100 - flt(pct)) / 100)


def _row(r, in_shop, q, pubs=None):
    title = r.title or r.book
    code = (r.get("article_code") or r.get("article_number") or "").strip()
    exact = q.casefold() in {
        (r.title or "").strip().casefold(), (r.title_ur or "").strip().casefold(),
        (r.title_en or "").strip().casefold(), code.casefold(), (r.get("article_number") or "").strip().casefold(),
    }
    tracked = cint(r.get("tracked")) > 0
    owner = r.get("owner_profile") or r.get("publisher")
    return {
        "book": r.book,
        "title": title,
        "title_ur": r.title_ur or "",
        "author": r.author or "",
        "article_code": code,
        "publisher": (pubs or {}).get(owner, "") if owner else "",
        "isbn": r.isbn or "",
        "price": _net(r.get("selling_price") or r.set_mrp, r.get("discount_percent") or 0) if in_shop else _net(r.set_mrp, 0),
        "list_price": flt(r.get("selling_price") or r.set_mrp),
        "discount_percent": flt(r.get("discount_percent") or 0) if in_shop else 0,
        "stock": cint(r.get("stock")) if tracked else None,
        "in_shop": in_shop,
        "exact": exact,
    }


def business_name_filters(text):
    """or_filters for a business name typed in Arabic or Urdu spelling (الفكر = الفکر); the Urdu name is in business_name_local."""
    from book_marketplace.catalog.api.catalog import _normalize_search_text

    return [[f, "like", f"%{t}%"] for t in dict.fromkeys((text, _normalize_search_text(text))) if t
            for f in ("business_name", "business_name_local")]


def publisher_scope(q):
    """Businesses whose name is what was typed (or its first words), and the rest of the text.
    «قدرت اللہ» -> that company's items; «قدرت اللہ 208» -> its items whose article or name starts with 208."""
    words = q.split()
    for k in range(len(words), 0, -1):
        name = " ".join(words[:k])
        if len(name) < 3:
            break
        pubs = frappe.get_all("BusinessProfile", or_filters=business_name_filters(name), pluck="name", limit_page_length=10)
        if pubs:
            return pubs, " ".join(words[k:]), k == len(words)
    return [], "", False


def search_args(q, extra=None):
    """Query values shared by the counter bill and quick add: text, codes, and a publisher scope."""
    digits = re.sub(r"[\s-]", "", q)
    pubs, rest, whole = publisher_scope(q)
    args = {"q": q, "like": f"%{q}%", "pre": f"{q}%", "dpre": f"{digits}%",
            "pubs": tuple(pubs) or ("-",), "rest": rest, "rlike": f"%{rest}%", "rpre": f"{rest}%", "haspub": 1 if pubs else 0,
            "wholepub": 1 if whole else 0}
    args.update(extra or {})
    return args


# a book matches by name, author, ISBN, barcode, its article number (start), or its publisher's name
TEXT_MATCH = """(b.title like %(like)s or b.title_ur like %(like)s or b.title_en like %(like)s or b.author like %(like)s
    or b.isbn like %(pre)s or replace(b.isbn, '-', '') like %(dpre)s or b.barcode like %(pre)s or b.article_number like %(pre)s {extra}
    or (%(haspub)s = 1 and (b.owner_profile in %(pubs)s or b.publisher in %(pubs)s)
        and (%(rest)s = '' or b.title like %(rlike)s or b.title_ur like %(rlike)s or b.article_number like %(rpre)s)))"""
# exact name or article first; then a publisher's items when the whole text was its name; then names starting so
ORDER = """order by (b.title=%(q)s or b.title_ur=%(q)s or b.title_en=%(q)s or b.article_number=%(q)s {exact_extra}) desc,
    (%(wholepub)s = 1 and (b.owner_profile in %(pubs)s or b.publisher in %(pubs)s)) desc,
    (b.title like %(pre)s or b.title_ur like %(pre)s or b.title_en like %(pre)s or b.article_number like %(pre)s {pre_extra}) desc,
    b.article_number, b.title"""


def publisher_names(rows):
    owners = {r.get("owner_profile") or r.get("publisher") for r in rows} - {None, ""}
    if not owners:
        return {}
    return dict(frappe.get_all("BusinessProfile", filters={"name": ["in", list(owners)]}, fields=["name", "business_name"], as_list=True))


@frappe.whitelist()
def bill_search(profile_id, q, limit=15):
    """Items for the bill as the seller types. Own catalog (and a publisher's own books) first, exact names and
    article numbers first; then other books of the general catalogue, marked as not in the shop.
    Matches names, authors, ISBN, barcode, article numbers (from the start) and publisher names."""
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "sales.create")
    q = " ".join((q or "").split())
    if not q:
        return []
    limit = max(1, min(cint(limit) or 15, 30))
    args = search_args(q, {"p": profile_id, "lim": limit})
    cols = "b.name as book, b.title, b.title_ur, b.title_en, b.author, b.isbn, b.set_mrp, b.article_number, b.owner_profile, b.publisher"
    stock_cols = """
        (select sum(sl.quantity) from `tabStockLedger` sl where sl.business_profile=%(p)s and sl.book=b.name and sl.state='Available') as stock,
        (select count(*) from `tabStockLedger` sl where sl.business_profile=%(p)s and sl.book=b.name) as tracked"""
    own = frappe.db.sql(
        f"""select {cols}, ci.article_code, ci.selling_price, ci.discount_percent, {stock_cols}
        from `tabBusiness Catalog Item` ci join `tabBook` b on b.name = ci.book
        where ci.business_profile=%(p)s and ci.is_active=1
          and {TEXT_MATCH.format(extra="or ci.article_code like %(pre)s")}
        {ORDER.format(exact_extra="or ci.article_code=%(q)s", pre_extra="or ci.article_code like %(pre)s")}
        limit %(lim)s""",
        args, as_dict=True,
    )
    found = list(own)
    seen = {r.book for r in own}
    # a publisher sells its own visible books even when they are not catalog rows
    pub = []
    if len(found) < limit:
        pub = frappe.db.sql(
            f"""select {cols}, b.discount_percent, {stock_cols}
            from `tabBook` b
            where b.publisher=%(p)s and b.global_visibility=1 and {TEXT_MATCH.format(extra="")}
            {ORDER.format(exact_extra="", pre_extra="")}
            limit %(lim)s""",
            args, as_dict=True,
        )
        pub = [r for r in pub if r.book not in seen]
        seen.update(r.book for r in pub)
    # then the general catalogue (two letters at least, so one key press does not scan everything)
    rest = []
    if len(found) + len(pub) < limit and len(q) >= 2:
        rest = frappe.db.sql(
            f"""select {cols}
            from `tabBook` b
            where b.global_visibility=1 and {TEXT_MATCH.format(extra="")}
            {ORDER.format(exact_extra="", pre_extra="")}
            limit 60""",
            args, as_dict=True,
        )
        rest = [r for r in rest if r.book not in seen]
    names = publisher_names(found + pub + rest)
    rows = [_row(r, 1, q, names) for r in found] + [_row(r, 1, q, names) for r in pub]
    rows = rows[:limit]
    # general catalogue: the same title by the same author from several publishers comes once (with the number
    # of editions); items with an article number are separate articles and stay on their own rows
    groups = {}
    for r in rest:
        key = r.book if (r.article_number or "").strip() else ((r.title or "").strip().casefold(), (r.author or "").strip().casefold())
        g = groups.get(key)
        if g is None:
            groups[key] = g = _row(r, 0, q, names)
            g["editions"] = 0
        g["editions"] += 1
        if not g["price"] and r.set_mrp:  # keep an edition that has a price
            g.update({"book": r.book, "price": _net(r.set_mrp, 0), "list_price": flt(r.set_mrp)})
    for g in groups.values():
        if len(rows) >= limit:
            break
        rows.append(g)
    # exact names / articles first, own shop before the general catalogue
    rows.sort(key=lambda x: (not x["exact"], not x["in_shop"]))
    return rows


@frappe.whitelist()
def stock_to_count(profile_id, days=120):
    """Items this shop sold without a known quantity, newest first:
    stock added at billing and not counted since, and sold books that have no stock record at all."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "stock.view")
    since = add_days(nowdate(), -max(1, min(cint(days) or 120, 365)))
    added = frappe.db.sql(
        """select m.book, sum(m.`change`) as qty, max(m.occurred_on) as last_on
        from `tabStockMovement` m
        where m.business_profile=%(p)s and m.reason=%(bill_in)s and m.occurred_on >= %(since)s
          and not exists (select 1 from `tabStockMovement` x where x.ledger=m.ledger and x.reason=%(manual)s
                          and x.occurred_on > m.occurred_on)
        group by m.book""",
        {"p": profile_id, "bill_in": BILL_IN, "manual": MANUAL, "since": since}, as_dict=True,
    )
    untracked = frappe.db.sql(
        """select i.book, sum(i.quantity) as qty, max(o.creation) as last_on
        from `tabInternalOrder` o join `tabInternalOrderItem` i on i.parent = o.name
        where o.seller_profile=%(p)s and o.order_type='Sale' and o.creation >= %(since)s and ifnull(i.item_option, '')=''
          and not exists (select 1 from `tabStockLedger` sl where sl.business_profile=%(p)s and sl.book=i.book)
        group by i.book""",
        {"p": profile_id, "since": since}, as_dict=True,
    )
    out = {}
    for r, kind in [(r, "added") for r in added] + [(r, "untracked") for r in untracked]:
        out[r.book] = {"book": r.book, "sold": cint(r.qty), "last_on": str(r.last_on or ""), "kind": kind}
    if not out:
        return []
    info = frappe.get_all("Book", filters={"name": ["in", list(out)]}, fields=["name", "title", "author", "publisher"])
    listed = set(frappe.get_all("Business Catalog Item", filters={"business_profile": profile_id, "book": ["in", list(out)]}, pluck="book"))
    for b in info:
        o = out[b.name]
        o.update({"title": b.title, "author": b.author or "", "in_catalog": b.name in listed or b.publisher == profile_id})
    return sorted(out.values(), key=lambda x: x["last_on"], reverse=True)


@frappe.whitelist(methods=["POST"])
def fill_count(profile_id, book_id, quantity):
    """The counted quantity of a book; a book that is not in the shop's catalog is added to it first."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "stock.edit")
    if not frappe.db.exists("Book", book_id):
        frappe.throw(_("Book not found."))
    listed = frappe.db.exists("Business Catalog Item", {"business_profile": profile_id, "book": book_id})
    if not listed and frappe.db.get_value("Book", book_id, "publisher") != profile_id:
        from book_marketplace.catalog.api.catalog import add_to_catalog
        add_to_catalog(profile_id, book_id, storage_place="Shop")
    from book_marketplace.stock_management.api.stock import set_catalog_quantity
    return set_catalog_quantity(profile_id, book_id, quantity)
