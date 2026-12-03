// src/utils/departments.js
// Must match DEPARTMENTS in backend/app/core/constants.py; the API rejects any other value.
export const DEPARTMENTS = ["engineering", "finance", "legal", "hr", "operations", "compliance", "general"];

export const deptLabel = (d) => (d === "hr" ? "HR" : d.charAt(0).toUpperCase() + d.slice(1));
