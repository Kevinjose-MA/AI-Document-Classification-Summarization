// src/utils/departments.js
// Departments are configured per organization (Settings → Departments, GET /org).
// DEFAULT_DEPARTMENTS mirrors the backend defaults and is shown until /org has loaded.
import { useEffect, useState } from "react";
import api from "../api/axios";

export const DEFAULT_DEPARTMENTS = ["engineering", "finance", "legal", "hr", "operations", "compliance", "general"];
const defaultLabel = (d) => (d === "hr" ? "HR" : d.charAt(0).toUpperCase() + d.slice(1));

let current = DEFAULT_DEPARTMENTS.map((key) => ({ key, label: defaultLabel(key) }));
let pending = null;
const listeners = new Set();

function publish(list) {
  current = list.map(({ key, label }) => ({ key, label: label || defaultLabel(key) }));
  listeners.forEach((fn) => fn(current));
}

export function loadDepartments(force = false) {
  if (!pending || force) {
    pending = api.get("/org")
      .then((r) => { publish(r.data.departments || []); return r.data; })
      .catch(() => { pending = null; return null; });   // keep defaults; retry on next use
  }
  return pending;
}

// Call after an admin saves a new configuration, and on login/logout.
export function setDepartments(list) { publish(list); pending = Promise.resolve({ departments: list }); }
export function resetDepartments() {
  pending = null;
  publish(DEFAULT_DEPARTMENTS.map((key) => ({ key, label: defaultLabel(key) })));
}

// [{key, label}] for the signed-in user's organization; re-renders when it changes.
export function useDepartments() {
  const [list, setList] = useState(current);
  useEffect(() => {
    listeners.add(setList);
    loadDepartments();
    return () => listeners.delete(setList);
  }, []);
  return list;
}

// Kept for existing callers: plain list of keys (defaults until /org loads).
export const DEPARTMENTS = DEFAULT_DEPARTMENTS;

export const deptLabel = (d) => current.find((x) => x.key === d)?.label ?? (d ? defaultLabel(d) : "");
