import { randomUUID } from "crypto";

import { buildBackendAuthHeaders } from "@/lib/backend-auth";
import { getVerifiedActiveTeamId } from "@/server/workspace";

export const DEFAULT_FORWARDED_HEADERS = [
  "accept-ranges",
  "cache-control",
  "content-length",
  "content-range",
  "content-disposition",
  "content-type",
  "etag",
  "last-modified",
  "location",
  "retry-after",
  "x-trace-id",
] as const;

export function getBackendApiBaseUrl() {
  const candidates = [
    process.env.BACKEND_INTERNAL_URL,
    process.env.BACKEND_API_URL,
    process.env.NEXT_PUBLIC_API_URL,
  ];
  for (const candidate of candidates) {
    const trimmed = candidate?.trim();
    if (trimmed && /^https?:\/\//i.test(trimmed)) {
      return trimmed.replace(/\/$/, "");
    }
  }
  return "http://127.0.0.1:8000";
}

export function extractApiKeyHeaders(request: Request): Record<string, string> | null {
  const authorization = request.headers.get("authorization")?.trim();
  if (authorization && /^bearer\s+sk_/i.test(authorization)) {
    return { Authorization: authorization };
  }
  const apiKey = request.headers.get("x-api-key")?.trim();
  if (apiKey && apiKey.startsWith("sk_")) {
    return { "x-api-key": apiKey };
  }
  return null;
}

export function buildBackendUrl(path: string) {
  return `${getBackendApiBaseUrl()}${path.startsWith("/") ? path : `/${path}`}`;
}

const TRACE_ID_PATTERN = /^[A-Za-z0-9._-]{8,128}$/;

/**
 * Node/undici transport failures caused by a backend restart, a crash or a
 * deploy: the socket dies before any response exists. A few hundred
 * milliseconds of retry hides that gap for the user.
 */
const RETRYABLE_TRANSPORT_CODES = new Set([
  "UND_ERR_SOCKET",
  "UND_ERR_CLOSED",
  "UND_ERR_CONNECT_TIMEOUT",
  "ECONNRESET",
  "ECONNREFUSED",
  "EPIPE",
  "ETIMEDOUT",
]);

/** Attempts for idempotent backend calls (a POST is never replayed). */
export const DEFAULT_BACKEND_ATTEMPTS = 3;
export const BACKEND_RETRY_DELAY_MS = 300;

function errorCode(error: unknown, depth = 0): string | undefined {
  if (!error || typeof error !== "object" || depth > 5) return undefined;
  const candidate = error as { code?: unknown; cause?: unknown };
  if (typeof candidate.code === "string") return candidate.code;
  return errorCode(candidate.cause, depth + 1);
}

export function isRetryableBackendError(error: unknown) {
  const code = errorCode(error);
  return Boolean(code && RETRYABLE_TRANSPORT_CODES.has(code));
}

export function isBackendAbortError(error: unknown) {
  return (error as { name?: string } | null)?.name === "AbortError";
}

/**
 * Turns a dead backend connection into an answer the UI can show.
 *
 * The raw undici error carries the whole socket object (see the standalone
 * server log), so it is logged as one line instead of being rethrown.
 */
export function backendUnavailableResponse(error: unknown, context: string) {
  const code = errorCode(error) ?? (error instanceof Error ? error.name : "unknown");
  console.error(`[backend-proxy] ${context} failed (${code})`);
  return new Response(
    JSON.stringify({
      error: "Backend unavailable",
      detail:
        "The backend closed the connection - usually a restart or deploy. Retry in a moment.",
      code,
    }),
    {
      status: 502,
      headers: { "content-type": "application/json", "cache-control": "no-store" },
    },
  );
}

/** Which app made the request. The backend evaluates feature flags per platform. */
export const CLIENT_HEADER = "x-supoclip-client";

/**
 * Headers every backend call carries from the incoming request:
 *
 * - `x-trace-id` (set per request in `lib/trace-fetch.ts`) so backend logs and
 *   PostHog errors share an id. Outside a request, or when the header is
 *   missing or malformed, a fresh id is used.
 * - `x-supoclip-client: ios` when the iOS app sent it, so feature flags are
 *   evaluated for iOS. Anything else is web, and isn't forwarded.
 */
export async function backendTraceHeaders(): Promise<Record<string, string>> {
  let trace: string | null = null;
  let client: string | null = null;
  try {
    const { headers } = await import("next/headers");
    const incoming = await headers();
    trace = incoming.get("x-trace-id");
    client = incoming.get(CLIENT_HEADER);
  } catch {
    // Not inside a request scope (scripts, tests).
  }
  return {
    "x-trace-id": trace && TRACE_ID_PATTERN.test(trace) ? trace : randomUUID(),
    ...(client?.trim().toLowerCase() === "ios" ? { [CLIENT_HEADER]: "ios" } : {}),
  };
}

