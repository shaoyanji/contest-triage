import type { NextConfig } from "next";

// Every page is per-org and authenticated, so nothing here is prerendered or
// cached; data is fetched per request from the API.
const nextConfig: NextConfig = {
  output: "standalone",
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
