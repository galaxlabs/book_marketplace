import hashlib
import json
import re
import frappe
from frappe import _


@frappe.whitelist(allow_guest=True)
def search(text=None, subject=None, publisher=None, author=None, language=None, board=None, book_type=None, limit=20, offset=0,
           item_type=None):
    filters = {"global_visibility": 1}
    if item_type:
        filters["item_type"] = item_type
    if text:
        filters["title"] = ["like", f"%{text}%"]
    if publisher:
        filters["publisher"] = publisher
    if author:
        filters["author"] = ["like", f"%{author}%"]
    if language:
        filters["language"] = language
    if board:
        filters["board"] = ["like", f"%{board}%"]
    if book_type:
        filters["book_type"] = book_type
    books = frappe.get_all(
        "Book",
        filters=filters,
        fields=[
            "name", "title", "title_en", "title_ur", "subtitle", "author", "author_en", "author_profile", "publisher",
            "book_type", "isbn", "language", "set_mrp", "primary_category",
            "genre", "religious_segment", "introduction", "creation", "item_type"
        ],
        limit=limit,
        start=offset,
        order_by="modified desc",
    )
    for book in books:
        publisher_name = frappe.db.get_value("BusinessProfile", book.publisher, "business_name")
        book.publisher_name = publisher_name
    return {"books": books, "total": len(books)}


@frappe.whitelist(allow_guest=True)
def get_book(book_id):
    if not book_id or not frappe.db.exists("Book", book_id):
        return None  # unknown id: the store shows Book not found, not a permission error
    book = frappe.get_doc("Book", book_id)
    subjects = book.get("subjects", [])
    volumes = book.get("volumes", [])
    variants = book.get("variants", [])
    is_multi = book.book_type == "Multi Volume"
    loose_volumes = [v for v in volumes if v.loose_sale] if is_multi else []
    stock_summary = get_stock_summary(book_id, volumes)
    _slim = lambda d: {k: v for k, v in d.items() if k not in ("creation", "modified_by", "owner", "docstatus", "parenttype", "parentfield", "doctype")}
    book_dict = _slim(book.as_dict())
    book_dict.pop("variants", None)
    return {
        "book": book_dict,
        "subjects": [_slim(s.as_dict()) for s in subjects],
        "volumes": [_slim(v.as_dict()) for v in volumes] if is_multi else [],
        "variants": [{"variant_key": v.variant_key, "variant_name": v.variant_name, "variant_name_urdu": v.variant_name_urdu} for v in variants[:30]],
        "loose_volumes": [_slim(v.as_dict()) for v in loose_volumes],
        "is_multi_volume": is_multi,
        "volume_count": len(volumes) if is_multi else 0,
        "stock_summary": stock_summary,
        "price": price_view(book.set_mrp, publisher_discount(book=book.as_dict())),
        "images": [{"image": i.image, "caption": i.caption or ""} for i in book.get("images", []) if i.image],
        "contributors": _book_contributors(book),
        **_related_books(book),
    }


def _book_contributors(book):
    rows = book.get("contributors") or []
    if not rows:
        return []
    roles = {r.name: r for r in frappe.get_all(
        "Contributor Role",
        filters={"name": ["in", [c.role for c in rows if c.role] or [""]]},
        fields=["name", "role_name_en", "person_title", "work_label"],
    )} if frappe.db.table_exists("Contributor Role") else {}
    out = []
    for c in sorted(rows, key=lambda x: (x.display_order or 99, x.idx or 99)):
        if not c.author_profile:
            continue
        rm = roles.get(c.role) or {}
        out.append({
            "author_profile": c.author_profile,
            "role": c.role or "مصنف",
            "role_en": rm.get("role_name_en") or "",
            "person_title": rm.get("person_title") or c.role or "",
            "work_label": rm.get("work_label") or c.role or "",
            "note": c.note or "",
        })
    return out


