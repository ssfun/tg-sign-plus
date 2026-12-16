import { useCallback, useSyncExternalStore } from "react";

// The server snapshot keeps the static export and the first hydration render aligned.
export function usePreference<T extends string>(key: string, choices: readonly T[], fallback: T, defaultValue?: () => T) {
    const subscribe = useCallback((notify: () => void) => {
        const onStorage = (event: StorageEvent) => {
            if (event.key === key || event.key === null) notify();
        };
        window.addEventListener("storage", onStorage);
        window.addEventListener(key, notify);
        return () => {
            window.removeEventListener("storage", onStorage);
            window.removeEventListener(key, notify);
        };
    }, [key]);
    const value = useSyncExternalStore(subscribe, () => {
        const saved = localStorage.getItem(key) as T | null;
        return saved && choices.includes(saved) ? saved : defaultValue?.() ?? fallback;
    }, () => fallback);
    const save = useCallback((next: T) => {
        localStorage.setItem(key, next);
        window.dispatchEvent(new Event(key));
    }, [key]);
    return [value, save] as const;
}
