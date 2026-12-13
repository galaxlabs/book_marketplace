"""Everything known about a book, gathered from its fields, its original work, its expression (translation, sharh ...)
and its edition attributes, in one ordered list for the book page. Each fact can carry a «facet»: clicking it lists every
book that shares the fact (search_offers(facet=...)), so the store reads like an encyclopedia.

Facets: «attr:<attribute>=<value>», «work:<Work>», «expression:<Book Expression>», «contributor:<name>».
"""
import frappe

# attributes that are not shown as facts: the publisher is on the page already; the free edition text and page counts
# are being moved out of the lists (owner's decisions 2026-12-11)
HIDDEN_ATTRS = {"ناشر", "ایڈیشن", "صفحات", "زبان", "ترجمہ", "کتاب کی قسم"}
LANG_UR = {"Urdu": "اردو", "Arabic": "عربی", "English": "انگریزی", "Persian": "فارسی", "Pashto": "پشتو", "Sindhi": "سندھی",
           "Punjabi": "پنجابی", "Balochi": "بلوچی", "Roman Urdu": "رومن اردو", "French": "فرانسیسی", "Turkish": "ترکی",
           "Other": "دیگر"}
GROUP_ORDER = ["کتابت", "پرنٹنگ", "جلد", "کاغذ", "سائز", "قرآن کریم", "حصہ و جلد نمبر", "زبان و اعراب", "خصوصیات", "دیگر", ""]


def _visible(names):
    if not names:
        return []
    return frappe.get_all("Book", filters={"name": ["in", list(names)], "global_visibility": 1}, pluck="name", limit_page_length=0)


def _books_one(facet):
    """The books that share one fact. Unknown or empty facet → None (no filter)."""
    facet = (facet or "").strip()
    if ":" not in facet:
        return None
    kind, rest = facet.split(":", 1)
    q = frappe.db.sql_list
    if kind == "attr" and "=" in rest:
        attr, value = rest.split("=", 1)
        return q("select distinct parent from `tabBook Variant Attribute` where parenttype='Book' and attribute=%s and attribute_value=%s",
                 (attr, value))
    if kind == "work":
        return q("select name from tabEdition where work=%s", rest)
    if kind == "expression":
        return q("select name from tabEdition where expression=%s", rest)
    if kind == "contributor":
        return q("""select e.name from tabEdition e join `tabBook Expression` x on x.name = e.expression
                    where x.contributor_name=%s""", rest)
    return None


def split_facets(facet):
    return [f.strip() for f in (facet or "").split("||") if f.strip()]


def books_for_facet(facet):
    """The books that share every fact in «facet» (several facts joined by «||»). None when no fact filters."""
    out = None
    for f in split_facets(facet):
        got = _books_one(f)
        if got is None:
            continue
        out = set(got) if out is None else out & set(got)
    return None if out is None else list(out)


def variants_for_facet(facet):
    """book → the variant names that carry every edition attribute in «facet». None when no attribute is chosen."""
    out = None
    for f in split_facets(facet):
        got = _variants_one(f)
        if got is None:
            continue
        if out is None:
            out = got
        else:
            out = {b: out[b] & got[b] for b in out.keys() & got.keys() if out[b] & got[b]}
    return out


def _count(facet, world=None):
    names = _visible(books_for_facet(facet) or [])
    if world and names:
        names = frappe.get_all("Book", filters={"name": ["in", names], "item_world": world}, pluck="name", limit_page_length=0)
    return len(names)


def _fact(label, value, facet=None, link=None, world=None):
    out = {"label": label, "value": value}
    if facet:
        out["facet"] = facet
        out["books"] = _count(facet, world)
    if link:
        out["link"] = link
    return out


