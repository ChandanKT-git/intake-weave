"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { Layers3, Menu, ShieldCheck, Upload, X } from "lucide-react";
import { Button } from "@/components/ui/button";

const destinations = [
  { label: "Referrals", href: "/" },
  { label: "Policies", href: "/policies" },
  { label: "Traces", href: "/traces" },
  { label: "Evaluations", href: "/evaluations" },
  { label: "Failures", href: "/failures" },
];

function UploadLink({ onClick }: { onClick: () => void }) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const params = new URLSearchParams(pathname === "/" ? searchParams.toString() : "");
  params.set("upload", "1");
  return <Button asChild><Link href={`/?${params}`} data-upload-trigger onClick={onClick} scroll={false}><Upload size={16} aria-hidden="true" /><span>Upload packet</span></Link></Button>;
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);
  return <>
    <a className="skip-link" href="#main-content">Skip to content</a>
    <header className="app-header">
      <div className="container app-header__inner">
        <Link href="/" className="wordmark" aria-label="intake-weave home" onClick={() => setMenuOpen(false)}><Layers3 size={27} strokeWidth={1.6} aria-hidden="true" /><span>intake-weave</span></Link>
        <nav className="desktop-nav" aria-label="Main navigation">{destinations.map(({ label, href }) => <Link key={href} href={href} aria-current={(href === "/" ? pathname === "/" || pathname.startsWith("/referrals/") : pathname.startsWith(href)) ? "page" : undefined}>{label}</Link>)}</nav>
        <div className="header-actions">
          <Suspense fallback={<Button asChild><Link href="/?upload=1" data-upload-trigger><Upload size={16} aria-hidden="true" /><span>Upload packet</span></Link></Button>}><UploadLink onClick={() => setMenuOpen(false)} /></Suspense>
          <Button variant="ghost" size="icon" className="mobile-menu-toggle" aria-label={menuOpen ? "Close navigation" : "Open navigation"} aria-expanded={menuOpen} aria-controls="mobile-navigation" onClick={() => setMenuOpen(!menuOpen)}>{menuOpen ? <X size={20} /> : <Menu size={20} />}</Button>
        </div>
      </div>
      {menuOpen && <nav id="mobile-navigation" className="container mobile-nav" aria-label="Mobile navigation">{destinations.map(({ label, href }) => <Link key={href} href={href} aria-current={(href === "/" ? pathname === "/" || pathname.startsWith("/referrals/") : pathname.startsWith(href)) ? "page" : undefined} onClick={() => setMenuOpen(false)}>{label}</Link>)}</nav>}
    </header>
    <div className="workspace-notice"><div className="container workspace-notice__inner"><ShieldCheck size={16} aria-hidden="true" /><p><strong>Synthetic workspace</strong><span>Demo data only. Never upload real patient information.</span></p></div></div>
    <main id="main-content" className="container app-main" tabIndex={-1}>{children}</main>
    <footer className="container app-footer"><span>intake-weave</span><span>Local referral operations. Not for clinical use.</span></footer>
  </>;
}
