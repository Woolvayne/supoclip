import {
  createProxyResponse,
  DEFAULT_FORWARDED_HEADERS,
  fetchBackend,
} from "@/server/backend-api";

const SAFE_TOKEN = /^[A-Za-z0-9_-]{16,64}$/;
const MEDIA_FORWARDED_HEADERS = [
  ...DEFAULT_FORWARDED_HEADERS,
  "access-control-allow-origin",
  "access-control-allow-methods",
  "access-control-expose-headers",
] as const;

async function proxyMedia(
  request: Request,
  method: "GET" | "HEAD",
  token: string,
): Promise<Response> {
  const isProbe = token.toLowerCase() === "probe.mp4";
  const hasMp4Suffix = /\.mp4$/i.test(token);
  const cleanToken = token.replace(/\.mp4$/i, "");
  if (!isProbe && !SAFE_TOKEN.test(cleanToken)) {
    return Response.json({ detail: "Media not found" }, { status: 404 });
  }

  const backendToken = isProbe
    ? "probe.mp4"
    : hasMp4Suffix
      ? `${cleanToken}.mp4`
      : cleanToken;

  const upstream = await fetchBackend(`/social/media/${backendToken}`, {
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
  });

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
  { params }: { params: Promise<{ token: string }> },
) {
  const { token } = await params;
  return proxyMedia(request, "GET", token);
}

export async function HEAD(
  request: Request,
  { params }: { params: Promise<{ token: string }> },
) {
  const { token } = await params;
  return proxyMedia(request, "HEAD", token);
}