def _core_title(title):
    """The text's own name: no brackets, no «مع شرح ...», no edition words (عربی، محشی، مجلد)."""
    t = re.sub(r"[\u064B-\u065F\u0670]", "", title or "")
    t = re.sub(r"\(.*?\)", " ", t)
    t = re.split(r"\s+مع\s+", t)[0]
    for a, b in (("ۂ", "ہ"), ("ۃ", "ہ"), ("ة", "ہ"), ("ي", "ی"), ("ك", "ک"), ("أ", "ا"), ("إ", "ا"), ("آ", "ا")):
        t = t.replace(a, b)
    t = re.sub(r"\b(عربی|اردو|محشی|مجلد|درسی|کامل|مکمل)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_QURAN_WORD = re.compile(r"(قرآن|قران|حمائل|بیاض|پنج ?سورہ|سہ ?پارہ|سپارہ|پارہ|پارے)")
_QURAN_START = re.compile(r"^\s*(\d+\s*(سطری|لائن)\s*)?(قرآن|القرآن|قران|حمائل|بیاض|پنج ?سورہ|سہ ?پارہ|سپارہ|پارہ|پارے)")
_NOT_MUSHAF = re.compile(r"(تفسیر|تجوید|فضائل|قواعد|اصول|تاریخ|علوم|درس|معارف|انوار|احکام|لغات|اشاریہ|مضامین|کہانی|قصص|نقشہ)")
_LINES = re.compile(r"(\d{1,2})\s*(سطری|سطر|لائنی|لائن)")


def _family_key(title):
    """A key shared by the same item from different companies.
    A mushaf (Quran, حمائل، پارہ، پنج سورہ) is matched by its kind, line count and translation;
    any other book by its core title without codes, numbers or edition words."""
    full = (title or "").translate(_DIGITS)
    for a, b in (("ۂ", "ہ"), ("ۃ", "ہ"), ("ة", "ہ"), ("ي", "ی"), ("ك", "ک")):
        full = full.replace(a, b)
    lines = _LINES.search(full)
    if _QURAN_WORD.search(full) and not _NOT_MUSHAF.search(full) and (lines or _QURAN_START.search(full)):
        if lines:
            if re.search(r"سہ ?پارہ", full):
                kind = "سہ پارہ"
            elif re.search(r"پنج ?سورہ", full):
                kind = "پنج سورہ"
            elif re.search(r"سپارہ|پارہ|پارے", full):
                kind = "پارے"
            else:
                kind = "مکمل"
            tr = "T" if re.search(r"ترجمہ|مترجم", full) else ""
            return f"QURAN|{kind}|{lines.group(1)}|{tr}"
    core = _core_title(full)
    core = re.sub(r"[A-Za-z0-9]+([\-/.][A-Za-z0-9]+)*", " ", core)
    core = re.sub(r"\b(نمبر|جلد|حصہ|اول|دوم|سوم|چہارم|جدید|ایڈیشن|اعلیٰ|عام|عمدہ|کاغذ|کارڈ|کور|مجلد|رنگین|دورنگہ|دو رنگہ|آفسٹ|کمپیوٹر|کمپیوٹرائز|کمپیوٹرائزڈ|کمپوز|کلاں|خورد|سائز|پیپر|امپورٹڈ|لیمینیشن|ریگزین|جیبی|پاکٹ|کتابت)\b", " ", core)
    core = re.sub(r"[\-–—,،:;/.]", " ", core)
    core = re.sub(r"\s+", " ", core).strip()
    return core if len(core) >= 4 else None


def _norm_author(author):
    a = (author or "").translate(_DIGITS)
    a = re.sub(r"\(.*?\)", " ", a)
    a = re.sub(r"(حضرت|مولانا|مفتی|علامہ|شیخ|الشیخ|صاحب|حافظ|قاری|ڈاکٹر|رحمہ اللہ|رحمۃ اللہ علیہ|ؒ|ؓ)", " ", a)
    for x, y in (("ي", "ی"), ("ك", "ک"), ("ۃ", "ہ"), ("ة", "ہ")):
        a = a.replace(x, y)
    return re.sub(r"\s+", " ", a).strip()


QURAN_ITEM = "قرآن کریم"


def _quran_translations(fields, with_publisher):
    """Translations and tafsir of the Quran: books classed so, or whose title says so. Books at a shop first."""
    names = set(frappe.get_all("BookClassification", filters={"parenttype": "Book",
                "category": ["in", ["تفاسیر", "ترجمہ کے ساتھ قرآن"]]}, pluck="parent", limit_page_length=0))
    names |= {r[0] for r in frappe.db.sql("""select name from tabBook where global_visibility=1 and
        (title like '%%تفسیر%%' or title like '%%ترجمہ قرآن%%' or title like '%%قرآن%%ترجمہ%%' or title like '%%ترجمۂ قرآن%%')""")}
    names.discard(QURAN_ITEM)
    if not names:
        return []
    rows = frappe.get_all("Book", filters={"name": ["in", list(names)], "global_visibility": 1}, fields=fields, limit_page_length=0)
    return sorted(with_publisher(rows), key=lambda r: (not r["listed"], r["title"] or ""))[:60]


def _related_books(book):
    """For the book page: the text it explains, its commentaries (شروحات), and the same text from other publishers."""
    fields = ["name", "title", "author", "language", "set_mrp", "publisher", "cover_image"]

    def with_publisher(rows):
        names = {r.publisher for r in rows if r.publisher}
        pub = {p.name: p.business_name for p in frappe.get_all(
            "BusinessProfile", filters={"name": ["in", list(names)]}, fields=["name", "business_name"])} if names else {}
        listed = set(frappe.get_all("Business Catalog Item", filters={"book": ["in", [r.name for r in rows]], "is_active": 1},
                                    pluck="book")) if rows else set()
        return [{**r, "publisher_name": pub.get(r.publisher, ""), "listed": r.name in listed} for r in rows]

    text = None
    if book.get("sharh_of") and frappe.db.exists("Book", book.sharh_of):
        text = with_publisher([frappe.db.get_value("Book", book.sharh_of, fields, as_dict=True)])[0]
    commentaries = with_publisher(frappe.get_all("Book", filters={"sharh_of": book.name, "global_visibility": 1},
                                                 fields=fields, order_by="title asc", limit_page_length=100))
    editions = []
    fam = _family_key(book.title or book.name)
    if fam:
        stamp = frappe.db.sql("select count(*), max(modified) from tabBook")[0]
        ckey = "bm_family_index:" + hashlib.md5(str(stamp).encode()).hexdigest()
        index = frappe.cache().get_value(ckey)
        if not index:
            index = {}
            for r in frappe.get_all("Book", filters={"global_visibility": 1}, fields=["name", "title"], limit_page_length=0):
                k = _family_key(r.title or r.name)
                if k:
                    index.setdefault(k, []).append(r.name)
            frappe.cache().set_value(ckey, index, expires_in_sec=86400)
        same = [n for n in index.get(fam, []) if n != book.name]
        if same:
            rows = frappe.get_all("Book", filters={"name": ["in", same]}, fields=fields, limit_page_length=300)
            # other companies only: the publisher's own other editions are on its own shelf
            if book.publisher:
                rows = [r for r in rows if (r.publisher or "") != book.publisher]
            mine = _norm_author(book.author)
            rows = [r for r in rows if not mine or not _norm_author(r.author) or _norm_author(r.author) == mine]
            rows = with_publisher(rows)
            # the company is the seller of the offer when the book has no publisher of its own
            mine_sellers = set(frappe.get_all("Business Catalog Item", filters={"book": book.name, "is_active": 1},
                                              pluck="business_profile"))
            sellers = {}
            for o in frappe.get_all("Business Catalog Item", filters={"book": ["in", [r["name"] for r in rows] or [""]], "is_active": 1},
                                    fields=["book", "business_profile"], limit_page_length=0):
                sellers.setdefault(o.book, set()).add(o.business_profile)
            names = {x.name: x.business_name for x in frappe.get_all(
                "BusinessProfile", filters={"name": ["in", list({p for v in sellers.values() for p in v}) or [""]]},
                fields=["name", "business_name"])}
            kept = []
            for r in rows:
                others = sellers.get(r["name"], set()) - mine_sellers
                if sellers.get(r["name"]) and not others:
                    continue  # sold only by this book's own shop(s): not another company
                if not r.get("publisher_name") and others:
                    r["publisher_name"] = "، ".join(sorted(names.get(x, "") for x in others if names.get(x)))[:80]
                kept.append(r)
            kept.sort(key=lambda r: (not r["listed"], r["title"] or ""))
            editions = kept[:50]
    shown = {book.name} | {c["name"] for c in commentaries} | {e["name"] for e in editions}
    if text:
        shown.add(text["name"])
    related, reason = _recommend(book, shown, fields, with_publisher)
    from_publisher = []
    if book.publisher:
        rows = frappe.get_all("Book", filters={"publisher": book.publisher, "global_visibility": 1,
                                               "name": ["not in", list(shown)]},
                              fields=fields, limit_page_length=60)
        from_publisher = sorted(with_publisher(rows), key=lambda r: (not r["listed"], r["title"]))[:8]
    holder = [{"name": book.name}]
    _attach_classifications(holder)
    # more books from each published shop that lists this book (shops other than the publisher's own first)
    from_shops = []
    shop_ids = list(dict.fromkeys(frappe.get_all(
        "Business Catalog Item", filters={"book": book.name, "is_active": 1}, pluck="business_profile")))
    stores = {st.business_profile: st for st in frappe.get_all(
        "BusinessStore", filters={"business_profile": ["in", shop_ids or [""]], "is_published": 1},
        fields=["business_profile", "slug", "store_name", "city"])}
    for prof in sorted((x for x in shop_ids if x in stores), key=lambda x: x == book.publisher)[:3]:
        names = [n for n in dict.fromkeys(frappe.get_all(
            "Business Catalog Item", filters={"business_profile": prof, "is_active": 1, "book": ["!=", book.name]},
            pluck="book", limit_page_length=200))]
        if not names:
            continue
        rows = frappe.get_all("Book", filters={"name": ["in", names], "global_visibility": 1}, fields=fields,
                              limit_page_length=60)
        # the shop's books closest to this one first: the most classifications in common, then by title
        mine = frappe.get_all("BookClassification", filters={"parent": book.name, "parenttype": "Book"}, pluck="category")
        common = {}
        if mine and rows:
            for r in frappe.get_all("BookClassification", filters={"parent": ["in", [x.name for x in rows]],
                                    "parenttype": "Book", "category": ["in", mine]}, fields=["parent"], limit_page_length=3000):
                common[r.parent] = common.get(r.parent, 0) + 1
        rows = sorted(with_publisher(rows), key=lambda r: (-common.get(r["name"], 0), r["title"]))[:8]
        st = stores[prof]
        from_shops.append({"business_profile": prof, "slug": st.slug, "store_name": st.store_name, "city": st.city or "",
                           "total": len(names), "books": rows})
    publisher_label = frappe.db.get_value("BusinessProfile", book.publisher, "business_name") if book.publisher else ""
    shelves = _shelves(book, fields, with_publisher, from_shops)
    if book.name == QURAN_ITEM:
        # the Quran page shows only its own editions (the variant table) and its translations and tafsir
        related, reason = _quran_translations(fields, with_publisher), "ترجمہ و تفسیر"
        from_publisher, from_shops = [], []
        # the page shows its rows as shelves: one shelf, the translations and tafsir
        shelves = [{"kind": "subject", "label": "قرآن کریم کے تراجم و تفاسیر", "ref": "تفاسیر", "ref_type": "Subject",
                    "total": len(related), "books": related[:24]}] if related else []
    return {"text_of": text, "commentaries": commentaries, "editions": editions, "related": related, "related_by": reason,
            "classifications": holder[0]["classifications"], "from_publisher": from_publisher, "from_shops": from_shops,
            "shelves": shelves,
            "publisher_label": publisher_label or ""}


def _shelves(book, fields, with_publisher, from_shops):
    """The book page's rows. Each row holds only one kind of book:
    same darja (exactly that darja), same publisher, each shop, same subject, same broader department, same title type.
    Commentaries are left out of the classification rows: they show under their text."""
    from book_marketplace.catalog.api.classification import descendants
    own = frappe.get_all("BookClassification", filters={"parent": book.name, "parenttype": "Book"}, pluck="category")
    cats = frappe.get_all("Book Category", filters={"name": ["in", own or [""]]},
                          fields=["name", "category_type", "category_name_ur", "category_name", "is_group", "parent_book_category"])
    lab = lambda c: c.category_name_ur or c.category_name

    def books_in(names, with_sharh=False, extra_filters=None):
        if not names:
            return 0, []
        filt = {"name": ["in", names], "global_visibility": 1, "name": ["not in", [book.name]]}
        rows = frappe.get_all("Book", filters={"name": ["in", names], "global_visibility": 1}, fields=fields + ["sharh_of"],
                              limit_page_length=300)
        rows = [r for r in rows if r.name != book.name and (with_sharh or not r.get("sharh_of"))]
        out = sorted(with_publisher(rows), key=lambda r: (not r["listed"], r["title"]))
        return len(out), out[:12]

    def members(cat_names):
        return list({r for r in frappe.get_all("BookClassification", filters={"category": ["in", cat_names], "parenttype": "Book"},
                                               pluck="parent", limit_page_length=3000)})

    shelves = []
    # 1. same darja: the book's leaf departments, exactly
    for c in [x for x in cats if x.category_type == "Department" and not x.is_group]:
        total, rows = books_in(members([c.name]))
        if rows:
            shelves.append({"kind": "darja", "label": f"اسی درجے کی کتابیں: {lab(c)}", "ref": c.name, "ref_type": "Department",
                            "total": total, "books": rows})
    # 2. same publisher (everything of the publisher)
    if book.publisher:
        names = frappe.get_all("Book", filters={"publisher": book.publisher, "name": ["!=", book.name]}, pluck="name", limit_page_length=500)
        total, rows = books_in(names, with_sharh=True)
        if rows:
            label = frappe.db.get_value("BusinessProfile", book.publisher, "business_name") or ""
            shelves.append({"kind": "publisher", "label": f"اسی ناشر کی کتابیں: {label}".strip(": "), "ref": book.publisher,
                            "ref_type": "Publisher", "total": total, "books": rows})
    # 2b. same author (exact author name), so other works by this author stay visible
    if book.author:
        names = frappe.get_all("Book", filters={"author": book.author, "name": ["!=", book.name]}, pluck="name", limit_page_length=500)
        total, rows = books_in(names)
        if rows:
            shelves.append({"kind": "author", "label": f"اسی مصنف کی کتابیں: {book.author}", "ref": book.author,
                            "ref_type": "Author", "total": total, "books": rows})
    # 3. each shop that lists this book
    for sh in from_shops:
        shelves.append({"kind": "shop", "label": f"اسی دکان سے: {sh['store_name']}", "ref": sh["slug"], "ref_type": "Shop",
                        "total": sh["total"], "books": sh["books"]})
    # 4. same subject (leaf subjects, up to two)
    for c in [x for x in cats if x.category_type == "Subject" and not x.is_group and x.name != "متفرق"][:2]:
        total, rows = books_in(members([c.name]))
        if rows:
            shelves.append({"kind": "subject", "label": f"اسی موضوع کی کتابیں: {lab(c)}", "ref": c.name, "ref_type": "Subject",
                            "total": total, "books": rows})
    # 5. same broader department (the stage above the darja), without the darja's own books
    for c in [x for x in cats if x.category_type == "Department" and not x.is_group]:
        parent = c.parent_book_category
        if not parent:
            continue
        pc = frappe.db.get_value("Book Category", parent, ["category_name", "category_name_ur", "parent_book_category"], as_dict=True)
        if not pc or not pc.parent_book_category:
            continue
        mine = set(members([c.name]))
        pool = [n for n in members(list(descendants([parent]))) if n not in mine]
        total, rows = books_in(pool)
        if rows:
            shelves.append({"kind": "department", "label": f"اسی شعبے کی دوسری کتابیں: {pc.category_name_ur or pc.category_name}",
                            "ref": parent, "ref_type": "Department", "total": total, "books": rows})
    # 6. same title type
    for c in [x for x in cats if x.category_type == "Title Type"]:
        total, rows = books_in(members([c.name]))
        if rows:
            shelves.append({"kind": "form", "label": f"اسی قسم کی کتابیں: {lab(c)}", "ref": c.name, "ref_type": "Title Type",
                            "total": total, "books": rows})
    return shelves


# weights of the recommendation signals (higher = closer)
RECO_WEIGHTS = {"darja": 5, "subject": 4, "publisher": 3, "shop": 2, "department": 2, "form": 1, "listed": 1, "commentary": -1}


def _recommend(book, shown, fields, with_publisher, limit=12):
    """Related books by score. Signals: same darja or specific department, same specific subject, same publisher,
    sold by the same shop, same broader department, same title type; a shop listing adds a little, a commentary of
    another text loses a little. Each result carries the reasons that matched."""
    own = frappe.get_all("BookClassification", filters={"parent": book.name, "parenttype": "Book"}, pluck="category")
    cats = {c.name: c for c in frappe.get_all(
        "Book Category", filters={"name": ["in", own or [""]]},
        fields=["name", "category_type", "category_name_ur", "category_name", "is_group"])}
    score, reasons = {}, {}

    def add(name, key, label):
        if name in shown:
            return
        score[name] = score.get(name, 0) + RECO_WEIGHTS[key]
        if label:
            reasons.setdefault(name, []).append(label)

    if cats:
        for r in frappe.get_all("BookClassification", filters={"category": ["in", list(cats)], "parenttype": "Book"},
                                fields=["parent", "category"], limit_page_length=3000):
            c = cats[r.category]
            lab = c.category_name_ur or c.category_name
            if c.category_type == "Department":
                add(r.parent, "department" if c.is_group else "darja", lab)
            elif c.category_type == "Subject":
                add(r.parent, "department" if c.is_group else "subject", lab)
            elif c.category_type == "Title Type":
                add(r.parent, "form", None)
    if book.publisher:
        pub_label = frappe.db.get_value("BusinessProfile", book.publisher, "business_name") or ""
        for n in frappe.get_all("Book", filters={"publisher": book.publisher}, pluck="name", limit_page_length=500):
            add(n, "publisher", f"اسی ناشر: {pub_label}" if pub_label else "اسی ناشر")
    shops = frappe.get_all("Business Catalog Item", filters={"book": book.name, "is_active": 1}, pluck="business_profile")
    if shops:
        shop_names = {p.name: p.business_name for p in frappe.get_all(
            "BusinessProfile", filters={"name": ["in", shops]}, fields=["name", "business_name"])}
        seen = {}
        for r in frappe.get_all("Business Catalog Item", filters={"business_profile": ["in", shops], "is_active": 1},
                                fields=["book", "business_profile"], limit_page_length=0):
            seen.setdefault(r.book, set()).add(r.business_profile)
        for n, profs in seen.items():
            for prof in list(profs)[:2]:
                add(n, "shop", f"اسی دکان پر: {shop_names.get(prof, '')}")
    if not score:
        return [], ""
    top = sorted(score, key=lambda n: -score[n])[:80]
    rows = {r.name: r for r in frappe.get_all("Book", filters={"name": ["in", top], "global_visibility": 1},
                                             fields=fields + ["sharh_of"], limit_page_length=80)}
    listed = set(frappe.get_all("Business Catalog Item", filters={"book": ["in", list(rows) or [""]], "is_active": 1},
                                pluck="book"))
    for n, r in rows.items():
        if n in listed:
            score[n] += RECO_WEIGHTS["listed"]
        if r.get("sharh_of"):
            score[n] += RECO_WEIGHTS["commentary"]
    best = sorted(rows, key=lambda n: (-score[n], rows[n].title))[:limit]
    out = with_publisher([rows[n] for n in best])
    for r in out:
        # keep each reason once, most informative first
        seen_r = []
        for x in reasons.get(r["name"], []):
            if x not in seen_r:
                seen_r.append(x)
        r["reasons"] = seen_r[:3]
        r["score"] = score[r["name"]]
    top_reason = out[0]["reasons"][0] if out and out[0]["reasons"] else ""
    return out, top_reason


@frappe.whitelist(allow_guest=True)
def lookup_by_barcode(barcode, profile_id=None):
    """Look up a book by QR URL/ID, exact ISBN/barcode/article_number, dash-normalized ISBN, or shop SKU."""
    import re
    from urllib.parse import unquote

    raw = str(barcode or "").strip()
    if not raw:
        frappe.throw(_("Please scan or enter a barcode/ISBN."))

    # Handle public store QR URLs like https://.../books/<id>
    m_url = re.search(r"/books/([^/?#]+)", raw)
    cand = unquote(m_url.group(1)).strip() if m_url else raw

    if frappe.db.exists("Book", cand):
        return get_book(cand)

    for field in ("barcode", "isbn", "article_number"):
        book_name = frappe.db.get_value("Book", {field: cand}, "name")
        if book_name:
            return get_book(book_name)

    compact = re.sub(r"[^0-9A-Za-z]", "", cand)
    if len(compact) >= 5:
        hit = frappe.db.sql(
            """SELECT name FROM tabBook
               WHERE REPLACE(REPLACE(COALESCE(isbn, ''), '-', ''), ' ', '') = %(c)s
                  OR REPLACE(REPLACE(COALESCE(barcode, ''), '-', ''), ' ', '') = %(c)s
               LIMIT 1""",
            {"c": compact},
            as_dict=True,
        )
        if hit:
            return get_book(hit[0].name)

    if profile_id:
        ci = frappe.db.sql(
            """SELECT book FROM `tabBusiness Catalog Item`
               WHERE business_profile = %s AND article_code IN (%s, %s)
               LIMIT 1""",
            (profile_id, cand, compact),
            as_dict=True,
        )
        if ci and ci[0].book:
            return get_book(ci[0].book)

    frappe.throw(_("No book found with this barcode/ISBN"))


def get_stock_summary(book_id, volumes=None):
    available = frappe.get_all(
        "StockLedger",
        filters={"book": book_id, "state": "Available", "quantity": [">", 0]},
        fields=["business_profile", "branch_location", "quantity", "volume"],
    )
    from book_marketplace.stock_management.stock_privacy import is_hidden
    total_available = sum(s.quantity for s in available if not is_hidden(s.business_profile))
    return {"total_available": total_available, "seller_count": len(available)}


# ─── Business Catalog (own store) ─────────────────────────

STORAGE_PLACES = ("", "Shop", "Warehouse")


def _pct(value):
    """Discount percent as a float between 0 and 100. Blank is 0."""
    v = frappe.utils.flt(value)
    return min(max(v, 0), 100)


def price_view(list_price, discount_percent):
    """General price, discount and the price after discount.
    list_price 0 or blank means no price is known."""
    lp = frappe.utils.flt(list_price) or None
    d = _pct(discount_percent) if lp else 0
    net = round(lp * (100 - d) / 100) if lp else None
    return {"list_price": lp, "discount_percent": d, "net_price": net}


def _publisher_of(book_id):
    return frappe.db.get_value("Book", book_id, "publisher") or "" if book_id else ""


def publisher_discount(book_id=None, book=None, _cache=None):
    """The publisher's discount for one book: the book's own rate when set, else the publisher's general rate."""
    if book is None:
        book = frappe.db.get_value("Book", book_id, ["publisher", "own_discount", "discount_percent"], as_dict=True) or frappe._dict()
    if frappe.utils.cint(book.get("own_discount")):
        return _pct(book.get("discount_percent"))
    pub = book.get("publisher")
    if not pub:
        return 0
    if _cache is not None:
        if pub not in _cache:
            _cache[pub] = _pct(frappe.db.get_value("BusinessProfile", pub, "default_discount_percent"))
        return _cache[pub]
    return _pct(frappe.db.get_value("BusinessProfile", pub, "default_discount_percent"))


def publisher_list_price(book_id, publisher, set_mrp, _prices=None):
    """The publisher's own general price, as its list sets it: its catalog row's price, else the book's MRP.
    `_prices` is an optional {(publisher, book): price} map prepared once by a caller that loops over many books."""
    if _prices is not None:
        row_price = _prices.get((publisher, book_id)) if book_id and publisher else None
    else:
        row_price = frappe.db.get_value("Business Catalog Item", {"business_profile": publisher, "book": book_id},
                                        "selling_price") if book_id and publisher else None
    return frappe.utils.flt(row_price) or frappe.utils.flt(set_mrp)


def shop_general_price(profile_id, book_publisher, set_mrp, stored_price, book_id=None, _prices=None):
    """The general (public) price a business shows for a book it holds.
    A book from another publisher follows that publisher's own list price at once (its catalog row, else the MRP);
    the shop only sets its own discount. A publisher's own book, and anything without a publisher, keeps its stored price."""
    if book_publisher and book_publisher != profile_id:
        pub_price = publisher_list_price(book_id, book_publisher, set_mrp, _prices) if book_id else frappe.utils.flt(set_mrp)
        if pub_price:
            return pub_price
    return frappe.utils.flt(stored_price) or frappe.utils.flt(set_mrp)


def _catalog_row(profile_id, book_id, selling_price=None, trade_price=None, discount_percent=None,
                 shelf=None, storage_place=None):
    if storage_place not in STORAGE_PLACES:
        frappe.throw(_("Place must be Shop or Warehouse."))
    return {
        "doctype": "Business Catalog Item",
        "business_profile": profile_id,
        "book": book_id,
        # a book from another publisher keeps no price of its own: the publisher's price is read when shown
        "selling_price": None if _publisher_of(book_id) not in ("", profile_id) else (frappe.utils.flt(selling_price) or None),
        "trade_price": frappe.utils.flt(trade_price) or None,
        "discount_percent": _pct(discount_percent),
        "shelf": (shelf or "").strip() or None,
        "storage_place": storage_place or None,
        "is_active": 1,
    }


@frappe.whitelist()
def add_to_catalog(profile_id, book_id, selling_price=None, trade_price=None, discount_percent=None,
                   shelf=None, storage_place=None):
    from book_marketplace.auth.api.auth import _assert_profile_owner

    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    if frappe.db.exists("Business Catalog Item", {"business_profile": profile_id, "book": book_id}):
        return {"error": "Book already in catalog"}
    doc = frappe.get_doc(_catalog_row(profile_id, book_id, selling_price, trade_price, discount_percent,
                                      shelf, storage_place))
    doc.insert(ignore_permissions=True)
    return {"name": doc.name, "book": book_id, "status": "added"}


@frappe.whitelist()
def add_many_to_catalog(profile_id, items):
    """A shop adds several books at once, each with its own price, discount, shelf and place.
    items: list of {book, selling_price, trade_price, discount_percent, shelf, storage_place}.
    Books already in the catalog are skipped."""
    from book_marketplace.auth.api.auth import _assert_profile_owner

    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    if isinstance(items, str):
        items = frappe.parse_json(items)
    added, skipped = [], []
    for it in items or []:
        book_id = it.get("book")
        if not book_id or not frappe.db.exists("Book", book_id):
            skipped.append({"book": book_id, "reason": "not found"})
            continue
        variant = it.get("variant_name") or None
        if variant and not frappe.db.exists("BookVariant", {"variant_name": variant, "parent": book_id}):
            skipped.append({"book": book_id, "reason": "edition not found"})
            continue
        # one offer per edition: the same book in another edition is a separate offer
        same = {"business_profile": profile_id, "book": book_id}
        if variant:
            same["variant_name"] = variant
        if frappe.db.exists("Business Catalog Item", same):
            skipped.append({"book": book_id, "reason": "already in catalog"})
            continue
        doc = frappe.get_doc(_catalog_row(profile_id, book_id, it.get("selling_price"), it.get("trade_price"),
                                          it.get("discount_percent"), it.get("shelf"), it.get("storage_place")))
        doc.variant_name = variant
        doc.insert(ignore_permissions=True)
        added.append(book_id)
    return {"added": len(added), "skipped": skipped}


@frappe.whitelist(allow_guest=True)
def list_publishers():
    """Every approved publisher, with the count of its visible books (0 if none yet) and the general discount.
    The shop uses the stock filter on the order form to narrow books to those it can get now."""
    pubs = frappe.get_all("BusinessProfile", filters={"profile_type": "Publisher", "status": "Approved"},
                          fields=["name", "business_name", "city", "default_discount_percent"],
                          order_by="business_name asc")
    # a publisher's books are its own active offers (each edition counts), not Book.publisher (empty on most books)
    counts = dict(frappe.db.sql("""select o.business_profile, count(*) from `tabBusiness Catalog Item` o
        join `tabBook` b on b.name = o.book and b.global_visibility = 1
        where o.is_active = 1 group by o.business_profile"""))
    out = []
    for p in pubs:
        n = counts.get(p.name, 0)
        row = {"name": p.name, "business_name": p.business_name, "city": p.city, "books": n}
        if frappe.session.user != "Guest":  # the discount is a trade term, shown only to signed-in accounts
            row["default_discount_percent"] = _pct(p.default_discount_percent)
        out.append(row)
    return out


@frappe.whitelist()
def publisher_books(profile_id, publishers, text=None, limit=50, offset=0, available_only=0):
    """Books of one or more publishers, for a shop to tick and add: each publisher's own active offers, one row per
    edition (an edition shows its own title and article number). Each row has the publisher's general price, its
    discount and trade price, and whether the shop already has that edition."""
    if isinstance(publishers, str):
        publishers = frappe.parse_json(publishers) if publishers.strip().startswith("[") else [publishers]
    publishers = [p for p in (publishers or []) if p]
    if not publishers:
        return {"books": [], "total": 0}
    limit = min(frappe.utils.cint(limit) or 50, 200)
    offset = frappe.utils.cint(offset)
    offers = frappe.get_all("Business Catalog Item", filters={"business_profile": ["in", publishers], "is_active": 1},
                            fields=["business_profile", "book", "variant_name", "article_code", "selling_price",
                                    "discount_percent", "trade_price"], limit_page_length=0)
    book_ids = list({o.book for o in offers})
    books = {b.name: b for b in frappe.get_all(
        "Book", filters={"name": ["in", book_ids or [""]], "global_visibility": 1},
        fields=["name", "title", "author", "set_mrp", "trade_price", "own_discount", "discount_percent",
                "availability", "language", "binding", "is_discontinued"], limit_page_length=0)}
    # an edition name repeats across books, so titles are keyed by (book, edition)
    vtitles = {(v.parent, v.variant_name): v.variant_name_urdu for v in frappe.get_all(
        "BookVariant", filters={"parent": ["in", book_ids or [""]],
                                "variant_name": ["in", [o.variant_name for o in offers if o.variant_name] or [""]]},
        fields=["parent", "variant_name", "variant_name_urdu"], limit_page_length=0)}
    held = None
    if frappe.utils.cint(available_only):
        # only the books this shop itself holds in stock (Available, quantity above zero)
        held = {}
        for row in frappe.get_all("StockLedger", filters={"business_profile": profile_id, "state": "Available"},
                                  fields=["book", "quantity"], limit_page_length=0):
            held[row.book] = held.get(row.book, 0) + float(row.quantity or 0)
    needle = (text or "").strip().lower()
    names = {p.name: p.business_name for p in frappe.get_all(
        "BusinessProfile", filters={"name": ["in", publishers]}, fields=["name", "business_name"])}
    have = {(r.book, r.variant_name or "") for r in frappe.get_all(
        "Business Catalog Item", filters={"business_profile": profile_id, "book": ["in", book_ids or [""]]},
        fields=["book", "variant_name"], limit_page_length=0)}
    cache, rows = {}, []
    for o in offers:
        b = books.get(o.book)
        if not b:
            continue
        if held is not None and held.get(o.book, 0) <= 0:
            continue
        title = vtitles.get((o.book, o.variant_name)) or b.title
        if needle and not any(needle in (x or "").lower() for x in (title, b.title, b.author, o.article_code)):
            continue
        list_price = o.selling_price or b.set_mrp
        d = o.discount_percent or publisher_discount(book=frappe._dict(publisher=o.business_profile), _cache=cache)
        trade = o.trade_price or b.trade_price
        rows.append({
            "key": f"{o.book}||{o.variant_name}" if o.variant_name else o.book,
            "name": o.book, "variant_name": o.variant_name or "", "article_code": o.article_code or "",
            "title": title, "author": b.author, "publisher": o.business_profile,
            "publisher_name": names.get(o.business_profile, ""), "language": b.language, "binding": b.binding,
            "availability": b.availability or "Available",
            "set_mrp": list_price, "trade_price": trade,
            "publisher_discount": d, "net_price": price_view(list_price, d)["net_price"],
            "is_discontinued": frappe.utils.cint(b.is_discontinued),
            "in_catalog": (o.book, o.variant_name or "") in have,
        })
    rows.sort(key=lambda r: (r["title"] or "", r["article_code"]))
    return {"books": rows[offset:offset + limit], "total": len(rows)}


@frappe.whitelist()
def set_publisher_discount(profile_id, discount_percent):
    """Publisher's general discount: used for every book that has no discount of its own."""
    from book_marketplace.auth.api.auth import _assert_profile_owner

    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "prices.edit")
    if frappe.db.get_value("BusinessProfile", profile_id, "profile_type") != "Publisher":
        frappe.throw(_("Only a publisher has a general discount."))
    before = _pct(frappe.db.get_value("BusinessProfile", profile_id, "default_discount_percent"))
    frappe.db.set_value("BusinessProfile", profile_id, "default_discount_percent", _pct(discount_percent))
    from book_marketplace.catalog.api.price_changes import on_general_discount_change
    on_general_discount_change(profile_id, before, _pct(discount_percent))
    return {"name": profile_id, "default_discount_percent": _pct(discount_percent)}


