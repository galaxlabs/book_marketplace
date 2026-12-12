"""A publisher's own software feed (JSON or CSV link): our server pulls it and keeps the book list in step."""
import csv
import io
import ipaddress
import json
import re
import socket
from urllib.parse import urljoin, urlparse

import frappe
import requests
from frappe import _
from frappe.utils import now_datetime, get_datetime, add_to_date
from book_marketplace.catalog.paid_features import assert_paid_feature, has_paid_feature

MAX_BYTES = 10 * 1024 * 1024
TIMEOUT = 20
OUR_COLUMNS = ["title", "title_ur", "author", "language", "isbn", "variant_name", "article_code",
               "selling_price", "trade_price", "discount_percent", "is_active", "shelf", "storage_place"]


def _assert_owner(profile_id):
    owner = frappe.db.get_value("BusinessProfile", profile_id, "user")
    if owner != frappe.session.user and "System Manager" not in frappe.get_roles():
        frappe.throw(_("Only the owner of the business can manage its data links."), frappe.PermissionError)


def _check_host(url):
    """Only public http(s) addresses: never this server, the local network or cloud metadata."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        frappe.throw(_("The link must start with http:// or https://"))
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80))
    except socket.gaierror:
        frappe.throw(_("The address of this link could not be found."))
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            frappe.throw(_("This link points to a private address and cannot be used."))


def _fetch(url, header_name=None, header_value=None):
    headers = {"User-Agent": "KitabBazaar-Sync/1.0", "Accept": "application/json, text/csv, */*"}
    if header_name and header_value:
        headers[header_name] = header_value
    for _hop in range(4):
        _check_host(url)
        r = requests.get(url, headers=headers, timeout=TIMEOUT, stream=True, allow_redirects=False)
        if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
            url = urljoin(url, r.headers.get("Location", ""))
            continue
        if r.status_code >= 400:
            frappe.throw(_("The link answered with error {0}.").format(r.status_code))
        data = b""
        for chunk in r.iter_content(65536):
            data += chunk
            if len(data) > MAX_BYTES:
                frappe.throw(_("The data is larger than 10 MB."))
        return data.decode(r.encoding or "utf-8", errors="replace").lstrip("﻿")
    frappe.throw(_("Too many redirects."))


def _records(text, fmt):
    """Rows as dicts: CSV with a header row, or JSON (a list, or an object holding the first list)."""
    if fmt == "CSV":
        return [dict(r) for r in csv.DictReader(io.StringIO(text))]
    data = json.loads(text)
    if isinstance(data, dict):
        for key in ("data", "items", "products", "books", "results", "rows"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = next((v for v in data.values() if isinstance(v, list)), [])
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def _get(obj, path):
    """A value by name, or by a dotted path into nested objects (e.g. 'prices.retail')."""
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _map(records, field_map):
    fmap = field_map or {}
    out = []
    for rec in records:
        row = {}
        for col in OUR_COLUMNS:
            val = _get(rec, fmap.get(col, col))
            if val is not None and not isinstance(val, (dict, list)):
                row[col] = str(val)
        out.append(row)
    return out


def _load_map(raw):
    if not raw:
        return {}
    try:
        m = json.loads(raw) if isinstance(raw, str) else raw
        return {k: v for k, v in m.items() if k in OUR_COLUMNS and v}
    except Exception:
        frappe.throw(_("Field Map must be JSON, for example {\"title\": \"name\"}."))


@frappe.whitelist()
def list_sources(profile_id):
    _assert_owner(profile_id)
    return frappe.get_all("Publisher Data Source", filters={"business_profile": profile_id},
                          fields=["name", "source_name", "url", "source_format", "field_map", "is_active", "frequency",
                                  "auth_header_name", "last_sync", "last_status", "last_counts"], order_by="creation asc")


@frappe.whitelist()
def save_source(profile_id, url, source_name=None, source_format="JSON", field_map=None, frequency="Daily",
                is_active=1, auth_header_name=None, auth_header_value=None, name=None):
    _assert_owner(profile_id)
    assert_paid_feature(profile_id, "enable_price_sync", "خودکار قیمت سنک لنکس", "Automated Price Sync Links")
    _check_host(url)
    fmap = _load_map(field_map)
    doc = frappe.get_doc("Publisher Data Source", name) if name else frappe.new_doc("Publisher Data Source")
    if name and doc.business_profile != profile_id:
        frappe.throw(_("Not this business's link."), frappe.PermissionError)
    doc.update({"business_profile": profile_id, "url": url.strip(), "source_name": (source_name or "").strip() or urlparse(url).hostname,
                "source_format": "CSV" if source_format == "CSV" else "JSON", "field_map": json.dumps(fmap, ensure_ascii=False) if fmap else "",
                "frequency": frequency if frequency in ("Daily", "Hourly", "Manual") else "Daily", "is_active": 1 if int(is_active or 0) else 0,
                "auth_header_name": (auth_header_name or "").strip() or None})
    if auth_header_value:
        doc.auth_header_value = auth_header_value
    doc.save(ignore_permissions=True)
    return {"name": doc.name}


@frappe.whitelist()
def delete_source(profile_id, name):
    _assert_owner(profile_id)
    if frappe.db.get_value("Publisher Data Source", name, "business_profile") != profile_id:
        frappe.throw(_("Not this business's link."), frappe.PermissionError)
    frappe.delete_doc("Publisher Data Source", name, ignore_permissions=True)
    return {"deleted": name}


@frappe.whitelist()
def preview_source(profile_id, url, source_format="JSON", field_map=None, auth_header_name=None, auth_header_value=None, name=None):
    """Fetch the link once and show the fields it has and the first rows as our columns; nothing is saved."""
    _assert_owner(profile_id)
    assert_paid_feature(profile_id, "enable_price_sync", "خودکار قیمت سنک لنکس", "Automated Price Sync Links")
    if name and not auth_header_value:
        doc = frappe.get_doc("Publisher Data Source", name)
        if doc.business_profile == profile_id and doc.auth_header_name:
            auth_header_value = doc.get_password("auth_header_value", raise_exception=False)
    recs = _records(_fetch(url.strip(), auth_header_name, auth_header_value), source_format)
    fields = sorted({k for r in recs[:50] for k in r.keys()})
    mapped = _map(recs[:5], _load_map(field_map))
    from book_marketplace.catalog.api.transfer import import_rows
    check = import_rows(profile_id, _map(recs, _load_map(field_map)), dry_run=True) if recs else None
    return {"count": len(recs), "their_fields": fields, "sample": mapped, "check": check and check["counts"]}


def _sync(doc):
    from book_marketplace.catalog.api.transfer import import_rows
    try:
        secret = doc.get_password("auth_header_value", raise_exception=False) if doc.auth_header_name else None
        recs = _records(_fetch(doc.url, doc.auth_header_name, secret), doc.source_format)
        res = import_rows(doc.business_profile, _map(recs, _load_map(doc.field_map)), dry_run=False, allow_prices=True,
                          source="data_source")
        status, counts = "OK", json.dumps(res["counts"])
        frappe.db.commit()
    except Exception as e:  # keep the error on the link so the owner sees it
        frappe.db.rollback()
        status, counts = ("Error: " + str(e))[:480], ""
        res = None
    frappe.db.set_value("Publisher Data Source", doc.name, {"last_sync": now_datetime(), "last_status": status, "last_counts": counts})
    frappe.db.commit()
    return {"status": status, "counts": res and res["counts"]}


@frappe.whitelist()
def sync_now(profile_id, name):
    _assert_owner(profile_id)
    assert_paid_feature(profile_id, "enable_price_sync", "خودکار قیمت سنک لنکس", "Automated Price Sync Links")
    doc = frappe.get_doc("Publisher Data Source", name)
    if doc.business_profile != profile_id:
        frappe.throw(_("Not this business's link."), frappe.PermissionError)
    return _sync(doc)


def run_due_sources():
    """Scheduler (hourly): pull every active paid data link and paid per-book price links whose time has come."""
    for d in frappe.get_all("Publisher Data Source", filters={"is_active": 1, "frequency": ["in", ["Daily", "Hourly"]]},
                            fields=["name", "business_profile", "frequency", "last_sync"]):
        if not has_paid_feature(d.business_profile, "enable_price_sync"):
            continue
        gap = {"Hourly": 1, "Daily": 24}[d.frequency]
        if d.last_sync and get_datetime(d.last_sync) > add_to_date(now_datetime(), hours=-gap + 0.1):
            continue
        _sync(frappe.get_doc("Publisher Data Source", d.name))
    _run_due_book_price_links()



def _parse_num_price(val):
    s = re.sub(r"[^0-9.]", "", str(val or "").replace(",", ""))
    if not s:
        return None
    try:
        n = float(s)
        return n if n > 0 else None
    except ValueError:
        return None


def _extract_price_from_html(html):
    """Extract (price, availability) from a product webpage using JSON-LD, OpenGraph, or common price markup."""
    text = html or ""
    price = None
    availability = None

    # 1. JSON-LD Product / Offer blocks
    for raw_json in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', text, re.I | re.S):
        try:
            obj = json.loads(raw_json.strip())
        except Exception:
            continue
        stack = obj if isinstance(obj, list) else [obj]
        while stack:
            cur = stack.pop(0)
            if isinstance(cur, list):
                stack.extend(cur)
                continue
            if not isinstance(cur, dict):
                continue
            if "@graph" in cur and isinstance(cur["@graph"], list):
                stack.extend(cur["@graph"])
            offers = cur.get("offers")
            if isinstance(offers, list):
                offers = offers[0] if offers else None
            target = offers if isinstance(offers, dict) else cur
            for k in ("price", "lowPrice", "highPrice"):
                p = _parse_num_price(target.get(k))
                if p:
                    price = p
                    break
            avail = str(target.get("availability") or "")
            if "OutOfStock" in avail:
                availability = "Out of stock"
            elif "InStock" in avail:
                availability = "Available"
            if price:
                return round(price), availability

    # 2. Meta tags & microdata
    for pat in (
        r'<meta[^>]+(?:property|name)=["\'](?:product:price:amount|og:price:amount|twitter:data1)["\'][^>]+content=["\']([^"\']+)["\']',
        r'content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:product:price:amount|og:price:amount)["\']',
        r'itemprop=["\']price["\'][^>]+content=["\']([^"\']+)["\']',
    ):
        m = re.search(pat, text, re.I)
        if m:
            p = _parse_num_price(m.group(1))
            if p:
                return round(p), availability

    # 3. WooCommerce / common PKR / Rs markup
    for pat in (
        r'class=["\'][^"\']*woocommerce-Price-amount[^"\']*["\'][^>]*>.*?(?:Rs\.?|PKR|₨)?\s*([0-9][0-9,]*(?:\.[0-9]+)?)',
        r'(?:Rs\.?|PKR|₨)\s*([0-9][0-9,]*(?:\.[0-9]+)?)',
    ):
        m = re.search(pat, text, re.I | re.S)
        if m:
            p = _parse_num_price(m.group(1))
            if p and p < 1000000:
                return round(p), availability

    return None, availability


def _resolve_sync_target(profile_id, item_id):
    if str(item_id).startswith("OWN-"):
        book_id = str(item_id)[4:]
        book = frappe.get_doc("Book", book_id)
        if book.publisher != profile_id:
            frappe.throw(_("Only the book's publisher can manage its sync link."), frappe.PermissionError)
        return "Book", book
    doc = frappe.get_doc("Business Catalog Item", item_id)
    if doc.business_profile != profile_id:
        frappe.throw(_("Not this business's catalog row."), frappe.PermissionError)
    is_pub = frappe.db.get_value("Book", doc.book, "publisher") == profile_id
    if is_pub:
        return "Book", frappe.get_doc("Book", doc.book)
    return "Business Catalog Item", doc


@frappe.whitelist()
def set_book_price_sync_url(profile_id, item_id, url=""):
    """Save or clear the automated price-sync link for one catalog item (Paid Pro feature)."""
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "prices.edit")
    assert_paid_feature(profile_id, "enable_price_sync", "خودکار قیمت سنک لنکس", "Automated Price Sync Links")
    url = (url or "").strip()
    if url:
        _check_host(url)
    dtype, doc = _resolve_sync_target(profile_id, item_id)
    frappe.db.set_value(dtype, doc.name, "price_sync_url", url or None, update_modified=False)
    return {"item_id": item_id, "price_sync_url": url}


def _apply_book_url_sync(profile_id, dtype, doc, force=0):
    url = (doc.get("price_sync_url") or "").strip()
    if not url:
        frappe.throw(_("Please save a Price Sync Link first."))
    html = _fetch(url)
    new_price, availability = _extract_price_from_html(html)
    now_dt = now_datetime()
    if not new_price:
        frappe.db.set_value(dtype, doc.name, {
            "last_price_sync": now_dt,
            "last_price_sync_status": "No price found on page",
        }, update_modified=False)
        return {"status": "not_found", "old_price": None, "new_price": None, "availability": availability}

    old_price = frappe.utils.flt(doc.set_mrp if dtype == "Book" else doc.selling_price)
    if old_price > 0 and abs(new_price - old_price) / old_price > 0.5 and not frappe.utils.cint(force):
        frappe.db.set_value(dtype, doc.name, {
            "last_price_sync": now_dt,
            "last_price_sync_status": f"Alert: {old_price:.0f} -> {new_price:.0f} (>50%)",
        }, update_modified=False)
        return {"status": "confirm_required", "old_price": old_price, "new_price": new_price, "availability": availability}

    if old_price != new_price:
        if dtype == "Book":
            doc.set_mrp = new_price
            doc.last_price_sync = now_dt
            doc.last_price_sync_status = "OK"
            doc.save(ignore_permissions=True)
        else:
            from book_marketplace.catalog.api.catalog import _publisher_of
            pub = _publisher_of(doc.book)
            if pub in ("", profile_id):
                doc.selling_price = new_price
                doc.last_price_sync = now_dt
                doc.last_price_sync_status = "OK"
                doc.save(ignore_permissions=True)
            else:
                frappe.db.set_value(dtype, doc.name, {
                    "last_price_sync": now_dt,
                    "last_price_sync_status": f"Seen Rs. {new_price:.0f} (publisher controls price)",
                }, update_modified=False)
    else:
        frappe.db.set_value(dtype, doc.name, {
            "last_price_sync": now_dt,
            "last_price_sync_status": "OK (unchanged)",
        }, update_modified=False)

    return {"status": "updated" if old_price != new_price else "unchanged", "old_price": old_price, "new_price": new_price, "availability": availability}


@frappe.whitelist()
def sync_book_price_url(profile_id, item_id, force=0):
    """Fetch price from the saved book URL and update price (+ notify shops if publisher). Paid Pro feature."""
    from book_marketplace.auth.api.auth import _assert_profile_access
    _assert_profile_access(profile_id, "prices.edit")
    assert_paid_feature(profile_id, "enable_price_sync", "خودکار قیمت سنک لنکس", "Automated Price Sync Links")
    dtype, doc = _resolve_sync_target(profile_id, item_id)
    res = _apply_book_url_sync(profile_id, dtype, doc, force=force)
    frappe.db.commit()
    return res


def _run_due_book_price_links(limit=40):
    cutoff = add_to_date(now_datetime(), hours=-23.5)
    books = frappe.db.sql(
        """SELECT name, publisher, last_price_sync FROM tabBook
           WHERE COALESCE(price_sync_url, '') != '' AND COALESCE(publisher, '') != ''
             AND (last_price_sync IS NULL OR last_price_sync < %s)
           LIMIT %s""",
        (cutoff, limit),
        as_dict=True,
    )
    for b in books:
        if not has_paid_feature(b.publisher, "enable_price_sync"):
            continue
        try:
            _apply_book_url_sync(b.publisher, "Book", frappe.get_doc("Book", b.name), force=0)
            frappe.db.commit()
        except Exception as e:
            frappe.db.rollback()
            frappe.db.set_value("Book", b.name, {
                "last_price_sync": now_datetime(),
                "last_price_sync_status": ("Error: " + str(e))[:200],
            }, update_modified=False)
            frappe.db.commit()
