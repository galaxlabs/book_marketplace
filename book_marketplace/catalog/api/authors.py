"""Author profiles, contributor role tree, canonical suggestions, and admin author merges."""
import collections
import frappe
from frappe import _
from frappe.utils import now
from book_marketplace.catalog.author_utils import (
    merge_authors,
    normalize_author_key,
    resolve_author_canonical,
    roles_conflict,
)
from book_marketplace.catalog.contributor_roles import get_role_tree


def _publisher_profiles(user):
    return frappe.get_all("BusinessProfile", filters={"user": user, "profile_type": "Publisher"}, pluck="name", limit_page_length=0)


def _publishes(author, profiles):
    return frappe.db.exists("Book", {"author_profile": author, "publisher": ["in", profiles]}) if profiles else False


@frappe.whitelist(allow_guest=True)
def contributor_role_tree():
    """Return the contributor role tree (مصنف، مترجم، شارح، مفسر، محشی، تعلیق، اعراب، تحقیق و تدقیق…)."""
    return get_role_tree()


@frappe.whitelist(allow_guest=True)
def author_profile(name):
    """Public author profile: deduplicated unique works (one row per book, no publisher clutter) + roles."""
    from book_marketplace.catalog.api.catalog import _family_key
    from book_marketplace.catalog.doctype.book.book import normalize_title

    raw = " ".join((name or "").split())
    if not raw:
        return None
    canonical = raw if frappe.db.exists("AuthorProfile", raw) else resolve_author_canonical(raw)
    if not canonical or not frappe.db.exists("AuthorProfile", canonical):
        return None

    a = frappe.get_doc("AuthorProfile", canonical)

    # 1. Collect all visible books where canonical is main author OR in Book Contributor
    rows = frappe.db.sql(
        """SELECT name, title, sharh_of, cover_image
           FROM tabBook
           WHERE global_visibility = 1 AND (author_profile = %(canon)s OR author = %(canon)s)""",
        {"canon": canonical},
        as_dict=True,
    )
    by_name = {r.name: r for r in rows}

    explicit_roles = {}  # book_name -> [roles]
    if frappe.db.table_exists("Book Contributor"):
        c_rows = frappe.db.sql(
            """SELECT b.name, b.title, b.sharh_of, b.cover_image, bc.role
               FROM `tabBook Contributor` bc
               INNER JOIN tabBook b ON b.name = bc.parent
               WHERE b.global_visibility = 1 AND bc.author_profile = %(canon)s
               ORDER BY bc.display_order ASC""",
            {"canon": canonical},
            as_dict=True,
        )
        for r in c_rows:
            by_name.setdefault(r.name, r)
            if r.role:
                lst = explicit_roles.setdefault(r.name, [])
                if r.role not in lst:
                    lst.append(r.role)

    all_book_names = list(by_name.keys())
    listed_set = set()
    if all_book_names:
        listed_set = set(
            frappe.db.sql_list(
                "SELECT DISTINCT book FROM `tabBusiness Catalog Item` WHERE is_active = 1 AND book IN %s",
                (tuple(all_book_names),),
            )
        )

    # 2. Collapse multiple publisher editions of the same book into ONE unique entry
    groups = collections.OrderedDict()
    for b in by_name.values():
        key = _family_key(b.title) or normalize_title(b.title) or b.name
        roles = explicit_roles.get(b.name)
        if not roles:
            roles = ["شارح" if b.sharh_of else "مصنف"]
        entry = {
            "name": b.name,
            "title": b.title,
            "cover_image": b.cover_image,
            "listed": b.name in listed_set,
            "roles": roles,
        }
        g = groups.setdefault(key, {"items": [], "roles": []})
        g["items"].append(entry)
        for rl in roles:
            if rl not in g["roles"]:
                g["roles"].append(rl)

    deduped_books = []
    role_counts = collections.Counter()
    for g in groups.values():
        best = max(
            g["items"],
            key=lambda x: (x["listed"], bool(x["cover_image"]), -len(x["title"] or ""), x["name"]),
        )
        primary_role = g["roles"][0] if g["roles"] else "مصنف"
        for rl in g["roles"]:
            role_counts[rl] += 1
        deduped_books.append({
            "name": best["name"],
            "title": best["title"],
            "role": primary_role,
            "roles": g["roles"],
            "editions_count": len(g["items"]),
        })

    deduped_books.sort(key=lambda x: (x["title"] or "", x["name"]))
    aliases = [r.alias_name for r in (a.get("aliases") or []) if r.alias_name]
    roles_summary = [{"role": r, "count": c} for r, c in role_counts.most_common()]

    return {
        "author_name": a.author_name,
        "author_name_urdu": a.author_name_urdu,
        "introduction": a.introduction,
        "photo": a.photo,
        "aliases": aliases,
        "claim_status": a.claim_status or "Unclaimed",
        "verified_by": a.verified_by,
        "verified_on": a.verified_on,
        "books": deduped_books,
        "book_count": len(deduped_books),
        "roles": roles_summary,
    }


