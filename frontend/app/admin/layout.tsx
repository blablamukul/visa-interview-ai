import type { ReactNode } from "react";

import { RequireSuperadmin } from "@/components/auth/require-superadmin";

export default function AdminLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  return <RequireSuperadmin>{children}</RequireSuperadmin>;
}
