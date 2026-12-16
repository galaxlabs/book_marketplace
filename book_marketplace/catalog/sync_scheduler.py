"""Resumable, rate-limited 10-minute scheduler for syncing publisher catalogs."""
import json
import os
import re
import time
import html
import urllib.request
from datetime import datetime, timezone

import frappe

STATE_REL = ("private", "files", "publisher_sync_state.json")
MAX_PUBLISHERS_PER_RUN = 3
MAX_PAGES_PER_RUN = 3
RUN_BUDGET_SECONDS = 45
HTTP_TIMEOUT = 8
NO_FEED_RETRY_HOURS = 168  # 7 days
DONE_RETRY_HOURS = 24      # 1 day


def _state_path():
    return frappe.get_site_path(*STATE_REL)


def _load_state():
    path = _state_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"cursor": 0, "publishers": {}, "last_run": {}}


def _save_state(state):
    path = _state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def _hours_since(iso_str):
    if not iso_str:
        return 9999.0
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
    except Exception:
        return 9999.0


def _fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        body = r.read().decode("utf-8", "ignore")
        if not body.lstrip().startswith(("{", "[")):
            return None
        return json.loads(body)


def _strip_html(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _detect_and_fetch_page(base, kind, page):
    base = base.rstrip("/")
    if kind in (None, "shopify"):
        try:
            d = _fetch_json(f"{base}/products.json?limit=250&page={page}")
            if isinstance(d, dict) and isinstance(d.get("products"), list):
                prods = d["products"]
                items = []
                for p in prods:
                    v = (p.get("variants") or [{}])[0]
                    imgs = p.get("images") or []
                    try:
                        price = float(v.get("price") or 0)
                    except Exception:
                        price = 0.0
                    items.append({
                        "title": (p.get("title") or "").strip(),
                        "desc": _strip_html(p.get("body_html") or ""),
                        "sku": (v.get("sku") or "").strip(),
                        "barcode": (v.get("barcode") or "").strip(),
                        "price": price,
                        "img": imgs[0].get("src") if imgs else "",
                        "tags": " ".join(p.get("tags") or []) + " " + (p.get("product_type") or ""),
                    })
                return "shopify", items, len(prods) >= 250
        except Exception:
            if kind == "shopify":
                return "shopify", [], False
    if kind in (None, "woo"):
        try:
            prods = _fetch_json(f"{base}/wp-json/wc/store/v1/products?per_page=100&page={page}")
            if isinstance(prods, list):
                items = []
                for p in prods:
                    prices = p.get("prices") or {}
                    minor = int(prices.get("currency_minor_unit") or 0)
                    raw_p = prices.get("price") or prices.get("regular_price") or "0"
                    try:
                        price = float(raw_p) / (10 ** minor if minor else 1)
                    except Exception:
                        price = 0.0
                    imgs = p.get("images") or []
                    cats = " ".join(c.get("name", "") for c in (p.get("categories") or []))
                    items.append({
                        "title": html.unescape((p.get("name") or "").strip()),
                        "desc": _strip_html(p.get("description") or p.get("short_description") or ""),
                        "sku": (lambda s: "" if re.match(r"^[0-9a-f]{10,}$", s) else s)((p.get("sku") or "").strip()),
                        "barcode": "",
                        "price": price,
                        "img": imgs[0].get("src") if imgs else "",
                        "tags": cats,
                    })
                return "woo", items, len(prods) >= 100
        except Exception:
            pass
    return None, [], False


def _upsert_item(pub_name, it):
    t = (it.get("title") or "").strip()
    if not t:
        return 0
    if frappe.db.sql(
        "SELECT 1 FROM `tabBook` WHERE publisher=%s AND (title=%s OR title_en=%s)",
        (pub_name, t, t),
    ):
        return 0
    is_ur = bool(re.search(r"[\u0600-\u06FF]", t))
    lang = "Urdu" if is_ur else "English"
    full = f"{t} {it.get('tags', '')}"
    if re.search(r"\brehal\b|رحل|\bghilaf\b|غلاف|stationery|pen\b|notebook", full, re.I):
        world, cat = "لوازمات", "اسٹیشنری و تعلیمی لوازمات"
    elif re.search(r"\bquran\b|mushaf|قرآن|مصحف|tajweed", full, re.I) and not re.search(
        r"tafseer|tafsir|hadith|history|story|guide|study", full, re.I
    ):
        world, cat = "قرآن کریم", "قرآن کریم"
    else:
        world = "کتاب"
        if re.search(r"css|pms|mdcat|ecat|nts|fpsc|ppsc|issb|guide|exam|past\s*paper", full, re.I):
            cat = "مقابلہ جاتی و پیشہ ورانہ"
        elif re.search(r"medical|anatomy|mbbs|nursing|pharmacy|health", full, re.I):
            cat = "طب و صحت"
        elif re.search(r"computer|python|java|ai\b|software|coding|tech", full, re.I):
            cat = "سائنس و ٹیکنالوجی"
        elif re.search(r"accounting|finance|business|commerce|economics", full, re.I):
            cat = "کاروبار و مالیات"
        elif re.search(r"novel|poetry|urdu\s*lit|adab|ناول|شاعری|ادب", full, re.I):
            cat = "ادب و لسانیات"
        else:
            cat = "مذہب و روحانیت"

    isbn = (
        it["barcode"]
        if (it.get("barcode") and re.match(r"^(97[89])?\d{9,10}[\dX]?$", it["barcode"]))
        else ""
    )
    safe_t = re.sub(r"/+", "-", t)[:100]
    bname = f"{safe_t} - {pub_name}"
    if frappe.db.exists("Book", bname):
        bname = f"{safe_t[:85]} ({re.sub(r'/+', '-', it.get('sku') or 'v')}) - {pub_name}"
    if frappe.db.exists("Book", bname):
        return 0

    doc = frappe.get_doc({
        "doctype": "Book",
        "name": bname,
        "title": t[:140],
        "title_en": t[:140] if not is_ur else None,
        "title_ur": t[:140] if is_ur else None,
        "publisher": pub_name,
        "item_world": world,
        "language": lang,
        "article_number": (it.get("sku") or "")[:40],
        "isbn": isbn[:20] if isbn else "",
        "set_mrp": it["price"] if (it.get("price") or 0) > 0 else 0,
        "cover_image": (it.get("img") or "")[:500],
        "description": (it.get("desc") or "")[:2000],
        "global_visibility": 1,
    })
    if frappe.db.exists("Book Category", cat):
        doc.append("classifications", {"category": cat})
    try:
        doc.insert(ignore_permissions=True)
        import hashlib
        h = hashlib.md5(f"{pub_name}|{bname}".encode()).hexdigest()[:10]
        bci = frappe.get_doc({
            "doctype": "Business Catalog Item",
            "name": f"BCI-{pub_name}-{h}"[:140],
            "business_profile": pub_name,
            "book": bname,
            "selling_price": it["price"] if (it.get("price") or 0) > 0 else 0,
            "article_code": (it.get("sku") or "")[:40],
            "variant_name": (it.get("sku") or "")[:140],
            "is_active": 1,
        })
        bci.flags.name_set = True
        try:
            bci.insert(ignore_permissions=True)
        except Exception:
            pass
        return 1
    except Exception:
        return 0


@frappe.whitelist()
def run_scheduled_sync(max_publishers=MAX_PUBLISHERS_PER_RUN):
    """Process a small batch of publishers per 10-min tick, resuming from saved cursor/page."""
    t0 = time.monotonic()
    state = _load_state()
    pubs = frappe.db.sql(
        "SELECT name, business_name, website FROM `tabBusinessProfile` "
        "WHERE status='Approved' AND COALESCE(website, '') != '' ORDER BY name",
        as_dict=True,
    )
    if not pubs:
        return {"processed": 0, "inserted": 0}

    n = len(pubs)
    idx = int(state.get("cursor") or 0) % n
    processed = 0
    total_inserted = 0
    checked = 0

    while checked < n and processed < int(max_publishers):
        if time.monotonic() - t0 > RUN_BUDGET_SECONDS:
            break
        pub = pubs[idx]
        idx = (idx + 1) % n
        checked += 1

        pstate = state["publishers"].get(pub.name, {})
        st = pstate.get("status")
        age = _hours_since(pstate.get("last_sync"))
        if st == "no_feed" and age < NO_FEED_RETRY_HOURS:
            continue
        if st == "done" and age < DONE_RETRY_HOURS:
            continue

        page = int(pstate.get("page") or 1) if st == "in_progress" else 1
        kind = pstate.get("kind") if st == "in_progress" else None
        ins_here = 0
        pages_done = 0
        has_more = False

        while pages_done < MAX_PAGES_PER_RUN and (time.monotonic() - t0 <= RUN_BUDGET_SECONDS):
            det_kind, items, has_more = _detect_and_fetch_page(pub.website, kind, page)
            if not det_kind:
                if page == 1:
                    pstate = {
                        "status": "no_feed",
                        "last_sync": datetime.now(timezone.utc).isoformat(),
                        "total_inserted": pstate.get("total_inserted", 0),
                    }
                break
            kind = det_kind
            for it in items:
                ins_here += _upsert_item(pub.name, it)
            frappe.db.commit()
            pages_done += 1
            page += 1
            if not has_more:
                break

        if pages_done > 0:
            pstate = {
                "status": "in_progress" if has_more else "done",
                "kind": kind,
                "page": page if has_more else 1,
                "last_sync": datetime.now(timezone.utc).isoformat(),
                "total_inserted": int(pstate.get("total_inserted", 0)) + ins_here,
            }
        state["publishers"][pub.name] = pstate
        processed += 1
        total_inserted += ins_here

    state["cursor"] = idx
    state["last_run"] = {
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "processed": processed,
        "inserted": total_inserted,
        "duration_s": round(time.monotonic() - t0, 2),
    }
    _save_state(state)
    return state["last_run"]


@frappe.whitelist()
def get_sync_status():
    state = _load_state()
    counts = {}
    for v in state.get("publishers", {}).values():
        st = v.get("status", "unknown")
        counts[st] = counts.get(st, 0) + 1
    return {
        "cursor": state.get("cursor", 0),
        "last_run": state.get("last_run", {}),
        "summary": counts,
    }
