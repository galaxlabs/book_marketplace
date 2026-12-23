"""Language rules of the catalogue auditor. The written standard is ref/CATALOG-AUDITOR-STANDARD.md.

decide_language() is pure: same input, same answer, no network and no Gemini.
  high   -> the auditor writes it
  review -> never written, only listed for the owner
  None   -> nothing to say (language is already right, or there is no evidence)
"""
import html
import json
import os
import re
from collections import Counter

ARABIC_CH = re.compile(r"[\u0600-\u06FF]")
LATIN_CH = re.compile(r"[A-Za-z\u00C0-\u024F]")
# ہ ی ک are not evidence: old audits wrote them into Arabic titles
URDU_ONLY = re.compile(r"[ٹڈڑںےۓگچپژھ]")
URDU_WORD = re.compile(r"(?<!\S)(کا|کی|کو|سے|میں|اور|پر|نے|ہے|ہیں|برائے|اردو)(?!\S)")
SHOP_WORD = re.compile(r"(?<!\S)(حصہ|جلد|مترجم|مکمل|سیٹ|عدد)(?!\S)")  # the shop's note, not the book's language
OTHER_LETTERS = re.compile(r"[ټډړږښڼېۍګڄڃڇڦڪڳڱڻٻڀٺٽٿڏڊڌ]")  # Pashto, Sindhi
ARABIC_SPELLING = re.compile(r"[يكةىأإ]")
ARABIC_AL = re.compile(r"(?<!\S)[وفبك]?(?:ال|لل)\w{2,}")
ARABIC_WORD = re.compile(r"(?<!\S)(في|فی|من|على|علی|إلى|الى|الی|عن|التي|الذي|بين|هذا|هذه|كيف|لماذا|ابن|أبي)(?!\S)")

LANGS = {
    "arabic": "Arabic", "arabi": "Arabic", "عربی": "Arabic", "عربي": "Arabic",
    "english": "English", "eng": "English", "انگریزی": "English", "انگلش": "English",
    "urdu": "Urdu", "اردو": "Urdu", "french": "French", "فرانسیسی": "French", "spanish": "Spanish",
    "turkish": "Turkish", "german": "German", "pashto": "Pashto", "پشتو": "Pashto",
    "sindhi": "Sindhi", "سندھی": "Sindhi", "hindi": "Hindi", "bengali": "Bengali", "bangla": "Bengali",
    "persian": "Persian", "farsi": "Persian", "فارسی": "Persian",
    "punjabi": "Punjabi", "balochi": "Balochi", "roman urdu": "Roman Urdu",
}
_L = "|".join(sorted(map(re.escape, LANGS), key=len, reverse=True))
# a language name standing alone between separators, brackets or the ends: «... - Arabic», «... (عربی)»
# but not part of a name: «Mureed-e-Hindi», «Ibn al-Arabi»
MARKER = re.compile(rf"(?:(?<![-\s][eio])(?<!\b[ae]l)[-–—|(\[،,:])\s*({_L})\s*(?=[-–—|)\]،,]|$)", re.I)
MENTION = re.compile(rf"(?<!\w)({_L})(?!\w)", re.I)
DESC_FIELD = re.compile(rf"\blanguage\s*[:：]\s*({_L})(?!\w)(.{{0,30}})", re.I)

EN_WORDS = set("""the of and for to in how your you is are with from a an my our what who why when about on it his her their
guide book books story stories children kids child history learn learning life prophet prophets prayer women woman muslim
muslims islamic series introduction beginners understanding world names great best new first one all complete day school
grade level workbook activity english teacher students science studies social""".split())
EN_FUNCTION = set("the of and for to in how your you are with from my our what who why when about their his her".split())
ROMAN = set("""ka ki ke kay ko se say mein mai aur hai hain ul ur un us ud ush wa bin ibn kitab tafseer tafsir sharah sharh masail
fazail seerat khutbat e o fi min tareekh islahi hazrat maulana ahkam aur kia kya hum tum""".split())
PERSIAN = re.compile(r"[گچپژ]|(?<!\S)(و|از|در|به|را|که|برای|این|آن|است|با|تا|یک|هر|بر|چه|چرا|چگونه|من|ما|خود|نویسنده|author)(?!\S)|(?<!\S)(می|نمی)[\s\u200c]|ها(?:ی|یی)?(?!\w)|[\u200c]")
MUSHAF = re.compile(r"\b(para|parah|separah?|sipara|mushaf|qaida|surah|\d+\s*-?\s*lines?)\b|قرآن\S*\s*(کریم|مجید|پاک)|القرآن\s*الکریم|پارہ|سپارہ|سیپارہ|قاعدہ", re.I)


