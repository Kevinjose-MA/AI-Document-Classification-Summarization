// pages/ChangePassword.jsx
// Accounts an admin created must replace the temporary password before the API lets them in
// (the backend answers 403 "password_change_required"; api/axios.js redirects here).
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import api from "../api/axios";

const INPUT = "w-full border border-[#DDE3EE] rounded-xl px-4 py-2.5 text-[13px] bg-white focus:outline-none focus:ring-2 focus:ring-blue-500";

export default function ChangePassword() {
  const [form, setForm] = useState({ current: "", next: "", confirm: "" });
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const navigate = useNavigate();
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });

  const submit = async (e) => {
    e.preventDefault();
    if (form.next.length < 8) return setError("The new password must be at least 8 characters.");
    if (form.next !== form.confirm) return setError("The new passwords do not match.");
    try {
      setLoading(true); setError("");
      await api.post("/auth/change-password", { current_password: form.current, new_password: form.next });
      navigate("/dashboard");
    } catch (err) {
      const d = err.response?.data?.detail;
      setError(typeof d === "string" ? d : "Could not change the password. Please try again.");
    } finally { setLoading(false); }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[#F0F4FA] p-6">
      <form onSubmit={submit} className="w-full max-w-[380px] bg-white border border-[#DDE3EE] rounded-2xl p-7 space-y-4">
        <div>
          <h1 className="text-lg font-semibold text-gray-900">Choose your password</h1>
          <p className="text-xs text-gray-500 mt-1">Your administrator gave you a temporary password. Replace it to continue.</p>
        </div>
        {error && <div role="alert" className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</div>}
        {[["current", "Temporary password", "current-password"], ["next", "New password", "new-password"],
          ["confirm", "Confirm new password", "new-password"]].map(([k, label, ac]) => (
          <div key={k}>
            <label htmlFor={`cp-${k}`} className="block text-xs font-medium text-gray-700 mb-1.5">{label}</label>
            <input id={`cp-${k}`} type="password" autoComplete={ac} value={form[k]} onChange={set(k)} className={INPUT} />
          </div>
        ))}
        <button type="submit" disabled={loading || !form.current || !form.next}
          className="w-full bg-blue-600 hover:bg-blue-700 text-white text-sm font-medium rounded-xl py-2.5 transition disabled:opacity-50">
          {loading ? "Saving…" : "Save and continue"}
        </button>
      </form>
    </div>
  );
}
