import { NextResponse } from "next/server";

import {
  createProxyResponse,
  createTextProxyResponse,
  extractApiKeyHeaders,
  fetchBackend,
} from "@/server/backend-api";
import { getServerSession } from "@/server/session";

export async function GET(request: Request) {
  const apiKeyHeaders = extractApiKeyHeaders(request);
  const session = apiKeyHeaders ? null : await getServerSession();
  if (!apiKeyHeaders && !session?.user?.id) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const incomingUrl = new URL(request.url);
  const upstream = await fetchBackend(`/tasks/${incomingUrl.search}`, {
    method: "GET",
    ...(session?.user?.id ? { userId: session.user.id } : {}),
    ...(apiKeyHeaders ? { extraHeaders: apiKeyHeaders } : {}),
    cache: "no-store",
  });

  return createProxyResponse(upstream);
}

export async function POST(request: Request) {
  const apiKeyHeaders = extractApiKeyHeaders(request);
  const session = apiKeyHeaders ? null : await getServerSession();
  if (!apiKeyHeaders && !session?.user?.id) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const body = await request.text();
  const idempotencyKey = request.headers.get("idempotency-key")?.trim();
  const upstream = await fetchBackend("/tasks/", {
    method: "POST",
    ...(session?.user?.id ? { userId: session.user.id } : {}),
    extraHeaders: {
      "Content-Type": request.headers.get("content-type") || "application/json",
      ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
      ...(apiKeyHeaders ?? {}),
    },
    body: body || "{}",
    cache: "no-store",
  });

  return createTextProxyResponse(upstream);
}