@frappe.whitelist()
def get_publisher_discount(profile_id):
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.view")
    return {"default_discount_percent": _pct(frappe.db.get_value("BusinessProfile", profile_id, "default_discount_percent"))}


@frappe.whitelist()
def remove_from_catalog(item_id):
    """Takes a book off the profile's list. The book itself stays in the publisher's books."""
    from book_marketplace.auth.api.auth import _assert_profile_owner

    if str(item_id).startswith("OWN-"):
        frappe.throw(_("This book is not in your list."))
    doc = frappe.get_doc("Business Catalog Item", item_id)
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(doc.business_profile, "catalog.edit")
    frappe.delete_doc("Business Catalog Item", item_id, ignore_permissions=True)
    return {"status": "removed"}


def _stock_for(book_id, profile_id):
    return frappe.db.get_value(
        "StockLedger",
        {"book": book_id, "business_profile": profile_id, "state": "Available"},
        "sum(quantity)",
    ) or 0


@frappe.whitelist(allow_guest=True)
def list_catalog(profile_id, active_only=True):
    """Catalog rows with general (selling) and trade prices.
    A publisher also sees its own visible books as OWN-<book> rows."""
    from book_marketplace.auth.permissions import has_access
    public_view = not has_access(profile_id, "catalog.view")
    if public_view and frappe.db.get_value("BusinessProfile", profile_id, "status") != "Approved":
        frappe.throw(_("Not permitted for this business profile."), frappe.PermissionError)
    filters = {"business_profile": profile_id}
    if frappe.utils.cint(active_only):
        filters["is_active"] = 1
    items = frappe.get_all(
        "Business Catalog Item",
        filters=filters,
        fields=["name", "book", "selling_price", "trade_price", "is_active", "added_on",
                "discount_percent", "shelf", "storage_place", "is_advertised",
                "price_sync_url", "last_price_sync", "last_price_sync_status"],
        order_by="added_on desc",
    )
    rows, listed, cache = [], set(), {}
    for item in items:
        book = frappe.db.get_value(
            "Book", item.book,
            ["title", "author", "book_type", "set_mrp", "trade_price", "language", "genre", "religious_segment",
             "publisher", "own_discount", "discount_percent", "is_discontinued", "item_type",
             "price_sync_url", "last_price_sync", "last_price_sync_status"],
            as_dict=True,
        ) or frappe._dict()
        listed.add(item.book)
        rows.append({
            "name": item.name,
            "book": item.book,
            "book_title": book.title or "",
            "book_author": book.author or "",
            "book_type": book.book_type or "",
            "item_type": book.get("item_type") or "Book",
            "book_mrp": book.set_mrp,
            "book_trade_price": book.trade_price,
            "language": book.language or "",
            "title_ur": book.get("title_ur") or "",
            "genre": book.genre or "",
            "religious_segment": book.religious_segment or "",
            "selling_price": shop_general_price(profile_id, book.get("publisher"), book.get("set_mrp"), item.selling_price, item.book)
            if book.get("publisher") != profile_id else (item.selling_price or book.get("set_mrp")),
            "trade_price": item.trade_price or None,
            "discount_percent": _pct(item.discount_percent) or (publisher_discount(book_id=item.book) if book.get("publisher") == profile_id else 0),
            "publisher_discount": publisher_discount(book=book, _cache=cache) if book else 0,
            "shelf": item.shelf or "",
            "is_advertised": bool(item.is_advertised),
            "storage_place": item.storage_place or "",
            "is_active": item.is_active,
            "added_on": item.added_on,
            "owned": 1 if book.get("publisher") == profile_id else 0,
            "from_publisher": book.get("publisher") or "",
            "is_discontinued": frappe.utils.cint(book.get("is_discontinued")),
            "price_sync_url": (book.get("price_sync_url") if book.get("publisher") == profile_id else item.get("price_sync_url")) or "",
            "last_price_sync": (book.get("last_price_sync") if book.get("publisher") == profile_id else item.get("last_price_sync")) or None,
            "last_price_sync_status": (book.get("last_price_sync_status") if book.get("publisher") == profile_id else item.get("last_price_sync_status")) or "",
            "stock_available": _stock_for(item.book, profile_id),
        })
    if public_view:
        hidden = {"trade_price", "book_trade_price", "discount_percent", "publisher_discount", "shelf", "storage_place", "is_advertised", "stock_available", "price_sync_url", "last_price_sync", "last_price_sync_status"}
        rows = [{key: val for key, val in row.items() if key not in hidden} for row in rows]

    return rows


@frappe.whitelist()
def update_catalog_price(item_id, selling_price=None, trade_price=None, profile_id=None,
                         discount_percent=None, shelf=None, storage_place=None):
    """Prices of one catalog row. For a publisher's own book (OWN-<book>), discount_percent "" means
    "use my general discount"; a number sets the book's own discount.
    For a shop row, discount_percent is the shop's own discount; shelf and place say where the copy is kept."""
    from book_marketplace.auth.api.auth import _assert_profile_owner

    if str(item_id).startswith("OWN-"):
        book_id = str(item_id)[4:]
        book = frappe.get_doc("Book", book_id)
        if profile_id and profile_id != book.publisher:
            frappe.throw(_("Not permitted for this book."), frappe.PermissionError)
        from book_marketplace.auth.api.auth import _assert_profile_access
        _assert_profile_access(book.publisher, "prices.edit")
        if selling_price is not None:
            book.set_mrp = selling_price
        if trade_price is not None:
            book.trade_price = trade_price
        if discount_percent is not None:
            if str(discount_percent).strip() == "":
                book.own_discount = 0
                book.discount_percent = 0
            else:
                book.own_discount = 1
                book.discount_percent = _pct(discount_percent)
        book.save(ignore_permissions=True)
        return {"name": item_id, "selling_price": book.set_mrp, "trade_price": book.trade_price,
                "discount_percent": publisher_discount(book=book.as_dict())}

    doc = frappe.get_doc("Business Catalog Item", item_id)
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(doc.business_profile, "prices.edit")
    if selling_price is not None:
        if _publisher_of(doc.book) not in ("", doc.business_profile):
            frappe.throw(_("This book's price is the publisher's price. Change your discount instead."))
        doc.selling_price = selling_price
    if trade_price is not None:
        doc.trade_price = trade_price
    if discount_percent is not None:
        doc.discount_percent = _pct(discount_percent)
    if shelf is not None:
        doc.shelf = shelf.strip() or None
    if storage_place is not None:
        if storage_place not in STORAGE_PLACES:
            frappe.throw(_("Place must be Shop or Warehouse."))
        doc.storage_place = storage_place or None
    doc.save(ignore_permissions=True)
    return {"name": doc.name, "selling_price": doc.selling_price, "trade_price": doc.trade_price,
            "discount_percent": doc.discount_percent, "shelf": doc.shelf, "storage_place": doc.storage_place}


@frappe.whitelist()
def toggle_catalog_item(item_id, is_active):
    """Switch one of the business's own catalogue rows on or off (owner, admin or a member with catalog.edit)."""
    from book_marketplace.auth.api.auth import _assert_profile_access
    doc = frappe.get_doc("Business Catalog Item", item_id)
    _assert_profile_access(doc.business_profile, "catalog.edit")
    doc.is_active = 1 if str(is_active) in ("1", "true", "True") else 0
    doc.save(ignore_permissions=True)
    return {"name": doc.name, "is_active": doc.is_active}


AVAILABILITY_BLOCKS_DEALERS = {"Unavailable", "Out of print", "Forthcoming", "General readers only"}


@frappe.whitelist()
def set_book_availability(profile_id, book_id, availability):
    """Publisher marks its own book. Shops cannot change this."""
    from book_marketplace.auth.api.auth import _assert_profile_owner

    book = frappe.get_doc("Book", book_id)
    if book.publisher != profile_id and book.get("owner_profile") != profile_id:
        frappe.throw(_("Only the publisher or the bookseller who added this book can change its availability."), frappe.PermissionError)
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    allowed = ["Available", "Unavailable", "Out of print", "Forthcoming", "General readers only"]
    if availability not in allowed:
        frappe.throw(_("Unknown availability."))
    book.availability = availability
    book.save(ignore_permissions=True)
    return {"name": book.name, "availability": availability}


@frappe.whitelist()
def set_book_images(profile_id, book_id, images):
    """Publisher sets the extra images of its own book. images: JSON list of {image, caption}.
    The first image in the list becomes the cover only if the book has none."""
    import json as _json
    from book_marketplace.auth.api.auth import _assert_profile_owner

    book = frappe.get_doc("Book", book_id)
    if book.publisher != profile_id and book.get("owner_profile") != profile_id:
        frappe.throw(_("Only the publisher or the bookseller who added this book can change its images."), frappe.PermissionError)
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    items = _json.loads(images) if isinstance(images, str) else (images or [])
    if len(items) > 12:
        frappe.throw(_("Up to 12 images per book."))
    book.set("images", [])
    for it in items:
        url = (it.get("image") or "").strip()
        if url:
            book.append("images", {"image": url, "caption": (it.get("caption") or "").strip()[:140]})
    book.save(ignore_permissions=True)
    return {"name": book.name, "count": len(book.images)}


@frappe.whitelist()
def add_shop_book(profile_id, title, author=None, book_type="Single Volume", language="Urdu", set_mrp=None,
                  selling_price=None, binding=None, isbn=None, quantity=0, item_type="Book"):
    """Any business profile adds a book it holds (old, out of print, or one it printed itself). It is listed in its own shop.
    The publisher list goes through create_own_book with the matching rule."""
    from frappe.utils import nowdate
    from book_marketplace.auth.api.auth import _assert_profile_owner
    from book_marketplace.stock_management.api import stock as stock_api

    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    title = (title or "").strip()
    author = (author or "").strip()
    item_type = (item_type or "Book").strip()
    allowed = (frappe.get_meta("Book").get_field("item_type").options or "Book").split("\n")
    if item_type not in allowed:
        frappe.throw(_("Unknown item type."))
    from book_marketplace.auth.api.shop_settings import item_types_of
    if item_type not in item_types_of(profile_id):
        frappe.throw(_("Your shop does not sell {0}. Add it in Settings > What I sell.").format(item_type))
    is_book = item_type == "Book"
    if not title or (is_book and not author):
        frappe.throw(_("Title and author are required.") if is_book else _("Item name is required."))
    if is_book:
        existing = frappe.db.get_value("Book", {"title": title, "author": author}, "name")
        if existing:
            frappe.throw(_("This book is already in the list: {0}. Add it from the list to your shop.").format(existing))
    else:
        # other goods (stationery, gifts, ...) belong to the shop that adds them; the same name twice in one shop is refused
        existing = frappe.db.get_value("Book", {"title": title, "item_type": item_type, "owner_profile": profile_id}, "name")
        if existing:
            frappe.throw(_("This item is already in your shop: {0}.").format(existing))
    is_publisher = frappe.db.get_value("BusinessProfile", profile_id, "profile_type") == "Publisher"
    book = frappe.get_doc({
        "doctype": "Book", "title": title, "item_type": item_type, "author": author or None,
        "book_type": book_type or "Single Volume",
        "language": language or "Urdu", "set_mrp": set_mrp, "binding": binding, "isbn": isbn,
        "publisher": profile_id if is_publisher else None,
        "owner_profile": None if is_publisher else profile_id, "global_visibility": 1,
    }).insert(ignore_permissions=True)
    frappe.get_doc({
        "doctype": "Business Catalog Item", "business_profile": profile_id, "book": book.name,
        "selling_price": selling_price or set_mrp, "is_active": 1, "added_on": nowdate(),
    }).insert(ignore_permissions=True)
    if int(quantity or 0) > 0:
        stock_api.set_own_book_quantity(profile_id, book.name, int(quantity))
    return {"name": book.name, "title": title, "status": "created"}


@frappe.whitelist()
def set_book_subjects(profile_id, book_id, subjects=None, page_count=None, cover_image=None):
    """The publisher or the bookseller who added a book fills its details later: subjects (many, JSON list of
    SubjectMaster names), page count and cover picture. Nothing here is required when the book is added."""
    import json as _json
    from book_marketplace.auth.api.auth import _assert_profile_owner

    book = frappe.get_doc("Book", book_id)
    if book.publisher != profile_id and book.get("owner_profile") != profile_id:
        frappe.throw(_("Only the publisher or the bookseller who added this book can change its details."),
                     frappe.PermissionError)
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    names = _json.loads(subjects) if isinstance(subjects, str) else (subjects or [])
    names = [n for n in dict.fromkeys(names) if n]
    for n in names:
        if not frappe.db.exists("SubjectMaster", n):
            frappe.throw(_("Unknown subject: {0}").format(n))
    book.set("subjects", [])
    for n in names:
        book.append("subjects", {"subject": n})
    if names:
        book.primary_category = names[0]
    if page_count not in (None, ""):
        book.page_count = int(page_count)
    if cover_image:
        book.cover_image = cover_image
    book.save(ignore_permissions=True)
    return {"name": book.name, "subjects": names, "page_count": book.page_count, "cover_image": book.cover_image or ""}


