"""Live integration checks for compose.guest-test.yml only, port 8001."""

import html
import io
import json
import re
import secrets
import time
import zipfile
from urllib.request import Request
from urllib.parse import parse_qs, urlencode, urlsplit

from check_guest_live_http import BASE, Client


def token(body):
    return re.search(r'name="token" value="([^"]+)"', body).group(1)


def registration(admin, guest):
    applicant = Client()
    credentials = {"username": "check-" + secrets.token_hex(5), "password": secrets.token_hex(16)}
    for decision in ("reject", "approve"):
        form = applicant.call("/register")[1]
        version = re.search(r'name="version" value="([^"]+)"', form).group(1)
        fields = dict(credentials, repeat=credentials["password"], token=token(form), version=version,
                      full_name="Тестовый Заявитель", email="test@example.org", organization="Тест",
                      interests="Филология", policy_read="yes", agreement="yes")
        for missing in ("policy_read", "agreement", "email", "full_name", "version"):
            invalid = {**fields, missing: ""}
            assert "Заявка отправлена" not in applicant.form("/register", invalid)[1]
        assert "корректный адрес" in applicant.form("/register", {**fields, "email": "bad"})[1]
        assert "Заявка отправлена" in applicant.form("/register", fields)[1]
        assert "Неверный логин" in applicant.form("/login", credentials)[1]
        page = admin.call("/admin/registrations")[1]
        assert all(value in page for value in ("Тестовый Заявитель", "test@example.org", "Филология", version))
        action = next(re.search(r'action="([^"]+)"', part).group(1)
                      for part in page.split("</form>") if credentials["username"] in part)
        guest.form(action, {"decision": decision, "token": token(page)}, expected=403)
        admin.form(action, {"decision": decision, "token": "bad"}, expected=403)
        assert credentials["username"] not in admin.form(action, {"decision": decision, "token": token(page)})[1]
    assert applicant.form("/login", credentials)[0].url == BASE + "/"
    applicant.call("/admin/registrations", expected=403)
    return applicant


def guest_limits(guest):
    words = ",".join(f"слово{i}" for i in range(21))
    dictionary = Request(BASE + "/dictionaries", data=urlencode({"name": "Проверка", "words": words}).encode(),
                         headers={"Accept": "text/html"})
    data = ('--test\r\nContent-Disposition: form-data; name="files"; filename="long.txt"\r\n'
            'Content-Type: text/plain\r\n\r\n' + "слово " * 10001 + '\r\n--test--\r\n').encode()
    upload = Request(BASE + "/texts/upload", data=data,
                     headers={"Content-Type": "multipart/form-data; boundary=test", "Accept": "text/html"})
    for request in (dictionary, upload):
        with guest.opener.open(request) as response:
            page = response.read().decode()
            assert 'inviteGuest("' in page and 'href="/register"' in page, request.full_url
    state = guest.call("/guest/status")[1]
    assert not state["texts"] and not state["dictionaries"]


def exports(client, role):
    path = "/analysis/quick"
    fields = {"token": token(client.call(path)[1]), "body": "Синее море шумело. Море было синее.",
              "dictionary": "море", "consent": "true", "title": "Проверка экспорта " + secrets.token_hex(3)}
    response, _ = client.form(path, fields)
    dictionary = parse_qs(urlsplit(response.url).query)["dictionary_id"][0]
    query = f"?tab=profile&dictionary_id={dictionary}&negated=1&uncertain=1"
    for _ in range(60):
        page = client.call("/analysis" + query)[1]
        links = [html.unescape(url) for url in re.findall(r'href="(/export/profile\.[^"]+)"', page)]
        if links:
            break
        time.sleep(1)
    assert len(links) == 3, role
    params = urlsplit(links[0]).query
    assert "entry_id=" in params and "negated=1" in params
    context = client.call("/analysis?" + params.replace("tab=profile", "tab=portrait"))[1]
    links.extend(html.unescape(url) for url in re.findall(r'href="(/export/portrait\.[^"]+)"', context))
    assert len(links) == 5, role
    for url in links:
        with client.opener.open(BASE + url) as response:
            assert "attachment" in response.headers["Content-Disposition"]
            data = response.read()
        if ".xlsx?" in url:
            with zipfile.ZipFile(io.BytesIO(data)) as book:
                assert book.testzip() is None
                assert b'<row r="2"' in book.read("xl/worksheets/sheet1.xml")
        elif ".json?" in url:
            profile = json.loads(data)
            assert profile["parameters"]["Слово"] == "море" and profile["Роли"] and profile["Связи"]
        elif ".txt?" in url:
            assert "море" in data.decode().lower()
        else:
            assert "Лемма" in data.decode("utf-8-sig") and len(data.splitlines()) > 1
    print(role, "profile XLSX/CSV/JSON and contexts XLSX/TXT OK", flush=True)


if __name__ == "__main__":
    admin, guest = Client(), Client()
    admin.form("/login", {"username": "admin", "password": "preview-admin-only"})
    guest.start()
    try:
        guest_limits(guest)
        applicant = registration(admin, guest)
        print("Registration and review OK", flush=True)
        for client, role in [(guest, "guest"), (applicant, "registered"), (admin, "admin")]:
            exports(client, role)
    finally:
        guest.end()
