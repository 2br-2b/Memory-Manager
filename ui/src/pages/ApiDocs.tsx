import SwaggerUI from "swagger-ui-react";
import "swagger-ui-react/swagger-ui.css";
import "./ApiDocs.css";
import { useUserIdContext } from "../App";

export default function ApiDocs() {
  const { userId } = useUserIdContext();

  return (
    <div className="h-full flex flex-col overflow-hidden">
      {/* Banner */}
      <div className="flex-shrink-0 flex items-center gap-3 px-6 py-3 border-b border-gray-800 bg-gray-900/80 backdrop-blur text-xs text-gray-400">
        <span className="text-gray-600">Active user ID</span>
        <code className="bg-gray-800 border border-gray-700 px-2 py-0.5 rounded font-mono text-brand-300">
          {userId}
        </code>
        <span className="text-gray-600">— automatically injected as</span>
        <code className="text-gray-400 font-mono">?user_id={userId}</code>
        <span className="text-gray-600">on every request</span>
      </div>

      {/* Swagger UI */}
      <div className="flex-1 overflow-y-auto swagger-wrapper">
        <SwaggerUI
          url="/openapi.json"
          deepLinking
          docExpansion="list"
          requestInterceptor={(req) => {
            // Inject user_id into every request that doesn't already have one
            try {
              const url = new URL(req.url);
              if (!url.searchParams.has("user_id")) {
                url.searchParams.set("user_id", userId);
                req.url = url.toString();
              }
            } catch {
              // non-parseable URL — leave untouched
            }
            return req;
          }}
        />
      </div>
    </div>
  );
}