def _owns_book(book, profile_id):
    return profile_id in (book.get("publisher"), book.get("owner_profile"))


@frappe.whitelist()
def own_shop_books():
    """Book names the signed-in account holds itself: in its own shop catalogue, or published/added by its business profiles."""
    if not frappe.session.user or frappe.session.user == "Guest":
        return []
    profiles = frappe.get_all("BusinessProfile", filters={"user": frappe.session.user}, pluck="name", limit_page_length=0)
    from book_marketplace.auth.api.auth import _member_profiles
    profiles += [p.name for p in _member_profiles(frappe.session.user)]
    if not profiles:
        return []
    names = set(frappe.get_all("Business Catalog Item", filters={"business_profile": ["in", profiles]}, pluck="book", limit_page_length=0))
    names |= set(frappe.get_all("Book", filters={"publisher": ["in", profiles]}, pluck="name", limit_page_length=0))
    names |= set(frappe.get_all("Book", filters={"owner_profile": ["in", profiles]}, pluck="name", limit_page_length=0))
    return sorted(n for n in names if n)


@frappe.whitelist()
def my_books(profile_id, text=""):
    """Books this business owns: the ones it published and the ones it added itself. Each row says which."""
    from book_marketplace.auth.api.auth import _assert_profile_owner
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.view")
    filters = [["publisher", "=", profile_id]]
    rows = frappe.get_all("Book", or_filters=[["publisher", "=", profile_id], ["owner_profile", "=", profile_id]],
                          fields=["name", "title", "author", "publisher", "owner_profile", "cover_image", "page_count", "item_type"],
                          order_by="title asc", limit_page_length=1000)
    t = (text or "").strip().lower()
    out = []
    for r in rows:
        if t and t not in (r.title or "").lower() and t not in (r.author or "").lower():
            continue
        out.append({"name": r.name, "title": r.title, "author": r.author or "",
                    "role": "publisher" if r.publisher == profile_id else "owner",
                    "cover_image": r.cover_image or "", "page_count": r.page_count or 0,
                    "item_type": r.item_type or "Book"})
    return out


@frappe.whitelist()
def update_book_details(profile_id, book_id, data):
    """The publisher or the bookseller who added the book edits its details. Other businesses cannot."""
    import json as _json
    from book_marketplace.auth.api.auth import _assert_profile_owner
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    book = frappe.get_doc("Book", book_id)
    if not _owns_book(book, profile_id):
        frappe.throw(_("Only the publisher or the bookseller who added this book can edit it."), frappe.PermissionError)
    d = _json.loads(data) if isinstance(data, str) else (data or {})
    if "item_type" in d:
        # the owner can change what kind of item it is (a book, stationery, a gift, ...)
        allowed = (frappe.get_meta("Book").get_field("item_type").options or "Book").split("\n")
        if d["item_type"] not in allowed:
            frappe.throw(_("Unknown item type."))
        book.item_type = d["item_type"]
    is_book = (book.get("item_type") or "Book") == "Book"
    if "title" in d and not str(d["title"] or "").strip():
        frappe.throw(_("Title is required."))
    if is_book and "author" in d and not str(d["author"] or "").strip():
        frappe.throw(_("Author is required."))
    if is_book and "item_type" in d and not str(d.get("author") or book.author or "").strip():
        frappe.throw(_("Author is required for a book."))
    for key in ("title", "author", "title_en", "title_ur", "author_en", "language", "book_type", "binding", "isbn", "subtitle", "introduction", "description"):
        if key in d:
            book.set(key, (d[key] or "").strip() if isinstance(d[key], str) else d[key])
    if "page_count" in d and d["page_count"] not in (None, ""):
        book.page_count = int(d["page_count"])
    if "composition_year" in d:
        cy = str(d["composition_year"] or "").strip()[:32]
        book.composition_year = cy or None
    if "publication_year" in d:
        raw_py = str(d["publication_year"] if d["publication_year"] is not None else "").strip()
        book.publication_year = int(raw_py) if raw_py.isdigit() else None
    if "cover_image" in d:
        book.cover_image = d["cover_image"] or None
    if "set_mrp" in d and str(d["set_mrp"] or "").strip() != "":
        book.set_mrp = float(d["set_mrp"])
    for key in ("is_set", "is_bound"):
        if key in d:
            book.set(key, 1 if int(d[key] or 0) else 0)
    if "is_discontinued" in d:
        # no more production; the book stays in the publisher's list and a shop decides to show it or not
        book.is_discontinued = 1 if d["is_discontinued"] in (1, True, "1", "true") else 0
    for key in ("volume_count", "part_count"):
        if key in d:
            raw = str(d[key] if d[key] is not None else "").strip()
            book.set(key, int(raw) if raw.isdigit() else None)
    if "volumes" in d:
        # the volume rows of a multi-volume book (one row per volume; the set name is the book's name)
        rows = _json.loads(d["volumes"]) if isinstance(d["volumes"], str) else (d["volumes"] or [])
        book.set("volumes", [])
        for r in rows:
            book.append("volumes", {
                "volume_number": int(r.get("volume_number") or 0) or None,
                "title": (r.get("title") or "").strip() or None,
                "isbn": (r.get("isbn") or "").strip() or None,
                "volume_mrp": float(r.get("volume_mrp") or 0) or None,
                "loose_sale": 1 if r.get("loose_sale") else 0,
            })
    if "contributors" in d and frappe.db.table_exists("Book Contributor"):
        from book_marketplace.catalog.author_utils import resolve_or_create_author
        c_rows = _json.loads(d["contributors"]) if isinstance(d["contributors"], str) else (d["contributors"] or [])
        book.set("contributors", [])
        seen_cr = set()
        for idx_c, r in enumerate(c_rows, 1):
            raw_ap = (r.get("author_profile") or r.get("name") or "").strip()
            role = (r.get("role") or "مصنف").strip()
            if not raw_ap:
                continue
            _, ap_name = resolve_or_create_author(raw_ap)
            if not ap_name:
                continue
            if not frappe.db.exists("Contributor Role", role):
                frappe.throw(_("Unknown contributor role: {0}").format(role))
            key_cr = (ap_name, role)
            if key_cr in seen_cr:
                continue
            seen_cr.add(key_cr)
            book.append("contributors", {
                "author_profile": ap_name,
                "role": role,
                "display_order": int(r.get("display_order") or idx_c),
                "note": (r.get("note") or "").strip() or None,
            })
    book.save(ignore_permissions=True)
    return {"name": book.name, "title": book.title, "author": book.author}


ITEM_UNITS = ("", "ml", "litre", "g", "kg", "piece", "dozen", "sheet", "ream", "inch", "cm")
ITEM_STYLES = ("", "Plain", "Fancy", "Premium")


@frappe.whitelist()
def set_item_options(profile_id, book_id, options=None, pack_lines=None):
    """The owner of a non-book item lists its choices: size, colour, style, amount (3 ml ... 100 ml), each with its
    own price and stock, and what a pack holds. The shop's stock of the item is the sum of the options' stock,
    and its listed price is the lowest option price ("from")."""
    import json as _json
    from frappe.utils import cint, flt
    from book_marketplace.auth.api.auth import _assert_profile_owner
    from book_marketplace.stock_management.api import stock as stock_api

    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "catalog.edit")
    book = frappe.get_doc("Book", book_id)
    if not _owns_book(book, profile_id):
        frappe.throw(_("Only the shop that added this item can change its options."), frappe.PermissionError)
    if (book.get("item_type") or "Book") == "Book":
        frappe.throw(_("Options are for items other than books. A book uses volumes and variants."))
    rows = _json.loads(options) if isinstance(options, str) else (options or [])
    lines = _json.loads(pack_lines) if isinstance(pack_lines, str) else (pack_lines or [])
    if len(rows) > 200:
        frappe.throw(_("Too many options (200 at most)."))

    clean, seen = [], set()
    for r in rows:
        size = " ".join(str(r.get("size") or "").split())[:60]
        colour = " ".join(str(r.get("colour") or "").split())[:60]
        style = str(r.get("style") or "").strip()
        unit = str(r.get("unit") or "").strip()
        amount = flt(r.get("amount"))
        price = flt(r.get("price"))
        stock = cint(r.get("stock_qty"))
        if style not in ITEM_STYLES:
            frappe.throw(_("Unknown style: {0}").format(style))
        if unit not in ITEM_UNITS:
            frappe.throw(_("Unknown unit: {0}").format(unit))
        if amount < 0 or price < 0 or stock < 0:
            frappe.throw(_("Amount, price and stock cannot be negative."))
        if not (size or colour or style or amount):
            continue  # an empty row
        if amount and not unit:
            frappe.throw(_("Choose the unit for {0} (ml, g, piece, ...).").format(amount))
        key = (size.lower(), colour.lower(), style, amount, unit)
        if key in seen:
            frappe.throw(_("The same option is written twice: {0}").format(" ".join(x for x in (size, colour, style, f"{amount:g} {unit}" if amount else "") if x)))
        seen.add(key)
        clean.append({"size": size or None, "colour": colour or None, "style": style or None,
                      "amount": amount or None, "unit": unit or None, "price": price or None, "stock_qty": stock})

    pack = []
    for ln in lines:
        name = " ".join(str(ln.get("pack_item") or "").split())[:120]
        if name:
            pack.append({"pack_item": name, "pack_qty": max(cint(ln.get("pack_qty")) or 1, 1)})

    book.set("item_options", clean)
    book.set("pack_lines", pack)
    prices = [r["price"] for r in clean if r["price"]]
    if prices:
        book.set_mrp = min(prices)
    book.save(ignore_permissions=True)

    if clean:
        stock_api.set_own_book_quantity(profile_id, book.name, sum(r["stock_qty"] for r in clean))
    if prices:
        item = frappe.db.get_value("Business Catalog Item", {"business_profile": profile_id, "book": book.name}, "name")
        if item:
            frappe.db.set_value("Business Catalog Item", item, "selling_price", min(prices))
    return {"name": book.name, "options": [o.as_dict() for o in book.item_options],
            "pack_lines": [x.as_dict() for x in book.pack_lines],
            "stock": sum(r["stock_qty"] for r in clean), "from_price": min(prices) if prices else None}


@frappe.whitelist()
def create_own_book(profile_id, title, author, book_type="Single Volume", language="Urdu", isbn=None,
                    set_mrp=None, trade_price=None, binding=None, page_count=None, weight=None, colours=None,
                    categories=None, is_bound=0, is_set=0, volume_count=None, part_count=None, languages=None):
    """Panel entry point for a publisher's new book. Goes through the matching rule (stage 1).
    Response shape kept for the panel: {name, title, status} on success, {error, existing} on refusal."""
    from book_marketplace.catalog.api.matching import add_publisher_book

    res = add_publisher_book(
        profile_id=profile_id, title=title, author=author, book_type=book_type or "Single Volume",
        language=language or "Urdu", isbn=isbn, set_mrp=set_mrp, trade_price=trade_price,
        binding=binding, page_count=page_count, weight=weight, colours=colours,
        categories=categories, is_bound=is_bound, is_set=is_set, volume_count=volume_count, part_count=part_count,
        languages=languages,
    )
    if res.get("status") == "exists":
        return {"error": res.get("message"), "existing": res.get("edition")}
    if res.get("status") == "queued":
        # Shown as a message in the panel; the admin confirms it before it is listed.
        return {"error": res.get("message"), "status": "queued", "decision": res.get("decision")}
    return {"name": res.get("edition"), "title": title.strip(), "status": "created",
            "message": res.get("message")}


# ─── Business Store (public storefront) ───────────────────

@frappe.whitelist(allow_guest=True)
def get_store_by_slug(slug):
    store = frappe.db.get_value(
        "BusinessStore",
        {"slug": slug, "is_published": 1},
        ["name", "business_profile", "store_name", "description", "history", "key_info", "banner_image",
         "contact_phone", "contact_email", "address", "city", "province", "district", "map_link"],
        as_dict=True,
    )
    if not store:
        return None
    profile = frappe.db.get_value(
        "BusinessProfile", store.business_profile,
        ["business_name", "profile_type", "city", "logo", "banner_image",
         "whatsapp", "website", "facebook", "instagram", "youtube", "tiktok"],
        as_dict=True,
    )
    store.business_name = profile.business_name if profile else ""
    # the shop's own social links (WhatsApp, website, Facebook…), shown on its page
    store.social = {k: profile.get(k) for k in ("whatsapp", "website", "facebook", "instagram", "youtube", "tiktok")
                    if profile and profile.get(k)}
    store.profile_type = profile.profile_type if profile else ""
    # The business profile's logo and banner (uploaded in the business panel) show on the shop page.
    store.logo = (profile.logo if profile else "") or ""
    from book_marketplace.auth.api.shop_settings import shop_status
    store.open_status = shop_status(store.business_profile)
    store.banner_image = (profile.banner_image if profile else "") or store.banner_image or ""
    items = _store_items(store.business_profile, store.profile_type)
    store_rows = _catalog_rows(store, items)
    catalog = _same_name_merge(store_rows)
    store.catalog = catalog
    store.catalog_count = len(catalog)
    return store


def _catalog_rows(store, items):
    if not items:
        return []
    book_ids = list({it.book for it in items if it.book})
    books_by_id = {}
    if book_ids:
        for b in frappe.get_all(
            "Book",
            filters={"name": ["in", book_ids]},
            fields=[
                "name", "title", "title_ur", "title_en", "subtitle", "author", "book_type", "set_mrp",
                "language", "binding", "genre", "religious_segment", "introduction", "description",
                "cover_image", "item_world", "item_type", "edition",
                "page_count", "weight", "colours", "dimensions",
                "publisher", "own_discount", "discount_percent", "is_discontinued", "owner_profile", "availability",
            ],
            limit_page_length=0,
        ):
            books_by_id[b.name] = b

    avail_qty = {}
    tracked_books = set()
    cats_by_book = {}
    variants_map = {}
    pub_attr_vkeys = set()

    if book_ids:
        for r in frappe.db.sql(
            "SELECT book, SUM(quantity) FROM `tabStockLedger` WHERE business_profile=%s AND state='Available' AND book IN %s GROUP BY book",
            (store.business_profile, tuple(book_ids)),
        ):
            avail_qty[r[0]] = r[1] or 0
        tracked_books = set(frappe.db.sql_list(
            "SELECT DISTINCT book FROM `tabStockLedger` WHERE business_profile=%s AND book IN %s",
            (store.business_profile, tuple(book_ids)),
        ))
        for r in frappe.db.sql(
            "SELECT parent, category FROM `tabBookClassification` WHERE parenttype='Book' AND parent IN %s",
            (tuple(book_ids),),
        ):
            cats_by_book.setdefault(r[0], []).append(r[1])

    v_names = list({it.variant_name for it in items if it.get("variant_name")})
    if book_ids and v_names:
        for r in frappe.db.sql(
            "SELECT parent, variant_name, variant_key, variant_name_urdu FROM `tabBookVariant` WHERE parent IN %s AND variant_name IN %s",
            (tuple(book_ids), tuple(v_names)),
            as_dict=True,
        ):
            variants_map[(r.parent, r.variant_name)] = r
        vkeys = list({r.variant_key for r in variants_map.values() if r.variant_key})
        if vkeys and store.get("business_name"):
            for r in frappe.db.sql(
                "SELECT parent, variant_key FROM `tabBook Variant Attribute` WHERE parent IN %s AND variant_key IN %s AND attribute='ناشر' AND attribute_value=%s",
                (tuple(book_ids), tuple(vkeys), store.business_name),
            ):
                pub_attr_vkeys.add((r[0], r[1]))

    pub_set = {b.publisher for b in books_by_id.values() if b.publisher and b.publisher != store.business_profile}
    pub_prices = {}
    if pub_set and book_ids:
        for r in frappe.db.sql(
            "SELECT book, business_profile, selling_price FROM `tabBusiness Catalog Item` "
            "WHERE book IN %(books)s AND business_profile IN %(profiles)s",
            {"books": tuple(book_ids), "profiles": tuple(pub_set)},
            as_dict=True,
        ):
            pub_prices.setdefault((r.business_profile, r.book), r.selling_price)

    catalog, cache = [], {}
    for item in items:
        book = books_by_id.get(item.book)
        stock = avail_qty.get(item.book)
        is_own = bool(book) and book.publisher == store.business_profile
        own_variant = False
        v_row = variants_map.get((item.book, item.get("variant_name"))) if item.get("variant_name") else None
        if not is_own and book and item.get("variant_name"):
            vkey = v_row.variant_key if v_row else None
            own_variant = bool(vkey) and (item.book, vkey) in pub_attr_vkeys
            is_own = own_variant
        if not is_own and book and not book.publisher and store.profile_type == "Publisher":
            own_variant = is_own = True
        tracked = True
        if is_own:
            tracked = item.book in tracked_books
        stock = None if not tracked else (stock or 0)
        if stock is not None:
            from book_marketplace.stock_management.stock_privacy import public_qty
            stock = public_qty(store.business_profile, stock)
        pub_avail = (book.availability if book else None) or "Available"
        if is_own:
            disc_of = frappe._dict(publisher=store.business_profile) if own_variant else book
            pv = price_view(item.selling_price or book.set_mrp, item.discount_percent or publisher_discount(book=disc_of, _cache=cache))
        else:
            general = shop_general_price(store.business_profile, book.publisher if book else None,
                                         book.set_mrp if book else None, item.selling_price, item.book, _prices=pub_prices)
            pv = price_view(general, item.discount_percent)
        variant_title = v_row.variant_name_urdu if v_row else None
        q_lines = ""
        if book:
            _ltxt = f"{variant_title or ''} {book.title or ''} {book.title_en or ''} {book.edition or ''} {(book.description or '')[:500]}"
            _lm = re.search(r"\b(9|11|12|13|15|16|18)\s*[-–]?\s*(?:سطری|سطر|لائن|lines?)\b", _ltxt, re.I)
            if _lm:
                q_lines = _lm.group(1)
        catalog.append({
            "advertised": bool(item.get("is_advertised")),
            "cover_image": (book.cover_image or "") if book else "",
            "item_world": (getattr(book, "item_world", None) or "کتاب") if book else "کتاب",
            "item_type": (getattr(book, "item_type", None) or "Book") if book else "Book",
            "edition": (book.edition or "") if book else "",
            "quran_lines": q_lines,
            "item_name": item.name,
            "book_id": item.book,
            "title": variant_title or (book.title if book else ""),
            "title_ur": (book.title_ur or "") if book else "",
            "title_en": (book.title_en or "") if book else "",
            "item_title": book.title if book else "",
            "variant_name": item.get("variant_name") or "",
            "variant_title": variant_title or "",
            "article_code": item.get("article_code") or "",
            "subtitle": book.subtitle if book else "",
            "author": book.author if book else "",
            "publisher": book.publisher if book else "",
            "is_discontinued": frappe.utils.cint(book.is_discontinued) if book else 0,
            "owner_profile": book.owner_profile if book else "",
            "book_type": book.book_type if book else "",
            "mrp": book.set_mrp if book else None,
            "selling_price": pv["net_price"],
            "list_price": pv["list_price"],
            "discount_percent": pv["discount_percent"],
            "language": book.language if book else "",
            "binding": book.binding if book else "",
            "publisher_availability": pub_avail,
            "page_count": book.page_count if book else None,
            "weight": book.weight if book else None,
            "colours": book.colours if book else "",
            "genre": book.genre if book else "",
            "religious_segment": book.religious_segment if book else "",
            "introduction": book.introduction if book else "",
            "stock": stock,
            "categories": cats_by_book.get(item.book, []) if book else [],
        })
    return catalog

