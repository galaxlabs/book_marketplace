"""Full-Skill Background Catalog Auditor, Naming Enforcer & Suggestion Reviewer (Frappe cron */10 * * * *).

Skills:
1. Review Pending `Book Subject Suggestion` rows (auto-approve valid suggestions via taxonomy + Gemini 2.5 Flash)
2. World separation: قرآن کریم vs کتاب vs لوازمات
3. Quran attribute extraction: مترجم قرآن/معرّیٰ قرآن, حمائل / حافظی, تجویدی قرآن, الگ پارہ, پنج پارہ, سیپارہ سیٹ, سورت, پنج سورہ, قاعدہ, قرآنی سطریں
4. Standardized Naming Rule (`_normalize_book_title`): clean Urdu/Arabic chars, split bilingual `EN | UR`, strip `{#SKU}` noise, standardize Quran titles + `(article_number)`
5. Multi-axis Book Classification (Book Type, Subject, Department, Title Type) across 690 Book Categories
6. Language and letter forms by fixed rules (`book_language.py`; standard: ref/CATALOG-AUDITOR-STANDARD.md) & Business Catalog Item linking
7. Gemini 2.5 Flash (`gemini_api_key` in site_config.json) for ambiguous books (capped at 15 LLM calls/run)
"""
import hashlib
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone

import frappe

STATE_REL = ("private", "files", "catalog_audit_state.json")
BATCH_SIZE = 200
MAX_LLM_PER_RUN = 15

NON_QURAN_RE = re.compile(
    r"ahkam\s*ul\s*quran|ehkam\s*ul\s*quran|aloom\s*ul\s*quran|uloom\s*ul\s*quran|"
    r"azmat\s*e\s*quran|fazail|jamal\s*ul\s*qura|jamal\s*ul\s*quran|"
    r"gift\s*of\s*tajweed|animals\s*in\s*the\s*quran|inspired\s*by\s*the\s*quran|"
    r"journal|al\s*hadayat|stories\s*from|story\s*of|quiz|grammar|dictionary|"
    r"understand\s*quran|learn\s*quran|guide\s*to|"
    r"اسباب\s*النزول|علوم\s*القرآن|احکام\s*القرآن|فضائل\s*القرآن|عظمت\s*قرآن|جمال\s*القرآن|لغت|گرائمر|مضامین\s*قرآن|سوالات|تاریخ\s*قرآن",
    re.I,
)
ACC_RE = re.compile(r"digital\s*quran|32-?gb|quran\s*pen|rehal|ghilaf|bookmark|رحل|غلاف|پنسل|pencil|notebook|stationery", re.I)
TRANS_RE = re.compile(r"مترجم|ترجمہ|mutrajim|mutarjim|translat|tarjuma|tarjamah|bian\s*ul\s*quran|bayan\s*ul\s*quran|kanz\s*ul\s*iman|kanzul\s*iman|irfan\s*ul\s*quran|tafheem|asan\s*tarjuma|aasan\s*tarjuma", re.I)
HAMAIL_RE = re.compile(r"حمائل|حمائیل|حافظی|hamail|hamael|hafizi", re.I)
TAJWEED_RE = re.compile(r"تجویدی|tajweed|tajweedi|tajveedi", re.I)
PANJ_PARA_RE = re.compile(r"پنج\s*پارہ|punj\s*para|panj\s*para|\(1-5\)|\(26-30\)", re.I)
SEPARA_SET_RE = re.compile(r"سیپارہ\s*سیٹ|پارہ\s*سیٹ|separa\s*set|sipara\s*set|para\s*set|30\s*para", re.I)
PANJ_SURAH_RE = re.compile(r"پنج\s*سورہ|panj\s*surah|punj\s*surah", re.I)
QAIDA_RE = re.compile(r"قاعدہ|یسرنا\s*القرآن|qaida|yassarnal", re.I)
SURAH_RE = re.compile(r"سور[ۂۃ]|سورت|surah\s+|yaseen|yasin|rahman|waqiah|mulk|kahf", re.I)
PARA_RE = re.compile(r"الگ\s*پارہ|پارہ\s*\d+|پارہ\s*عم|پارہ\s*الم|para\s*(no|number|#)?\s*\d+|amma\s*para|alam\s*para", re.I)
LINES_RE = re.compile(r"\b(9|10|11|12|13|14|15|16|18|20|21)\s*(?:lines?|لائن|سطری)\b", re.I)

