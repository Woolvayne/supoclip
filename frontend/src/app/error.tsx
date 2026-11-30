"use client";

import { useEffect } from "react";

import { PageError } from "@/components/app/page-state";
import { captureException } from "@/lib/posthog";

export default function ErrorPage({ error }: { error: Error & { digest?: string } }) {
  useEffect(() => {
    captureException(error);
  }, [error]);

  // Reload rather than reset(): re-rendering in place over a DOM that broke the page (for example
  // after browser translation rewrote it) crashes again with a hooks mismatch.
  return <PageError message="We couldn't load this page. Please try again." retry={() => window.location.reload()} />;
}
