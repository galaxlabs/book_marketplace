"""The standard book upload for publishers: a template built live from the masters, and its importer.

One row = one edition a publisher prints and sells. A row flows into the catalogue in one fixed order:
اصل کتاب (Work) → قسم (Book Expression) → ایڈیشن (Book + Edition of the same name, publisher = the uploader)
→ خصوصیات (one variant of that Book, from the attribute masters) → the publisher's own catalogue row (price, article code).

The template (download_template) is made on each download from the masters, so its dropdowns always hold the current
values. In its «فہرستیں» sheet each attribute list has yellow cells under it: a value the publisher writes there appears
in that column's dropdown at once (the lists are dynamic named ranges), and the importer adds it to the master marked
for review (needs_review, suggested_by). Fixed lists (قسم، زبان، ہاں/نہیں، درجہ بندی) have no yellow cells.
The importer always reports first (dry_run); nothing is saved until the publisher confirms.
"""
import io
import re

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from book_marketplace.catalog.matching import compact

QURAN_WORK_TITLE = "قرآن کریم"
MAX_ROWS = 3000
FIRST_ROW = 4          # rows 1-3: group, Urdu label, key (hidden)
NEW_CELLS = 100        # yellow cells under each attribute list for the publisher's own new values

# key, Urdu label, group, required, list (fixed list name, "attr:<Book Attribute>", "cat:<category type>" or None), note
COLUMNS = [
    ("article_code", "آرٹیکل نمبر", "شناخت", 0, None, "آپ کا اپنا کوڈ۔ اگلی بار اسی نمبر سے یہی ایڈیشن اپ ڈیٹ ہوگا۔"),
    ("isbn", "ISBN", "شناخت", 0, None, ""),
    ("work_title", "اصل کتاب کا نام", "اصل کتاب", 1, None, "صرف اصل نام، ترجمہ/شرح/جلد کے ذکر کے بغیر۔ مثال: صحیح البخاری"),
    ("work_author", "اصل مصنف", "اصل کتاب", 1, None, "القاب لکھیں یا نہ لکھیں، فرق نہیں۔ قرآن کریم کے لیے خالی۔"),
    ("commentary_of", "کس کتاب کی تفسیر/شرح ہے", "اصل کتاب", 0, None, "صرف بڑی مستقل تفسیر/شرح کے لیے، جیسے معارف القرآن → قرآن کریم"),
    ("expression_type", "قسم", "قسم", 0, "expr", "خالی = متن"),
    ("contributor_name", "مترجم / شارح / محشی", "قسم", 0, None, "قسم متن نہ ہو تو لازمی"),
    ("language", "زبان", "قسم", 1, "langs", ""),
    ("edition_title", "ٹائٹل پر چھپا نام", "ایڈیشن", 0, None, "خالی = اصل کتاب کا نام"),
    ("volume_count", "کل جلدیں", "ایڈیشن", 0, "number", ""),
    ("part", "حصہ / پارہ", "ایڈیشن", 0, "attr:حصہ", ""),
    ("page_count", "صفحات", "ایڈیشن", 0, "number", ""),
    ("publication_year", "سنِ اشاعت", "ایڈیشن", 0, "number", ""),
    ("kitabat", "کتابت", "خصوصیات", 0, "attr:کتابت کی قسم", ""),
    ("font", "رسم الخط / فونٹ", "خصوصیات", 0, "attr:رسم الخط / فونٹ", ""),
    ("printing", "پرنٹنگ", "خصوصیات", 0, "attr:پرنٹنگ کی قسم", ""),
    ("binding", "جلد", "خصوصیات", 0, "attr:جلد کا معیار", ""),
    ("paper", "کاغذ", "خصوصیات", 0, "attr:کاغذ کا معیار", ""),
    ("size", "سائز", "خصوصیات", 0, "attr:سائز", ""),
    ("feature", "خاص خصوصیت", "خصوصیات", 0, "attr:خصوصیت", ""),
    ("lines", "لائن", "قرآن کریم", 0, "attr:لائن", "صرف قرآن کریم"),
    ("airab", "اعراب", "قرآن کریم", 0, "attr:اعراب", ""),
    ("fragrance", "خوشبو", "قرآن کریم", 0, "attr:خوشبو", "صرف قرآن کریم"),
    ("surah_para", "سورت یا پارہ", "قرآن کریم", 0, "attr:سورت یا پارہ", "صرف قرآن کریم"),
    ("book_type", "کتاب کی قسم (شعبہ)", "درجہ بندی", 0, "cat:Book Type", "خالی = اصل کتاب سے"),
    ("subject", "موضوع", "درجہ بندی", 0, "cat:Subject", "خالی = اصل کتاب سے"),
    ("mrp", "قیمت (روپے)", "قیمت", 1, "number", "سرورق کی قیمت"),
    ("discount_percent", "رعایت %", "قیمت", 0, "number", ""),
    ("is_active", "فروخت کے لیے", "قیمت", 0, "yesno", "خالی = ہاں"),
]
KEYS = [c[0] for c in COLUMNS]
ATTR_OF = {c[0]: c[4][5:] for c in COLUMNS if c[4] and c[4].startswith("attr:")}

