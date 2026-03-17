import { useState, useCallback } from "react";

const STORAGE_KEY = "memoryweave_api_key";

export function useApiKey(): [string, (key: string) => void, () => void] {
  const [apiKey, setApiKeyState] = useState<string>(
    () => localStorage.getItem(STORAGE_KEY) ?? ""
  );

  const setApiKey = useCallback((key: string) => {
    const trimmed = key.trim();
    localStorage.setItem(STORAGE_KEY, trimmed);
    setApiKeyState(trimmed);
  }, []);

  const clearApiKey = useCallback(() => {
    localStorage.removeItem(STORAGE_KEY);
    setApiKeyState("");
  }, []);

  return [apiKey, setApiKey, clearApiKey];
}

export function getStoredApiKey(): string {
  return localStorage.getItem(STORAGE_KEY) ?? "";
}
