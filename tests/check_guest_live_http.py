"""End-to-end checks on the isolated guest server; standard library only.

Run from the repository root: python tests/check_guest_live_http.py
Never targets port 8000. Local corpus excerpts are read, not modified.
"""
import concurrent.futures
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

BASE = "http://127.0.0.1:8001"
WORD = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*", re.UNICODE)


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = ""
        _, html = self.call("/guest/legacy-form")
        self.csrf = re.search(r'data-csrf="([^"]+)"', html).group(1)

    def call(self, path, method="GET", body=None, expected=200, csrf=True):
        headers = {"Content-Type": "application/json"}
        if csrf:
            headers["X-Guest-CSRF"] = self.csrf
        request = urllib.request.Request(BASE + path, method=method, headers=headers,
                                         data=json.dumps(body).encode() if body is not None else None)
        try:
            response = self.opener.open(request, timeout=60)
        except urllib.error.HTTPError as exc:
            response = exc
        data = response.read().decode("utf-8")
        assert response.status == expected, (path, response.status, data[:400])
        return response, json.loads(data) if "application/json" in response.headers.get("Content-Type", "") else data

    def start(self):
        self.call("/guest/start", "POST", {"consent": True})

    def form(self, path, fields, expected=200):
        request = urllib.request.Request(BASE + path, data=urlencode(fields).encode())
        try:
            response = self.opener.open(request, timeout=60)
        except urllib.error.HTTPError as exc:
            response = exc
        data = response.read().decode("utf-8")
        assert response.status == expected, (path, response.status, data[:400])
        return response, data

    def add(self, texts=(), dictionaries=(), expected=200):
        return self.call("/guest/materials", "POST", {"consent": True, "texts": list(texts),
                         "dictionaries": list(dictionaries), "stopwords": "и, в, на, это"}, expected)[1]

    def wait(self):
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            state = self.call("/guest/status")[1]
            assert not any(j["status"] == "error" for j in state["jobs"]), state["jobs"]
            if not state["busy"]:
                return state
            time.sleep(1)
        raise AssertionError("Guest analysis timed out")

    def end(self):
        if self.call("/guest/status")[1]["active"]:
            self.call("/guest/end", "POST")


def excerpt(name, n):
    content = (Path(__file__).resolve().parents[1] / "data" / "raw" / name).read_text(encoding="utf-8-sig")
    matches = list(WORD.finditer(content))
    return content[:matches[n - 1].end()]


def extra_tools(client, other):
    for path, marker in (
        ("/guest/analysis?tab=geo", "Места на карте"),
        ("/guest/analysis?tab=entities", "Указатель имён"),
        ("/guest/analysis/entities-index?tab=entities", "Найдено:"),
        ("/guest/analysis?tab=profile&dictionary_id=1&noprop=1", "Портрет слова"),
        ("/guest/texts/1/stats?noprop=1&stop=ru", "Не учитывать имена собственные"),
    ):
        _, body = client.call(path)
        assert marker in body, path
        if "tab=profile" in path:
            assert all(link.startswith("profile.") for link in re.findall(r'href="/export/([^"]+)', body))
        else:
            assert "/export/" not in body, path
    _, stats = other.call("/guest/texts/1/stats")
    assert "лексическое разнообразие" in stats and "Частотный словарь" in stats
    client.call("/guest/api/entities/mentions?" + urlencode({"name": "Севастополь"}))
    client.form("/guest/stopwords", {"name": "Проверка изоляции", "words": "море"}, expected=403)
    _, body = client.form("/guest/stopwords", {
        "name": "Проверка изоляции", "words": "море", "with_builtin": "1", "token": client.csrf,
    })
    list_id = re.search(r'action="/guest/stopwords/(\d+)"[^>]*>\s*<input[^>]*>\s*'
                        r'<div class="row"><div><label>Название</label><input[^>]+value="Проверка изоляции"', body).group(1)
    assert "Проверка изоляции" not in other.call("/guest/stopwords")[1]
    client.form(f"/guest/stopwords/{list_id}", {
        "name": "Обновлённый список", "words": "река, лес", "token": client.csrf,
    })
    assert "Обновлённый список" in client.call("/guest/analysis?tab=profile")[1]
    client.form(f"/guest/stopwords/{list_id}/delete", {"token": client.csrf})
    assert "Обновлённый список" not in client.call("/guest/stopwords")[1]


def remembered_selection():
    guest = Client()
    guest.start()
    try:
        guest.call("/analysis?corpus_id=&stop=ru&noprop=1")
        guest.form("/dictionaries", {"name": "Проверка сохранённых фильтров", "words": "море"})
        for path in ("/analysis", "/dashboard"):
            response, _ = guest.call(path)
            query = parse_qs(urlsplit(response.url).query, keep_blank_values=True)
            assert query["corpus_id"] == [""] and query["stop"] == ["ru"] and query["noprop"] == ["1"], query
        response, _ = guest.call("/analysis?stop=ru&noprop=1&stop=&noprop=1&texts=1&texts=2")
        query = parse_qs(urlsplit(response.url).query, keep_blank_values=True)
        assert query["stop"] == [""] and query["noprop"] == ["1"] and query["texts"] == ["1", "2"], query
    finally:
        guest.end()


