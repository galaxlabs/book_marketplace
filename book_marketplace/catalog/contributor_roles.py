"""Contributor Role tree seeder and query helpers (مترجم، شارح، مفسر، محشی، تعلیق، اعراب، تحقیق و تدقیق…)."""
import frappe
from frappe.utils.nestedset import rebuild_tree

ROOT_ROLE = "تمام علمی کردار"

ROLE_TREE_SPEC = [
    (
        "تصنیف و تالیف",
        "Authorship & Compilation",
        10,
        [
            ("مصنف", "Author", "مصنف", "تصنیف", 11),
            ("تالیف", "Compilation", "مؤلف", "تالیف", 12),
            ("افادات", "Discourses (Ifadat)", "مقرر / افادات", "افادات", 13),
            ("ترتیب", "Editing / Arrangement", "مرتب", "ترتیب", 14),
        ],
    ),
    (
        "شرح و تفسیر",
        "Commentary & Exegesis",
        20,
        [
            ("مفسر", "Exegete (Tafsir)", "مفسر", "تفسیر", 21),
            ("شارح", "Commentator (Sharh)", "شارح", "شرح", 22),
            ("تلخیص", "Abridgment", "ملخص", "تلخیص", 23),
        ],
    ),
    (
        "حاشیہ و تعلیق",
        "Glosses & Annotations",
        30,
        [
            ("محشی", "Glossator (Hashiya)", "محشی", "حاشیہ", 31),
            ("تعلیق", "Annotation (Taliq)", "معلق", "تعلیق", 32),
            ("تشریح و فوائد", "Notes & Benefits", "محشی / شارح", "تشریح و فوائد", 33),
        ],
    ),
    (
        "ترجمہ و تعریب",
        "Translation & Arabization",
        40,
        [
            ("مترجم", "Translator", "مترجم", "ترجمہ", 41),
            ("تعریب", "Arabization (Ta'rib)", "معرب", "تعریب", 42),
        ],
    ),
    (
        "تحقیق و تخریج و اعراب",
        "Research, Takhrij & Vocalization",
        50,
        [
            ("تحقیق و تدقیق", "Research & Verification", "محقق و مدقق", "تحقیق و تدقیق", 51),
            ("تخریج", "Hadith Takhrij", "مخرج", "تخریج", 52),
            ("اعراب", "Vocalization (I'rab)", "معرب / ضابط", "اعراب و ضبط", 53),
            ("تصحیح و نظرِ ثانی", "Proofreading & Review", "مصحح", "تصحیح و نظرِ ثانی", 54),
        ],
    ),
    (
        "مقدمہ و تقریظ",
        "Foreword & Endorsement",
        60,
        [
            ("مقدمہ", "Foreword (Muqaddima)", "مقدمہ نگار", "مقدمہ", 61),
            ("تقریظ", "Endorsement (Taqriz)", "تقریظ نگار", "تقریظ", 62),
        ],
    ),
]


def _upsert_role(vals: dict):
    name = vals["role_name"]
    if frappe.db.exists("Contributor Role", name):
        frappe.db.set_value("Contributor Role", name, vals, update_modified=False)
    else:
        doc = frappe.get_doc({"doctype": "Contributor Role", **vals})
        doc.flags.ignore_permissions = True
        doc.flags.ignore_mandatory = True
        doc.insert(ignore_permissions=True)


def seed_contributor_roles():
    """Idempotently seed all 6 branches and 18 contributor roles and rebuild NestedSet."""
    _upsert_role({
        "role_name": ROOT_ROLE,
        "role_name_en": "All Contributor Roles",
        "person_title": "",
        "work_label": "",
        "sort_order": 0,
        "is_group": 1,
        "parent_contributor_role": None,
    })

    for branch_ur, branch_en, b_sort, leaves in ROLE_TREE_SPEC:
        _upsert_role({
            "role_name": branch_ur,
            "role_name_en": branch_en,
            "person_title": "",
            "work_label": "",
            "sort_order": b_sort,
            "is_group": 1,
            "parent_contributor_role": ROOT_ROLE,
        })
        for r_ur, r_en, person, work, r_sort in leaves:
            _upsert_role({
                "role_name": r_ur,
                "role_name_en": r_en,
                "person_title": person,
                "work_label": work,
                "sort_order": r_sort,
                "is_group": 0,
                "parent_contributor_role": branch_ur,
            })

    rebuild_tree("Contributor Role", "parent_contributor_role")
    frappe.db.commit()
    return {"root": ROOT_ROLE, "branches": len(ROLE_TREE_SPEC), "roles": sum(len(x[3]) for x in ROLE_TREE_SPEC)}


def get_role_tree() -> dict:
    """Return nested group -> leaf roles tree plus flat list for UI dropdowns and filters."""
    if not frappe.db.table_exists("Contributor Role"):
        return {"root": ROOT_ROLE, "groups": [], "flat": []}
    rows = frappe.db.sql(
        """SELECT name, role_name_en, person_title, work_label, sort_order, is_group, parent_contributor_role
           FROM `tabContributor Role`
           ORDER BY sort_order ASC, name ASC""",
        as_dict=True,
    )
    groups_map = {}
    groups = []
    flat = []
    for r in rows:
        if r.is_group and r.name != ROOT_ROLE:
            g = {
                "name": r.name,
                "label_en": r.role_name_en or r.name,
                "roles": [],
            }
            groups_map[r.name] = g
            groups.append(g)

    for r in rows:
        if not r.is_group:
            item = {
                "name": r.name,
                "label_en": r.role_name_en or r.name,
                "person_title": r.person_title or r.name,
                "work_label": r.work_label or r.name,
                "group": r.parent_contributor_role or "",
            }
            flat.append(item)
            if r.parent_contributor_role in groups_map:
                groups_map[r.parent_contributor_role]["roles"].append(item)

    return {"root": ROOT_ROLE, "groups": groups, "flat": flat}


def descendant_roles(role_name: str) -> list:
    """Return [role_name, ...all nested child roles] via NestedSet lft/rgt."""
    if not role_name or not frappe.db.table_exists("Contributor Role"):
        return []
    bounds = frappe.db.get_value("Contributor Role", role_name, ["lft", "rgt"], as_dict=True)
    if not bounds:
        return [role_name]
    return frappe.db.sql_list(
        "SELECT name FROM `tabContributor Role` WHERE lft >= %s AND rgt <= %s ORDER BY lft ASC",
        (bounds.lft, bounds.rgt),
    )