EXPRESSION_TYPES = ["متن", "ترجمہ", "شرح", "تلخیص", "حاشیہ", "تحقیق و تعلیق", "ترجمہ مع حاشیہ"]
ROLE_OF = {"ترجمہ": "مترجم", "شرح": "شارح", "تلخیص": "ملخص", "حاشیہ": "محشی", "تحقیق و تعلیق": "محقق",
           "ترجمہ مع حاشیہ": "مترجم"}
# Urdu label → (Book.language, Book Expression.language)
LANGUAGES = {"اردو": ("Urdu", "Urdu"), "عربی": ("Arabic", "Arabic"), "انگریزی": ("English", "English"),
             "عربی اردو": ("Urdu", "Urdu"), "فارسی": ("Other", "Persian"), "پشتو": ("Pashto", "Pashto"),
             "سندھی": ("Sindhi", "Sindhi"), "پنجابی": ("Punjabi", "Other"), "بلوچی": ("Balochi", "Other"),
             "رومن اردو": ("Roman Urdu", "Roman Urdu"), "دیگر": ("Other", "Other")}
YES, NO = "ہاں", "نہیں"
FIXED_LISTS = {"expr": EXPRESSION_TYPES, "langs": list(LANGUAGES), "yesno": [YES, NO]}

GROUP_FILL = {"شناخت": "D9E1F2", "اصل کتاب": "FCE4D6", "قسم": "FFF2CC", "ایڈیشن": "E2EFDA", "خصوصیات": "EDEDED",
              "قرآن کریم": "DDEBF7", "درجہ بندی": "F8CBAD", "قیمت": "C6E0B4"}

GUIDE = [
    "کتاب بازار: کتابیں ڈالنے کا سانچہ",
    "",
    "ہر قطار = آپ کا ایک ایڈیشن (جو چیز آپ چھاپتے اور بیچتے ہیں)۔ لال سرخی والے خانے لازمی ہیں، باقی جتنے معلوم ہوں۔",
    "زیادہ تر خانوں میں فہرست (ڈراپ ڈاؤن) ہے: صرف اسی میں سے چنیں۔",
    "",
    "فہرست میں آپ کی قدر نہیں؟ «فہرستیں» شیٹ کھولیں، اس خصوصیت کے کالم میں نیچے پیلے خانوں میں لکھ دیں (درمیان میں خالی خانہ نہ چھوڑیں)۔",
    "وہ اسی وقت اوپر کی فہرست میں آ جائے گی۔ اپ لوڈ پر ہماری ٹیم اسے جانچ لے گی۔",
    "قسم، زبان اور درجہ بندی کی فہرستیں بند ہیں؛ ان میں نئی قدر کے لیے ہم سے رابطہ کریں۔",
    "",
    "1) اصل کتاب: صرف اصل نام اور اصل مصنف، جیسے «صحیح البخاری»۔",
    "2) قسم: متن، ترجمہ، شرح، تلخیص، حاشیہ۔ متن نہ ہو تو مترجم/شارح/محشی کا نام لکھیں۔",
    "3) ایڈیشن: سرورق پر چھپا نام (خالی ہو تو اصل نام)، جلدیں، صفحات۔",
    "4) خصوصیات: کتابت، جلد، کاغذ، سائز۔ قرآن کریم کے لیے لائن، اعراب، خوشبو بھی۔",
    "5) قیمت: سرورق کی قیمت اور رعایت۔",
    "",
    "بڑی تفسیر/شرح جو خود مستقل کتاب ہو (معارف القرآن، فتح الباری): اسے اصل کتاب لکھیں اور «کس کتاب کی تفسیر/شرح ہے» میں اصل۔",
    "قرآن کریم کا ترجمہ: اصل کتاب «قرآن کریم»، قسم «ترجمہ»، مترجم کا نام۔",
    "",
    "اپ لوڈ پر پہلے جانچ کی رپورٹ آئے گی؛ آپ کی تصدیق کے بعد ہی کتابیں محفوظ ہوں گی۔",
    "اسی آرٹیکل نمبر سے دوبارہ اپ لوڈ کریں تو وہی ایڈیشن اپ ڈیٹ ہوگا۔",
]


# ---------- access ----------

def _assert_publisher(profile_id):
    from book_marketplace.auth.permissions import assert_access
    assert_access(profile_id, "catalog.edit")
    if frappe.db.get_value("BusinessProfile", profile_id, "profile_type") != "Publisher":
        frappe.throw(_("This upload is for publishers' own books."))


# ---------- masters ----------

