"""HTTP-проверка только на 8001. Все изменения живут в одноразовой схеме гостя."""
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

from check_guest_live_http import BASE, Client

ROOT = BASE + "/api/custom-maps"


def upload(client):
    image = Path(__file__).resolve().parents[1] / "docs" / "test_map.jpg"
    body = (b'--testmap\r\nContent-Disposition: form-data; name="title"\r\n\r\nMiddle Earth\r\n'
            b'--testmap\r\nContent-Disposition: form-data; name="image"; filename="map.jpg"\r\n'
            b'Content-Type: image/jpeg\r\n\r\n' + image.read_bytes() + b'\r\n--testmap--\r\n')
    request = Request(ROOT, data=body, headers={"Content-Type": "multipart/form-data; boundary=testmap",
                                                "X-Map-Edit": "1"})
    with client.opener.open(request, timeout=30) as response:
        key = json.load(response)["id"]
    with client.opener.open(ROOT + "/" + key + "/image", timeout=30) as response:
        assert response.read() == image.read_bytes()
    return key


def check(client, other):
    key = upload(client)
    path = "/api/custom-maps/" + key
    other.call(path + "/image", expected=404)
    other.call(path + "/points", expected=404)

    def call(suffix, method="GET", data=None, status=200):
        req = Request(BASE + path + suffix, method=method, data=json.dumps(data).encode() if data else None,
                      headers={"Content-Type": "application/json", "X-Map-Edit": "1"})
        try:
            response = client.opener.open(req, timeout=30)
        except HTTPError as error:
            response = error
        with response:
            assert response.status == status, (suffix, response.status)
            return json.load(response)

    client.add([{"title": "Карта", "body": "Шир и Шир. Широкая река. Дорога из Шира."}])
    client.wait()
    for page in ("/analysis", "/guest/analysis"):
        assert key in client.call(page + "?tab=geo&geo_mode=custom&texts=1")[1]
    p = dict(name="Шир", variants=["Шира", "шир", "ШИР"], kind="region", x=.25, y=.4)
    call("/points/new?revision=1", "PUT", dict(p, x=1.5), 422)
    pid = call("/points/new?revision=1", "PUT", p)["id"]
    url = "/points/" + pid
    assert call("/points?texts=1")["points"][0]["count"] == 3
    assert call(url + "/mentions?texts=1")["total"] == 3
    call(url + "?revision=1", "PUT", p, 409)
    call(url + "?revision=2", "PUT", dict(p, x=.8))
    assert call("/points")["points"][0]["x"] == .8
    call("/pin?scope=text&enabled=true&texts=1", "POST")
    assert key in client.call("/analysis?tab=geo&texts=1")[1]
    call(url + "?revision=3", "DELETE")
    assert not call("/points")["points"]
    call("?revision=4", "DELETE")
    client.call(path + "/image", expected=404)
    assert key not in client.call("/analysis?tab=geo&texts=1")[1]


if __name__ == "__main__":
    assert BASE == "http://127.0.0.1:8001"
    first, second = Client(), Client()
    first.start()
    second.start()
    try:
        check(first, second)
        print("Custom maps OK")
    finally:
        first.end()
        second.end()
