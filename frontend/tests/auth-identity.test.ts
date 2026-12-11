import { describe, expect, it, vi } from "vitest";

import {
  fetchAuthenticatedUser,
  hasVerifiedSuperadminRole,
  type AuthenticatedUser,
} from "@/lib/auth-identity";

const superadmin: AuthenticatedUser = {
  firebase_uid: "firebase-admin-1",
  user_id: "admin-user-1",
  org_id: "admin-org-1",
  email: "superadmin.test@visavoice.test",
  email_verified: true,
  display_name: "VisaVoice Admin",
  role: "superadmin",
};

describe("backend-authenticated user identity", () => {
  it("loads the server-owned role with a bearer token and no cache", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify(superadmin), {
        headers: { "Content-Type": "application/json" },
        status: 200,
      }),
    );
    const getIdToken = vi.fn().mockResolvedValue("firebase-id-token");

    await expect(
      fetchAuthenticatedUser({ fetchImpl, getIdToken }),
    ).resolves.toEqual(superadmin);

    expect(getIdToken).toHaveBeenCalledWith(false);
    expect(fetchImpl).toHaveBeenCalledOnce();
    const [url, init] = fetchImpl.mock.calls[0];
    expect(url).toBe("/api/auth/me");
    expect(init?.cache).toBe("no-store");
    expect(init?.headers).toMatchObject({
      Accept: "application/json",
      Authorization: "Bearer firebase-id-token",
    });
  });

  it("refreshes the Firebase token once after an unauthorized response", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify(superadmin), {
          headers: { "Content-Type": "application/json" },
          status: 200,
        }),
      );
    const getIdToken = vi
      .fn()
      .mockResolvedValueOnce("stale-token")
      .mockResolvedValueOnce("fresh-token");

    await expect(
      fetchAuthenticatedUser({ fetchImpl, getIdToken }),
    ).resolves.toEqual(superadmin);

    expect(getIdToken.mock.calls).toEqual([[false], [true]]);
    expect(fetchImpl.mock.calls[0][1]?.headers).toMatchObject({
      Authorization: "Bearer stale-token",
    });
    expect(fetchImpl.mock.calls[1][1]?.headers).toMatchObject({
      Authorization: "Bearer fresh-token",
    });
  });

  it("rejects malformed identity responses instead of trusting client data", async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          ...superadmin,
          email_verified: "yes",
        }),
        { status: 200 },
      ),
    );

    await expect(
      fetchAuthenticatedUser({
        fetchImpl,
        getIdToken: async () => "firebase-id-token",
      }),
    ).rejects.toMatchObject({ status: 502 });
  });

  it("requires the backend role, verified email, and matching Firebase UID", () => {
    expect(hasVerifiedSuperadminRole(superadmin, "firebase-admin-1")).toBe(
      true,
    );
    expect(
      hasVerifiedSuperadminRole(
        { ...superadmin, role: "member" },
        "firebase-admin-1",
      ),
    ).toBe(false);
    expect(
      hasVerifiedSuperadminRole(
        { ...superadmin, email_verified: false },
        "firebase-admin-1",
      ),
    ).toBe(false);
    expect(
      hasVerifiedSuperadminRole(superadmin, "different-firebase-user"),
    ).toBe(false);
  });
});
