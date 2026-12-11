/* eslint-disable @typescript-eslint/no-require-imports */
const { existsSync, readFileSync } = require("node:fs");
const { spawnSync } = require("node:child_process");

const DEFAULT_CONFIG_PATH = "/run/secrets/firebase_config";
const REQUIRED_CONFIG_KEYS = Object.freeze([
  "apiKey",
  "authDomain",
  "projectId",
  "storageBucket",
  "messagingSenderId",
  "appId",
]);
const CONFIG_TO_ENVIRONMENT = Object.freeze({
  apiKey: "NEXT_PUBLIC_FIREBASE_API_KEY",
  authDomain: "NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN",
  projectId: "NEXT_PUBLIC_FIREBASE_PROJECT_ID",
  storageBucket: "NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET",
  messagingSenderId: "NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID",
  appId: "NEXT_PUBLIC_FIREBASE_APP_ID",
  measurementId: "NEXT_PUBLIC_FIREBASE_MEASUREMENT_ID",
});

function firebaseBuildEnvironment(config, baseEnvironment = process.env) {
  if (!config || typeof config !== "object" || Array.isArray(config)) {
    throw new Error("Firebase Web config must be a JSON object.");
  }

  const missing = REQUIRED_CONFIG_KEYS.filter((key) => {
    const value = config[key];
    return typeof value !== "string" || value.trim().length === 0;
  });
  if (missing.length > 0) {
    throw new Error(
      `Firebase Web config is missing required fields: ${missing.join(", ")}`,
    );
  }

  const environment = { ...baseEnvironment };
  for (const [configName, environmentName] of Object.entries(
    CONFIG_TO_ENVIRONMENT,
  )) {
    const value = config[configName];
    if (typeof value === "string" && value.trim().length > 0) {
      environment[environmentName] = value;
    }
  }
  return environment;
}

function environmentFromFirebaseSecret(
  configPath = DEFAULT_CONFIG_PATH,
  baseEnvironment = process.env,
) {
  if (!existsSync(configPath)) {
    return { ...baseEnvironment };
  }

  let config;
  try {
    config = JSON.parse(readFileSync(configPath, "utf8"));
  } catch (error) {
    throw new Error("Firebase Web config secret is not valid JSON.", {
      cause: error,
    });
  }
  return firebaseBuildEnvironment(config, baseEnvironment);
}

function runBuild() {
  const environment = environmentFromFirebaseSecret();
  const build = spawnSync("npm", ["run", "build"], {
    env: environment,
    stdio: "inherit",
  });

  if (build.error) {
    throw build.error;
  }
  process.exit(build.status ?? 1);
}

if (require.main === module) {
  runBuild();
}

module.exports = {
  CONFIG_TO_ENVIRONMENT,
  DEFAULT_CONFIG_PATH,
  REQUIRED_CONFIG_KEYS,
  environmentFromFirebaseSecret,
  firebaseBuildEnvironment,
};
