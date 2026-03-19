import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle, Loader2, XCircle } from "lucide-react";
import { useState } from "react";
import { patchQuestion } from "../api/client";
import type { ClarificationQuestion } from "../api/client";

interface Props {
  question: ClarificationQuestion;
}

const priorityColors: Record<string, string> = {
  critical: "bg-red-900/50 text-red-300 border-red-700/50",
  normal: "bg-blue-900/50 text-blue-300 border-blue-700/50",
  low: "bg-gray-700/50 text-gray-400 border-gray-600/50",
};

export default function QuestionCard({ question }: Props) {
  const qc = useQueryClient();
  const [answerText, setAnswerText] = useState("");
  const [showAnswerInput, setShowAnswerInput] = useState(false);

  const answerMut = useMutation({
    mutationFn: () =>
      patchQuestion(question.id, {
        status: "answered",
        answer: answerText.trim(),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["questions"] });
    },
  });

  const dismissMut = useMutation({
    mutationFn: () =>
      patchQuestion(question.id, { status: "dismissed" }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["questions"] });
    },
  });

  const isAnswered = question.status === "answered";
  const isDismissed = question.status === "dismissed";
  const isAutoAnswered = question.status === "auto_answered";
  const isDone = isAnswered || isDismissed || isAutoAnswered;

  return (
    <div
      className={`bg-gray-800 border rounded-xl p-4 transition-opacity ${
        isDone ? "opacity-50 border-gray-700/50" : "border-gray-700"
      }`}
    >
      <div className="flex items-start gap-3">
        <div className="flex-1 min-w-0">
          {/* Priority badge */}
          <div className="flex items-center gap-2 mb-2 flex-wrap">
            <span
              className={`text-xs px-2 py-0.5 rounded-full border font-medium ${priorityColors[question.priority] ?? "bg-gray-700 text-gray-400 border-gray-600"}`}
            >
              {question.priority}
            </span>
            {question.auto_answerable && (
              <span className="text-xs bg-cyan-900/40 text-cyan-400 border border-cyan-700/40 px-2 py-0.5 rounded-full">
                auto-answerable
              </span>
            )}
            {isAnswered && (
              <span className="text-xs text-green-400 flex items-center gap-1">
                <CheckCircle className="w-3 h-3" />
                Answered
              </span>
            )}
            {isDismissed && (
              <span className="text-xs text-gray-500 flex items-center gap-1">
                <XCircle className="w-3 h-3" />
                Dismissed
              </span>
            )}
            {isAutoAnswered && (
              <span className="text-xs text-cyan-400">Auto-answered</span>
            )}
          </div>

          {/* Question text */}
          <p className="text-sm text-gray-200 leading-relaxed mb-2">
            {question.question}
          </p>

          {/* Answer (if answered) */}
          {(isAnswered || isAutoAnswered) && question.answer && (
            <div className="mt-2 bg-gray-700/50 rounded-lg px-3 py-2">
              <p className="text-xs text-gray-400 mb-0.5">Answer</p>
              <p className="text-sm text-gray-300">{question.answer}</p>
            </div>
          )}

          {/* Timestamps */}
          <div className="flex flex-wrap gap-3 mt-2 text-xs text-gray-600">
            <span>Created {new Date(question.created_at).toLocaleString()}</span>
            {question.presented_at && (
              <span>
                Presented {new Date(question.presented_at).toLocaleString()}
              </span>
            )}
            {question.mcp_tool_hint && (
              <span>MCP: {question.mcp_tool_hint}</span>
            )}
          </div>

          {/* Answer input */}
          {showAnswerInput && !isDone && (
            <div className="mt-3 space-y-2">
              <textarea
                value={answerText}
                onChange={(e) => setAnswerText(e.target.value)}
                rows={3}
                className="w-full bg-gray-700 border border-gray-600 rounded-lg px-3 py-2 text-sm text-gray-200 focus:outline-none focus:border-brand-500 focus:ring-1 focus:ring-brand-500 resize-none"
                placeholder="Type your answer…"
                autoFocus
              />
              <div className="flex items-center gap-2">
                <button
                  onClick={() => answerMut.mutate()}
                  disabled={!answerText.trim() || answerMut.isPending}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-brand-600 hover:bg-brand-700 text-white text-sm rounded-lg transition-colors disabled:opacity-50"
                >
                  {answerMut.isPending && (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  )}
                  Submit answer
                </button>
                <button
                  onClick={() => {
                    setShowAnswerInput(false);
                    setAnswerText("");
                  }}
                  className="px-3 py-1.5 bg-gray-700 hover:bg-gray-600 text-sm rounded-lg transition-colors"
                >
                  Cancel
                </button>
              </div>
              {answerMut.error && (
                <p className="text-xs text-red-400">
                  {answerMut.error instanceof Error
                    ? answerMut.error.message
                    : "Failed to submit answer"}
                </p>
              )}
            </div>
          )}
        </div>

        {/* Action buttons */}
        {!isDone && !showAnswerInput && (
          <div className="flex flex-col gap-1.5 flex-shrink-0">
            <button
              onClick={() => setShowAnswerInput(true)}
              className="flex items-center gap-1.5 px-2.5 py-1.5 bg-green-900/50 hover:bg-green-800/60 text-green-300 text-xs rounded-lg transition-colors"
            >
              <CheckCircle className="w-3.5 h-3.5" />
              Answer
            </button>
            <button
              onClick={() => dismissMut.mutate()}
              disabled={dismissMut.isPending}
              className="flex items-center gap-1.5 px-2.5 py-1.5 bg-gray-700 hover:bg-gray-600 text-gray-400 text-xs rounded-lg transition-colors disabled:opacity-50"
            >
              {dismissMut.isPending ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <XCircle className="w-3.5 h-3.5" />
              )}
              Dismiss
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
