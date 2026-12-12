"""Shared author normalization, role-conflict detection, alias resolution, and merging utilities."""
import re
import unicodedata
import frappe
from frappe import _

_DIAC_RE = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640\u200c\u200f\u200e]")

_BLESSINGS = [
    r"رحمۃ\s*اللہ\s*تعالیٰ?\s*علیہ",
    r"رحمتہ\s*اللہ\s*علیہ",
    r"رحمۃ\s*اللہ\s*علیہ",
    r"رحمہ\s*اللہ\s*تعالیٰ?",
    r"رحمہ\s*اللہ",
    r"رحمۃ\s*اللہ",
    r"دامت\s*برکاتہم\s*العالیہ",
    r"دامت\s*برکاتہم",
    r"مدظلہ\s*العالی",
    r"مد\s*ظلہ\s*العالی",
    r"مدظلہ",
    r"حفظہ\s*اللہ\s*تعالیٰ?",
    r"حفظہ\s*اللہ",
    r"نور\s*اللہ\s*مرقدہ",
    r"قدس\s*سرہ\s*العزیز",
    r"قدس\s*سرہ",
    r"رضی\s*اللہ\s*تعالیٰ?\s*عنہ",
    r"رضی\s*اللہ\s*عنہ",
    r"علیہ\s*الرحمۃ",
    r"عفی\s*عنہ",
]

_MULTI_HONORIFICS = [
    r"حکیم\s*الامت",
    r"فقیہ\s*العصر",
    r"فقیہ\s*الامت",
    r"شیخ\s*الاسلام",
    r"شیخ\s*الحدیث",
    r"شیخ\s*التفسیر",
    r"شیخ\s*العرب\s*و\s*العجم",
    r"مجدد\s*الامت",
    r"مجدد\s*ملت",
    r"مجدد\s*الف\s*ثانی",
    r"مفتی\s*اعظم\s*پاکستان",
    r"مفتی\s*اعظم\s*ہند",
    r"مفتی\s*اعظم",
    r"امیر\s*شریعت",
    r"بانی\s*دارالعلوم",
    r"متکلم\s*اسلام",
    r"مناظر\s*اسلام",
    r"مناظرہ\s*اسلام",
    r"خطیب\s*اسلام",
    r"خطیب\s*پاکستان",
    r"وکیل\s*صحابہ",
    r"وکیل\s*اہل\s*سنت\s*و\s*الجماعت",
    r"قائد\s*اہل\s*السنۃ\s*و\s*الجماعۃ",
    r"قائد\s*اہل\s*سنت",
    r"خلیفہ\s*اجل",
    r"امام\s*اہل\s*سنت",
    r"استاذ\s*العلماء",
    r"رئیس\s*التحریر",
    r"سحبان\s*الہند",
    r"مہاجر\s*مدنی",
    r"مفکر\s*اسلام",
]

_SINGLE_HONORIFICS = [
    r"حضرت",
    r"مولانا",
    r"مولوی",
    r"مفتی",
    r"علامہ",
    r"امام",
    r"پروفیسر",
    r"ڈاکٹر",
    r"حافظ",
    r"قاری",
    r"الحاج",
    r"حاجی",
    r"الشیخ",
    r"شیخ",
    r"پیر",
    r"مجدد",
    r"صاحبزادہ",
    r"صاحبہ",
    r"صاحب",
    r"جناب",
    r"محترمہ",
    r"محترم",
    r"مکرم",
    r"استاذی",
    r"استاذ",
    r"رح",
]

_HON_RE = re.compile(
    r"(?:^|\s)(?:" + "|".join(_BLESSINGS + _MULTI_HONORIFICS + _SINGLE_HONORIFICS) + r")(?=\s|$)"
)

PLACEHOLDERS = {"", "-", "--", "---", "—", "_", "."}


def _exact_profile_exists(name: str) -> bool:
    return bool(frappe.db.sql("SELECT name FROM tabAuthorProfile WHERE BINARY name = %s LIMIT 1", (name,)))


def _collation_profile_name(name: str):
    row = frappe.db.sql("SELECT name FROM tabAuthorProfile WHERE name = %s LIMIT 1", (name,))
    return row[0][0] if row else None


