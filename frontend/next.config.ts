import type { NextConfig } from "next";

const apiProxyUrl = process.env.API_PROXY_URL ?? "http://localhost:8000";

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