def _script(t):
    a, l = len(ARABIC_CH.findall(t)), len(LATIN_CH.findall(t))
    if not a + l:
        return "none"
    return "arabic" if a > 2 * l else "latin" if l > 2 * a else "mixed"


def _clean(t):
    return re.sub(r"\s+", " ", html.unescape(html.unescape(t or ""))).strip()


def has_urdu(t):
    return bool(URDU_ONLY.search(t) or URDU_WORD.search(t) or SHOP_WORD.search(t))


def urdu_grammar(t):
    """Urdu evidence in the name itself, outside brackets and shop notes."""
    core = re.sub(r"[(\[].*?[)\]]", " ", t)
    return bool(URDU_WORD.search(core) or URDU_ONLY.search(core))


def looks_arabic(title, title_ur=""):
    """Arabic spelling AND Arabic grammar, and nothing Urdu."""
    core = re.sub(r"[(\[].*?[)\]]", " ", title)
    raw = f"{core} {title_ur}"
    if has_urdu(raw) or OTHER_LETTERS.search(raw):
        return False
    return bool(ARABIC_SPELLING.search(raw) and (len(ARABIC_AL.findall(core)) >= 2 or ARABIC_WORD.search(core)))


def decide_language(book, arabic_publisher=False, iran_publisher=False):
    """-> (language, "high"|"review", reason) or None. book: title, title_ur, description, language, item_world."""
    title, cur = _clean(book.get("title")), book.get("language") or ""
    if not title or (book.get("item_world") or "کتاب") != "کتاب" or MUSHAF.search(title):
        return None
    title_ur = _clean(book.get("title_ur"))
    desc = _clean(re.sub(r"<[^>]+>", " ", book.get("description") or ""))[:1500]

    def out(lang, level, why):
        return None if lang == cur else (lang, level, why)

    marked = {LANGS[m.lower()] for m in MARKER.findall(title)}
    said = {LANGS[m.lower()] for m in MENTION.findall(title)}
    if len(marked) == 1:
        lang = next(iter(marked))
        if said == marked:
            return out(lang, "high", "title-marker")
        return out(lang, "review", "marker-and-other-language")
    if len(marked) > 1:
        return ("", "review", "several-languages")
    field = {LANGS[m.lower()] for m, after in DESC_FIELD.findall(desc) if not MENTION.search(after)}
    if len(field) == 1 and not said:
        lang = next(iter(field))
        # shops write «Arabic» for translated hadith books too, so that one is only a hint
        return out(lang, "review" if lang == "Arabic" else "high", "description-field")

    script = _script(title)
    if script == "arabic" and iran_publisher:
        # Iran prints both Persian and Arabic books (owner's rule, 2026-12-23)
        core = re.sub(r"[(\[].*?[)\]]", " ", title)
        if looks_arabic(title) and not PERSIAN.search(core):
            return out("Arabic", "high", "iran-arabic-writing")
        if PERSIAN.search(core) and not ARABIC_SPELLING.search(re.sub("[ىأيك]", "", core)):
            return out("Persian", "high", "iran-persian-writing")
        return None if cur in ("Persian", "Arabic") else ("", "review", "iran-persian-or-arabic")
    if script == "arabic":
        if OTHER_LETTERS.search(title):
            return None if cur in ("Pashto", "Sindhi", "Punjabi", "Balochi") else ("", "review", "pashto-or-sindhi-letters")
        core = re.sub(r"[(\[].*?[)\]]", " ", title)
        if has_urdu(core):
            if cur in ("Arabic", "English"):
                # an Urdu name with Urdu grammar is an Urdu book; lone letters may be a name
                level = "high" if URDU_WORD.search(core) and not said else "review"
                return out("Urdu", level, "urdu-writing")
            return None
        if arabic_publisher:
            return out("Arabic", "high", "arab-publisher")
        if looks_arabic(title, title_ur):
            return out("Arabic", "review", "arabic-writing")
        return ("", "review", "arabic-script-under-english") if cur == "English" else None

    if script == "latin" and cur in ("Arabic", "Urdu"):
        words = re.findall(r"[a-z]+", title.lower())
        hits = {w for w in words if w in EN_WORDS}
        if len(hits) >= 2 and hits & EN_FUNCTION and not ROMAN & set(words) and not said:
            return out("English", "high" if cur == "Arabic" and not ARABIC_CH.search(title_ur) else "review", "english-writing")
    return None


# ---- letters -------------------------------------------------------------

_URDU_LETTERS = str.maketrans({"ي": "ی", "ك": "ک", "ة": "ہ"})


def urdu_letters(t):
    return (t or "").translate(_URDU_LETTERS)


