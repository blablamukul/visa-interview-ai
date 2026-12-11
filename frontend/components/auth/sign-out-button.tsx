"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { LogOut } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";

type SignOutButtonProps = Readonly<{
  align?: "center" | "start";
  className?: string;
  label?: string;
  pendingLabel?: string;
  redirectTo?: string;
}>;

export function SignOutButton({
  align = "center",
  className = "",
  label = "Sign out",
  pendingLabel = "Signing out",
  redirectTo = "/login",
}: SignOutButtonProps) {
  const router = useRouter();
  const { signOut } = useAuth();
  const [pending, setPending] = useState(false);

  async function handleSignOut(): Promise<void> {
    setPending(true);
    try {
      await signOut();
      router.replace(redirectTo);
      router.refresh();
    } finally {
      setPending(false);
    }
  }

  return (
    <button
      className={`inline-flex min-h-11 items-center ${align === "start" ? "justify-start" : "justify-center"} gap-2 rounded-lg px-4 text-[14px]/[20px] font-medium text-ink-2 transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-sunk hover:text-ink active:scale-[0.98] sm:min-h-10 ${className}`}
      disabled={pending}
      onClick={() => void handleSignOut()}
      type="button"
    >
      <LogOut aria-hidden="true" size={16} strokeWidth={1.5} />
      {pending ? pendingLabel : label}
    </button>
  );
}
