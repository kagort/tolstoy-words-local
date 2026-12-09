"""Smoke check against the isolated preview, using only the Python standard library.

Run: python tests/check_guest_preview_http.py
The target is intentionally fixed to the local preview port, never the working server.
"""

import http.cookiejar
import urllib.error
import urllib.parse
import urllib.request


def main():
    base = "http://127.0.0.1:8001"
    client = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    for path, marker in [("/login", "инструмент для корпусных исследований"), ("/guest-preview", "Гостевой режим")]:
        with client.open(base + path, timeout=15) as response:
            assert response.status == 200
            assert marker in response.read().decode("utf-8"), path
            print(path, "OK")
    with client.open(base + "/texts", timeout=15) as response:
        assert "/login" in response.url
        print("Anonymous /texts: blocked")
    try:
        client.open(base + "/export/feedback.xlsx", timeout=15)
    except urllib.error.HTTPError as error:
        assert error.code == 401
        print("Anonymous export: blocked")
    else:
        raise AssertionError("Anonymous export must be blocked")
    for asset in ("guest-preview.mjs", "guest-rules.mjs", "guest-preview.css"):
        with client.open(base + "/static/" + asset, timeout=15) as response:
            assert response.status == 200
            if asset.endswith(".mjs"):
                assert "javascript" in response.headers.get("Content-Type", "")
            print(asset, "OK")
    body = urllib.parse.urlencode(
        {"username": "admin", "password": "preview-admin-only", "next": "/texts"}
    ).encode()
    with client.open(base + "/login", body, timeout=15) as response:
        assert response.url.endswith("/texts")
        assert response.status == 200
        print("Admin login and /texts: OK")
    with client.open(base + "/guest-preview", timeout=15) as response:
        assert response.status == 200
        assert 'class="side"' not in response.read().decode("utf-8")
        print("Preview after admin login: OK")


if __name__ == "__main__":
    main()
