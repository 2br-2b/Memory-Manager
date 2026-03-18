import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, X } from "lucide-react";
import { useState } from "react";
import { createTag, mergeTag, renameTag } from "../api/client";
import type { TagNode as TagNodeType } from "../types/api";
import TagNodeComponent from "./TagNode";

interface Props {
  tags: TagNodeType[];
}

type ModalState =
  | { type: "create"; parentPath: string }
  | { type: "merge"; path: string }
  | { type: "rename"; path: string; currentDescription: string }
  | null;

export default function TagTree({ tags }: Props) {
  const qc = useQueryClient();
  const [modal, setModal] = useState<ModalState>(null);
  const [inputValue, setInputValue] = useState("");
  const [extraInput, setExtraInput] = useState("");

  const createMut = useMutation({
    mutationFn: () =>
      createTag({
        path: inputValue.trim(),
        description: extraInput.trim() || undefined,
        parent_path:
          modal?.type === "create" ? modal.parentPath : undefined,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["tags"] });
      setModal(null);
      setInputValue("");
      setExtraInput("");
    },
  });

  const mergeMut = useMutation({
    mutationFn: () => {
      if (modal?.type !== "merge") throw new Error("not merge");
      return mergeTag(modal.path, { into_path: inputValue.trim() });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["tags"] });
      setModal(null);
      setInputValue("");
    },
  });

  const renameMut = useMutation({
    mutationFn: () => {
      if (modal?.type !== "rename") throw new Error("not rename");
      return renameTag(modal.path, inputValue.trim());
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["tags"] });
      setModal(null);
      setInputValue("");
    },
  });

  function openModal(state: ModalState) {
    setModal(state);
    if (state?.type === "rename") {
      setInputValue(state.currentDescription);
    } else {
      setInputValue("");
    }
    setExtraInput("");
  }

  const activeMut =
    modal?.type === "create"
      ? createMut
      : modal?.type === "merge"
        ? mergeMut
        : renameMut;

  return (
    <>
      <div className="space-y-0.5">
        {tags.map((tag) => (
          <TagNodeComponent
            key={tag.path}
            node={tag}
            onCreateChild={(p) => openModal({ type: "create", parentPath: p })}
            onMerge={(p) => openModal({ type: "merge", path: p })}
            onRename={(p, desc) =>
              openModal({ type: "rename", path: p, currentDescription: desc })
            }
          />
        ))}
      </div>

      {/* Modal */}
      {modal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
          onClick={(e) => {
            if (e.target === e.currentTarget) setModal(null);
          }}
        >
          <div className="bg-gray-900 border border-gray-700 rounded-2xl w-full max-w-md shadow-2xl p-6">
            <div className="flex items-center justify-between mb-4">
              <h3 className="font-semibold text-gray-100">
                {modal.type === "create" && `Create child of "${modal.parentPath}"`}
                {modal.type === "merge" && `Merge "${modal.path}" into…`}
                {modal.type === "rename" && `Edit description for "${modal.path}"`}
              </h3>
              <button
                onClick={() => setModal(null)}
                className="p-1.5 rounded-lg text-gray-500 hover:text-gray-200 hover:bg-gray-800"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="space-y-3">
              {modal.type === "create" && (
                <>
                  <div>
                    <label className="text-xs text-gray-500 mb-1 block">
                      Full tag path (e.g. person.hobbies.gaming)
                    </label>
                    <input
                      autoFocus
                      type="text"
                      value={inputValue}
                      onChange={(e) => setInputValue(e.target.value)}
                      className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
                      placeholder="tag.path"
                    />
                  </div>
                  <div>
                    <label className="text-xs text-gray-500 mb-1 block">
                      Description (optional)
                    </label>
                    <input
                      type="text"
                      value={extraInput}
                      onChange={(e) => setExtraInput(e.target.value)}
                      className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
                      placeholder="Description"
                    />
                  </div>
                </>
              )}

              {modal.type === "merge" && (
                <div>
                  <label className="text-xs text-gray-500 mb-1 block">
                    Target tag path to merge into
                  </label>
                  <input
                    autoFocus
                    type="text"
                    value={inputValue}
                    onChange={(e) => setInputValue(e.target.value)}
                    className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
                    placeholder="target.tag.path"
                  />
                </div>
              )}

              {modal.type === "rename" && (
                <div>
                  <label className="text-xs text-gray-500 mb-1 block">
                    New description
                  </label>
                  <input
                    autoFocus
                    type="text"
                    value={inputValue}
                    onChange={(e) => setInputValue(e.target.value)}
                    className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
                    placeholder="Description"
                  />
                </div>
              )}

              {activeMut.error && (
                <p className="text-sm text-red-400">
                  {activeMut.error instanceof Error
                    ? activeMut.error.message
                    : "An error occurred"}
                </p>
              )}

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  onClick={() => setModal(null)}
                  className="px-3 py-1.5 bg-gray-700 hover:bg-gray-600 text-sm rounded-lg transition-colors"
                >
                  Cancel
                </button>
                <button
                  onClick={() => activeMut.mutate()}
                  disabled={!inputValue.trim() || activeMut.isPending}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-brand-600 hover:bg-brand-700 text-white text-sm rounded-lg transition-colors disabled:opacity-50"
                >
                  {activeMut.isPending && (
                    <Loader2 className="w-4 h-4 animate-spin" />
                  )}
                  {modal.type === "create"
                    ? "Create"
                    : modal.type === "merge"
                      ? "Merge"
                      : "Save"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
