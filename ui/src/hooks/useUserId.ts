import { useState, useCallback } from "react";

const STORAGE_KEY = "memoryweave_user_id";
const DEFAULT_USER_ID = "default";

export function useUserId(): [string, (id: string) => void] {
  const [userId, setUserIdState] = useState<string>(() => {
    return localStorage.getItem(STORAGE_KEY) ?? DEFAULT_USER_ID;
  });

  const setUserId = useCallback((id: string) => {
    const trimmed = id.trim() || DEFAULT_USER_ID;
    localStorage.setItem(STORAGE_KEY, trimmed);
    setUserIdState(trimmed);
  }, []);

  return [userId, setUserId];
}