def _store_items(profile_name, profile_type):
    """Active catalog rows for a store. A publisher's own visible books are added too,
    with no selling price, so the store shows MRP for them."""
    items = list(frappe.get_all(
        "Business Catalog Item",
        filters={"business_profile": profile_name, "is_active": 1},
        fields=["name", "book", "selling_price", "discount_percent", "is_advertised", "variant_name", "article_code"],
        order_by="modified desc",
    ))
    # advertised books first; the order inside each group stays the same (newest changed first)
    items.sort(key=lambda i: not i.get("is_advertised"))
    return items


def _name_key(title):
    """The name a book is listed under: its title with spaces and Arabic letter forms normalised.
    Books with the same name from one publisher are one entry on the store page."""
    t = re.sub(r"\s+", " ", title or "").strip()
    for a, b in (("ۂ", "ہ"), ("ۃ", "ہ"), ("ة", "ہ"), ("ي", "ی"), ("ك", "ک")):
        t = t.replace(a, b)
    return t or None


def _merge_key(row):
    """Offers with their own article code stay separate: each article is one entry in the store."""
    if row.get("article_code"):
        return ("article", row["item_name"])
    return _name_key(row.get("item_title")) or row["item_name"]


def _same_name_merge(rows):
    """One entry per name: all rows (offers) with the same name become one entry, in the store's own order.
    Several editions of one book (variants) and several books with one name both collapse into it.
    same_name_count = how many different books the entry holds; the book page lists them."""
    members = {}
    for row in rows:
        members.setdefault(_merge_key(row), []).append(row)
    out, done = [], set()
    for row in rows:
        key = _merge_key(row)
        if key in done:
            continue
        done.add(key)
        group = members[key]
        row["same_name_count"] = len({g["book_id"] for g in group})
        if len(group) > 1:
            # the name stands for the group: the book's own title and the lowest price among its editions
            row.update(title=row.get("item_title") or row["title"], variant_title="", variant_name="", article_code="")
            prices = [g["selling_price"] for g in group if g.get("selling_price")]
            row["selling_price"] = min(prices) if prices else row["selling_price"]
        out.append(row)
    return out


@frappe.whitelist(allow_guest=True)
def get_store_by_profile(profile_id):
    store = frappe.db.get_value(
        "BusinessStore",
        {"business_profile": profile_id, "is_published": 1},
        ["name", "slug", "store_name", "description"],
        as_dict=True,
    )
    if not store:
        return None
    store.url = f"/store/{store.slug}"
    return store


@frappe.whitelist()
def create_or_update_store(profile_id, store_name, slug, description=None, contact_phone=None, contact_email=None, address=None, city=None, is_published=None, history=None, key_info=None, province=None, district=None, map_link=None):
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "settings.manage")
    existing = frappe.db.get_value("BusinessStore", {"business_profile": profile_id}, "name")
    if existing:
        doc = frappe.get_doc("BusinessStore", existing)
    else:
        doc = frappe.get_doc({"doctype": "BusinessStore", "business_profile": profile_id})
    slug = (slug or "").strip()
    if not slug:
        frappe.throw(_("Handle is required."))
    if frappe.db.get_value("BusinessStore", {"slug": slug, "name": ["!=", doc.name or "__new__"]}, "name"):
        frappe.throw(_("This handle is already used by another store. Choose another."))
    doc.store_name = store_name
    doc.slug = slug
    doc.description = description
    doc.history = history
    doc.key_info = key_info
    doc.contact_phone = contact_phone
    doc.contact_email = contact_email
    doc.address = address
    doc.city = city
    doc.province = province or doc.get("province")
    doc.district = district or doc.get("district")
    doc.map_link = map_link if map_link is not None else doc.get("map_link")
    if is_published is not None:
        doc.is_published = is_published
    doc.save()
    return {"name": doc.name, "slug": doc.slug, "store_url": f"/store/{doc.slug}"}


@frappe.whitelist()
def get_my_store(profile_id):
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.view")
    store = frappe.db.get_value(
        "BusinessStore",
        {"business_profile": profile_id},
        ["name", "store_name", "slug", "description", "contact_phone", "contact_email",
         "address", "city", "is_published"],
        as_dict=True,
    )
    return store


# ─── Marketplace (find stores) ────────────────────────────

@frappe.whitelist(allow_guest=True)
def search_stores(text=None, city=None, profile_type=None, limit=1000, offset=0):
    """Published stores, filtered by city (exact name), type and text. Publishers first, then by name."""
    filters = {"is_published": 1}
    if city:
        filters["city"] = city
    stores = frappe.get_all(
        "BusinessStore", filters=filters,
        fields=["name", "store_name", "slug", "description", "city", "province", "district", "business_profile"],
        limit_page_length=1000,
    )
    out = []
    # Arabic and Urdu spelling find the same shop: الفكر = الفکر, مكتبة = مکتبہ
    needle = _normalize_search_text(text).lower()
    for s in stores:
        profile = frappe.db.get_value("BusinessProfile", s.business_profile, ["business_name", "business_name_local", "profile_type", "website"], as_dict=True)
        s.business_name = profile.business_name if profile else ""
        s.profile_type = profile.profile_type if profile else ""
        s.store_url = f"/store/{s.slug}"
        s.province_name = frappe.db.get_value("Pakistan Location", s.province, "location_name") if s.province else ""
        if profile_type and s.profile_type != profile_type:
            continue
        if needle and not any(needle in _normalize_search_text(v).lower() for v in (
                s.store_name, s.business_name, s.slug, profile and profile.business_name_local, profile and profile.website)):
            continue
        # Card details: the shop's logo, its book count and contact details (same count as the shop page).
        s.logo = frappe.db.get_value("BusinessProfile", s.business_profile, "logo") or ""
        s.catalog_count = len(_store_items(s.business_profile, s.profile_type))
        # a business that advertises its whole store (ad option Store) is shown first, with the label
        s.advertised = frappe.db.get_value("BusinessProfile", s.business_profile, "ad_option") == "Store"
        contact = frappe.db.get_value("BusinessStore", s.name, ["contact_phone", "contact_email", "address", "map_link"], as_dict=True) or {}
        s.contact_phone = contact.get("contact_phone") or ""
        s.contact_email = contact.get("contact_email") or ""
        s.address = contact.get("address") or ""
        out.append(s)
    out.sort(key=lambda x: (not x.advertised, x.profile_type != "Publisher", x.store_name or ""))
    start = int(offset or 0)
    return out[start:start + int(limit)] if int(limit or 0) > 0 else out[start:]


@frappe.whitelist(allow_guest=True)
def store_cities():
    """Cities that have at least one published store, with the store count."""
    rows = frappe.db.sql(
        "select city, count(*) c from `tabBusinessStore` where is_published=1 and ifnull(city,'')!='' group by city order by city",
        as_dict=True,
    )
    return [{"city": r.city, "stores": r.c} for r in rows]


@frappe.whitelist(allow_guest=True)
def get_filters(world=None, text=None, facet=None):
    cats = frappe.get_all(
        "Book Category", filters={"category_type": "Subject", "section": ["is", "set"]},
        fields=["name", "category_name", "parent_book_category"], order_by="category_name asc",
        limit_page_length=0,
    )
    subjects = [{"name": c.name, "subject_name": c.category_name, "parent_subject": c.parent_book_category} for c in cats]
    languages = frappe.get_all("Book", fields=["language"], distinct=1)
    conds = ["b.global_visibility = 1"]
    params = []
    if world:
        conds.append("b.item_world = %s")
        params.append(world)
    if facet:
        from book_marketplace.catalog.api.book_facts import books_for_facet
        fb = books_for_facet(facet)
        if fb is not None:
            if not fb:
                return {
                    "subjects": subjects,
                    "languages": [l.language for l in languages if l.language],
                    "publishers": [],
                }
            conds.append(f"b.name IN ({','.join(['%s']*len(fb))})")
            params.extend(list(fb))
    if text and text.strip():
        like = f"%{text.strip()}%"
        conds.append("""(b.title LIKE %s OR b.title_en LIKE %s OR b.author LIKE %s OR b.name LIKE %s
            OR EXISTS (SELECT 1 FROM `tabBookVariant` bv WHERE bv.parent = b.name AND (bv.variant_name LIKE %s OR bv.variant_name_urdu LIKE %s)))""")
        params.extend([like, like, like, like, like, like])
    where_sql = " and ".join(conds)
    pubs = frappe.db.sql(
        f"""select p.name, p.business_name,
               GREATEST(count(distinct b.name), coalesce(sum(case when vc.cnt > 0 then vc.cnt else 1 end), count(*))) as books
            from tabBook b
            join tabBusinessProfile p on p.name = b.publisher
            left join (select parent, count(*) as cnt from tabBookVariant group by parent) vc on vc.parent = b.name
            where {where_sql}
            group by p.name, p.business_name
            order by books desc""", tuple(params), as_dict=True)
    return {
        "subjects": subjects,
        "languages": [l.language for l in languages if l.language],
        "publishers": [{"name": r.name, "label": r.business_name or r.name, "books": r.books} for r in pubs],
    }


# ─── Public offers: one book, many sellers ────────────────

_SEARCH_HARAKAT = re.compile(r"[\u064b-\u065f\u0670\u0640]")
_QURAN_QUERY_TERMS = (
    "القرآن الکریم", "القران الکریم", "القراں الکریم", "القرآن", "القران", "القراں",
    "قرآن کریم", "قران کریم", "قرآن مجید", "قران مجید", "قرآن پاک", "قران پاک",
    "قرآن", "قران", "قراں", "مصحف",
    "al-quran al-kareem", "al quran al kareem", "al-quran", "al quran",
    "holy quran", "quran", "quraan", "qur'an", "mushaf",
)
_QURAN_BILINGUAL_SEEDS = ["قرآن", "قران", "القرآن", "مصحف", "quran", "quraan", "mushaf"]
_BILINGUAL_SYNONYM_GROUPS = (
    ({"سپارہ", "سپارے", "پارہ", "پارے", "separah", "separa", "para", "paras"}, ["سپارہ", "پارہ", "separah", "para"]),
    ({"پنج سورہ", "پنج سورۃ", "panj surah", "punj surah"}, ["پنج سورہ", "panj surah", "punj surah"]),
    ({"سورہ یسین", "سورہ یٰسین", "یسین", "یٰسین", "surah yaseen", "yaseen", "yasin"}, ["یسین", "یٰسین", "yaseen", "yasin"]),
    ({"نورانی قاعدہ", "noorani qaida", "noorani qaidah"}, ["نورانی قاعدہ", "noorani qaid"]),
)


def _normalize_search_text(text):
    t = _SEARCH_HARAKAT.sub("", (text or "").strip())
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ٱ", "ا"), ("ة", "ہ"), ("ۃ", "ہ"), ("ۂ", "ہ"), ("ي", "ی"), ("ى", "ی"), ("ك", "ک")):
        t = t.replace(a, b)
    t = re.sub(r"قراں", "قران", t)
    return re.sub(r"\s+", " ", t).strip()


def _bilingual_search_terms(text):
    raw = " ".join((text or "").split())
    norm = _normalize_search_text(raw)
    low = norm.lower()
    terms = []
    for cand in (raw, norm):
        if cand and cand not in terms:
            terms.append(cand)
    is_quran_query = any(q == low or (len(low) >= 4 and q in low) or (len(q) >= 4 and low in q and ("قر" in low or "qur" in low or "mushaf" in low or "مصحف" in low)) for q in _QURAN_QUERY_TERMS)
    if is_quran_query:
        for t in _QURAN_BILINGUAL_SEEDS:
            if t not in terms:
                terms.append(t)
    for triggers, group_terms in _BILINGUAL_SYNONYM_GROUPS:
        if any(tr in low or low == tr for tr in triggers):
            for t in group_terms:
                if t not in terms:
                    terms.append(t)
    return terms, is_quran_query


def _offer_text_filter(text):
    terms, is_quran_query = _bilingual_search_terms(text)
    clauses = []
    for t in terms:
        like_v = f"%{t}%"
        for field in ("title", "title_ur", "title_en", "author", "author_en"):
            clauses.append(["Book", field, "like", like_v])
    if is_quran_query and frappe.db.has_column("Book", "item_world"):
        clauses.append(["Book", "item_world", "=", "قرآن کریم"])
    return clauses


