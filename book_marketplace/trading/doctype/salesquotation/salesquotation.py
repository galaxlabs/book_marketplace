import frappe
from frappe.model.document import Document
from frappe.utils import flt


class SalesQuotation(Document):
    """A quotation or proforma invoice: prices offered to a customer. It changes no stock and no khata;
    «make invoice» turns it into a sale (trading.api.quotation.convert_to_invoice)."""

    def validate(self):
        subtotal = 0
        for it in self.items:
            it.amount = flt(it.quantity) * flt(it.rate)
            subtotal += it.amount
        self.subtotal = subtotal
        disc = subtotal * flt(self.discount_percent) / 100 if flt(self.discount_percent) else flt(self.discount_amount)
        self.total_amount = max(subtotal - min(max(disc, 0), subtotal), 0)
