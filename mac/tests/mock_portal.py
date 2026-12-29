#!/usr/bin/env python3
"""Mock captive portal used by the NITC WiFi integration tests.

Stdlib only.  Listens on 127.0.0.1:18080 by default (override with --port or a
positional port argument).  All scenario state is process global and guarded by
a lock.  POST/GET /reset clears all state; /reset?scenario=<name> clears one.
"""
import argparse
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

USERNAME = "nitcuser"
PASSWORD = "S3cret!& pass"

SCENARIOS = (
    "pfsense",
    "cookie",
    "js",
    "interstitial",
    "sophos",
    "fallback",
    "fail",
    "online",
    "pfsense_logout",
    "referer",
    "fortigate",
)

LOCK = threading.Lock()
AUTH = {name: False for name in SCENARIOS}
COOKIES = set()
COOKIE_SEQ = [0]
LOGOUT_POSTS = [0]
REFERER_VALUE = [""]
EXPECT_HEADER = [""]


def set_authed(name, value):
    with LOCK:
        AUTH[name] = bool(value)


def is_authed(name):
    with LOCK:
        return bool(AUTH.get(name, False))


def reset_state(scenario=None):
    with LOCK:
        if scenario:
            if scenario in AUTH:
                AUTH[scenario] = False
            if scenario == "cookie":
                COOKIES.clear()
            if scenario == "pfsense_logout":
                LOGOUT_POSTS[0] = 0
                EXPECT_HEADER[0] = ""
            if scenario == "referer":
                REFERER_VALUE[0] = ""
        else:
            for name in AUTH:
                AUTH[name] = False
            COOKIES.clear()
            LOGOUT_POSTS[0] = 0
            REFERER_VALUE[0] = ""
            EXPECT_HEADER[0] = ""


def issue_cookie():
    with LOCK:
        COOKIE_SEQ[0] += 1
        token = "sess%d" % COOKIE_SEQ[0]
        COOKIES.add(token)
        return token


def cookie_valid(header):
    if not header:
        return False
    for part in header.split(";"):
        piece = part.strip()
        if piece.startswith("mock_sid="):
            token = piece[len("mock_sid="):].strip()
            with LOCK:
                return token in COOKIES
    return False


def first(values):
    if not values:
        return None
    return values[0]


def page(title, body):
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        "<title>%s</title></head><body>%s</body></html>" % (title, body)
    )


def js_redirect_page(target):
    return page(
        "Redirecting",
        "<script>location.replace(\"%s\");</script>"
        "<p>Redirecting to the login page...</p>" % target,
    )


def success_page(text):
    return page("Connected", "<h1>%s</h1><p>You are now online.</p>" % text)


def pfsense_form(action, message=""):
    error = ""
    if message:
        error = "<div class=\"error\">%s</div>" % message
    return page(
        "pfSense captive portal",
        "<h1>Welcome to the captive portal</h1>"
        + error
        + "<form method=\"post\" action=\"%s\">" % action
        + "<input type=\"hidden\" name=\"redirurl\" "
          "value=\"http://127.0.0.1:18080/pfsense/status\">"
        + "<input type=\"hidden\" name=\"zone\" value=\"hostelzone\">"
        + "<label>Username <input type=\"text\" name=\"auth_user\" value=\"\"></label>"
        + "<label>Password <input type=\"password\" name=\"auth_pass\" value=\"\"></label>"
        + "<button type=\"submit\" name=\"accept\" value=\"Login\">Login</button>"
        + "</form>",
    )


def generic_form(action, submit_name="accept", submit_value="Login"):
    return page(
        "Login",
        "<h1>Please sign in</h1>"
        + "<form method=\"post\" action=\"%s\">" % action
        + "<input type=\"hidden\" name=\"zone\" value=\"hostelzone\">"
        + "<input type=\"text\" name=\"auth_user\" value=\"\">"
        + "<input type=\"password\" name=\"auth_pass\" value=\"\">"
        + "<button type=\"submit\" name=\"%s\" value=\"%s\">%s</button>"
          % (submit_name, submit_value, submit_value)
        + "</form>",
    )


def js_portal_form(message=""):
    error = ""
    if message:
        error = "<div class=\"error\">%s</div>" % message
    return page(
        "Login",
        error
        + "<form method=\"post\" action=\"login.php\">"
        + "<input type=\"hidden\" name=\"zone\" value=\"hostelzone\">"
        + "<input type=\"text\" name=\"auth_user\" value=\"\">"
        + "<input type=\"password\" name=\"auth_pass\" value=\"\">"
        + "<input type=\"submit\" name=\"go\" value=\"Login\">"
        + "</form>",
    )


