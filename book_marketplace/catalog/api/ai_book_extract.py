"""Paid AI Vision extraction from book cover, colophon & publisher intro pages."""
import base64
import json
import os
import re

import frappe
import requests
from frappe import _

from book_marketplace.auth.api.auth import _assert_profile_access
from book_marketplace.catalog.author_utils import resolve_author_canonical
from book_marketplace.catalog.paid_features import assert_paid_feature

MAX_IMAGES = 4
MAX_IMAGE_BYTES = 6 * 1024 * 1024

ALLOWED_ROLES_FALLBACK = [
    "مصنف", "مولف", "مرتب", "شارح", "محشی", "تعلیق", "مفسر", "مترجم",
    "محقق و مدقق", "مخرج", "اعراب و ضبط", "تہذیب و تلخیص",
]


def _load_image_part(raw_item):
    """Return (mime_type, raw_bytes) from a data URL or safe local /files/ path."""
    s = str(raw_item or "").strip()
    if not s:
        return None
    if s.startswith("data:image/"):
        head, _, b64 = s.partition(",")
        mime = head[5:].split(";")[0].strip() or "image/jpeg"
        raw = base64.b64decode(b64)
        if len(raw) > MAX_IMAGE_BYTES:
            frappe.throw(_("Each image must be smaller than 6 MB."))
        return mime, raw
    if s.startswith("/files/") or s.startswith("/private/files/"):
        rel = s.lstrip("/")
        fpath = frappe.get_site_path("public", rel) if s.startswith("/files/") else frappe.get_site_path(rel)
        if not os.path.isfile(fpath):
            return None
        with open(fpath, "rb") as f:
            raw = f.read(MAX_IMAGE_BYTES + 1)
        if len(raw) > MAX_IMAGE_BYTES:
            frappe.throw(_("Each image must be smaller than 6 MB."))
        ext = os.path.splitext(fpath)[1].lower()
        mime = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
        return mime, raw
    frappe.throw(_("Unsupported image format. Upload image files directly."))


def _extract_json(text):
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if m:
        text = m.group(1)
    else:
        i, j = text.find("{"), text.rfind("}")
        if i != -1 and j > i:
            text = text[i:j + 1]
    return json.loads(text)


def _prompt(role_names):
    roles_str = "، ".join(role_names)
    return (
        "You are an expert Pakistani/Islamic book cataloger fluent in Urdu, Arabic, and English.\n"
        "The user uploaded 1 to 4 photos of the same book (front cover, inner title/colophon/publication page, "
        "and the publisher's introduction/muqaddimah page).\n"
        "Extract accurate structured bibliographic metadata into STRICT JSON ONLY with these exact keys "
        "(use null or empty string if a field is not visible; do NOT invent facts):\n"
        "{\n"
        '  "title": "Main book title in primary language (Urdu/Arabic/English)",\n'
        '  "title_ur": "Urdu/Arabic title if applicable",\n'
        '  "title_en": "English title or transliteration if printed",\n'
        '  "subtitle": "Subtitle or short descriptor if printed",\n'
        '  "author": "Primary author name cleanly without extra noise",\n'
        '  "author_en": "English spelling of author if printed",\n'
        '  "contributors": [{"name": "Scholar name", "role": "Role", "note": ""}],\n'
        '  "publisher_name": "Publisher name if printed",\n'
        '  "language": "One of: Urdu, Arabic, English, Persian, Pashto, Sindhi, Punjabi, Balochi, Roman Urdu, Other",\n'
        '  "book_type": "Single Volume or Multi Volume",\n'
        '  "volume_count": integer or null,\n'
        '  "page_count": integer or null,\n'
        '  "binding": "One of: Hardcover, Paperback, Flexi Bind, Board Book, Spiral, Other, or empty string",\n'
        '  "isbn": "ISBN digits/string or empty string",\n'
        '  "composition_year": "Year of writing/tasneef (e.g. 1323ھ or 1905) if mentioned",\n'
        '  "publication_year": 4-digit CE integer if printed, else null,\n'
        '  "edition": "Edition label if printed",\n'
        '  "introduction": "1-2 concise Urdu sentences summarizing the book",\n'
        '  "description": "Clean complete Urdu/Arabic/English book introduction & features transcribed and organized from the publisher intro/preface page",\n'
        '  "suggested_subjects": ["Subject 1", "Subject 2"]\n'
        "}\n"
        f"For contributors[].role choose ONLY from: {roles_str}."
    )


def _call_gemini(api_key, model, prompt, image_parts):
    model = (model or "gemini-2.5-flash").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    parts = [{"text": prompt}]
    for mime, raw in image_parts:
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(raw).decode("ascii")}})
    resp = requests.post(
        url,
        params={"key": api_key},
        json={
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
        },
        timeout=50,
    )
    if resp.status_code >= 400:
        frappe.throw(_("Gemini API error ({0}): {1}").format(resp.status_code, resp.text[:300]))
    data = resp.json()
    text = "".join(
        p.get("text", "")
        for p in (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
    )
    return _extract_json(text), model


def _call_openai(api_key, model, prompt, image_parts):
    model = (model or "gpt-4o-mini").strip()
    content = [{"type": "text", "text": prompt}]
    for mime, raw in image_parts:
        uri = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
        content.append({"type": "image_url", "image_url": {"url": uri}})
    resp = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": content}],
        },
        timeout=50,
    )
    if resp.status_code >= 400:
        frappe.throw(_("OpenAI API error ({0}): {1}").format(resp.status_code, resp.text[:300]))
    text = resp.json()["choices"][0]["message"]["content"]
    return _extract_json(text), model


