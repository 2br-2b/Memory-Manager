import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Key, PlusCircle, Trash2, Check } from "lucide-react";
import {
  createApiKey,
  listApiKeys,
  revokeApiKey,
  CreateApiKeyRequest,
} from "../api/client";
import type { ApiKeyRecord } from "../api/client";

function formatDate(iso: string | null): string {
  if (!iso) return "never";
  return new Date(iso).toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);

  function handleCopy() {
    void navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }

  return (
    <button
      onClick={handleCopy}
      title="Copy to clipboard"
      className="p-1 rounded text-gray-400 hover:text-gray-100 transition-colors"
    >
      {copied ? <Check className="w-4 h-4 text-green-400" /> : <Copy className="w-4 h-4" />}
    </button>
  );
}

function NewKeyBanner({ plaintext, onDismiss }: { plaintext: string; onDismiss: () => void }) {
  return (
    <div className="bg-green-950 border border-green-700 rounded-lg p-4 space-y-2">
      <p className="text-sm font-medium text-green-300">
        API key created — copy it now. It will not be shown again.
      </p>
      <div className="flex items-center gap-2 bg-gray-900 rounded px-3 py-2">
        <code className="flex-1 text-xs text-green-200 break-all">{plaintext}</code>
        <CopyButton text={plaintext} />
      </div>
      <button
        onClick={onDismiss}
        className="text-xs text-green-500 hover:text-green-300 transition-colors"
      >
        I've saved it — dismiss
      </button>
    </div>
  );
}

function KeyRow({ record, onRevoke }: { record: ApiKeyRecord; onRevoke: (id: string) => void }) {
  const isRevoked = record.revoked_at !== null;
  return (
    <div className={`flex items-center gap-4 px-4 py-3 rounded-lg border ${isRevoked ? "border-gray-800 opacity-50" : "border-gray-700 bg-gray-800/40"}`}>
      <Key className={`w-4 h-4 flex-shrink-0 ${isRevoked ? "text-gray-600" : "text-brand-400"}`} />
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium text-gray-200 truncate">{record.name}</p>
        <p className="text-xs text-gray-500">
          {record.key_prefix}… · user: <span className="text-gray-400">{record.user_id}</span>
          {" · "}created {formatDate(record.created_at)}
          {record.last_used_at && ` · last used ${formatDate(record.last_used_at)}`}
          {isRevoked && ` · revoked ${formatDate(record.revoked_at)}`}
        </p>
      </div>
      {!isRevoked && (
        <button
          onClick={() => onRevoke(record.id)}
          title="Revoke key"
          className="p-1.5 rounded-lg text-gray-500 hover:text-red-400 hover:bg-red-400/10 transition-colors flex-shrink-0"
        >
          <Trash2 className="w-4 h-4" />
        </button>
      )}
    </div>
  );
}

export default function ApiKeys() {
  const qc = useQueryClient();
  const [newPlaintext, setNewPlaintext] = useState<string | null>(null);
  const [formName, setFormName] = useState("");
  const [formUserId, setFormUserId] = useState("default");
  const [showForm, setShowForm] = useState(false);

  const keysQuery = useQuery({
    queryKey: ["api-keys"],
    queryFn: () => listApiKeys(),
  });

  const createMut = useMutation({
    mutationFn: (body: CreateApiKeyRequest) => createApiKey(body),
    onSuccess: (data) => {
      setNewPlaintext(data.key);
      setFormName("");
      setShowForm(false);
      void qc.invalidateQueries({ queryKey: ["api-keys"] });
    },
  });

  const revokeMut = useMutation({
    mutationFn: (id: string) => revokeApiKey(id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["api-keys"] }),
  });

  const keys = keysQuery.data ?? [];
  const active = keys.filter((k) => k.revoked_at === null);
  const revoked = keys.filter((k) => k.revoked_at !== null);

  return (
    <div className="p-6 max-w-2xl mx-auto space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-gray-100">API Keys</h1>
          <p className="text-sm text-gray-500 mt-0.5">
            Keys authenticate MCP clients and API access. Each key is bound to a user ID.
          </p>
        </div>
        {!showForm && (
          <button
            onClick={() => setShowForm(true)}
            className="flex items-center gap-2 bg-brand-600 hover:bg-brand-500 text-white text-sm font-medium px-3 py-2 rounded-lg transition-colors"
          >
            <PlusCircle className="w-4 h-4" />
            New key
          </button>
        )}
      </div>

      {/* New key banner */}
      {newPlaintext && (
        <NewKeyBanner plaintext={newPlaintext} onDismiss={() => setNewPlaintext(null)} />
      )}

      {/* Create form */}
      {showForm && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (formName.trim() && formUserId.trim()) {
              createMut.mutate({ name: formName.trim(), user_id: formUserId.trim() });
            }
          }}
          className="bg-gray-800 border border-gray-700 rounded-lg p-4 space-y-3"
        >
          <p className="text-sm font-medium text-gray-200">New API key</p>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-gray-500 mb-1">Name</label>
              <input
                type="text"
                value={formName}
                onChange={(e) => setFormName(e.target.value)}
                placeholder="e.g. Claude Desktop"
                autoFocus
                className="w-full bg-gray-900 border border-gray-700 rounded px-2.5 py-1.5 text-xs text-gray-200 placeholder-gray-600 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
              />
            </div>
            <div>
              <label className="block text-xs text-gray-500 mb-1">User ID</label>
              <input
                type="text"
                value={formUserId}
                onChange={(e) => setFormUserId(e.target.value)}
                placeholder="default"
                className="w-full bg-gray-900 border border-gray-700 rounded px-2.5 py-1.5 text-xs text-gray-200 placeholder-gray-600 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
              />
            </div>
          </div>
          {createMut.error && (
            <p className="text-xs text-red-400">
              {createMut.error instanceof Error ? createMut.error.message : "Failed"}
            </p>
          )}
          <div className="flex gap-2 justify-end">
            <button
              type="button"
              onClick={() => setShowForm(false)}
              className="text-xs text-gray-500 hover:text-gray-300 px-3 py-1.5 rounded transition-colors"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={!formName.trim() || !formUserId.trim() || createMut.isPending}
              className="bg-brand-600 hover:bg-brand-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-xs font-medium px-3 py-1.5 rounded transition-colors"
            >
              {createMut.isPending ? "Creating…" : "Create"}
            </button>
          </div>
        </form>
      )}

      {/* Active keys */}
      {keysQuery.isLoading ? (
        <p className="text-sm text-gray-500">Loading…</p>
      ) : active.length === 0 ? (
        <div className="text-center py-10 text-gray-600 text-sm">
          No active keys. Create one to authenticate MCP clients.
        </div>
      ) : (
        <div className="space-y-2">
          {active.map((k) => (
            <KeyRow key={k.id} record={k} onRevoke={(id) => revokeMut.mutate(id)} />
          ))}
        </div>
      )}

      {/* Revoked keys (collapsed) */}
      {revoked.length > 0 && (
        <details className="group">
          <summary className="text-xs text-gray-600 cursor-pointer hover:text-gray-400 transition-colors select-none">
            {revoked.length} revoked key{revoked.length !== 1 ? "s" : ""}
          </summary>
          <div className="mt-2 space-y-2">
            {revoked.map((k) => (
              <KeyRow key={k.id} record={k} onRevoke={(id) => revokeMut.mutate(id)} />
            ))}
          </div>
        </details>
      )}
    </div>
  );
}
