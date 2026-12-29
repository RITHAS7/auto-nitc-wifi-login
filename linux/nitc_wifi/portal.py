"""Captive portal detection and login logic.

This mirrors NitcWifi.Core.psm1 from the Windows version: same allowed-host
rules, HTML/JS/Sophos parsing, pfSense fallback, redirect handling and time
budgets.  Only the Python standard library is used.
"""

from __future__ import annotations

import html as _html
import http.cookiejar
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Iterable, Optional, Sequence
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from .util import (
    DEFAULT_PROBE_IP_URL,
    DEFAULT_PROBE_URL,
    get_url_host,
    is_valid_http_url,
    redact_text,
    url_without_query,
)


USER_AGENT = "Mozilla/5.0 NitcWifi/1.0"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _new_opener(cookie_jar: Optional[http.cookiejar.CookieJar] = None) -> urllib.request.OpenerDirector:
    jar = cookie_jar if cookie_jar is not None else http.cookiejar.CookieJar()
    context = ssl.create_default_context()
    # Credentials only go to allowed portal hosts (verified before every
    # request), so tolerate the self-signed certificates captive portals use.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
        urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=context),
    )


def normalize_absolute_url(value: object) -> Optional[str]:
    if not value:
        return None
    text = str(value).strip()
    if not is_valid_http_url(text):
        return None
    try:
        parts = urlsplit(text)
        path = parts.path
        if not path:
            path = "/"
        return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))
    except Exception:
        return text


def resolve_url(base_uri: str, relative: str) -> str:
    if not relative:
        return base_uri
    rel = str(relative).strip()
    if not rel:
        return base_uri
    if rel.startswith("//"):
        try:
            scheme = urlsplit(base_uri).scheme
            if scheme:
                rel = scheme + ":" + rel
        except Exception:
            pass
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", rel):
        return rel
    try:
        return urljoin(base_uri, rel)
    except Exception:
        return rel


def get_error_text(exc: BaseException | None) -> str:
    if exc is None:
        return "Unknown error."
    msg = str(exc)
    if isinstance(exc, urllib.error.URLError) and not msg:
        msg = str(exc.reason)
    if not msg.strip():
        msg = exc.__class__.__name__
    return re.sub(r"[\r\n]+", " ", msg).strip()


def send_request(
    uri: str,
    method: str = "GET",
    body: Optional[str] = None,
    cookie_jar: Optional[http.cookiejar.CookieJar] = None,
    referer: Optional[str] = None,
    timeout_ms: int = 5000,
    user_agent: str = USER_AGENT,
) -> dict:
    result = {
        "Ok": False,
        "StatusCode": 0,
        "StatusDescription": "",
        "Body": "",
        "Location": None,
        "Headers": {},
        "Error": None,
    }
    try:
        normalized = normalize_absolute_url(uri)
        if normalized is None:
            raw_uri = "" if uri is None else str(uri).strip()
            if raw_uri and not any(ch.isspace() for ch in raw_uri):
                try:
                    if urlsplit(raw_uri).scheme.lower() not in ("http", "https"):
                        result["Error"] = "Unsupported URI scheme."
                        return result
                except Exception:
                    pass
            result["Error"] = "Invalid URI."
            return result
        timeout_ms = max(1, int(timeout_ms))
        timeout_s = timeout_ms / 1000.0
        data = None
        headers = {
            "User-Agent": user_agent,
            "Accept": "*/*",
            "Cache-Control": "no-cache, no-store",
            "Connection": "close",
        }
        if referer and str(referer).strip():
            headers["Referer"] = referer
        if str(method).upper() == "POST":
            data = (body or "").encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(normalized, data=data, headers=headers, method=str(method).upper())
        opener = _new_opener(cookie_jar)
        response = None
        try:
            response = opener.open(req, timeout=timeout_s)
        except urllib.error.HTTPError as http_err:
            response = http_err
        except urllib.error.URLError as url_err:
            result["Error"] = get_error_text(url_err)
            return result
        except (socket.timeout, TimeoutError) as timeout_err:
            result["Error"] = get_error_text(timeout_err)
            return result
        try:
            result["Ok"] = True
            result["StatusCode"] = int(response.getcode() or 0)
            result["StatusDescription"] = str(getattr(response, "reason", "") or "")
            header_map: dict[str, str] = {}
            raw_headers = response.headers
            if raw_headers is not None:
                for key, value in raw_headers.items():
                    lk = str(key).lower()
                    if lk in header_map:
                        header_map[lk] = header_map[lk] + ", " + str(value)
                    else:
                        header_map[lk] = str(value)
            result["Headers"] = header_map
            result["Location"] = header_map.get("location")
            try:
                raw_body = response.read()
            except Exception:
                raw_body = b""
            charset = None
            content_type = header_map.get("content-type", "")
            match = re.search(r"charset\s*=\s*[\"']?([^\s;\"']+)", content_type, re.IGNORECASE)
            if match:
                charset = match.group(1).strip()
            if raw_body.startswith(b"\xef\xbb\xbf"):
                charset = "utf-8-sig"
            try:
                text = raw_body.decode(charset or "utf-8", errors="replace")
            except (LookupError, UnicodeError):
                text = raw_body.decode("utf-8", errors="replace")
            result["Body"] = text
        finally:
            try:
                response.close()
            except Exception:
                pass
        return result
    except Exception as exc:
        result["Ok"] = False
        result["Error"] = get_error_text(exc)
        return result


