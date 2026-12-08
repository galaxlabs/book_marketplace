"""Darajat (درجات): the classes of درسِ نظامی. A درجہ shows its texts (متون), each text with its commentaries
(شروحات و حواشی, linked through the sharh_of field), and its solved papers (حل شدہ پرچے)."""
import frappe
from frappe.utils import cint

LEVEL_NAMES = ("درجہ ", "دورۂ حدیث")


def _is_level(name):
    return name.startswith("درجہ ") or name.startswith("دورۂ حدیث")


@frappe.whitelist(allow_guest=True)
def darajat_list():
    """All درجات (boys and girls) grouped under their sarkari names (ثانویہ عامہ، ثانویہ خاصہ، عالیہ، عالمیہ)."""
    cats = frappe.get_all("Book Category", filters={"category_type": "Department", "is_group": 0},
                          fields=["name", "category_name_ur", "parent_book_category"], limit_page_length=0)
    cats = [c for c in cats if _is_level(c.name)]
    counts = {r[0]: r[1] for r in frappe.db.sql(
        "select category, count(distinct parent) from `tabBookClassification` where parenttype='Book' group by category")}
    groups = {}
    for c in cats:
        groups.setdefault(c.parent_book_category or "", []).append({
            "name": c.name, "label": c.category_name_ur or c.name, "books": counts.get(c.name, 0),
            "girls": c.name.endswith("(بنات)")})
    order = ["ثانویہ عامہ", "ثانویہ خاصہ", "عالیہ", "عالمیہ"]
    return [{"group": g, "levels": sorted(groups[g], key=lambda x: x["name"])}
            for g in sorted(groups, key=lambda g: order.index(g) if g in order else 99)]


@frappe.whitelist(allow_guest=True)
def darajat_texts(level):
    """A درجہ: its texts, each with its commentaries (sharh_of), and its solved papers."""
    if not level or not frappe.db.exists("Book Category", level):
        return None
    texts = frappe.db.sql("""select b.name, b.title, b.author from `tabBook` b
        join `tabBookClassification` c on c.parent=b.name and c.parenttype='Book' and c.category=%s
        where ifnull(b.sharh_of,'')='' and b.title not like 'حل شدہ%%' and not exists (
            select 1 from `tabBookClassification` t where t.parent=b.name and t.parenttype='Book' and t.category='حل شدہ پرچہ جات')
        order by b.title""", level, as_dict=True)
    out = []
    for t in texts:
        coms = frappe.db.sql("select name, title, author from `tabBook` where sharh_of=%s order by title",
                             t.name, as_dict=True)
        out.append({"book_id": t.name, "title": t.title, "author": t.author or "",
                    "commentaries": [{"book_id": c.name, "title": c.title, "author": c.author or ""} for c in coms]})
    papers = frappe.db.sql("""select b.name, b.title, b.author from `tabBook` b
        join `tabBookClassification` c on c.parent=b.name and c.parenttype='Book' and c.category=%s
        join `tabBookClassification` t on t.parent=b.name and t.parenttype='Book' and t.category='حل شدہ پرچہ جات'
        order by b.title""", level, as_dict=True)
    label = frappe.db.get_value("Book Category", level, "category_name_ur") or level
    return {"level": level, "label": label, "texts": out,
            "papers": [{"book_id": p.name, "title": p.title, "author": p.author or ""} for p in papers]}
