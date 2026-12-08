import frappe
from frappe.model.document import Document


class CategoryVote(Document):
    def validate(self):
        dup = frappe.db.get_value("Category Vote", {"book": self.book, "axis": self.axis, "voter": self.voter}, "name")
        if dup and dup != self.name:
            frappe.throw("One vote per book and axis.")
