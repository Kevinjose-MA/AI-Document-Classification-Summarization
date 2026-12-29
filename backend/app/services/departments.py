"""Per-organization department configuration.

Each organization may define its own departments: a short key (stored on documents
and users), a display label, a responsibility description given to the classifier,
and optional keywords. Organizations that have not configured any use the defaults
below, which are the departments the system was built and evaluated with.
"""
import re
from typing import Optional

from app.core.constants import DEPARTMENTS

DEPARTMENT_KEYWORDS = {
    "hr": [
        "resume", "cv", "curriculum vitae", "experience", "education",
        "skills", "employment", "designation", "worked at"
    ],
    "finance": [
        "invoice", "payment", "salary", "payslip", "bank", "gst",
        "amount", "tax", "financial", "balance sheet"
    ],
    "legal": [
        "agreement", "contract", "nda", "terms and conditions",
        "legal", "liability", "clause", "jurisdiction"
    ],
    "engineering": [
        "architecture", "system design", "api", "database",
        "implementation", "code", "specification"
    ]
}


# What each department is responsible for, given to the LLM so it routes by responsibility
# rather than vocabulary. Without these, "general" was never chosen (synthetic dev run,
# 2026-12-17). Organisation-specific: confirm against the real department charter.
DEPARTMENT_RESPONSIBILITIES = {
    "engineering": "technical design, drawings and specifications; construction; maintenance and "
                   "repair of equipment, infrastructure and IT systems",
    "finance":     "invoices, payments, budgets, payroll processing, taxes and accounts",
    "legal":       "contracts and agreements, legal notices, disputes, litigation and legal opinions",
    "hr":          "recruitment, job applications and résumés, appointments, leave, transfers, "
                   "training and disciplinary matters concerning individual employees",
    "operations":  "day-to-day running of services: schedules, service and site operations, "
                   "logistics and operational incidents",
    "compliance":  "regulatory and statutory requirements, licences, inspections by authorities, "
                   "safety and environmental compliance, policy audits",
    "general":     "organisation-wide announcements and administrative notices not owned by one "
                   "department, such as holidays, facility closures, events and general circulars",
}
assert set(DEPARTMENT_RESPONSIBILITIES) == set(DEPARTMENTS)

DEFAULT_LABELS = {"hr": "HR"}

KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{1,29}$")
MAX_DEPARTMENTS, MAX_LABEL, MAX_RESPONSIBILITY = 30, 40, 300
MAX_KEYWORDS, MAX_KEYWORD = 50, 40
REQUIRED_KEY = "general"   # fallback when nothing else fits; can be relabelled, not removed


def default_departments() -> list:
    return [{"key": k,
             "label": DEFAULT_LABELS.get(k, k.capitalize()),
             "responsibility": DEPARTMENT_RESPONSIBILITIES[k],
             "keywords": list(DEPARTMENT_KEYWORDS.get(k, []))}
            for k in DEPARTMENTS]


def departments_for(org_id: Optional[str]) -> list:
    """The organization's departments, or the defaults if it has none configured."""
    if org_id:
        from app.models.models import OrganizationModel
        try:
            org = OrganizationModel.objects(id=org_id).only("departments").first()
        except Exception:
            org = None
        if org and org.departments:
            return [dict(d) for d in org.departments]
    return default_departments()


def department_keys(org_id: Optional[str]) -> list:
    return [d["key"] for d in departments_for(org_id)]


def _one_line(value, limit: int, field: str) -> str:
    text = " ".join(str(value or "").split())   # no newlines: these go into the classifier prompt
    if len(text) > limit:
        raise ValueError(f"{field} must be at most {limit} characters")
    return text


def validate_departments(raw) -> list:
    """Normalize an admin-supplied department list; raises ValueError with a readable message."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("Provide at least one department")
    if len(raw) > MAX_DEPARTMENTS:
        raise ValueError(f"At most {MAX_DEPARTMENTS} departments")
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each department must be an object")
        key = str(item.get("key") or "").strip().lower()
        if not KEY_RE.match(key):
            raise ValueError(f"Invalid key {key!r}: use 2-30 lowercase letters, digits, '-' or '_', "
                             "starting with a letter")
        if key in seen:
            raise ValueError(f"Duplicate department {key!r}")
        seen.add(key)
        label = _one_line(item.get("label") or key.capitalize(), MAX_LABEL, f"Label of {key!r}")
        responsibility = _one_line(item.get("responsibility"), MAX_RESPONSIBILITY,
                                   f"Responsibility of {key!r}")
        if not responsibility:
            raise ValueError(f"Describe what {key!r} is responsible for; the classifier relies on it")
        keywords = item.get("keywords") or []
        if not isinstance(keywords, list) or len(keywords) > MAX_KEYWORDS:
            raise ValueError(f"Keywords of {key!r} must be a list of at most {MAX_KEYWORDS}")
        kws = []
        for kw in keywords:
            kw = _one_line(kw, MAX_KEYWORD, f"A keyword of {key!r}").lower()
            if kw and kw not in kws:
                kws.append(kw)
        out.append({"key": key, "label": label, "responsibility": responsibility, "keywords": kws})
    if REQUIRED_KEY not in seen:
        raise ValueError(f"The {REQUIRED_KEY!r} department is required (it is the fallback); "
                         "you may rename its label")
    return out
