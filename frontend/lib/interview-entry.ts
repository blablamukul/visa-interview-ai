type SessionStorage = Pick<Storage, "getItem" | "removeItem" | "setItem">;

const INTERVIEW_ENTRY_KEY_PREFIX = "visavoice:interview-entry:";

function entryKey(sessionId: string): string {
  return `${INTERVIEW_ENTRY_KEY_PREFIX}${encodeURIComponent(sessionId)}`;
}

export function markInterviewEntry(
  storage: SessionStorage,
  sessionId: string,
): boolean {
  try {
    storage.setItem(entryKey(sessionId), "1");
    return true;
  } catch {
    return false;
  }
}

export function consumeInterviewEntry(
  storage: SessionStorage,
  sessionId: string,
): boolean {
  const key = entryKey(sessionId);
  try {
    const marked = storage.getItem(key) === "1";
    storage.removeItem(key);
    return marked;
  } catch {
    return false;
  }
}