def _normalize_extra_hosts(hosts: Optional[Iterable[str]]) -> list[str]:
    if hosts is None:
        return []
    if isinstance(hosts, str):
        hosts = [hosts]
    out: list[str] = []
    for entry in hosts:
        if entry is None:
            continue
        candidate = str(entry).strip()
        if candidate:
            out.append(candidate)
    return out


def test_allowed_portal_host(hostname: object, extra_hosts: Optional[Iterable[str]] = None) -> bool:
    if hostname is None:
        return False
    h = str(hostname).strip().lower()
    if not h:
        return False
    if h.startswith("[") and h.endswith("]") and len(h) > 2:
        h = h[1:-1]
    normalized_extra = _normalize_extra_hosts(extra_hosts)
    if normalized_extra:
        for entry in normalized_extra:
            if entry is None:
                continue
            candidate = str(entry).strip().lower()
            if not candidate:
                continue
            if candidate.startswith("[") and candidate.endswith("]") and len(candidate) > 2:
                candidate = candidate[1:-1]
            if candidate and candidate == h:
                return True
    if h == "nitc.ac.in" or h.endswith(".nitc.ac.in"):
        return True
    if not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$", h):
        return False
    parts = [int(p) for p in h.split(".")]
    if any(p < 0 or p > 255 for p in parts):
        return False
    a, b = parts[0], parts[1]
    if a == 10:
        return True
    if a == 172 and 16 <= b <= 31:
        return True
    if a == 192 and b == 168:
        return True
    if a == 127:
        return True
    if a == 169 and b == 254:
        return True
    return False


def test_host_allowed_by_core(hostname: object, allowed_hosts: Optional[Iterable[str]] = None) -> bool:
    if not hostname or not str(hostname).strip():
        return False
    extra = _normalize_extra_hosts(allowed_hosts)
    if extra:
        return test_allowed_portal_host(hostname, extra)
    return test_allowed_portal_host(hostname)


def portal_request(
    uri: str,
    method: str = "GET",
    body: Optional[str] = None,
    cookie_jar: Optional[http.cookiejar.CookieJar] = None,
    referer: Optional[str] = None,
    timeout_ms: int = 6000,
    extra_hosts: Optional[Sequence[str]] = None,
    max_redirects: int = 6,
    deadline: Optional[float] = None,
) -> dict:
    extra = _normalize_extra_hosts(extra_hosts)
    current_uri = uri
    current_method = method
    current_body = body
    current_referer = referer
    last_result = None
    for hop in range(max_redirects + 1):
        host = get_url_host(current_uri)
        if not host or not test_allowed_portal_host(host, extra):
            if last_result is not None:
                return last_result
            return {
                "Ok": False,
                "StatusCode": 0,
                "StatusDescription": "",
                "Body": "",
                "Location": None,
                "Headers": {},
                "Error": f"Host not allowed: {host or ''}",
                "Url": current_uri,
            }
        hop_timeout_ms = timeout_ms
        if deadline is not None:
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms < 250:
                if last_result is not None:
                    return last_result
                return {
                    "Ok": False,
                    "StatusCode": 0,
                    "StatusDescription": "",
                    "Body": "",
                    "Location": None,
                    "Headers": {},
                    "Error": "Time budget exceeded.",
                    "Url": current_uri,
                }
            if remaining_ms < hop_timeout_ms:
                hop_timeout_ms = remaining_ms
        resp = send_request(
            current_uri,
            method=current_method,
            body=current_body,
            cookie_jar=cookie_jar,
            referer=current_referer,
            timeout_ms=hop_timeout_ms,
        )
        resp["Url"] = current_uri
        if not resp.get("Ok"):
            return resp
        last_result = resp
        code = int(resp.get("StatusCode") or 0)
        location = resp.get("Location")
        location_text = "" if location is None else str(location)
        if 300 <= code < 400 and location_text.strip() and hop < max_redirects:
            decoded = _html.unescape(location_text).strip()
            nxt = resolve_url(current_uri, decoded)
            if not nxt:
                return resp
            next_host = get_url_host(nxt)
            if not next_host or not test_allowed_portal_host(next_host, extra):
                return resp
            # Never leak a query string from the previous URL in Referer.
            current_referer = url_without_query(current_uri)
            current_uri = nxt
            current_uri = normalize_absolute_url(current_uri) or current_uri
            current_method = "GET"
            current_body = None
            continue
        return resp
    return last_result


