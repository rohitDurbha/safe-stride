// A report that could not be sent because the sign in ran out is kept here,
// so it is still in the box after the person signs in again. Session storage
// keeps it for this tab only and drops it when the tab closes.
const DRAFT_KEY = "safeStrideReportDraft";

type DraftStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;

function defaultStorage(): DraftStorage | undefined {
  try {
    return typeof sessionStorage === "undefined" ? undefined : sessionStorage;
  } catch {
    return undefined;
  }
}

export function saveReportDraft(text: string, storage: DraftStorage | undefined = defaultStorage()): void {
  if (!text.trim()) return;
  try {
    storage?.setItem(DRAFT_KEY, text);
  } catch {
    // Blocked storage. The text stays in the box for this visit.
  }
}

export function readReportDraft(storage: DraftStorage | undefined = defaultStorage()): string {
  try {
    return storage?.getItem(DRAFT_KEY) ?? "";
  } catch {
    return "";
  }
}

export function clearReportDraft(storage: DraftStorage | undefined = defaultStorage()): void {
  try {
    storage?.removeItem(DRAFT_KEY);
  } catch {
    // Nothing to clear.
  }
}
