"use client";

import { useEffect, useRef } from "react";

import { useSession } from "@/lib/auth-client";
import { getPostHog, isPostHogEnabled } from "@/lib/posthog";

export function PostHogIdentity() {
  const { data: session, isPending } = useSession();
  const identifiedIdRef = useRef<string | null>(null);
  const identifiedEmailRef = useRef<string | null>(null);

  useEffect(() => {
    if (!isPostHogEnabled || isPending) return;
    const user = session?.user;

    if (!user?.id) {
      // The session ended in this tab (expiry, sign-out elsewhere): stop attributing events.
      if (identifiedIdRef.current) {
        identifiedIdRef.current = null;
        void getPostHog().then((posthog) => posthog?.reset());
      }
      return;
    }

    if (identifiedIdRef.current === user.id) {
      // Same person, new address (Settings → change email): update the property only.
      if (identifiedEmailRef.current !== user.email) {
        identifiedEmailRef.current = user.email;
        void getPostHog().then((posthog) => posthog?.setPersonProperties({ email: user.email }));
      }
      return;
    }
    identifiedIdRef.current = user.id;
    identifiedEmailRef.current = user.email;
    void getPostHog().then((posthog) =>
      posthog?.identify(user.id, {
        email: user.email,
        ...(user.name ? { name: user.name } : {}),
      }),
    );
  }, [isPending, session?.user]);

  return null;
}
