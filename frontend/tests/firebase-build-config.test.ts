import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

type FirebaseBuildConfigModule = Readonly<{
  firebaseBuildEnvironment: (
    config: Readonly<Record<string, unknown>>,
    baseEnvironment?: NodeJS.ProcessEnv,
  ) => NodeJS.ProcessEnv;
}>;

const require = createRequire(import.meta.url);
const { firebaseBuildEnvironment } = require(
  "../scripts/build-with-firebase-config.cjs",
) as FirebaseBuildConfigModule;

const completeConfig = Object.freeze({
  apiKey: "public-web-api-key",
  authDomain: "visavoice-gcp-project.firebaseapp.com",
  projectId: "visavoice-gcp-project",
  storageBucket: "visavoice-gcp-project.firebasestorage.app",
  messagingSenderId: "123456789",
  appId: "1:123456789:web:visavoice",
  measurementId: "G-VISAVOICE",
});

describe("Firebase frontend image build config", () => {
  it("maps the validated Web SDK config into Next public build variables", () => {
    const environment = firebaseBuildEnvironment(completeConfig, {
      NODE_ENV: "production",
    });

    expect(environment).toMatchObject({
      NODE_ENV: "production",
      NEXT_PUBLIC_FIREBASE_API_KEY: completeConfig.apiKey,
      NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN: completeConfig.authDomain,
      NEXT_PUBLIC_FIREBASE_PROJECT_ID: completeConfig.projectId,
      NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET: completeConfig.storageBucket,
      NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID:
        completeConfig.messagingSenderId,
      NEXT_PUBLIC_FIREBASE_APP_ID: completeConfig.appId,
      NEXT_PUBLIC_FIREBASE_MEASUREMENT_ID: completeConfig.measurementId,
    });
  });

  it("fails before the Next build when required Firebase fields are missing", () => {
    expect(() =>
      firebaseBuildEnvironment({ ...completeConfig, apiKey: "", appId: null }),
    ).toThrow("Firebase Web config is missing required fields: apiKey, appId");
  });

  it("keeps both Dockerfiles on the same BuildKit secret contract", () => {
    const dockerfiles = [
      readFileSync(new URL("../Dockerfile", import.meta.url), "utf8"),
      readFileSync(
        new URL("../../infra/docker/frontend.Dockerfile", import.meta.url),
        "utf8",
      ),
    ];

    for (const dockerfile of dockerfiles) {
      expect(dockerfile).toContain(
        "--mount=type=secret,id=firebase_config,required=false",
      );
      expect(dockerfile).toContain(
        "node scripts/build-with-firebase-config.cjs",
      );
      expect(dockerfile).not.toContain("ARG NEXT_PUBLIC_FIREBASE_");
      expect(dockerfile).not.toContain("target=/app/.next/cache");
    }
  });

  it("keeps the Next project root distinct from the protected app route", () => {
    const dockerfiles = [
      readFileSync(new URL("../Dockerfile", import.meta.url), "utf8"),
      readFileSync(
        new URL("../../infra/docker/frontend.Dockerfile", import.meta.url),
        "utf8",
      ),
    ];

    for (const dockerfile of dockerfiles) {
      expect(dockerfile).toContain("WORKDIR /workspace");
      expect(dockerfile).not.toContain("WORKDIR /app");
    }
  });

  it("keeps local environment files out of both frontend build contexts", () => {
    const dockerIgnoreFiles = [
      readFileSync(new URL("../.dockerignore", import.meta.url), "utf8"),
      readFileSync(
        new URL(
          "../../infra/docker/frontend.Dockerfile.dockerignore",
          import.meta.url,
        ),
        "utf8",
      ),
    ];

    for (const dockerIgnore of dockerIgnoreFiles) {
      expect(dockerIgnore).toContain(".env.*");
      expect(dockerIgnore).toContain("!.env.example");
    }
  });

  it("passes the validated config to the production image build as a secret", () => {
    const buildScript = readFileSync(
      new URL("../../infra/gcp/build-images.sh", import.meta.url),
      "utf8",
    );

    expect(buildScript).toContain(
      'build_args+=(--secret "id=firebase_config,src=${secret_file}")',
    );
    expect(buildScript).not.toContain("--build-arg NEXT_PUBLIC_FIREBASE_");
  });
});