@frappe.whitelist(allow_guest=True)
def book_facts(book, lang=None):
    """{groups: [{title, facts: [{label, value, facet?, books?, link?}]}]} for one book."""
    if not book or not frappe.db.exists("Book", book):
        return {"groups": []}
    b = frappe.db.get_value("Book", book, ["name", "language", "page_count", "composition_year", "publication_year", "isbn", "volume_count",
                                           "size", "dimensions", "binding", "paper", "colours", "print_type", "weight", "edition",
                                           "global_visibility", "article_number"], as_dict=True)
    world = frappe.db.get_value("Book", book, "item_world") if frappe.db.has_column("Book", "item_world") else None
    groups = []

    work_comp_year = None
    ed = frappe.db.get_value("Edition", book, ["work", "expression"], as_dict=True)
    if ed and ed.work:
        w = frappe.db.get_value("Work", ed.work, ["title", "author", "commentary_of", "relation_type", "composition_year"], as_dict=True) or frappe._dict()
        work_comp_year = getattr(w, "composition_year", None)
        facts = [_fact("اصل کتاب", w.title, facet=f"work:{ed.work}", world=world)]
        if w.commentary_of:
            target = frappe.db.get_value("Work", w.commentary_of, "title")
            facts.append(_fact(f"{w.relation_type or 'شرح'} بر", target, facet=f"work:{w.commentary_of}"))
        groups.append({"title": "اصل کتاب", "facts": facts})
        if ed.expression:
            x = frappe.db.get_value("Book Expression", ed.expression, ["expression_type", "contributor_name", "contributor_role", "language"],
                                    as_dict=True) or frappe._dict()
            facts = [_fact("قسم", x.expression_type + (f": {x.contributor_name}" if x.contributor_name else ""), facet=f"expression:{ed.expression}")]
            if x.contributor_name:
                facts.append(_fact(x.contributor_role or "مترجم / شارح", x.contributor_name, facet=f"contributor:{x.contributor_name}"))
            groups.append({"title": "قسم", "facts": facts})

    rows = frappe.db.sql("""select a.attribute, a.attribute_value, ifnull(t.attribute_group, '') grp, ifnull(t.sort_order, 0) so
        from `tabBook Variant Attribute` a left join `tabBook Attribute` t on t.name = a.attribute
        where a.parent=%s and a.parenttype='Book'""", book, as_dict=True)
    seen, edition = set(), []
    for r in sorted(rows, key=lambda r: (GROUP_ORDER.index(r.grp) if r.grp in GROUP_ORDER else 99, r.so, r.attribute)):
        if r.attribute in HIDDEN_ATTRS or (r.attribute, r.attribute_value) in seen:
            continue
        seen.add((r.attribute, r.attribute_value))
        edition.append(_fact(r.attribute, r.attribute_value, facet=f"attr:{r.attribute}={r.attribute_value}", world=world))
    if edition:
        groups.append({"title": "ایڈیشن کی خصوصیات", "facts": edition})

    BIND_UR = {"Paperback": "پیپر بیک", "Hardcover": "مجلد (ہارڈ بائنڈنگ)", "Spiral": "اسپائرل", "Flexi Bind": "فلیکسی بائنڈ", "Board Book": "بورڈ بک", "مجلد": "مجلد"}
    PAPER_UR = {"Art Paper": "آرٹ پیپر", "Art Card": "آرٹ کارڈ", "White Offset Paper": "سفید آفسٹ", "Imported Paper": "امپورٹڈ پیپر", "Cream Paper": "کریم پیپر", "Yellow Paper": "زرد کاغذ", "Bible Paper": "بائبل پیپر", "Newsprint": "نیوزپرنٹ", "Bleach Card": "بلیچ کارڈ"}
    COLOUR_UR = {"1 colour (black)": "ایک رنگ", "2 colours": "دو رنگہ", "Full colour (4 colours)": "چار رنگہ (رنگین)"}
    ed_attrs = {f["label"] for f in edition}
    facts = []
    if b.language:
        facts.append(_fact("زبان", LANG_UR.get(b.language, b.language), link={"language": b.language}))
    if b.volume_count:
        facts.append(_fact("جلدیں", b.volume_count))
    if b.page_count:
        facts.append(_fact("صفحات", b.page_count))
    if b.size and "سائز" not in ed_attrs:
        facts.append(_fact("سائز", b.size))
    elif b.dimensions and "سائز" not in ed_attrs:
        facts.append(_fact("سائز", b.dimensions))
    if b.binding and "جلد کا معیار" not in ed_attrs:
        facts.append(_fact("جلد کا معیار", BIND_UR.get(b.binding, b.binding), link={"binding": b.binding}))
    if b.paper and "کاغذ کا معیار" not in ed_attrs:
        facts.append(_fact("کاغذ کا معیار", PAPER_UR.get(b.paper, b.paper)))
    if b.colours and "طباعت کے رنگ" not in ed_attrs:
        facts.append(_fact("طباعت کے رنگ", COLOUR_UR.get(b.colours, b.colours)))
    if b.weight:
        w = int(b.weight) if float(b.weight) == int(b.weight) else b.weight
        facts.append(_fact("وزن", f"{w} گرام"))
    comp_year = (getattr(b, "composition_year", None) or work_comp_year or "").strip() if (getattr(b, "composition_year", None) or work_comp_year) else ""
    if comp_year:
        facts.append(_fact("سنِ تالیف", comp_year))
    if b.publication_year:
        facts.append(_fact("سنِ اشاعت", b.publication_year))
    if b.isbn:
        facts.append(_fact("ISBN", b.isbn))
    if b.article_number:
        facts.insert(0, _fact("آرٹیکل نمبر", b.article_number))
    if facts:
        groups.append({"title": "کتاب", "facts": facts})
    return {"groups": groups, "world": world or "کتاب"}


