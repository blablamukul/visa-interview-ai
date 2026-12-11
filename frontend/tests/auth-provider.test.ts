import { beforeEach, describe, expect, it, vi } from "vitest";

const harness = vi.hoisted(() => ({
  authContextValue: null as unknown,
  clearCaseApiAuth: vi.fn(),
  configureCaseApiAuth: vi.fn(),
  effects: [] as Array<() => void | (() => void)>,
  firebaseIdToken: vi.fn(),
  nextUser: undefined as undefined | ((user: unknown | null) => void),
  observerError: undefined as undefined | ((error: unknown) => void),
  onIdTokenChanged: vi.fn(),
  signOutFromFirebase: vi.fn(),
  stateSetters: [] as Array<ReturnType<typeof vi.fn>>,
  unsubscribe: vi.fn(),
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
  signOutFromFirebase: harness.signOutFromFirebase,
}));

vi.mock("@/lib/case-api", () => ({
  clearCaseApiAuth: harness.clearCaseApiAuth,
  configureCaseApiAuth: harness.configureCaseApiAuth,
}));

vi.mock("@/lib/firebase", () => ({
  getFirebaseAuth: () => ({ name: "test-auth" }),
}));

import {
  AuthProvider,
  type AuthContextValue,
} from "@/components/auth/auth-provider";

type TestElement = Readonly<{
  props: Record<string, unknown>;
  type: ((props: Record<string, unknown>) => unknown) | unknown;
}>;

function flushPromises(): Promise<void> {
  return new Promise((resolve) => queueMicrotask(resolve));
}

function deferred<T>(): {
  promise: Promise<T>;
  resolve: (value: T) => void;
} {
  let resolvePromise!: (value: T) => void;
  return {
    promise: new Promise<T>((resolve) => {
      resolvePromise = resolve;
    }),
    resolve: (value) => resolvePromise(value),
  };
}

function mountRootProvider(): {
  cleanup: () => void;
  value: AuthContextValue;
} {
  const shell = AuthProvider({
    children: "protected content",
  }) as unknown as TestElement;
  expect(typeof shell.type).toBe("function");

  const tree = (shell.type as (props: Record<string, unknown>) => TestElement)(
    shell.props,
  );
  const cleanup = harness.effects[0]?.();
  expect(typeof cleanup).toBe("function");

  return {
    cleanup: cleanup as () => void,
    value: tree.props.value as AuthContextValue,
  };
}

describe("AuthProvider case API authentication", () => {
  beforeEach(() => {
    harness.authContextValue = null;
    harness.effects.length = 0;
    harness.nextUser = undefined;
    harness.observerError = undefined;
    harness.stateSetters.length = 0;
    vi.clearAllMocks();
    harness.onIdTokenChanged.mockImplementation(
      (_auth, nextUser, observerError) => {
        harness.nextUser = nextUser;
        harness.observerError = observerError;
        return harness.unsubscribe;
      },
    );
  });

  it("installs a refresh-aware accessor and invalidates it on auth changes", async () => {
    const firebaseUser = { uid: "firebase-user-1" };
    harness.firebaseIdToken.mockResolvedValueOnce("initial-token");
    const { cleanup } = mountRootProvider();

    harness.nextUser?.(firebaseUser);
    await flushPromises();

    expect(harness.clearCaseApiAuth).toHaveBeenCalledTimes(1);
    expect(harness.configureCaseApiAuth).toHaveBeenCalledTimes(1);
    const accessor = harness.configureCaseApiAuth.mock.calls[0][0] as (
      forceRefresh?: boolean,
    ) => Promise<string>;

    harness.firebaseIdToken.mockResolvedValueOnce("refreshed-token");
    await expect(accessor(true)).resolves.toBe("refreshed-token");
    expect(harness.firebaseIdToken).toHaveBeenNthCalledWith(1, firebaseUser);
    expect(harness.firebaseIdToken).toHaveBeenNthCalledWith(
      2,
      firebaseUser,
      true,
    );

    harness.nextUser?.(null);
    expect(harness.clearCaseApiAuth).toHaveBeenCalledTimes(2);
    await expect(accessor(false)).rejects.toThrow(
      "The authenticated user changed.",
    );
    expect(harness.firebaseIdToken).toHaveBeenCalledTimes(2);

    cleanup();
    expect(harness.unsubscribe).toHaveBeenCalledOnce();
    expect(harness.clearCaseApiAuth).toHaveBeenCalledTimes(3);
  });

  it("clears auth state after Firebase sign-out succeeds", async () => {
    const firebaseUser = { uid: "firebase-user-1" };
    harness.firebaseIdToken.mockResolvedValueOnce("initial-token");
    harness.signOutFromFirebase.mockResolvedValue(undefined);
    const { cleanup, value } = mountRootProvider();
    harness.nextUser?.(firebaseUser);
    await flushPromises();
    harness.clearCaseApiAuth.mockClear();

    await value.signOut();

    expect(harness.signOutFromFirebase).toHaveBeenCalledOnce();
    expect(harness.clearCaseApiAuth).toHaveBeenCalledOnce();
    expect(harness.stateSetters[0]).toHaveBeenLastCalledWith("unauthenticated");
    expect(harness.stateSetters[1]).toHaveBeenLastCalledWith(null);
    expect(harness.stateSetters[2]).toHaveBeenLastCalledWith(null);

    cleanup();
  });

  it("ignores a token refresh that finishes after sign-out", async () => {
    const firebaseUser = { uid: "firebase-user-1" };
    harness.firebaseIdToken.mockResolvedValueOnce("initial-token");
    const { cleanup, value } = mountRootProvider();
    harness.nextUser?.(firebaseUser);
    await flushPromises();

    const pendingRefresh = deferred<string>();
    harness.firebaseIdToken.mockImplementationOnce(
      () => pendingRefresh.promise,
    );
    const refresh = value.refreshIdToken();
    harness.nextUser?.(null);
    harness.stateSetters[0].mockClear();
    harness.stateSetters[2].mockClear();
    pendingRefresh.resolve("stale-refreshed-token");

    await expect(refresh).resolves.toBeNull();
    expect(harness.stateSetters[0]).not.toHaveBeenCalled();
    expect(harness.stateSetters[2]).not.toHaveBeenCalled();

    cleanup();
  });

  it("reuses a parent provider without mounting another Firebase observer", () => {
    const parent = { status: "authenticated" };
    harness.authContextValue = parent;

    expect(AuthProvider({ children: "nested content" })).toBe("nested content");
    expect(harness.effects).toHaveLength(0);
    expect(harness.onIdTokenChanged).not.toHaveBeenCalled();
    expect(harness.clearCaseApiAuth).not.toHaveBeenCalled();
  });
});
