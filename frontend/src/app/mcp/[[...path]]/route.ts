import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

function getMcpInternalBaseUrl() {
  const configured = process.env.MCP_INTERNAL_URL?.trim();
  if (configured && /^https?:\/\//i.test(configured)) {
    return configured.replace(/\/$/, "");
  }
  return "http://127.0.0.1:9100";
}

const FORWARDED_REQUEST_HEADERS = [
  "accept",
  "authorization",
  "content-type",
  "last-event-id",
  "mcp-protocol-version",
  "mcp-session-id",
  "user-agent",
  "x-api-key",
] as const;

const CORS_HEADERS: Record<string, string> = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, DELETE, HEAD, OPTIONS",
  "Access-Control-Allow-Headers":
    "Accept, Authorization, Content-Type, Last-Event-ID, Mcp-Protocol-Version, Mcp-Session-Id, X-API-Key, x-api-key",
  "Access-Control-Expose-Headers": "Mcp-Session-Id, WWW-Authenticate",
};

async function proxyMcp(
  request: Request,
  { params }: { params: Promise<{ path?: string[] }> },
) {
  const { path = [] } = await params;
  if (path.some((segment) => !segment || segment === "." || segment === "..")) {
    return NextResponse.json({ error: "not_found" }, { status: 404, headers: CORS_HEADERS });
  }

  const incomingUrl = new URL(request.url);
  const subPath = path.length > 0 ? `/mcp/${path.join("/")}` : "/mcp";
  const targetUrl = `${getMcpInternalBaseUrl()}${subPath}${incomingUrl.search}`;

  const headers = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  const forwardedHost =
    request.headers.get("x-forwarded-host") || request.headers.get("host") || incomingUrl.host;
  const forwardedProto =
    request.headers.get("x-forwarded-proto") || incomingUrl.protocol.replace(":", "") || "https";
  if (forwardedHost) headers.set("x-forwarded-host", forwardedHost);
  if (forwardedProto) headers.set("x-forwarded-proto", forwardedProto);

  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  let upstream: Response;
  try {
    upstream = await fetch(targetUrl, {
      method: request.method,
      headers,
      body: hasBody ? request.body : undefined,
      // @ts-expect-error Node.js undici streaming body support
      duplex: hasBody ? "half" : undefined,
      redirect: "manual",
      cache: "no-store",
    });
  } catch {
    return NextResponse.json(
      {
        error: "mcp_unavailable",
        error_description: "SupoClip MCP server is starting or unreachable.",
      },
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
  return proxyMcp(request, context);
}

export async function HEAD(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyMcp(request, context);
}

export async function POST(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyMcp(request, context);
}

export async function DELETE(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxyMcp(request, context);
}