def get_html_tag_attributes(attribute_text: str) -> dict:
    attrs: dict[str, str] = {}
    if not attribute_text:
        return attrs
    rx = re.compile(r"""([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""")
    for match in rx.finditer(attribute_text):
        name = match.group(1).lower()
        if name in attrs:
            continue
        value = ""
        if match.group(2) is not None:
            value = match.group(2)
        elif match.group(3) is not None:
            value = match.group(3)
        elif match.group(4) is not None:
            value = match.group(4)
        attrs[name] = _html.unescape(value)
    return attrs


def get_html_inputs(html: str) -> list[dict]:
    inputs: list[dict] = []
    if not html:
        return inputs
    tag_rx = re.compile(r"""<(input|button)\b((?:"[^"]*"|'[^']*'|[^'">])*)>""", re.IGNORECASE)
    for match in tag_rx.finditer(html):
        tag = match.group(1).lower()
        attrs = get_html_tag_attributes(match.group(2))
        if "name" not in attrs:
            continue
        name = attrs.get("name", "")
        if not name.strip():
            continue
        type_value = attrs.get("type", "").strip().lower()
        if not type_value:
            type_value = "submit" if tag == "button" else "text"
        label = ""
        if tag == "button":
            rest = html[match.end():]
            inner_match = re.match(r"^(.*?)</button\s*>", rest, re.IGNORECASE | re.DOTALL)
            if inner_match:
                label = re.sub(r"<[^>]*>", " ", inner_match.group(1))
                label = _html.unescape(label)
                label = re.sub(r"\s+", " ", label).strip()
        value = ""
        if "value" in attrs:
            value = attrs.get("value", "")
        elif tag == "button":
            value = label
        checked = "checked" in attrs
        inputs.append(
            {
                "Type": type_value,
                "Name": name,
                "Value": value,
                "Checked": checked,
                "Label": label,
            }
        )
    return inputs


def get_html_forms(html: str, base_uri: str) -> list[dict]:
    forms: list[dict] = []
    if not html:
        return forms
    clean_html = re.sub(r"(?is)<script\b[^>]*>.*?</script\s*>", " ", html)
    clean_html = re.sub(r"(?is)<style\b[^>]*>.*?</style\s*>", " ", clean_html)
    form_rx = re.compile(
        r"""<form\b((?:"[^"]*"|'[^']*'|[^'">])*)>(.*?)(?:</form\s*>|\Z)""",
        re.IGNORECASE | re.DOTALL,
    )
    for match in form_rx.finditer(clean_html):
        attrs = get_html_tag_attributes(match.group(1))
        action_attr = attrs.get("action", "")
        if not action_attr.strip():
            action = base_uri
        else:
            action = resolve_url(base_uri, action_attr)
        method = "get"
        if attrs.get("method", "").strip():
            method = attrs.get("method", "").strip().lower()
        inputs = get_html_inputs(match.group(2))
        has_password = any(inp["Type"] == "password" for inp in inputs)
        forms.append(
            {
                "Action": action,
                "Method": method,
                "Inputs": inputs,
                "HasPassword": has_password,
            }
        )
    if not forms:
        loose = get_html_inputs(clean_html)
        loose_has_password = any(inp["Type"] == "password" for inp in loose)
        if loose_has_password:
            forms.append(
                {
                    "Action": base_uri,
                    "Method": "post",
                    "Inputs": loose,
                    "HasPassword": True,
                }
            )
    return forms


def test_logout_form(form: Optional[dict]) -> bool:
    if form is None:
        return True
    text = str(form.get("Action", ""))
    for inp in form.get("Inputs", []) or []:
        if inp is None:
            continue
        text += f" {inp.get('Name', '')}={inp.get('Value', '')} {inp.get('Label', '')}"
    return re.search(r"(?i)(logout|log_out|log-out|signout|sign_out|sign-out|disconnect)", text) is not None


def get_html_redirect(html: str, base_uri: str) -> Optional[str]:
    if not html:
        return None
    meta_rx = re.compile(r"""<meta\b((?:"[^"]*"|'[^']*'|[^'">])*)>""", re.IGNORECASE)
    for match in meta_rx.finditer(html):
        attrs = get_html_tag_attributes(match.group(1))
        if "http-equiv" not in attrs or "content" not in attrs:
            continue
        if attrs.get("http-equiv", "").strip().lower() != "refresh":
            continue
        content = attrs.get("content", "")
        url = None
        um = re.search(r"""(?i)\burl\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s;]+))""", content)
        if um:
            if um.group(1) is not None:
                url = um.group(1)
            elif um.group(2) is not None:
                url = um.group(2)
            else:
                url = um.group(3)
        else:
            idx = content.find(";")
            if idx >= 0:
                part = content[idx + 1:].strip()
                if len(part) >= 2 and (
                    (part.startswith('"') and part.endswith('"'))
                    or (part.startswith("'") and part.endswith("'"))
                ):
                    part = part[1:-1]
                url = part
        if url and url.strip():
            decoded = _html.unescape(url).strip()
            if decoded:
                return resolve_url(base_uri, decoded)
    patterns = (
        r"""(?is)location\s*\.\s*replace\s*\(\s*(["'])(.*?)\1""",
        r"""(?is)location\s*\.\s*assign\s*\(\s*(["'])(.*?)\1""",
        r"""(?is)(?:(?:window|document|top|parent|self)\s*\.\s*)*location(?:\s*\.\s*href)?\s*=(?!=)\s*(["'])(.*?)\1""",
    )
    for pattern in patterns:
        match = re.search(pattern, html)
        if match:
            raw = match.group(2)
            decoded = _html.unescape(raw).strip()
            if decoded:
                return resolve_url(base_uri, decoded)
    return None


