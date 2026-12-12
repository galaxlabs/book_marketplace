"""Book list export and import for a business (panel), and the shared row import used by data sources."""
import frappe
from frappe import _
from frappe.utils import flt, cint

EXPORT_COLUMNS = ["book", "title", "title_ur", "author", "language", "isbn", "variant_name", "article_code",
                  "selling_price", "trade_price", "discount_percent", "is_active", "shelf", "storage_place", "subjects"]
PRICE_FIELDS = ("selling_price", "trade_price", "discount_percent")
MAX_ROWS = 5000


@frappe.whitelist()
def export_catalog(profile_id):
    """Every offer of this business with its book's details, one row per offer."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.view")
    rows = frappe.db.sql("""select i.book, b.title, b.title_ur, b.author, b.language, b.isbn, i.variant_name, i.article_code,
            i.selling_price, i.trade_price, i.discount_percent, i.is_active, i.shelf, i.storage_place
        from `tabBusiness Catalog Item` i join tabBook b on b.name=i.book
        where i.business_profile=%s order by b.title""", (profile_id,), as_dict=True)
    subj = {}
    if rows:
        for r in frappe.db.sql("""select c.parent, c.category from tabBookClassification c join `tabBook Category` k on k.name=c.category
                where c.parenttype='Book' and k.category_type='Subject' and c.parent in %s""", (tuple({r.book for r in rows}),), as_dict=True):
            subj.setdefault(r.parent, []).append(r.category)
    for r in rows:
        r["subjects"] = "، ".join(subj.get(r.book, []))
    return {"columns": EXPORT_COLUMNS, "rows": rows}


def _find_book(row):
    """The existing book for an imported row: its id, then exact title or an alias, then ISBN."""
    from book_marketplace.catalog.doctype.book.book import find_book_by_alias
    bid = (row.get("book") or "").strip()
    if bid and frappe.db.exists("Book", bid):
        return bid
    title = (row.get("title") or "").strip()
    if title:
        if frappe.db.exists("Book", title):
            return title
        hit = frappe.db.get_value("Book", {"title": title}, "name") or find_book_by_alias(title)
        if hit:
            return hit
    isbn = (row.get("isbn") or "").strip()
    if isbn:
        return frappe.db.get_value("Book", {"isbn": isbn}, "name")
    return None


QURAN_ITEM = "قرآن کریم"
_MUSHAF = None


def _same_item_index():
    """family key -> [(book, author key, has variants)] for every book, built once per import."""
    from book_marketplace.catalog.api.catalog import _family_key, _norm_author
    idx = {}
    nvar = set(frappe.db.sql_list("select distinct parent from tabBookVariant"))
    for b in frappe.db.sql("select name, title, author from tabBook", as_dict=True):
        k = _family_key(b.title or b.name)
        if k and not k.startswith("QURAN|"):
            idx.setdefault(k, []).append((b.name, _author_key(b.author), b.name in nvar))
    return idx


def _author_key(a):
    from book_marketplace.catalog.api.catalog import _norm_author
    stop = {"محمد", "احمد", "بن", "ابن", "الشیخ", "امام", "الامام", "و", "اور", "صاحب"}
    return frozenset(t for t in _norm_author(a).replace("،", " ").split() if len(t) > 1 and t not in stop)


def _same_item(title, author, idx):
    """The existing item for another publisher's copy: a mushaf goes to قرآن کریم; any other book needs
    the same core title and the same author. Items that already have variants come first."""
    import re
    from book_marketplace.catalog.api.catalog import _family_key
    global _MUSHAF
    if _MUSHAF is None:
        _MUSHAF = (re.compile(r'^\s*(\d+\s*(سطری|لائن)\s*)?(قرآن مجید|قرآن کریم|قرآن پاک|القرآن الکریم|قرآن حکیم|حمائل|سہ ?پارہ|سپارہ|پارہ|پارے|پنج ?سورہ)'),
                   re.compile(r'(تفسیر|ترجمہ|مترجم|تجوید|قاعدہ|فضائل|قواعد|اصول|تاریخ|علوم|درس|معارف|انوار|احکام|لغات|اشاریہ|مضامین|کہانی|قصص|نقشہ|آسان)'))
    # a commentary of the text («اصول الشاشی (اردو شرح)») is its own book, never a variant of the text
    for b in re.findall(r"\(([^)]*)\)", title or ""):
        if re.search(r"(?<![ء-يٱ-ۓ])شرح(?![ء-يٱ-ۓ])", b) and "کی" not in b and "ترجمہ" not in b \
                and not re.sub(r"مجلد|اعلیٰ|عام|جدید|کارڈ|رنگین|[،,\s]", "", re.split("شرح", b, 1)[1]):
            return None
    k = _family_key(title)
    if ((k and k.startswith("QURAN|")) or (_MUSHAF[0].search(title) and not _MUSHAF[1].search(title))) and frappe.db.exists("Book", QURAN_ITEM):
        return QURAN_ITEM
    if not k:
        return None
    ak = _author_key(author)
    cands = sorted(idx.get(k, []), key=lambda x: not x[2])
    if not ak:
        # no author given: the same text as the item with this name (master rule), when the name is specific enough
        return cands[0][0] if cands and len(k) >= 6 else None
    translated = bool(re.search(r"ترجمہ|مترجم|اردو|معرب|محشی|حاشیہ", title or ""))
    for name, bk, has_var in cands:
        if not bk or ak <= bk or bk <= ak or len(ak & bk) / len(ak | bk) >= 0.5 or translated:
            return name
    return None


def _bare_commentary_of(title, idx):
    """For «X (اردو شرح)»: the item X (by its core title), else None."""
    import re
    from book_marketplace.catalog.api.catalog import _family_key
    for b in re.findall(r"\(([^)]*)\)", title or ""):
        if re.search(r"(?<![ء-يٱ-ۓ])شرح(?![ء-يٱ-ۓ])", b) and "کی" not in b and "ترجمہ" not in b \
                and not re.sub(r"مجلد|اعلیٰ|عام|جدید|کارڈ|رنگین|[،,\s]", "", re.split("شرح", b, 1)[1]):
            k = _family_key(re.sub(r"\([^)]*\)", " ", title))
            c = sorted(idx.get(k, []), key=lambda x: not x[2]) if k else []
            return c[0][0] if c else None
    return None


QADIMI_NAME = "قدیمی کتب خانہ"   # the reference list: an item's details follow Qadimi Kutub Khana's copy


def _plain(t):
    import re
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ۃ", "ہ"), ("ة", "ہ"), ("ى", "ی"), ("ي", "ی"), ("ك", "ک")):
        t = t.replace(a, b)
    t = re.sub("[\u064B-\u0652\u0670\u0612]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _commentary_name(title, text):
    """«اجمل الحواشی شرح اصول الشاشی» -> «اجمل الحواشی»: the commentary's own name, without the text it explains."""
    import re
    ar = "\u0621-\u064A\u0671-\u06D3"
    t = re.sub(r"\([^)]*\)", " ", title or "")
    t = re.split(r"(?<![%s])(?:شرح|علی|على|اردو|عربی|کی|فی)(?![%s])" % (ar, ar), t)[0]
    t = _plain(re.sub(r"\d+\s*جلد\S*|کامل|مجلد", " ", t))
    return "" if (not t or t in _plain(text or "")) else t