CLASS_RULES = [
    (re.compile(r"تفسیر|tafseer|tafsir|معارف\s*القرآن|تبیان\s*القرآن|تفہیم\s*القرآن|ابن\s*کثیر|جلالین|بیضاوی|خزائن\s*العرفان|ضیاء\s*القرآن", re.I), ["تفسیر", "قرآن مجید و علوم القرآن"]),
    (re.compile(r"علوم\s*القرآن|تجوید|قراءت|مخارج|uloom\s*ul\s*quran|tajweed", re.I), ["قرآن", "علوم القرآن"]),
    (re.compile(r"حدیث|بخاری|مسلم|ترمذی|ابو\s*داؤد|نسائی|ابن\s*ماجہ|موطا|مشکوٰۃ|ریاض\s*الصالحین|اربعین|hadith|bukhari|muslim|tirmidhi|nawawi", re.I), ["حدیث", "حدیث و علوم الحدیث"]),
    (re.compile(r"اصول\s*حدیث|علوم\s*الحدیث|مصطلح", re.I), ["حدیث", "علوم الحدیث (اصولِ حدیث)"]),
    (re.compile(r"فقہ|فتاویٰ|فتاوی|مسائل|طہارت|نماز|روزہ|زکوٰۃ|زکوۃ|حج|عمرہ|نکاح|طلاق|میراث|بہشتی\s*زیور|قدوری|ہدایہ|شامی|عالمگیری|fiqh|fatwa|salah|prayer|zakat|hajj", re.I), ["فقہ", "فقہ و عبادات"]),
    (re.compile(r"سیرت|رحیق\s*المختوم|ضیاء\s*النبی|شمائل|خصائص|نبی\s*کریم|محمد\s*ﷺ|seerat|sirah|prophet\s*muhammad", re.I), ["سیرت", "سیرت النبی ﷺ"]),
    (re.compile(r"قصص\s*الانبیاء|qasas|prophets|sahaba|صحابہ|اہل\s*بیت|تذکرہ|سوانح|حیات|biography", re.I), ["سیرت", "اسلامی سوانح و تذکرے"]),
    (re.compile(r"عقیدہ|عقائد|توحید|ختم\s*نبوت|رد\s*|فرق|مناظرہ|aqeedah|aqidah|tawheed|creed", re.I), ["عقیدہ", "عقائد و ایمانیات"]),
    (re.compile(r"دعا|دعائیں|اذکار|وظائف|مناجات|درود|حصن\s*حصین|حزب\s*الاعظم|dua|duas|adhkar|supplication", re.I), ["دعا و اذکار", "مسنون دعائیں اور صبح و شام کے اذکار"]),
    (re.compile(r"تصوف|تزکیہ|اخلاق|اصلاح|مواعظ|خطبات|ملفوظات|مکتوبات|tasawwuf|spiritual", re.I), ["تزکیہ و تصوف"]),
    (re.compile(r"دعوت|تبلیغ|فکر|اصلاح\s*معاشرہ|dawah", re.I), ["دعوت و فکر", "اسلامی تعلیمات، فکر و دعوت"]),
    (re.compile(r"نحو|صرف|بلاغت|عربی\s*ادب|عربی\s*گرائمر|arabic\s*grammar|nahw|sarf", re.I), ["ادب و زبان", "عربی ادب"]),
    (re.compile(r"لغت|قاموس|فرہنگ|dictionary|lexicon|glossary", re.I), ["حوالہ جاتی کتب", "لغات و قاموس"]),
    (re.compile(r"ناول|کہانی|افسانہ|شاعری|غزل|نظم|کلیات|دیوان|طنز|مزاح|novel|poetry|fiction|stories", re.I), ["ادب و زبان", "افسانوی ادب"]),
    (re.compile(r"بچوں|کہانیاں|ننھے|children|kids|moral\s*stories|colouring|coloring", re.I), ["بچوں کی کتابیں", "بچوں کا ادب"]),
    (re.compile(r"css|pms|ppsc|fpsc|spsc|mdcat|ecat|nts|issb|ielts|toefl|sat|gre|gmat|past\s*paper|guide|mcqs", re.I), ["مقابلہ جاتی و پیشہ ورانہ"]),
    (re.compile(r"mbbs|medical|anatomy|physiology|pathology|pharmacology|surgery|nursing|pharmacy|طب|صحت|علاج|حکمت|medicine|health", re.I), ["طب و صحت", "میڈیکل و نرسنگ"]),
    (re.compile(r"python|java|javascript|computer|software|programming|coding|artificial\s*intelligence|\bai\b|cyber|cloud|data\s*science|physics|chemistry|biology|math|calculus", re.I), ["سائنس و ٹیکنالوجی", "کمپیوٹر و آئی ٹی"]),
    (re.compile(r"accounting|finance|acca|ca\b|business|commerce|economics|marketing|management|معاشیات|تجارت", re.I), ["کاروبار و مالیات", "اکاؤنٹنگ، فنانس اور تجارت"]),
    (re.compile(r"تاریخ|history|پاکستان|عالمی\s*تاریخ|خلافت|اندلس|عثمانی", re.I), ["تاریخ و جغرافیہ", "پاکستان و عالمی تاریخ"]),
    (re.compile(r"قانون|آئین|تعزیرات|law|constitution|act\b|ppc|crpc|cpc", re.I), ["قانون و معاشرت"]),
    (re.compile(r"شرح|شروحات|حاشیہ|تعلیقات|sharh|commentary", re.I), ["شروحات"]),
    (re.compile(r"سابقہ\s*پرچہ|past\s*paper|solved\s*paper", re.I), ["سابقہ پرچہ جات"]),
    (re.compile(r"درس\s*نظامی|درجہ\s*اول|ثانویہ|موقوف\s*علیہ|دورہ\s*حدیث", re.I), ["تعلیم و نصابی"]),
]