@frappe.whitelist(allow_guest=True)
def facet_label(facet):
    """A readable name for the active facts (the search page shows it above the results)."""
    parts = split_facets(facet)
    if len(parts) > 1:
        return " · ".join(facet_label(p) for p in parts)
    facet = parts[0] if parts else ""
    kind, _, rest = facet.partition(":")
    if kind == "attr":
        attr, _, value = rest.partition("=")
        return f"{attr}: {value}"
    if kind == "work":
        return f"اصل کتاب: {frappe.db.get_value('Work', rest, 'title') or rest}"
    if kind == "expression":
        x = frappe.db.get_value("Book Expression", rest, ["expression_title"], as_dict=True)
        return f"قسم: {x.expression_title if x else rest}"
    if kind == "contributor":
        return f"مترجم / شارح: {rest}"
    return facet


def _variants_one(facet):
    """For an edition attribute: book → the variant names that carry it, so a shared master (e.g. the Quran with many
    editions) shows only the matching editions' offers. Books with no variant carrying it are not listed. None for other facets."""
    facet = (facet or "").strip()
    if not facet.startswith("attr:") or "=" not in facet:
        return None
    attr, value = facet[5:].split("=", 1)
    out = {}
    for parent, name in frappe.db.sql("""select a.parent, v.variant_name from `tabBook Variant Attribute` a
            left join tabBookVariant v on v.parent = a.parent and v.variant_key = a.variant_key
            where a.parenttype='Book' and a.attribute=%s and a.attribute_value=%s""", (attr, value)):
        out.setdefault(parent, set()).add(name or "")
    return out


# the filters of each world, in this order; their values and counts follow what is already chosen
WORLD_FILTERS = {
    "قرآن کریم": ["قرآن کی صورت", "حصہ", "سورت", "لائن", "رسم الخط", "فونٹ / قلم", "اعراب", "ترجمہ", "ترجمہ کی زبان",
                  "طباعت کے رنگ", "خوشبو", "سائز", "جلد کا معیار", "سرورق کی سجاوٹ", "کاغذ کا معیار", "خصوصیت", "ناشر"],
}


@frappe.whitelist(allow_guest=True)
def world_filters(world, facet=None):
    """The filters of one world (e.g. قرآن کریم) with how many items each value has, counted only among the items
    (and editions) that match what is already chosen: choose «پارہ» and the other filters show only what paras have.
    {total, filters: [{attribute, values: [{value, books, selected, facet}]}]}"""
    attrs = WORLD_FILTERS.get(world)
    if not attrs:
        return {"total": 0, "filters": []}
    chosen = split_facets(facet)
    books = set(frappe.get_all("Book", filters={"item_world": world, "global_visibility": 1}, pluck="name", limit_page_length=0))
    restrict = books_for_facet(facet)
    if restrict is not None:
        books &= set(restrict)
    if not books:
        return {"total": 0, "filters": []}
    picked = {}
    for f in chosen:
        if f.startswith("attr:") and "=" in f:
            a, v = f[5:].split("=", 1)
            picked.setdefault(a, set()).add(v)
    rows = frappe.db.sql("""select parent, variant_key, attribute, attribute_value from `tabBook Variant Attribute`
        where parenttype='Book' and parent in %(b)s""", {"b": tuple(books)}, as_dict=True)
    variants = {}
    for r in rows:
        variants.setdefault((r.parent, r.variant_key), {}).setdefault(r.attribute, set()).add(r.attribute_value)
    keep = {k: v for k, v in variants.items() if all(v.get(a, set()) & vals for a, vals in picked.items())}
    total = len({k[0] for k in keep})
    out = []
    for a in attrs:
        counts = {}
        for (bk, key), av in keep.items():
            for val in av.get(a, ()):
                counts.setdefault(val, set()).add(bk)
        if not counts:
            continue
        vals = []
        for val, bks in sorted(counts.items(), key=lambda x: (-len(x[1]), x[0])):
            f = f"attr:{a}={val}"
            sel = val in picked.get(a, set())
            rest = [c for c in chosen if c != f]
            vals.append({"value": val, "books": len(bks), "selected": sel,
                         "facet": "||".join(rest if sel else chosen + [f])})
        out.append({"attribute": a, "values": vals})
    return {"total": total, "filters": out}
