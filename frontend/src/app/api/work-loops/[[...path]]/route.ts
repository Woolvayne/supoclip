import { NextResponse } from "next/server";

import {
  createTextProxyResponse,
  extractApiKeyHeaders,
  fetchBackendOrError,
} from "@/server/backend-api";
import { getServerSession } from "@/server/session";

const SAFE_PATH_SEGMENT = /^[A-Za-z0-9_-]+$/;

async function proxy(
  request: Request,
  { params }: { params: Promise<{ path?: string[] }> },
) {
  const apiKeyHeaders = extractApiKeyHeaders(request);
  const session = apiKeyHeaders ? null : await getServerSession();
  if (!apiKeyHeaders && !session?.user?.id) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const { path = [] } = await params;
  if (path.some((segment) => !SAFE_PATH_SEGMENT.test(segment))) {
    return NextResponse.json({ detail: "Not found" }, { status: 404 });
  }

  const incomingUrl = new URL(request.url);
  const basePath = path.length > 0 ? `/work-loops/${path.join("/")}` : "/work-loops";
  const target = `${basePath}${incomingUrl.search}`;
  const body =
    request.method === "GET" || request.method === "HEAD" ? undefined : await request.text();

  const upstream = await fetchBackendOrError(target, {
    method: request.method,
    ...(session?.user?.id ? { userId: session.user.id } : {}),
    extraHeaders: {
      ...(body ? { "Content-Type": request.headers.get("content-type") || "application/json" } : {}),
      ...(apiKeyHeaders ?? {}),
    },
    body,
    cache: "no-store",
  });

  return createTextProxyResponse(upstream);
}

export async function GET(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxy(request, context);
}

export async function POST(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxy(request, context);
}

export async function PATCH(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxy(request, context);
}

export async function DELETE(request: Request, context: { params: Promise<{ path?: string[] }> }) {
  return proxy(request, context);
}
