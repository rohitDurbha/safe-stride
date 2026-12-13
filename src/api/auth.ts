import { apiUrl, jsonHeaders, readToken } from "@/lib/api";
import { ApiError } from "@/lib/authErrors";
import { fetchProfile, saveSession } from "@/lib/session";
import type { StoredUser } from "@/lib/storedUser";

async function readJson(res: Response): Promise<Record<string, unknown>> {
  try {
    return await res.json();
  } catch {
    return {};
  }
}

function failure(res: Response, data: Record<string, unknown>, fallback: string): ApiError {
  return new ApiError(typeof data.error === "string" ? data.error : fallback, res.status);
}

/** Save the token, then load the full account so the app can show it. */
async function startSession(token: string, fallback: StoredUser): Promise<StoredUser> {
  const profile = (await fetchProfile(token).catch(() => null)) ?? fallback;
  saveSession(token, profile);
  return profile;
}

export async function registerUser(
  email: string,
  password: string,
  name: string,
  contactName: string,
  contactEmail: string,
): Promise<StoredUser> {
  const emergency_contact = { name: contactName, email: contactEmail };
  const res = await fetch(apiUrl("/signup"), {
    method: "POST",
    headers: jsonHeaders(null),
    body: JSON.stringify({ email, password, name, emergency_contact }),
  });
  const data = await readJson(res);
  if (res.status === 409) throw new ApiError("User already exists", 409);
  if (!res.ok || typeof data.token !== "string") throw failure(res, data, "Signup failed");
  return startSession(data.token, { email, name, emergency_contact });
}

export async function loginUser(email: string, password: string): Promise<StoredUser> {
  const res = await fetch(apiUrl("/login"), {
    method: "POST",
    headers: jsonHeaders(null),
    body: JSON.stringify({ email, password }),
  });
  const data = await readJson(res);
  if (!res.ok || typeof data.token !== "string") throw failure(res, data, "Invalid email or password");
  return startSession(data.token, { email });
}

/** Change the account email and emergency contact on the server. */
export async function updateUserProfile(
  current: StoredUser | null,
  email: string,
  contactName: string,
  contactEmail: string,
): Promise<StoredUser> {
  const token = readToken();
  if (!token) throw new Error("Please sign in again.");
  const emergency_contact = { name: contactName, email: contactEmail };
  const res = await fetch(apiUrl("/update_profile"), {
    method: "PUT",
    headers: jsonHeaders(token),
    body: JSON.stringify({ email, emergency_contact }),
  });
  const data = await readJson(res);
  if (!res.ok) throw failure(res, data, "Failed to update profile");
  // The server saves emails trimmed and in lowercase, so keep the same here.
  const updated = {
    ...current,
    email: email.trim().toLowerCase(),
    emergency_contact: { name: contactName, email: contactEmail.trim().toLowerCase() },
  };
  saveSession(token, updated);
  return updated;
}
