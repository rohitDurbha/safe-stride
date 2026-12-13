import { describe, expect, it } from "vitest";
import { ApiError, authErrorText, MIN_PASSWORD_LENGTH } from "./authErrors";

describe("authErrorText", () => {
  it("says the email and password do not match only when the server says so", () => {
    const wrong = new ApiError("Invalid credentials", 401);
    expect(authErrorText("signin", wrong)).toBe("That email and password do not match an account.");
  });

  it("shows the lockout wait instead of blaming the password", () => {
    const locked = new ApiError("Too many failed sign ins. Try again in 15 minutes.", 429);
    expect(authErrorText("signin", locked)).toBe("Too many failed sign ins. Try again in 15 minutes.");
    expect(authErrorText("signup", new ApiError("Too many accounts were created from this network. Try again in an hour.", 429)))
      .toBe("Too many accounts were created from this network. Try again in an hour.");
  });

  it("passes on what the server says is wrong with the form", () => {
    const bad = new ApiError("Use a password of at least 8 characters.", 400);
    expect(authErrorText("signup", bad)).toBe("Use a password of at least 8 characters.");
  });

  it("tells a returning user to sign in when the email is taken", () => {
    expect(authErrorText("signup", new ApiError("User already exists", 409)))
      .toBe("That email already has an account. Sign in instead.");
  });

  it("explains a network failure in plain words", () => {
    expect(authErrorText("signin", new TypeError("Failed to fetch")))
      .toBe("Cannot reach SafeStride right now. Check your connection and try again.");
  });

  it("falls back to a general message when the server gave none", () => {
    expect(authErrorText("signin", new ApiError("", 500))).toBe("Could not sign you in. Please try again.");
    expect(authErrorText("signup", null)).toBe("Could not create your account. Please try again.");
  });

  it("matches the backend's minimum password length", () => {
    expect(MIN_PASSWORD_LENGTH).toBe(8);
  });
});
