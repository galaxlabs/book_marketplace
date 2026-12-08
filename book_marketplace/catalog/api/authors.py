"""Author profiles: a reader can claim «I am this author»; a publisher who published one of the author's books verifies it.
Only a verified author gets the author's own space (manuscripts and history come next)."""
import frappe
from frappe import _
from frappe.utils import cint, now


def _publisher_profiles(user):
    return frappe.get_all("BusinessProfile", filters={"user": user, "profile_type": "Publisher"}, pluck="name", limit_page_length=0)


def _publishes(author, profiles):
    return frappe.db.exists("Book", {"author_profile": author, "publisher": ["in", profiles]}) if profiles else False


@frappe.whitelist(allow_guest=True)
def author_profile(name):
    if not name or not frappe.db.exists("AuthorProfile", name):
        return None
    a = frappe.get_doc("AuthorProfile", name)
    books = frappe.get_all("Book", filters={"author_profile": name}, fields=["name", "title", "publisher"],
                           order_by="title asc", limit_page_length=100)
    pubs = {p.name: p.business_name for p in frappe.get_all("BusinessProfile", filters={"name": ["in", [b.publisher for b in books] or [""]]},
                                                            fields=["name", "business_name"], limit_page_length=0)}
    for b in books:
        b["publisher_name"] = pubs.get(b.publisher, "")
    return {"author_name": a.author_name, "author_name_urdu": a.author_name_urdu, "introduction": a.introduction,
            "photo": a.photo, "claim_status": a.claim_status or "Unclaimed",
            "verified_by": pubs.get(a.verified_by) or a.verified_by, "verified_on": a.verified_on,
            "books": books, "book_count": frappe.db.count("Book", {"author_profile": name})}


@frappe.whitelist()
def my_author_profile():
    return frappe.db.get_value("AuthorProfile", {"claimed_by": frappe.session.user}, "name")


@frappe.whitelist()
def claim_author(author, note=None):
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Please log in first."))
    if not frappe.db.exists("AuthorProfile", author):
        frappe.throw(_("Author not found"))
    if frappe.db.exists("AuthorProfile", {"claimed_by": user, "claim_status": ["in", ["Claimed", "Verified"]], "name": ["!=", author]}):
        frappe.throw(_("Your account already claims another author profile."))
    cur = frappe.db.get_value("AuthorProfile", author, ["claimed_by", "claim_status"], as_dict=True)
    if cur.claim_status == "Verified" and cur.claimed_by != user:
        frappe.throw(_("This author profile is already verified."))
    if cur.claim_status == "Claimed" and cur.claimed_by != user:
        frappe.throw(_("Someone else has already claimed this profile; a publisher will decide."))
    frappe.db.set_value("AuthorProfile", author, {"claimed_by": user, "claim_status": "Claimed",
                                                  "claim_note": (note or "")[:500]})
    return {"author": author, "claim_status": "Claimed"}


@frappe.whitelist()
def pending_author_claims():
    """For a publisher: claimed profiles whose books this publisher published, waiting for verification."""
    profiles = _publisher_profiles(frappe.session.user)
    if not profiles:
        return []
    authors = frappe.get_all("Book", filters={"publisher": ["in", profiles], "author_profile": ["!=", ""]},
                             pluck="author_profile", limit_page_length=0)
    rows = frappe.get_all("AuthorProfile", filters={"name": ["in", list(set(authors)) or [""]], "claim_status": "Claimed"},
                          fields=["name", "author_name", "claim_note", "claimed_by"], limit_page_length=0)
    return rows


@frappe.whitelist()
def decide_author_claim(author, decision):
    user = frappe.session.user
    if decision not in ("Verified", "Rejected"):
        frappe.throw(_("Decision must be Verified or Rejected"))
    profiles = _publisher_profiles(user)
    if not profiles or not _publishes(author, profiles):
        frappe.throw(_("Only a publisher of this author's book can decide."))
    if frappe.db.get_value("AuthorProfile", author, "claim_status") != "Claimed":
        frappe.throw(_("No pending claim on this profile."))
    if decision == "Verified":
        frappe.db.set_value("AuthorProfile", author, {"claim_status": "Verified", "verified_by": profiles[0],
                                                      "verified_on": now()})
    else:
        frappe.db.set_value("AuthorProfile", author, {"claim_status": "Unclaimed", "claimed_by": None, "claim_note": None})
    return {"author": author, "claim_status": decision}
