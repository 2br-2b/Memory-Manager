import { useState, useCallback } from "react";

const STORAGE_KEY = "memoryweave_api_key";

export function useApiKey(): [string, (key: string) => void, () => void] {
  const [apiKey, setApiKeyState] = useState<string>(
    () => sessionStorage.getItem(STORAGE_KEY) ?? ""
  );

  const setApiKey = useCallback((key: string) => {
    const trimmed = key.trim();
    sessionStorage.setItem(STORAGE_KEY, trimmed);
    setApiKeyState(trimmed);
  }, []);

  const clearApiKey = useCallback(() => {
    sessionStorage.removeItem(STORAGE_KEY);
    setApiKeyState("");
  }, []);

  return [apiKey, setApiKey, clearApiKey];
}

export function getStoredApiKey(): string {
  return sessionStorage.getItem(STORAGE_KEY) ?? "";
}
