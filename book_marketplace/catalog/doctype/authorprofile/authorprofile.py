from frappe.model.document import Document


class AuthorProfile(Document):
    def before_save(self):
        from book_marketplace.catalog.author_utils import normalize_author_key

        self.author_name = " ".join((self.author_name or "").split())
        self.norm_key = normalize_author_key(self.author_name)
        seen = set()
        cleaned_rows = []
        for row in self.get("aliases") or []:
            val = " ".join((row.alias_name or "").split())
            if not val or val == self.author_name or val in seen:
                continue
            seen.add(val)
            row.alias_name = val
            row.norm_key = normalize_author_key(val)
            cleaned_rows.append(row)
        if len(cleaned_rows) != len(self.get("aliases") or []):
            self.set("aliases", cleaned_rows)
