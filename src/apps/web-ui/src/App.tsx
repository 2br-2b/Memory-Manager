import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import { useUserId } from "./hooks/useUserId";
import { lazy, Suspense, createContext, useContext } from "react";
const ApiDocs = lazy(() => import("./pages/ApiDocs"));
import GraphView from "./pages/GraphView";
import MemoryBrowser from "./pages/MemoryBrowser";
import QuestionsPanel from "./pages/QuestionsPanel";
import TagEditor from "./pages/TagEditor";
import Settings from "./pages/Settings";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      retry: 1,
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

function AppInner() {
  const [userId, setUserId] = useUserId();

  return (
    <UserIdContext.Provider value={{ userId, setUserId }}>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<Layout />}>
            <Route index element={<Navigate to="/memories" replace />} />
            <Route path="memories" element={<MemoryBrowser />} />
            <Route path="tags" element={<TagEditor />} />
            <Route path="graph" element={<GraphView />} />
            <Route path="questions" element={<QuestionsPanel />} />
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
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AppInner />
    </QueryClientProvider>
  );
}
