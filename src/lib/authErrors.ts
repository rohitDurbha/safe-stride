import { errorMessage } from "@/lib/errors";

/** The shortest password the backend accepts for a new account. */
export const MIN_PASSWORD_LENGTH = 8;

/** A failed API call, with the HTTP status so the page can tell causes apart. */
export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export type AuthMode = "signin" | "signup";

/**
 * The text the sign in page shows for a failed sign in or sign up.
 *
 * Only a 401 means the email and password do not match. A lockout (429) or
 * a form the server refused (400) keeps the server's own words, so someone
 * who is locked out learns how long to wait instead of guessing again.
 */
export function authErrorText(mode: AuthMode, err: unknown): string {
  const status = err instanceof ApiError ? err.status : 0;
  const message = errorMessage(err);
  if (message === "Failed to fetch") {
    return "Cannot reach SafeStride right now. Check your connection and try again.";
  }
  if (status === 409 || message.includes("already exists")) {
    return "That email already has an account. Sign in instead.";
  }
  if (mode === "signin" && status === 401) {
    return "That email and password do not match an account.";
  }
  if (message && status >= 400 && status < 500) return message;
  return mode === "signin"
    ? "Could not sign you in. Please try again."
    : "Could not create your account. Please try again.";
}
