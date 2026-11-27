/* Local preview host: serve only the fixture and its three frontend assets. */
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const root = path.resolve(__dirname, "../../custom_components/vigicam/frontend");
const routes = new Map([
  ["/legacy-card.js", [path.join(__dirname, "legacy-card.js"), "text/javascript; charset=utf-8"]],
  ["/vigicam-player-base.js", [path.join(root, "vigicam-player-base.js"), "text/javascript; charset=utf-8"]],
  ["/review", [path.join(__dirname, "review.html"), "text/html; charset=utf-8"]],
  ["/vigicam-review.js", [path.join(root, "vigicam-review.js"), "text/javascript; charset=utf-8"]],
  ["/", [path.join(__dirname, "preview.html"), "text/html; charset=utf-8"]],
  ["/vigicam-recordings.js", [path.join(root, "vigicam-recordings.js"), "text/javascript; charset=utf-8"]],
  ["/vendor/mpegts-1.8.0.js", [path.join(root, "vendor/mpegts-1.8.0.js"), "text/javascript; charset=utf-8"]],
]);

function createPreviewServer() {
  return http.createServer((request, response) => {
    const route = routes.get(new URL(request.url, "http://localhost").pathname);
    if (!route || !["GET", "HEAD"].includes(request.method)) {
      response.writeHead(404).end();
      return;
    }
    response.writeHead(200, {"Content-Type": route[1], "Cache-Control": "no-store"});
    response.end(request.method === "HEAD" ? undefined : fs.readFileSync(route[0]));
  });
}

module.exports = {createPreviewServer};
if (require.main === module) {
  const server = createPreviewServer();
  server.on("error", error => { console.error(`Preview could not start: ${error.message}`); process.exitCode = 1; });
  server.listen(8765, "127.0.0.1", () => console.log("Offline preview: http://127.0.0.1:8765/ (Ctrl+C to stop)"));
}
