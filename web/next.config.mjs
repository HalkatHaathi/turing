// `npm run build` exports plain files that the Python server serves; `npm run dev` proxies the API to it.
const build = process.env.NODE_ENV === "production";
export default {
  ...(build ? { output: "export" } : {
    async rewrites() { return [{ source: "/api/:path*", destination: "http://127.0.0.1:8080/api/:path*" }]; },
  }),
};
