"""Canonical value sets shared by API validation, access control and the classifier."""

# Departments a document can be routed to. Order is display order.
DEPARTMENTS = ("engineering", "finance", "legal", "hr", "operations", "compliance", "general")

# Roles a user account can hold. Department-named roles grant membership of that department.
ROLES = ("admin", "user") + DEPARTMENTS

# Routing states a reviewer may set through the API (values already used by the UI).
# "locked" (encrypted file) and "escalated" (SLA job) are system-set only.
REVIEWER_ROUTING_STATUSES = ("review", "ready")
ALL_ROUTING_STATUSES = REVIEWER_ROUTING_STATUSES + ("locked", "escalated")

SENSITIVITY_LEVELS = ("low", "medium", "high")
