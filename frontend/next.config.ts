import type { NextConfig } from "next";

function resolveApiProxyTarget(): string | null {
  const raw = process.env.API_PROXY_TARGET?.trim();
  if (!raw) {
    return null;
  }

  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error("Invalid API_PROXY_TARGET: must be a valid absolute http:// or https:// URL.");
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(
      `Invalid API_PROXY_TARGET protocol '${parsed.protocol}': only http: and https: are allowed.`
    );
  }

  if (parsed.username || parsed.password) {
    throw new Error("Invalid API_PROXY_TARGET: embedded URL credentials are not allowed.");
  }

  if (parsed.search || parsed.hash) {
    throw new Error("Invalid API_PROXY_TARGET: query strings and hash fragments are not allowed.");
  }

  return parsed.toString().replace(/\/+$/, "");
}

const nextConfig: NextConfig = {
  output: "standalone",
  reactStrictMode: true,
  async rewrites() {
    const target = resolveApiProxyTarget();
    if (!target) {
      return [];
    }

    return [
      {
        source: "/api/v1/:path*",
        destination: `${target}/api/v1/:path*`,
      },
      {
        source: "/health",
        destination: `${target}/health`,
      },
      {
        source: "/docs",
        destination: `${target}/docs`,
      },
      {
        source: "/openapi.json",
        destination: `${target}/openapi.json`,
      },
    ];
  },
};

export default nextConfig;