def _edit_distance(a, b):
    p = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        c = [i]
        for j, y in enumerate(b, 1):
            c.append(min(p[j] + 1, c[j - 1] + 1, p[j - 1] + (x != y)))
        p = c
    return p[-1]


def _same_commentary(title, author, text):
    """An existing commentary of the same text with the same name (a one- or two-letter typo allowed when the
    author agrees): one commentary is one item, every publisher's copy is its variant."""
    import re
    mine = _commentary_name(title, text or "")
    if not mine or len(mine) < 6:
        return None
    girls = lambda t: bool(re.search("بنات", t or ""))
    ak = _author_key(author)
    generic = re.match("(درس|دروس|تقریر|تقریرات|شرح|حاشیہ|حواشی|افادات|امالی)(?![\u0621-\u064A\u0671-\u06D3])", mine)
    best = None
    if text:
        rows = frappe.db.sql("select name, title, author, sharh_of from tabBook where sharh_of=%s", (text,), as_dict=True)
    else:   # the title names no text: only an exact commentary name counts
        rows = frappe.db.sql("select name, title, author, sharh_of from tabBook where ifnull(sharh_of,'')<>''", as_dict=True)
    for b in rows:
        other = _commentary_name(b.title or b.name, b.sharh_of)
        if not other or girls(other) != girls(mine):
            continue
        bk = _author_key(b.author)
        ov = len(ak & bk) if (ak and bk) else -1
        if generic and not (ov == -1 or ov >= 2):
            continue
        d = _edit_distance(mine.replace(" ", ""), other.replace(" ", ""))
        if not text and d:
            continue
        if d == 0 or (d == 1 and len(mine) >= 6 and ov != 0) or (d == 2 and len(mine) >= 9 and ov >= 1):
            if best is None or d < best[0]:
                best = (d, b.name)
    return best[1] if best else None


