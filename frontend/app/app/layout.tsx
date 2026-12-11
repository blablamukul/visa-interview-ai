import type { ReactNode } from "react";

import { AppShell } from "@/components/app/app-shell";
import { RequireAuth } from "@/components/auth/require-auth";

export default function ProtectedAppLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  return (
    <RequireAuth>
      <AppShell>{children}</AppShell>
    </RequireAuth>
  );
}
