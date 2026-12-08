import frappe
from frappe.model.document import Document


class PublisherDataSource(Document):
    """A publisher's own software feed (JSON or CSV link) that our server pulls; see catalog/api/data_source.py."""
    pass
