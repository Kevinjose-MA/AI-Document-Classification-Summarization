// context/AuthContext.jsx
import { createContext, useContext, useState } from "react";
import { resetDepartments } from "../utils/departments";

const Ctx = createContext(null);

const decode = (token) => {
  try { return JSON.parse(atob(token.split(".")[1])); }
  catch { return null; }
};

export function AuthProvider({ children }) {
  const [user, setUser] = useState(() => {
    const t = localStorage.getItem("token");
    return t ? decode(t) : null;
  });

  // A new login may be a different organization: drop the cached department list.
  const login  = (token) => { localStorage.setItem("token", token); resetDepartments(); const p = decode(token); if (p) setUser(p); };
  const logout = () => { localStorage.removeItem("token"); setUser(null); };

  return <Ctx.Provider value={{ user, login, logout }}>{children}</Ctx.Provider>;
}

export const useAuth = () => useContext(Ctx);