def _attr_values(attr, profile_id=None):
    """Reviewed values of an attribute, plus the values this publisher suggested itself."""
    rows = frappe.get_all("Book Attribute Value", filters={"parent": attr, "parenttype": "Book Attribute"},
                          fields=["attribute_value", "needs_review", "suggested_by"], order_by="idx asc",
                          limit_page_length=0)
    return [r.attribute_value for r in rows if not r.needs_review or (profile_id and r.suggested_by == profile_id)]


_CHOICES = {}


def _category_choices(ctype):
    """{shown value: category name}. A subject is shown with its path in Urdu, section first:
    «مذہب و روحانیت › فقہ و عبادات › فقہ و اصولِ فقہ › اصولِ فقہ», so a short name like «رنگ» has its context."""
    if ctype in _CHOICES:
        return _CHOICES[ctype]
    rows = {r.name: r for r in frappe.get_all("Book Category", fields=["name", "category_name_ur", "parent_book_category", "section", "category_type"],
                                              limit_page_length=0)}
    ur = lambda n: (rows[n].category_name_ur or n) if n in rows else n
    out = {}
    for r in rows.values():
        if r.category_type != ctype or r.name == "کتابوں کی اقسام":
            continue
        if ctype != "Subject":
            out[ur(r.name)] = r.name
            continue
        parts, n, guard = [], r.name, 0
        while n and n in rows and guard < 12:
            parts.append(ur(n))
            if not rows[n].parent_book_category and rows[n].section:
                parts.append(ur(rows[n].section))
            n, guard = rows[n].parent_book_category, guard + 1
        out[" › ".join(reversed(parts))] = r.name
    _CHOICES[ctype] = dict(sorted(out.items()))
    return _CHOICES[ctype]


def _categories(ctype):
    return list(_category_choices(ctype))


def _lists(profile_id=None):
    out = dict(FIXED_LISTS)
    for key, label, group, req, lst, note in COLUMNS:
        if lst and lst.startswith("attr:"):
            out[lst] = _attr_values(lst[5:], profile_id)
        elif lst and lst.startswith("cat:"):
            out[lst] = _categories(lst[4:])
    return out


# ---------- template ----------

def _existing_rows(profile_id):
    """This publisher's own editions, one row each, so the file can be corrected and uploaded again."""
    books = frappe.db.sql("""select b.name, b.title, b.isbn, b.page_count, b.publication_year, b.volume_count, b.set_mrp,
            e.work, e.expression, i.article_code, i.discount_percent, i.is_active, i.variant_name, i.selling_price
        from tabBook b
        join `tabBusiness Catalog Item` i on i.book = b.name and i.business_profile = %(p)s
        left join tabEdition e on e.name = b.name
        where b.publisher = %(p)s order by b.title""", {"p": profile_id}, as_dict=True)
    if not books:
        return []
    works = {w.name: w for w in frappe.get_all("Work", filters={"name": ["in", list({b.work for b in books if b.work}) or [""]]},
                                                fields=["name", "title", "author", "commentary_of"], limit_page_length=0)}
    exprs = {x.name: x for x in frappe.get_all("Book Expression", filters={"name": ["in", list({b.expression for b in books if b.expression}) or [""]]},
                                                fields=["name", "expression_type", "contributor_name", "language"], limit_page_length=0)}
    attrs = {}
    for a in frappe.db.sql("""select v.parent, v.variant_name, a.attribute, a.attribute_value from tabBookVariant v
            join `tabBook Variant Attribute` a on a.parent = v.parent and a.variant_key = v.variant_key
            where v.parent in %(b)s""", {"b": tuple(b.name for b in books)}, as_dict=True):
        attrs.setdefault((a.parent, a.variant_name), {})[a.attribute] = a.attribute_value
    lang_ur = {}
    for k, (book_lang, _x) in LANGUAGES.items():
        lang_ur.setdefault(book_lang, k)
    out = []
    for b in books:
        w = works.get(b.work) or frappe._dict()
        x = exprs.get(b.expression) or frappe._dict()
        at = attrs.get((b.name, b.variant_name), {})
        row = {"article_code": b.article_code or "", "isbn": b.isbn or "", "work_title": w.title or b.title,
               "work_author": w.author or "", "commentary_of": frappe.db.get_value("Work", w.commentary_of, "title") if w.commentary_of else "",
               "expression_type": x.expression_type or "متن", "contributor_name": x.contributor_name or "",
               "language": lang_ur.get(frappe.db.get_value("Book", b.name, "language") or "Urdu", "اردو"),
               "edition_title": b.title, "volume_count": b.volume_count or "", "page_count": b.page_count or "",
               "publication_year": b.publication_year or "", "mrp": b.selling_price or b.set_mrp or "",
               "discount_percent": b.discount_percent or "", "is_active": YES if b.is_active else NO}
        for key, attr in ATTR_OF.items():
            row[key] = at.get(attr, "")
        out.append(row)
    return out


