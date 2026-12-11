import type { NextConfig } from "next";

// Tolerate a bare host (e.g. "api.onrender.com") and a trailing slash in API_PROXY_URL.
const rawProxyUrl = (process.env.API_PROXY_URL ?? "http://localhost:8000").trim().replace(/\/+$/, "");
const apiProxyUrl = /^https?:\/\//.test(rawProxyUrl) ? rawProxyUrl : `https://${rawProxyUrl}`;

const nextConfig: NextConfig = {
  async rewrites() {
    return [
      { source: "/api/v1/:path*", destination: `${apiProxyUrl}/api/v1/:path*` },
      { source: "/docs", destination: `${apiProxyUrl}/docs` },
      { source: "/openapi.json", destination: `${apiProxyUrl}/openapi.json` },
    ];
  },
};

export default nextConfig;
