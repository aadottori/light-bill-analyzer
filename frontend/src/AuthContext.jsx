import { createContext, useState, useEffect, useContext } from 'react';
import { useNavigate } from 'react-router-dom';
import API_URL from './config';
import { useToast } from './components';

const AuthContext = createContext();

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  const navigate = useNavigate();
  const notify = useToast();

  useEffect(() => {
    const token = localStorage.getItem("token");
    const role = localStorage.getItem("role");
    const username = localStorage.getItem("username");
    
    if (token && role && username) {
      setUser({ token, role, username });
    }
    setLoading(false);
  }, []);

  // Sessão expirada ou token inválido (ex.: troca da JWT_SECRET_KEY no servidor):
  // qualquer 401 numa chamada autenticada encerra a sessão e volta ao login.
  useEffect(() => {
    const originalFetch = window.fetch;
    window.fetch = async (input, init) => {
      const res = await originalFetch(input, init);
      const sentToken = init?.headers && (init.headers.Authorization || init.headers.authorization);
      if (res.status === 401 && sentToken && localStorage.getItem("token")) {
        localStorage.removeItem("token");
        localStorage.removeItem("role");
        localStorage.removeItem("username");
        setUser(null);
        notify("Sua sessão expirou. Entre novamente.", "error");
        navigate("/login");
      }
      return res;
    };
    return () => { window.fetch = originalFetch; };
  }, [navigate, notify]);

  const login = async (username, password) => {
    try {
      const response = await fetch(`${API_URL}/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password })
      });
      const data = await response.json();
      
      if (response.ok && data.success) {
        localStorage.setItem("token", data.access_token);
        localStorage.setItem("role", data.role);
        localStorage.setItem("username", data.username);
        setUser({ token: data.access_token, role: data.role, username: data.username });
        navigate("/");
        return { success: true };
      }
      return { success: false, error: data.detail || "Não foi possível entrar." };
    } catch (err) {
      return { success: false, error: "Servidor indisponível. Tente novamente em alguns instantes." };
    }
  };

  const logout = () => {
    localStorage.removeItem("token");
    localStorage.removeItem("role");
    localStorage.removeItem("username");
    setUser(null);
    navigate("/login");
  };

  return (
    <AuthContext.Provider value={{ user, login, logout, loading }}>
      {!loading && children}
    </AuthContext.Provider>
  );
}

export const useAuth = () => useContext(AuthContext);