def _state_path():
    return frappe.get_site_path(*STATE_REL)


def _load_state():
    p = _state_path()
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"offset": 0, "total_audited": 0, "total_fixed": 0, "suggestions_reviewed": 0, "last_run": {}}


def _save_state(st):
    p = _state_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)


def _call_gemini(prompt):
    conf = frappe.conf or {}
    gemini_key = conf.get("gemini_api_key")
    if not gemini_key:
        return None
    try:
        url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "thinkingConfig": {"thinkingBudget": 0}},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "x-goog-api-key": gemini_key},
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            out = json.loads(r.read().decode("utf-8", "ignore"))
            return json.loads(out["candidates"][0]["content"]["parts"][0]["text"])
    except Exception:
        return None


def _classify_with_llm(title, desc, valid_types):
    prompt = (
        "Classify this book into JSON with keys: "
        "world ('قرآن کریم' if Mushaf/Para/Surah/Qaida/PanjSurah, 'لوازمات' if Rehal/Ghilaf/Pen/Stationery, else 'کتاب'), "
        f"book_type (one of: {', '.join(valid_types[:20])}), "
        "language ('Urdu', 'English', 'Arabic', 'Persian', 'Pashto', or 'Sindhi'). "
        f"Title: {title}\nInfo: {(desc or '')[:200]}"
    )
    return _call_gemini(prompt)



TITLE_GLOSSARY = [
    (re.compile(r"^قرآن[ِ\s]*کریم(?:\s*\(([^)]+)\))?$", re.I), lambda m: f"Holy Quran ({m.group(1)})" if m.group(1) else "Holy Quran"),
    (re.compile(r"^پارہ\s*سیٹ(?:\s*\(([^)]+)\))?(?:\s*\(([^)]+)\))?$", re.I), lambda m: f"Para Set {' '.join(g for g in m.groups() if g)}".strip()),
    (re.compile(r"^(پہلا|آخری)?\s*پنج\s*پارہ(?:\s*سیٹ)?(?:\s*\(([^)]+)\))?$", re.I), lambda m: f"Panj Para ({m.group(2)})" if m.group(2) else "Panj Para"),
    (re.compile(r"^پنج\s*سورہ(?:\s*\(([^)]+)\))?$", re.I), lambda m: f"Panj Surah ({m.group(1)})" if m.group(1) else "Panj Surah"),
    (re.compile(r"^نورانی\s*قاعدہ(?:\s*\(([^)]+)\))?$", re.I), lambda m: f"Noorani Qaida ({m.group(1)})" if m.group(1) else "Noorani Qaida"),
    (re.compile(r"^منزل(?:\s*\(([^)]+)\))?$", re.I), lambda m: f"Manzil ({m.group(1)})" if m.group(1) else "Manzil"),
    (re.compile(r"^پارہ\s*(\d+)\s*(?:\(([^)]+)\))?(?:\s*\(([^)]+)\))?$", re.I), lambda m: f"Para {m.group(1)} ({m.group(3) or m.group(2)})" if (m.group(2) or m.group(3)) else f"Para {m.group(1)}"),
]