def interstitial_terms_page():
    return page(
        "Terms of use",
        "<h1>Terms of use</h1>"
        "<p>Please accept the terms to continue.</p>"
        "<form method=\"post\" action=\"/interstitial/accept.php\">"
        "<input type=\"hidden\" name=\"stage\" value=\"terms\">"
        "<label><input type=\"checkbox\" name=\"agree\" value=\"yes\" checked> "
        "I agree</label>"
        "<input type=\"submit\" name=\"continue\" value=\"Accept and continue\">"
        "</form>",
    )


def interstitial_login_form(message=""):
    error = ""
    if message:
        error = "<div class=\"error\">%s</div>" % message
    return page(
        "Campus login",
        "<h1>Sign in to the campus network</h1>"
        + error
        + "<form method=\"post\" action=\"/interstitial/login.php\">"
        + "<input type=\"hidden\" name=\"stage\" value=\"login\">"
        + "<input type=\"text\" name=\"auth_user\" value=\"\">"
        + "<input type=\"password\" name=\"auth_pass\" value=\"\">"
        + "<button type=\"submit\" name=\"accept\" value=\"Login\">Login</button>"
        + "</form>",
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _send(self, code, body=b"", content_type="text/html; charset=utf-8",
              headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        if code != 204:
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
        if headers:
            for key, value in headers:
                self.send_header(key, value)
        self.end_headers()
        if code != 204 and body:
            self.wfile.write(body)

    def _html(self, code, text, headers=None):
        self._send(code, text, "text/html; charset=utf-8", headers)

    def _redirect(self, location, headers=None):
        extra = [("Location", location)]
        if headers:
            extra.extend(headers)
        self._send(302, b"", "text/plain; charset=utf-8", extra)

    def _xml(self, text):
        self._send(200, text, "text/xml; charset=utf-8")

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            return ""
        raw = self.rfile.read(length)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("latin-1", "replace")

    def _form(self):
        return parse_qs(self._read_body(), keep_blank_values=True)

    def _not_found(self):
        self._send(404, "Not found\n", "text/plain; charset=utf-8")

    # ----- routing -------------------------------------------------------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/reset":
            scenario = first(query.get("scenario"))
            reset_state(scenario)
            self._send(200, "OK\n", "text/plain; charset=utf-8")
            return

        if path == "/pfsense" or path == "/pfsense/":
            self._redirect("/pfsense/index.php?zone=hostelzone")
            return

        if path == "/pfsense/generate_204":
            if is_authed("pfsense"):
                self._send(204)
            else:
                self._html(200, js_redirect_page(
                    "/pfsense/index.php?zone=hostelzone"))
            return

        if path == "/pfsense/index.php":
            if method == "POST":
                form = self._form()
                if (first(form.get("auth_user")) == USERNAME
                        and first(form.get("auth_pass")) == PASSWORD
                        and first(form.get("accept")) == "Login"):
                    set_authed("pfsense", True)
                    self._redirect("/pfsense/status")
                else:
                    self._html(200, pfsense_form(
                        "/pfsense/index.php?zone=hostelzone",
                        "Invalid username or password."))
            else:
                if is_authed("pfsense"):
                    self._redirect("/pfsense/status")
                else:
                    self._html(200, pfsense_form(
                        "/pfsense/index.php?zone=hostelzone"))
            return

        if path == "/pfsense/status":
            self._html(200, success_page("Signed in to the captive portal"))
            return

        if path == "/pfsense_logout/generate_204":
            if is_authed("pfsense_logout"):
                self._send(204)
            else:
                self._html(200, js_redirect_page(
                    "/pfsense_logout/index.php?zone=hostelzone"))
            return

        if path == "/pfsense_logout/stats":
            self._send(200, "logout_posts=%d\nexpect_header=%s\n"
                       % (LOGOUT_POSTS[0], EXPECT_HEADER[0]),
                       "text/plain; charset=utf-8")
            return

        if path == "/pfsense_logout/index.php":
            if method == "POST":
                form = self._form()
                if "logout" in form or "logout_id" in form:
                    with LOCK:
                        LOGOUT_POSTS[0] += 1
                    set_authed("pfsense_logout", False)
                    self._html(200, page(
                        "Logged out", "<h1>You have been logged out.</h1>"))
                    return
                if (first(form.get("auth_user")) == USERNAME
                        and first(form.get("auth_pass")) == PASSWORD
                        and first(form.get("accept")) == "Login"):
                    with LOCK:
                        EXPECT_HEADER[0] = self.headers.get("Expect", "")
                    set_authed("pfsense_logout", True)
                    # Like pfSense without an absolute redirurl: stay on the
                    # portal page and show a logout form plus an ignored JS
                    # location assignment.
                    self._html(200, page(
                        "Connected",
                        "<h1>You are now connected.</h1>"
                        "<form method=\"POST\" action=\"/pfsense_logout/index.php\">"
                        "<input type=\"hidden\" name=\"logout_id\" value=\"sess42\">"
                        "<button type=\"submit\" name=\"logout\" value=\"Logout\">Logout</button>"
                        "</form>"
                        "<script>var s = '<form method=\"POST\">"
                        "<input name=\"logout\" value=\"1\"></form>';"
                        "document.location.href=\"\";</script>"))
                else:
                    self._html(200, page(
                        "pfSense captive portal",
                        "<div class=\"error\">Invalid username or password.</div>"
                        "<form method=\"post\" action=\"/pfsense_logout/index.php?zone=hostelzone\">"
                        "<input type=\"text\" name=\"auth_user\" value=\"\">"
                        "<input type=\"password\" name=\"auth_pass\" value=\"\">"
                        "<button type=\"submit\" name=\"accept\" value=\"Login\">Login</button>"
                        "</form>"))
            else:
                self._html(200, page(
                    "pfSense captive portal",
                    "<form method=\"post\" action=\"/pfsense_logout/index.php?zone=hostelzone\">"
                    "<input type=\"text\" name=\"auth_user\" value=\"\">"
                    "<input type=\"password\" name=\"auth_pass\" value=\"\">"
                    "<button type=\"submit\" name=\"accept\" value=\"Login\">Login</button>"
                    "</form>"))
            return

        # FortiGate: one-time key in the URL, form posts to the root, and the
        # connected page holds a keepalive redirect and a logout address.
        if path == "/fortigate/generate_204":
            if is_authed("fortigate"):
                self._send(204)
            else:
                self._html(200, "<html><head><script language=\"JavaScript\">"
                           "window.location=\"http://%s/fortigate/fgtauth?0a0b1c2d\";"
                           "</script></head></html>" % self.headers.get("Host", ""))
            return

        if path == "/fortigate/fgtauth":
            self._html(200, page(
                "Firewall Authentication",
                "<h2>Authentication Required</h2>"
                "<form action=\"/fortigate/\" method=\"post\">"
                "<input type=\"hidden\" name=\"4Tredir\" value=\"http://example.com/\">"
                "<input type=\"hidden\" name=\"magic\" value=\"%s\">"
                "<input name=\"username\" id=\"ft_un\" type=\"text\">"
                "<input name=\"password\" id=\"ft_pd\" type=\"password\">"
                "<input type=\"submit\" value=\"Continue\"></form>" % parsed.query))
            return

        if path == "/fortigate/" and method == "POST":
            form = self._form()
            if (first(form.get("username")) == USERNAME
                    and first(form.get("password")) == PASSWORD
                    and first(form.get("magic")) == "0a0b1c2d"
                    and first(form.get("4Tredir")) == "http://example.com/"):
                set_authed("fortigate", True)
                self._html(200, "<html><script>window.location="
                           "\"/fortigate/keepalive?0a0b1c2d\";</script></html>")
            else:
                self._html(200, page("Firewall Authentication",
                                     "<h2>Firewall authentication failed. Please try again.</h2>"))
            return

        if path == "/fortigate/keepalive":
            self._html(200, "<html><script>function bye(){location.href="
                       "\"/fortigate/logout?0a0b1c2d\";}</script>"
                       "<a href=\"/fortigate/logout?0a0b1c2d\">logout</a></html>")
            return

        if path == "/fortigate/logout":
            set_authed("fortigate", False)
            self._html(200, page("Logged out", "<p>Logged out</p>"))
            return

        if path == "/referer/generate_204":
            if is_authed("referer"):
                self._send(204)
            else:
                self._html(200, js_redirect_page("/referer/login.php"))
            return

        if path == "/referer/stats":
            self._send(200, "referer=%s\n" % REFERER_VALUE[0],
                       "text/plain; charset=utf-8")
            return

        if path == "/referer/login.php":
            if method == "GET" and "auth_user" in query:
                if (first(query.get("auth_user")) == USERNAME
                        and first(query.get("auth_pass")) == PASSWORD):
                    set_authed("referer", True)
                    self._redirect("/referer/after")
                else:
                    self._html(200, page(
                        "Login", "<div class=\"error\">Invalid username or password.</div>"
                        "<form method=\"get\" action=\"/referer/login.php\">"
                        "<input type=\"text\" name=\"auth_user\" value=\"\">"
                        "<input type=\"password\" name=\"auth_pass\" value=\"\">"
                        "<button type=\"submit\" name=\"accept\" value=\"Login\">Login</button>"
                        "</form>"))
            else:
                self._html(200, page(
                    "Login",
                    "<form method=\"get\" action=\"/referer/login.php\">"
                    "<input type=\"text\" name=\"auth_user\" value=\"\">"
                    "<input type=\"password\" name=\"auth_pass\" value=\"\">"
                    "<button type=\"submit\" name=\"accept\" value=\"Login\">Login</button>"
                    "</form>"))
            return

        if path == "/referer/after":
            with LOCK:
                REFERER_VALUE[0] = self.headers.get("Referer", "")
            self._html(200, success_page("Signed in (GET form)"))
            return

        if path == "/cookie" or path == "/cookie/":
            self._redirect("/cookie/index.php?zone=hostelzone")
            return

        if path == "/cookie/generate_204":
            if is_authed("cookie"):
                self._send(204)
            else:
                self._html(200, js_redirect_page(
                    "/cookie/index.php?zone=hostelzone"))
            return

        if path == "/cookie/index.php":
            token = issue_cookie()
            headers = [("Set-Cookie", "mock_sid=%s; Path=/; HttpOnly" % token)]
            self._html(200, generic_form("/cookie/login.php"), headers)
            return

        if path == "/cookie/login.php":
            if method == "POST":
                form = self._form()
                has_cookie = cookie_valid(self.headers.get("Cookie", ""))
                if not has_cookie:
                    self._html(200, generic_form(
                        "/cookie/login.php",
                        "Session expired. Invalid username or password."))
                    return
                if (first(form.get("auth_user")) == USERNAME
                        and first(form.get("auth_pass")) == PASSWORD):
                    set_authed("cookie", True)
                    self._redirect("/cookie/status")
                else:
                    self._html(200, generic_form(
                        "/cookie/login.php", "Invalid username or password."))
            else:
                self._html(200, generic_form("/cookie/login.php"))
            return

        if path == "/cookie/status":
            self._html(200, success_page("Signed in (session cookie accepted)"))
            return

        if path == "/js/generate_204":
            if is_authed("js"):
                self._send(204)
            else:
                self._html(200, page(
                    "Redirecting",
                    "<script>location.replace(\"/js/portal.php\");</script>"
                    "<p>Redirecting to the login page...</p>"))
            return

        if path == "/js/portal.php":
            if is_authed("js"):
                self._redirect("/js/done.php")
            else:
                self._html(200, js_portal_form())
            return

        if path == "/js/login.php":
            if method == "POST":
                form = self._form()
                if (first(form.get("auth_user")) == USERNAME
                        and first(form.get("auth_pass")) == PASSWORD):
                    set_authed("js", True)
                    self._html(200, page(
                        "Redirecting",
                        "<script>window.location.replace(\"/js/done.php\");"
                        "</script><p>Login accepted, redirecting...</p>"))
                else:
                    self._html(200, js_portal_form(
                        "Invalid username or password."))
            else:
                self._html(200, js_portal_form())
            return

        if path == "/js/done.php":
            self._html(200, success_page("Signed in (JS redirect)"))
            return

        if path == "/interstitial/generate_204":
            if is_authed("interstitial"):
                self._send(204)
            else:
                self._html(200, js_redirect_page("/interstitial/terms.php"))
            return

        if path == "/interstitial/terms.php":
            self._html(200, interstitial_terms_page())
            return

        if path == "/interstitial/accept.php":
            if method == "POST":
                self._read_body()
            self._redirect("/interstitial/login.php")
            return

        if path == "/interstitial/login.php":
            if method == "POST":
                form = self._form()
                if (first(form.get("auth_user")) == USERNAME
                        and first(form.get("auth_pass")) == PASSWORD):
                    set_authed("interstitial", True)
                    self._redirect("/interstitial/done.php")
                else:
                    self._html(200, interstitial_login_form(
                        "Invalid username or password."))
            else:
                self._html(200, interstitial_login_form())
            return

        if path == "/interstitial/done.php":
            self._html(200, success_page("Signed in (interstitial)"))
            return

        if path == "/sophos" or path == "/sophos/":
            self._redirect("/sophos/httpclient.html")
            return

        if path == "/sophos/generate_204":
            if is_authed("sophos"):
                self._send(204)
            else:
                self._html(200, js_redirect_page("/sophos/httpclient.html"))
            return

        if path in ("/sophos/httpclient.html", "/httpclient.html"):
            self._html(200, page(
                "Sophos",
                "<div id=\"app\">Sophos Web Appliance</div>"
                "<script src=\"/sophos/scripts/httpclient.js\"></script>"
                "<p>Please wait while your request is authenticated.</p>"))
            return

        if path in ("/login.xml", "/sophos/login.xml"):
            if method == "POST":
                form = self._form()
                if (first(form.get("username")) == USERNAME
                        and first(form.get("password")) == PASSWORD):
                    set_authed("sophos", True)
                    self._xml(
                        "<Response><message><![CDATA[Authentication "
                        "Successful]]></message></Response>")
                else:
                    self._xml(
                        "<Response><message><![CDATA[Authentication Failed]]>"
                        "</message></Response>")
            else:
                self._xml(
                    "<Response><message><![CDATA[Authentication Failed]]>"
                    "</message></Response>")
            return

        if path == "/fallback" or path == "/fallback/":
            self._redirect("/fallback/splash")
            return

        if path == "/fallback/generate_204":
            if is_authed("fallback"):
                self._send(204)
            else:
                self._html(200, js_redirect_page("/fallback/splash"))
            return

        if path in ("/fallback/splash", "/fallback/splash.php"):
            self._html(200, page(
                "Please wait",
                "<h1>Welcome</h1>"
                "<p>Preparing your network connection. Please wait...</p>"))
            return

        if path == "/fallback/index.php":
            if method == "POST":
                form = self._form()
                if (first(form.get("auth_user")) == USERNAME
                        and first(form.get("auth_pass")) == PASSWORD
                        and first(form.get("accept")) == "Login"):
                    set_authed("fallback", True)
                    self._redirect("/fallback/status")
                else:
                    self._html(200, pfsense_form(
                        "/fallback/index.php?zone=hostelzone",
                        "Invalid username or password."))
            else:
                self._html(200, pfsense_form(
                    "/fallback/index.php?zone=hostelzone"))
            return

        if path == "/fallback/status":
            self._html(200, success_page("Signed in (fallback pfSense POST)"))
            return

        if path == "/fail/generate_204":
            self._html(200, js_redirect_page("/fail/index.php"))
            return

        if path == "/fail/index.php":
            self._html(200, generic_form("/fail/login.php"))
            return

        if path == "/fail/login.php":
            if method == "POST":
                self._form()
            self._html(200, page(
                "Login failed",
                "<h1>Login failed</h1>"
                "<div class=\"error\">Invalid username or password.</div>"
                "<form method=\"post\" action=\"/fail/login.php\">"
                "<input type=\"text\" name=\"auth_user\" value=\"\">"
                "<input type=\"password\" name=\"auth_pass\" value=\"\">"
                "<button type=\"submit\" name=\"accept\" value=\"Login\">"
                "Login</button></form>"))
            return

        if path == "/online/generate_204":
            self._send(204)
            return

        if path == "/online" or path == "/online/":
            self._html(200, page("Online", "<h1>Internet is reachable</h1>"))
            return

        if path == "/" or path == "/index.html":
            self._html(200, page(
                "Mock portal",
                "<h1>NITC WiFi mock portal</h1>"
                "<ul>"
                "<li>/pfsense/generate_204</li>"
                "<li>/cookie/generate_204</li>"
                "<li>/js/generate_204</li>"
                "<li>/interstitial/generate_204</li>"
                "<li>/sophos/generate_204</li>"
                "<li>/fallback/generate_204</li>"
                "<li>/fail/generate_204</li>"
                "<li>/online/generate_204</li>"
                "<li>/reset</li>"
                "</ul>"))
            return

        self._not_found()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    parser = argparse.ArgumentParser(description="NITC WiFi mock portal")
    parser.add_argument("port_pos", nargs="?", type=int, default=None,
                        help="optional listen port (default 18080)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()
    port = args.port
    if port is None:
        port = args.port_pos
    if port is None:
        port = 18080
    server = Server((args.host, port), Handler)
    print("mock portal listening on http://%s:%d" % (args.host, port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