def build_template(profile_id=None, with_books=False):
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill, Protection
    from openpyxl.utils import get_column_letter, quote_sheetname
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    _CHOICES.clear()
    lists = _lists(profile_id)
    wb = Workbook()
    guide = wb.active
    guide.title = "ہدایات"
    guide.sheet_view.rightToLeft = True
    for i, line in enumerate(GUIDE, start=1):
        c = guide.cell(i, 1, line)
        c.alignment = Alignment(wrap_text=True)
        c.font = Font(bold=True, size=14) if i == 1 else Font(size=11)
    guide.column_dimensions["A"].width = 120
    ws = wb.create_sheet("کتابیں")
    ws.sheet_view.rightToLeft = True
    ls = wb.create_sheet("فہرستیں")
    ls.sheet_view.rightToLeft = True

    yellow = PatternFill("solid", fgColor="FFF2A8")
    names = {}
    for ci, (lname, values) in enumerate(lists.items(), start=1):
        col = get_column_letter(ci)
        title = lname.split(":", 1)[-1]
        title = {"expr": "قسم", "langs": "زبان", "yesno": "ہاں / نہیں", "Subject": "موضوع", "Book Type": "کتاب کی قسم"}.get(title, title)
        h = ls.cell(1, ci, title)
        h.font = Font(bold=True)
        extendable = lname.startswith("attr:")
        ls.cell(2, ci, "نئی قدر: نیچے پیلے خانوں میں" if extendable else "بند فہرست").font = Font(size=8, color="808080")
        for ri, v in enumerate(values, start=3):
            ls.cell(ri, ci, v)
        end = len(values) + 2
        if extendable:
            for ri in range(end + 1, end + 1 + NEW_CELLS):
                cell = ls.cell(ri, ci)
                cell.fill = yellow
                cell.protection = Protection(locked=False)
            end += NEW_CELLS
        ls.column_dimensions[col].width = 60 if lname == "cat:Subject" else 24
        dn = f"KB_LIST_{ci}"
        ref = f"{quote_sheetname(ls.title)}!${col}$3"
        rng = f"{quote_sheetname(ls.title)}!${col}$3:${col}${max(end, 3)}"
        # the list grows with what is written under it (no gaps): OFFSET over the filled cells
        wb.defined_names[dn] = DefinedName(dn, attr_text=f"OFFSET({ref},0,0,MAX(1,COUNTA({rng})),1)")
        names[lname] = dn
    ls.protection.sheet = True
    ls.freeze_panes = "A3"

    last = FIRST_ROW + MAX_ROWS
    for ci, (key, label, group, req, lst, note) in enumerate(COLUMNS, start=1):
        col = get_column_letter(ci)
        fill = PatternFill("solid", fgColor=GROUP_FILL[group])
        g = ws.cell(1, ci, group)
        g.fill, g.font = fill, Font(bold=True)
        h = ws.cell(2, ci, label + (" *" if req else ""))
        h.fill = fill
        h.font = Font(bold=True, color="C00000" if req else "000000")
        h.alignment = Alignment(wrap_text=True, vertical="center")
        if note:
            h.comment = Comment(note, "Kitab Bazaar")
        ws.cell(3, ci, key).font = Font(size=8, color="808080")
        ws.column_dimensions[col].width = 45 if key == "subject" else (28 if key in ("work_title", "edition_title", "work_author") else 15)
        if lst == "number":
            dv = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0", allow_blank=True,
                                showErrorMessage=True, errorTitle="صرف عدد", error="یہاں صرف عدد لکھیں۔")
        elif lst:
            dv = DataValidation(type="list", formula1=names[lst], allow_blank=True, showErrorMessage=True,
                                errorTitle="فہرست سے چنیں",
                                error="یہ قدر فہرست میں نہیں۔ فہرست سے چنیں، یا «فہرستیں» شیٹ میں پیلے خانے میں نئی قدر لکھیں۔")
        else:
            continue
        ws.add_data_validation(dv)
        dv.add(f"{col}{FIRST_ROW}:{col}{last}")
    ws.row_dimensions[2].height = 34
    ws.row_dimensions[3].hidden = True
    ws.freeze_panes = ws.cell(FIRST_ROW, 4)
    if with_books and profile_id:
        for ri, row in enumerate(_existing_rows(profile_id), start=FIRST_ROW):
            for ci, key in enumerate(KEYS, start=1):
                if row.get(key) not in (None, ""):
                    ws.cell(ri, ci, row[key])
    wb.active = 1
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@frappe.whitelist()
def download_template(profile_id, with_books=0):
    """The template as an .xlsx download, made now from the masters. with_books=1 fills in this publisher's own editions."""
    _assert_publisher(profile_id)
    data = build_template(profile_id, cint(with_books))
    frappe.response["filename"] = f"kitab-bazaar-books-{now_datetime().strftime('%Y%m%d')}.xlsx"
    frappe.response["filecontent"] = data
    frappe.response["type"] = "binary"


# ---------- reading a filled file ----------