def zipf_concordance():
    guest = Client()
    try:
        guest.start()
        guest.add([{"body": "Море, море! " * 11 + "Лес."}, {"body": "Море и горы."}])
        guest.wait()
        page = guest.call("/texts/1/stats")[1]
        assert 'class="guest-register" href="/register" target="_blank"' in page
        before = guest.call("/guest/status")[1]["texts"]
        form = guest.call("/register")[1]
        assert 'name="full_name"' in form and 'class="guest-register"' not in form
        assert guest.call("/guest/status")[1]["texts"] == before
        path = "/api/texts/1/zipf/1"
        first = guest.call(path)[1]
        assert first["lemma"] == "море" and first["count"] == 22
        assert len(first["items"]) == 20
        assert first["items"][0]["match"] == "Море" and first["items"][1]["match"] == "море"
        second = guest.call(path + "?page=2")[1]
        assert second["offset"] == 20 and len(second["items"]) == 2
        guest.call(path + "?page=3", expected=404)
        guest.call("/api/texts/1/zipf/0", expected=404)
        assert not guest.call("/guest/status")[1]["dictionaries"]
        print("Zipf concordance OK")
    finally:
        guest.end()


def quick_analysis():
    guest = Client()
    try:
        token = re.search(r'name="token" value="([^"]+)"', guest.call("/analysis/quick")[1]).group(1)
        fields = {"token": token, "consent": "true", "title": "Быстрая проверка"}
        guest.form("/analysis/quick", {**fields, "body": "слово " * 10001}, expected=422)
        guest.form("/analysis/quick", {**fields, "body": "текст", "dictionary": " ".join(
            f"слово{i}" for i in range(21))}, expected=422)
        assert guest.call("/guest/status")[1]["active"] is False
        response, _ = guest.form("/analysis/quick", {
            **fields, "body": "Лес шумел. Река текла. " * 2500,
        })
        assert "/texts/1/stats?quick=1" in response.url
        state = guest.wait()
        assert state["texts"][0]["count"] == 10000 and state["dictionaries"] == []
        response, _ = guest.form("/analysis/quick", {
            **fields, "body": "В Москве видели море. Пётр вернулся в Петербург.",
            "dictionary": "море река МОРЕ",
        })
        assert "/texts/2/stats?quick=1&dictionary_id=1" in response.url
        state = guest.wait()
        assert state["texts"][0]["title"] == "Быстрая проверка" and state["dictionaries"][0]["count"] == 2
        assert "Анализ со словарём" in guest.call("/texts/2/stats?quick=1&dictionary_id=1")[1]
        assert "Быстрая проверка" in guest.call("/guest/overview")[1]
        guest.form("/guest/analysis/profile", {"word": "видеть", "token": guest.csrf})
        assert guest.wait()["dictionaries"][1]["count"] == 1
        _, profile = guest.call("/guest/analysis?tab=profile&dictionary_id=2")
        assert "Синтаксические роли слова" in profile
        from html import unescape

        url = unescape(re.search(r'href="(/export/profile.json[^"]+)"', profile).group(1))
        assert guest.call(url)[1]["parameters"]["Слово"] == "видеть"
        guest.call("/ui/classic")
        classic = guest.call("/analysis?tab=profile&dictionary_id=2")[1]
        assert "/export/profile.xlsx" in classic and "/export/profile.csv" in classic
        assert guest.call(unescape(re.search(r'href="(/export/profile.json[^"]+)"', classic).group(1)))[1]["Роли"]
        guest.call("/ui/v2")
        guest.form("/analysis/quick", {**fields, "body": "Ветер дул. Волна шла. " * 2500})
        used = sum(text["count"] for text in guest.wait()["texts"])
        available = 25000 - used
        guest.add([{"body": "слово " * (available + 1)}], expected=422)
        accepted = guest.add([{"body": "слово " * available}])
        assert sum(text["count"] for text in accepted["texts"]) == 25000
    finally:
        guest.end()


