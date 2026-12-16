"""The same book from other publishers (2026-12-17).

Three lists for a book page (Quran items have their own comparison, cross_publisher_quran_matches):
- same_book:    linked to the same Work, or the same title and the same author (titles and
                honorifics such as مولانا، مفتی، ؒ ignored, or the same author profile).
- maybe:        the same title, but one of the two books has no author written.
- other_author: the same title by a different author (shown with the author, never merged).
Nothing is linked or changed here; it only reads.
"""
import re

import frappe

from book_marketplace.catalog.matching import compact

INDEX_KEY = "kb_same_title_index_v1"
INDEX_SECONDS = 6 * 3600
LIMIT = 60

HONORIFICS = [
	"رحمۃ اللہ علیہ", "رحمة الله عليه", "رحمہ اللہ", "رحمه الله", "دامت برکاتہم", "دامت برکاتھم", "مدظلہ العالی", "مدظلہ",
	"حضرت", "مولانا", "مولوی", "مفتی", "علامہ", "شیخ الحدیث", "شیخ", "امام", "ڈاکٹر", "پروفیسر", "حافظ", "قاری", "سید", "صاحب",
	"hazrat", "maulana", "molana", "mufti", "allama", "shaykh", "sheikh", "imam", "dr", "prof", "syed", "sayyid",
]
_PART_WORDS = re.compile(r"اول|دوم|سوم|چہارم|پنجم|حصہ|جلد|پارہ|part|vol|\d|[۰-۹]", re.I)


def norm_title(s):
	"""Title key: no diacritics, unified letters, no spaces or punctuation. Bracketed notes are dropped
	unless they name a part or volume (another part is another book)."""
	s = re.sub(r"[ً-ٰٟ]", "", s or "")
	s = re.sub(r"\(([^)]*)\)|\[([^\]]*)\]", lambda m: m.group(0) if _PART_WORDS.search(m.group(0)) else " ", s)
	s = s.replace("ۃ", "ة").replace("ۂ", "ہ").replace("ي", "ی").replace("ك", "ک").replace("ى", "ی")
	return re.sub(r"[\s\-–_،,.:؛;\"\x27/]+", "", s).lower()


def author_key(name):
	"""Author key: the name without titles and honorifics."""
	s = re.sub(r"[ً-ٰٟؒؓؔؕ]", "", (name or "").lower())
	s = re.sub(r"\(رح\)|\bرح\b", " ", s)
	for h in sorted(HONORIFICS, key=len, reverse=True):
		s = re.sub(r"(?<![\w])" + re.escape(h) + r"(?![\w])\.?", " ", s)
	return compact(s)


def _title_index():
	idx = frappe.cache().get_value(INDEX_KEY)
	if idx is not None:
		return idx
	groups = {}
	for name, title in frappe.db.sql(
		"select name, title from `tabBook` where global_visibility = 1 and ifnull(publisher, \"\") != \"\""
	):
		key = norm_title(title)
		if key:
			groups.setdefault(key, []).append(name)
	idx = {k: v for k, v in groups.items() if len(v) > 1}
	frappe.cache().set_value(INDEX_KEY, idx, expires_in_sec=INDEX_SECONDS)
	return idx


@frappe.whitelist(allow_guest=True)
def other_publishers(book_id):
	empty = {"same_book": [], "maybe": [], "other_author": []}
	book_id = str(book_id or "").strip()
	if not book_id:
		return empty
	book = frappe.db.get_value(
		"Book", book_id,
		["name", "title", "author", "author_profile", "publisher", "item_world", "global_visibility"],
		as_dict=True,
	)
	if not book or not book.global_visibility or book.item_world == "قرآن کریم":
		return empty

	work = frappe.db.get_value("Edition", book.name, "work")
	same_work = set()
	if work:
		same_work = {n for (n,) in frappe.db.sql("select name from `tabEdition` where work = %s", (work,))}
	same_title = set(_title_index().get(norm_title(book.title), []))
	names = (same_work | same_title) - {book.name}
	if not names:
		return empty

	rows = frappe.db.sql(
		"""select b.name, b.title, b.title_en, b.author, b.author_profile, b.publisher, b.language, b.binding,
		          b.page_count, b.set_mrp, b.cover_image, p.business_name as publisher_name
		   from `tabBook` b left join `tabBusinessProfile` p on p.name = b.publisher
		   where b.name in %(names)s and b.global_visibility = 1 and ifnull(b.publisher, "") != ""
		     and b.publisher != %(pub)s""",
		{"names": tuple(names), "pub": book.publisher or ""},
		as_dict=True,
	)
	mine = author_key(book.author)
	out = {"same_book": [], "maybe": [], "other_author": []}
	for r in rows:
		theirs = author_key(r.author)
		if r.name in same_work or (book.author_profile and r.author_profile == book.author_profile) or (mine and theirs == mine):
			group = "same_book"
		elif not mine or not theirs:
			group = "maybe"
		else:
			group = "other_author"
		out[group].append({
			"book": r.name,
			"title": r.title or r.name,
			"title_en": r.title_en or "",
			"author": r.author or "",
			"publisher": r.publisher,
			"publisher_name": r.publisher_name or r.publisher,
			"language": r.language or "",
			"binding": r.binding or "",
			"pages": r.page_count or None,
			"price": r.set_mrp or None,
			"cover_image": r.cover_image or "",
		})
	for group in out.values():
		group.sort(key=lambda x: (x["price"] is None, x["price"] or 0, x["publisher_name"]))
		del group[LIMIT:]
	return out