def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def read_workbook(content):
    """(rows, new_values): the data rows by key, and the values written in the yellow cells of each attribute list."""
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(content), data_only=True)
    if "کتابیں" not in wb.sheetnames:
        frappe.throw(_("This is not the Kitab Bazaar template (sheet «کتابیں» is missing)."))
    ws = wb["کتابیں"]
    keys = [_cell(c.value) for c in ws[3]]
    if "work_title" not in keys:
        frappe.throw(_("Row 3 of the sheet was changed: download the template again."))
    rows = []
    for ri, r in enumerate(ws.iter_rows(min_row=FIRST_ROW, values_only=True), start=FIRST_ROW):
        row = {k: _cell(v) for k, v in zip(keys, r) if k}
        if any(row.values()):
            row["_row"] = ri
            rows.append(row)
        if len(rows) > MAX_ROWS:
            break
    new_values = {}
    if "فہرستیں" in wb.sheetnames:
        ls = wb["فہرستیں"]
        by_title = {lst[5:]: lst for lst in {c[4] for c in COLUMNS if c[4] and c[4].startswith("attr:")}}
        for col in ls.iter_cols(min_row=1, values_only=True):
            title = _cell(col[0])
            if title in by_title:
                new_values[title] = [v for v in (_cell(x) for x in col[2:]) if v]
    return rows, new_values


# ---------- matching ----------

def _author_key(author):
    from book_marketplace.catalog.api.catalog import _norm_author
    return compact(_norm_author(author))


TITLE_WORDS = {"الحدیث", "الاسلام", "امام", "حکیم", "الامت", "محدث", "مفسر", "فقیہ", "پیر", "سید", "علامہ", "رحمہ", "اللہ", "علیہ"}


def _author_words(author):
    from book_marketplace.catalog.api.catalog import _norm_author
    from book_marketplace.catalog.matching import normalize
    return {w for w in normalize(_norm_author(author)).split() if w not in TITLE_WORDS and len(w) > 1}


def _same_author(a, b):
    """Same person when the shorter name's words (titles removed) all appear in the longer one.
    «شیخ الحدیث مولانا محمد زکریا» = «مولانا محمد زکریا کاندھلوی». An empty name on either side does not decide."""
    x, y = _author_words(a), _author_words(b)
    if not x or not y:
        return None
    small, big = (x, y) if len(x) <= len(y) else (y, x)
    return small <= big and (len(small) >= 2 or small == big)


class _Index:
    """Works, expressions and this publisher's editions, loaded once per upload."""

    def __init__(self, profile_id):
        self.profile = profile_id
        self.works = {}
        for w in frappe.get_all("Work", fields=["name", "title", "author", "title_compact", "author_compact"], limit_page_length=0):
            self.works.setdefault(w.title_compact or compact(w.title), []).append(w)
        self.exprs = {}
        for x in frappe.get_all("Book Expression", fields=["name", "work", "expression_type", "contributor_name"], limit_page_length=0):
            self.exprs.setdefault((x.work, x.expression_type), []).append(x)
        # books not yet in the framework (no Edition): found by title and author, they get their Work when used
        self.loose = {}
        for b in frappe.db.sql("""select b.name, b.title, b.author, b.language, b.publisher, b.isbn, b.set_mrp from tabBook b
                where not exists (select 1 from tabEdition e where e.name = b.name)""", as_dict=True):
            self.loose.setdefault(compact(b.title), []).append(b)
        self.by_code = {}
        self.by_title = {}
        for r in frappe.db.sql("""select i.name item, i.book, i.article_code, i.variant_name, b.title from `tabBusiness Catalog Item` i
                join tabBook b on b.name = i.book where i.business_profile = %s and b.publisher = %s""",
                               (profile_id, profile_id), as_dict=True):
            if r.article_code:
                self.by_code[r.article_code.strip().lower()] = r
            self.by_title.setdefault(compact(r.title), []).append(r)

    def work(self, title, author):
        key = compact(title)
        if key == compact(QURAN_WORK_TITLE):
            hits = self.works.get(key) or []
            return hits[0].name if hits else None
        for w in self.works.get(key, []):
            if _same_author(author, w.author) is not False:
                return w.name
        return None

    def loose_book(self, title, author):
        """An existing book outside the framework with this title and a matching author (None for the Quran)."""
        key = compact(title)
        if key == compact(QURAN_WORK_TITLE):
            return None
        for b in self.loose.get(key, []):
            if _same_author(author, b.author):
                return b
        return None

    def expression(self, work, etype, contributor):
        for x in self.exprs.get((work, etype), []):
            if etype == "متن" or _same_author(contributor, x.contributor_name):
                return x.name
        return None

    def edition(self, row):
        code = (row.get("article_code") or "").strip().lower()
        if code:
            return self.by_code.get(code)
        hits = self.by_title.get(compact(row.get("edition_title"))) or []
        return hits[0] if len(hits) == 1 else None   # a title is a match only when it names one own edition