def _glossary_fill_bilingual(r):
    t = (r.get("title") or "").strip()
    if not t:
        return False
    updates = {}
    is_ur = bool(re.search(r"[\u0600-\u06FF]", t))
    if is_ur and not r.get("title_ur"):
        updates["title_ur"] = t[:140]
    if not is_ur and not r.get("title_en"):
        updates["title_en"] = t[:140]
    if is_ur and not r.get("title_en"):
        for rx, fn in TITLE_GLOSSARY:
            m = rx.match(t)
            if m:
                updates["title_en"] = fn(m)[:140]
                break
    if updates:
        frappe.db.set_value("Book", r["name"], updates, update_modified=False)
        r.update(updates)
        return True
    return False


def _translate_titles_batch(rows):
    """Batch-translate up to 25 books per Gemini 2.5 Flash call (max 2 calls = 50 books/run)."""
    need = [r for r in rows if not r.get("title_ur") or not r.get("title_en")]
    if not need or not (frappe.conf or {}).get("gemini_api_key"):
        return 0
    translated = 0
    for chunk_start in range(0, min(len(need), 50), 25):
        chunk = need[chunk_start:chunk_start + 25]
        payload = [
            {"id": i, "title": r.get("title") or r["name"], "need_ur": not r.get("title_ur"), "need_en": not r.get("title_en")}
            for i, r in enumerate(chunk)
        ]
        prompt = (
            "You are a bilingual Urdu/English Islamic & general book cataloguer. "
            "For each item, convert Roman Urdu/Arabic titles (like 'Bian ul Quran', 'Beheshti Zewar', 'Ahkam ul Quran') into authentic Urdu script, "
            "and translate English titles naturally into Urdu for 'title_ur', and provide clean English/Roman for 'title_en'. "
            "Return JSON object with key 'items': list of {id, title_ur, title_en}.\n"
            + json.dumps(payload, ensure_ascii=False)
        )
        res = _call_gemini(prompt)
        items = (res or {}).get("items") if isinstance(res, dict) else None
        if not isinstance(items, list):
            continue
        for it in items:
            try:
                idx = int(it["id"])
                r = chunk[idx]
            except Exception:
                continue
            upd = {}
            if not r.get("title_ur") and it.get("title_ur"):
                upd["title_ur"] = str(it["title_ur"]).strip()[:140]
            if not r.get("title_en") and it.get("title_en"):
                upd["title_en"] = str(it["title_en"]).strip()[:140]
            if upd:
                frappe.db.set_value("Book", r["name"], upd, update_modified=False)
                translated += 1
    return translated


def _normalize_book_title(r):
    """Enforce Naming Rule: clean Arabic/Urdu letters, strip {#code} noise, split EN | UR."""
    # letter forms are settled in book_language.audit_book: Arabic books keep ي ك ة
    t = re.sub(r"\s+", " ", (r.get("title") or "").strip())
    t_clean = re.sub(r"\s*\{#\d+\}", "", t).strip()
    updates = {}
    if t_clean and t_clean != r.get("title"):
        updates["title"] = t_clean[:140]
    if "|" in t_clean and not r.get("title_ur"):
        parts = [p.strip() for p in t_clean.split("|") if p.strip()]
        if len(parts) == 2 and re.search(r"[\u0600-\u06FF]", parts[1]) and not re.search(r"[\u0600-\u06FF]", parts[0]):
            updates["title_en"] = parts[0][:140]
            updates["title_ur"] = parts[1][:140]
    if updates:
        frappe.db.set_value("Book", r["name"], updates, update_modified=False)
        return True
    return False


