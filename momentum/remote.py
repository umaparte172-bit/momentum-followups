"""The password-protected way in to a server from anywhere: the whole dashboard and the Autopilot page.

Behind the password, the dashboard is passed through to the tool's own local server unchanged (with its own session
token, so it works exactly as on a Mac), and the Autopilot page is served here. The extension's /bridge/ address is
never reachable from outside. It is meant to sit behind HTTPS (the cloud setup puts Caddy in front of it)."""
import http.client
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlparse

from .autopilot import check_password
from .service import short_error

SESSION_HOURS = 12


def autopilot_api(app, action, data):
    """One Autopilot action from the page. Raises ValueError for anything the page should show as a message."""
    pilot, host = app.autopilot, getattr(app, "browser_host", None)
    if action == "state":
        return {**pilot.snapshot(), "host": host.status() if host else None}
    if action == "save":
        return {"settings": pilot.save(data.get("settings"))}
    if action == "pause":
        return pilot.pause(data.get("on") is True)
    if action == "run-now":
        return pilot.run_now()
    if action == "probe":
        return pilot.probe(data.get("lead_id"), data.get("fill_type") or "")
    if action == "test-lead":
        return pilot.test_lead(data.get("lead_id"), data.get("confirmation"))
    if action == "release-held":
        return pilot.release_held()
    if action == "refresh-choices":
        return {"choices": pilot.refresh_choices()}
    if action.startswith("browser/"):
        if not host:
            raise ValueError("No always-on browser is running here. Start the tool with --always-on.")
        what = action.split("/", 1)[1]
        if what == "click":
            return {"ok": host.click(data.get("x"), data.get("y"))}
        if what == "type":
            return {"ok": host.type(data.get("text"))}
        if what == "key":
            return {"ok": host.key(data.get("key"))}
        if what == "home":
            return {"ok": host.home()}
    raise KeyError(action)


def reply(handler, value, status=200, content_type="application/json", extra=()):
    data = value if isinstance(value, bytes) else value.encode("utf-8") if isinstance(value, str) else json.dumps(value).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'")
    for name, value_ in extra:
        handler.send_header(name, value_)
    handler.end_headers()
    handler.wfile.write(data)


def serve_asset(handler, path):
    assets = {
        "/assets/bootstrap-icons.min.css": ("assets/bootstrap-icons.min.css", "text/css; charset=utf-8"),
        "/assets/fonts/bootstrap-icons.woff2": ("assets/fonts/bootstrap-icons.woff2", "font/woff2"),
        "/assets/fonts/bootstrap-icons.woff": ("assets/fonts/bootstrap-icons.woff", "font/woff"),
        "/assets/bootstrap.min.css": ("assets/bootstrap.min.css", "text/css; charset=utf-8"),
        "/assets/bootstrap.bundle.min.js": ("assets/bootstrap.bundle.min.js", "text/javascript; charset=utf-8"),
        "/logo.svg": ("logo.svg", "image/svg+xml"),
    }
    if path not in assets:
        return False
    name, kind = assets[path]
    reply(handler, files("momentum").joinpath(name).read_bytes(), content_type=kind)
    return True


LOGIN_PAGE = """<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Momentum Autopilot - sign in</title><link rel=stylesheet href=/assets/bootstrap.min.css></head>
<body class="bg-light d-flex align-items-center" style="min-height:100vh"><main class="container" style="max-width:380px">
<form method=post action=/login class="card card-body shadow-sm"><h1 class="h5 mb-3">Momentum Autopilot</h1>
<label class=form-label for=p>Password</label><input class="form-control mb-3" id=p name=password type=password autocomplete=current-password autofocus required>
<button class="btn btn-primary w-100">Sign in</button>__ERROR__</form></main>
<script>document.forms[0].action = '/login' + (new URLSearchParams(location.search).get('next') === 'autopilot' ? '?next=autopilot' : '') + location.hash;</script></body></html>"""


PASSED_HEADERS = ("Content-Type", "Content-Disposition", "Cache-Control")


