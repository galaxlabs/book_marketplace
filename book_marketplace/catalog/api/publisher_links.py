"""Links between shops and publishers, from the catalogs alone (nothing new is stored).

- shop_publishers: the publishers whose books this shop has in its catalog (its publisher list).
- publisher_stockists: the shops that have at least one of this publisher's books in their catalog.
Only names, cities and counts are returned; no contact details."""
import frappe
from frappe import _

from book_marketplace.auth.api.auth import _assert_profile_owner


def _profiles(names):
    if not names:
        return {}
    return {p.name: p for p in frappe.get_all("BusinessProfile", filters={"name": ["in", list(names)]},
                                               fields=["name", "business_name", "city", "profile_type", "user"])}


def _editions(exclude=None):
    """Each publisher's list: the (book, edition) pairs of its own active, visible offers."""
    eds = {}
    for r in frappe.db.sql("""select o.business_profile p, o.book, ifnull(o.variant_name, '') v
            from `tabBusiness Catalog Item` o
            join `tabBusinessProfile` bp on bp.name = o.business_profile and bp.profile_type = 'Publisher'
            join `tabBook` b on b.name = o.book and b.global_visibility = 1
            where o.is_active = 1""", as_dict=True):
        if r.p != exclude:
            eds.setdefault(r.p, set()).add((r.book, r.v))
    return eds


@frappe.whitelist()
def shop_publishers(profile_id):
    """The publishers whose lists this shop has added: each with how many of its editions the shop has, out of all of
    them (complete when the shop has the whole list)."""
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.view")
    eds = _editions(exclude=profile_id)
    mine, legacy = set(), {}
    for r in frappe.db.sql("""select bci.book, ifnull(bci.variant_name, '') v, b.publisher
            from `tabBusiness Catalog Item` bci join `tabBook` b on b.name = bci.book
            where bci.business_profile = %s and bci.is_active = 1""", (profile_id,), as_dict=True):
        mine.add((r.book, r.v))
        if r.publisher and r.publisher != profile_id:
            legacy.setdefault(r.publisher, set()).add((r.book, r.v))
    counts, totals = {}, {p: len(e) for p, e in eds.items()}
    for p, e in eds.items():
        n = len(e & mine)
        if n:
            counts[p] = n
    for p, e in legacy.items():          # books whose publisher is set, when that publisher lists no editions of them
        if p not in counts and e:
            counts[p] = len(e)
    info = _profiles(list(counts))
    out = []
    for p, n in sorted(counts.items(), key=lambda x: -x[1]):
        i = info.get(p) or frappe._dict()
        total = totals.get(p, 0)
        out.append({"publisher": p, "user": i.get("user") or "", "business_name": i.get("business_name") or p,
                    "city": i.get("city") or "", "books": n, "total": total, "complete": bool(total) and n >= total})
    return out


@frappe.whitelist()
def add_publisher_list(profile_id, publisher, discount_percent=None, shelf=None, storage_place=None):
    """Adds a publisher's whole list to this shop: every edition the publisher offers that the shop does not have yet,
    with the publisher's prices and the shop's own discount, shelf and place."""
    from book_marketplace.auth.api.auth import _assert_profile_access
    from book_marketplace.catalog.api.catalog import _catalog_row
    _assert_profile_access(profile_id, "catalog.edit")
    if publisher == profile_id:
        frappe.throw(_("A publisher's own books are already in its list."))
    if frappe.db.get_value("BusinessProfile", publisher, "profile_type") != "Publisher":
        frappe.throw(_("Not a publisher."))
    have = {(r.book, r.v) for r in frappe.db.sql("""select book, ifnull(variant_name, '') v from `tabBusiness Catalog Item`
        where business_profile = %s""", (profile_id,), as_dict=True)}
    added = 0
    for o in frappe.db.sql("""select o.book, ifnull(o.variant_name, '') v, o.selling_price, o.trade_price
            from `tabBusiness Catalog Item` o join `tabBook` b on b.name = o.book and b.global_visibility = 1
            where o.business_profile = %s and o.is_active = 1""", (publisher,), as_dict=True):
        if (o.book, o.v) in have:
            continue
        doc = frappe.get_doc(_catalog_row(profile_id, o.book, o.selling_price, o.trade_price, discount_percent,
                                          shelf, storage_place or ""))
        doc.variant_name = o.v or None
        doc.insert(ignore_permissions=True)
        have.add((o.book, o.v))
        added += 1
    return {"added": added}


@frappe.whitelist()
def publisher_stockists(profile_id):
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.view")
    if frappe.db.get_value("BusinessProfile", profile_id, "profile_type") != "Publisher":
        frappe.throw(_("Only a publisher sees its stockists."), frappe.PermissionError)
    rows = frappe.db.sql("""
        SELECT bci.business_profile AS shop, COUNT(*) AS books
        FROM `tabBusiness Catalog Item` bci
        INNER JOIN `tabBook` b ON b.name = bci.book
        WHERE b.publisher = %s AND bci.business_profile != %s AND bci.is_active = 1
        GROUP BY bci.business_profile
        ORDER BY books DESC
    """, (profile_id, profile_id), as_dict=True)
    info = _profiles([r.shop for r in rows])
    return [{"shop": r.shop, "user": (info.get(r.shop) or frappe._dict()).get("user") or "",
             "business_name": (info.get(r.shop) or frappe._dict()).get("business_name") or r.shop,
             "city": (info.get(r.shop) or frappe._dict()).get("city") or "", "books": r.books} for r in rows]


@frappe.whitelist()
def remove_publisher_books(profile_id, publisher):
    """Takes every book of one publisher off this shop's list. The books stay with the publisher.
    A publisher's own books are not removed here (it unpublishes them instead)."""
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    if publisher == profile_id:
        frappe.throw(_("A publisher cannot remove its own books from its list."))
    # the publisher's editions (its own offers), and books whose publisher is set to it
    theirs = _editions(exclude=profile_id).get(publisher, set())
    items = [r for r in frappe.db.sql("""
        SELECT bci.name, bci.book, IFNULL(bci.variant_name, '') v, b.publisher FROM `tabBusiness Catalog Item` bci
        INNER JOIN `tabBook` b ON b.name = bci.book
        WHERE bci.business_profile = %s
    """, (profile_id,), as_dict=True) if (r.book, r.v) in theirs or r.publisher == publisher]
    for it in items:
        frappe.delete_doc("Business Catalog Item", it.name, ignore_permissions=True)
    return {"removed": len(items)}
