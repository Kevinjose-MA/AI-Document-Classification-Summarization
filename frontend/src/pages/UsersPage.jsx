// src/pages/UsersPage.jsx
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import api from "../api/axios";
import { isAdmin } from "../utils/auth";
import { deptLabel, useDepartments } from "../utils/departments";
import { useToast } from "../components/Toast";

const ROLES = ["admin", "hr", "engineering", "finance", "legal", "operations", "compliance", "user"];

function EditModal({ user, onClose, onSaved }) {
  const toast = useToast();
  const departments = useDepartments();
  const [form, setForm] = useState({
    role: user.role || "user",
    is_active: user.is_active ?? true,
    departments: [...(user.departments || [])],
  });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const toggleDept = (d) =>
    setForm((p) => ({
      ...p,
      departments: p.departments.includes(d) ? p.departments.filter((x) => x !== d) : [...p.departments, d],
    }));

  const save = async () => {
    try {
      setSaving(true);
      setError("");
      await api.patch(`/auth/users/${user.id}`, form);
      toast("User updated", "success");
      onSaved();
      onClose();
    } catch (err) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Failed to update user.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-sm">
      <div className="bg-white rounded-xl border border-gray-200 shadow-xl w-full max-w-sm p-6 fade-up">
        <div className="flex items-start justify-between mb-5">
          <div>
            <h3 className="text-sm font-semibold text-gray-900">Edit User</h3>
            <p className="text-xs text-gray-500 mt-0.5">{user.name || user.username}</p>
          </div>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600 transition p-1 -mr-1 rounded-lg hover:bg-gray-100">
            <svg viewBox="0 0 12 12" fill="currentColor" className="w-3.5 h-3.5">
              <path d="M2.22 2.22a.749.749 0 0 1 1.06 0L6 4.939 8.72 2.22a.749.749 0 1 1 1.06 1.06L7.061 6 9.78 8.72a.749.749 0 1 1-1.06 1.06L6 7.061 3.28 9.78a.749.749 0 1 1-1.06-1.06L4.939 6 2.22 3.28a.75.75 0 0 1 0-1.06Z" />
            </svg>
          </button>
        </div>

        {error && (
          <div className="mb-4 text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</div>
        )}

        <div className="space-y-4">
          <div>
            <label className="block text-xs font-medium text-gray-700 mb-1.5">Role</label>
            <select
              value={form.role}
              onChange={(e) => setForm((p) => ({ ...p, role: e.target.value }))}
              className="w-full text-sm border border-gray-200 rounded-lg px-3 py-2 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500 transition"
            >
              {ROLES.map((r) => (
                <option key={r} value={r} className="capitalize">{r.charAt(0).toUpperCase() + r.slice(1)}</option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-xs font-medium text-gray-700 mb-1.5">Status</label>
            <div className="flex gap-2">
              {[true, false].map((val) => (
                <button
                  key={String(val)}
                  onClick={() => setForm((p) => ({ ...p, is_active: val }))}
                  className={`flex-1 py-2 text-xs font-medium rounded-lg border transition ${
                    form.is_active === val
                      ? val
                        ? "bg-emerald-50 border-emerald-200 text-emerald-700"
                        : "bg-red-50 border-red-200 text-red-700"
                      : "bg-white border-gray-200 text-gray-500 hover:bg-gray-50"
                  }`}
                >
                  {val ? "Active" : "Inactive"}
                </button>
              ))}
            </div>
          </div>

          <div>
            <label className="block text-xs font-medium text-gray-700 mb-1.5">Departments</label>
            <div className="flex flex-wrap gap-1.5">
              {departments.map(({ key: d, label }) => {
                const on = form.departments.includes(d);
                return (
                  <button
                    key={d}
                    type="button"
                    aria-pressed={on}
                    onClick={() => toggleDept(d)}
                    className={`px-2.5 py-1 text-xs font-medium rounded-md border transition ${
                      on
                        ? "bg-blue-50 border-blue-200 text-blue-700"
                        : "bg-white border-gray-200 text-gray-500 hover:bg-gray-50"
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
            <p className="text-[11px] text-gray-400 mt-1.5">
              Members can view, review and reassign documents routed to these departments.
            </p>
          </div>
        </div>

        <div className="flex gap-2 mt-6">
          <button
            onClick={onClose}
            className="flex-1 py-2 text-sm font-medium text-gray-600 bg-gray-100 hover:bg-gray-200 rounded-lg transition"
          >
            Cancel
          </button>
          <button
            onClick={save}
            disabled={saving}
            className="flex-1 py-2 text-sm font-medium text-white bg-blue-600 hover:bg-blue-700 rounded-lg transition disabled:opacity-50"
          >
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>
    </div>
  );
}

// Adds a person to the admin's own organization with a temporary password the admin
// shares with them. (Public sign-up always creates a separate organization.)
function AddUserModal({ onClose, onSaved }) {
  const toast = useToast();
  const departments = useDepartments();
  const [form, setForm] = useState({ name: "", email: "", password: "", role: "user", departments: [] });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const set = (k) => (e) => setForm((p) => ({ ...p, [k]: e.target.value }));
  const toggleDept = (d) =>
    setForm((p) => ({
      ...p,
      departments: p.departments.includes(d) ? p.departments.filter((x) => x !== d) : [...p.departments, d],
    }));

  const save = async (e) => {
    e.preventDefault();
    if (!form.name || !form.email || form.password.length < 8) {
      setError("Name, email and a temporary password of at least 8 characters are required.");
      return;
    }
    try {
      setSaving(true);
      setError("");
      await api.post("/auth/users", form);
      toast("User added. Share the temporary password with them securely.", "success");
      onSaved();
      onClose();
    } catch (err) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Failed to add user.");
    } finally {
      setSaving(false);
    }
  };

  const input = "w-full text-sm border border-gray-200 rounded-lg px-3 py-2 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500 transition";
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-sm">
      <form onSubmit={save} className="bg-white rounded-xl border border-gray-200 shadow-xl w-full max-w-sm p-6 fade-up space-y-4">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">Add user</h3>
          <p className="text-xs text-gray-500 mt-0.5">They join your organization and must replace this temporary password at first sign-in.</p>
        </div>
        {error && <div className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</div>}
        {[["name", "Full name", "text"], ["email", "Email", "email"], ["password", "Temporary password", "password"]].map(([k, label, type]) => (
          <div key={k}>
            <label htmlFor={`add-${k}`} className="block text-xs font-medium text-gray-700 mb-1.5">{label}</label>
            <input id={`add-${k}`} type={type} value={form[k]} onChange={set(k)} className={input} autoComplete="off" />
          </div>
        ))}
        <div>
          <label htmlFor="add-role" className="block text-xs font-medium text-gray-700 mb-1.5">Role</label>
          <select id="add-role" value={form.role} onChange={set("role")} className={input}>
            {ROLES.map((r) => <option key={r} value={r}>{r.charAt(0).toUpperCase() + r.slice(1)}</option>)}
          </select>
        </div>
        <div>
          <p className="block text-xs font-medium text-gray-700 mb-1.5">Departments</p>
          <div className="flex flex-wrap gap-1.5">
            {departments.map(({ key: d, label }) => {
              const on = form.departments.includes(d);
              return (
                <button key={d} type="button" aria-pressed={on} onClick={() => toggleDept(d)}
                  className={`px-2.5 py-1 text-xs font-medium rounded-md border transition ${
                    on ? "bg-blue-50 border-blue-200 text-blue-700" : "bg-white border-gray-200 text-gray-500 hover:bg-gray-50"}`}>
                  {label}
                </button>
              );
            })}
          </div>
        </div>
        <div className="flex gap-2 pt-2">
          <button type="button" onClick={onClose} className="flex-1 py-2 text-sm font-medium text-gray-600 bg-gray-100 hover:bg-gray-200 rounded-lg transition">Cancel</button>
          <button type="submit" disabled={saving} className="flex-1 py-2 text-sm font-medium text-white bg-blue-600 hover:bg-blue-700 rounded-lg transition disabled:opacity-50">
            {saving ? "Adding…" : "Add user"}
          </button>
        </div>
      </form>
    </div>
  );
}

export default function UsersPage() {
  const navigate = useNavigate();
  const [users, setUsers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [editUser, setEditUser] = useState(null);
  const [adding, setAdding] = useState(false);

  const load = useCallback(() => {
    api.get("/auth/users")
      .then((r) => setUsers(r.data))
      .catch(console.error)
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    if (!isAdmin()) { navigate("/dashboard"); return; }
    load();
  }, [load, navigate]);

  return (
    <>
      {adding && <AddUserModal onClose={() => setAdding(false)} onSaved={load} />}
      {editUser && (
        <EditModal
          user={editUser}
          onClose={() => setEditUser(null)}
          onSaved={load}
        />
      )}

      <div className="space-y-4 max-w-[1200px]">
        <div className="fade-up flex items-end justify-between gap-4">
          <div>
            <h1 className="text-xl font-semibold text-gray-900">Users</h1>
            <p className="text-sm text-gray-500 mt-0.5">People in your organization, their roles and departments</p>
          </div>
          <button onClick={() => setAdding(true)}
            className="text-sm font-medium text-white bg-blue-600 hover:bg-blue-700 px-4 py-2 rounded-lg transition">
            Add user
          </button>
        </div>

        <div className="fade-up d1 bg-white border border-gray-200 rounded-xl overflow-hidden">
          {loading ? (
            <div className="divide-y divide-gray-100">
              {Array(5).fill(0).map((_, i) => (
                <div key={i} className="flex items-center gap-4 px-5 py-4 animate-pulse">
                  <div className="w-8 h-8 rounded-full bg-gray-100 shrink-0" />
                  <div className="flex-1 space-y-2">
                    <div className="h-3 bg-gray-100 rounded w-1/4" />
                    <div className="h-2.5 bg-gray-100 rounded w-1/3" />
                  </div>
                  <div className="h-5 w-16 bg-gray-100 rounded-md" />
                  <div className="h-7 w-16 bg-gray-100 rounded-lg" />
                </div>
              ))}
            </div>
          ) : (
            <table className="w-full">
              <thead>
                <tr className="bg-gray-50 border-b border-gray-200">
                  <th className="px-5 py-3 text-left text-xs font-semibold text-gray-500 uppercase tracking-wide">User</th>
                  <th className="px-4 py-3 text-left text-xs font-semibold text-gray-500 uppercase tracking-wide">Role</th>
                  <th className="px-4 py-3 text-left text-xs font-semibold text-gray-500 uppercase tracking-wide">Departments</th>
                  <th className="px-4 py-3 text-left text-xs font-semibold text-gray-500 uppercase tracking-wide">Status</th>
                  <th className="px-4 py-3 text-left text-xs font-semibold text-gray-500 uppercase tracking-wide">Joined</th>
                  <th className="px-4 py-3" />
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {users.map((u) => (
                  <tr key={u.id} className="hover:bg-gray-50 transition-colors">
                    <td className="px-5 py-3.5">
                      <div className="flex items-center gap-3">
                        <div className="w-8 h-8 rounded-full bg-blue-600 text-white text-xs font-semibold flex items-center justify-center shrink-0">
                          {(u.name || u.username || "?")[0].toUpperCase()}
                        </div>
                        <div>
                          <p className="text-sm font-medium text-gray-900">{u.name || u.username}</p>
                          <p className="text-xs text-gray-500">{u.email}</p>
                        </div>
                      </div>
                    </td>
                    <td className="px-4 py-3.5">
                      <span className="text-sm text-gray-700 capitalize">{u.role || "user"}</span>
                    </td>
                    <td className="px-4 py-3.5">
                      {u.departments?.length ? (
                        <div className="flex flex-wrap gap-1">
                          {u.departments.map((d) => (
                            <span key={d} className="text-[11px] font-medium px-1.5 py-0.5 rounded-md bg-gray-100 text-gray-600 border border-gray-200">
                              {deptLabel(d)}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <span className="text-xs text-gray-400">None</span>
                      )}
                    </td>
                    <td className="px-4 py-3.5">
                      <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md text-xs font-medium border ${
                        u.is_active
                          ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                          : "bg-gray-100 text-gray-500 border-gray-200"
                      }`}>
                        <span className={`w-1.5 h-1.5 rounded-full ${u.is_active ? "bg-emerald-500" : "bg-gray-400"}`} />
                        {u.is_active ? "Active" : "Inactive"}
                      </span>
                    </td>
                    <td className="px-4 py-3.5">
                      <span className="text-xs text-gray-500">
                        {u.created_at
                          ? new Date(u.created_at).toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" })
                          : "—"}
                      </span>
                    </td>
                    <td className="px-4 py-3.5 text-right">
                      <button
                        onClick={() => setEditUser(u)}
                        className="text-xs font-medium text-blue-600 hover:text-blue-700 px-3 py-1.5 rounded-lg hover:bg-blue-50 border border-blue-200 transition"
                      >
                        Edit
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </>
  );
}