def create_remote_server(app, port=8766, bind="127.0.0.1", secure_cookie=True, local_port=None):
    if not local_port:
        raise ValueError("The password-protected page passes the dashboard through: give the tool's own port")
    sessions, attempts, lock = {}, [], threading.Lock()

    def to_dashboard(handler, method, path, body=b""):
        """The dashboard, from the tool's own local server: requests arrive there exactly as from a browser on that computer."""
        if not local_port:
            return reply(handler, {"error": "Not found"}, 404)
        local = f"127.0.0.1:{local_port}"
        headers = {"Host": local}
        if method == "POST":
            headers.update({"Origin": "http://" + local, "Content-Type": handler.headers.get("Content-Type", "application/json"),
                            "X-Session-Token": handler.headers.get("X-Session-Token", ""), "X-Tab-Id": handler.headers.get("X-Tab-Id", ""),
                            "Content-Length": str(len(body))})
        connection = http.client.HTTPConnection("127.0.0.1", local_port, timeout=900)  # a report load can take minutes
        try:
            connection.request(method, path, body=body if method == "POST" else None, headers=headers)
            answer = connection.getresponse()
            data = answer.read()
            extra = [(k, answer.getheader(k)) for k in PASSED_HEADERS[1:] if answer.getheader(k)]
            return reply(handler, data, answer.status, answer.getheader("Content-Type") or "application/octet-stream", extra)
        except OSError as exc:
            return reply(handler, {"error": "The tool is not answering: " + str(exc)[:200]}, 502)
        finally:
            connection.close()

    def session_of(handler):
        cookie = handler.headers.get("Cookie", "")
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "momentum_session":
                with lock:
                    expiry = sessions.get(value)
                    if expiry and expiry > time.time():
                        return value
                    sessions.pop(value, None)
        return None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlparse(self.path).path
            if serve_asset(self, path):
                return
            if path == "/login":
                return reply(self, LOGIN_PAGE.replace("__ERROR__", ""), content_type="text/html; charset=utf-8")
            if not session_of(self):
                autopilot = path == "/autopilot" or "view=autopilot" in (urlparse(self.path).query or "")
                return reply(self, b"", 303, extra=[("Location", "/login" + ("?next=autopilot" if autopilot else ""))])
            if path == "/autopilot":
                return reply(self, b"", 303, extra=[("Location", "/?view=autopilot")])  # a tab of the dashboard
            if path == "/api/autopilot/screen":
                host = getattr(app, "browser_host", None)
                try:
                    if not host:
                        raise ValueError("No always-on browser is running here")
                    return reply(self, host.screen(), content_type="image/jpeg")
                except ValueError as exc:
                    return reply(self, {"error": str(exc)}, 503)
            if path.startswith("/bridge/"):
                return reply(self, {"error": "Not found"}, 404)
            return to_dashboard(self, "GET", self.path)

        def do_POST(self):
            path = urlparse(self.path).path
            size = int(self.headers.get("Content-Length", "0") or 0)
            if not 0 <= size <= 200000:
                return reply(self, {"error": "Invalid request size"}, 400)
            body = self.rfile.read(size) if size else b""
            if path == "/login":
                path = "/login"
                with lock:
                    now = time.time()
                    attempts[:] = [t for t in attempts if now - t < 60]
                    if len(attempts) >= 5:
                        return reply(self, LOGIN_PAGE.replace("__ERROR__", "<p class='text-danger mt-3 mb-0'>Too many tries. Wait a minute.</p>"), 429, "text/html; charset=utf-8")
                    attempts.append(now)
                password = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0]
                stored = app.autopilot.settings["remote"].get("password_hash")
                if not stored or not check_password(password, stored):
                    time.sleep(1)
                    return reply(self, LOGIN_PAGE.replace("__ERROR__", "<p class='text-danger mt-3 mb-0'>Wrong password.</p>"), 401, "text/html; charset=utf-8")
                token = secrets.token_urlsafe(32)
                with lock:
                    sessions[token] = time.time() + SESSION_HOURS * 3600
                flags = "; Secure" if secure_cookie else ""
                target = "/?view=autopilot" if "next=autopilot" in (urlparse(self.path).query or "") else "/"
                return reply(self, b"", 303, extra=[("Location", target), ("Set-Cookie", f"momentum_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_HOURS * 3600}{flags}")])
            if path == "/logout":
                token = session_of(self)
                with lock:
                    sessions.pop(token, None)
                return reply(self, b"", 303, extra=[("Location", "/login"), ("Set-Cookie", "momentum_session=; Max-Age=0; Path=/")])
            # Same-site cookie plus a header a plain form cannot send: no other site can act through this page.
            if not session_of(self) or (self.headers.get("X-Requested-With") != "momentum" and not self.headers.get("X-Session-Token")):
                return reply(self, {"error": "Signed out of the Autopilot page. Reload and sign in again."}, 403)
            if path.startswith("/api/") and not path.startswith("/api/autopilot/"):
                # The dashboard's own actions: its session token (in the page, behind the password) is checked there.
                if not self.headers.get("X-Session-Token"):
                    return reply(self, {"error": "Reload this page."}, 403)
                return to_dashboard(self, "POST", self.path, body)
            if not path.startswith("/api/autopilot/"):
                return reply(self, {"error": "Not found"}, 404)
            try:
                data = json.loads(body or b"{}")
                if not isinstance(data, dict):
                    raise ValueError("Request must be an object")
                return reply(self, autopilot_api(app, path[len("/api/autopilot/"):], data))
            except KeyError:
                return reply(self, {"error": "Not found"}, 404)
            except (ValueError, TypeError) as exc:
                return reply(self, {"error": str(exc)}, 400)
            except Exception as exc:
                return reply(self, {"error": short_error(exc)}, 500)

    return ThreadingHTTPServer((bind, port), Handler)
