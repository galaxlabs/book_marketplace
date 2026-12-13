"""The business's book list: every book it holds (published by it, added by it, or in its own store catalog),
with the stock it has, and whether it is published on its own store.
Filters: availability (all, available, unavailable), publish state (all, published, unpublished), item type and text.
The text also matches ISBN, barcode and article number exactly, so a scanned code finds its book.
Sort: "alpha" (by title; for the same title the cheapest first) or "price" (cheapest first).
Books of the same title or ISBN from other publishers are listed too."""
import frappe

from book_marketplace.auth.api.auth import _assert_profile_owner


@frappe.whitelist()
def book_list(profile_id, text="", availability="all", published="all", limit=50, offset=0, item_type="", sort="alpha"):
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.view")
    limit = min(frappe.utils.cint(limit) or 50, 200)
    offset = frappe.utils.cint(offset)

    catalog = {r.book: r for r in frappe.get_all(
        "Business Catalog Item", filters={"business_profile": profile_id},
        fields=["name", "book", "is_active"], limit_page_length=0)}
    names = set(catalog)
    names |= set(frappe.get_all("Book", filters={"publisher": profile_id}, pluck="name", limit_page_length=0))
    names |= set(frappe.get_all("Book", filters={"owner_profile": profile_id}, pluck="name", limit_page_length=0))
    if not names:
        return {"books": [], "total": 0}

    # the same book from other publishers: a book with the same title or the same ISBN is listed too
    own = frappe.get_all("Book", filters={"name": ["in", list(names)]}, fields=["title", "isbn"], limit_page_length=0)
    titles = list({b.title for b in own if b.title})
    isbns = list({b.isbn for b in own if b.isbn})
    if titles or isbns:
        or_filters = []
        if titles:
            or_filters.append(["title", "in", titles])
        if isbns:
            or_filters.append(["isbn", "in", isbns])
        names |= set(frappe.get_all("Book", or_filters=or_filters, pluck="name", limit_page_length=0))

    held = {}
    for row in frappe.get_all("StockLedger", filters={"business_profile": profile_id, "state": "Available",
                                                      "book": ["in", list(names)]},
                              fields=["book", "quantity"], limit_page_length=0):
        held[row.book] = held.get(row.book, 0) + float(row.quantity or 0)

    books = frappe.get_all("Book", filters={"name": ["in", list(names)]},
                           fields=["name", "title", "title_ur", "title_en", "author", "publisher", "item_type", "isbn", "barcode",
                                   "article_number", "language", "binding", "edition", "set_mrp"],
                           order_by="title asc", limit_page_length=0)

    pub_ids = list({b.publisher for b in books if b.publisher})
    pub_names = {p.name: p.business_name for p in frappe.get_all(
        "BusinessProfile", filters={"name": ["in", pub_ids]}, fields=["name", "business_name"], limit_page_length=0)} if pub_ids else {}

    t = (text or "").strip().lower()
    out = []
    for b in books:
        if t:
            from book_marketplace.catalog.api.catalog import _bilingual_search_terms, _normalize_search_text
            codes = {(b.isbn or "").strip().lower(), (b.barcode or "").strip().lower(), (b.article_number or "").strip().lower()}
            hay = " ".join([b.title or "", b.title_ur or "", b.title_en or "", b.author or ""]).lower()
            hay_norm = _normalize_search_text(hay).lower()
            terms, _ = _bilingual_search_terms(t)
            if t not in codes and not any(term.lower() in hay or term.lower() in hay_norm for term in terms):
                continue
        if item_type and (b.item_type or "Book") != item_type:
            continue
        qty = held.get(b.name, 0)
        cat = catalog.get(b.name)
        is_published = bool(cat and cat.is_active)
        if availability == "available" and qty <= 0:
            continue
        if availability == "unavailable" and qty > 0:
            continue
        if published == "published" and not is_published:
            continue
        if published == "unpublished" and is_published:
            continue
        out.append({"name": b.name, "title": b.title, "title_en": b.title_en or "", "author": b.author or "",
                    "publisher": b.publisher or "", "publisher_name": pub_names.get(b.publisher, "") or b.publisher or "",
                    "isbn": b.isbn or "", "barcode": b.barcode or "", "language": b.language or "", "binding": b.binding or "",
                    "edition": b.edition or "", "mrp": float(b.set_mrp or 0),
                    "quantity": qty, "available": qty > 0, "published": is_published, "item_type": b.item_type or "Book",
                    "catalog_item": cat.name if cat else None})

    # no price (0) always goes last
    def price_key(r):
        return (r["mrp"] <= 0, r["mrp"])

    # the title decides first; the author is the second level (so one title's books group together, and the
    # author tells them apart); the cheapest comes first within the same title and author
    if sort == "price":
        out.sort(key=lambda r: price_key(r) + ((r["title"] or "").lower(), (r["author"] or "").lower()))
    else:
        out.sort(key=lambda r: ((r["title"] or "").lower(), (r["author"] or "").lower()) + price_key(r))
    return {"books": out[offset:offset + limit], "total": len(out)}
