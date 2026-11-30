import {
  BACKEND_RETRY_DELAY_MS,
  backendUnavailableResponse,
  createProxyResponse,
  fetchBackend,
  isRetryableBackendError,
} from "./backend-api";

const incomingHeaders = vi.hoisted(() => ({ current: new Headers() }));
const workspaceCookie = vi.hoisted(() => ({ current: undefined as string | undefined }));
const membership = vi.hoisted(() => ({ findUnique: vi.fn() }));
vi.mock("next/headers", () => ({
  headers: async () => incomingHeaders.current,
  cookies: async () => ({
    get: (name: string) =>
      name === "supoclip_team_id" && workspaceCookie.current ? { name, value: workspaceCookie.current } : undefined,
  }),
}));
vi.mock("@/server/prisma", () => ({ getPrismaClient: () => ({ teamMember: membership }) }));

describe("active workspace", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    workspaceCookie.current = undefined;
    membership.findUnique.mockReset();
  });

  const teamHeader = async (init: Parameters<typeof fetchBackend>[1]) => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    await fetchBackend("/tasks/", init);
    return fetchMock.mock.calls[0][1].headers["x-supoclip-team-id"];
  };

  it("sends the cookie's team while the caller is still a member", async () => {
    workspaceCookie.current = "team-alpha-1";
    membership.findUnique.mockResolvedValue({ team_id: "team-alpha-1" });
    expect(await teamHeader({ userId: "member" })).toBe("team-alpha-1");
    expect(membership.findUnique).toHaveBeenCalledWith(
      expect.objectContaining({ where: { team_id_user_id: { team_id: "team-alpha-1", user_id: "member" } } }),
    );
  });

  it("falls back to the personal workspace when the cookie outlived the membership", async () => {
    // Removed from the team, team deleted, or another account on this browser.
    workspaceCookie.current = "team-alpha-1";
    membership.findUnique.mockResolvedValue(null);
    expect(await teamHeader({ userId: "former-member" })).toBeUndefined();
  });

  it("never turns a failed membership lookup into a personal request", async () => {
    workspaceCookie.current = "team-alpha-1";
    membership.findUnique.mockRejectedValue(new Error("database unavailable"));
    vi.stubGlobal("fetch", vi.fn());
    await expect(fetchBackend("/tasks/", { userId: "member" })).rejects.toThrow("database unavailable");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("uses the workspace a caller names, and none for the personal one", async () => {
    workspaceCookie.current = "team-alpha-1";
    expect(await teamHeader({ userId: "member", teamId: null })).toBeUndefined();
    expect(await teamHeader({ userId: "member", teamId: "team-beta-2" })).toBe("team-beta-2");
    expect(membership.findUnique).not.toHaveBeenCalled();
  });
});

describe("backend S3 redirects", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("returns signed redirects to the browser without following them with backend credentials", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 307, headers: {
      Location: "https://s3.test/private-clip?signature=test", "Cache-Control": "private, no-store",
    } }));
    vi.stubGlobal("fetch", fetchMock);
    const response = createProxyResponse(await fetchBackend("/tasks/task/clips/clip/file", { userId: "owner" }));
    expect(fetchMock).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ redirect: "manual" }));
    expect(response.status).toBe(307);
    expect(response.headers.get("location")).toBe("https://s3.test/private-clip?signature=test");
    expect(response.headers.get("cache-control")).toBe("private, no-store");
  });
});

describe("backend trace ids", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    incomingHeaders.current = new Headers();
  });

  it("forwards the browser's trace id to the backend", async () => {
    incomingHeaders.current = new Headers({ "x-trace-id": "3f1c9a52-7d1e-4b8a-9c11-0a2b3c4d5e6f" });
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    await fetchBackend("/tasks/", { userId: "owner" });
    expect(fetchMock.mock.calls[0][1].headers["x-trace-id"]).toBe("3f1c9a52-7d1e-4b8a-9c11-0a2b3c4d5e6f");
  });

  it("replaces a missing or malformed trace id with a fresh one", async () => {
    incomingHeaders.current = new Headers({ "x-trace-id": "bad id <script>" });
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    await fetchBackend("/tasks/");
    expect(fetchMock.mock.calls[0][1].headers["x-trace-id"]).toMatch(/^[0-9a-f-]{36}$/);
  });
});

