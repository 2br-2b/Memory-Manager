import { useMutation, useQuery } from "@tanstack/react-query";
import {
  BookOpen,
  Brain,
  GitMerge,
  HelpCircle,
  Key,
  LayoutDashboard,
  Loader2,
  LogOut,
  Network,
  Play,
  Settings,
} from "lucide-react";
import { NavLink, Outlet } from "react-router-dom";
import { getConsolidationStatus, triggerConsolidation } from "../api/client";
import { useUserIdContext, useAuthContext } from "../App";

const navItems = [
  { to: "/memories", label: "Memories", icon: Brain },
  { to: "/tags", label: "Tags", icon: GitMerge },
  { to: "/graph", label: "Graph", icon: Network },
  { to: "/questions", label: "Questions", icon: HelpCircle },
  { to: "/api-keys", label: "API Keys", icon: Key },
  { to: "/docs", label: "API Docs", icon: BookOpen },
  { to: "/settings", label: "Settings", icon: Settings },
];

function formatRelative(iso: string | null): string {
  if (!iso) return "never";
  const diff = Date.now() - new Date(iso).getTime();
  const mins = Math.floor(diff / 60_000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

export default function Layout() {
  const { userId, setUserId } = useUserIdContext();
  const { apiKey, clearApiKey } = useAuthContext();

  const statusQuery = useQuery({
    queryKey: ["consolidation-status"],
    queryFn: getConsolidationStatus,
    refetchInterval: 5_000,
  });

  const consolidateMut = useMutation({
    mutationFn: triggerConsolidation,
    onSuccess: () => statusQuery.refetch(),
  });

  const isRunning =
    consolidateMut.isPending || !!statusQuery.data?.current_run;

  const statusText = consolidateMut.isPending
    ? "Running…"
    : statusQuery.data?.current_run
      ? "In progress…"
      : statusQuery.data
        ? `Last run: ${formatRelative(statusQuery.data.last_run)}`
        : "—";

  return (
    <div className="flex h-screen bg-gray-900 text-gray-100 overflow-hidden">
      {/* Sidebar */}
      <aside className="w-56 flex-shrink-0 bg-gray-950 border-r border-gray-800 flex flex-col">
        {/* Logo */}
        <div className="flex items-center gap-2 px-4 py-5 border-b border-gray-800">
          <LayoutDashboard className="w-5 h-5 text-brand-400" />
          <span className="font-semibold text-gray-100 tracking-tight">
            PersisTag
          </span>
        </div>

        {/* Nav */}
        <nav className="flex-1 py-4 px-2 space-y-0.5">
          {navItems.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              className={({ isActive }) =>
                `flex items-center gap-3 px-3 py-2 rounded-lg text-sm font-medium transition-colors ${
                  isActive
                    ? "bg-brand-700/40 text-brand-300"
                    : "text-gray-400 hover:bg-gray-800 hover:text-gray-100"
                }`
              }
            >
              <Icon className="w-4 h-4 flex-shrink-0" />
              {label}
            </NavLink>
          ))}
        </nav>

        {/* Consolidation */}
        <div className="px-3 py-3 border-t border-gray-800 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-gray-500">
              Consolidation
            </span>
            <button
              onClick={() => consolidateMut.mutate()}
              disabled={isRunning}
              title="Run consolidation now"
              className="p-1.5 rounded-lg text-gray-400 hover:text-gray-100 hover:bg-gray-800 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {isRunning ? (
                <Loader2 className="w-4 h-4 animate-spin text-brand-400" />
              ) : (
                <Play className="w-4 h-4" />
              )}
            </button>
          </div>
          <p className="text-xs text-gray-600 leading-tight">{statusText}</p>
          {consolidateMut.error && (
            <p className="text-xs text-red-400 leading-tight truncate">
              {consolidateMut.error instanceof Error
                ? consolidateMut.error.message
                : "Failed"}
            </p>
          )}
        </div>

        {/* User ID input */}
        <div className="px-3 py-4 border-t border-gray-800">
          <label className="block text-xs text-gray-500 mb-1 font-medium">
            User ID
          </label>
          <input
            type="text"
            value={userId}
            onChange={(e) => setUserId(e.target.value)}
            className="w-full bg-gray-800 border border-gray-700 rounded-md px-2.5 py-1.5 text-xs text-gray-200 placeholder-gray-600 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
            placeholder="user id"
          />
        </div>

        {/* Sign out (only shown when authenticated with a key) */}
        {apiKey && (
          <div className="px-3 pb-4">
            <button
              onClick={clearApiKey}
              className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-xs text-gray-500 hover:text-gray-200 hover:bg-gray-800 transition-colors"
            >
              <LogOut className="w-3.5 h-3.5" />
              Sign out
            </button>
          </div>
        )}
      </aside>

      {/* Main content */}
      <main className="flex-1 overflow-auto">
        <Outlet />
      </main>
    </div>
  );
}
