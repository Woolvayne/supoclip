import { NextResponse } from "next/server";

import { backendTraceHeaders, getBackendApiBaseUrl } from "@/server/backend-api";

export const dynamic = "force-dynamic";

const BLOCKED_FIRST_SEGMENTS = new Set(["internal"]);
const ALLOWED_INCOMING_HEADERS = [
  "accept",
  "accept-encoding",
  "accept-language",
  "authorization",
  "content-length",
  "content-type",
  "idempotency-key",
  "range",
  "user-agent",
  "x-api-key",
] as const;

const CORS_HEADERS: Record<string, string> = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS",
  "Access-Control-Allow-Headers":
    "Authorization, Content-Type, Idempotency-Key, X-API-Key, x-api-key, x-trace-id",
  "Access-Control-Expose-Headers": "Content-Disposition, Content-Range, x-trace-id",
};

async function proxyV1(
  request: Request,
  { params }: { params: Promise<{ path?: string[] }> },
) {
  const { path = [] } = await params;
  if (
    path.some((segment) => !segment || segment === "." || segment === "..") ||
    (path.length > 0 && BLOCKED_FIRST_SEGMENTS.has(path[0].toLowerCase()))
  ) {
    return NextResponse.json({ detail: "Not found" }, { status: 404, headers: CORS_HEADERS });
  }

  const incomingUrl = new URL(request.url);
  const upstreamPath = path.length > 0 ? `/${path.join("/")}` : "/";
  const targetUrl = `${getBackendApiBaseUrl()}${upstreamPath}${incomingUrl.search}`;

  const forwardedHeaders = new Headers(await backendTraceHeaders());
  for (const headerName of ALLOWED_INCOMING_HEADERS) {
    const val = request.headers.get(headerName);
    if (val) {
      forwardedHeaders.set(headerName, val);
    }
  }

  const forwardedHost =
    request.headers.get("x-forwarded-host") || request.headers.get("host") || incomingUrl.host;
  const forwardedProto =
    request.headers.get("x-forwarded-proto") || incomingUrl.protocol.replace(":", "") || "https";
  if (forwardedHost) forwardedHeaders.set("x-forwarded-host", forwardedHost);
  if (forwardedProto) forwardedHeaders.set("x-forwarded-proto", forwardedProto);
  forwardedHeaders.set("x-forwarded-prefix", "/api/v1");

  const hasBody = request.method !== "GET" && request.method !== "HEAD";

  let upstream: Response;
  try {
    upstream = await fetch(targetUrl, {
      method: request.method,
      headers: forwardedHeaders,
      body: hasBody ? request.body : undefined,
      // @ts-expect-error Node.js undici streaming body support
      duplex: hasBody ? "half" : undefined,
      redirect: "manual",
      cache: "no-store",
    });
  } catch {
    return NextResponse.json(
      { detail: "SupoClip backend API is unreachable." },
      { status: 502, headers: CORS_HEADERS },
    );
  }

  const responseHeaders = new Headers(CORS_HEADERS);
  upstream.headers.forEach((value, key) => {
    const lower = key.toLowerCase();
    if (lower === "transfer-encoding" || lower === "connection") return;
    responseHeaders.set(key, value);
  });

  return new Response(upstream.body, {
    status: upstream.status,
    headers: responseHeaders,
  });
}

export async function OPTIONS() {
  return new Response(null, { status: 204, headers: CORS_HEADERS });
}

export async function GET(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyV1(request, context);
}

export async function HEAD(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyV1(request, context);
}

export async function POST(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyV1(request, context);
}

export async function PUT(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyV1(request, context);
}

export async function PATCH(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyV1(request, context);
}

export async function DELETE(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyV1(request, context);
}