describe("client platform", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    incomingHeaders.current = new Headers();
  });

  it.each([
    ["ios", "ios"],
    [" iOS ", "ios"],
    ["web", undefined],
    ["android", undefined],
    [null, undefined],
  ])("forwards x-supoclip-client %j as %j", async (sent, forwarded) => {
    incomingHeaders.current = new Headers(sent === null ? {} : { "x-supoclip-client": sent });
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    await fetchBackend("/tasks/workflows", { userId: "owner" });
    expect(fetchMock.mock.calls[0][1].headers["x-supoclip-client"]).toBe(forwarded);
  });
});

describe("backend restarts", () => {
  const socketError = () =>
    Object.assign(new TypeError("fetch failed"), { cause: { code: "UND_ERR_SOCKET" } });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    incomingHeaders.current = new Headers();
  });

  it("retries an idempotent request while the backend is restarting", async () => {
    vi.useFakeTimers();
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(socketError())
      .mockRejectedValueOnce(socketError())
      .mockResolvedValue(new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const pending = fetchBackend("/tasks/");
    await vi.advanceTimersByTimeAsync(BACKEND_RETRY_DELAY_MS * 4);
    const response = await pending;

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("gives up after the last attempt", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn().mockRejectedValue(socketError());
    vi.stubGlobal("fetch", fetchMock);

    const pending = fetchBackend("/tasks/", { attempts: 2 });
    // The rejection surfaces only after both attempts ran, so keep the promise
    // from becoming unhandled while the timers advance.
    const assertion = expect(pending).rejects.toThrow("fetch failed");
    await vi.advanceTimersByTimeAsync(BACKEND_RETRY_DELAY_MS * 4);
    await assertion;

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("never replays a request that may have side effects", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn().mockRejectedValue(socketError());
    vi.stubGlobal("fetch", fetchMock);

    const pending = fetchBackend("/tasks/create", { method: "POST", body: "{}" });
    await expect(pending).rejects.toThrow("fetch failed");
    await vi.advanceTimersByTimeAsync(BACKEND_RETRY_DELAY_MS * 4);

    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("surfaces a readable 502 instead of the raw socket error", async () => {
    const response = backendUnavailableResponse(socketError(), "GET /tasks/");

    expect(response.status).toBe(502);
    expect(response.headers.get("content-type")).toBe("application/json");
    expect(await response.json()).toEqual({
      error: "Backend unavailable",
      detail: expect.stringContaining("Retry in a moment"),
      code: "UND_ERR_SOCKET",
    });
  });

  it("only treats transport failures as retryable", () => {
    expect(isRetryableBackendError(socketError())).toBe(true);
    expect(isRetryableBackendError(new Error("bad request"))).toBe(false);
    expect(isRetryableBackendError(undefined)).toBe(false);
  });
});

describe("proxied downloads", () => {
  it("ends a media stream instead of throwing when the backend dies mid-transfer", async () => {
    let pulled = 0;
    const upstreamBody = new ReadableStream<Uint8Array>({
      pull(controller) {
        pulled += 1;
        if (pulled === 1) {
          controller.enqueue(new Uint8Array([1, 2, 3]));
          return;
        }
        controller.error(
          Object.assign(new TypeError("terminated"), { cause: { code: "UND_ERR_SOCKET" } }),
        );
      },
    });
    const upstream = new Response(upstreamBody, {
      status: 200,
      headers: { "content-type": "video/mp4", "content-length": "1000" },
    });

    const response = createProxyResponse(upstream);

    const received: number[] = [];
    const reader = response.body!.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      received.push(...value);
    }
    // The player gets a short body (and re-requests the range) instead of a
    // rejected promise that prints the whole socket object.
    expect(received).toEqual([1, 2, 3]);
    expect(response.headers.get("content-length")).toBe("1000");
  });

  it("passes a JSON error body through untouched", async () => {
    const upstream = new Response('{"detail":"boom"}', {
      status: 500,
      headers: { "content-type": "application/json" },
    });

    const response = createProxyResponse(upstream);

    expect(response.status).toBe(500);
    expect(await response.text()).toBe('{"detail":"boom"}');
  });
});
