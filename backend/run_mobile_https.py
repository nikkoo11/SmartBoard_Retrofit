"""Hotspot-only mobile authentication listener. Run with backend/venv and -B."""
import ipaddress
import logging
import os
from pathlib import Path
import sys

import uvicorn

HOST = "192.168.137.1"
PORT = 8443
NETWORK = ipaddress.ip_network("192.168.137.0/24")
PHYSICAL = Path(os.environ["LOCALAPPDATA"]) / "SmartBoardPhysical"
TLS = PHYSICAL / "BT33B"
ROUTES = {
    "/api/health/": "GET",
    "/api/csrf-token/": "GET",
    "/api/auth/login/": "POST",
    "/api/auth/me/": "GET",
    "/api/my-classes/": "GET",
    "/api/auth/logout/": "POST",
}


def load_application():
    sys.path.insert(0, str(PHYSICAL))
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.mobile_https"
    from config.asgi import application
    from django.conf import settings as s

    if not all((
        s.SETTINGS_MODULE == "config.mobile_https",
        s.DATABASES["default"]["NAME"] == "smartboard_physical_db",
        not s.DEBUG, not s.MOBILE_CONTROLLER_ENABLED,
        s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE,
        s.SESSION_COOKIE_HTTPONLY, s.CSRF_COOKIE_HTTPONLY,
        s.SESSION_COOKIE_SAMESITE == s.CSRF_COOKIE_SAMESITE == "Lax",
        s.ALLOWED_HOSTS == [HOST],
        s.CSRF_TRUSTED_ORIGINS == [f"https://{HOST}:{PORT}"],
        s.SECURE_PROXY_SSL_HEADER is None,
        not s.REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"],
        "apps.core.mobile_session.MobileSessions" in s.MIDDLEWARE,
        "django.contrib.auth.middleware.AuthenticationMiddleware" in s.MIDDLEWARE,
        "django.middleware.csrf.CsrfViewMiddleware" in s.MIDDLEWARE,
        not s.SECRET_KEY_FALLBACKS, s.SESSION_COOKIE_AGE == 28800,
        s.SESSION_ENGINE == "django.contrib.sessions.backends.db",
        s.LOGIN_LIMIT_DIRECTORY == PHYSICAL / "BT33C",
        s.SESSION_COOKIE_DOMAIN is None, s.CSRF_COOKIE_DOMAIN is None,
        s.ROOT_URLCONF == "config.mobile_urls",
    )):
        raise RuntimeError("Unexpected mobile HTTPS configuration")

    return restricted(application)


def restricted(application):
    from django.conf import settings
    from apps.core.board_association import METHODS, MAX_BODY

    routes = ROUTES.copy()
    prefix = "/api/controller/association/"
    if settings.BOARD_IDENTITY_ENABLED:
        routes.update({prefix + name + "/": method for name, method in METHODS.items()})

    async def probe(scope, receive, send):
        headers = dict(scope["headers"])
        path = scope["path"]
        names = [name for name, _ in scope["headers"]]
        board = path == prefix + "prove/"
        identity = path.startswith(prefix)
        length = headers.get(b"content-length", b"0")
        if (scope["scheme"] != "https"
                or ipaddress.ip_address(scope["client"][0]) not in NETWORK
                or headers.get(b"host") != f"{HOST}:{PORT}".encode()
                or any(names.count(n) > 1 for n in (b"cookie", b"host", b"origin", b"x-csrftoken"))
                or routes.get(path) != scope["method"]
                or scope.get("raw_path", path.encode()) != path.encode()
                or scope["query_string"] or names.count(b"authorization") != int(board)
                or (board and any(n in headers for n in (b"cookie", b"x-csrftoken")))
                or (identity and (
                    any(b"_" in n for n in names)
                    or names.count(b"content-type") > 1
                    or names.count(b"content-length") > 1 or b"transfer-encoding" in headers
                    or not length.isdigit() or len(length) > 4 or int(length) > MAX_BODY
                    or (scope["method"] == "POST") != (int(length) > 0)))
                or (path == "/api/health/" and b"cookie" in headers)):
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"cache-control", b"no-store"),
                                    (b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"code":"request_denied"}'})
            return

        async def no_store(event):
            if event["type"] == "http.response.start":
                event["headers"].append((b"cache-control", b"no-store"))
            await send(event)

        await application(scope, receive, no_store)

    return probe


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    app = load_application()
    if sys.argv[1:] == ["--check"]:
        print("Physical DB, TLS settings, mobile boundary and cookies verified.")
    else:
        if not (PHYSICAL / "BT33C" / "verified-deployment").is_file():
            raise SystemExit("C2 security verification pending; authentication listener not started.")
        uvicorn.run(app, host=HOST, port=PORT, proxy_headers=False, ws="none",
                    lifespan="off", access_log=False, log_config=None,
                    server_header=False, workers=1, limit_concurrency=16,
                    ssl_keyfile=TLS / "server.key", ssl_certfile=TLS / "server.pem")
