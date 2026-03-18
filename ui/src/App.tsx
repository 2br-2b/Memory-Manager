import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import LoginScreen from "./components/LoginScreen";
import { useUserId } from "./hooks/useUserId";
import { useApiKey } from "./hooks/useApiKey";
import { lazy, Suspense, createContext, useContext, useEffect, useState } from "react";
import { getAuthMode, AuthError } from "./api/client";
const ApiDocs = lazy(() => import("./pages/ApiDocs"));
import GraphView from "./pages/GraphView";
import MemoryBrowser from "./pages/MemoryBrowser";
import QuestionsPanel from "./pages/QuestionsPanel";
import TagEditor from "./pages/TagEditor";
import ApiKeys from "./pages/ApiKeys";
import Settings from "./pages/Settings";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      retry: (failureCount, error) => {
        // Never retry auth errors
        if (error instanceof AuthError) return false;
        return failureCount < 1;
      },
    },
  },
});

interface UserIdContextValue {
  userId: string;
  setUserId: (id: string) => void;
}

export const UserIdContext = createContext<UserIdContextValue>({
  userId: "default",
  setUserId: () => undefined,
});

export function useUserIdContext(): UserIdContextValue {
  return useContext(UserIdContext);
}

interface AuthContextValue {
  apiKey: string;
  setApiKey: (key: string) => void;
  clearApiKey: () => void;
}

export const AuthContext = createContext<AuthContextValue>({
  apiKey: "",
  setApiKey: () => undefined,
  clearApiKey: () => undefined,
});

export function useAuthContext(): AuthContextValue {
  return useContext(AuthContext);
}

function AppInner() {
  const [userId, setUserId] = useUserId();
  const [apiKey, setApiKey, clearApiKey] = useApiKey();
  const [authMode, setAuthMode] = useState<"none" | "api_key" | "loading">("loading");
  const [authError, setAuthError] = useState<string | undefined>(undefined);

  // Fetch auth mode once on mount (this endpoint is always public)
  useEffect(() => {
    getAuthMode()
      .then((r) => setAuthMode(r.mode))
      .catch(() => setAuthMode("api_key")); // if server unreachable, require auth
  }, []);

  // Listen for 401 errors bubbled up from react-query and force re-login
  useEffect(() => {
    const unsub = queryClient.getQueryCache().subscribe((event) => {
      if (event.type === "updated" && event.query.state.error instanceof AuthError) {
        setAuthError("Invalid or expired API key. Please sign in again.");
        clearApiKey();
      }
    });
    return unsub;
  }, [clearApiKey]);

  if (authMode === "loading") {
    return (
      <div className="flex h-screen items-center justify-center bg-gray-900">
        <span className="text-sm text-gray-500">Connecting…</span>
      </div>
    );
  }

  if (authMode === "api_key" && !apiKey) {
    return (
      <LoginScreen
        onLogin={(key) => {
          setApiKey(key);
          setAuthError(undefined);
        }}
        error={authError}
      />
    );
  }

  return (
    <AuthContext.Provider value={{ apiKey, setApiKey, clearApiKey }}>
      <UserIdContext.Provider value={{ userId, setUserId }}>
        <BrowserRouter>
          <Routes>
            <Route path="/" element={<Layout />}>
              <Route index element={<Navigate to="/memories" replace />} />
              <Route path="memories" element={<MemoryBrowser />} />
              <Route path="tags" element={<TagEditor />} />
              <Route path="graph" element={<GraphView />} />
              <Route path="questions" element={<QuestionsPanel />} />
              <Route path="api-keys" element={<ApiKeys />} />
              <Route path="settings" element={<Settings />} />
              <Route
                path="docs"
                element={
                  <Suspense fallback={<div className="flex h-full items-center justify-center text-gray-500 text-sm">Loading API docs…</div>}>
                    <ApiDocs />
                  </Suspense>
                }
              />
            </Route>
          </Routes>
        </BrowserRouter>
      </UserIdContext.Provider>
    </AuthContext.Provider>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AppInner />
    </QueryClientProvider>
  );
}
