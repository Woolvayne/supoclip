import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";

import { CLIENT_MESSAGE_NAMESPACES, pickClientMessages } from "./client-messages";

const SRC = join(process.cwd(), "src");
const SKIP_DIRS = new Set(["generated", "node_modules"]);

function sourceFiles(dir: string, found: string[] = []): string[] {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (!SKIP_DIRS.has(entry.name)) sourceFiles(join(dir, entry.name), found);
      continue;
    }
    if (!/\.(ts|tsx)$/.test(entry.name) || /\.test\.(ts|tsx)$/.test(entry.name)) continue;
    found.push(join(dir, entry.name));
  }
  return found;
}

function clientNamespaces(): Map<string, string[]> {
  const used = new Map<string, string[]>();
  for (const file of sourceFiles(SRC)) {
    const source = readFileSync(file, "utf8");
    const head = source.trimStart();
    if (!head.startsWith('"use client"') && !head.startsWith("'use client'")) continue;

    for (const match of source.matchAll(/useTranslations\(\s*"([^"]+)"/g)) {
      const namespace = match[1].split(".")[0];
      used.set(namespace, [...(used.get(namespace) ?? []), relative(SRC, file)]);
    }
    // A bare useTranslations() would need every namespace in the browser.
    expect([...source.matchAll(/useTranslations\(\s*\)/g)].length, relative(SRC, file)).toBe(0);
  }
  return used;
}

describe("client messages", () => {
  it("lists every namespace a client component translates with", () => {
    const allowed = new Set<string>(CLIENT_MESSAGE_NAMESPACES);
    const missing = [...clientNamespaces()]
      .filter(([namespace]) => !allowed.has(namespace))
      .map(([namespace, files]) => `${namespace} (${files[0]})`);
    expect(missing).toEqual([]);
  });

  it("keeps the listed namespaces and drops the server-only ones", () => {
    const picked = pickClientMessages({
      common: { save: "Save" },
      marketing: { hero: { title: "Clip it" }, film: { chapter: "Part 1" } },
      legal: { privacy: "Privacy" },
      blog: { post: "Post" },
    });

    expect(picked).toEqual({
      common: { save: "Save" },
      marketing: { hero: { title: "Clip it" }, film: { chapter: "Part 1" } },
    });
  });

  it("drops namespaces that are missing from the catalogue", () => {
    expect(pickClientMessages({ legal: { privacy: "Privacy" } })).toEqual({});
  });
});
