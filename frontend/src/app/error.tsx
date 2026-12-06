"use client";

import { AlertCircle, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";

export default function ErrorPage({ reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return <section className="panel state-panel" role="alert"><AlertCircle size={30} aria-hidden="true" /><h1>This view couldn’t be opened</h1><p>The workspace encountered an unexpected error. Try loading this view again.</p><Button variant="secondary" onClick={reset}><RefreshCw size={16} aria-hidden="true" />Try again</Button></section>;
}