@frappe.whitelist(allow_guest=True)
def list_authors(text=None, limit=400, role=None):
    """Authors of visible books, most books first, grouped by canonical AuthorProfile and searchable by aliases."""
    from book_marketplace.catalog.author_utils import normalize_author_key, roles_conflict

    limit = min(int(limit or 400), 1000)
    canon_expr = "COALESCE(NULLIF(author_profile, ''), author)"
    where = f"global_visibility = 1 and {canon_expr} not in ('', '—', '-', '--', '---')"
    params = {"limit": limit}
    if text and text.strip():
        q = " ".join(text.strip().split())
        norm_q = normalize_author_key(q)
        matched_canons = set()
        if frappe.db.table_exists("Author Alias"):
            for r in frappe.db.sql(
                "SELECT parent FROM `tabAuthor Alias` WHERE alias_name LIKE %s",
                (f"%{q}%",),
            ):
                if not roles_conflict(q, r[0]):
                    matched_canons.add(r[0])
            if norm_q:
                for r in frappe.db.sql(
                    "SELECT parent FROM `tabAuthor Alias` WHERE norm_key LIKE %s",
                    (f"%{norm_q}%",),
                ):
                    if not roles_conflict(q, r[0]):
                        matched_canons.add(r[0])
        if norm_q:
            for r in frappe.db.sql(
                "SELECT name FROM tabAuthorProfile WHERE norm_key LIKE %s",
                (f"%{norm_q}%",),
            ):
                if not roles_conflict(q, r[0]):
                    matched_canons.add(r[0])
        params["text"] = f"%{q}%"
        if matched_canons:
            params["matched_canons"] = tuple(matched_canons)
            where += f" and ({canon_expr} like %(text)s or {canon_expr} in %(matched_canons)s)"
        else:
            where += f" and {canon_expr} like %(text)s"
    if role and role.strip():
        from book_marketplace.catalog.contributor_roles import descendant_roles
        roles_list = descendant_roles(role.strip()) or [role.strip()]
        role_canons = set()
        if frappe.db.table_exists("Book Contributor"):
            role_canons |= set(frappe.db.sql_list(
                """SELECT DISTINCT bc.author_profile
                   FROM `tabBook Contributor` bc
                   INNER JOIN tabBook b ON b.name = bc.parent
                   WHERE b.global_visibility = 1 AND bc.role IN %s""",
                (tuple(roles_list),),
            ))
        if any(r in ("مصنف", "تالیف", "تصنیف و تالیف") for r in roles_list):
            role_canons |= set(frappe.db.sql_list(
                f"SELECT DISTINCT {canon_expr} FROM tabBook WHERE {where} AND ifnull(sharh_of, '') = ''",
                params,
            ))
        if any(r in ("شارح", "شرح و تفسیر") for r in roles_list):
            role_canons |= set(frappe.db.sql_list(
                f"SELECT DISTINCT {canon_expr} FROM tabBook WHERE {where} AND ifnull(sharh_of, '') != ''",
                params,
            ))
        if not role_canons:
            return []
        params["role_canons"] = tuple(role_canons)
        where += f" and {canon_expr} in %(role_canons)s"
    rows = frappe.db.sql(
        f"select {canon_expr} as canon, count(*) c from tabBook where {where} group by canon order by c desc, canon asc limit %(limit)s",
        params, as_dict=True,
    )
    return [{"name": r.canon, "books": r.c} for r in rows]


def _offers_full(text=None, subject=None, book_type=None, language=None, city=None, limit=24, offset=0, category=None, department=None, binding=None, form=None, author=None, with_commentaries=0, include_unlisted=0, publisher=None, facet=None, world=None):
    """Each book once, with every published seller that stocks it.

    Sellers in `city` come first, and books that have a seller in `city`
    are listed before the rest. Books with no published seller are skipped.
    """
    limit = min(int(limit or 24), 400)
    offset = int(offset or 0)
    city = (city or "").strip()
    with_commentaries = str(with_commentaries) in ("1", "true", "True")
    include_unlisted = str(include_unlisted) in ("1", "true", "True")

    book_filters = {"global_visibility": 1}
    if author:
        from book_marketplace.catalog.author_utils import author_book_names
        author_books = author_book_names(author)
        if not author_books:
            return []
        book_filters["name"] = ["in", author_books]
    if publisher:
        book_filters["publisher"] = publisher
    if book_type:
        book_filters["book_type"] = book_type
    if binding:
        book_filters["binding"] = binding
    if language:
        lang_books = set(frappe.get_all("BookLanguage", filters={"language": language, "parenttype": "Book"}, pluck="parent", limit_page_length=0))
        lang_books |= set(frappe.get_all("Book", filters={"language": language}, pluck="name", limit_page_length=0))
        if not lang_books:
            return []
        book_filters["name"] = ["in", list(lang_books)]
    if world and frappe.db.has_column("Book", "item_world"):
        book_filters["item_world"] = world
    if facet:
        # one shared fact of the book page (edition attribute, work, expression, translator): only its books
        from book_marketplace.catalog.api.book_facts import books_for_facet
        facet_books = books_for_facet(facet)
        if facet_books is not None:
            existing = book_filters.get("name")
            if existing:
                facet_books = [n for n in facet_books if n in existing[1]]
            if not facet_books:
                return []
            book_filters["name"] = ["in", list(facet_books)]
    or_filters = None
    if text:
        or_filters = _offer_text_filter(text)

    from book_marketplace.catalog.api.classification import book_names_for_categories, descendants

    sharh_pairs = None
    if with_commentaries and any((subject, category, department, form)):
        sharh_pairs = frappe.db.sql(
            "select name, sharh_of from tabBook where ifnull(sharh_of, '') != ''",
            as_dict=True,
        )

    for picked in (subject, category, department, form):
        if picked:
            picked_books = book_names_for_categories([picked])
            if with_commentaries and picked_books and sharh_pairs:
                # a commentary (شرح) shows with its text, so it takes the text's darja and department
                picked_set = set(picked_books)
                extra = {r.name for r in sharh_pairs if r.sharh_of in picked_set}
                if extra and frappe.db.get_value("Book Category", picked, "category_type") == "Department":
                    # a commentary with a darja of its own elsewhere belongs to that darja, not to this one
                    inside = descendants([picked])
                    own_elsewhere = {r.parent for r in frappe.db.sql(
                        """select c.parent from tabBookClassification c join `tabBook Category` k on k.name = c.category
                           where c.parent in %(b)s and k.category_type = 'Department' and k.is_group = 0
                           and c.category not in %(inside)s""", {"b": tuple(extra), "inside": tuple(inside)}, as_dict=True)}
                    extra -= own_elsewhere
                picked_books = list(picked_set | extra)
            if not picked_books:
                return []
            existing = book_filters.get("name")
            if existing:
                existing_set = set(existing[1])
                picked_books = [n for n in picked_books if n in existing_set]
                if not picked_books:
                    return []
            book_filters["name"] = ["in", picked_books]

    large_name_set = None
    if isinstance(book_filters.get("name"), list) and book_filters["name"][0] == "in" and len(book_filters["name"][1]) > 1500:
        # Large SQL IN (...) lists (e.g. 16k+ subject books) stall MariaDB & PyMySQL; filter in Python in ~3ms.
        large_name_set = set(book_filters.pop("name")[1])

    books = frappe.get_all(
        "Book",
        filters=book_filters,
        or_filters=or_filters,
        fields=["name", "title", "title_ur", "title_en", "subtitle", "author", "author_en", "book_type", "language",
                "set_mrp", "cover_image", "primary_category", "genre", "religious_segment", "publisher", "page_count", "publication_year", "edition", "article_number", "size", "dimensions", "binding",
                "own_discount", "discount_percent", "is_discontinued", "sharh_of"],
        order_by="modified desc",
        limit_page_length=0,
    )
    if large_name_set is not None:
        books = [b for b in books if b.name in large_name_set]
    if text and text.strip():
        # a publisher's own title for its variant, or its article number, finds the item too
        q = text.strip()
        extra = set(frappe.db.sql_list(
            "select distinct parent from tabBookVariant where variant_name_urdu like %s or variant_name like %s",
            (f"%{q}%", f"%{q}%")))
        extra |= set(frappe.db.sql_list(
            "select distinct name from `tabBook` where article_number like %s", (f"%{q}%",)))
        extra |= set(frappe.db.sql_list(
            "select distinct book from `tabBusiness Catalog Item` where article_code like %s and is_active=1", (f"%{q}%",)))
        extra -= {b.name for b in books}
        if extra:
            more_filters = {k: v for k, v in book_filters.items() if k != "name"}
            allowed = extra
            if "name" in book_filters and isinstance(book_filters["name"], list) and book_filters["name"][0] == "in":
                allowed = extra & set(book_filters["name"][1])
            if allowed:
                more_filters["name"] = ["in", list(allowed)]
                books = list(books) + frappe.get_all(
                    "Book", filters=more_filters,
                    fields=["name", "title", "title_ur", "title_en", "subtitle", "author", "author_en", "book_type", "language",
                            "set_mrp", "cover_image", "primary_category", "genre", "religious_segment", "publisher", "page_count", "publication_year", "edition", "article_number", "size", "dimensions", "binding",
                            "own_discount", "discount_percent", "is_discontinued", "sharh_of"],
                    limit_page_length=0)
    if with_commentaries and books:
        # the text of each commentary found joins too (even with no shop), so the commentary shows under it
        have = [b.name for b in books]
        missing_texts = list({b.sharh_of for b in books if b.get("sharh_of")} - set(have))
        if missing_texts:
            books = list(books) + frappe.get_all(
                "Book", filters={"name": ["in", missing_texts], "global_visibility": 1},
                fields=["name", "title", "title_ur", "title_en", "subtitle", "author", "author_en", "book_type", "language",
                        "set_mrp", "cover_image", "primary_category", "genre", "religious_segment", "publisher", "page_count", "publication_year", "edition", "article_number", "size", "dimensions", "binding",
                        "own_discount", "discount_percent", "is_discontinued", "sharh_of"])
        # commentaries of the books found join the results; the store shows them under their text
        # Fetch the small set of visible commentaries once instead of passing 28k+ names in SQL IN / NOT IN.
        have_set = {b.name for b in books}
        skip = set()
        if department:
            # a commentary with a darja of its own elsewhere belongs to that darja, not to this department view
            inside = tuple(descendants([department]))
            dept_rows = frappe.db.sql(
                """select c.parent, bk.sharh_of from tabBookClassification c
                   join `tabBook Category` k on k.name = c.category
                   join tabBook bk on bk.name = c.parent
                   where bk.global_visibility = 1 and ifnull(bk.sharh_of, '') != ''
                   and k.category_type = 'Department' and k.is_group = 0
                   and c.category not in %(inside)s""",
                {"inside": inside}, as_dict=True,
            )
            skip = {r.parent for r in dept_rows if r.sharh_of in have_set}
        all_commentaries = frappe.get_all(
            "Book",
            filters={"sharh_of": ["is", "set"], "global_visibility": 1},
            fields=["name", "title", "title_ur", "title_en", "subtitle", "author", "author_en", "book_type", "language",
                    "set_mrp", "cover_image", "primary_category", "genre", "religious_segment", "publisher", "page_count", "publication_year", "edition", "article_number", "size", "dimensions", "binding",
                    "own_discount", "discount_percent", "is_discontinued", "sharh_of"],
            limit_page_length=0,
        )
        added = [c for c in all_commentaries if c.sharh_of in have_set and c.name not in have_set and c.name not in skip]
        books = list(books) + added[:500]
    if not books:
        return []

    book_names = [b.name for b in books]
    book_name_set = set(book_names)
    if not book_names:
        items = []
    elif len(book_names) > 1500:
        all_active = frappe.db.sql(
            "select book, business_profile, selling_price, discount_percent, article_code, variant_name from `tabBusiness Catalog Item` where is_active = 1",
            as_dict=True,
        )
        items = [it for it in all_active if it.book in book_name_set]
    else:
        items = frappe.db.sql(
            "select book, business_profile, selling_price, discount_percent, article_code, variant_name from `tabBusiness Catalog Item` "
            "where is_active = 1 and book in %(books)s", {"books": tuple(book_names)}, as_dict=True)
    if facet:
        # an edition attribute: only the offers of the editions (variants) that carry it
        from book_marketplace.catalog.api.book_facts import variants_for_facet
        allowed = variants_for_facet(facet)
        if allowed is not None:
            items = [it for it in items if (it.variant_name or "") in allowed.get(it.book, ())
                     or (not frappe.db.exists("BookVariant", {"parent": it.book}) and it.book in allowed)]
    book_mrp = {b.name: b.set_mrp for b in books}
    book_by_name = {b.name: b for b in books}
    disc_cache = {}
    # every publisher's own list price for these books, in one query (was one query per shop row)
    pub_set = {b.publisher for b in books if b.publisher}
    pub_prices = {}
    if pub_set and book_names:
        if len(book_names) > 1500:
            for r in frappe.db.sql(
                    "select book, business_profile, selling_price from `tabBusiness Catalog Item` "
                    "where business_profile in %(profiles)s",
                    {"profiles": tuple(pub_set)}, as_dict=True):
                if r.book in book_name_set:
                    pub_prices.setdefault((r.business_profile, r.book), r.selling_price)
        else:
            for r in frappe.db.sql(
                    "select book, business_profile, selling_price from `tabBusiness Catalog Item` "
                    "where book in %(books)s and business_profile in %(profiles)s",
                    {"books": tuple(book_names), "profiles": tuple(pub_set)}, as_dict=True):
                pub_prices.setdefault((r.business_profile, r.book), r.selling_price)
    profiles = list({i.business_profile for i in items})
    stores = frappe.get_all(
        "BusinessStore",
        filters={"business_profile": ["in", profiles], "is_published": 1},
        fields=["business_profile", "slug", "store_name", "city"],
    ) if profiles else []
    store_by_profile = {s.business_profile: s for s in stores}
    profile_rows = frappe.get_all(
        "BusinessProfile",
        filters={"name": ["in", list(store_by_profile)]} if store_by_profile else {"name": ""},
        fields=["name", "business_name", "city", "profile_type"],
    )
    profile_by_name = {p.name: p for p in profile_rows}

    stock = {}
    if book_names:
        if len(book_names) > 1500:
            for r in frappe.db.sql(
                "select business_profile, book, sum(quantity) from `tabStockLedger` "
                "where state = 'Available' group by business_profile, book"
            ):
                if r[1] in book_name_set:
                    stock[(r[0], r[1])] = int(r[2] or 0)
        else:
            for r in frappe.db.sql(
                "select business_profile, book, sum(quantity) from `tabStockLedger` "
                "where state = 'Available' and book in %(books)s group by business_profile, book",
                {"books": book_names},
            ):
                stock[(r[0], r[1])] = int(r[2] or 0)

    offers_by_book = {}
    for item in items:
        store = store_by_profile.get(item.business_profile)
        if not store:
            continue
        profile = profile_by_name.get(item.business_profile)
        seller_city = store.city or (profile.city if profile else "") or ""
        book_row = book_by_name[item.book]
        general = shop_general_price(item.business_profile, book_row.publisher, book_mrp.get(item.book), item.selling_price, item.book, _prices=pub_prices)
        if item.business_profile == book_row.publisher:
            pv = price_view(item.selling_price or book_mrp.get(item.book),
                            item.discount_percent or publisher_discount(book=book_row, _cache=disc_cache))
        else:
            pv = price_view(general, item.discount_percent)
        offers_by_book.setdefault(item.book, []).append({
            "in_stock": stock.get((item.business_profile, item.book), 0) > 0,
            "business_profile": item.business_profile,
            "business_name": profile.business_name if profile else store.store_name,
            "store_name": store.store_name,
            "slug": store.slug,
            "profile_type": profile.profile_type if profile else "",
            "city": seller_city,
            "selling_price": pv["net_price"],
            "list_price": pv["list_price"],
            "discount_percent": pv["discount_percent"],
            "in_city": bool(city) and seller_city.strip().lower() == city.lower(),
            "article_code": item.article_code or "",
            "variant_name": item.variant_name or "",
        })

    # a text with no shop still shows when one of its commentaries is listed, so the group has a head
    texts_of_listed = {b.sharh_of for b in books if b.get("sharh_of") and offers_by_book.get(b.name)}
    result = []
    for book in books:
        sellers = offers_by_book.get(book.name)
        if not sellers:
            if not include_unlisted and not (with_commentaries and book.name in texts_of_listed):
                continue
            # syllabus view: the book is shown even if no shop lists it yet
            result.append({**book, "in_stock": False, "sellers": [], "seller_count": 0, "in_city_count": 0,
                           "min_price": None, "unlisted": True})
            continue
        sellers.sort(key=lambda s: (not s["in_city"], s["selling_price"] is None, s["selling_price"] or 0))
        # each publisher's own article (on a shared BookVariant, unattributed book, or sold by the publisher itself)
        own_articles = [
            s for s in sellers
            if s.get("article_code") and (s.get("variant_name") or not book.publisher or s["business_profile"] == book.publisher)
        ]
        own_ids = {id(s) for s in own_articles}
        for s in own_articles:
            result.append({**book,
                "title": f"{book.title}: {s['variant_name']}" if s.get("variant_name") else book.title,
                "publisher": s["business_profile"],
                "in_stock": s["in_stock"], "sellers": [s], "seller_count": 1,
                "in_city_count": 1 if s["in_city"] else 0,
                "min_price": s["selling_price"], "article_code": s["article_code"],
                "variant_name": s.get("variant_name") or ""})
        sellers = [s for s in sellers if id(s) not in own_ids]
        if not sellers:
            continue
        prices = [s["selling_price"] for s in sellers if s["selling_price"] is not None]
        result.append({
            **book,
            "in_stock": any(x["in_stock"] for x in sellers),
            "sellers": sellers,
            "seller_count": len(sellers),
            "in_city_count": sum(1 for s in sellers if s["in_city"]),
            "min_price": min(prices) if prices else None,
        })

    if city:
        result.sort(key=lambda b: b["in_city_count"] == 0)
    if include_unlisted:
        result.sort(key=lambda b: bool(b.get("unlisted")))

    return result