def title_letters(book, language):
    """Fields to write so that an Arabic book keeps Arabic letters in `title`, and `title_ur` holds the
    Urdu-keyboard spelling (search reads both). Other books get Urdu letters in `title`."""
    title, tur = (book.get("title") or "").strip(), (book.get("title_ur") or "").strip()
    if _script(title) not in ("arabic", "mixed"):
        return {}
    if language != "Arabic":
        # only a title that is visibly Urdu; an Arabic name is left alone until its language is settled
        if _script(title) == "arabic" and urdu_grammar(title) and urdu_letters(title) != title:
            return {"title": urdu_letters(title)}
        return {}
    original = tur if tur != title and urdu_letters(tur) == title else title
    out = {}
    if original != title:
        out["title"] = original
    if (not tur or tur == original) and urdu_letters(original) != original:
        out["title_ur"] = urdu_letters(original)[:140]
    return out


# ---- database side -------------------------------------------------------

ARAB_COUNTRIES = ("Saudi Arabia", "Egypt", "Syria", "Lebanon", "Jordan", "Oman", "Kuwait", "Qatar", "Bahrain", "Iraq",
                  "Yemen", "Palestine", "United Arab Emirates", "Morocco", "Tunisia", "Algeria", "Libya", "Sudan")


def arabic_publishers():
    """Publishers of Arab countries: their Arabic-script titles are Arabic books (owner's rule, 2026-12-23).
    Not Iran (Persian), Bangladesh, India or the UK. A Pakistani publisher's Arabic titles go to review."""
    import frappe

    return set(frappe.db.sql_list("SELECT name FROM `tabBusinessProfile` WHERE country IN %s", (ARAB_COUNTRIES,)))


def iran_publishers():
    import frappe

    return set(frappe.db.sql_list("SELECT name FROM `tabBusinessProfile` WHERE country='Iran'"))


def _set_by_person(name):
    """True when a real user (not the system) changed the language by hand; their choice stays."""
    import frappe

    for owner, data in frappe.db.sql(
        "SELECT owner, data FROM `tabVersion` WHERE ref_doctype='Book' AND docname=%s AND data LIKE %s", (name, '%"language"%')
    ):
        if owner in ("Administrator", "Guest"):
            continue
        if any(c and c[0] == "language" for c in (json.loads(data).get("changed") or [])):
            return True
    return False


def audit_language(r, publishers, options, log, iran=()):
    """Check one book. Writes only `high` answers; appends every answer to log. -> the language now in force."""
    import frappe

    cur = r.get("language") or ""
    ans = decide_language(r, r.get("publisher") in publishers, r.get("publisher") in iran)
    if not ans:
        return cur
    lang, level, why = ans
    if level == "high" and (lang not in options or _set_by_person(r["name"])):
        level = "review"
    entry = {"book": r["name"], "title": r.get("title"), "old": cur, "new": lang, "level": level, "why": why}
    if level == "high":
        _write_language(r, lang, entry)
        cur = lang
    log.append(entry)
    return cur


def code_columns(prefix=""):
    """The library code columns, where the site has them."""
    import frappe

    return "".join(f", {prefix}{c}" for c in ("library_code_full", "code_aliases") if frappe.db.has_column("Book", c))


def _write_language(r, lang, entry):
    """Language, and the two language digits of the library code; the old code stays as an alias."""
    import frappe

    upd = {"language": lang}
    code = r.get("library_code_full") or ""
    if re.search(r"-\d{5}$", code):
        from book_marketplace.catalog.library_coding import encode_llvee

        new_code = code[:-5] + encode_llvee({"language": lang})[:2] + code[-3:]
        if new_code != code:
            upd["library_code_full"] = new_code
            old = [a for a in re.split(r"[\n,]+", r.get("code_aliases") or "") if a.strip()]
            upd["code_aliases"] = "\n".join(dict.fromkeys(old + [code]))
            entry["old_code"] = code
    frappe.db.set_value("Book", r["name"], upd, update_modified=False)
    r.update(upd)


def write_log(log):
    """changes: one line per write (kept, for undo). review: open questions, one per book."""
    import frappe

    folder = frappe.get_site_path("private", "files")
    done = [e for e in log if e["level"] == "high" or e["level"] == "letters"]
    if done:
        with open(os.path.join(folder, "catalog_language_changes.jsonl"), "a", encoding="utf-8") as f:
            for e in done:
                f.write(json.dumps({"at": frappe.utils.now(), **e}, ensure_ascii=False) + "\n")
    path = os.path.join(folder, "catalog_language_review.json")
    try:
        with open(path, encoding="utf-8") as f:
            review = json.load(f)
    except (OSError, ValueError):
        review = {}
    for e in log:
        if e["level"] == "review":
            old = review.get(e["book"]) or {}
            review[e["book"]] = {**e, "ai": old["ai"]} if "ai" in old and "ai" not in e else e
        elif e["level"] == "high":
            review.pop(e["book"], None)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(review, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)
    return {"language_fixed": sum(e["level"] == "high" for e in done), "letters_fixed": sum(e["level"] == "letters" for e in done), "language_review_open": len(review)}