def _check_row(row, lists, new_values):
    """Fills defaults and returns the list of problems with this row."""
    errs = []
    row["expression_type"] = row.get("expression_type") or "متن"
    row["edition_title"] = row.get("edition_title") or row.get("work_title") or ""
    row["is_active"] = row.get("is_active") or YES
    is_quran = compact(row.get("work_title")) == compact(QURAN_WORK_TITLE)
    if not row.get("work_title"):
        errs.append("اصل کتاب کا نام لازمی ہے")
    if not row.get("work_author") and not is_quran:
        errs.append("اصل مصنف لازمی ہے")
    if not row.get("language"):
        errs.append("زبان لازمی ہے")
    if not row.get("mrp"):
        errs.append("قیمت لازمی ہے")
    if row["expression_type"] != "متن" and not row.get("contributor_name"):
        errs.append(f"قسم «{row['expression_type']}» کے ساتھ مترجم/شارح کا نام لازمی ہے")
    for key, label, group, req, lst, note in COLUMNS:
        v = row.get(key)
        if not v or not lst:
            continue
        if lst == "number":
            try:
                if flt(v) < 0 or not re.fullmatch(r"\d+(\.\d+)?", v):
                    raise ValueError
            except ValueError:
                errs.append(f"«{label}» میں صرف عدد: {v}")
        elif lst.startswith("cat:"):
            choices = _category_choices(lst[4:])
            if v in choices:
                row[key] = choices[v]          # the shown path → the category's own name
            elif v not in choices.values():
                errs.append(f"«{label}» کی قدر فہرست میں نہیں: {v}")
        elif v not in lists.get(lst, []):
            if lst.startswith("attr:") and v in new_values.get(lst[5:], []):
                row.setdefault("_new", []).append((lst[5:], v))
            else:
                errs.append(f"«{label}» کی قدر فہرست میں نہیں: {v}")
    if row.get("discount_percent") and flt(row["discount_percent"]) > 100:
        errs.append("رعایت 100 سے زیادہ نہیں ہو سکتی")
    return errs


# ---------- saving ----------

def _add_value(attr, value, profile_id):
    """A new value from the publisher's yellow cells: added to the master, marked for review."""
    if frappe.db.exists("Book Attribute Value", {"parent": attr, "attribute_value": value}):
        return
    doc = frappe.get_doc("Book Attribute", attr)
    used = {v.abbr for v in doc.book_attribute_values}
    n = len(used) + 1
    while f"N{n}" in used:
        n += 1
    doc.append("book_attribute_values", {"attribute_value": value, "attribute_value_ur": value, "abbr": f"N{n}",
                                         "needs_review": 1, "suggested_by": profile_id})
    doc.save(ignore_permissions=True)


def _ensure_publisher_value(profile_id):
    name = (frappe.db.get_value("BusinessProfile", profile_id, "business_name") or profile_id)[:140]
    if not frappe.db.exists("Book Attribute Value", {"parent": "ناشر", "attribute_value": name}):
        doc = frappe.get_doc("Book Attribute", "ناشر")
        used = {v.abbr for v in doc.book_attribute_values}
        n = len(used) + 1
        while f"P{n}" in used:
            n += 1
        doc.append("book_attribute_values", {"attribute_value": name, "attribute_value_ur": name, "abbr": f"P{n}"})
        doc.save(ignore_permissions=True)
    return name


def _save_work(idx, row):
    work = idx.work(row["work_title"], row.get("work_author"))
    if work:
        return work, False
    old = idx.loose_book(row["work_title"], row.get("work_author"))
    lang = LANGUAGES.get(row["language"], ("Other", "Other"))[0]
    doc = frappe.get_doc({"doctype": "Work", "title": row["work_title"][:140], "author": (row.get("work_author") or "-")[:140],
                          "language": lang, "title_compact": compact(row["work_title"]),
                          "author_compact": compact(row.get("work_author") or "")})
    if row.get("commentary_of"):
        target = idx.work(row["commentary_of"], None)
        if target:
            doc.commentary_of = target
            doc.relation_type = "تفسیر" if compact(row["commentary_of"]) == compact(QURAN_WORK_TITLE) else "شرح"
    doc.insert(ignore_permissions=True)
    if old:
        # the existing book joins the framework: its own Edition under this Work, as the text (متن)
        frappe.get_doc({"doctype": "Edition", "name": old.name, "work": doc.name, "publisher": old.publisher or None,
                        "isbn": old.isbn or None, "mrp": old.set_mrp, "visibility": "public"}).insert(ignore_permissions=True, ignore_links=True)
        idx.loose[compact(old.title)] = [b for b in idx.loose.get(compact(old.title), []) if b.name != old.name]
    idx.works.setdefault(doc.title_compact, []).append(frappe._dict(name=doc.name, title=doc.title, author=doc.author,
                                                                     title_compact=doc.title_compact))
    return doc.name, True


