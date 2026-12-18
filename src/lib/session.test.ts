import { describe, expect, it } from "vitest";
import { TOKEN_STORAGE_KEY } from "./api";
import { STORED_USER_KEY } from "./storedUser";
import { clearSession, deleteAccount, displayName, fetchProfile, initials, renewSession, saveSession } from "./session";

function memoryStorage() {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
  };
}

describe("session storage", () => {
  it("saves and clears the same keys the rest of the app reads", () => {
    const storage = memoryStorage();
    saveSession("tok", { email: "a@b.c", name: "Ana" }, storage);
    expect(storage.data.get(TOKEN_STORAGE_KEY)).toBe("tok");
    expect(JSON.parse(storage.data.get(STORED_USER_KEY)!)).toEqual({ email: "a@b.c", name: "Ana" });

    clearSession(storage);
    expect(storage.data.size).toBe(0);
  });

  it("ignores storage that throws", () => {
    const broken = {
      getItem: () => null,
      setItem: () => { throw new Error("blocked"); },
      removeItem: () => { throw new Error("blocked"); },
    };
    expect(() => saveSession("tok", {}, broken)).not.toThrow();
    expect(() => clearSession(broken)).not.toThrow();
  });
});

describe("names", () => {
  it("prefers the saved name and falls back to the email", () => {
    expect(displayName({ name: " Rohit Durbha ", email: "r@x.com" })).toBe("Rohit Durbha");
    expect(displayName({ email: "rohit.d@x.com" })).toBe("rohit.d");
    expect(displayName(null)).toBe("");
  });

  it("makes avatar initials", () => {
    expect(initials({ name: "Rohit Durbha" })).toBe("RD");
    expect(initials({ email: "rohit.durbha@x.com" })).toBe("RD");
    expect(initials({ name: "ana" })).toBe("A");
    expect(initials(null)).toBe("?");
  });
});

describe("fetchProfile", () => {
  it("returns the account with the emergency contact", async () => {
    const fetcher = (async (_url: string, init?: RequestInit) => {
      expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer tok");
      return new Response(JSON.stringify({
        id: "1", email: "a@b.c", name: "Ana", emergency_contact: { name: "Kim", email: "k@b.c" },
      }));
    }) as unknown as typeof fetch;
    expect(await fetchProfile("tok", fetcher)).toEqual({
      email: "a@b.c", name: "Ana", emergency_contact: { name: "Kim", email: "k@b.c" },
    });
  });

  it("returns null for a rejected token", async () => {
    const fetcher = (async () => new Response("{}", { status: 401 })) as unknown as typeof fetch;
    expect(await fetchProfile("bad", fetcher)).toBeNull();
  });
});

describe("renewSession", () => {
  const profile = { id: "1", email: "a@b.c", name: "Ana", emergency_contact: { name: "Kim", email: "k@b.c" } };

  it("saves the fresh token and account the server sends back", async () => {
    const storage = memoryStorage();
    const fetcher = (async () => new Response(JSON.stringify({ ...profile, token: "fresh" }))) as unknown as typeof fetch;
    expect(await renewSession("old", fetcher, storage)).toEqual({
      email: "a@b.c", name: "Ana", emergency_contact: { name: "Kim", email: "k@b.c" },
    });
    expect(storage.data.get(TOKEN_STORAGE_KEY)).toBe("fresh");
    expect(JSON.parse(storage.data.get(STORED_USER_KEY)!).name).toBe("Ana");
  });

  it("keeps the old token when an older backend sends none", async () => {
    const storage = memoryStorage();
    const fetcher = (async () => new Response(JSON.stringify(profile))) as unknown as typeof fetch;
    await renewSession("old", fetcher, storage);
    expect(storage.data.get(TOKEN_STORAGE_KEY)).toBe("old");
  });

  it("signs out only when the server rejects the token", async () => {
    const storage = memoryStorage();
    saveSession("old", { email: "a@b.c" }, storage);
    const rejected = (async () => new Response("{}", { status: 401 })) as unknown as typeof fetch;
    expect(await renewSession("old", rejected, storage)).toBeNull();
    expect(storage.data.size).toBe(0);
  });

  it("keeps the session when the server is down", async () => {
    const storage = memoryStorage();
    saveSession("old", { email: "a@b.c" }, storage);
    const down = (async () => new Response("{}", { status: 503 })) as unknown as typeof fetch;
    await expect(renewSession("old", down, storage)).rejects.toThrow();
    expect(storage.data.get(TOKEN_STORAGE_KEY)).toBe("old");
  });
});

describe("deleteAccount", () => {
  it("sends the password with the token and signs out once the account is gone", async () => {
    const storage = memoryStorage();
    saveSession("tok", { email: "a@b.c" }, storage);
    const calls: [string, RequestInit | undefined][] = [];
    const fetcher = (async (url: string, init?: RequestInit) => {
      calls.push([url, init]);
      return new Response(JSON.stringify({ deleted: true, reports_deleted: 3 }));
    }) as unknown as typeof fetch;

    expect(await deleteAccount("tok", "secret pw", fetcher, storage)).toBe(3);
    const [url, init] = calls[0];
    expect(url).toMatch(/\/delete_account$/);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ password: "secret pw" });
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer tok");
    expect(storage.data.size).toBe(0);
  });

  it("keeps the session and passes on the server's message when it refuses", async () => {
    const storage = memoryStorage();
    saveSession("tok", { email: "a@b.c" }, storage);
    const wrong = (async () => new Response(JSON.stringify({ error: "Wrong password" }), { status: 401 })) as unknown as typeof fetch;
    await expect(deleteAccount("tok", "nope", wrong, storage)).rejects.toMatchObject({ message: "Wrong password", status: 401 });
    expect(storage.data.get(TOKEN_STORAGE_KEY)).toBe("tok");

    const broken = (async () => new Response("<html>", { status: 500 })) as unknown as typeof fetch;
    await expect(deleteAccount("tok", "pw", broken, storage)).rejects.toMatchObject({ status: 500 });
    expect(storage.data.get(TOKEN_STORAGE_KEY)).toBe("tok");
  });
});
