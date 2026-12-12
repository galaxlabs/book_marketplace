from frappe.utils.nestedset import NestedSet


class ContributorRole(NestedSet):
    nsm_parent_field = "parent_contributor_role"