def _save_expression(idx, work, row):
    etype = row["expression_type"]
    x = idx.expression(work, etype, row.get("contributor_name"))
    if x:
        return x, False
    contributor = row.get("contributor_name") or ""
    title = row["work_title"] if etype == "متن" else f"{row['work_title']} ({etype}: {contributor})"
    doc = frappe.get_doc({"doctype": "Book Expression", "work": work, "expression_type": etype, "expression_title": title[:140],
                          "language": LANGUAGES.get(row["language"], ("Other", "Other"))[1],
                          "contributor_name": contributor or None, "contributor_role": ROLE_OF.get(etype)})
    doc.insert(ignore_permissions=True)
    idx.exprs.setdefault((work, etype), []).append(frappe._dict(name=doc.name, work=work, expression_type=etype,
                                                                 contributor_name=contributor))
    return doc.name, True


def _book_name(title, publisher_name):
    base = f"{title.strip()} - {publisher_name}"[:135]
    name, n = base, 2
    while frappe.db.exists("Book", name) or frappe.db.exists("Edition", name):
        name = f"{base} ({n})"
        n += 1
    return name


def _classify(book, work, row):
    """Book type and subject from the row; when empty, the classification other books of the same work carry."""
    cats = [row[k] for k in ("book_type", "subject") if row.get(k)]
    if not cats:
        cats = frappe.db.sql_list("""select distinct c.category from tabBookClassification c join tabEdition e on e.name = c.parent
            where c.parenttype = 'Book' and e.work = %s and c.parent != %s""", (work, book))
    doc = frappe.get_doc("Book", book)
    have = {c.category for c in doc.get("classifications") or []}
    added = False
    for c in cats:
        if c not in have and frappe.db.exists("Book Category", c):
            doc.append("classifications", {"category": c})
            added = True
    if added:
        doc.save(ignore_permissions=True)


def _save_variant(book, row, publisher_name):
    """The edition's attributes as the one variant of its Book. Returns the variant name (None without attributes)."""
    attrs = [(ATTR_OF[k], row[k]) for k in ATTR_OF if row.get(k)]
    doc = frappe.get_doc("Book", book)
    old_keys = {v.variant_key for v in doc.get("variants") or []}
    if not attrs:
        return None
    attrs.append(("ناشر", publisher_name))
    want = sorted(attrs)
    by_key = {}
    for a in doc.get("variant_attributes") or []:
        by_key.setdefault(a.variant_key, []).append((a.attribute, a.attribute_value))
    for key, have in by_key.items():
        if sorted(have) == want:
            return frappe.db.get_value("BookVariant", {"parent": book, "variant_key": key}, "variant_name")
    key = sorted(old_keys)[0] if len(old_keys) == 1 else frappe.generate_hash(length=10)
    if key not in old_keys:
        doc.append("variants", {"variant_key": key, "is_default": 1})
    doc.set("variant_attributes", [a for a in doc.get("variant_attributes") or [] if a.variant_key != key])
    for a, v in attrs:
        doc.append("variant_attributes", {"variant_key": key, "attribute": a, "attribute_value": v})
    doc.save(ignore_permissions=True)
    name = frappe.db.get_value("BookVariant", {"parent": book, "variant_key": key}, "variant_name")
    frappe.db.sql("update tabBookVariant set variant_name_urdu=%s where parent=%s and variant_key=%s",
                  (row["edition_title"][:140], book, key))
    return name


