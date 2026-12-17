"""Name standard for authors, شارح، مترجم، محشی and other contributors (owner decision 2026-12-17).

Standard: one main honorific + the name («مولانا اشرف علی تھانویؒ»); big titles (حکیم الامت …) go to
`honorific_title`; blessings become the short signs ؒ (رحمۃ اللہ علیہ) and ؓ (رضی اللہ عنہ); blessings for living
people (دامت برکاتہم، مدظلہ، حفظہ اللہ) are dropped from the name.

The auditor job (hourly, N authors + N other contributors per run) applies only format fixes by itself
(same person: the normalized key does not change, and no other profile has the standard name). Internet
details and any real rename or merge are saved as a proposal for the owner's approval.
"""
import json
import re
import urllib.error
import urllib.request

import frappe
from frappe.utils import cint, now_datetime

from book_marketplace.catalog.author_utils import normalize_author_key, merge_authors, _exact_profile_exists

MAIN_HONORIFICS = ["مفتی", "مولانا", "علامہ", "شیخ", "امام", "ڈاکٹر", "پروفیسر", "قاری", "حافظ"]
DROP_WORDS = ["حضرت", "جناب", "محترم", "محترمہ", "مکرم", "الحاج", "حاجی", "صاحبزادہ", "صاحبہ", "صاحب", "مولوی", "رح"]
BIG_TITLES = [
    "حکیم الامت", "فقیہ العصر", "فقیہ الامت", "شیخ الاسلام", "شیخ الحدیث", "شیخ التفسیر", "شیخ العرب و العجم",
    "مجدد الامت", "مجدد ملت", "مجدد الف ثانی", "مفتی اعظم پاکستان", "مفتی اعظم ہند", "مفتی اعظم", "امیر شریعت",
    "متکلم اسلام", "مناظر اسلام", "خطیب اسلام", "خطیب پاکستان", "وکیل صحابہ", "قائد اہل سنت", "امام اہل سنت",
    "استاذ العلماء", "مفکر اسلام", "سحبان الہند", "شیخ القرآن", "محدث العصر", "عارف باللہ",
]
RAHMA = [r"رحمۃ\s*اللہ\s*تعالیٰ?\s*علیہ", r"رحمتہ\s*اللہ\s*علیہ", r"رحمۃ\s*اللہ\s*علیہ", r"رحمہ\s*اللہ\s*تعالیٰ?", r"رحمہ\s*اللہ",
         r"رحمۃ\s*اللہ", r"علیہ\s*الرحمۃ", r"نور\s*اللہ\s*مرقدہ", r"قدس\s*سرہ\s*العزیز", r"قدس\s*سرہ", r"\(\s*رح\s*\)"]
RADI = [r"رضی\s*اللہ\s*تعالیٰ?\s*عنہا?", r"رضی\s*اللہ\s*عنہا?"]
LIVING = [r"دامت\s*برکاتہم\s*العالیہ", r"دامت\s*برکاتہم", r"مدظلہ\s*العالی", r"مد\s*ظلہ\s*العالی", r"مدظلہ", r"حفظہ\s*اللہ\s*تعالیٰ?", r"حفظہ\s*اللہ", r"عفی\s*عنہ"]
RAHMA_SIGN, RADI_SIGN = "\u0612", "\u0613"  # ؒ ؓ


def _sub_any(patterns, text):
    hit = False
    for p in patterns:
        text, n = re.subn(p, " ", text)
        hit = hit or n > 0
    return text, hit


def standard_author_name(raw):
    """(standard name, big titles) for any written form of a person's name."""
    s = " ".join((raw or "").replace("\u200c", " ").split())
    if not s:
        return "", ""
    s, rahma = _sub_any(RAHMA, s)
    s, radi = _sub_any(RADI, s)
    s, _ = _sub_any(LIVING, s)
    if RAHMA_SIGN in s:
        rahma = True
    if RADI_SIGN in s:
        radi = True
    s = s.replace(RAHMA_SIGN, " ").replace(RADI_SIGN, " ").replace("ؑ", " ")
    titles = []
    for t in sorted(BIG_TITLES, key=len, reverse=True):
        pat = r"(?:^|\s)" + r"\s*".join(map(re.escape, t.split())) + r"(?=\s|$)"
        if re.search(pat, s):
            titles.append(t)
            s = re.sub(pat, " ", s)
    words = s.replace("،", " ").split()
    main = next((h for h in MAIN_HONORIFICS if h in words), "")
    rest = [w for w in words if w not in MAIN_HONORIFICS and w not in DROP_WORDS]
    name = " ".join(rest).strip(" ,.-")
    if not name:
        return " ".join((raw or "").split()), "، ".join(titles)
    out = f"{main} {name}".strip() if main else name
    if radi:
        out += RADI_SIGN
    elif rahma:
        out += RAHMA_SIGN
    return out, "، ".join(titles)