def _ensure_value(attr, value, prefix):
    if frappe.db.exists("Book Attribute Value", {"parent": attr, "attribute_value": value}):
        return
    doc = frappe.get_doc("Book Attribute", attr)
    used = {v.abbr for v in doc.book_attribute_values}
    n = max([int(x[len(prefix):]) for x in used if x and x.startswith(prefix) and x[len(prefix):].isdigit()] + [0]) + 1
    doc.append("book_attribute_values", {"attribute_value": value, "attribute_value_ur": value, "abbr": f"{prefix}{n}"})
    doc.save(ignore_permissions=True)


def _publisher_variant(item, profile_id, title):
    """The variant of this item for this publisher's copy (made when missing); it keeps the publisher's own title."""
    import re
    from book_marketplace.catalog.api.catalog import _family_key
    pub = (frappe.db.get_value("BusinessProfile", profile_id, "business_name") or profile_id)[:140]
    parts = re.findall(r"\(([^)]*)\)", title or "")
    ed = ("، ".join(p.strip() for p in parts if p.strip())[:120]) or "عام"
    if item == QURAN_ITEM:
        ed = title[:140]
    attrs = [("ناشر", pub), ("ایڈیشن", ed)]
    if item == QURAN_ITEM:
        k = _family_key(title) or ""
        bits = k.split("|")
        if len(bits) == 4 and bits[2] and frappe.db.exists("Book Attribute Value", {"parent": "لائن", "attribute_value": f"{bits[2]} لائن"}):
            attrs.append(("لائن", f"{bits[2]} لائن"))
    doc = frappe.get_doc("Book", item)
    want = sorted(attrs)
    by_key = {}
    for a in doc.variant_attributes:
        by_key.setdefault(a.variant_key, []).append((a.attribute, a.attribute_value))
    for key, have in by_key.items():
        if sorted(have) == want:
            return frappe.db.get_value("BookVariant", {"parent": item, "variant_key": key}, "variant_name")
    _ensure_value("ناشر", pub, "P")
    _ensure_value("ایڈیشن", ed, "E")
    doc = frappe.get_doc("Book", item)
    key = frappe.generate_hash(length=10)
    doc.append("variants", {"variant_key": key, "is_default": 0})
    for a, v in attrs:
        doc.append("variant_attributes", {"attribute": a, "attribute_value": v, "variant_key": key})
    doc.save(ignore_permissions=True)
    frappe.db.sql("update tabBookVariant set variant_name_urdu=%s where parent=%s and variant_key=%s", (title[:140], item, key))
    return frappe.db.get_value("BookVariant", {"parent": item, "variant_key": key}, "variant_name")


