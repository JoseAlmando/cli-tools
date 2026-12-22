"""The configured server and HTTPS requests to it: the token never leaves that server and redirects are not
followed."""
import http.client
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from cli_tools.core.credentials import read_json_file
from cli_tools.core.errors import MESSAGE_KEYS, HttpError, ToolError, error_detail


def validate_base_url(url, var):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ToolError(f"{var} must be https://server (it is {url!r})")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ToolError(f"{var} cannot carry a user, query or fragment ({url!r})")
    return url.rstrip("/")


def resolve_url(cli_url, env_url, credentials_file, prog, var):
    """The server: login's --url, otherwise the environment variable, otherwise the last session's."""
    if cli_url:
        return validate_base_url(cli_url, var)
    if env_url:
        return validate_base_url(env_url, var)
    saved = read_json_file(credentials_file)
    if not isinstance(saved, dict) or not saved.get("url"):
        raise ToolError(f"No server configured; use {prog} login --url https://server or set {var}")
    return validate_base_url(saved["url"], var)


PATH_SAFE = "/%:@!$&'()*+,;=-._~"
QUERY_SAFE = PATH_SAFE + "?"


def check_segments(path):
    """A . or .. segment (encoded too) would leave the API's prefix on the server; the query part may hold them."""
    if any(urllib.parse.unquote(part) in (".", "..") for part in path.partition("?")[0].split("/")):
        raise ToolError(f"Paths cannot have . or .. segments (got {path!r})")


def safe_path(path):
    check_segments(path)
    route, mark, query = path.partition("?")
    return urllib.parse.quote(route, safe=PATH_SAFE) + mark + urllib.parse.quote(query, safe=QUERY_SAFE)


def api_url(base, path, prefix="/api/v1/"):
    """Only paths relative to the API: the token never leaves the configured server, nor the API's prefix."""
    if "://" in path or path.startswith("//") or "\\" in path:
        raise ToolError(f"Only paths relative to {base}{prefix} are accepted (got {path!r})")
    check_segments(path)
    return f"{base}{prefix}{path.lstrip('/')}"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib forwards Authorization when it follows a redirect, so redirects are not followed
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def ssl_context(cacert):
    ctx = ssl.create_default_context()
    if cacert and Path(cacert).is_file():
        try:
            ctx.load_verify_locations(str(cacert))
        except ssl.SSLError as e:
            raise ToolError(f"The certificate {cacert} is not valid: {e}") from None
    return ctx


def send(req, cacert):
    """Returns (status, body, headers). Raises HttpError or ToolError; never exits the program."""
    server = urllib.parse.urlsplit(req.full_url).hostname
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_context(cacert)), NoRedirect)
    try:
        with opener.open(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", "replace"), dict(e.headers)) from None
    except urllib.error.URLError as e:
        raise ToolError(f"Cannot connect to {server}: {e.reason}") from None
    except OSError as e:  # includes TimeoutError
        raise ToolError(f"Network error with {server}: {e}") from None
    except http.client.InvalidURL as e:  # e.g. a space in the path
        raise ToolError(str(e)) from None
    except ValueError:
        # http.client rejects a header with a line break, and its message would show the value: the token
        raise ToolError(f"The request to {server} was not sent: a header has a character HTTP does not allow "
                        "(a line break in the token?)") from None


def json_request(method, url, body, token, cacert, headers=None):
    req = urllib.request.Request(url, data=body.encode("utf-8") if isinstance(body, str) else body, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    return send(req, cacert)


def parse_json(raw, what):
    try:
        return json.loads(raw)
    except ValueError:
        raise ToolError(f"{what}: the server did not return JSON ({error_detail(raw)})") from None


def token_json(ask, what):
    """The JSON of a login or a renewal, which ask() sends. Its answer may hold a token, and errors end up in terminals
    and logs, so here they never quote it: of a refusal, only the texts meant for people are kept."""
    try:
        _, raw, _ = ask()
    except HttpError as e:
        raise HttpError(e.status, _reasons(e)) from None
    try:
        return json.loads(raw)
    except ValueError:
        raise ToolError(f"{what}: the server did not return JSON") from None


def _reasons(refusal):
    try:
        data = json.loads(refusal.body)
    except ValueError:
        data = None
    reasons = {}
    for key, value in data.items() if isinstance(data, dict) else ():
        if isinstance(value, list) and key in (*MESSAGE_KEYS, "username", "email", "non_field_errors"):
            value = [text for text in value if isinstance(text, str) and text]
        elif key not in MESSAGE_KEYS or not isinstance(value, str):
            continue
        if value:
            reasons[key] = value
    if reasons:
        return json.dumps(reasons, ensure_ascii=False)
    return f"the answer to status {refusal.status} is not shown: it may hold a token"