# ---- Gemini: only for the books the rules leave open ----------------------

GEMINI_RULES = """You are the language checker of a Pakistani book marketplace. For each book say in which language the BOOK is written.
Rules:
- Publishers of Arab countries (Saudi Arabia, Egypt, Syria, Lebanon, Jordan, Oman, Kuwait ...): a title in Arabic script is an Arabic book.
- Iran publishes both Persian and Arabic books: decide from the grammar of the title. Never answer Urdu for Iran.
- Pakistan and India: a classical Arabic title may be an Urdu translation or commentary. Answer Arabic only if you know this edition is the Arabic text; otherwise confidence is low.
- An English title may only be the shop's translation of an Urdu book's name. If so, confidence is low.
- A bilingual book: confidence is low.
- Do not guess. Use "high" only when you are sure.
Return JSON {"items": [{"id": number, "language": one of LANGS, "confidence": "high" or "low"}]}.
"""


def ask_gemini(entries, options, limit=25):
    """One call for up to `limit` open books. Written only when Gemini is sure AND does not contradict the rules'
    own hint; every other answer is kept as an opinion beside the book in the review list. -> log entries."""
    import frappe
    from book_marketplace.catalog.gemini_client import call_gemini

    todo = [e for e in entries if e["level"] == "review" and "ai" not in e][:limit]
    if not todo:
        return []
    info = {r.name: r for r in frappe.db.sql(
        "SELECT b.name, b.title, b.title_ur, b.language, p.business_name, p.country" + code_columns("b.") + " "
        "FROM `tabBook` b LEFT JOIN `tabBusinessProfile` p ON p.name=b.publisher WHERE b.name IN %s",
        ([e["book"] for e in todo],), as_dict=True)}
    todo = [e for e in todo if e["book"] in info]
    items = [{"id": i, "title": info[e["book"]].title, "publisher": info[e["book"]].business_name,
              "country": info[e["book"]].country, "now": e["old"]} for i, e in enumerate(todo)]
    res = call_gemini(GEMINI_RULES.replace("LANGS", ", ".join(sorted(o for o in options if o)))
                      + json.dumps(items, ensure_ascii=False), use_search=False, max_retries=1, timeout=40)
    answers = ((res or {}).get("data") or {}).get("items") or []
    done = []
    for a in answers:
        try:
            e = dict(todo[int(a["id"])])
        except (KeyError, ValueError, IndexError, TypeError):
            continue
        lang, sure = a.get("language"), a.get("confidence") == "high"
        e["ai"] = {"language": lang, "confidence": a.get("confidence")}
        agrees = lang == e["new"] or (e["why"] == "iran-persian-or-arabic" and lang in ("Persian", "Arabic"))
        if sure and agrees and lang in options and lang != e["old"] and not _set_by_person(e["book"]):
            e.update(new=lang, level="high", why=e["why"] + "+gemini")
            _write_language(info[e["book"]], lang, e)
        done.append(e)
    return done


def open_reviews():
    import frappe

    try:
        with open(frappe.get_site_path("private", "files", "catalog_language_review.json"), encoding="utf-8") as f:
            return list(json.load(f).values())
    except (OSError, ValueError):
        return []


def run_language_pass(batch=500, pause=0.3, commit=True):
    """One time over the whole catalogue: language and letters only, no Gemini. Safe to stop and start again."""
    import time

    import frappe

    arab, iran = arabic_publishers(), iran_publishers()
    options = set((frappe.get_meta("Book").get_field("language").options or "").split("\n"))
    last, total = "", Counter()
    while True:
        rows = frappe.db.sql(
            "SELECT name, title, title_ur, description, language, item_world, publisher" + code_columns() + " "
            "FROM `tabBook` WHERE name > %s ORDER BY name LIMIT %s", (last, batch), as_dict=True)
        if not rows:
            return dict(total)
        log = []
        for r in rows:
            audit_book(r, arab, options, log, iran)
        write_log(log)
        if commit:
            frappe.db.commit()
        total.update(e["level"] for e in log)
        total["books"] += len(rows)
        last = rows[-1].name
        time.sleep(pause)


def audit_book(r, arab, options, log, iran=()):
    """Language first, then the letter forms that belong to that language. -> True when something was written."""
    import frappe

    before = len(log)
    upd = title_letters(r, audit_language(r, arab, options, log, iran))
    if upd:
        log.append({"book": r["name"], "level": "letters", "old": {k: r.get(k) for k in upd}, "new": upd})
        frappe.db.set_value("Book", r["name"], upd, update_modified=False)
        r.update(upd)
    return any(e["level"] != "review" for e in log[before:])
