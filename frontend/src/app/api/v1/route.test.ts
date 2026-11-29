// @vitest-environment node
import { afterEach, expect, it, vi } from "vitest";

vi.mock("@/lib/prisma", () => ({ default: {} }));

import { GET, POST } from "./[[...path]]/route";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it("forwards /api/v1/* requests with Bearer or x-api-key headers and Caddy prefix to backend", async () => {
  vi.stubEnv("BACKEND_INTERNAL_URL", "http://127.0.0.1:8000");
  const fetchSpy = vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ tasks: [] }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
  vi.stubGlobal("fetch", fetchSpy);

  const req = new Request("https://89-144-42-185.sslip.io:1978/api/v1/tasks/?limit=5", {
    method: "GET",
    headers: {
      Authorization: "Bearer sk_live_agent_key",
      "x-supoclip-user-id": "forged-user-id",
    },
  });

  const resp = await GET(req, { params: Promise.resolve({ path: ["tasks"] }) });
  expect(resp.status).toBe(200);
  expect(await resp.json()).toEqual({ tasks: [] });

  expect(fetchSpy).toHaveBeenCalledTimes(1);
  const [targetUrl, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
  expect(targetUrl).toBe("http://127.0.0.1:8000/tasks?limit=5");
  const forwarded = new Headers(init.headers);
  expect(forwarded.get("authorization")).toBe("Bearer sk_live_agent_key");
  expect(forwarded.get("x-forwarded-prefix")).toBe("/api/v1");
  expect(forwarded.get("x-forwarded-host")).toBe("89-144-42-185.sslip.io:1978");
  // Forged internal user-id header is never forwarded through the public v1 gateway.
  expect(forwarded.get("x-supoclip-user-id")).toBeNull();
});

it("blocks /api/v1/internal/* routes from external access", async () => {
  const fetchSpy = vi.fn();
  vi.stubGlobal("fetch", fetchSpy);

  const req = new Request("https://89-144-42-185.sslip.io:1978/api/v1/internal/mcp-oauth/clients", {
    method: "POST",
    body: "{}",
  });
  const resp = await POST(req, {
    params: Promise.resolve({ path: ["internal", "mcp-oauth", "clients"] }),
  });
  expect(resp.status).toBe(404);
  expect(fetchSpy).not.toHaveBeenCalled();
});
