/** @type {import('next').NextConfig} */
// Static export: `npm run build` writes the whole app to web/out, which backend/main.py serves at "/".
const nextConfig = {
  reactStrictMode: false,
  output: "export",
  trailingSlash: false,
};
export default nextConfig;