def standardize_profile(old):
    """Format-only fix of one profile: rename it to the standard form when that is the same person
    (same normalized key) and no other profile already has the standard name. Returns the new name or None."""
    if not _exact_profile_exists(old):
        return None
    if frappe.db.get_value("AuthorProfile", old, "claim_status") == "Verified":
        return None
    std, titles = standard_author_name(old)
    if not std or std == old or normalize_author_key(std) != normalize_author_key(old):
        return None
    if _exact_profile_exists(std):
        return None  # another profile already has it: that is a merge, which needs approval
    src = frappe.get_doc("AuthorProfile", old)
    keep = {f: src.get(f) for f in ("author_name_urdu", "birth_year", "death_year", "photo", "introduction", "biography",
                                    "country", "language", "website", "is_featured", "claim_status", "claimed_by",
                                    "claim_note", "honorific_title")}
    doc = frappe.get_doc({"doctype": "AuthorProfile", "author_name": std, "norm_key": normalize_author_key(std), **keep})
    if titles and not doc.get("honorific_title"):
        doc.honorific_title = titles
    doc.insert(ignore_permissions=True)
    merge_authors(std, [old], note="Name standard: format fix")
    frappe.db.set_value("AuthorProfile", std, {"audit_status": "Auto-fixed", "audit_checked_on": now_datetime(),
                                                "audit_note": f"«{old}» → «{std}» (املا / انداز)"}, update_modified=False)
    return std


def _gemini_lookup(name, role, titles):
    """Ask Gemini with Google Search for the person; JSON or None."""
    key = (frappe.conf or {}).get("gemini_api_key")
    if not key:
        return None
    prompt = (
        "You are a librarian for Urdu and Arabic Islamic books sold in Pakistan. "
        f"A person is written as «{name}» (role: {role}). Some of their books: {', '.join(titles[:3]) or '-'}.\n"
        "Search the web and identify this person. Reply with JSON only, no other text:\n"
        '{"found": true/false, "standard_name_ur": "...", "big_titles": "...", "name_en": "...", '
        '"birth_year": "...", "death_year": "...", "intro_ur": "...", "confidence": 0.0, "sources": ["url"]}\n'
        "Rules for standard_name_ur: Urdu script; exactly one main honorific if any (مولانا، مفتی، علامہ، شیخ، امام، ڈاکٹر، "
        "پروفیسر، قاری، حافظ) then the name; add ؒ after the name for a deceased scholar and ؓ for a Companion; no other "
        "titles (put titles like حکیم الامت in big_titles); no دامت برکاتہم. intro_ur at most 300 characters. "
        "Years as written (e.g. 1280ھ or 1863ء). If unsure, found=false."
    )
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    searched = True
    try:
        try:
            body = {"contents": [{"parts": [{"text": prompt}]}], "tools": [{"google_search": {}}]}
            with urllib.request.urlopen(urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers), timeout=40) as r:
                out = json.loads(r.read().decode("utf-8", "ignore"))
        except urllib.error.HTTPError as e:
            if e.code not in (400, 403, 429):
                raise
            # web search is not allowed on this key (quota / plan): ask the model alone, marked as not searched
            searched = False
            body = {"contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "thinkingConfig": {"thinkingBudget": 0}}}
            with urllib.request.urlopen(urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers), timeout=30) as r:
                out = json.loads(r.read().decode("utf-8", "ignore"))
        text = "".join(p.get("text", "") for p in out["candidates"][0]["content"]["parts"])
        m = re.search(r"\{.*\}", text, re.S)
        data = json.loads(m.group(0)) if m else None
        # sources from the search grounding as well
        chunks = (out["candidates"][0].get("groundingMetadata") or {}).get("groundingChunks") or []
        urls = [c.get("web", {}).get("uri") for c in chunks if c.get("web")]
        if data is not None:
            data["sources"] = [u for u in (data.get("sources") or []) + urls if u][:5]
            data["searched"] = searched and bool(urls)
        return data
    except Exception:
        frappe.log_error(frappe.get_traceback(), "name_standard gemini")
        return None


