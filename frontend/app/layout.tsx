import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";

import { AuthProvider } from "@/components/auth/auth-provider";

import "./globals.css";

const fraunces = localFont({
  src: "./fonts/Fraunces-Latin-Variable.woff2",
  display: "swap",
  variable: "--font-fraunces",
  weight: "100 900",
});

const generalSans = localFont({
  src: "./fonts/GeneralSans-Variable.woff2",
  display: "swap",
  variable: "--font-general-sans",
  weight: "200 700",
});

const jetBrainsMono = localFont({
  src: "./fonts/JetBrainsMono-Latin-Variable.woff2",
  display: "swap",
  variable: "--font-jetbrains-mono",
  weight: "100 800",
});

export const metadata: Metadata = {
  title: {
    default: "VisaVoice",
    template: "%s · VisaVoice",
  },
  description:
    "Case-grounded F1 visa interview practice for Indian applicants.",
};

export const viewport: Viewport = {
  colorScheme: "light",
  themeColor: "#F6F3EC",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body
        className={`${fraunces.variable} ${generalSans.variable} ${jetBrainsMono.variable} paper-world bg-paper font-sans text-ink antialiased`}
      >
        <AuthProvider>{children}</AuthProvider>
      </body>
    </html>
  );
}