def main():
    remembered_selection()
    print("Saved guest analysis filters restore without a redirect loop: OK", flush=True)
    clients = [Client(), Client()]
    a, b = clients
    try:
        a.call("/guest/start", "POST", {"consent": True}, expected=403, csrf=False)
        a.call("/guest/start", "POST", {"consent": False}, expected=422)
        token = re.search(r'name="token" value="([^"]+)"', a.call("/login")[1]).group(1)
        response, overview = a.form("/guest/enter", {"token": token})
        assert response.url == BASE + "/" and 'href="/texts"' in overview and 'data-feedback' not in overview
        b.start()
        a.add([{"title": "Too long", "body": "слово " * 10001}], expected=422)
        a.add(dictionaries=[{"body": " ".join(f"слово{i}" for i in range(21))}], expected=422)
        a.add([{"body": "..."}], expected=422)
        a.add([{"body": "Текст\u0000с нулевым символом"}], expected=422)
        assert a.call("/guest/status")[1]["texts"] == []
        for path in ("/texts", "/analysis?tab=geo", "/analysis?tab=entities", "/dashboard", "/jobs", "/api/jobs"):
            a.call(path)
        a.call("/texts/1", expected=404)
        for path in ("/export/frequency.csv", "/export/text/1/stats.xlsx", "/export/feedback.xlsx", "/feedback"):
            a.call(path, expected=403)
        print("Server limits, consent, CSRF, shared tools and export restrictions: OK", flush=True)

        # 10000-word boundary + two real excerpts, a no-hit dictionary and ordinary words.
        texts = [{"title": "Севастопольские рассказы — 10000 слов", "body": excerpt("3.txt", 10000)},
                 {"title": "Отцы и дети — отрывок", "body": excerpt("7.txt", 700)},
                 {"title": "Вишнёвый сад — отрывок", "body": excerpt("22.txt", 700)}]
        dicts = [{"title": "Слова исследования", "body": "человек, дом, день, ночь, море, город, солдат, жизнь, время, слово, рука, глаз, лицо, голос, земля, вода, небо, лес, солнце, дорога"},
                 {"title": "Без вхождений", "body": "нейрокомпьютер"}]
        a.add(texts, dicts)
        a.wait()
        print("Real texts: 10000 + 700 + 700 words analyzed and dictionaries matched", flush=True)
        a.add([{"title": "Четвёртый", "body": "Река впадает в море."}, {"title": "Пятый", "body": "Человек смотрит на море."}],
              [{"title": f"Словарь {i}", "body": "море"} for i in range(3)])
        state = a.wait()
        assert len(state["texts"]) == 5 and len(state["dictionaries"]) == 5
        a.add([{"body": "Шестой текст."}], expected=422)
        a.add(dictionaries=[{"body": "шестой"}], expected=422)
        assert b.call("/guest/status")[1]["texts"] == []
        b.call("/guest/texts/1/stats", expected=404)
        b.call("/guest/dashboard?dictionary_id=1", expected=404)
        b.add([{"title": "Только второй гость", "body": "Лес шумит. Ветер качает деревья."}])
        b.wait()
        assert "Севастополь" not in b.call("/guest/overview")[1]
        assert "Только второй гость" not in a.call("/guest/overview")[1]
        assert "Севастополь" not in b.call("/texts")[1]
        assert "Только второй гость" not in a.call("/texts")[1]
        assert "География" in a.call("/analysis?tab=geo")[1]
        assert "/export/frequency.csv" not in a.call("/analysis?tab=freq")[1]
        assert a.call("/export/overview.csv?dictionary_id=1")[0].headers["Content-Disposition"]
        assert a.call("/export/dashboard.html?dictionary_id=1&cdn=1")[0].headers["Content-Disposition"]
        for path, marker in (("/guest/overview", "Тематическая лексика"),
                             ("/guest/dashboard", "Покрытие словаря"),
                             ("/guest/dashboard?dictionary_id=2", "Слова без вхождений"),
                             ("/guest/texts/1/stats", "Статистический портрет")):
            response, html = a.call(path)
            assert marker in html, path
            assert "/export/" not in html, path
            assert response.headers["Cache-Control"] == "no-store"
        # Removing an item frees its slot; another guest's same numeric IDs stay independent.
        a.call("/guest/materials/texts/5", "DELETE")
        a.call("/guest/texts/5/stats", expected=404)
        a.add([{"title": "Замена пятого текста", "body": "Ветер дует с моря."}])
        a.wait()
        a.call("/guest/materials/dictionaries/5", "DELETE")
        a.add(dictionaries=[{"title": "Замена словаря", "body": "ветер"}])
        a.wait()
        a.call("/static-vendor/plotly.min.js")
        assert "Обзор" in b.call("/guest/dashboard")[1]  # dashboard without dictionary
        extra_tools(a, b)
        zipf_concordance()
        quick_analysis()
        print("Guest tools, stop-list isolation, 10000/10001 quick and 25000/25001 session limits: OK", flush=True)
        print("5/6 text and dictionary boundaries, isolation, results and no-hit/no-dictionary views: OK", flush=True)
        a.call("/guest/feedback", "POST", {"text": "Guest feedback is unavailable"}, expected=403)
        # Concurrent mutations of the same session must not exceed the quota.
        c = Client(); clients.append(c); c.start()
        c.add(dictionaries=[{"body": "лес", "title": str(i)} for i in range(4)])
        c.wait()
        def add_last(i):
            try:
                c.add(dictionaries=[{"body": "река", "title": f"parallel-{i}"}])
                return True
            except AssertionError as exc:
                assert exc.args[0][1] in (409, 422), exc
                return False
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            assert sum(pool.map(add_last, range(2))) == 1
        assert len(c.call("/guest/status")[1]["dictionaries"]) == 5
        a.form("/logout", {})
        a.call("/guest/texts/1/stats", expected=410)
        a.call("/guest/dashboard", expected=410)
        assert b.call("/guest/status")[1]["active"]
        print("Concurrent quota, shared logout and second guest isolation: OK", flush=True)
    finally:
        for client in clients:
            client.end()


if __name__ == "__main__":
    main()