def _review_suggestions(valid_cats):
    """Review Pending Book Subject Suggestion rows from frontend shops/publishers."""
    if not frappe.db.table_exists("Book Subject Suggestion"):
        return 0
    pending = frappe.db.sql(
        "SELECT name, book, subject, note FROM `tabBook Subject Suggestion` WHERE status='Pending' ORDER BY creation ASC LIMIT 20",
        as_dict=True,
    )
    reviewed = 0
    for s in pending:
        book_title = frappe.db.get_value("Book", s["book"], "title")
        if not book_title:
            continue
        subj = (s.get("subject") or "").strip()
        target_cat = subj if subj in valid_cats else None
        if not target_cat:
            res = _call_gemini(
                f"Book title: {book_title}. Suggested subject: {subj}. "
                "Is this a valid subject? Reply JSON: {approve: boolean, reason: string}."
            )
            if res and not res.get("approve"):
                frappe.db.set_value("Book Subject Suggestion", s["name"], {"status": "Rejected", "reviewed_by": "AI Catalog Auditor"}, update_modified=False)
                reviewed += 1
                continue
        if target_cat:
            if not frappe.db.exists("BookClassification", {"parent": s["book"], "category": target_cat}):
                max_idx = frappe.db.count("BookClassification", {"parent": s["book"]}) + 1
                frappe.get_doc({
                    "doctype": "BookClassification",
                    "parent": s["book"],
                    "parenttype": "Book",
                    "parentfield": "classifications",
                    "idx": max_idx,
                    "category": target_cat,
                }).insert(ignore_permissions=True, ignore_links=True)
                frappe.db.delete("BookClassification", {"parent": s["book"], "category": "متفرق"})
            frappe.db.set_value("Book Subject Suggestion", s["name"], {"status": "Approved", "reviewed_by": "AI Catalog Auditor"}, update_modified=False)
            reviewed += 1
    if reviewed:
        frappe.db.commit()
    return reviewed