def _save_row(idx, row, publisher_name):
    """Returns (status, book)."""
    profile = idx.profile
    for attr, value in row.get("_new", []):
        _add_value(attr, value, profile)
    work, _w = _save_work(idx, row)
    expr, _x = _save_expression(idx, work, row)
    lang = LANGUAGES.get(row["language"], ("Other", "Other"))[0]
    found = idx.edition(row)
    fields = {"title": row["edition_title"][:140], "author": (row.get("work_author") or "")[:100] or None,
              "language": lang, "isbn": row.get("isbn") or None, "set_mrp": flt(row["mrp"]),
              "page_count": cint(row.get("page_count")) or None, "publication_year": cint(row.get("publication_year")) or None,
              "volume_count": cint(row.get("volume_count")) or None,
              "book_type": "Multi Volume" if cint(row.get("volume_count")) > 1 else "Single Volume"}
    if found:
        book = found.book
        doc = frappe.get_doc("Book", book)
        doc.update({k: v for k, v in fields.items() if v not in (None, "")})
        doc.save(ignore_permissions=True)
        status = "updated"
    else:
        doc = frappe.get_doc({"doctype": "Book", **fields, "publisher": profile, "global_visibility": 1})
        doc.insert(ignore_permissions=True, set_name=_book_name(row["edition_title"], publisher_name))
        book = doc.name
        status = "created"
    ed = {"work": work, "expression": expr, "publisher": profile, "isbn": row.get("isbn") or None,
          "edition_year": cint(row.get("publication_year")) or None, "volume_count": cint(row.get("volume_count")) or None,
          "mrp": flt(row["mrp"]), "visibility": "public", "created_by": profile}
    if frappe.db.exists("Edition", book):
        frappe.db.set_value("Edition", book, {k: v for k, v in ed.items() if v is not None})
    else:
        frappe.get_doc({"doctype": "Edition", "name": book, **ed}).insert(ignore_permissions=True, ignore_links=True)
    _classify(book, work, row)
    variant = _save_variant(book, row, publisher_name)
    if not row.get("article_code"):
        row["article_code"] = (found.article_code if found else "") or f"KB-{frappe.generate_hash(length=6).upper()}"
    item = {"selling_price": flt(row["mrp"]), "discount_percent": flt(row.get("discount_percent")),
            "article_code": row.get("article_code") or None, "variant_name": variant,
            "is_active": 0 if row.get("is_active") == NO else 1}
    existing = found.item if found else frappe.db.get_value("Business Catalog Item", {"business_profile": profile, "book": book}, "name")
    if existing:
        frappe.db.set_value("Business Catalog Item", existing, item)
    else:
        frappe.get_doc({"doctype": "Business Catalog Item", "business_profile": profile, "book": book, **item}).insert(ignore_permissions=True)
    code = (row.get("article_code") or "").strip().lower()
    if code:
        idx.by_code[code] = frappe._dict(book=book, item=existing or frappe.db.get_value(
            "Business Catalog Item", {"business_profile": profile, "book": book}, "name"))
    return status, book


def import_book_rows(profile_id, rows, new_values=None, dry_run=True):
    """Check every row, then (dry_run off) save the good ones. Rows with problems are never saved."""
    _CHOICES.clear()
    new_values = new_values or {}
    lists = _lists(profile_id)
    idx = _Index(profile_id)
    publisher_name = None if dry_run else _ensure_publisher_value(profile_id)
    counts = {"new": 0, "update": 0, "error": 0, "new_work": 0, "new_value": 0}
    seen_codes, out = set(), []
    for n, raw in enumerate(rows[:MAX_ROWS], start=1):
        row = {k: _cell(v) for k, v in (raw or {}).items() if k in KEYS}
        line = raw.get("_row") or n
        errs = _check_row(row, lists, new_values)
        code = (row.get("article_code") or "").lower()
        if code and code in seen_codes:
            errs.append(f"آرٹیکل نمبر {row['article_code']} فائل میں دو بار ہے")
        seen_codes.add(code)
        if errs:
            counts["error"] += 1
            out.append({"row": line, "status": "error", "title": row.get("edition_title") or row.get("work_title") or "",
                        "problems": errs})
            continue
        found = idx.edition(row)
        work = idx.work(row["work_title"], row.get("work_author"))
        res = {"row": line, "title": row["edition_title"], "status": "update" if found else "new",
               "work": "موجود" if work else ("پرانی کتاب سے جڑے گی" if idx.loose_book(row["work_title"], row.get("work_author")) else "نئی اصل کتاب"),
               "new_values": [f"{a}: {v}" for a, v in row.get("_new", [])]}
        counts["update" if found else "new"] += 1
        counts["new_work"] += 0 if work or idx.loose_book(row["work_title"], row.get("work_author")) else 1
        counts["new_value"] += len(row.get("_new", []))
        if not dry_run:
            frappe.db.savepoint("upload_row")
            try:
                status, book = _save_row(idx, row, publisher_name)
                res["book"] = book
            except Exception as e:
                frappe.db.rollback(save_point="upload_row")
                counts["error"] += 1
                counts["update" if found else "new"] -= 1
                res.update(status="error", problems=[str(e)[:200]])
        out.append(res)
    return {"total": len(rows), "counts": counts, "rows": out, "dry_run": bool(dry_run),
            "limited_to": MAX_ROWS if len(rows) > MAX_ROWS else None}


@frappe.whitelist()
def upload_books(profile_id, file_url, dry_run=1):
    """A filled template uploaded through Frappe's upload_file. dry_run=1 (default) only reports."""
    _assert_publisher(profile_id)
    fname = frappe.db.get_value("File", {"file_url": file_url}, "name")
    if not fname:
        frappe.throw(_("File not found."), frappe.DoesNotExistError)
    fdoc = frappe.get_doc("File", fname)
    if fdoc.owner != frappe.session.user and "System Manager" not in frappe.get_roles():
        frappe.throw(_("Not your file."), frappe.PermissionError)
    rows, new_values = read_workbook(fdoc.get_content())
    dry = cint(dry_run) != 0
    result = import_book_rows(profile_id, rows, new_values, dry_run=dry)
    if not dry:
        frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": "BusinessProfile",
                        "reference_name": profile_id,
                        "content": f"Book upload by {frappe.session.user}: {result['counts']}"}).insert(ignore_permissions=True)
    return result
