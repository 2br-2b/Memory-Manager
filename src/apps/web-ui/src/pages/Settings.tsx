import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Trash2, AlertTriangle } from "lucide-react";
import { deleteAllMemories } from "../api/client";
import { useUserIdContext } from "../App";

export default function Settings() {
  const { userId } = useUserIdContext();
  const qc = useQueryClient();
  const [confirmed, setConfirmed] = useState(false);

  const deleteMut = useMutation({
    mutationFn: () => deleteAllMemories(userId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["memories"] });
      void qc.invalidateQueries({ queryKey: ["tags"] });
      setConfirmed(false);
    },
  });

  function handleDelete() {
    if (!confirmed) {
      setConfirmed(true);
      return;
    }
    deleteMut.mutate();
  }

  return (
    <div className="p-8 max-w-2xl mx-auto space-y-8">
      <h1 className="text-xl font-semibold text-gray-100">Settings</h1>

      {/* Danger zone */}
      <section className="border border-red-800/50 rounded-xl overflow-hidden">
        <div className="bg-red-950/30 px-5 py-3 border-b border-red-800/50">
          <h2 className="text-sm font-semibold text-red-400 flex items-center gap-2">
            <AlertTriangle className="w-4 h-4" />
            Danger zone
          </h2>
        </div>

        <div className="px-5 py-5 space-y-4">
          <div className="flex items-start justify-between gap-6">
            <div>
              <p className="text-sm font-medium text-gray-200">Delete all memories</p>
              <p className="text-xs text-gray-500 mt-0.5">
                Permanently removes all stored memories and episode history for{" "}
                <span className="font-mono text-gray-400">{userId}</span>. This cannot be undone.
              </p>
            </div>

            <button
              onClick={handleDelete}
              disabled={deleteMut.isPending}
              className={`flex-shrink-0 flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${
                confirmed
                  ? "bg-red-600 hover:bg-red-500 text-white"
                  : "bg-gray-800 hover:bg-gray-700 text-red-400 border border-red-800/60"
              }`}
            >
              <Trash2 className="w-4 h-4" />
              {deleteMut.isPending
                ? "Deleting…"
                : confirmed
                  ? "Click again to confirm"
                  : "Delete all memories"}
            </button>
          </div>

          {confirmed && !deleteMut.isPending && (
            <p className="text-xs text-red-400 bg-red-950/40 border border-red-800/40 rounded-lg px-3 py-2">
              Are you sure? Click the button again to permanently delete all memories for{" "}
              <span className="font-mono">{userId}</span>.{" "}
              <button
                onClick={() => setConfirmed(false)}
                className="underline hover:no-underline ml-1"
              >
                Cancel
              </button>
            </p>
          )}

          {deleteMut.isSuccess && (
            <p className="text-xs text-green-400 bg-green-950/30 border border-green-800/40 rounded-lg px-3 py-2">
              All memories deleted: {deleteMut.data.memories} memories,{" "}
              {deleteMut.data.episodes} episodes removed.
            </p>
          )}

          {deleteMut.isError && (
            <p className="text-xs text-red-400 bg-red-950/40 border border-red-800/40 rounded-lg px-3 py-2">
              {deleteMut.error instanceof Error ? deleteMut.error.message : "Delete failed"}
            </p>
          )}
        </div>
      </section>
    </div>
  );
}
