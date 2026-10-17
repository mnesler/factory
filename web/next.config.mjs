/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "export",
  trailingSlash: true,
  images: { unoptimized: true },
  // During `next dev`, proxy the API to a running daemon.
  ...(process.env.NODE_ENV === "development" && {
    async rewrites() {
      return [{ source: "/api/:path*", destination: `${process.env.FACTORY_API ?? "http://127.0.0.1:8765"}/api/:path*` }];
    },
  }),
};
export default nextConfig;