@frappe.whitelist(allow_guest=True)
def suggest_authors(text="", limit=15):
    """Canonical author autocomplete: matches AuthorProfile and Author Alias by text or normalized key."""
    limit = min(max(int(limit or 15), 1), 50)
    q = " ".join((text or "").split())
    if not q:
        rows = frappe.db.sql(
            """SELECT COALESCE(NULLIF(author_profile, ''), author) AS canon, COUNT(*) AS c
               FROM tabBook
               WHERE global_visibility = 1
                 AND COALESCE(NULLIF(author_profile, ''), author) NOT IN ('', '-', '--', '---', '—')
               GROUP BY canon
               ORDER BY c DESC, canon ASC
               LIMIT %(limit)s""",
            {"limit": limit},
            as_dict=True,
        )
        return [{"name": r.canon, "books": r.c, "matched_alias": None} for r in rows]

    norm_q = normalize_author_key(q)
    matches = {}

    for name in frappe.db.sql_list(
        "SELECT name FROM tabAuthorProfile WHERE author_name LIKE %s LIMIT 60",
        (f"%{q}%",),
    ):
        matches.setdefault(name, None)

    if frappe.db.table_exists("Author Alias"):
        for r in frappe.db.sql(
            "SELECT parent, alias_name FROM `tabAuthor Alias` WHERE alias_name LIKE %s LIMIT 60",
            (f"%{q}%",),
            as_dict=True,
        ):
            if r.parent not in matches:
                matches[r.parent] = r.alias_name

    if norm_q:
        for name in frappe.db.sql_list(
            "SELECT name FROM tabAuthorProfile WHERE norm_key LIKE %s LIMIT 60",
            (f"%{norm_q}%",),
        ):
            if name not in matches and not roles_conflict(q, name):
                matches[name] = None
        if frappe.db.table_exists("Author Alias"):
            for r in frappe.db.sql(
                "SELECT parent, alias_name FROM `tabAuthor Alias` WHERE norm_key LIKE %s LIMIT 60",
                (f"%{norm_q}%",),
                as_dict=True,
            ):
                if r.parent not in matches and not roles_conflict(q, r.parent):
                    matches[r.parent] = r.alias_name

    direct_books = frappe.db.sql(
        """SELECT COALESCE(NULLIF(author_profile, ''), author) AS canon, COUNT(*) AS c
           FROM tabBook
           WHERE global_visibility = 1
             AND COALESCE(NULLIF(author_profile, ''), author) LIKE %(like_q)s
             AND COALESCE(NULLIF(author_profile, ''), author) NOT IN ('', '-', '--', '---', '—')
           GROUP BY canon
           ORDER BY c DESC
           LIMIT 40""",
        {"like_q": f"%{q}%"},
        as_dict=True,
    )
    counts = {r.canon: r.c for r in direct_books}
    for r in direct_books:
        matches.setdefault(r.canon, None)

    missing = [c for c in matches if c not in counts]
    if missing:
        for r in frappe.db.sql(
            """SELECT COALESCE(NULLIF(author_profile, ''), author) AS canon, COUNT(*) AS c
               FROM tabBook
               WHERE global_visibility = 1
                 AND COALESCE(NULLIF(author_profile, ''), author) IN %(names)s
               GROUP BY canon""",
            {"names": tuple(missing)},
            as_dict=True,
        ):
            counts[r.canon] = r.c

    out = []
    for canon, alias in matches.items():
        if roles_conflict(q, canon):
            continue
        out.append({"name": canon, "books": int(counts.get(canon, 0)), "matched_alias": alias})

    ql = q.lower()
    out.sort(key=lambda x: (
        0 if x["name"].lower().startswith(ql) else 1,
        0 if q in x["name"] else 1,
        -x["books"],
        x["name"],
    ))
    return out[:limit]


@frappe.whitelist()
def merge_author_profiles(canonical_name, source_names, note=None):
    """Merge duplicate author names/profiles into a single canonical AuthorProfile (System Manager only)."""
    frappe.only_for("System Manager")
    if isinstance(source_names, str):
        source_names = frappe.parse_json(source_names)
    if not isinstance(source_names, (list, tuple)):
        frappe.throw(_("source_names must be a list"))
    res = merge_authors(canonical_name, list(source_names), note=note or "API merge")
    frappe.db.commit()
    return res


@frappe.whitelist()
def my_author_profile():
    return frappe.db.get_value("AuthorProfile", {"claimed_by": frappe.session.user}, "name")


@frappe.whitelist()
def claim_author(author, note=None):
    user = frappe.session.user
    if user == "Guest":
        frappe.throw(_("Please log in first."))
    canon = resolve_author_canonical(author) or author
    if not frappe.db.exists("AuthorProfile", canon):
        frappe.throw(_("Author not found"))
    if frappe.db.exists("AuthorProfile", {"claimed_by": user, "claim_status": ["in", ["Claimed", "Verified"]], "name": ["!=", canon]}):
        frappe.throw(_("Your account already claims another author profile."))
    cur = frappe.db.get_value("AuthorProfile", canon, ["claimed_by", "claim_status"], as_dict=True)
    if cur.claim_status == "Verified" and cur.claimed_by != user:
        frappe.throw(_("This author profile is already verified."))
    if cur.claim_status == "Claimed" and cur.claimed_by != user:
        frappe.throw(_("Someone else has already claimed this profile; a publisher will decide."))
    frappe.db.set_value("AuthorProfile", canon, {"claimed_by": user, "claim_status": "Claimed",
                                                 "claim_note": (note or "")[:500]})
    return {"author": canon, "claim_status": "Claimed"}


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
