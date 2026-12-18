import { TOKEN_STORAGE_KEY, apiUrl, jsonHeaders } from "@/lib/api";
import { ApiError } from "@/lib/authErrors";
import { STORED_USER_KEY, StoredUser } from "@/lib/storedUser";

type SessionStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;

function defaultStorage(): SessionStorage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

/** Save the login token and the account details shown around the app. */
export function saveSession(token: string, user: StoredUser, storage = defaultStorage()): void {
  try {
    storage?.setItem(TOKEN_STORAGE_KEY, token);
    storage?.setItem(STORED_USER_KEY, JSON.stringify(user));
  } catch {
    // Storage can be blocked. The app still works for this visit.
  }
}

/** Sign out on this device by forgetting the token and the cached account. */
export function clearSession(storage = defaultStorage()): void {
  try {
    storage?.removeItem(TOKEN_STORAGE_KEY);
    storage?.removeItem(STORED_USER_KEY);
  } catch {
    // Nothing to clear when storage is blocked.
  }
}

/** A display name for the account, falling back to the part of the email before @. */
export function displayName(user: StoredUser | null): string {
  const name = user?.name?.trim();
  if (name) return name;
  const email = user?.email?.trim();
  return email ? email.split("@")[0] : "";
}

/** One or two capital letters for the avatar. */
export function initials(user: StoredUser | null): string {
  const name = displayName(user);
  const parts = name.split(/[\s._-]+/).filter(Boolean);
  return (parts.length > 1 ? parts[0][0] + parts[1][0] : name.slice(0, 1)).toUpperCase() || "?";
}

type ProfileReply = Record<string, unknown> & {
  email?: string;
  name?: string;
  emergency_contact?: { name?: string; email?: string };
};

function toStoredUser(data: ProfileReply): StoredUser {
  return {
    email: data.email ?? "",
    name: data.name ?? "",
    emergency_contact: {
      name: data.emergency_contact?.name ?? "",
      email: data.emergency_contact?.email ?? "",
    },
  };
}

/** Read the signed in account from the backend. Returns null for a bad token. */
export async function fetchProfile(token: string, fetcher: typeof fetch = (i, o) => fetch(i, o)): Promise<StoredUser | null> {
  const res = await fetcher(apiUrl("/me"), { headers: jsonHeaders(token) });
  if (!res.ok) return null;
  return toStoredUser(await res.json());
}

/**
 * Check the token with the backend and swap it for the fresh one /me sends,
 * so anyone who keeps using the app stays signed in.
 *
 * Returns the account, or null after signing out when the server rejects
 * the token. Throws when the server cannot be reached or fails, and keeps
 * the session then, since a hiccup on the server says nothing about the
 * token and signing someone out could stop them filing a report.
 */
export async function renewSession(
  token: string,
  fetcher: typeof fetch = (i, o) => fetch(i, o),
  storage = defaultStorage(),
): Promise<StoredUser | null> {
  const res = await fetcher(apiUrl("/me"), { headers: jsonHeaders(token) });
  if (res.status === 401) {
    clearSession(storage);
    return null;
  }
  if (!res.ok) throw new Error(`Could not check the sign in (status ${res.status})`);
  const data: ProfileReply = await res.json();
  const profile = toStoredUser(data);
  saveSession(typeof data.token === "string" && data.token ? data.token : token, profile, storage);
  return profile;
}

/**
 * Delete the signed in account and every report it filed, after the server
 * checks the password again. Signs out on this device once it is gone.
 *
 * Returns how many reports were deleted. Throws an ApiError with the
 * server's message for a wrong password, a lockout or a run out sign in.
 */
export async function deleteAccount(
  token: string,
  password: string,
  fetcher: typeof fetch = (i, o) => fetch(i, o),
  storage = defaultStorage(),
): Promise<number> {
  const res = await fetcher(apiUrl("/delete_account"), {
    method: "POST",
    headers: jsonHeaders(token),
    body: JSON.stringify({ password }),
  });
  let data: Record<string, unknown> = {};
  try {
    data = await res.json();
  } catch {
    // An empty or broken body still has a status to go on.
  }
  if (!res.ok) {
    throw new ApiError(typeof data.error === "string" ? data.error : "Could not delete the account", res.status);
  }
  clearSession(storage);
  return typeof data.reports_deleted === "number" ? data.reports_deleted : 0;
}