def _audit_one(r, valid_attrs, valid_cats, valid_types, llm_budget):
    text = f"{r['name']} {r['title'] or ''} {r['title_en'] or ''} {r['title_ur'] or ''} {r.get('description') or ''}"
    changed = _normalize_book_title(r)
    if _glossary_fill_bilingual(r):
        changed = True

    if r["item_world"] == "قرآن کریم":
        if ACC_RE.search(text):
            frappe.db.set_value("Book", r["name"], "item_world", "لوازمات", update_modified=False)
            return True, llm_budget
        if NON_QURAN_RE.search(text):
            frappe.db.set_value("Book", r["name"], "item_world", "کتاب", update_modified=False)
            changed = True
        else:
            existing = frappe.db.sql("SELECT attribute, attribute_value FROM `tabBook Variant Attribute` WHERE parent=%s", (r["name"],), as_list=True)
            attr_set = {(a, v) for a, v in existing}
            to_add = []
            is_trans_q = bool(TRANS_RE.search(text))
            if is_trans_q:
                if ("قرآن کی صورت", "معرّیٰ قرآن") in attr_set:
                    frappe.db.delete("Book Variant Attribute", {"parent": r["name"], "attribute": "قرآن کی صورت", "attribute_value": "معرّیٰ قرآن"})
                if ("قرآن کی صورت", "مترجم قرآن") not in attr_set:
                    to_add.append(("قرآن کی صورت", "مترجم قرآن"))
            elif ("قرآن کی صورت", "مترجم قرآن") not in attr_set and ("قرآن کی صورت", "معرّیٰ قرآن") not in attr_set:
                to_add.append(("قرآن کی صورت", "معرّیٰ قرآن"))

            if is_trans_q:
                if ("قرآن کی صورت", "حمائل / حافظی") in attr_set:
                    frappe.db.delete("Book Variant Attribute", {"parent": r["name"], "attribute": "قرآن کی صورت", "attribute_value": "حمائل / حافظی"})
            elif HAMAIL_RE.search(text) and ("قرآن کی صورت", "حمائل / حافظی") not in attr_set:
                to_add.append(("قرآن کی صورت", "حمائل / حافظی"))
            if TAJWEED_RE.search(text) and ("قرآن کی صورت", "تجویدی قرآن") not in attr_set:
                to_add.append(("قرآن کی صورت", "تجویدی قرآن"))
            if QAIDA_RE.search(text) and ("قرآن کی صورت", "قاعدہ") not in attr_set:
                to_add.append(("قرآن کی صورت", "قاعدہ"))
            elif PANJ_SURAH_RE.search(text) and ("قرآن کی صورت", "پنج سورہ") not in attr_set:
                to_add.append(("قرآن کی صورت", "پنج سورہ"))
            elif PANJ_PARA_RE.search(text) and ("قرآن کی صورت", "پنج پارہ") not in attr_set:
                to_add.append(("قرآن کی صورت", "پنج پارہ"))
            elif SEPARA_SET_RE.search(text) and ("قرآن کی صورت", "سیپارہ سیٹ (30 پارے)") not in attr_set:
                to_add.append(("قرآن کی صورت", "سیپارہ سیٹ (30 پارے)"))
            elif SURAH_RE.search(text) and ("قرآن کی صورت", "سورت") not in attr_set:
                to_add.append(("قرآن کی صورت", "سورت"))
            elif PARA_RE.search(text) and ("قرآن کی صورت", "الگ پارہ") not in attr_set:
                to_add.append(("قرآن کی صورت", "الگ پارہ"))

            ml = LINES_RE.search(text)
            if ml and ("قرآنی سطریں", f"{ml.group(1)} لائن") not in attr_set:
                to_add.append(("قرآنی سطریں", f"{ml.group(1)} لائن"))

            if to_add:
                idx = len(existing)
                for an, av in to_add:
                    if an in valid_attrs:
                        idx += 1
                        frappe.get_doc({
                            "doctype": "Book Variant Attribute",
                            "parent": r["name"],
                            "parenttype": "Book",
                            "parentfield": "variant_attributes",
                            "idx": idx,
                            "attribute": an,
                            "attribute_value": av,
                            "variant_key": "-",
                        }).insert(ignore_permissions=True, ignore_links=True)
                changed = True

    cur_cats = frappe.db.sql_list("SELECT category FROM `tabBookClassification` WHERE parent=%s", (r["name"],))
    needs_class = (not cur_cats) or all(c in ("متفرق", "مذہب و روحانیت", "جرائد و دیگر") for c in cur_cats)
    if needs_class:
        matched_cats = []
        for rx, cats in CLASS_RULES:
            if rx.search(text):
                for c in cats:
                    if c in valid_cats and c not in matched_cats:
                        matched_cats.append(c)
        if not matched_cats and llm_budget > 0:
            llm_budget -= 1
            res = _classify_with_llm(r["title"] or r["name"], r.get("description"), valid_types)
            if res:
                if res.get("book_type") in valid_cats:
                    matched_cats.append(res["book_type"])
                if not r.get("language") and res.get("language") in ("Urdu", "English", "Arabic", "Pashto", "Sindhi"):
                    frappe.db.set_value("Book", r["name"], "language", res["language"], update_modified=False)
                    changed = True
        if matched_cats:
            max_idx = len(cur_cats)
            for c in matched_cats:
                if c not in cur_cats:
                    max_idx += 1
                    frappe.get_doc({
                        "doctype": "BookClassification",
                        "parent": r["name"],
                        "parenttype": "Book",
                        "parentfield": "classifications",
                        "idx": max_idx,
                        "category": c,
                    }).insert(ignore_permissions=True, ignore_links=True)
                    changed = True
            if "متفرق" in cur_cats:
                frappe.db.delete("BookClassification", {"parent": r["name"], "category": "متفرق"})

    if r["publisher"] and not frappe.db.exists("Business Catalog Item", {"business_profile": r["publisher"], "book": r["name"]}):
        if frappe.db.get_value("BusinessProfile", r["publisher"], "status") == "Approved":
            h = hashlib.md5(f"{r['publisher']}|{r['name']}".encode()).hexdigest()[:10]
            d = frappe.get_doc({
                "doctype": "Business Catalog Item",
                "name": f"BCI-{r['publisher']}-{h}"[:140],
                "business_profile": r["publisher"],
                "book": r["name"],
                "selling_price": r["set_mrp"] or 0,
                "article_code": (r["article_number"] or "")[:40],
                "variant_name": (r["article_number"] or r["dimensions"] or "")[:140],
                "is_active": 1,
            })
            d.flags.name_set = True
            try:
                d.insert(ignore_permissions=True)
                changed = True
            except Exception:
                pass

    return changed, llm_budget


