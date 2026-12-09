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

BASE = "http://127.0.0.1:8001"
WORD = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*", re.UNICODE)


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = ""
        _, html = self.call("/guest")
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
        self.call("/guest/end", "POST")


def excerpt(name, n):
    content = (Path(__file__).resolve().parents[1] / "data" / "raw" / name).read_text(encoding="utf-8-sig")
    matches = list(WORD.finditer(content))
    return content[:matches[n - 1].end()]


def main():
    clients = [Client(), Client()]
    a, b = clients
    try:
        a.call("/guest/start", "POST", {"consent": True}, expected=403, csrf=False)
        a.call("/guest/start", "POST", {"consent": False}, expected=422)
        a.start(); b.start()
        a.add([{"title": "Too long", "body": "слово " * 5001}], expected=422)
        a.add(dictionaries=[{"body": " ".join(f"слово{i}" for i in range(21))}], expected=422)
        a.add([{"body": "..."}], expected=422)
        a.add([{"body": "Текст\u0000с нулевым символом"}], expected=422)
        assert a.call("/guest/status")[1]["texts"] == []
        for path in ("/texts", "/texts/1", "/analysis?tab=collocations", "/dashboard", "/jobs", "/api/jobs",
                     "/export/dashboard.html", "/export/text/1/stats.xlsx", "/export/feedback.xlsx", "/feedback"):
            a.call(path, expected=403)
        a.call("/texts/upload", "POST", {}, expected=403)
        print("Server limits, consent, CSRF, tool/export restrictions: OK", flush=True)

        # 5000-word boundary + two real excerpts, a no-hit dictionary and ordinary words.
        texts = [{"title": "Севастопольские рассказы — 5000 слов", "body": excerpt("3.txt", 5000)},
                 {"title": "Отцы и дети — отрывок", "body": excerpt("7.txt", 700)},
                 {"title": "Вишнёвый сад — отрывок", "body": excerpt("22.txt", 700)}]
        dicts = [{"title": "Слова исследования", "body": "человек, дом, день, ночь, море, город, солдат, жизнь, время, слово, рука, глаз, лицо, голос, земля, вода, небо, лес, солнце, дорога"},
                 {"title": "Без вхождений", "body": "нейрокомпьютер"}]
        a.add(texts, dicts)
        a.wait()
        print("Real texts: 5000 + 700 + 700 words analyzed and dictionaries matched", flush=True)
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
        print("5/6 text and dictionary boundaries, isolation, results and no-hit/no-dictionary views: OK", flush=True)
        a.call("/guest/feedback", "POST", {"text": "GUEST-001 integration check: dashboard and limits"})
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
        a.end()
        a.call("/guest/texts/1/stats", expected=410)
        a.call("/guest/dashboard", expected=410)
        assert b.call("/guest/status")[1]["active"]
        print("Concurrent quota, explicit termination, remaining guest and feedback submission: OK", flush=True)
    finally:
        for client in clients:
            client.end()


if __name__ == "__main__":
    main()
