type UserLabelSource = Readonly<{
  displayName?: string | null;
  email?: string | null;
  phoneNumber?: string | null;
}>;

function emailName(email: string): string {
  return email
    .split("@", 1)[0]
    .replace(/[._-]+/g, " ")
    .trim();
}

export function applicantLabel(user: UserLabelSource | null): string {
  const displayName = user?.displayName?.trim();
  if (displayName) return displayName;

  const email = user?.email?.trim();
  if (email) return email;

  const phoneNumber = user?.phoneNumber?.trim();
  if (phoneNumber) return phoneNumber;

  return "Signed-in applicant";
}

export function applicantInitials(user: UserLabelSource | null): string {
  const displayName = user?.displayName?.trim();
  const source = displayName || (user?.email ? emailName(user.email) : "");
  const words = source.split(/\s+/).filter(Boolean);

  if (words.length === 0) return "AP";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();

  return `${words[0][0]}${words.at(-1)?.[0] ?? ""}`.toUpperCase();
}