def _commentary_target(title, own_name):
    """The text a new commentary explains: «… شرح X», «… علی X», «حاشیہ X», or «X کی … شرح», when X is a book."""
    import re
    full = re.sub(r"\s+", " ", title or "")
    texts = [full] + re.findall(r"\(([^)]*)\)", full)
    for t in texts:
        for m in re.finditer(r"(?:شرح|علی|حاشیہ|حواشی|تعلیقات|تشریح)\s+(?:اردو\s+)?([^()،,]+)", t):
            words = m.group(1).split()
            for n in range(len(words), 0, -1):
                cand = frappe.db.get_value("Book", " ".join(words[:n]), "name")
                if cand and cand != own_name:
                    return cand
        for m in re.finditer(r"([^()،,]+?)\s+کی\s+(?:\S+\s+){0,3}شرح", t):
            words = m.group(1).split()
            for n in range(len(words), 0, -1):
                cand = frappe.db.get_value("Book", " ".join(words[-n:]), "name")
                if cand and cand != own_name:
                    return cand
    return None


def import_rows(profile_id, rows, dry_run=True, allow_prices=True, source="import"):
    """Match each row to a book (create it when missing), then add or update this business's offer.
    A book from another publisher keeps no selling price of its own (the publisher's price is shown)."""
    from book_marketplace.catalog.api.catalog import _catalog_row, _publisher_of, STORAGE_PLACES
    ptype = frappe.db.get_value("BusinessProfile", profile_id, "profile_type")
    out, counts = [], {"matched": 0, "created": 0, "updated": 0, "added": 0, "unchanged": 0, "error": 0}
    same_idx = None
    for i, raw in enumerate(rows[:MAX_ROWS], start=1):
        row = {k.strip().lower(): (v if v is not None else "") for k, v in (raw or {}).items() if k}
        row = {k: (v.strip() if isinstance(v, str) else v) for k, v in row.items()}
        title = row.get("title") or row.get("book")
        if not title:
            out.append({"row": i, "status": "error", "message": "title is required"}); counts["error"] += 1
            continue
        place = row.get("storage_place") or ""
        if place not in STORAGE_PLACES:
            out.append({"row": i, "status": "error", "message": "storage_place must be Shop or Warehouse"}); counts["error"] += 1
            continue
        book = _find_book(row)
        variant_from_item = None
        if not book:
            # the same title and author (or a Quran) from another publisher: a variant of the existing item
            if same_idx is None:
                same_idx = _same_item_index()
            item = _same_item(title, row.get("author"), same_idx)
            if not item:
                # another publisher's copy of a commentary that is already here: a variant of that commentary
                text_of = _commentary_target(title, None) or _bare_commentary_of(title, same_idx)
                item = _same_commentary(title, row.get("author"), text_of)
            if item:
                book = item
                variant_from_item = "" if dry_run else _publisher_variant(item, profile_id, title)
                if not dry_run and row.get("author") and \
                        frappe.db.get_value("BusinessProfile", profile_id, "business_name") == QADIMI_NAME:
                    frappe.db.set_value("Book", item, "author", row.get("author")[:100])   # details follow Qadimi's list
        new_book = not book
        if new_book:
            counts["created"] += 1
            if not dry_run:
                doc = frappe.get_doc({"doctype": "Book", "title": title[:140], "title_ur": (row.get("title_ur") or "")[:140] or None,
                                      "author": (row.get("author") or "")[:100] or None, "isbn": row.get("isbn") or None,
                                      "language": row.get("language") or "Urdu",
                                      "publisher": profile_id if ptype == "Publisher" else None,
                                      "book_type": "Single Volume", "global_visibility": 1})
                doc.insert(ignore_permissions=True)
                book = doc.name
                if same_idx is None:
                    same_idx = _same_item_index()
                text_of = _commentary_target(title, book) or _bare_commentary_of(title, same_idx)
                if text_of:
                    frappe.db.set_value("Book", book, "sharh_of", text_of, update_modified=False)
        else:
            counts["matched"] += 1
        variant = variant_from_item or row.get("variant_name") or None
        prices = {f: row.get(f) for f in PRICE_FIELDS if str(row.get(f) or "").strip() != ""}
        if prices and not allow_prices:
            prices = {}
        existing = frappe.db.get_value("Business Catalog Item", {"business_profile": profile_id, "book": book,
                                       "variant_name": variant} if variant else {"business_profile": profile_id, "book": book},
                                       ["name", "selling_price", "trade_price", "discount_percent", "is_active", "article_code", "shelf"],
                                       as_dict=True) if book else None
        if existing:
            change = {}
            own = _publisher_of(book) in ("", profile_id)
            if "selling_price" in prices and own and flt(prices["selling_price"]) != flt(existing.selling_price):
                change["selling_price"] = flt(prices["selling_price"]) or None
            if "trade_price" in prices and flt(prices["trade_price"]) != flt(existing.trade_price):
                change["trade_price"] = flt(prices["trade_price"]) or None
            if "discount_percent" in prices and flt(prices["discount_percent"]) != flt(existing.discount_percent):
                change["discount_percent"] = flt(prices["discount_percent"])
            for f in ("article_code", "shelf"):
                if row.get(f) and row.get(f) != (existing.get(f) or ""):
                    change[f] = row[f]
            if str(row.get("is_active") or "") in ("0", "1") and cint(row["is_active"]) != cint(existing.is_active):
                change["is_active"] = cint(row["is_active"])
            if change:
                counts["updated"] += 1
                if not dry_run:
                    frappe.db.set_value("Business Catalog Item", existing.name, change)
                    if own and ("selling_price" in change or "trade_price" in change) and frappe.db.get_value("Book", book, "publisher") == profile_id:
                        bdoc = frappe.get_doc("Book", book)
                        if "selling_price" in change:
                            bdoc.set_mrp = change["selling_price"]
                        if "trade_price" in change:
                            bdoc.trade_price = change["trade_price"]
                        bdoc.save(ignore_permissions=True)
                out.append({"row": i, "status": "updated", "book": book, "fields": sorted(change)})
            else:
                counts["unchanged"] += 1
                out.append({"row": i, "status": "unchanged", "book": book})
            continue
        counts["added"] += 1
        if not dry_run:
            doc = frappe.get_doc(_catalog_row(profile_id, book, prices.get("selling_price"), prices.get("trade_price"),
                                              prices.get("discount_percent"), row.get("shelf"), place))
            doc.variant_name = variant
            doc.article_code = row.get("article_code") or None
            if str(row.get("is_active") or "") == "0":
                doc.is_active = 0
            doc.insert(ignore_permissions=True)
        status = "new book + offer" if new_book else ("variant of existing item + offer" if variant_from_item is not None else "offer added")
        out.append({"row": i, "status": status, "book": book or title})
    return {"total": len(rows), "limited_to": MAX_ROWS if len(rows) > MAX_ROWS else None, "counts": counts,
            "results": out[:1000], "dry_run": bool(dry_run)}


@frappe.whitelist()
def import_catalog(profile_id, rows, dry_run=1):
    """The panel's import: rows are objects with the export's columns (title is required).
    First call with dry_run=1 to see what will happen, then dry_run=0 to apply.
    Prices are changed only by the business owner (or an administrator)."""
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.edit")
    if isinstance(rows, str):
        rows = frappe.parse_json(rows)
    if not isinstance(rows, list):
        frappe.throw(_("Rows must be a list."))
    owner = frappe.db.get_value("BusinessProfile", profile_id, "user") == frappe.session.user or "System Manager" in frappe.get_roles()
    has_prices = any(str((r or {}).get(f) or "").strip() for r in rows for f in PRICE_FIELDS)
    if has_prices and not owner and not cint(dry_run):
        frappe.throw(_("Only the owner of the business can change prices. Remove the price columns or ask the owner."),
                     frappe.PermissionError)
    result = import_rows(profile_id, rows, dry_run=bool(cint(dry_run)), allow_prices=owner)
    if not result["dry_run"]:
        frappe.db.commit()
    result["prices_ignored"] = bool(has_prices and not owner)
    return result
