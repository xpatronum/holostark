"""HoloStar dashboard. The HTTP API reads exclusively from RethinkDB."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from urllib.parse import parse_qs, urlsplit

from . import store

HERE = Path(__file__).resolve().parent
ASSETS = {"/": ("index.html", "text/html"), "/board.js": ("board.js", "text/javascript"),
          "/art.js": ("art.js", "text/javascript"),
          "/board.css": ("board.css", "text/css"), "/mark.svg": ("mark.svg", "image/svg+xml")}


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, mime="text/plain", body=b""):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        port = self.server.server_port
        host = self.headers.get("Host", "").lower()
        if (host not in {f"localhost:{port}", f"127.0.0.1:{port}"} or
                self.headers.get("Origin", "http://" + host) != "http://" + host or
                self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin")
                and self.headers.get("Sec-Fetch-Mode") != "navigate"):
            return self.respond(403)
        url = urlsplit(self.path)
        if url.path in ASSETS:
            filename, mime = ASSETS[url.path]
            return self.respond(200, mime, (HERE / filename).read_bytes())
        if url.path != "/api/board":
            return self.respond(404)
        selected = parse_qs(url.query).get("project", [None])[0]
        try:
            result = store.board(selected)
        except store.STORE_ERRORS as err:
            self.log_error("RethinkDB unavailable: %s", type(err).__name__)
            return self.respond(503, "application/json", b'{"error":"metadata_unavailable"}')
        self.respond(200, "application/json", json.dumps(result, ensure_ascii=False).encode())

    do_HEAD = do_GET

    def log_request(self, *args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8094)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        threading.Thread(target=store.collect, daemon=True).start()
        print(f"HoloStar: http://localhost:{server.server_port}", flush=True)
        server.serve_forever()