def _offers_fingerprint():
    """Changes whenever a book, offer, store, profile or stock row changes (one cheap query)."""
    row = frappe.db.sql("""select
        (select count(*) from `tabBusiness Catalog Item`), (select max(modified) from `tabBusiness Catalog Item`),
        (select count(*) from tabBook), (select max(modified) from tabBook),
        (select count(*) from tabBusinessStore), (select max(modified) from tabBusinessStore),
        (select max(modified) from tabBusinessProfile),
        (select count(*) from `tabBookClassification`), (select max(modified) from `tabBookClassification`),
        (select count(*) from tabBook where ifnull(sharh_of, "") != ""),
        (select count(*) from tabStockLedger), (select max(modified) from tabStockLedger)""")
    return hashlib.md5(str(row).encode()).hexdigest()


@frappe.whitelist(allow_guest=True)
def search_offers(text=None, subject=None, book_type=None, language=None, city=None, limit=24, offset=0, category=None, department=None, binding=None, form=None, author=None, with_commentaries=0, include_unlisted=0, publisher=None, facet=None, world=None):
    """Each book once, with every published seller that stocks it (see _offers_full).

    The full ordered list is cached until any book, offer, store, profile or stock row changes,
    so a price change shows at once and a page request does not reload all the data.
    """
    limit = min(int(limit or 24), 400)
    offset = int(offset or 0)
    args = {"text": text, "subject": subject, "book_type": book_type, "language": language,
            "city": (city or "").strip(), "category": category, "department": department,
            "binding": binding, "form": form, "author": author,
            "with_commentaries": str(with_commentaries), "include_unlisted": str(include_unlisted),
            "publisher": publisher, "facet": facet, "world": world}
    key = "search_offers:" + _offers_fingerprint() + ":" + hashlib.md5(
        json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()
    result = frappe.cache.get_value(key)
    if result is None:
        result = _offers_full(limit=limit, offset=offset, **args)
        frappe.cache.set_value(key, result, expires_in_sec=86400)
    page = result[offset:offset + limit]
    _attach_classifications(page)
    _attach_publisher_names(page)
    return {"books": page, "total": len(result), "cities": _published_cities()}


def _attach_publisher_names(books):
    """The publisher's name on each card."""
    ids = list({b.get("publisher") for b in books if b.get("publisher")})
    names = {p.name: p.business_name for p in frappe.get_all(
        "BusinessProfile", filters={"name": ["in", ids]}, fields=["name", "business_name"])} if ids else {}
    for b in books:
        b["publisher_name"] = names.get(b.get("publisher"), "")


def _attach_classifications(books):
    """Each book's categories (department, book type, title type ...) for the cards. Only the books on this page."""
    if not books:
        return
    names = [b["name"] for b in books]
    rows = frappe.get_all(
        "BookClassification",
        filters={"parenttype": "Book", "parent": ["in", names]},
        fields=["parent", "category"],
        limit_page_length=0,
    )
    cat_names = list({r.category for r in rows if r.category})
    cats = {}
    if cat_names:
        for c in frappe.get_all(
            "Book Category",
            filters={"name": ["in", cat_names]},
            fields=["name", "category_name", "category_name_ur", "category_type"],
            limit_page_length=0,
        ):
            cats[c.name] = c
    by_book = {}
    for r in rows:
        c = cats.get(r.category)
        if c:
            by_book.setdefault(r.parent, []).append({
                "name": c.name,
                "label": c.category_name_ur or c.category_name,
                "label_en": c.category_name,
                "type": c.category_type,
            })
    for b in books:
        b["classifications"] = by_book.get(b["name"], [])


def _published_cities():
    rows = frappe.get_all("BusinessStore", filters={"is_published": 1}, fields=["city"], pluck="city")
    return sorted({c.strip() for c in rows if c and c.strip()})



@frappe.whitelist(allow_guest=True)
def pakistan_locations(parent=None, location_type=None):
    """Provinces (no parent), or the districts / cities under a parent. Urdu name first."""
    filters = {"parent_location": parent} if parent else {"parent_location": ["is", "not set"]}
    if location_type:
        filters["location_type"] = location_type
    return frappe.get_all("Pakistan Location", filters=filters,
                          fields=["name", "location_name", "location_name_en", "location_type"],
                          order_by="location_name_en asc", limit_page_length=0)


ATTR_ORDER = ["ناشر", "ایڈیشن", "لائن", "حصہ", "جلد نمبر", "سورت یا پارہ", "ترجمہ", "خصوصیت", "کاغذ", "جلد"]


KIND_ATTR = "قسم"


BINDING_ATTR, COLOUR_ATTR, TRANSLATION_ATTR = "جلد", "رنگ", "ترجمہ"
_BINDINGS = [(r"زپ|zip", "زپ کور"), (r"چمڑ|leather", "چمڑے کی جلد"), (r"فر کور|fur|furr", "فر کور"),
             (r"شنیل|velvet|valvet|shaneel", "شنیل / ویلوٹ"), (r"گولڈن|golden|gold", "گولڈن"), (r"فوم|foam", "فوم"),
             (r"پن کارڈ|pin card|کارڈ کور|card", "پن کارڈ"), (r"لیمی ?نیشن|lamination|lemination", "لیمینیشن"),
             (r"ریگزین|raxine|rexine", "ریگزین"), (r"مجلد|hard", "مجلد"), (r"گم بائنڈنگ|gum", "گم بائنڈنگ")]


def quran_binding(text):
    """The binding named in an edition's title (the first that fits, most specific first)."""
    t = (text or "").lower()
    return next((name for pat, name in _BINDINGS if re.search(pat, t)), "")


def quran_colours(text):
    """«2 رنگ», «4 رنگ»…; «دو رنگہ» counts as 2, «رنگین» as coloured."""
    t = (text or "").translate(_URDU_DIGITS)
    m = re.search(r"(\d)\s*رنگ|(\d)\s*(?:colou?r|clr)", t, re.I)
    if m:
        return f"{m.group(1) or m.group(2)} رنگ"
    if re.search(r"دو ?رنگہ", t):
        return "2 رنگ"
    if re.search(r"رنگین|colou?red|tajweed|تجوید", t, re.I):
        return "رنگین"
    return ""


def quran_translation(text):
    return "مترجم" if re.search(r"ترجمہ|مترجم|متر جم|translat|tarjum|kanz", text or "", re.I) else "صرف عربی"


PART_ATTR = "پارہ / سورت"
SIZE_ATTR = "سائز"
_URDU_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
_PARA_NAMES = {"الم": 1, "المہ": 1, "سیقول": 2, "تلک الرسل": 3, "لن تنالوا": 4, "والمحصنات": 5, "قد سمع": 28,
               "تبارک": 29, "عم": 30}


def quran_part(text):
    """Which part of the Quran an edition holds: «پارہ 30», «پارہ 21 تا 30», «یٰس», «پنج سورہ»… (empty for a full Quran)."""
    t = (text or "").translate(_URDU_DIGITS)
    m = re.search(r"پارہ\s*(\d{1,2})\s*(?:تا|to)\s*(\d{1,2})|\((\d{1,2})\s*تا\s*(\d{1,2})\)", t)
    if m:
        a, b = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return f"پارہ {int(a)} تا {int(b)}"
    if re.search(r"سہ ?پارہ", t):
        return "سہ پارہ (28، 29، 30)"
    if re.search(r"پارہ ورسی|علیحدہ سپارے|سپارہ سیٹ|پارہ سیٹ|تیس پارے|30 پارے", t):
        return "30 پارے (الگ الگ)"
    for name, n in _PARA_NAMES.items():
        if re.search(rf"(^|[\s(]){name}\s*پارہ|پارہ\s*{name}(\s|$|[)،,])", t):
            return f"پارہ {n}"
    m = re.search(r"پارہ\s*(\d{1,2})(?!\d)|(\d{1,2})\s*(?:واں|ویں)?\s*پارہ", t)
    if m and not re.search(r"سطری|لائن", t[max(0, (m.start() or 0) - 1):m.end() + 6]):
        pnum = int(m.group(1) or m.group(2))
        if 1 <= pnum <= 30:
            return f"پارہ {pnum}"
    if re.search(r"پنج ?سورہ", t):
        return "پنج سورہ"
    if re.search(r"یٰس|یس شریف|سورۃ یس|سورہ یس|yaseen|yasin", t, re.I):
        return "سورۃ یٰس"
    m = re.search(r"سورۃ\s*([^\s(،,]+)", t)
    if m:
        return f"سورۃ {m.group(1)}"
    return ""


def quran_size(text):
    """The page size written in an edition's title, e.g. «7.5×10» (smaller side first, so 10×7.5 is the same size)."""
    m = re.search(r"(\d{1,2}(?:\.\d)?)\s*[×xX*]\s*(\d{1,2}(?:\.\d)?)", (text or "").translate(_URDU_DIGITS))
    if not m:
        return ""
    a, b = sorted([float(m.group(1)), float(m.group(2))])
    f = lambda v: str(int(v)) if v == int(v) else str(v)
    return f"{f(a)}×{f(b)}"




def quran_kind(text):
    """What a Quran edition is, from its title: a full Quran, a set of paras, one para, or a surah (or a set of surahs)."""
    t = (text or "").lower()
    tr = " (ترجمہ)" if re.search(r"ترجمہ|مترجم|translat|tarjum", t) else ""
    if re.search(r"سیٹ|\bset\b|پارے|سہ ?پارہ|پنج ?پارہ|پانچ پارے|(دو|تین|چار|پانچ|چھ|سات|آٹھ|نو|دس|پندرہ|بیس|تیس)\s*پارہ"
                 r"|\d+\s*(to|تا)\s*\d+\s*(پارہ|para)|(پارہ|para|parah)\s*\d+\s*(to|تا)\s*\d+", t):
        return "پاروں کا سیٹ" + tr
    if re.search(r"پارہ|سپارہ|\bpara|parah|juz", t):
        return "پارہ" + tr
    if re.search(r"پنج ?سورہ|سورتیں|سورۃ|سورہ|سورت|یٰس|یس شریف|\bsurah|\byaseen|yasin", t):
        return "سورت / سورتیں" + tr
    return "مکمل قرآن" + tr


@frappe.whitelist(allow_guest=True)
def variant_comparison(book):
    """Every variant of an item side by side: its attributes, the publisher's own title, and each published shop's
    price for it (the same price rule as the search), cheapest first. For the book page's comparison table."""
    import collections
    if not book or not frappe.db.exists("Book", book):
        return {"attributes": [], "rows": []}
    variants = frappe.get_all("BookVariant", filters={"parent": book},
                              fields=["variant_key", "variant_name", "variant_name_urdu"], order_by="idx asc", limit_page_length=0)
    by = collections.defaultdict(dict)
    seen = []
    for a in frappe.get_all("Book Variant Attribute", filters={"parent": book},
                            fields=["variant_key", "attribute", "attribute_value"], order_by="idx asc", limit_page_length=0):
        by[a.variant_key][a.attribute] = a.attribute_value
        if a.attribute not in seen:
            seen.append(a.attribute)
    attributes = [x for x in ATTR_ORDER if x in seen] + [x for x in seen if x not in ATTR_ORDER]
    book_row = frappe.db.get_value("Book", book, ["name", "publisher", "set_mrp", "own_discount", "discount_percent"], as_dict=True)
    items = frappe.get_all("Business Catalog Item", filters={"book": book, "is_active": 1},
                           fields=["business_profile", "variant_name", "selling_price", "discount_percent", "article_code"],
                           limit_page_length=0)
    profiles = list({i.business_profile for i in items})
    stores = {s.business_profile: s for s in frappe.get_all(
        "BusinessStore", filters={"business_profile": ["in", profiles or [""]], "is_published": 1},
        fields=["business_profile", "slug", "store_name", "city"])}
    names = {p.name: p.business_name for p in frappe.get_all(
        "BusinessProfile", filters={"name": ["in", profiles or [""]]}, fields=["name", "business_name"])}
    stock = {}
    for r in frappe.db.sql("select business_profile, sum(quantity) from `tabStockLedger` where state='Available' and book=%s "
                           "group by business_profile", (book,)):
        stock[r[0]] = int(r[1] or 0)
    offers = collections.defaultdict(list)
    for it in items:
        st = stores.get(it.business_profile)
        if not st:
            continue
        if it.business_profile == book_row.publisher:
            pv = price_view(it.selling_price or book_row.set_mrp, it.discount_percent or publisher_discount(book=book_row))
        else:
            general = shop_general_price(it.business_profile, book_row.publisher, book_row.set_mrp, it.selling_price, book)
            # the shop's own price for its own article; the book's publisher price only where the shop has none
            pv = price_view(it.selling_price or general, it.discount_percent)
        offers[it.variant_name or ""].append({
            "business_name": names.get(it.business_profile) or st.store_name, "slug": st.slug, "city": st.city or "",
            "price": pv["net_price"], "list_price": pv["list_price"], "discount_percent": pv["discount_percent"],
            "article_code": it.article_code or "", "in_stock": stock.get(it.business_profile, 0) > 0})
    rows = []
    is_quran = book == QURAN_ITEM
    if is_quran:
        # a Quran is compared only with the same kind: kind, part (para / surah), lines and size
        lead = [KIND_ATTR, PART_ATTR, "لائن", SIZE_ATTR, TRANSLATION_ATTR, BINDING_ATTR, COLOUR_ATTR]
        attributes = lead + [x for x in attributes if x not in lead]
    for v in variants:
        offs = sorted(offers.get(v.variant_name, []), key=lambda o: (o["price"] is None or not o["price"], o["price"] or 0))
        prices = [o["price"] for o in offs if o["price"]]
        attrs = dict(by.get(v.variant_key, {}))
        group = ""
        if is_quran:
            text = " ".join([v.variant_name_urdu or "", attrs.get("ایڈیشن", "")])
            attrs[KIND_ATTR] = quran_kind(text)
            attrs[PART_ATTR] = quran_part(text)
            part = attrs[PART_ATTR]
            # the part decides one para or a set, so the kind and the part never disagree
            if part.startswith("پارہ ") and " تا " not in part:
                attrs[KIND_ATTR] = "پارہ" + (" (ترجمہ)" if "ترجمہ" in attrs[KIND_ATTR] else "")
            elif part.startswith("پارہ ") or part.startswith("سہ پارہ") or part.startswith("30 پارے"):
                attrs[KIND_ATTR] = "پاروں کا سیٹ" + (" (ترجمہ)" if "ترجمہ" in attrs[KIND_ATTR] else "")
            attrs[SIZE_ATTR] = quran_size(text)
            # within a group, these tell the editions apart (and filter them)
            attrs[TRANSLATION_ATTR] = quran_translation(text)
            attrs[BINDING_ATTR] = attrs.get(BINDING_ATTR) or quran_binding(text)
            attrs[COLOUR_ATTR] = quran_colours(text)
            if not attrs.get("لائن"):
                ln = _LINES.search(text.translate(_URDU_DIGITS))
                attrs["لائن"] = f"{ln.group(1)} لائن" if ln else ""
            # companies are compared within the same kind, part and lines; size, binding and colours filter inside
            group = "|".join([attrs[KIND_ATTR].replace(" (ترجمہ)", ""), attrs[PART_ATTR], attrs["لائن"]])
        # the article number is the edition's identity: the publisher's own code first, else any shop's
        own = [o["article_code"] for o in offs if o["article_code"] and o["business_name"] == attrs.get("ناشر")]
        code = (own or [o["article_code"] for o in offs if o["article_code"]] or [""])[0]
        if is_quran and not offs:
            continue  # only editions some company actually offers
        rows.append({"variant": v.variant_name, "title": v.variant_name_urdu or "", "attributes": attrs, "code": code,
                     "group": group, "offers": offs, "min_price": min(prices) if prices else None})
    known_names = {v.variant_name for v in variants}
    if not is_quran:
        attributes = ["ناشر", "ایڈیشن"] + [x for x in attributes if x not in ("ناشر", "ایڈیشن")]
    for name in [n for n in offers if n and n not in known_names]:
        for o in offers[name]:
            if not is_quran:
                attrs = {"ناشر": o["business_name"], "ایڈیشن": name}
                rows.append({"variant": name, "title": name, "attributes": attrs, "code": o["article_code"] or "",
                             "group": "", "offers": [o], "min_price": o["price"]})
                continue
            if True:
                text = name
                attrs = {KIND_ATTR: quran_kind(text), PART_ATTR: quran_part(text)}
                part = attrs[PART_ATTR]
                if part.startswith("پارہ ") and " تا " not in part:
                    attrs[KIND_ATTR] = "پارہ" + (" (ترجمہ)" if "ترجمہ" in attrs[KIND_ATTR] else "")
                elif part.startswith("پارہ ") or part.startswith("سہ پارہ") or part.startswith("30 پارے"):
                    attrs[KIND_ATTR] = "پاروں کا سیٹ" + (" (ترجمہ)" if "ترجمہ" in attrs[KIND_ATTR] else "")
                attrs[SIZE_ATTR] = quran_size(text)
                attrs[TRANSLATION_ATTR] = quran_translation(text)
                attrs[BINDING_ATTR] = quran_binding(text)
                attrs[COLOUR_ATTR] = quran_colours(text)
                ln = _LINES.search(text.translate(_URDU_DIGITS))
                attrs["لائن"] = f"{ln.group(1)} لائن" if ln else ""
                attrs["ناشر"] = o["business_name"]
                group = "|".join([attrs[KIND_ATTR].replace(" (ترجمہ)", ""), attrs[PART_ATTR], attrs["لائن"]])
                rows.append({"variant": name, "title": name, "attributes": attrs, "code": o["article_code"] or "",
                             "group": group, "offers": [o], "min_price": o["price"]})
    loose = offers.get("", [])
    if loose:
        prices = [o["price"] for o in loose if o["price"]]
        rows.append({"variant": "", "title": "", "attributes": {}, "offers": loose, "min_price": min(prices) if prices else None})
    rows.sort(key=lambda r: (r["min_price"] is None, r["min_price"] or 0))
    return {"attributes": attributes, "rows": rows}


# ---- a shop adds its own Quran edition (the panel's Quran form) ----

QURAN_HEADS = {"مکمل قرآن": "قرآن مجید", "پارہ": "پارہ", "پاروں کا سیٹ": "پاروں کا سیٹ", "سورت / سورتیں": "سورت"}


@frappe.whitelist()
def quran_edition_options():
    """The choices for the panel's Quran form, taken from the editions already listed: kinds, paras/surahs,
    lines, sizes, bindings and colours (most used first)."""
    import collections
    data = variant_comparison(QURAN_ITEM)
    out = {}
    for attr in (KIND_ATTR, PART_ATTR, "لائن", SIZE_ATTR, BINDING_ATTR, COLOUR_ATTR):
        c = collections.Counter((r["attributes"].get(attr) or "").replace(" (ترجمہ)", "") for r in data.get("rows", []))
        c.pop("", None)
        out[attr] = [v for v, _ in c.most_common()]
    out[KIND_ATTR] = [k for k in QURAN_HEADS if k in out[KIND_ATTR]] + [k for k in QURAN_HEADS if k not in out[KIND_ATTR]]
    return out


@frappe.whitelist()
def add_quran_edition(profile_id, kind, lines=None, part=None, size=None, binding=None, colours=None,
                      translated=0, pages=None, article_code=None, selling_price=None, trade_price=None,
                      discount_percent=None, shelf=None, storage_place=None):
    """A shop's own Quran edition: its title is built from the form (kind, para or surah, lines, then the code,
    size, pages, binding and colours in brackets), it becomes this shop's variant of «قرآن کریم», and the offer
    carries its article number and price. The same edition twice is refused."""
    from book_marketplace.auth.api.auth import _assert_profile_access
    from book_marketplace.catalog.api import transfer
    _assert_profile_access(profile_id, "catalog.edit")
    if kind not in QURAN_HEADS:
        frappe.throw(_("Choose the kind of Quran."))
    head = QURAN_HEADS[kind] if kind == "مکمل قرآن" or not (part or "").strip() else part.strip()
    if frappe.utils.cint(translated):
        head += " مترجم"
    lines = re.sub(r"\D", "", str(lines or ""))
    if lines:
        head += f" {lines} لائن"
    code = (article_code or "").strip()
    pages = re.sub(r"\D", "", str(pages or ""))
    colours = (colours or "").strip()
    if colours.isdigit():
        colours += " رنگ"
    bits = [code, (size or "").strip(), f"{pages} صفحات" if pages else "", (binding or "").strip(), colours]
    bits = [b for b in bits if b]
    title = (f"{head} ({'، '.join(bits)})" if bits else head)[:95]
    variant = transfer._publisher_variant(QURAN_ITEM, profile_id, title)
    if frappe.db.exists("Business Catalog Item", {"business_profile": profile_id, "book": QURAN_ITEM, "variant_name": variant}):
        return {"error": "This edition is already in your catalog", "variant": variant}
    doc = frappe.get_doc(_catalog_row(profile_id, QURAN_ITEM, selling_price, trade_price, discount_percent, shelf, storage_place or ""))
    doc.variant_name = variant
    doc.article_code = code or None
    doc.insert(ignore_permissions=True)
    return {"name": doc.name, "book": QURAN_ITEM, "variant": variant, "title": title, "status": "added"}


_QURAN_TRANSLATORS = [
    ("کنز الایمان", re.compile(r"کنز\s*الایمان|kanz[- ]?ul[- ]?iman|احمد رضا|ahmad raza", re.I)),
    ("اشرف علی تھانوی", re.compile(r"تھانوی|بیان\s*القرآن|thanvi|thanwi|ashraf ali", re.I)),
    ("فتح محمد جالندھری", re.compile(r"فتح\s*محمد|جالندھری|jalandhari|fateh muhammad", re.I)),
    ("محمود الحسن / عثمانی", re.compile(r"محمود\s*الحسن|شیخ\s*الہند|شبیر\s*احمد\s*عثمانی|تفسیر\s*عثمانی|shabbir.*usmani", re.I)),
    ("محمد جوناگڑھی", re.compile(r"جوناگڑھی|junagarhi|junagadhi", re.I)),
    ("عرفان القرآن", re.compile(r"عرفان\s*القرآن|طاہر\s*القادری|irfan[- ]?ul[- ]?quran", re.I)),
    ("تفہیم القرآن", re.compile(r"تفہیم\s*القرآن|مودودی|maududi|tafheem", re.I)),
    ("معارف القرآن", re.compile(r"معارف\s*القرآن|شفیع\s*عثمانی|maarif", re.I)),
    ("آسان ترجمہ قرآن", re.compile(r"آسان\s*ترجمہ|تقی\s*عثمانی|aasan\s*tarjuma|taqi usmani", re.I)),
    ("صلاح الدین یوسف", re.compile(r"صلاح\s*الدین\s*یوسف|salahuddin", re.I)),
    ("ضیاء القرآن", re.compile(r"ضیاء\s*القرآن|کرم\s*شاہ|zia[- ]?ul[- ]?quran", re.I)),
    ("احمد علی لاہوری", re.compile(r"احمد\s*علی\s*لاہوری|lahori", re.I)),
]


def _extract_quran_signature(text):
    t = (text or "").translate(_URDU_DIGITS)
    tl = t.lower()
    translator = ""
    for label, pat in _QURAN_TRANSLATORS:
        if pat.search(t):
            translator = label
            break

    tajweed = bool(re.search(r"تجوید|tajweed|tajweedi|colour[- ]?coded|color[- ]?coded", t, re.I))
    part = ""

    # 1. Panj Para (1-5, 6-10, 11-15, 16-20, 21-25, 26-30, or full 6-vol set)
    if re.search(r"پنج\s*پار|panj\s*para|punj\s*para", t, re.I):
        kind = "پنج پارہ"
        if re.search(r"1\s*(?:تا|to|-)\s*5|اول|first\s*5", t, re.I):
            part = "پنج پارہ اول (1 تا 5)"
        elif re.search(r"6\s*(?:تا|to|-)\s*10|دوم", t, re.I):
            part = "پنج پارہ دوم (6 تا 10)"
        elif re.search(r"11\s*(?:تا|to|-)\s*15|سوم", t, re.I):
            part = "پنج پارہ سوم (11 تا 15)"
        elif re.search(r"16\s*(?:تا|to|-)\s*20|چہارم", t, re.I):
            part = "پنج پارہ چہارم (16 تا 20)"
        elif re.search(r"21\s*(?:تا|to|-)\s*25|پنجم", t, re.I):
            part = "پنج پارہ پنجم (21 تا 25)"
        elif re.search(r"26\s*(?:تا|to|-)\s*30|ششم|آخر", t, re.I):
            part = "پنج پارہ ششم (26 تا 30)"
        elif re.search(r"سیٹ|\bset\b|6\s*vol|6\s*جلد|مکمل", t, re.I):
            part = "مکمل پنج پارہ سیٹ (6 حصے)"
    # 2. Panj Surah / Wazaif / Qaida
    elif re.search(r"پنج\s*سور|پنجسور|panj\s*sur|punj\s*sur", t, re.I):
        kind = "پنج سورہ"
        part = "پنج سورہ"
    elif re.search(r"وظائف|وظیفہ|منزل|wazaif|wazifa|manzil", t, re.I):
        kind = "وظائف و منزل"
        part = "منزل" if re.search(r"منزل|manzil", t, re.I) else ""
    elif re.search(r"قاعدہ|qaida|qaidah|noorani", t, re.I):
        kind = "قاعدہ"
    # 3. Multi-Para Ranges (e.g. Para 1 to 10, Para 1 to 5, Parah 11 to 15) BEFORE single Para
    elif re.search(r"(?:پارہ|سپارہ|para|parah|juz)\s*0?\d{1,2}\s*(?:تا|to|-)\s*0?\d{1,2}", t, re.I):
        mr = re.search(r"(?:پارہ|سپارہ|para|parah|juz)\s*0?(\d{1,2})\s*(?:تا|to|-)\s*0?(\d{1,2})", t, re.I)
        a, b_num = int(mr.group(1)), int(mr.group(2))
        span = b_num - a + 1
        if span == 5:
            kind = "پنج پارہ"
            part = f"پنج پارہ (پارہ {a} تا {b_num})"
        elif span == 10:
            kind = "دس پارے"
            part = f"دس پارے (پارہ {a} تا {b_num})"
        elif span == 30:
            kind = "پاروں کا سیٹ"
            part = "30 پارے (مکمل سیٹ)"
        else:
            kind = "پاروں کا سیٹ"
            part = f"پارہ {a} تا {b_num}"
    # 4. Full 30-Para Set
    elif re.search(r"پارہ\s*سیٹ|سپارہ\s*سیٹ|30\s*پارے|تیس\s*پارے|سہ\s*پارہ|para\s*set|sipara\s*set|30\s*paras?", t, re.I):
        kind = "پاروں کا سیٹ"
        part = "30 پارے (مکمل سیٹ)"
    # 5. Individual Para (Alif Lam Meem .. Amma)
    elif re.search(r"پارہ|سپارہ|\bpara\b|\bparah\b|\bjuz\b|عم\s*پارہ|پارہ\s*عم|amma", t, re.I):
        kind = "پارہ"
        if re.search(r"عم|amma|30", t, re.I):
            part = "پارہ 30 (عم)"
        elif re.search(r"الم\b|اول|first|\b1\b", t, re.I):
            part = "پارہ 1 (الم)"
        else:
            mp = re.search(r"(?:پارہ|para|parah|juz)\s*(\d{1,2})\b", t, re.I)
            if mp and 1 <= int(mp.group(1)) <= 30:
                part = f"پارہ {int(mp.group(1))}"
    # 5. Specific Surah (Yaseen, Baqarah, Rahman, Mulk, etc.)
    elif re.search(r"سورۃ|سورہ|سورتیں|یٰس|یس\s*شریف|\bsurah\b|yaseen|yasin", t, re.I):
        kind = "سورت / سورتیں"
        if re.search(r"یٰس|یس\s*شریف|yaseen|yasin", t, re.I):
            part = "سورۃ یٰس"
        elif re.search(r"البقر|baqarah", t, re.I):
            part = "سورۃ البقرہ"
        elif re.search(r"الرحم|rahman", t, re.I):
            part = "سورۃ الرحمٰن"
        elif re.search(r"الملک|mulk", t, re.I):
            part = "سورۃ الملک"
        elif re.search(r"الکہف|kahf", t, re.I):
            part = "سورۃ الکہف"
        elif re.search(r"الفاتح|fatih", t, re.I):
            part = "سورۃ الفاتحہ"
    elif re.search(r"حافظی|hafizi|hifz", t, re.I):
        kind = "حافظی"
    elif tajweed:
        kind = "تجویدی"
    elif translator or re.search(r"مترجم|ترجمہ|translat|tarjum", t, re.I):
        kind = "مترجم قرآن"
    elif re.search(r"معر[یٰ]|بغیر\s*ترجمہ|without\s*trans", t, re.I):
        kind = "معرّیٰ"
    else:
        kind = "مکمل قرآن"

    m_line = re.search(r"(\d{1,2})\s*(?:لائن|سطری|line|lines)", t, re.I)
    lines = f"{m_line.group(1)} لائن" if m_line else ""
    translated = bool(translator or (not re.search(r"معر[یٰ]|without\s*trans", t, re.I) and re.search(r"ترجمہ|مترجم|translat|tarjum|urdu|english", t, re.I)))
    return {"translator": translator, "kind": kind, "part": part, "lines": lines, "tajweed": tajweed, "translated": translated}


@frappe.whitelist(allow_guest=True)
def cross_publisher_quran_matches(book_id):
    """Find matching Quran editions across ALL publishers for the same translator / kind / exact part."""
    if not book_id or not frappe.db.exists("Book", book_id):
        return {"signature": {}, "publishers": [], "matches": [], "total": 0}
    book = frappe.db.get_value(
        "Book", book_id,
        ["name", "title", "title_en", "author", "publisher", "item_world"],
        as_dict=True,
    )
    if not book or book.item_world != "قرآن کریم":
        return {"signature": {}, "publishers": [], "matches": [], "total": 0}

    sig = _extract_quran_signature(" ".join([
        book.name or "", book.title or "", book.title_en or "", book.author or "",
    ]))

    all_quran = frappe.db.sql("""
        SELECT b.name, b.title, b.title_en, b.author, b.publisher, p.business_name AS publisher_name,
               b.set_mrp, b.binding, b.size, b.dimensions, b.page_count, b.article_number
        FROM `tabBook` b
        JOIN `tabBusinessProfile` p ON p.name = b.publisher
        WHERE b.item_world = 'قرآن کریم' AND b.global_visibility = 1 AND b.name != %s
    """, (book_id,), as_dict=True)

    matches = []
    pub_counts = {}
    attr_lines = dict(frappe.db.sql("""
        SELECT parent, MAX(attribute_value) FROM `tabBook Variant Attribute`
        WHERE attribute='لائن' GROUP BY parent
    """))
    if not sig["lines"] and book.name in attr_lines:
        sig["lines"] = attr_lines[book.name]
    for row in all_quran:
        rsig = _extract_quran_signature(" ".join([row.name or "", row.title or "", row.title_en or "", row.author or ""]))
        if not rsig["lines"] and row.name in attr_lines:
            rsig["lines"] = attr_lines[row.name]
        if sig["translator"]:
            if rsig["translator"] != sig["translator"]:
                continue
        else:
            if rsig["kind"] != sig["kind"]:
                continue
            if rsig["translated"] != sig["translated"]:
                continue
            if sig["part"] and rsig["part"] != sig["part"]:
                continue
            if sig["lines"] and rsig["lines"] and rsig["lines"] != sig["lines"]:
                continue

        pub_name = row.publisher_name or row.publisher
        pub_counts[pub_name] = pub_counts.get(pub_name, 0) + 1
        matches.append({
            "book": row.name,
            "title": row.title or row.name,
            "publisher": row.publisher,
            "publisher_name": pub_name,
            "translator": rsig["translator"],
            "kind": rsig["kind"],
            "part": rsig["part"],
            "tajweed": rsig["tajweed"],
            "lines": rsig["lines"],
            "price": row.set_mrp or None,
            "article_number": row.article_number or "",
            "binding": row.binding or "",
            "size": row.dimensions or row.size or "",
            "pages": row.page_count or None,
        })

    # If the source book is Tajweedi, show Tajweedi matches first while still including non-Tajweedi matches
    matches.sort(key=lambda m: (
        0 if (not sig["tajweed"] or m["tajweed"]) else 1,
        m["price"] is None,
        m["price"] or 0,
        m["publisher_name"],
    ))
    publishers = [{"name": k, "count": v} for k, v in sorted(pub_counts.items(), key=lambda kv: -kv[1])]
    line_counts = {}
    for m in matches:
        if m["lines"]:
            line_counts[m["lines"]] = line_counts.get(m["lines"], 0) + 1
    lines_list = [{"name": k, "count": v} for k, v in sorted(line_counts.items(), key=lambda kv: -kv[1])]
    return {
        "signature": sig,
        "publishers": publishers,
        "lines": lines_list,
        "matches": matches[:80],
        "total": len(matches),
    }


@frappe.whitelist(allow_guest=True)
def get_sitemap_ids():
    """Return compact [id, modified_iso] lists for dynamic XML sitemaps."""
    books = frappe.db.sql(
        "SELECT name, DATE_FORMAT(modified, '%Y-%m-%d') AS mod_date FROM `tabBook` WHERE global_visibility = 1 ORDER BY modified DESC",
        as_list=True,
    )
    authors = frappe.db.sql(
        "SELECT name, DATE_FORMAT(modified, '%Y-%m-%d') AS mod_date FROM `tabAuthor Profile` ORDER BY modified DESC",
        as_list=True,
    ) if frappe.db.table_exists("Author Profile") else []
    return {"books": books, "authors": authors}
