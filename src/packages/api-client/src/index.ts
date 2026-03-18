import type { ApiContractSource } from "@persistag/api-types";

export interface ApiClientOptions {
  baseUrl: string;
  apiKey?: string;
}

export function createApiClient(options: ApiClientOptions): {
  contractSource: ApiContractSource;
  buildUrl(path: string): string;
  headers(): HeadersInit;
} {
  return {
    contractSource: "fastapi-openapi",
    buildUrl(path: string) {
      return new URL(path, options.baseUrl).toString();
    },
    headers() {
      return options.apiKey ? { "X-API-Key": options.apiKey } : {};
    },
  };
}