def _candidates(kind, limit):
    """Profiles not yet checked, most books first. kind = author (book author / مصنف / تالیف) or other (شارح, مترجم …)."""
    author_roles = ("مصنف", "تالیف", "افادات")
    if kind == "author":
        rows = frappe.db.sql(
            """select p.name, count(b.name) n from `tabAuthorProfile` p join `tabBook` b on b.author_profile = p.name
            where p.audit_checked_on is null group by p.name order by n desc limit %s""", (limit,), as_dict=True)
    else:
        rows = frappe.db.sql(
            """select p.name, count(c.name) n, max(c.role) role from `tabAuthorProfile` p join `tabBook Contributor` c on c.author_profile = p.name
            where p.audit_checked_on is null and c.role not in %s group by p.name order by n desc limit %s""",
            (author_roles, limit), as_dict=True)
    return rows


def _audit_one(name, role):
    titles = frappe.db.sql_list("select title from tabBook where author_profile=%s limit 3", name) or \
        frappe.db.sql_list("select b.title from `tabBook Contributor` c join tabBook b on b.name=c.parent where c.author_profile=%s limit 3", name)
    current = name
    fixed = standardize_profile(name)
    if fixed:
        current = fixed
    note = []
    info = _gemini_lookup(current, role, titles) if cint((frappe.conf or {}).get("author_audit_llm", 1)) else None
    vals = {"audit_checked_on": now_datetime()}
    if info and info.get("found") and float(info.get("confidence") or 0) >= 0.5:
        web_std, web_titles = standard_author_name(info.get("standard_name_ur") or "")
        proposal = {k: info.get(k) for k in ("name_en", "birth_year", "death_year", "intro_ur") if info.get(k)}
        if web_titles or info.get("big_titles"):
            proposal["big_titles"] = info.get("big_titles") or web_titles
        if web_std and web_std != current:
            if info.get("searched") and normalize_author_key(web_std) == normalize_author_key(current) and not _exact_profile_exists(web_std):
                # the web gives the same person in a cleaner form: a format fix, applied by itself
                again = standardize_to(current, web_std)
                if again:
                    current = again
                    note.append("انٹرنیٹ سے املا درست")
            else:
                vals["proposed_name"] = web_std
                note.append("انٹرنیٹ کے مطابق نام مختلف: منظوری چاہیے")
        if proposal or vals.get("proposed_name"):
            vals["proposed_info"] = json.dumps(proposal, ensure_ascii=False)
            vals["audit_sources"] = "\n".join(info.get("sources") or []) or ("" if info.get("searched") else "Gemini (انٹرنیٹ تلاش کے بغیر)")
            vals["audit_status"] = "Needs approval"
        else:
            vals["audit_status"] = "Auto-fixed" if fixed else "Checked"
    else:
        vals["audit_status"] = "Auto-fixed" if fixed else "Checked"
        if info is not None and not info.get("found"):
            note.append("انٹرنیٹ پر پکی معلومات نہیں ملی")
    # another profile with the same person-key: a possible duplicate, for approval
    dup = frappe.db.sql_list("select name from tabAuthorProfile where norm_key=%s and name<>%s limit 3",
                             (normalize_author_key(current), current))
    if dup:
        vals["audit_status"] = "Needs approval"
        note.append("ممکنہ ایک ہی شخص: " + "، ".join(dup))
    if note:
        prev = frappe.db.get_value("AuthorProfile", current, "audit_note") or ""
        vals["audit_note"] = "؛ ".join([x for x in [prev] + note if x])[:1000]
    frappe.db.set_value("AuthorProfile", current, vals, update_modified=False)
    return current


def standardize_to(old, new):
    """Rename to a given standard form (same person, target free). Used for format fixes from the web."""
    if _exact_profile_exists(new) or normalize_author_key(new) != normalize_author_key(old):
        return None
    if frappe.db.get_value("AuthorProfile", old, "claim_status") == "Verified":
        return None
    src = frappe.get_doc("AuthorProfile", old)
    keep = {f: src.get(f) for f in ("author_name_urdu", "birth_year", "death_year", "photo", "introduction", "biography",
                                    "country", "language", "website", "is_featured", "claim_status", "claimed_by",
                                    "claim_note", "honorific_title", "audit_note")}
    frappe.get_doc({"doctype": "AuthorProfile", "author_name": new, "norm_key": normalize_author_key(new), **keep}).insert(ignore_permissions=True)
    merge_authors(new, [old], note="Name standard: format fix (web)")
    return new


