import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  experimental: {
    optimizePackageImports: ["lucide-react"],
  },
  async rewrites() {
    if (process.env.NODE_ENV === "production") {
      return [];
    }

    const backend = (process.env.BACKEND_URL ?? "http://127.0.0.1:8000").replace(
      /\/$/,
      "",
    );

    return {
      beforeFiles: [],
      afterFiles: [
        { source: "/api/:path*", destination: `${backend}/api/:path*` },
        { source: "/ws/:path*", destination: `${backend}/ws/:path*` },
      ],
      fallback: [],
    };
  },
};

export default nextConfig;