@frappe.whitelist()
def run_catalog_audit(batch_size=BATCH_SIZE):
    t0 = time.monotonic()
    st = _load_state()
    valid_attrs = set(frappe.db.sql_list("SELECT name FROM `tabBook Attribute`"))
    valid_cats = set(frappe.db.sql_list("SELECT name FROM `tabBook Category`"))
    valid_types = frappe.db.sql_list("SELECT name FROM `tabBook Category` WHERE category_type='Book Type'")

    sug_done = _review_suggestions(valid_cats)

    total_books = frappe.db.count("Book")
    if not total_books:
        return {"audited": 0, "fixed": 0, "suggestions_reviewed": sug_done}
    offset = int(st.get("offset") or 0)
    if offset >= total_books:
        offset = 0

    from book_marketplace.catalog.book_language import (
        arabic_publishers, ask_gemini, audit_book, code_columns, iran_publishers, open_reviews, write_log)

    rows = frappe.db.sql(
        "SELECT name, title, title_en, title_ur, publisher, item_world, set_mrp, article_number, dimensions, description, "
        "language" + code_columns() + " "
        "FROM `tabBook` ORDER BY creation ASC LIMIT %s OFFSET %s",
        (int(batch_size), offset),
        as_dict=True,
    )
    llm_budget = MAX_LLM_PER_RUN if (frappe.conf or {}).get("gemini_api_key") else 0

    publishers, iran = arabic_publishers(), iran_publishers()
    options = set((frappe.get_meta("Book").get_field("language").options or "").split("\n"))
    lang_log = []
    fixed = 0
    for r in rows:
        lang_chg = audit_book(r, publishers, options, lang_log, iran)
        chg, llm_budget = _audit_one(r, valid_attrs, valid_cats, valid_types, llm_budget)
        if chg or lang_chg:
            fixed += 1
    # the undo log is written before the commit, so no change is ever saved without its old value
    lang_done = write_log(lang_log)
    frappe.db.commit()  # no book stays locked while Gemini is asked
    if llm_budget > 0:
        lang_done = {**write_log(ask_gemini(open_reviews(), options)), "language_by_rules": lang_done["language_fixed"]}

    bilingual_done = _translate_titles_batch(rows)
    fixed += bilingual_done
    frappe.db.commit()
    next_offset = offset + len(rows)
    if next_offset >= total_books:
        next_offset = 0
    st["offset"] = next_offset
    st["total_audited"] = int(st.get("total_audited") or 0) + len(rows)
    st["total_fixed"] = int(st.get("total_fixed") or 0) + fixed
    st["suggestions_reviewed"] = int(st.get("suggestions_reviewed") or 0) + sug_done
    st["last_run"] = {
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "audited": len(rows),
        "fixed": fixed,
        "suggestions_reviewed": sug_done,
        "bilingual_translated": bilingual_done,
        **lang_done,
        "next_offset": next_offset,
        "duration_s": round(time.monotonic() - t0, 2),
    }
    _save_state(st)
    return st["last_run"]


@frappe.whitelist()
def audit_unclassified_now():
    rows = frappe.db.sql("""
        SELECT b.name, b.title, b.title_en, b.title_ur, b.publisher, b.item_world,
               b.set_mrp, b.article_number, b.dimensions, b.description
        FROM `tabBook` b
        WHERE NOT EXISTS (SELECT 1 FROM `tabBookClassification` c WHERE c.parent=b.name)
           OR EXISTS (SELECT 1 FROM `tabBookClassification` c WHERE c.parent=b.name AND c.category IN ('مذہب و روحانیت', 'متفرق', 'جرائد و دیگر'))
    """, as_dict=True)
    valid_attrs = set(frappe.db.sql_list("SELECT name FROM `tabBook Attribute`"))
    valid_cats = set(frappe.db.sql_list("SELECT name FROM `tabBook Category`"))
    valid_types = frappe.db.sql_list("SELECT name FROM `tabBook Category` WHERE category_type='Book Type'")
    fixed = 0
    for i, r in enumerate(rows, 1):
        chg, _ = _audit_one(r, valid_attrs, valid_cats, valid_types, 0)
        if chg:
            fixed += 1
        if i % 500 == 0:
            frappe.db.commit()
    frappe.db.commit()
    return {"checked": len(rows), "upgraded": fixed}


@frappe.whitelist()
def get_audit_status():
    return _load_state()
