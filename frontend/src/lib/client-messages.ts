import type { AbstractIntlMessages } from "next-intl";

/**
 * Namespaces that client components translate with `useTranslations("...")`.
 *
 * next-intl serialises every message it is given into the RSC payload of each
 * response, which was ~40% of the HTML on every page. Server components read
 * their strings through `getTranslations()` on the server, so only the
 * namespaces below have to reach the browser.
 *
 * `client-messages.test.ts` re-scans the source and fails when a client
 * component uses a namespace that is missing here.
 */
export const CLIENT_MESSAGE_NAMESPACES = [
  "admin",
  "analytics",
  "auth",
  "billing",
  "common",
  "editor",
  "examples",
  "home",
  "language",
  "library",
  "marketing",
  "settings",
  "share",
  "shell",
  "social",
  "task",
  "team",
  "tours",
  "workflows",
] as const;

function pickPath(messages: AbstractIntlMessages, path: readonly string[], index = 0): AbstractIntlMessages {
  if (index === path.length) return messages;
  const key = path[index];
  const value = messages[key];
  if (value === undefined || value === null) return {};
  if (typeof value !== "object") return { [key]: value };
  return { [key]: pickPath(value as AbstractIntlMessages, path, index + 1) };
}

/** Keeps only the namespaces client components translate with. */
export function pickClientMessages(messages: AbstractIntlMessages): AbstractIntlMessages {
  const picked: AbstractIntlMessages = {};
  for (const namespace of CLIENT_MESSAGE_NAMESPACES) {
    Object.assign(picked, pickPath(messages, namespace.split(".")));
  }
  return picked;
}
