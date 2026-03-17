import { useState, FormEvent } from "react";
import { KeyRound, LogIn } from "lucide-react";

interface LoginScreenProps {
  onLogin: (key: string) => void;
  error?: string;
}

export default function LoginScreen({ onLogin, error }: LoginScreenProps) {
  const [value, setValue] = useState("");

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const trimmed = value.trim();
    if (trimmed) onLogin(trimmed);
  }

  return (
    <div className="flex h-screen items-center justify-center bg-gray-900">
      <div className="w-full max-w-sm space-y-6 px-8">
        {/* Logo */}
        <div className="text-center space-y-2">
          <div className="flex justify-center">
            <KeyRound className="w-10 h-10 text-brand-400" />
          </div>
          <h1 className="text-xl font-semibold text-gray-100">MemoryWeave</h1>
          <p className="text-sm text-gray-500">Enter your API key to continue</p>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="block text-xs font-medium text-gray-400 mb-1">
              API Key
            </label>
            <input
              type="password"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder="mw-..."
              autoFocus
              className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2.5 text-sm text-gray-100 placeholder-gray-600 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
            />
          </div>

          {error && (
            <p className="text-xs text-red-400">{error}</p>
          )}

          <button
            type="submit"
            disabled={!value.trim()}
            className="w-full flex items-center justify-center gap-2 bg-brand-600 hover:bg-brand-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium py-2.5 rounded-lg transition-colors"
          >
            <LogIn className="w-4 h-4" />
            Sign in
          </button>
        </form>

        <p className="text-center text-xs text-gray-600">
          Use the master key from <code className="text-gray-500">MEMORYWEAVE_AUTH__API_KEYS</code> in your{" "}
          <code className="text-gray-500">.env</code> to sign in.
          Generate per-user keys from the dashboard afterwards.
        </p>
      </div>
    </div>
  );
}
