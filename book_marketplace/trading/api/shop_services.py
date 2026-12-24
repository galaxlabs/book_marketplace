"""Services a shop offers next to its books (binding, repair, lamination ...), each with its own prices by size and
variety. A service has no stock: on a bill it is a line with a name, a size and a price, not linked to a book."""
import frappe
from frappe import _
from frappe.utils import cint, flt

KINDS = ("Binding", "Repair", "Lamination", "Printing", "Photocopy", "Other")
MAX_RATES = 100


def _view(doc):
    return {
        "name": doc.name, "service_type": doc.service_type, "service_title": doc.service_title, "unit": doc.unit or "",
        "note": doc.note or "", "is_active": cint(doc.is_active), "show_on_store": cint(doc.show_on_store),
        "rates": [{"size": r.size or "", "variety": r.variety or "", "price": flt(r.price)} for r in doc.rates],
    }


def _of(profile_id, **filters):
    names = frappe.get_all("Shop Service", filters={"business_profile": profile_id, **filters},
                           order_by="creation asc", pluck="name", limit_page_length=200)
    return [_view(frappe.get_doc("Shop Service", n)) for n in names]


@frappe.whitelist()
def list_services(profile_id):
    """All services of the business, also the stopped ones (for its own panel)."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.view")
    return _of(profile_id)


@frappe.whitelist(allow_guest=True)
def store_services(profile_id):
    """What visitors of the shop's store page see."""
    if not profile_id or frappe.db.get_value("BusinessProfile", profile_id, "status") != "Approved":
        return []
    return _of(profile_id, is_active=1, show_on_store=1)


@frappe.whitelist(methods=["POST"])
def save_service(profile_id, service):
    """Add a service or change one. Only who may change prices."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "prices.edit")
    data = frappe.parse_json(service) or {}
    title = (data.get("service_title") or "").strip()[:140]
    if not title:
        frappe.throw(_("Write the name of the service."))
    if data.get("service_type") not in KINDS:
        frappe.throw(_("Choose the kind of service."))
    rates, seen = [], set()
    for r in data.get("rates") or []:
        size, variety = (r.get("size") or "").strip()[:60], (r.get("variety") or "").strip()[:80]
        price = flt(r.get("price"))
        if not size and not variety and not price:
            continue
        if price <= 0:
            frappe.throw(_("Write a price for {0}.").format(size or variety))
        if (size, variety) in seen:
            frappe.throw(_("{0} is written twice.").format(" ".join(x for x in (size, variety) if x)))
        seen.add((size, variety))
        rates.append({"size": size, "variety": variety, "price": price})
    if not rates:
        frappe.throw(_("Write at least one price."))
    if len(rates) > MAX_RATES:
        frappe.throw(_("A service can have {0} prices at most.").format(MAX_RATES))
    doc = _own(data["name"], profile_id) if data.get("name") else frappe.new_doc("Shop Service")
    doc.update({
        "business_profile": profile_id, "service_type": data["service_type"], "service_title": title,
        "unit": (data.get("unit") or "").strip()[:60], "note": (data.get("note") or "").strip()[:500],
        "is_active": cint(data.get("is_active", 1)), "show_on_store": cint(data.get("show_on_store", 1)),
    })
    doc.set("rates", rates)
    doc.save(ignore_permissions=True)
    return _view(doc)


@frappe.whitelist(methods=["POST"])
def delete_service(profile_id, name):
    """Remove a service. Old bills keep their own copy of its name and price."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "prices.edit")
    _own(name, profile_id)
    frappe.delete_doc("Shop Service", name, ignore_permissions=True)
    return {"name": name}


def _own(name, profile_id):
    doc = frappe.get_doc("Shop Service", name)
    if doc.business_profile != profile_id:
        frappe.throw(_("This service belongs to another business."), frappe.PermissionError)
    return doc


def bill_lines(items):
    """The service lines of a bill: [{service, label, quantity, rate}] -> checked rows."""
    out = []
    for it in items or []:
        if it.get("book") or not (it.get("service") or "").strip():
            continue
        qty, rate = cint(it.get("quantity")), flt(it.get("rate"))
        if qty <= 0:
            frappe.throw(_("Quantity must be at least 1."))
        if rate < 0:
            frappe.throw(_("The price cannot be below zero."))
        out.append({"title": it["service"].strip()[:140], "label": (it.get("label") or "").strip()[:140], "quantity": qty,
                    "rate": rate, "list": flt(it.get("list")) or rate, "details": (it.get("details") or "").strip()[:140]})
    return out
