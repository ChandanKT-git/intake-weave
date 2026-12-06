import type { Metadata } from "next";
import "@fontsource-variable/instrument-sans";
import "@fontsource-variable/schibsted-grotesk";
import "./globals.css";
import { Providers } from "@/app/providers";
import { AppShell } from "@/components/app-shell";

export const metadata: Metadata = {
  title: { default: "Referrals | intake-weave", template: "%s | intake-weave" },
  description: "A local synthetic healthcare referral operations workspace. For demonstration and evaluation only; never upload real patient information.",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body><Providers><AppShell>{children}</AppShell></Providers></body></html>;
}
