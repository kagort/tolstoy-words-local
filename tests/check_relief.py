"""Offline integrity check for all EPSG:4326 tiles and river coordinates."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "app" / "static" / "relief"


def check():
    expected = set()
    for z in range(5):
        for x in range(2 << z):
            for y in range(1 << z):
                tile = ROOT / str(z) / f"{x}-{y}.webp"
                expected.add(tile)
                data = tile.read_bytes()
                assert data[:4] == b"RIFF" and data[8:12] == b"WEBP", tile
                assert int.from_bytes(data[4:8], "little") + 8 == len(data), tile
    assert set(ROOT.rglob("*.webp")) == expected
    rivers = json.loads((ROOT / "rivers.json").read_text(encoding="utf8"))
    for rank, lines in rivers.items():
        assert 0 <= int(rank) <= 10 and lines
        for line in lines:
            assert len(line) >= 2
            assert all(-90 <= lat <= 90 and -180 <= lon <= 180 for lat, lon in line)
    borders = json.loads((ROOT / "borders.json").read_text(encoding="utf8"))
    assert borders["lines"] and borders["labels"]
    for line in borders["lines"]:
        assert len(line) >= 2
        assert all(-90 <= lat <= 90 and -180 <= lon <= 180 for lat, lon in line)
        assert all(abs(a[1] - b[1]) <= 180 for a, b in zip(line, line[1:]))
    assert all(-90 <= lat <= 90 and -180 <= lon <= 180 and name
               for lat, lon, name in borders["labels"])
    print(len(borders["lines"]), "borders,", len(borders["labels"]), "labels OK")
    print(len(expected), "tiles,", sum(map(len, rivers.values())), "river paths OK")


if __name__ == "__main__":
    check()