def get_html_form_body(form: Optional[dict], username: str, password: str) -> str:
    if not form:
        return ""
    username = "" if username is None else str(username)
    password = "" if password is None else str(password)
    inputs = list(form.get("Inputs", []) or [])
    user_index = -1
    first_textual_index = -1
    for i, inp in enumerate(inputs):
        if not inp:
            continue
        type_value = str(inp.get("Type", "")).strip().lower() or "text"
        if type_value in ("text", "email", "tel", "number", "search"):
            if first_textual_index < 0:
                first_textual_index = i
            name = str(inp.get("Name", ""))
            if re.search(r"(?i)user|login|uid|email|name|id", name):
                user_index = i
                break
    if user_index < 0:
        user_index = first_textual_index
    positive_submit = re.compile(r"(?i)log\s*in|sign\s*in|accept|connect|continue|submit")
    negative_submit = re.compile(r"(?i)cancel|reset|forgot")
    submit_index = -1
    for i, inp in enumerate(inputs):
        if not inp:
            continue
        if str(inp.get("Type", "")).strip().lower() != "submit":
            continue
        value = str(inp.get("Value", ""))
        label = str(inp.get("Label", "") or "")
        text = (value + " " + label).strip()
        if positive_submit.search(text):
            submit_index = i
            break
    if submit_index < 0:
        for i, inp in enumerate(inputs):
            if not inp:
                continue
            if str(inp.get("Type", "")).strip().lower() != "submit":
                continue
            name = str(inp.get("Name", ""))
            value = str(inp.get("Value", ""))
            label = str(inp.get("Label", "") or "")
            all_text = name + " " + value + " " + label
            if not negative_submit.search(all_text):
                submit_index = i
                break
    parts: list[str] = []
    for i, inp in enumerate(inputs):
        if not inp:
            continue
        name = str(inp.get("Name", ""))
        if not name.strip():
            continue
        type_value = str(inp.get("Type", "")).strip().lower() or "text"
        value = "" if inp.get("Value") is None else str(inp.get("Value"))
        checked = bool(inp.get("Checked"))
        include = False
        out_value = ""
        if i == user_index:
            include = True
            out_value = username
        elif type_value == "password":
            include = True
            out_value = password
        elif type_value == "checkbox":
            if checked:
                include = True
                out_value = "on" if not value else value
        elif type_value == "radio":
            if checked:
                include = True
                out_value = value
        elif type_value in ("reset", "button", "file", "image"):
            include = False
        elif type_value == "submit":
            if i == submit_index:
                include = True
                out_value = value
        else:
            include = True
            out_value = value
        if include:
            parts.append(quote(name, safe="") + "=" + quote(out_value, safe=""))
    return "&".join(parts)


def test_login_failure_html(html: str) -> bool:
    if not html:
        return False
    text = re.sub(r"(?is)<script\b[^>]*>.*?</script\s*>", " ", html)
    text = re.sub(r"(?is)<style\b[^>]*>.*?</style\s*>", " ", text)
    text = re.sub(r"<[^>]*>", " ", text)
    text = _html.unescape(text)
    text = re.sub(r"\s+", " ", text)
    pattern = (
        r"(?i)invalid\s+username|invalid\s+password|invalid\s+credentials|"
        r"incorrect\s+username|incorrect\s+password|wrong\s+password|"
        r"authentication\s+fail|login\s+fail|access\s+denied|not\s+valid"
    )
    return re.search(pattern, text) is not None


def test_sophos_page(url: str, body: str) -> bool:
    try:
        parts = urlsplit(url)
        if parts.port == 8090:
            return True
        if "httpclient.html" in (parts.path or "").lower():
            return True
    except Exception:
        pass
    if body and "httpclient.html" in body.lower():
        return True
    return False