def normalize_author_key(name: str) -> str:
    """Return spelling/honorific-insensitive Urdu/Arabic key for author matching."""
    s = unicodedata.normalize("NFKC", name or "")
    s = _DIAC_RE.sub("", s)
    s = s.replace("ؒ", "").replace("ؓ", "").replace("ﷺ", "").replace("ؑ", "")
    s = s.replace("آ", "ا").replace("أ", "ا").replace("إ", "ا").replace("ٱ", "ا")
    s = s.replace("ك", "ک").replace("ي", "ی").replace("ى", "ی").replace("ئ", "ی")
    s = s.replace("ة", "ہ").replace("ۃ", "ہ").replace("ھ", "ہ").replace("ه", "ہ").replace("ۂ", "ہ")
    s = s.replace("ؤ", "و")
    s = s.replace("ں", "ن")
    s = re.sub(r"[()\[\]{}.,،؛:\"'/\\\-_•·!؟?]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    prev = None
    while prev != s:
        prev = s
        s = _HON_RE.sub(" ", s)
    s = re.sub(r"\bعبد\s+ال", "عبدال", s)
    s = re.sub(r"\bابو\s+ال", "ابوال", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def extract_role(name: str):
    """Identify exclusive scholarly title (qari/mufti/doctor/imam) so Qari & Mufti never auto-merge."""
    raw = unicodedata.normalize("NFKC", name or "")
    raw = _DIAC_RE.sub("", raw)
    has_qari = bool(re.search(r"(?:^|\s)قاری(?=\s|$)", raw))
    has_mufti = bool(re.search(r"(?:^|\s)مفتی(?=\s|$)", raw))
    has_doc = bool(re.search(r"(?:^|\s)(?:ڈاکٹر|پروفیسر|Dr\.?|Prof\.?)(?=\s|$)", raw, re.I))
    has_imam = bool(re.search(r"(?:^|\s)امام(?=\s|$)", raw))
    roles = []
    if has_qari:
        roles.append("qari")
    if has_mufti:
        roles.append("mufti")
    if has_doc:
        roles.append("doctor")
    if has_imam and not (has_qari or has_mufti or has_doc):
        roles.append("imam")
    if len(roles) == 1:
        return roles[0]
    if "mufti" in roles and "qari" not in roles:
        return "mufti"
    if "qari" in roles and "mufti" not in roles:
        return "qari"
    return None


def roles_conflict(name_a: str, name_b: str) -> bool:
    r1, r2 = extract_role(name_a), extract_role(name_b)
    return bool(r1 and r2 and r1 != r2)


def resolve_author_canonical(raw_name: str):
    """Resolve an author name or alias to its real canonical AuthorProfile name, respecting role conflicts."""
    cleaned = " ".join((raw_name or "").split())
    if not cleaned or cleaned in PLACEHOLDERS:
        return None

    col_match = _collation_profile_name(cleaned)
    if col_match:
        return col_match

    if frappe.db.table_exists("Author Alias"):
        parent = frappe.db.sql(
            "SELECT parent FROM `tabAuthor Alias` WHERE alias_name = %s LIMIT 1",
            (cleaned,),
        )
        if parent and _exact_profile_exists(parent[0][0]):
            return parent[0][0]

    key = normalize_author_key(cleaned)
    if key and len(key.split()) >= 2:
        cands = set(frappe.db.sql_list("SELECT name FROM tabAuthorProfile WHERE norm_key = %s", (key,)))
        if frappe.db.table_exists("Author Alias"):
            cands |= set(frappe.db.sql_list("SELECT DISTINCT parent FROM `tabAuthor Alias` WHERE norm_key = %s", (key,)))
        valid = [c for c in cands if not roles_conflict(cleaned, c) and _exact_profile_exists(c)]
        if len(valid) == 1:
            return valid[0]

    return None


def resolve_or_create_author(raw_name: str):
    """Return (canonical_author_text, author_profile_name) creating AuthorProfile if genuinely new."""
    cleaned = " ".join((raw_name or "").split())
    if not cleaned or cleaned in PLACEHOLDERS:
        return "", None

    canon = resolve_author_canonical(cleaned)
    if canon:
        return canon, canon

    if not _collation_profile_name(cleaned):
        try:
            doc = frappe.get_doc({
                "doctype": "AuthorProfile",
                "author_name": cleaned,
                "norm_key": normalize_author_key(cleaned),
            })
            doc.flags.ignore_permissions = True
            doc.insert(ignore_permissions=True)
        except frappe.DuplicateEntryError:
            pass
    real_name = _collation_profile_name(cleaned) or cleaned
    return real_name, real_name


def author_aliases_for(canonical_name: str) -> list:
    """Return [canonical_name, ...all alias names] for querying legacy or unmigrated Book rows."""
    names = [canonical_name]
    if frappe.db.table_exists("Author Alias"):
        rows = frappe.db.sql_list(
            "SELECT alias_name FROM `tabAuthor Alias` WHERE parent = %s",
            (canonical_name,),
        )
        for r in rows:
            if r and r not in names:
                names.append(r)
    return names


def author_book_names(raw_author: str) -> list:
    """Return visible Book doc names belonging to raw_author (as main author, alias, or contributor)."""
    canon = resolve_author_canonical(raw_author) or " ".join((raw_author or "").split())
    if not canon or canon in PLACEHOLDERS:
        return []
    names = tuple(author_aliases_for(canon))
    books = set(frappe.db.sql_list(
        "SELECT name FROM tabBook WHERE global_visibility = 1 AND (author_profile = %s OR author IN %s)",
        (canon, names),
    ))
    if frappe.db.table_exists("Book Contributor"):
        books |= set(frappe.db.sql_list(
            """SELECT bc.parent FROM `tabBook Contributor` bc
               INNER JOIN tabBook b ON b.name = bc.parent
               WHERE b.global_visibility = 1 AND bc.author_profile = %s""",
            (canon,),
        ))
    return list(books)


def _rename_collation_pk(old_name: str, new_name: str):
    """Safely rename AuthorProfile PK when old_name & new_name only differ by MariaDB-ignored marks (e.g. ؒ)."""
    frappe.db.sql("UPDATE tabAuthorProfile SET name = %s, author_name = %s WHERE BINARY name = %s", (new_name, new_name, old_name))
    if frappe.db.table_exists("Author Alias"):
        frappe.db.sql("UPDATE `tabAuthor Alias` SET parent = %s WHERE BINARY parent = %s", (new_name, old_name))
    frappe.db.sql("UPDATE tabBook SET author_profile = %s WHERE BINARY author_profile = %s", (new_name, old_name))
    frappe.db.sql("UPDATE tabBook SET author = %s WHERE BINARY author = %s", (new_name, old_name))
    if frappe.db.table_exists("Shop Feedback"):
        frappe.db.sql("UPDATE `tabShop Feedback` SET author_profile = %s WHERE BINARY author_profile = %s", (new_name, old_name))
    if frappe.db.table_exists("Customer Follow"):
        frappe.db.sql("UPDATE `tabCustomer Follow` SET target = %s, target_label = %s WHERE follow_type = 'Author' AND BINARY target = %s", (new_name, new_name, old_name))


def merge_authors(canonical_name: str, source_names: list, note: str = "") -> dict:
    """Merge duplicate author names & profiles into canonical_name, preserving old names as Author Aliases."""
    canonical = " ".join((canonical_name or "").split())
    if not canonical or canonical in PLACEHOLDERS:
        frappe.throw(_("Canonical author name is required."))

    sources = []
    seen_s = {canonical}
    for s in (source_names or []):
        sc = " ".join((s or "").split())
        if sc and sc not in seen_s and sc not in PLACEHOLDERS:
            seen_s.add(sc)
            sources.append(sc)
    if not sources:
        return {"canonical": canonical, "books_updated": 0, "works_updated": 0, "aliases_added": 0, "profiles_removed": 0}

    # Ensure exact BINARY canonical row exists (handling MariaDB utf8mb4_unicode_ci collation collisions like ؒ)
    col_existing = _collation_profile_name(canonical)
    if col_existing and col_existing != canonical:
        _rename_collation_pk(col_existing, canonical)
    elif not col_existing:
        c_doc_new = frappe.get_doc({
            "doctype": "AuthorProfile",
            "author_name": canonical,
            "norm_key": normalize_author_key(canonical),
        })
        c_doc_new.flags.ignore_permissions = True
        c_doc_new.insert(ignore_permissions=True)

    c_doc = frappe.get_doc("AuthorProfile", canonical)
    existing_aliases = {r.alias_name for r in (c_doc.get("aliases") or [])}
    aliases_added = 0
    books_updated = 0
    works_updated = 0
    profiles_removed = 0

    try:
        from book_marketplace.catalog.matching import compact as _compact
        new_author_compact = _compact(canonical)
    except Exception:
        new_author_compact = None

    for src in sources:
        # Only load/delete AuthorProfile if an exact BINARY match exists (never delete canonical via collation!)
        if _exact_profile_exists(src):
            claim = frappe.db.sql("SELECT claim_status FROM tabAuthorProfile WHERE BINARY name = %s LIMIT 1", (src,))[0][0]
            if claim == "Verified":
                frappe.throw(_("Cannot merge verified AuthorProfile: {0}").format(src))

            old_doc = frappe.get_doc("AuthorProfile", src)
            for ar in (old_doc.get("aliases") or []):
                av = " ".join((ar.alias_name or "").split())
                if av and av != canonical and av not in existing_aliases:
                    c_doc.append("aliases", {
                        "alias_name": av,
                        "norm_key": normalize_author_key(av),
                        "note": ar.note or f"Merged from {src}",
                    })
                    existing_aliases.add(av)
                    aliases_added += 1

        cnt_b = frappe.db.sql(
            "SELECT COUNT(*) FROM tabBook WHERE BINARY author = %s OR BINARY author_profile = %s",
            (src, src),
        )[0][0]
        if cnt_b:
            frappe.db.sql(
                "UPDATE tabBook SET author = %s, author_profile = %s WHERE BINARY author = %s OR BINARY author_profile = %s",
                (canonical, canonical, src, src),
            )
            books_updated += cnt_b

        if frappe.db.table_exists("Work"):
            cnt_w = frappe.db.sql("SELECT COUNT(*) FROM tabWork WHERE BINARY author = %s", (src,))[0][0]
            if cnt_w:
                if new_author_compact is not None:
                    frappe.db.sql(
                        "UPDATE tabWork SET author = %s, author_compact = %s WHERE BINARY author = %s",
                        (canonical, new_author_compact, src),
                    )
                else:
                    frappe.db.sql("UPDATE tabWork SET author = %s WHERE BINARY author = %s", (canonical, src))
                works_updated += cnt_w

        if frappe.db.table_exists("Book Contributor"):
            frappe.db.sql(
                "UPDATE `tabBook Contributor` SET author_profile = %s WHERE BINARY author_profile = %s",
                (canonical, src),
            )

        if frappe.db.table_exists("Shop Feedback"):
            frappe.db.sql(
                "UPDATE `tabShop Feedback` SET author_profile = %s WHERE BINARY author_profile = %s",
                (canonical, src),
            )

        if frappe.db.table_exists("Customer Follow"):
            followers = frappe.db.sql(
                "SELECT name, buyer_profile FROM `tabCustomer Follow` WHERE follow_type = 'Author' AND BINARY target = %s",
                (src,),
                as_dict=True,
            )
            for f in followers:
                dup = frappe.db.sql(
                    "SELECT name FROM `tabCustomer Follow` WHERE buyer_profile = %s AND follow_type = 'Author' AND BINARY target = %s LIMIT 1",
                    (f.buyer_profile, canonical),
                )
                if dup:
                    frappe.db.sql("DELETE FROM `tabCustomer Follow` WHERE name = %s", (f.name,))
                else:
                    frappe.db.sql(
                        "UPDATE `tabCustomer Follow` SET target = %s, target_label = %s WHERE name = %s",
                        (canonical, canonical, f.name),
                    )

        if src not in existing_aliases:
            c_doc.append("aliases", {
                "alias_name": src,
                "norm_key": normalize_author_key(src),
                "note": note or "Merged duplicate author",
            })
            existing_aliases.add(src)
            aliases_added += 1

        if _exact_profile_exists(src) and src != canonical:
            frappe.db.sql("DELETE FROM `tabAuthor Alias` WHERE BINARY parent = %s", (src,))
            frappe.db.sql("DELETE FROM tabAuthorProfile WHERE BINARY name = %s", (src,))
            profiles_removed += 1

    frappe.db.sql(
        "UPDATE tabBook SET author_profile = %s WHERE BINARY author = %s AND ifnull(author_profile, '') = ''",
        (canonical, canonical),
    )

    c_doc.flags.ignore_permissions = True
    c_doc.save(ignore_permissions=True)
    return {
        "canonical": canonical,
        "books_updated": books_updated,
        "works_updated": works_updated,
        "aliases_added": aliases_added,
        "profiles_removed": profiles_removed,
    }
