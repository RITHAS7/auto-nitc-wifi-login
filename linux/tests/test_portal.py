"""Portal integration tests against tests/mock_portal.py."""

import sys
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LINUX_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = LINUX_DIR.parent
for _p in (str(LINUX_DIR), str(REPO_DIR / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import mock_portal  # noqa: E402

from nitc_wifi import portal  # noqa: E402

USERNAME = mock_portal.USERNAME
PASSWORD = mock_portal.PASSWORD
WRONG_PASSWORD = "WrongPass!&"
DEAD_PROBE_URL = "http://127.0.0.1:1/"


class PortalIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = mock_portal.Server(("127.0.0.1", 0), mock_portal.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        mock_portal.reset_state()

    def probe_url(self, scenario):
        return f"{self.base}/{scenario}/generate_204"

    def get_probe(self, scenario):
        return portal.get_connectivity_status(
            self.probe_url(scenario), DEAD_PROBE_URL, timeout_ms=4000, retries=0, retry_delay_ms=50
        )

    def login(self, portal_url, scenario, fallback="", password=PASSWORD):
        kwargs = {
            "allowed_hosts": ["127.0.0.1"],
            "probe_url": self.probe_url(scenario),
            "probe_ip_url": DEAD_PROBE_URL,
            "timeout_ms": 5000,
            "verify_delay_ms": 100,
        }
        if fallback:
            kwargs["fallback_pfsense_url"] = fallback
        return portal.invoke_portal_login(portal_url, USERNAME, password, **kwargs)

    def assert_probe(self, result, status, portal_url="", label=""):
        self.assertIsNotNone(result, label + " probe result")
        self.assertEqual(result["Status"], status, label + " probe status")
        if status == "Online":
            self.assertFalse(result.get("PortalUrl"), label + " PortalUrl empty when online")
        elif portal_url:
            self.assertEqual(result["PortalUrl"], portal_url, label + " PortalUrl")

    def test_online_probe_and_find(self):
        probe_url = self.probe_url("online")
        res = portal.get_connectivity_status(
            probe_url, DEAD_PROBE_URL, timeout_ms=4000, retries=0, retry_delay_ms=50
        )
        self.assert_probe(res, "Online", "", "online 204")
        self.assertEqual(res["ProbeUrl"], probe_url)

        page_url = f"{self.base}/online/"
        res_page = portal.get_connectivity_status(
            page_url, DEAD_PROBE_URL, timeout_ms=4000, retries=0, retry_delay_ms=50
        )
        self.assert_probe(res_page, "Online", "", "online 200 page")
        self.assertIsNone(portal.find_portal([probe_url, page_url], timeout_ms=3000))

    def test_pfsense_generic_login(self):
        probe_url = self.probe_url("pfsense")
        portal_url = f"{self.base}/pfsense/index.php?zone=hostelzone"
        before = self.get_probe("pfsense")
        self.assert_probe(before, "Captive", portal_url, "pfSense before")
        self.assertTrue(before["Body"])

        found = portal.find_portal(
            ["http://nitc.ac.in.evil.com/portal", f"{self.base}/pfsense/"],
            timeout_ms=3000,
        )
        self.assertIsNotNone(found)
        self.assertEqual(found["Url"], portal_url)
        self.assertRegex(found["Body"], r"(?i)auth_pass")

        login = self.login(portal_url, "pfsense")
        self.assertTrue(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Signed in.")
        self.assertEqual(login["PageUrl"], portal_url)
        after = self.get_probe("pfsense")
        self.assert_probe(after, "Online", "", "pfSense after")

    def test_pfsense_wrong_credentials(self):
        portal_url = f"{self.base}/pfsense/index.php?zone=hostelzone"
        login = self.login(portal_url, "pfsense", password=WRONG_PASSWORD)
        self.assertFalse(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Portal rejected the credentials.")
        self.assertEqual(login["PageUrl"], portal_url)
        after = self.get_probe("pfsense")
        self.assert_probe(after, "Captive", portal_url, "pfSense still captive")

    def test_cookie_handling(self):
        portal_url = f"{self.base}/cookie/index.php?zone=hostelzone"
        before = self.get_probe("cookie")
        self.assert_probe(before, "Captive", portal_url, "cookie before")
        login = self.login(portal_url, "cookie")
        self.assertTrue(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Signed in.")
        self.assertEqual(login["PageUrl"], portal_url)
        after = self.get_probe("cookie")
        self.assert_probe(after, "Online", "", "cookie after")

    def test_js_redirect_login(self):
        probe_url = self.probe_url("js")
        portal_url = f"{self.base}/js/portal.php"
        before = self.get_probe("js")
        self.assert_probe(before, "Captive", portal_url, "js before")
        self.assertTrue(before["Body"])
        found_redirect = portal.find_portal([probe_url], timeout_ms=3000)
        self.assertIsNotNone(found_redirect)
        self.assertRegex(found_redirect["Body"], r"(?i)location\.replace")
        found_form = portal.find_portal([portal_url], timeout_ms=3000)
        self.assertIsNotNone(found_form)
        self.assertEqual(found_form["Url"], portal_url)
        login = self.login(portal_url, "js")
        self.assertTrue(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Signed in.")
        self.assertEqual(login["PageUrl"], portal_url)
        after = self.get_probe("js")
        self.assert_probe(after, "Online", "", "js after")

    def test_interstitial_terms_then_password(self):
        portal_url = f"{self.base}/interstitial/terms.php"
        login_form_url = f"{self.base}/interstitial/login.php"
        before = self.get_probe("interstitial")
        self.assert_probe(before, "Captive", portal_url, "interstitial before")
        self.assertIsNone(portal.find_portal([portal_url], timeout_ms=3000))
        login = self.login(portal_url, "interstitial")
        self.assertTrue(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Signed in.")
        self.assertEqual(login["PageUrl"], login_form_url)
        after = self.get_probe("interstitial")
        self.assert_probe(after, "Online", "", "interstitial after")

    def test_sophos_httpclient_login(self):
        probe_url = self.probe_url("sophos")
        portal_url = f"{self.base}/sophos/httpclient.html"
        before = self.get_probe("sophos")
        self.assert_probe(before, "Captive", portal_url, "sophos before")
        found = portal.find_portal([f"{self.base}/sophos/"], timeout_ms=3000)
        self.assertIsNotNone(found)
        self.assertEqual(found["Url"], portal_url)
        login = self.login(portal_url, "sophos")
        self.assertTrue(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Signed in.")
        self.assertEqual(login["PageUrl"], portal_url)
        after = self.get_probe("sophos")
        self.assert_probe(after, "Online", "", "sophos after")

    def test_fallback_direct_pfsense_post(self):
        splash_url = f"{self.base}/fallback/splash"
        fallback_url = f"{self.base}/fallback/index.php?zone=hostelzone"
        before = self.get_probe("fallback")
        self.assert_probe(before, "Captive", splash_url, "fallback before")
        self.assertIsNone(portal.find_portal([splash_url], timeout_ms=3000))
        no_fallback = self.login(splash_url, "fallback")
        self.assertFalse(no_fallback["Success"])
        self.assertFalse(no_fallback["Submitted"])
        self.assertEqual(no_fallback["Message"], "No login form found on 127.0.0.1.")
        self.assertEqual(no_fallback["PageUrl"], splash_url)
        mid = self.get_probe("fallback")
        self.assert_probe(mid, "Captive", splash_url, "fallback still captive")
        login = self.login(splash_url, "fallback", fallback=fallback_url)
        self.assertTrue(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Signed in.")
        self.assertEqual(login["PageUrl"], fallback_url)
        after = self.get_probe("fallback")
        self.assert_probe(after, "Online", "", "fallback after")

    def test_fail_scenario_rejection(self):
        portal_url = f"{self.base}/fail/index.php"
        before = self.get_probe("fail")
        self.assert_probe(before, "Captive", portal_url, "fail before")
        found = portal.find_portal([portal_url], timeout_ms=3000)
        self.assertIsNotNone(found)
        self.assertEqual(found["Url"], portal_url)
        login = self.login(portal_url, "fail")
        self.assertFalse(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Portal rejected the credentials.")
        self.assertEqual(login["PageUrl"], portal_url)
        after = self.get_probe("fail")
        self.assert_probe(after, "Captive", portal_url, "fail still captive")

    def test_pfsense_logout_form_not_submitted(self):
        portal_url = f"{self.base}/pfsense_logout/index.php?zone=hostelzone"
        before = self.get_probe("pfsense_logout")
        self.assert_probe(before, "Captive", portal_url, "logout page before")
        login = self.login(portal_url, "pfsense_logout")
        self.assertTrue(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Signed in.")
        after = self.get_probe("pfsense_logout")
        self.assert_probe(after, "Online", "", "logout page after")
        self.assertEqual(mock_portal.LOGOUT_POSTS[0], 0)
        self.assertEqual(mock_portal.EXPECT_HEADER[0], "")

    def test_get_login_referer_no_query(self):
        portal_url = f"{self.base}/referer/login.php"
        login = self.login(portal_url, "referer")
        self.assertTrue(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Signed in.")
        after = self.get_probe("referer")
        self.assert_probe(after, "Online", "", "GET form after")
        referer = mock_portal.REFERER_VALUE[0]
        self.assertEqual(referer, f"{self.base}/referer/login.php")
        self.assertNotRegex(referer, r"auth_pass|auth_user|S3cret")

    def test_disallowed_portal_host_refused(self):
        start_url = "http://evil.example.invalid/login.php"
        login = portal.invoke_portal_login(
            start_url,
            USERNAME,
            PASSWORD,
            allowed_hosts=["127.0.0.1"],
            fallback_pfsense_url="http://evil.example.invalid/fallback",
            probe_url=self.probe_url("online"),
            probe_ip_url=DEAD_PROBE_URL,
            timeout_ms=1500,
            verify_delay_ms=50,
        )
        self.assertFalse(login["Success"])
        self.assertFalse(login["Submitted"])
        self.assertEqual(login["PageUrl"], start_url)

    def test_probe_ip_fallback(self):
        result = portal.get_connectivity_status(
            DEAD_PROBE_URL, self.probe_url("online"), timeout_ms=1500, retries=0
        )
        self.assertEqual(result["Status"], "Online")
        self.assertEqual(result["ProbeUrl"], self.probe_url("online"))

    def test_http_redirect_to_disallowed_does_not_leak(self):
        # An allowed portal (127.0.0.1 is loopback) redirecting to a host that
        # is neither allowed nor in extra_hosts must not be followed.
        hits = []

        class RedirectHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                hits.append(("GET", self.path))
                if self.path == "/start":
                    self.send_response(302)
                    self.send_header(
                        "Location",
                        f"http://localhost:{self.server.server_address[1]}/leak",
                    )
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"<form method='post' action='/leak'><input type='password' name='p'></form>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                hits.append(("POST", self.path))
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length > 0:
                    self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            start = f"http://127.0.0.1:{server.server_address[1]}/start"
            login = portal.invoke_portal_login(
                start,
                USERNAME,
                PASSWORD,
                allowed_hosts=["192.168.1.1"],
                probe_url=DEAD_PROBE_URL,
                probe_ip_url=DEAD_PROBE_URL,
                timeout_ms=1000,
                verify_delay_ms=0,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertFalse(login["Success"])
        self.assertFalse(login["Submitted"])
        self.assertEqual(hits, [("GET", "/start")])
        self.assertIn("no login form", login["Message"].lower())

    def test_sophos_wrong_credentials(self):
        portal_url = f"{self.base}/sophos/httpclient.html"
        login = self.login(portal_url, "sophos", password=WRONG_PASSWORD)
        self.assertFalse(login["Success"])
        self.assertTrue(login["Submitted"])
        self.assertEqual(login["Message"], "Portal rejected the credentials.")
        self.assertEqual(login["PageUrl"], portal_url)
        after = self.get_probe("sophos")
        self.assert_probe(after, "Captive", portal_url, "sophos still captive")


class PortalUnitTests(unittest.TestCase):
    def test_allowed_hosts(self):
        allow = portal.test_allowed_portal_host
        self.assertTrue(allow("nitc.ac.in"))
        self.assertTrue(allow("portal.nitc.ac.in"))
        self.assertTrue(allow("NITC.AC.IN"))
        self.assertFalse(allow("nitc.ac.in.evil.com"))
        self.assertFalse(allow("evilnitc.ac.in"))
        self.assertTrue(allow("10.0.0.1"))
        self.assertTrue(allow("172.16.0.1"))
        self.assertTrue(allow("172.31.255.255"))
        self.assertFalse(allow("172.32.0.1"))
        self.assertFalse(allow("172.15.0.1"))
        self.assertTrue(allow("192.168.1.1"))
        self.assertTrue(allow("127.0.0.1"))
        self.assertTrue(allow("169.254.1.2"))
        self.assertFalse(allow("8.8.8.8"))
        self.assertFalse(allow("999.1.1.1"))
        self.assertFalse(allow(""))
        self.assertTrue(allow("portal.local", ["portal.local"]))
        self.assertFalse(allow("other.local", ["portal.local"]))

    def test_form_parsing_ignores_script_and_style(self):
        html = (
            "<html><head><style>form { color: red }</style>"
            "<script>var x = '<form action=\"/evil\"><input name=\"password\" type=\"password\"></form>';</script>"
            "</head><body>"
            "<form method='POST' action='/login'>"
            "<input type='hidden' name='token' value='a&b'>"
            "<input type='text' name='user' value=''>"
            "<input type='password' name='pass'>"
            "<input type='checkbox' name='remember' checked>"
            "<input type='submit' name='btn' value='Sign in'>"
            "</form></body></html>"
        )
        forms = portal.get_html_forms(html, "http://172.20.28.1:8002/")
        self.assertEqual(len(forms), 1)
        form = forms[0]
        self.assertEqual(form["Action"], "http://172.20.28.1:8002/login")
        self.assertEqual(form["Method"], "post")
        self.assertTrue(form["HasPassword"])
        body = portal.get_html_form_body(form, "nitcuser", "p@ss&word")
        # Matches .NET Uri.EscapeDataString: spaces become %20.
        self.assertIn("token=a%26b", body)
        self.assertIn("user=nitcuser", body)
        self.assertIn("pass=p%40ss%26word", body)
        self.assertIn("remember=on", body)
        self.assertIn("btn=Sign%20in", body)

    def test_get_form_body_skips_reset_and_secondary_submit(self):
        html = (
            "<form method='get' action='/login'>"
            "<input type='text' name='login_name'>"
            "<input type='password' name='login_pass'>"
            "<input type='reset' value='Reset'>"
            "<input type='submit' name='cancel' value='Cancel'>"
            "<input type='submit' name='go' value='Log in'>"
            "</form>"
        )
        forms = portal.get_html_forms(html, "http://10.0.0.1/")
        body = portal.get_html_form_body(forms[0], "u", "p")
        self.assertIn("login_name=u", body)
        self.assertIn("login_pass=p", body)
        self.assertIn("go=Log%20in", body)
        self.assertNotIn("Reset", body)
        self.assertNotIn("Cancel", body)

    def test_logout_form_detection(self):
        logout = {
            "Action": "/index.php",
            "Method": "post",
            "Inputs": [{"Type": "submit", "Name": "logout", "Value": "Logout", "Checked": False, "Label": ""}],
        }
        login = {
            "Action": "/index.php",
            "Method": "post",
            "Inputs": [{"Type": "submit", "Name": "accept", "Value": "Login", "Checked": False, "Label": ""}],
        }
        self.assertTrue(portal.test_logout_form(logout))
        self.assertFalse(portal.test_logout_form(login))

    def test_redirect_extraction(self):
        self.assertEqual(
            portal.get_html_redirect('<meta http-equiv="refresh" content="0; URL=/login">', "http://10.0.0.1/x"),
            "http://10.0.0.1/login",
        )
        self.assertEqual(
            portal.get_html_redirect("<script>window.location.href='/next';</script>", "http://10.0.0.1/a/b"),
            "http://10.0.0.1/next",
        )
        self.assertEqual(
            portal.get_html_redirect("<script>location.replace('/p?x=1');</script>", "http://10.0.0.1/"),
            "http://10.0.0.1/p?x=1",
        )
        self.assertIsNone(portal.get_html_redirect("<p>No redirect</p>", "http://10.0.0.1/"))

    def test_failure_html_and_sophos(self):
        self.assertTrue(portal.test_login_failure_html("<div>Invalid username or password.</div>"))
        self.assertTrue(portal.test_login_failure_html("<script>x='Invalid password'</script><b>Authentication failed</b>"))
        self.assertFalse(portal.test_login_failure_html("<p>Welcome</p>"))
        self.assertTrue(portal.test_sophos_page("http://10.0.0.1:8090/", ""))
        self.assertTrue(portal.test_sophos_page("http://10.0.0.1/file", "x=httpclient.html"))
        self.assertTrue(portal.test_sophos_page("http://10.0.0.1/httpclient.html", ""))
        self.assertFalse(portal.test_sophos_page("http://10.0.0.1/x", ""))
        msg = portal.get_sophos_message("<Response><message><![CDATA[Authentication Successful]]></message></Response>")
        self.assertEqual(msg, "Authentication Successful")
        self.assertEqual(
            portal.get_sophos_message("<Response><message> Signed in &amp; ready </message></Response>"),
            "Signed in & ready",
        )
        self.assertIsNone(portal.get_sophos_message("<Response><status>ok</status></Response>"))
        self.assertIsNone(portal.get_sophos_message(""))

    def test_probe_redirect_upgrade_to_https_same_host(self):
        # Unit-test redirect classification with a patched send_request.
        original = portal.send_request
        try:
            portal.send_request = lambda *a, **k: {
                "Ok": True,
                "StatusCode": 302,
                "StatusDescription": "Found",
                "Body": "",
                "Location": "https://example.nitc.ac.in/login",
                "Headers": {},
                "Error": None,
            }
            out = portal.probe_once("http://example.nitc.ac.in/generate_204", timeout_ms=1000)
            self.assertEqual(out["Status"], "Online")
            self.assertIn("HTTPS", out["Reason"])
        finally:
            portal.send_request = original

    def test_allowed_hosts_edge_cases(self):
        allow = portal.test_allowed_portal_host
        self.assertTrue(allow("172.20.28.1"))
        self.assertFalse(allow("192.169.1.1"))
        self.assertFalse(allow("169.255.1.1"))
        self.assertFalse(allow("0.0.0.0"))
        self.assertFalse(allow("10.0.0.256"))
        self.assertFalse(allow("10.0.0"))
        self.assertTrue(allow("127.255.255.255"))
        self.assertTrue(allow("sub.nitc.ac.in"))
        self.assertFalse(allow("notnitc.ac.in"))
        self.assertTrue(allow("  Portal.LOCAL  ", [" portal.local "]))
        self.assertTrue(allow("[::1]", ["::1"]))
        self.assertTrue(allow("portal.local", "portal.local"))
        self.assertFalse(allow(None))
        self.assertFalse(allow("   "))
        self.assertTrue(portal.test_host_allowed_by_core("10.1.2.3"))
        self.assertTrue(portal.test_host_allowed_by_core("portal.local", ["portal.local"]))
        self.assertFalse(portal.test_host_allowed_by_core("evil.example", ["portal.local"]))

    def test_form_parsing_loose_inputs_and_button_labels(self):
        loose = portal.get_html_forms(
            "<div><input type='text' name='user'><input type='password' name='pass'></div>",
            "http://10.0.0.1/portal",
        )
        self.assertEqual(len(loose), 1)
        self.assertEqual(loose[0]["Action"], "http://10.0.0.1/portal")
        self.assertEqual(loose[0]["Method"], "post")
        self.assertTrue(loose[0]["HasPassword"])
        self.assertEqual(portal.get_html_forms("", "http://10.0.0.1/"), [])
        self.assertEqual(portal.get_html_forms("<p>no inputs</p>", "http://10.0.0.1/"), [])

        html = (
            "<form action='/login?a=1&amp;b=2' method='GET'>"
            "<input name='user'>"
            "<input type='password' name='pass'>"
            "<input type='checkbox' name='unchecked'>"
            "<input type='radio' name='choice' value='two' checked>"
            "<button name='go'>Log <b>in</b> now</button>"
            "</form>"
        )
        forms = portal.get_html_forms(html, "http://10.0.0.1/root/")
        self.assertEqual(len(forms), 1)
        form = forms[0]
        self.assertEqual(form["Action"], "http://10.0.0.1/login?a=1&b=2")
        self.assertEqual(form["Method"], "get")
        go = next(inp for inp in form["Inputs"] if inp["Name"] == "go")
        self.assertEqual(go["Type"], "submit")
        self.assertEqual(go["Value"], "Log in now")
        self.assertEqual(go["Label"], "Log in now")
        body = portal.get_html_form_body(form, "alice", "secret")
        self.assertIn("user=alice", body)
        self.assertIn("pass=secret", body)
        self.assertIn("choice=two", body)
        self.assertIn("go=Log%20in%20now", body)
        self.assertNotIn("unchecked", body)

    def test_redirect_extraction_edge_cases(self):
        redirect = portal.get_html_redirect
        self.assertEqual(
            redirect('<meta http-equiv="refresh" content="0; \'/next\'">', "http://10.0.0.1/a/b"),
            "http://10.0.0.1/next",
        )
        self.assertEqual(
            redirect('<meta http-equiv="refresh" content="0;url=/a?x=1&amp;y=2">', "http://10.0.0.1/"),
            "http://10.0.0.1/a?x=1&y=2",
        )
        self.assertEqual(
            redirect('<meta content="0;url=/ignored" http-equiv="Refresh">', "http://10.0.0.1/x/y"),
            "http://10.0.0.1/ignored",
        )
        self.assertEqual(
            redirect("<script>location.assign('../login');</script>", "http://10.0.0.1/a/b/c"),
            "http://10.0.0.1/a/login",
        )
        self.assertEqual(
            redirect("<script>document.location = '//10.0.0.1/login';</script>", "https://10.0.0.2/"),
            "https://10.0.0.1/login",
        )
        self.assertIsNone(
            redirect('<meta http-equiv="refresh" content="30">', "http://10.0.0.1/")
        )

    def test_failure_regex_patterns_and_ignored_blocks(self):
        check = portal.test_login_failure_html
        for phrase in (
            "Invalid username",
            "Invalid password",
            "Invalid credentials",
            "Incorrect username",
            "Incorrect password",
            "Wrong password",
            "Authentication failed",
            "Login failed",
            "Access denied",
            "Token is not valid",
        ):
            self.assertTrue(check(f"<p>{phrase}</p>"), phrase)
        self.assertFalse(
            check("<style>.x:before{content:'Invalid password'}</style><p>Welcome</p>")
        )
        self.assertFalse(check(""))
        self.assertTrue(check("<div>Invalid&nbsp;password</div>"))

    def test_probe_ignores_whitespace_location(self):
        original = portal.send_request
        calls = []

        def fake(*args, **kwargs):
            calls.append(args[0] if args else kwargs.get("uri"))
            return {
                "Ok": True,
                "StatusCode": 302,
                "StatusDescription": "Found",
                "Body": "",
                "Location": "   ",
                "Headers": {},
                "Error": None,
            }

        try:
            portal.send_request = fake
            out = portal.probe_once("http://10.0.0.1/generate_204", timeout_ms=1000)
        finally:
            portal.send_request = original
        self.assertEqual(out["Status"], "Failed")
        self.assertEqual(out["Reason"], "HTTP 302")
        self.assertEqual(len(calls), 1)

    def test_connectivity_retries_and_fallback(self):
        original = portal.probe_once
        calls = []

        def fake(url, timeout_ms=5000):
            calls.append((url, timeout_ms))
            if "primary" in url:
                return {
                    "Status": "Failed",
                    "PortalUrl": None,
                    "Body": None,
                    "Reason": "HTTP 503",
                    "ProbeUrl": url,
                    "Retryable": True,
                }
            return {
                "Status": "Captive",
                "PortalUrl": "http://10.0.0.1/login",
                "Body": "<html></html>",
                "Reason": "HTTP redirect",
                "ProbeUrl": url,
                "Retryable": False,
            }

        try:
            portal.probe_once = fake
            result = portal.get_connectivity_status(
                "http://primary.test/generate_204",
                "http://169.254.0.1/generate_204",
                timeout_ms=1234,
                retries=2,
                retry_delay_ms=0,
            )
            self.assertEqual(result["Status"], "Captive")
            self.assertEqual(result["PortalUrl"], "http://10.0.0.1/login")
            self.assertEqual(result["ProbeUrl"], "http://169.254.0.1/generate_204")
            self.assertEqual(
                calls,
                [
                    ("http://primary.test/generate_204", 1234),
                    ("http://primary.test/generate_204", 1234),
                    ("http://primary.test/generate_204", 1234),
                    ("http://169.254.0.1/generate_204", 1234),
                ],
            )
            calls.clear()
            no_fallback = portal.get_connectivity_status(
                "http://primary.test/generate_204",
                "   ",
                timeout_ms=100,
                retries=0,
                retry_delay_ms=0,
            )
            self.assertEqual(no_fallback["Status"], "Failed")
            self.assertEqual(len(calls), 1)
        finally:
            portal.probe_once = original

    def test_time_budgets(self):
        # A deadline under 250 ms fails before making any request.
        called = []
        original = portal.send_request
        try:
            portal.send_request = lambda *a, **k: called.append(a) or {}
            expired = portal.portal_request(
                "http://10.0.0.1/", deadline=time.monotonic() - 1
            )
            self.assertFalse(expired["Ok"])
            self.assertEqual(expired["Error"], "Time budget exceeded.")
            self.assertEqual(called, [])

            # Remaining budget caps the per-hop timeout.
            observed = []

            def fake(uri, method="GET", body=None, cookie_jar=None, referer=None, timeout_ms=5000, **kwargs):
                observed.append(timeout_ms)
                return {
                    "Ok": True,
                    "StatusCode": 200,
                    "StatusDescription": "OK",
                    "Body": "ok",
                    "Location": None,
                    "Headers": {},
                    "Error": None,
                }

            portal.send_request = fake
            result = portal.portal_request(
                "http://10.0.0.1/", timeout_ms=6000, deadline=time.monotonic() + 3.0
            )
            self.assertTrue(result["Ok"])
            self.assertEqual(len(observed), 1)
            self.assertLess(observed[0], 6000)
            self.assertGreaterEqual(observed[0], 250)
        finally:
            portal.send_request = original

        # Invalid and unsupported URIs are reported before any network access.
        self.assertEqual(portal.send_request("not a url")["Error"], "Invalid URI.")
        self.assertEqual(
            portal.send_request("ftp://10.0.0.1/file")["Error"],
            "Unsupported URI scheme.",
        )


if __name__ == "__main__":
    unittest.main()
