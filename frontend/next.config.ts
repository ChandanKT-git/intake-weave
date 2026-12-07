import type { NextConfig } from "next";

const apiOrigin = (process.env.INTAKE_API_ORIGIN ?? "http://127.0.0.1:8000").replace(/\/+$/, "");

const nextConfig: NextConfig = {
  experimental: { proxyClientMaxBodySize: "410mb" },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${apiOrigin}/api/:path*` }];
  },
};

export default nextConfig;
