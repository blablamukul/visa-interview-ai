import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const harness = vi.hoisted(() => ({
  authContextValue: null as unknown,
  effects: [] as Array<() => void | (() => void)>,
  firebaseIdToken: vi.fn(),
  nextUser: undefined as undefined | ((user: unknown | null) => void),
  onIdTokenChanged: vi.fn(),
  stateSetters: [] as Array<ReturnType<typeof vi.fn>>,
  unsubscribeAuth: vi.fn(),
}));

vi.mock("react", () => ({
  createContext: (defaultValue: unknown) => {
    harness.authContextValue = defaultValue;
    return { Provider: Symbol("AuthContext.Provider") };
  },
  useCallback: <T,>(callback: T) => callback,
  useContext: () => harness.authContextValue,
  useEffect: (effect: () => void | (() => void)) => {
    harness.effects.push(effect);
  },
  useMemo: <T,>(factory: () => T) => factory(),
  useRef: <T,>(initialValue: T) => ({ current: initialValue }),
  useState: <T,>(initialValue: T) => {
    const setter = vi.fn();
    harness.stateSetters.push(setter);
    return [initialValue, setter] as const;
  },
}));

vi.mock("react/jsx-runtime", () => ({
  Fragment: Symbol("Fragment"),
  jsx: (type: unknown, props: unknown) => ({ props, type }),
  jsxs: (type: unknown, props: unknown) => ({ props, type }),
}));

vi.mock("firebase/auth", () => ({
  onIdTokenChanged: harness.onIdTokenChanged,
}));

vi.mock("@/lib/auth-errors", () => ({
  authErrorMessage: (error: unknown) => String(error),
}));

vi.mock("@/lib/auth", () => ({
  firebaseIdToken: harness.firebaseIdToken,
  signOutFromFirebase: vi.fn(),
}));

vi.mock("@/lib/firebase", () => ({
  getFirebaseAuth: () => ({ name: "test-auth" }),
}));

import { AuthProvider } from "@/components/auth/auth-provider";
import {
  clearCaseApiAuth,
  subscribeToCaseApi,
  type CaseApi,
  type CaseReviewResponse,
} from "@/lib/case-api";

type TestElement = Readonly<{
  props: Record<string, unknown>;
  type: ((props: Record<string, unknown>) => unknown) | unknown;
}>;

const review: CaseReviewResponse = {
  case_file: {
    completeness: 0.42,
    data: {},
    id: "case-1",
    status: "draft",
    version: 3,
    visa_type: "F1",
  },
  claims: [],
  conflicts: [],
  documents: [],
};

function flushPromises(): Promise<void> {
  return new Promise((resolve) => queueMicrotask(resolve));
}

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
    status: 200,
  });
}

function mountRootProvider(): () => void {
  const shell = AuthProvider({ children: "protected content" }) as TestElement;
  expect(typeof shell.type).toBe("function");

  (shell.type as (props: Record<string, unknown>) => TestElement)(shell.props);
  const cleanup = harness.effects[0]?.();
  expect(typeof cleanup).toBe("function");
  return cleanup as () => void;
}

describe("AuthProvider configured case API", () => {
  beforeEach(() => {
    harness.authContextValue = null;
    harness.effects.length = 0;
    harness.nextUser = undefined;
    harness.stateSetters.length = 0;
    vi.clearAllMocks();
    harness.onIdTokenChanged.mockImplementation((_auth, nextUser) => {
      harness.nextUser = nextUser;
      return harness.unsubscribeAuth;
    });
  });

  afterEach(() => {
    clearCaseApiAuth();
    vi.unstubAllGlobals();
  });

  it("publishes a configured client whose requests use the provider token accessor", async () => {
    const firebaseUser = { uid: "firebase-user-1" };
    harness.firebaseIdToken
      .mockResolvedValueOnce("bootstrap-token")
      .mockResolvedValueOnce("request-token");
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(review));
    vi.stubGlobal("fetch", fetchImpl);
    const observed: Array<CaseApi | null> = [];
    const unsubscribeCaseApi = subscribeToCaseApi((api) => observed.push(api));
    const cleanup = mountRootProvider();

    try {
      harness.nextUser?.(firebaseUser);
      await flushPromises();

      const configured = observed.at(-1);
      expect(configured).not.toBeNull();
      await expect(configured?.getCurrentReview()).resolves.toEqual(review);

      expect(harness.firebaseIdToken).toHaveBeenNthCalledWith(1, firebaseUser);
      expect(harness.firebaseIdToken).toHaveBeenNthCalledWith(
        2,
        firebaseUser,
        false,
      );
      const headers = new Headers(fetchImpl.mock.calls[0][1]?.headers);
      expect(headers.get("authorization")).toBe("Bearer request-token");
    } finally {
      cleanup();
      unsubscribeCaseApi();
    }

    expect(observed.at(-1)).toBeNull();
  });
});