def get_sophos_message(body: Optional[str]) -> Optional[str]:
    if not body:
        return None
    match = re.search(
        r"<message\b[^>]*>\s*<!\[CDATA\[(.*?)\]\]>\s*</message\s*>",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        return _html.unescape(match.group(1)).strip()
    match = re.search(r"<message\b[^>]*>(.*?)</message\s*>", body, re.IGNORECASE | re.DOTALL)
    if match:
        return _html.unescape(match.group(1)).strip()
    return None


def join_url_query(url: str, query: str) -> str:
    if not query:
        return url
    if "?" in url:
        if url.endswith("?") or url.endswith("&"):
            return url + query
        return url + "&" + query
    return url + "?" + query


def probe_once(url: str, timeout_ms: int = 5000) -> dict:
    out = {
        "Status": "Failed",
        "PortalUrl": None,
        "Body": None,
        "Reason": "",
        "ProbeUrl": str(url) if url is not None else "",
        "Retryable": False,
    }
    url_text = "" if url is None else str(url)
    if not url_text.strip():
        out["Reason"] = "No probe URL configured."
        out["Retryable"] = True
        return out
    normalized = normalize_absolute_url(url_text)
    if normalized is None:
        out["Reason"] = "Invalid probe URL."
        return out
    probe_host = get_url_host(normalized)
    resp = send_request(normalized, method="GET", timeout_ms=timeout_ms)
    if not resp.get("Ok"):
        out["Reason"] = str(resp.get("Error") or "Request failed.")
        out["Retryable"] = True
        return out
    code = int(resp.get("StatusCode") or 0)
    body = str(resp.get("Body") or "")
    if code == 204:
        out["Status"] = "Online"
        out["Reason"] = "HTTP 204"
        return out
    location = resp.get("Location")
    location_text = "" if location is None else str(location)
    if 300 <= code < 400 and location_text.strip():
        decoded_location = _html.unescape(location_text).strip()
        target = resolve_url(normalized, decoded_location)
        target_host = get_url_host(target)
        if target_host is not None and probe_host is not None and target_host.lower() == probe_host.lower():
            try:
                target_parts = urlsplit(target)
                source_parts = urlsplit(normalized)
                if target_parts.scheme.lower() == "https" and source_parts.scheme.lower() == "http":
                    out["Status"] = "Online"
                    out["Reason"] = "Redirect upgrade to HTTPS on same host"
                    return out
            except Exception:
                pass
        out["Status"] = "Captive"
        out["PortalUrl"] = str(target)
        out["Reason"] = "HTTP redirect"
        captured_body = body
        if not captured_body:
            fetch_url = str(target)
            for _ in range(4):
                fetch_resp = send_request(fetch_url, method="GET", timeout_ms=timeout_ms)
                if not fetch_resp.get("Ok"):
                    break
                if fetch_resp.get("Body"):
                    captured_body = str(fetch_resp.get("Body"))
                fcode = int(fetch_resp.get("StatusCode") or 0)
                fetch_location = fetch_resp.get("Location")
                fetch_location_text = "" if fetch_location is None else str(fetch_location)
                if 300 <= fcode < 400 and fetch_location_text.strip():
                    fetch_decoded = _html.unescape(fetch_location_text).strip()
                    fetch_next = resolve_url(fetch_url, fetch_decoded)
                    if not fetch_next or fetch_next == fetch_url:
                        break
                    fetch_url = fetch_next
                    continue
                break
        out["Body"] = captured_body
        return out
    redirect = get_html_redirect(body, normalized)
    if redirect and redirect.strip():
        out["Status"] = "Captive"
        out["PortalUrl"] = str(redirect)
        out["Body"] = body
        out["Reason"] = "HTML redirect"
        return out
    forms = get_html_forms(body, normalized)
    if any(form and form.get("HasPassword") for form in forms):
        out["Status"] = "Captive"
        out["PortalUrl"] = normalized
        out["Body"] = body
        out["Reason"] = "Password form"
        return out
    if 200 <= code < 300:
        out["Status"] = "Online"
        out["Reason"] = f"HTTP {code}"
        return out
    out["Status"] = "Failed"
    out["Reason"] = f"HTTP {code}"
    out["Retryable"] = 500 <= code < 600
    return out


def get_connectivity_status(
    probe_url: str,
    probe_ip_url: Optional[str] = None,
    timeout_ms: int = 5000,
    retries: int = 1,
    retry_delay_ms: int = 1000,
) -> dict:
    retries = max(0, int(retries))
    first = None
    for attempt in range(retries + 1):
        result = probe_once(probe_url, timeout_ms)
        if attempt == 0:
            first = result
        if result.get("Status") != "Failed" or not result.get("Retryable"):
            first = result
            break
        if attempt < retries and retry_delay_ms > 0:
            time.sleep(retry_delay_ms / 1000.0)
    if (
        first is not None
        and first.get("Status") == "Failed"
        and first.get("Retryable")
        and probe_ip_url
        and str(probe_ip_url).strip()
    ):
        fallback = probe_once(probe_ip_url, timeout_ms)
        if fallback.get("Status") in ("Online", "Captive"):
            return {
                "Status": fallback.get("Status"),
                "PortalUrl": fallback.get("PortalUrl"),
                "Body": fallback.get("Body"),
                "Reason": fallback.get("Reason"),
                "ProbeUrl": fallback.get("ProbeUrl"),
            }
    if first is None:
        first = {
            "Status": "Failed",
            "PortalUrl": None,
            "Body": None,
            "Reason": "No probe result.",
            "ProbeUrl": str(probe_url or ""),
        }
    return {
        "Status": first.get("Status"),
        "PortalUrl": first.get("PortalUrl"),
        "Body": first.get("Body"),
        "Reason": first.get("Reason"),
        "ProbeUrl": first.get("ProbeUrl"),
    }


def find_portal(
    candidate_urls: Optional[Sequence[str]],
    allowed_hosts: Optional[Sequence[str]] = None,
    timeout_ms: int = 4000,
    max_total_seconds: int = 30,
) -> Optional[dict]:
    extra = _normalize_extra_hosts(allowed_hosts)
    if candidate_urls is None:
        return None
    if max_total_seconds < 5:
        max_total_seconds = 5
    deadline = time.monotonic() + max_total_seconds
    for candidate in candidate_urls:
        if time.monotonic() >= deadline:
            break
        if candidate is None or not str(candidate).strip():
            continue
        cand_url = normalize_absolute_url(str(candidate).strip())
        if cand_url is None:
            continue
        cand_host = get_url_host(cand_url)
        if not cand_host or not test_allowed_portal_host(cand_host, extra):
            continue
        try:
            jar = http.cookiejar.CookieJar()
            resp = portal_request(
                cand_url,
                method="GET",
                cookie_jar=jar,
                timeout_ms=timeout_ms,
                extra_hosts=extra,
                deadline=deadline,
            )
            if not resp or not resp.get("Ok"):
                continue
            final_url = str(resp.get("Url") or cand_url)
            body = str(resp.get("Body") or "")
            is_portal = test_sophos_page(final_url, body)
            if not is_portal:
                redirect = get_html_redirect(body, final_url)
                if redirect and redirect.strip():
                    is_portal = True
            if not is_portal:
                forms = get_html_forms(body, final_url)
                if any(form and form.get("HasPassword") for form in forms):
                    is_portal = True
            if is_portal:
                return {"Url": final_url, "Body": body}
        except Exception:
            continue
    return None


def get_allowed_portal_hosts(config: Optional[dict], state: Optional[dict]) -> list[str]:
    hosts: list[str] = []
    seen: set[str] = set()
    config_host = ""
    if config and is_valid_http_url(config.get("PortalUrl")):
        host = get_url_host(config.get("PortalUrl"))
        if host:
            config_host = host
            lk = host.lower()
            if lk not in seen:
                seen.add(lk)
                hosts.append(host)
    if state and is_valid_http_url(state.get("LearnedPortalUrl")):
        host = get_url_host(state.get("LearnedPortalUrl"))
        if host:
            extra = [config_host] if config_host else []
            if test_host_allowed_by_core(host, extra):
                lk = host.lower()
                if lk not in seen:
                    seen.add(lk)
                    hosts.append(host)
    return hosts


def _add_candidate(candidates: list[str], seen: set[str], url: object) -> None:
    if not url or not str(url).strip():
        return
    normalized = normalize_absolute_url(str(url).strip())
    if normalized is None:
        return
    key = normalized.lower()
    if key in seen:
        return
    seen.add(key)
    candidates.append(normalized)


def get_portal_candidates(
    config: dict,
    state: Optional[dict],
    addresses: Iterable[str],
    allowed_hosts: Optional[Sequence[str]] = None,
) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()
    if state and is_valid_http_url(state.get("LearnedPortalUrl")):
        host = get_url_host(state.get("LearnedPortalUrl"))
        if host and test_host_allowed_by_core(host, allowed_hosts):
            _add_candidate(candidates, seen, state.get("LearnedPortalUrl"))
    if config:
        _add_candidate(candidates, seen, config.get("PortalUrl"))
    for address in addresses or []:
        addr = str(address).strip()
        if not addr:
            continue
        _add_candidate(candidates, seen, f"http://{addr}:8002/")
        _add_candidate(candidates, seen, f"http://{addr}:8000/")
        _add_candidate(candidates, seen, f"http://{addr}/")
    return candidates


def invoke_portal_login(
    portal_url: str,
    username: str,
    password: str,
    allowed_hosts: Optional[Sequence[str]] = None,
    fallback_pfsense_url: Optional[str] = None,
    probe_url: Optional[str] = None,
    probe_ip_url: Optional[str] = None,
    timeout_ms: int = 6000,
    verify_delay_ms: int = 1200,
    max_total_seconds: int = 90,
) -> dict:
    username = "" if username is None else str(username)
    password = "" if password is None else str(password)
    start_url = "" if portal_url is None else str(portal_url)
    extra = _normalize_extra_hosts(allowed_hosts)
    result = {
        "Success": False,
        "Message": "",
        "PageUrl": start_url,
        "Submitted": False,
    }
    start_resolved = normalize_absolute_url(start_url)
    if start_resolved is None:
        result["Message"] = "Invalid portal URL."
        return result
    result["PageUrl"] = start_resolved
    if max_total_seconds < 5:
        max_total_seconds = 5
    overall_deadline = time.monotonic() + max_total_seconds
    request_deadline = overall_deadline - 8
    if request_deadline <= time.monotonic():
        request_deadline = overall_deadline - 1
    start_host = get_url_host(start_resolved) or ""
    if not test_allowed_portal_host(start_host, extra):
        result["Message"] = f"Portal host not allowed: {start_host}"
        return result
    if not probe_url or not str(probe_url).strip():
        probe_url = DEFAULT_PROBE_URL
    if not probe_ip_url or not str(probe_ip_url).strip():
        probe_ip_url = DEFAULT_PROBE_IP_URL
    try:
        cookie_jar = http.cookiejar.CookieJar()
        current_url = start_resolved
        body: Optional[str] = None
        submitted = False
        page_url: Optional[str] = None
        rejected = False
        no_form = False
        failure_message = ""
        terms_signatures: set[str] = set()
        for _ in range(8):
            if time.monotonic() >= request_deadline:
                failure_message = "Login timed out."
                break
            if body is None:
                resp = portal_request(
                    current_url,
                    method="GET",
                    cookie_jar=cookie_jar,
                    timeout_ms=timeout_ms,
                    extra_hosts=extra,
                    deadline=request_deadline,
                )
                if not resp.get("Ok"):
                    no_form = True
                    failure_message = "Portal request failed: " + str(resp.get("Error") or "")
                    break
                current_url = str(resp.get("Url") or current_url)
                body = str(resp.get("Body") or "")
            page_host = get_url_host(current_url)
            if not page_host or not test_allowed_portal_host(page_host, extra):
                no_form = True
                break
            if test_sophos_page(current_url, body):
                try:
                    s_part = urlsplit(current_url)
                    endpoint = f"{s_part.scheme}://{s_part.netloc}/login.xml"
                except Exception:
                    endpoint = ""
                endpoint_host = get_url_host(endpoint)
                if not endpoint_host or not test_allowed_portal_host(endpoint_host, extra):
                    failure_message = "Portal login endpoint not allowed."
                    break
                page_url = current_url
                ms = int(time.time() * 1000)
                sophos_body = (
                    "mode=191&username=" + quote(username, safe="")
                    + "&password=" + quote(password, safe="")
                    + "&a=" + str(ms)
                    + "&producttype=0"
                )
                submitted = True
                resp = portal_request(
                    endpoint,
                    method="POST",
                    body=sophos_body,
                    cookie_jar=cookie_jar,
                    referer=current_url,
                    timeout_ms=timeout_ms,
                    extra_hosts=extra,
                    deadline=request_deadline,
                )
                if not resp.get("Ok"):
                    failure_message = "Portal request failed: " + str(resp.get("Error") or "")
                    break
                resp_body = str(resp.get("Body") or "")
                sophos_message = get_sophos_message(resp_body)
                if sophos_message and not re.search(
                    r"(?i)signed\s+in|logged\s+in|logged\s+on|success|welcome",
                    sophos_message,
                ):
                    rejected = True
                    failure_message = "Portal rejected the credentials."
                if test_login_failure_html(resp_body):
                    rejected = True
                    failure_message = "Portal rejected the credentials."
                break
            forms = get_html_forms(body, current_url)
            pw_form = next((form for form in forms if form and form.get("HasPassword")), None)
            if pw_form is not None:
                if submitted:
                    break
                form_page_url = current_url
                page_url = form_page_url
                action_url = str(pw_form.get("Action") or "")
                action_host = get_url_host(action_url)
                if not action_host or not test_allowed_portal_host(action_host, extra):
                    failure_message = "Portal action host not allowed."
                    break
                fill = get_html_form_body(pw_form, username, password)
                submitted = True
                if str(pw_form.get("Method", "")).lower() == "get":
                    submit_url = join_url_query(action_url, fill)
                    resp = portal_request(
                        submit_url,
                        method="GET",
                        cookie_jar=cookie_jar,
                        referer=form_page_url,
                        timeout_ms=timeout_ms,
                        extra_hosts=extra,
                        deadline=request_deadline,
                    )
                else:
                    resp = portal_request(
                        action_url,
                        method="POST",
                        body=fill,
                        cookie_jar=cookie_jar,
                        referer=form_page_url,
                        timeout_ms=timeout_ms,
                        extra_hosts=extra,
                        deadline=request_deadline,
                    )
                if not resp.get("Ok"):
                    failure_message = "Portal request failed: " + str(resp.get("Error") or "")
                    break
                current_url = str(resp.get("Url") or action_url)
                body = str(resp.get("Body") or "")
                if test_login_failure_html(body):
                    rejected = True
                    failure_message = "Portal rejected the credentials."
                    break
                continue
            redirect = get_html_redirect(body, current_url)
            if redirect and redirect.strip():
                redirect_host = get_url_host(redirect)
                if not redirect_host or not test_allowed_portal_host(redirect_host, extra):
                    no_form = True
                    break
                current_url = normalize_absolute_url(redirect) or redirect
                body = None
                continue
            if not submitted and forms:
                form0 = None
                for candidate_form in forms:
                    if candidate_form is not None and not test_logout_form(candidate_form):
                        form0 = candidate_form
                        break
                if form0 is None:
                    no_form = True
                    break
                action_url = str(form0.get("Action") or "")
                action_host = get_url_host(action_url)
                if not action_host or not test_allowed_portal_host(action_host, extra):
                    failure_message = "Portal action host not allowed."
                    break
                sig = str(form0.get("Method", "")).lower() + " " + action_url
                if sig in terms_signatures:
                    no_form = True
                    break
                terms_signatures.add(sig)
                fill = get_html_form_body(form0, username, password)
                if str(form0.get("Method", "")).lower() == "get":
                    submit_url = join_url_query(action_url, fill)
                    resp = portal_request(
                        submit_url,
                        method="GET",
                        cookie_jar=cookie_jar,
                        referer=current_url,
                        timeout_ms=timeout_ms,
                        extra_hosts=extra,
                        deadline=request_deadline,
                    )
                else:
                    resp = portal_request(
                        action_url,
                        method="POST",
                        body=fill,
                        cookie_jar=cookie_jar,
                        referer=current_url,
                        timeout_ms=timeout_ms,
                        extra_hosts=extra,
                        deadline=request_deadline,
                    )
                if not resp.get("Ok"):
                    failure_message = "Portal request failed: " + str(resp.get("Error") or "")
                    break
                current_url = str(resp.get("Url") or action_url)
                body = str(resp.get("Body") or "")
                if test_login_failure_html(body):
                    rejected = True
                    failure_message = "Portal rejected the credentials."
                    break
                continue
            no_form = True
            break
        if not submitted and time.monotonic() < request_deadline and fallback_pfsense_url:
            fb_resolved = normalize_absolute_url(fallback_pfsense_url)
            fb_host = get_url_host(fb_resolved) if fb_resolved else None
            if fb_resolved and fb_host and test_allowed_portal_host(fb_host, extra):
                page_url = fb_resolved
                fb_body = (
                    "auth_user=" + quote(username, safe="")
                    + "&auth_pass=" + quote(password, safe="")
                    + "&redirurl=" + quote(str(probe_url or ""), safe="")
                    + "&accept=Login"
                )
                submitted = True
                resp = portal_request(
                    fb_resolved,
                    method="POST",
                    body=fb_body,
                    cookie_jar=cookie_jar,
                    timeout_ms=timeout_ms,
                    extra_hosts=extra,
                    deadline=request_deadline,
                )
                if not resp.get("Ok"):
                    failure_message = "Portal request failed: " + str(resp.get("Error") or "")
                else:
                    fb_response_body = str(resp.get("Body") or "")
                    if test_login_failure_html(fb_response_body):
                        rejected = True
                        failure_message = "Portal rejected the credentials."
                    else:
                        fb_redirect = get_html_redirect(fb_response_body, str(resp.get("Url") or fb_resolved))
                        if fb_redirect and fb_redirect.strip():
                            fb_redirect_host = get_url_host(fb_redirect)
                            if fb_redirect_host and test_allowed_portal_host(fb_redirect_host, extra):
                                fb_follow = portal_request(
                                    fb_redirect,
                                    method="GET",
                                    cookie_jar=cookie_jar,
                                    referer=str(resp.get("Url") or fb_resolved),
                                    timeout_ms=timeout_ms,
                                    extra_hosts=extra,
                                    deadline=request_deadline,
                                )
                                if fb_follow.get("Ok") and test_login_failure_html(str(fb_follow.get("Body") or "")):
                                    rejected = True
                                    failure_message = "Portal rejected the credentials."
        if verify_delay_ms > 0:
            remaining = overall_deadline - time.monotonic()
            sleep_s = min(verify_delay_ms / 1000.0, max(0.0, remaining))
            if sleep_s > 0:
                time.sleep(sleep_s)
        probe_timeout_ms = timeout_ms
        remaining_ms = int((overall_deadline - time.monotonic()) * 1000)
        if remaining_ms < probe_timeout_ms:
            probe_timeout_ms = max(500, remaining_ms)
        probe = get_connectivity_status(
            probe_url or DEFAULT_PROBE_URL,
            probe_ip_url or DEFAULT_PROBE_IP_URL,
            timeout_ms=probe_timeout_ms,
            retries=0,
        )
        success = probe.get("Status") == "Online"
        if success:
            message = "Signed in."
        elif rejected:
            message = "Portal rejected the credentials."
        elif submitted:
            message = "Submitted, but still offline."
        elif no_form or not failure_message:
            message = f"No login form found on {start_host}."
        else:
            message = failure_message
        if not page_url:
            page_url = start_resolved
        result["Success"] = bool(success)
        result["Message"] = message
        result["PageUrl"] = str(page_url)
        result["Submitted"] = bool(submitted)
        return result
    except Exception as exc:
        result["Message"] = "Login failed: " + get_error_text(exc)
        return result
