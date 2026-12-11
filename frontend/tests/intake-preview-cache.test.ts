import { describe, expect, it, vi } from "vitest";

import { createDocumentPreviewUrlResolver } from "@/components/intake/intake-wizard";

describe("intake document preview URL resolution", () => {
  it("reuses the thumbnail URL when the same document opens in the dialog", async () => {
    const now = Date.parse("2026-07-23T12:00:00Z");
    const getDocumentPreview = vi.fn().mockResolvedValue({
      expires_at: "2026-07-23T12:05:00Z",
      url: "https://storage.example.test/document.pdf?signature=one",
    });
    const resolvePreviewUrl = createDocumentPreviewUrlResolver(() => now);

    const thumbnailUrl = await resolvePreviewUrl(
      { getDocumentPreview },
      "document-1",
    );
    const dialogUrl = await resolvePreviewUrl(
      { getDocumentPreview },
      "document-1",
    );

    expect(dialogUrl).toBe(thumbnailUrl);
    expect(getDocumentPreview).toHaveBeenCalledTimes(1);
  });

  it("deduplicates concurrent thumbnail and dialog requests", async () => {
    let completeRequest: ((value: {
      expires_at: string;
      url: string;
    }) => void) | null = null;
    const getDocumentPreview = vi.fn().mockImplementation(
      () =>
        new Promise((resolve) => {
          completeRequest = resolve;
        }),
    );
    const resolvePreviewUrl = createDocumentPreviewUrlResolver(() =>
      Date.parse("2026-07-23T12:00:00Z"),
    );

    const thumbnail = resolvePreviewUrl({ getDocumentPreview }, "document-1");
    const dialog = resolvePreviewUrl({ getDocumentPreview }, "document-1");
    expect(getDocumentPreview).toHaveBeenCalledTimes(1);

    expect(completeRequest).not.toBeNull();
    completeRequest!({
      expires_at: "2026-07-23T12:05:00Z",
      url: "https://storage.example.test/document.pdf?signature=one",
    });

    await expect(Promise.all([thumbnail, dialog])).resolves.toEqual([
      "https://storage.example.test/document.pdf?signature=one",
      "https://storage.example.test/document.pdf?signature=one",
    ]);
  });

  it("refreshes a URL inside the expiry safety window", async () => {
    let now = Date.parse("2026-07-23T12:00:00Z");
    const getDocumentPreview = vi
      .fn()
      .mockResolvedValueOnce({
        expires_at: "2026-07-23T12:05:00Z",
        url: "https://storage.example.test/document.pdf?signature=one",
      })
      .mockResolvedValueOnce({
        expires_at: "2026-07-23T12:10:00Z",
        url: "https://storage.example.test/document.pdf?signature=two",
      });
    const resolvePreviewUrl = createDocumentPreviewUrlResolver(() => now);

    await resolvePreviewUrl({ getDocumentPreview }, "document-1");
    now = Date.parse("2026-07-23T12:04:31Z");

    await expect(
      resolvePreviewUrl({ getDocumentPreview }, "document-1"),
    ).resolves.toContain("signature=two");
    expect(getDocumentPreview).toHaveBeenCalledTimes(2);
  });
});
