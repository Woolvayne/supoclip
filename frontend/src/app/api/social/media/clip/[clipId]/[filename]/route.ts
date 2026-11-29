import {
  createProxyResponse,
  DEFAULT_FORWARDED_HEADERS,
  fetchBackend,
} from "@/server/backend-api";

const SAFE_ID = /^[A-Za-z0-9_-]{8,64}$/;
const SAFE_FILENAME = /^[A-Fa-f0-9]{32}(?:\.mp4)?$/;

const MEDIA_FORWARDED_HEADERS = [
  ...DEFAULT_FORWARDED_HEADERS,
  "access-control-allow-origin",
  "access-control-allow-methods",
  "access-control-expose-headers",
] as const;

async function proxyClipMedia(
  request: Request,
  method: "GET" | "HEAD",
  clipId: string,
  filename: string,
): Promise<Response> {
  if (!SAFE_ID.test(clipId) || !SAFE_FILENAME.test(filename)) {
    return Response.json({ detail: "Media not found" }, { status: 404 });
  }

  const upstream = await fetchBackend(
    `/social/media/clip/${encodeURIComponent(clipId)}/${encodeURIComponent(filename)}`,
    {
      method,
      extraHeaders: {
        ...(request.headers.get("range")
          ? { Range: request.headers.get("range") as string }
          : {}),
        ...(request.headers.get("if-range")
          ? { "If-Range": request.headers.get("if-range") as string }
          : {}),
      },
      cache: "no-store",
    },
  );

  if (method === "HEAD") {
    const proxied = createProxyResponse(upstream, MEDIA_FORWARDED_HEADERS);
    await proxied.body?.cancel().catch(() => undefined);
    return new Response(null, {
      status: proxied.status,
      headers: proxied.headers,
    });
  }
  return createProxyResponse(upstream, MEDIA_FORWARDED_HEADERS);
}

export async function GET(
  request: Request,
  { params }: { params: Promise<{ clipId: string; filename: string }> },
) {
  const { clipId, filename } = await params;
  return proxyClipMedia(request, "GET", clipId, filename);
}

export async function HEAD(
  request: Request,
  { params }: { params: Promise<{ clipId: string; filename: string }> },
) {
  const { clipId, filename } = await params;
  return proxyClipMedia(request, "HEAD", clipId, filename);
}