def _call_anthropic(api_key, model, prompt, image_parts):
    model = (model or "claude-3-5-sonnet-latest").strip()
    content = []
    for mime, raw in image_parts:
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(raw).decode("ascii")},
        })
    content.append({"type": "text", "text": prompt})
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
        json={"model": model, "max_tokens": 2048, "temperature": 0.1, "messages": [{"role": "user", "content": content}]},
        timeout=50,
    )
    if resp.status_code >= 400:
        frappe.throw(_("Anthropic API error ({0}): {1}").format(resp.status_code, resp.text[:300]))
    blocks = resp.json().get("content") or []
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    return _extract_json(text), model


@frappe.whitelist()
def extract_book_from_photos(profile_id, images):
    """Extract book metadata & description from 1-4 uploaded book photos (Paid Pro feature)."""
    _assert_profile_access(profile_id, "catalog.edit")
    assert_paid_feature(
        profile_id,
        "enable_ai_photo_import",
        "تصاویر سے خودکار کتاب اندراج",
        "AI Photo-to-Book Extraction",
    )

    if isinstance(images, str):
        images = frappe.parse_json(images)
    if not isinstance(images, (list, tuple)) or not images:
        frappe.throw(_("Please upload 1 to 4 book photos first."))
    if len(images) > MAX_IMAGES:
        frappe.throw(_("At most {0} images can be processed at once.").format(MAX_IMAGES))

    settings = frappe.get_single("AI Import Settings")
    if not int(settings.get("enabled") or 0):
        frappe.throw(_("AI Catalog Import is currently disabled in site settings."))
    api_key = settings.get_password("api_key", raise_exception=False)
    if not api_key:
        frappe.throw(_("AI API key is not configured in AI Import Settings."))

    image_parts = [p for p in (_load_image_part(im) for im in images) if p]
    if not image_parts:
        frappe.throw(_("No valid image found."))

    role_names = []
    if frappe.db.exists("DocType", "Contributor Role"):
        role_names = frappe.get_all("Contributor Role", filters={"is_group": 0}, pluck="name", limit_page_length=0)
    if not role_names:
        role_names = list(ALLOWED_ROLES_FALLBACK)

    provider = (settings.get("provider") or "Gemini").strip()
    model = (settings.get("model") or "").strip()
    prompt = _prompt(role_names)

    if provider == "OpenAI":
        raw_out, used_model = _call_openai(api_key, model, prompt, image_parts)
    elif provider == "Anthropic":
        raw_out, used_model = _call_anthropic(api_key, model, prompt, image_parts)
    else:
        raw_out, used_model = _call_gemini(api_key, model, prompt, image_parts)

    # Canonicalize author and contributors safely
    author = " ".join(str(raw_out.get("author") or "").split())
    if author:
        canon = resolve_author_canonical(author)
        if canon:
            author = canon

    clean_contribs = []
    valid_role_set = set(role_names)
    for c in raw_out.get("contributors") or []:
        if not isinstance(c, dict):
            continue
        cname = " ".join(str(c.get("name") or "").split())
        if not cname:
            continue
        cname = resolve_author_canonical(cname) or cname
        role = str(c.get("role") or "شارح").strip()
        if role not in valid_role_set:
            role = "شارح"
        clean_contribs.append({"author_profile": cname, "role": role, "note": str(c.get("note") or "").strip()})

    pub_year = raw_out.get("publication_year")
    try:
        pub_year = int(pub_year) if pub_year else None
    except Exception:
        pub_year = None

    vol_count = raw_out.get("volume_count")
    try:
        vol_count = int(vol_count) if vol_count else None
    except Exception:
        vol_count = None

    page_count = raw_out.get("page_count")
    try:
        page_count = int(page_count) if page_count else None
    except Exception:
        page_count = None

    extracted = {
        "title": str(raw_out.get("title") or "").strip(),
        "title_ur": str(raw_out.get("title_ur") or "").strip(),
        "title_en": str(raw_out.get("title_en") or "").strip(),
        "subtitle": str(raw_out.get("subtitle") or "").strip(),
        "author": author,
        "author_en": str(raw_out.get("author_en") or "").strip(),
        "contributors": clean_contribs,
        "publisher_name": str(raw_out.get("publisher_name") or "").strip(),
        "language": str(raw_out.get("language") or "Urdu").strip(),
        "book_type": "Multi Volume" if raw_out.get("book_type") == "Multi Volume" or (vol_count and vol_count > 1) else "Single Volume",
        "volume_count": vol_count,
        "page_count": page_count,
        "binding": str(raw_out.get("binding") or "").strip(),
        "isbn": str(raw_out.get("isbn") or "").strip(),
        "composition_year": str(raw_out.get("composition_year") or "").strip()[:32],
        "publication_year": pub_year,
        "edition": str(raw_out.get("edition") or "").strip(),
        "introduction": str(raw_out.get("introduction") or "").strip(),
        "description": str(raw_out.get("description") or "").strip(),
        "suggested_subjects": [str(s).strip() for s in (raw_out.get("suggested_subjects") or []) if str(s).strip()][:6],
    }
    return {"extracted": extracted, "provider": provider, "model": used_model}