def run_author_audit(per_run=None):
    """Hourly: N authors and N other contributors (شارح، مترجم، محشی …), most books first."""
    n = cint(per_run or (frappe.conf or {}).get("author_audit_per_run", 15))
    if n <= 0:
        return {"skipped": True}
    done = {"author": 0, "other": 0, "errors": 0}
    for kind in ("author", "other"):
        for row in _candidates(kind, n):
            try:
                frappe.db.savepoint("author_audit")
                _audit_one(row.name, row.get("role") or ("مصنف" if kind == "author" else "contributor"))
                frappe.db.commit()
                done[kind] += 1
            except Exception:
                frappe.db.rollback(save_point="author_audit")
                frappe.log_error(frappe.get_traceback(), f"author audit: {row.name}")
                frappe.db.set_value("AuthorProfile", row.name, {"audit_checked_on": now_datetime(), "audit_status": "Checked",
                                                               "audit_note": "جانچ میں غلطی؛ دوبارہ دیکھیں"}, update_modified=False)
                done["errors"] += 1
    return done


# ---- owner approval list (System Manager) ----

@frappe.whitelist()
def review_list(status="Needs approval", limit=100):
    frappe.only_for("System Manager")
    rows = frappe.get_all(
        "AuthorProfile", filters={"audit_status": status} if status else {},
        fields=["name", "honorific_title", "proposed_name", "proposed_info", "audit_note", "audit_sources", "audit_status",
                "audit_checked_on", "birth_year", "death_year", "introduction", "norm_key"],
        order_by="audit_checked_on desc", limit_page_length=min(cint(limit) or 100, 500))
    for r in rows:
        r.books = frappe.db.count("Book", {"author_profile": r.name})
        r.duplicates = frappe.db.sql_list("select name from tabAuthorProfile where norm_key=%s and name<>%s limit 5", (r.norm_key, r.name)) if r.norm_key else []
    return rows


@frappe.whitelist(methods=["POST"])
def review_decide(name, decision, final_name=None, merge_into=None):
    """approve: apply the proposed / typed name and the internet details; merge: join this profile into another;
    reject: keep as it is."""
    frappe.only_for("System Manager")
    if not frappe.db.exists("AuthorProfile", name):
        frappe.throw("Profile not found.")
    doc = frappe.get_doc("AuthorProfile", name)
    if decision == "reject":
        frappe.db.set_value("AuthorProfile", name, {"audit_status": "Rejected"}, update_modified=False)
        return {"name": name, "status": "Rejected"}
    if decision == "merge":
        if not merge_into or not frappe.db.exists("AuthorProfile", merge_into):
            frappe.throw("Choose the profile to merge into.")
        # keep details the target does not have
        tgt = frappe.get_doc("AuthorProfile", merge_into)
        for f in ("birth_year", "death_year", "introduction", "biography", "photo", "honorific_title"):
            if not tgt.get(f) and doc.get(f):
                frappe.db.set_value("AuthorProfile", merge_into, f, doc.get(f), update_modified=False)
        res = merge_authors(merge_into, [name], note="Owner approved merge")
        frappe.db.set_value("AuthorProfile", merge_into, {"audit_status": "Approved"}, update_modified=False)
        return res
    # approve
    info = json.loads(doc.proposed_info or "{}") if doc.proposed_info else {}
    target = " ".join((final_name or doc.proposed_name or name).split())
    updates = {}
    if info.get("birth_year") and not doc.birth_year:
        updates["birth_year"] = info["birth_year"]
    if info.get("death_year") and not doc.death_year:
        updates["death_year"] = info["death_year"]
    if info.get("intro_ur") and not doc.introduction:
        updates["introduction"] = info["intro_ur"]
    if info.get("big_titles") and not doc.honorific_title:
        updates["honorific_title"] = info["big_titles"]
    if updates:
        frappe.db.set_value("AuthorProfile", name, updates, update_modified=False)
    current = name
    if target != name:
        if _exact_profile_exists(target):
            merge_authors(target, [name], note="Owner approved rename into existing")
        else:
            src = frappe.get_doc("AuthorProfile", name)
            keep = {f: src.get(f) for f in ("author_name_urdu", "birth_year", "death_year", "photo", "introduction", "biography",
                                            "country", "language", "website", "is_featured", "claim_status", "claimed_by",
                                            "claim_note", "honorific_title")}
            frappe.get_doc({"doctype": "AuthorProfile", "author_name": target, "norm_key": normalize_author_key(target), **keep}).insert(ignore_permissions=True)
            merge_authors(target, [name], note="Owner approved rename")
        current = target
    frappe.db.set_value("AuthorProfile", current, {"audit_status": "Approved", "proposed_name": None}, update_modified=False)
    return {"name": current, "status": "Approved"}


@frappe.whitelist()
def preview_standard(name):
    """What the standard makes of a written name (for the panel)."""
    std, titles = standard_author_name(name)
    return {"standard": std, "big_titles": titles}
