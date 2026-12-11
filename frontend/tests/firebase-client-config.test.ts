import { describe, expect, it } from "vitest";

import {
  type FirebaseClientConfig,
  getMissingFirebaseClientFields,
} from "@/lib/firebase-client-config";

const completeConfig: FirebaseClientConfig = {
  apiKey: "public-api-key",
  appId: "web-app-id",
  authDomain: "visavoice-gcp-project.firebaseapp.com",
  measurementId: "measurement-id",
  messagingSenderId: "sender-id",
  projectId: "visavoice-gcp-project",
  storageBucket: "visavoice-gcp-project.firebasestorage.app",
};

describe("Firebase client environment", () => {
  it("accepts a complete public web configuration", () => {
    expect(getMissingFirebaseClientFields(completeConfig)).toEqual([]);
  });

  it("reports every missing required field", () => {
    expect(
      getMissingFirebaseClientFields({
        ...completeConfig,
        apiKey: "",
        appId: " ",
      }),
    ).toEqual(["apiKey", "appId"]);
  });
});
