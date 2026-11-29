import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

/**
 * `AppShell` renders the sidebar (and the mobile header). It must be declared
 * exactly once per route: either in the route's `layout.tsx` or in a
 * `page.tsx`, never both — otherwise the UI shows two identical sidebars
 * side by side (the bug on `/workflows`).
 */
const APP_DIR = join(process.cwd(), "src", "app");

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const full = join(dir, entry);
    return statSync(full).isDirectory() ? walk(full) : [full];
  });
}

function rendersAppShell(source: string): boolean {
  const withoutImports = source
    .split("\n")
    .filter((line) => !line.trimStart().startsWith("import "))
    .join("\n");
  return /<AppShell[\s>]/.test(withoutImports);
}

describe("AppShell usage", () => {
  const files = walk(APP_DIR).filter((file) => /(page|layout)\.tsx$/.test(file));

  it("never nests AppShell inside a route that already provides it", () => {
    const offenders = files
      .filter((file) => file.endsWith("layout.tsx"))
      .filter((layout) => rendersAppShell(readFileSync(layout, "utf8")))
      .flatMap((layout) => {
        const routeDir = join(layout, "..");
        return readdirSync(routeDir)
          .filter((entry) => entry === "page.tsx")
          .map((entry) => join(routeDir, entry))
          .filter((page) => rendersAppShell(readFileSync(page, "utf8")))
          .map((page) => page.replace(`${APP_DIR}/`, "src/app/"));
      });

    expect(offenders).toEqual([]);
  });

  it("renders AppShell at least once for the workflows route", () => {
    const layout = join(APP_DIR, "workflows", "layout.tsx");
    const page = join(APP_DIR, "workflows", "page.tsx");
    const count = [
      rendersAppShell(readFileSync(layout, "utf8")),
      rendersAppShell(readFileSync(page, "utf8")),
    ].filter(Boolean).length;

    expect(count).toBe(1);
  });
});
