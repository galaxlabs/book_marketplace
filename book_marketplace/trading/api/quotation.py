"""Quotations and proforma invoices for the counter: saved prices for a customer, printed, and turned into an
invoice (a sale) with one click. A quotation changes no stock and no khata until it becomes a sale."""
import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, nowdate

KINDS = ("Quotation", "Proforma Invoice")


def _assert(profile_id, perm):
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, perm)


def _view(doc):
    return {
        "name": doc.name, "doc_kind": doc.doc_kind, "status": doc.status, "seller_profile": doc.seller_profile,
        "customer_name": doc.customer_name or "", "customer_phone": doc.customer_phone or "",
        "quote_date": str(doc.quote_date or ""), "valid_until": str(doc.valid_until or ""),
        "discount_percent": flt(doc.discount_percent), "discount_amount": flt(doc.discount_amount),
        "subtotal": flt(doc.subtotal), "total_amount": flt(doc.total_amount), "notes": doc.notes or "",
        "converted_order": doc.converted_order or "",
        "items": [{"book": i.book, "title": i.title or i.book, "is_service": 0 if i.book else 1, "quantity": cint(i.quantity), "rate": flt(i.rate),
                   "list_price": flt(i.list_price or i.rate), "details": i.details or "",
                   "amount": flt(i.amount), "option": i.item_option or "", "label": i.option_label or ""} for i in doc.items],
    }


@frappe.whitelist(methods=["POST"])
def save_quotation(seller, items, doc_kind="Quotation", customer_name=None, customer_phone=None,
                   discount_percent=0, discount_amount=0, valid_days=15, notes=None):
    """Save the bill on screen as a quotation or proforma invoice (no stock change)."""
    _assert(seller, "sales.create")
    if doc_kind not in KINDS:
        frappe.throw(_("Choose quotation or proforma invoice."))
    if isinstance(items, str):
        items = frappe.parse_json(items)
    from book_marketplace.trading.api.shop_services import bill_lines
    services = bill_lines(items)
    rows = []
    for it in items or []:
        if not it.get("book"):
            continue
        if not frappe.db.exists("Book", it["book"]):
            frappe.throw(_("Book not found: {0}").format(it["book"]))
        qty = cint(it.get("quantity"))
        if qty <= 0:
            frappe.throw(_("Quantity must be at least 1."))
        rows.append({"book": it["book"], "title": it.get("title") or frappe.db.get_value("Book", it["book"], "title"),
                     "quantity": qty, "rate": flt(it.get("rate")),
                     "list_price": flt(it.get("list") or it.get("rate")), "details": (it.get("details") or "")[:140] or None,
                     "item_option": it.get("option") or None, "option_label": it.get("label") or None})
    # a line without a book is a service (binding ...)
    rows += [{"title": s["title"], "quantity": s["quantity"], "rate": s["rate"], "list_price": s["list"],
              "details": s["details"] or None, "option_label": s["label"] or None} for s in services]
    if not rows:
        frappe.throw(_("Add at least one book."))
    doc = frappe.get_doc({
        "doctype": "SalesQuotation", "doc_kind": doc_kind, "seller_profile": seller,
        "customer_name": (customer_name or "").strip() or None, "customer_phone": (customer_phone or "").strip() or None,
        "quote_date": nowdate(), "valid_until": add_days(nowdate(), max(1, min(cint(valid_days) or 15, 365))),
        "status": "Open", "discount_percent": flt(discount_percent), "discount_amount": flt(discount_amount),
        "notes": (notes or "").strip() or None, "items": rows,
    })
    doc.insert(ignore_permissions=True)
    return _view(doc)


@frappe.whitelist()
def list_quotations(profile_id, doc_kind=None, status=None, limit=100):
    _assert(profile_id, "sales.view")
    filters = {"seller_profile": profile_id}
    if doc_kind in KINDS:
        filters["doc_kind"] = doc_kind
    if status in ("Open", "Converted", "Cancelled"):
        filters["status"] = status
    return frappe.get_all(
        "SalesQuotation", filters=filters,
        fields=["name", "doc_kind", "status", "customer_name", "customer_phone", "quote_date", "valid_until",
                "total_amount", "converted_order"],
        order_by="creation desc", limit_page_length=max(1, min(cint(limit) or 100, 500)),
    )


def _load(name, perm):
    doc = frappe.get_doc("SalesQuotation", name)
    _assert(doc.seller_profile, perm)
    return doc


@frappe.whitelist()
def get_quotation(name):
    return _view(_load(name, "sales.view"))


@frappe.whitelist(methods=["POST"])
def convert_to_invoice(name):
    """One click: the quotation becomes a sale (invoice) with the same items, prices and discount.
    Missing stock is added at billing and counted later, as on the counter bill."""
    doc = _load(name, "sales.create")
    if doc.status == "Converted":
        frappe.throw(_("This was already made into invoice {0}.").format(doc.converted_order))
    if doc.status == "Cancelled":
        frappe.throw(_("A cancelled quotation cannot be made into an invoice."))
    from book_marketplace.trading.api.order import create_sale
    items = [{"book": i.book, "quantity": cint(i.quantity), "rate": flt(i.rate),
              **({"option": i.item_option} if i.item_option else {}),
              **({} if i.book else {"service": i.title, "label": i.option_label, "details": i.details})} for i in doc.items]
    res = create_sale(doc.seller_profile, items, customer_name=doc.customer_name, customer_phone=doc.customer_phone,
                      payment_status="Paid", discount_percent=flt(doc.discount_percent),
                      discount_amount=0 if flt(doc.discount_percent) else flt(doc.discount_amount), auto_stock=1)
    frappe.db.set_value("SalesQuotation", doc.name, {"status": "Converted", "converted_order": res["name"]})
    res["quotation"] = doc.name
    return res


@frappe.whitelist(methods=["POST"])
def cancel_quotation(name):
    doc = _load(name, "sales.create")
    if doc.status == "Converted":
        frappe.throw(_("It is already an invoice; it cannot be cancelled here."))
    frappe.db.set_value("SalesQuotation", doc.name, "status", "Cancelled")
    return {"name": doc.name, "status": "Cancelled"}
