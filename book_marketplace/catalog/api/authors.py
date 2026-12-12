"""Author profiles, contributor role tree, canonical suggestions, and admin author merges."""
import collections
import re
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


_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_HIJRI_RE = re.compile(r"[ھهہ]|\b(?:AH|H)\b|ہجری", re.IGNORECASE)


def _parse_year_sort(val):
    """Convert composition year text (Hijri or Gregorian, Urdu/Arabic/ASCII digits) to an approximate CE integer for sorting."""
    s = str(val or "").strip()
    if not s:
        return None
    norm = s.translate(_DIGIT_TRANS)
    m = re.search(r"(\d{3,4})", norm)
    if not m:
        return None
    y = int(m.group(1))
    if _HIJRI_RE.search(s) or y < 1550:
        return round(y * 0.9702 + 621.5)
    return y


@frappe.whitelist(allow_guest=True)
def author_profile(name):
    """Public author profile: deduplicated unique works with rich card metadata (no publisher names)."""
    from book_marketplace.catalog.api.book_facts import GROUP_ORDER
    from book_marketplace.catalog.api.catalog import _family_key
    from book_marketplace.catalog.doctype.book.book import normalize_title

    raw = " ".join((name or "").split())
    if not raw:
        return None
    canonical = raw if frappe.db.exists("AuthorProfile", raw) else resolve_author_canonical(raw)
    if not canonical or not frappe.db.exists("AuthorProfile", canonical):
        return None

    a = frappe.get_doc("AuthorProfile", canonical)

    book_cols = (
        "b.name, b.title, b.title_ur, b.title_en, b.subtitle, b.sharh_of, b.cover_image, "
        "b.book_type, b.language, b.binding, b.page_count, b.volume_count, "
        "b.publication_year, b.composition_year, b.is_dars_e_nizami, b.item_world, "
        "b.publisher, b.set_mrp, b.availability, b.is_discontinued"
    )

    # 1. Collect all visible books where canonical is main author OR in Book Contributor
    rows = frappe.db.sql(
        f"""SELECT {book_cols}
            FROM tabBook b
            WHERE b.global_visibility = 1 AND (b.author_profile = %(canon)s OR b.author = %(canon)s)""",
        {"canon": canonical},
        as_dict=True,
    )
    by_name = {r.name: r for r in rows}

    explicit_roles = {}  # book_name -> [roles]
    if frappe.db.table_exists("Book Contributor"):
        c_rows = frappe.db.sql(
            f"""SELECT {book_cols}, bc.role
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
    cats_by_book = collections.defaultdict(set)
    attrs_by_book = collections.defaultdict(lambda: collections.defaultdict(set))
    listed_set = set()
    prices_by_book = collections.defaultdict(list)
    work_comp_by_book = {}

    if all_book_names:
        names_tuple = tuple(all_book_names)

        # Batch 1: Classifications (Department, Title Type, Subject)
        for bc_row in frappe.db.sql(
            "SELECT parent, category FROM tabBookClassification WHERE parent IN %(names)s",
            {"names": names_tuple},
            as_dict=True,
        ):
            if bc_row.category:
                cats_by_book[bc_row.parent].add(bc_row.category)

        # Batch 2: Book Variant Attributes (strictly exclude publisher/edition/pages so no publisher leaks)
        for va_row in frappe.db.sql(
            """SELECT parent, attribute, attribute_value
               FROM `tabBook Variant Attribute`
               WHERE parenttype = 'Book' AND parent IN %(names)s
                 AND attribute NOT IN ('ناشر', 'ایڈیشن', 'صفحات')""",
            {"names": names_tuple},
            as_dict=True,
        ):
            if va_row.attribute and va_row.attribute_value:
                attrs_by_book[va_row.parent][va_row.attribute].add(va_row.attribute_value)

        # Batch 3: Active catalog listings & prices (selling_price > 0, else Book.set_mrp)
        for ci_row in frappe.db.sql(
            "SELECT book, selling_price FROM `tabBusiness Catalog Item` WHERE is_active = 1 AND book IN %(names)s",
            {"names": names_tuple},
            as_dict=True,
        ):
            listed_set.add(ci_row.book)
            sp = float(ci_row.selling_price or 0)
            if sp > 0:
                prices_by_book[ci_row.book].append(sp)
            else:
                b_obj = by_name.get(ci_row.book)
                mrp = float((b_obj.set_mrp if b_obj else 0) or 0)
                if mrp > 0:
                    prices_by_book[ci_row.book].append(mrp)

        # Batch 4: Linked Work composition_year fallback
        if frappe.db.table_exists("Edition") and frappe.db.table_exists("Work"):
            for wk_row in frappe.db.sql(
                """SELECT e.name AS book, w.composition_year
                   FROM tabEdition e
                   INNER JOIN tabWork w ON w.name = e.work
                   WHERE e.name IN %(names)s AND COALESCE(w.composition_year, '') != ''""",
                {"names": names_tuple},
                as_dict=True,
            ):
                if wk_row.composition_year and wk_row.book not in work_comp_by_book:
                    work_comp_by_book[wk_row.book] = str(wk_row.composition_year).strip()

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
            "title_ur": b.title_ur,
            "title_en": b.title_en,
            "subtitle": b.subtitle,
            "cover_image": b.cover_image,
            "book_type": b.book_type,
            "language": b.language,
            "binding": b.binding,
            "page_count": int(b.page_count or 0) or None,
            "volume_count": int(b.volume_count or 0) or None,
            "publication_year": int(b.publication_year or 0) or None,
            "composition_year": (str(b.composition_year or "").strip() or work_comp_by_book.get(b.name) or None),
            "is_dars_e_nizami": int(b.is_dars_e_nizami or 0),
            "publisher": b.publisher,  # used ONLY for counting distinct publishers; NEVER returned!
            "set_mrp": float(b.set_mrp or 0) or None,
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
    attr_book_counts = collections.defaultdict(collections.Counter)  # attr -> val -> count across unique books
    all_languages = set()
    total_editions = 0

    for g in groups.values():
        items = g["items"]
        best = max(
            items,
            key=lambda x: (x["listed"], bool(x["cover_image"]), -len(x["title"] or ""), x["name"]),
        )
        primary_role = g["roles"][0] if g["roles"] else "مصنف"
        for rl in g["roles"]:
            role_counts[rl] += 1

        editions_count = len(items)
        total_editions += editions_count
        publishers_count = len({x["publisher"] for x in items if x["publisher"]})

        cover_image = best["cover_image"] or next((x["cover_image"] for x in items if x["cover_image"]), None)
        title_ur = best["title_ur"] or next((x["title_ur"] for x in items if x["title_ur"]), None)
        title_en = best["title_en"] or next((x["title_en"] for x in items if x["title_en"]), None)
        subtitle = best["subtitle"] or next((x["subtitle"] for x in items if x["subtitle"]), None)

        cat_set = set()
        attr_map = collections.defaultdict(set)
        langs = set()
        bindings = set()
        pub_years = []
        comp_years = []
        vol_counts = []
        page_counts = []
        cat_prices = []
        mrp_prices = []
        any_listed = False
        any_dars = 0
        any_multi = False

        for x in items:
            cat_set.update(cats_by_book.get(x["name"], ()))
            for attr, vals in attrs_by_book.get(x["name"], {}).items():
                attr_map[attr].update(vals)
            if x["language"]:
                langs.add(x["language"])
                all_languages.add(x["language"])
            if x["binding"]:
                bindings.add(x["binding"])
            if x["publication_year"] and x["publication_year"] > 0:
                pub_years.append(x["publication_year"])
            if x["composition_year"]:
                comp_years.append(x["composition_year"])
            if x["volume_count"] and x["volume_count"] > 0:
                vol_counts.append(x["volume_count"])
            if x["page_count"] and x["page_count"] > 0:
                page_counts.append(x["page_count"])
            if x["listed"]:
                any_listed = True
            if x["is_dars_e_nizami"]:
                any_dars = 1
            if x["book_type"] == "Multi Volume" or (x["volume_count"] or 0) > 1:
                any_multi = True
            cat_prices.extend(prices_by_book.get(x["name"], ()))
            if x["set_mrp"] and x["set_mrp"] > 0:
                mrp_prices.append(x["set_mrp"])

        for attr, vals in attr_map.items():
            for v in vals:
                attr_book_counts[attr][v] += 1

        price_pool = cat_prices or mrp_prices
        min_price = min(price_pool) if price_pool else None
        max_price = max(price_pool) if price_pool else None

        comp_year = best["composition_year"] or (comp_years[0] if comp_years else None)
        comp_year_num = _parse_year_sort(comp_year)
        pub_year_max = max(pub_years) if pub_years else None
        pub_year_min = min(pub_years) if pub_years else None
        vol_count = best["volume_count"] or (max(vol_counts) if vol_counts else None)
        page_count = best["page_count"] or (max(page_counts) if page_counts else None)
        sorted_langs = sorted(langs)
        sorted_bindings = sorted(bindings)

        deduped_books.append({
            "name": best["name"],
            "title": best["title"],
            "title_ur": title_ur,
            "title_en": title_en,
            "subtitle": subtitle,
            "cover_image": cover_image,
            "book_type": "Multi Volume" if any_multi else "Single Volume",
            "language": best["language"] or (sorted_langs[0] if sorted_langs else None),
            "languages": sorted_langs,
            "binding": best["binding"] or (sorted_bindings[0] if sorted_bindings else None),
            "bindings": sorted_bindings,
            "page_count": page_count,
            "volume_count": vol_count,
            "composition_year": comp_year,
            "composition_year_num": comp_year_num,
            "publication_year": pub_year_max,
            "publication_year_min": pub_year_min,
            "publication_year_max": pub_year_max,
            "role": primary_role,
            "roles": g["roles"],
            "editions_count": editions_count,
            "publishers_count": publishers_count,
            "min_price": round(min_price) if min_price is not None else None,
            "max_price": round(max_price) if max_price is not None else None,
            "listed": any_listed,
            "is_dars_e_nizami": any_dars,
            "categories": sorted(cat_set),
            "attributes": {k: sorted(v) for k, v in attr_map.items()},
        })

    deduped_books.sort(key=lambda x: (-x["publishers_count"], -x["editions_count"], x["title"] or "", x["name"]))
    aliases = [r.alias_name for r in (a.get("aliases") or []) if r.alias_name]
    roles_summary = [{"role": r, "count": c} for r, c in role_counts.most_common()]

    # Build attribute_facets ordered by Book Attribute group order, excluding ناشر
    attr_facets = []
    if attr_book_counts:
        attr_names = tuple(k for k in attr_book_counts.keys() if k != "ناشر")
        attr_meta = {}
        if attr_names:
            for row in frappe.db.sql(
                "SELECT name, ifnull(attribute_group, '') AS grp, ifnull(sort_order, 0) AS so FROM `tabBook Attribute` WHERE name IN %(names)s",
                {"names": attr_names},
                as_dict=True,
            ):
                attr_meta[row.name] = (GROUP_ORDER.index(row.grp) if row.grp in GROUP_ORDER else 99, row.so, row.name)
        for attr in sorted(attr_names, key=lambda k: attr_meta.get(k, (99, 0, k))):
            vals = [{"value": v, "count": c} for v, c in attr_book_counts[attr].most_common(25)]
            if vals:
                attr_facets.append({"attribute": attr, "values": vals})

    return {
        "author_name": a.author_name,
        "author_name_urdu": a.author_name_urdu,
        "birth_year": a.get("birth_year"),
        "death_year": a.get("death_year"),
        "introduction": a.introduction,
        "biography": a.get("biography"),
        "photo": a.photo,
        "aliases": aliases,
        "claim_status": a.claim_status or "Unclaimed",
        "verified_by": a.verified_by,
        "verified_on": a.verified_on,
        "books": deduped_books,
        "book_count": len(deduped_books),
        "total_editions": total_editions,
        "languages": sorted(all_languages),
        "roles": roles_summary,
        "attribute_facets": attr_facets,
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
