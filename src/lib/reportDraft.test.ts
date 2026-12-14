import { describe, expect, it } from "vitest";
import { clearReportDraft, readReportDraft, saveReportDraft } from "./reportDraft";

function memoryStorage() {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
  };
}

describe("report draft", () => {
  it("keeps a report that could not be sent until it is cleared", () => {
    const storage = memoryStorage();
    expect(readReportDraft(storage)).toBe("");
    saveReportDraft("Someone followed me on 14th Street", storage);
    expect(readReportDraft(storage)).toBe("Someone followed me on 14th Street");
    clearReportDraft(storage);
    expect(readReportDraft(storage)).toBe("");
  });

  it("does not save an empty report", () => {
    const storage = memoryStorage();
    saveReportDraft("   ", storage);
    expect(storage.data.size).toBe(0);
  });

  it("works when storage is blocked", () => {
    const broken = {
      getItem: () => { throw new Error("blocked"); },
      setItem: () => { throw new Error("blocked"); },
      removeItem: () => { throw new Error("blocked"); },
    };
    expect(() => saveReportDraft("text", broken)).not.toThrow();
    expect(readReportDraft(broken)).toBe("");
    expect(() => clearReportDraft(broken)).not.toThrow();
    expect(readReportDraft(undefined)).toBe("");
  });
});
