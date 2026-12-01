/** @jest-environment jsdom */

jest.mock("@/lib/api", () => ({
  api: { post: jest.fn().mockResolvedValue({ data: {} }), get: jest.fn() },
  onSessionExpired: jest.fn(),
}));

import { getAccessToken, useAuth } from "@/lib/auth";

describe("browser authentication storage", () => {
  beforeEach(() => {
    localStorage.clear();
    useAuth.setState({
      user: null,
      accessToken: null,
      isAuthenticated: false,
      status: "unknown",
    });
  });

  it("keeps access credentials out of persisted browser state", () => {
    useAuth.getState().setTokens("access-token");

    const storedState = localStorage.getItem("auth-storage") ?? "";
    expect(storedState).not.toContain("access-token");
    expect(storedState).not.toContain("refreshToken");
    expect(storedState).not.toContain("refresh_token");
    expect(getAccessToken()).toBe("access-token");
  });

  it("migrates previously persisted tokens out of localStorage", async () => {
    localStorage.setItem(
      "auth-storage",
      JSON.stringify({
        state: {
          user: { id: "user-1", username: "user", email: "user@example.test" },
          accessToken: "legacy-access-token",
          refreshToken: "legacy-refresh-token",
          isAuthenticated: true,
        },
        version: 0,
      })
    );

    await useAuth.persist.rehydrate();

    const storedState = localStorage.getItem("auth-storage") ?? "";
    expect(storedState).not.toContain("legacy-access-token");
    expect(storedState).not.toContain("legacy-refresh-token");
    expect(useAuth.getState().accessToken).toBeNull();
    expect(useAuth.getState().isAuthenticated).toBe(false);
  });
});