/** Anything slower than this shows up in frontend.log, so a laggy page has a name. */
const SLOW_BACKEND_CALL_MS = 3000;

/** One line per slow upstream call: which endpoint, how long, and what it answered. */
function logSlowBackendCall(method: string, path: string, durationMs: number, status: number) {
  if (durationMs < SLOW_BACKEND_CALL_MS) return;
  console.warn(`[backend-proxy] slow ${method} ${path} took ${durationMs}ms (HTTP ${status})`);
}

export async function fetchBackend(
  path: string,
  init: RequestInit & {
    userId?: string;
    /** A team id, `null` for the personal workspace, or omit for the caller's active workspace (the cookie, checked against their memberships). */
    teamId?: string | null;
    extraHeaders?: HeadersInit;
    /** Total attempts for idempotent requests; ignored for unsafe methods. */
    attempts?: number;
  } = {},
) {
  const { userId, teamId, extraHeaders, headers, attempts, ...rest } = init;
  const resolvedTeamId = userId
    ? teamId === undefined
      ? await getVerifiedActiveTeamId(userId)
      : teamId
    : null;

  const requestInit: RequestInit = {
    redirect: "manual",
    ...rest,
    headers: {
      ...(await backendTraceHeaders()),
      ...(userId ? buildBackendAuthHeaders(userId, resolvedTeamId) : {}),
      ...(headers ?? {}),
      ...(extraHeaders ?? {}),
    },
  };
  const url = buildBackendUrl(path);
  const method = (rest.method ?? "GET").toUpperCase();
  const idempotent = method === "GET" || method === "HEAD";
  const maxAttempts = idempotent
    ? Math.max(1, attempts ?? DEFAULT_BACKEND_ATTEMPTS)
    : 1;

  let lastError: unknown;
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    const startedAt = Date.now();
    try {
      const response = await fetch(url, requestInit);
      logSlowBackendCall(method, path, Date.now() - startedAt, response.status);
      return response;
    } catch (error) {
      lastError = error;
      if (attempt >= maxAttempts || !isRetryableBackendError(error)) break;
      await new Promise((resolve) =>
        setTimeout(resolve, BACKEND_RETRY_DELAY_MS * attempt),
      );
    }
  }
  throw lastError;
}

/**
 * `fetchBackend` that never throws for a dead backend: callers proxy the
 * returned 502 like any other backend answer.
 */
export async function fetchBackendOrError(
  path: string,
  init: Parameters<typeof fetchBackend>[1] = {},
) {
  try {
    return await fetchBackend(path, init);
  } catch (error) {
    // The browser left; there is nobody to answer.
    if (isBackendAbortError(error)) throw error;
    return backendUnavailableResponse(error, `${init.method ?? "GET"} ${path}`);
  }
}

/**
 * Ends a proxied download cleanly when the backend dies mid-transfer.
 *
 * A restart during a 28 MB clip download closes the upstream socket halfway
 * through; rethrowing that leaves the whole undici socket object in the log.
 * Ending the response instead is what players already handle - they re-request
 * the missing byte range. JSON answers are left alone so a broken body stays a
 * visible error rather than looking like a short, valid payload.
 */
function endStreamOnUpstreamError(body: ReadableStream<Uint8Array> | null) {
  if (!body) return body;
  const reader = body.getReader();
  return new ReadableStream<Uint8Array>({
    async pull(controller) {
      try {
        const { done, value } = await reader.read();
        if (done) controller.close();
        else controller.enqueue(value);
      } catch (error) {
        console.error(
          `[backend-proxy] upstream transfer ended early (${errorCode(error) ?? "unknown"})`,
        );
        try {
          controller.close();
        } catch {
          // The consumer already closed the stream.
        }
      }
    },
    cancel(reason) {
      return reader.cancel(reason);
    },
  });
}

export function createProxyResponse(
  upstream: Response,
  forwardedHeaders: readonly string[] = DEFAULT_FORWARDED_HEADERS,
) {
  const responseHeaders = new Headers();
  for (const headerName of forwardedHeaders) {
    const value = upstream.headers.get(headerName);
    if (value) {
      responseHeaders.set(headerName, value);
    }
  }

  const contentType = upstream.headers.get("content-type") ?? "";
  return new Response(
    contentType.includes("json")
      ? upstream.body
      : endStreamOnUpstreamError(upstream.body),
    { status: upstream.status, headers: responseHeaders },
  );
}

export async function createTextProxyResponse(
  upstream: Response,
  contentTypeFallback = "application/json",
) {
  const body = await upstream.text();
  return new Response(body, {
    status: upstream.status,
    headers: {
      "Content-Type": upstream.headers.get("content-type") || contentTypeFallback,
      ...(upstream.headers.get("x-trace-id")
        ? { "x-trace-id": upstream.headers.get("x-trace-id") as string }
        : {}),
    },
  });
}
