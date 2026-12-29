// src/components/DepartmentsEditor.jsx
// Admin editor for the organization's departments (PUT /org/departments).
// The responsibility text is what the AI classifier reads, so it matters most.
import { useEffect, useState } from "react";
import api from "../api/axios";
import { useToast } from "./Toast";
import { setDepartments } from "../utils/departments";

const toRow = (d) => ({ ...d, keywordsText: (d.keywords || []).join(", "), isNew: false });
const fromRow = ({ key, label, responsibility, keywordsText }) => ({
  key: key.trim().toLowerCase(), label: label.trim(), responsibility: responsibility.trim(),
  keywords: keywordsText.split(",").map((k) => k.trim()).filter(Boolean),
});

function describeError(err) {
  const detail = err.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.in_use) {
    const parts = Object.entries(detail.in_use).map(([k, u]) =>
      `${k}: ${u.documents} document(s), ${u.users} member(s), ${u.sources} source(s)`);
    return `${detail.message}. ${parts.join("; ")}`;
  }
  return "Could not save departments.";
}

export default function DepartmentsEditor() {
  const toast = useToast();
  const [rows, setRows] = useState(null);
  const [isDefault, setIsDefault] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const apply = (data) => {
    setRows(data.departments.map(toRow));
    setIsDefault(data.is_default);
    setDepartments(data.departments);
  };

  useEffect(() => {
    api.get("/org").then((r) => apply(r.data)).catch(() => setError("Could not load departments."));
  }, []);

  const update = (i, field) => (e) =>
    setRows((rs) => rs.map((r, j) => (j === i ? { ...r, [field]: e.target.value } : r)));
  const remove = (i) => setRows((rs) => rs.filter((_, j) => j !== i));
  const add = () => setRows((rs) => [...rs, { key: "", label: "", responsibility: "", keywordsText: "", isNew: true }]);

  const save = async () => {
    try {
      setSaving(true); setError("");
      const r = await api.put("/org/departments", { departments: rows.map(fromRow) });
      apply(r.data);
      toast("Departments saved. New documents are classified with them.", "success");
    } catch (err) { setError(describeError(err)); } finally { setSaving(false); }
  };

  const reset = async () => {
    try {
      setSaving(true); setError("");
      const r = await api.post("/org/departments/reset");
      apply(r.data);
      toast("Default departments restored", "success");
    } catch (err) { setError(describeError(err)); } finally { setSaving(false); }
  };

  if (!rows) return <p className="text-sm text-gray-500">{error || "Loading…"}</p>;

  const input = "w-full text-sm border border-gray-200 rounded-lg px-3 py-2 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500 transition";
  return (
    <div className="space-y-3">
      <p className="text-xs text-gray-500">
        {isDefault ? "Using the default departments. " : ""}
        Describe what each department is <strong>responsible for</strong>: the AI routes documents by
        responsibility, not by vocabulary. Keywords are optional supporting evidence.
        The <code>general</code> department is the fallback and cannot be removed.
      </p>
      {error && <div className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</div>}

      {rows.map((r, i) => (
        <div key={i} className="border border-gray-200 rounded-lg p-3 space-y-2">
          <div className="flex gap-2">
            <div className="w-1/3">
              <label htmlFor={`dk-${i}`} className="block text-[11px] font-medium text-gray-600 mb-1">Key</label>
              <input id={`dk-${i}`} value={r.key} onChange={update(i, "key")} disabled={!r.isNew}
                placeholder="pharmacy" className={`${input} ${r.isNew ? "" : "bg-gray-50 text-gray-500"}`} />
            </div>
            <div className="flex-1">
              <label htmlFor={`dl-${i}`} className="block text-[11px] font-medium text-gray-600 mb-1">Label</label>
              <input id={`dl-${i}`} value={r.label} onChange={update(i, "label")} placeholder="Pharmacy" className={input} />
            </div>
            {r.key !== "general" && (
              <button type="button" onClick={() => remove(i)} aria-label={`Remove ${r.label || r.key || "department"}`}
                className="self-end text-xs text-red-600 hover:bg-red-50 border border-red-200 rounded-lg px-2.5 py-2 transition">
                Remove
              </button>
            )}
          </div>
          <div>
            <label htmlFor={`dr-${i}`} className="block text-[11px] font-medium text-gray-600 mb-1">Responsible for</label>
            <textarea id={`dr-${i}`} value={r.responsibility} onChange={update(i, "responsibility")} rows={2} maxLength={300}
              placeholder="medicine purchase, stock and prescriptions" className={input} />
          </div>
          <div>
            <label htmlFor={`dw-${i}`} className="block text-[11px] font-medium text-gray-600 mb-1">Keywords (comma-separated, optional)</label>
            <input id={`dw-${i}`} value={r.keywordsText} onChange={update(i, "keywordsText")}
              placeholder="drug, tablet, prescription" className={input} />
          </div>
        </div>
      ))}

      <div className="flex flex-wrap gap-2">
        <button type="button" onClick={add}
          className="text-sm font-medium text-blue-600 border border-blue-200 hover:bg-blue-50 px-3 py-2 rounded-lg transition">
          Add department
        </button>
        <button type="button" onClick={save} disabled={saving}
          className="text-sm font-medium text-white bg-blue-600 hover:bg-blue-700 px-4 py-2 rounded-lg transition disabled:opacity-50">
          {saving ? "Saving…" : "Save departments"}
        </button>
        {!isDefault && (
          <button type="button" onClick={reset} disabled={saving}
            className="ml-auto text-sm text-gray-600 hover:bg-gray-100 px-3 py-2 rounded-lg transition">
            Reset to defaults
          </button>
        )}
      </div>
    </div>
  );
}
