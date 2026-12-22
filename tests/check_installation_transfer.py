"""Run on the host with Python 3 and Docker Desktop. Uses only disposable projects."""
import base64
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import secrets
import subprocess


ROOT = Path(__file__).resolve().parents[1]
PREFIX = b"TRANSFER_RESULT "


@contextmanager
def installation(role):
    project = "qv86" + role + secrets.token_hex(6)
    compose = ["docker", "compose", "-p", project, "-f", "compose.guest-test.yml"]

    def run(*args, **kwargs):
        return subprocess.run([*compose, *args], cwd=ROOT, check=True, **kwargs)

    def site(archives=None):
        payload = json.dumps(archives or {}).encode("ascii")
        result = run("run", "--rm", "-T", "--no-deps", "-e", "PYTHONPATH=/app",
                     "-e", "SECRET_KEY=" + secrets.token_hex(32), "--entrypoint", "python",
                     "web", "tests/transfer_site.py", role, input=payload, stdout=subprocess.PIPE)
        lines = [line[len(PREFIX):] for line in result.stdout.splitlines() if line.startswith(PREFIX)]
        if len(lines) != 1:
            raise RuntimeError(f"{project}: missing transfer report")
        return json.loads(lines[0])

    print("Isolated Compose project", project, flush=True)
    try:
        run("up", "-d", "--wait", "db")
        run("run", "--rm", "-T", "--no-deps", "--entrypoint", "alembic", "web", "upgrade", "head")
        yield site
    finally:
        # Only the randomly named project's own containers, network and volume.
        run("down", "--volumes")


def main():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    with installation("source") as source, installation("target") as target:
        before = source()
        for role, encoded in before["archives"].items():
            blob = base64.b64decode(encoded, validate=True)
            assert blob.startswith(b"PK")
            print(role, len(blob), "bytes", hashlib.sha256(blob).hexdigest(), flush=True)
        after = target(before["archives"])
        assert before["cluster"] != after["cluster"], "Database cluster reused"
        for role in ("personal", "admin"):
            a, b = before[role], after[role]
            for key in ("texts", "corpora", "dictionary", "map"):
                assert a["ids"][key] != b["ids"][key], (role, key)
            assert a["results"].keys() == b["results"].keys()
            for key, expected in a["results"].items():
                actual = b["results"][key]
                assert expected == actual, (role, key, expected, actual)
            print(role, a["ids"], "->", b["ids"])
            print(role, "matched", ", ".join(a["results"]), "hits", len(b["results"]["hits"]),
                  "xlsx rows", len(b["results"]["xlsx"]))
        print("PostgreSQL clusters", before["cluster"], after["cluster"])
        print("Edited text, manual binding, isolation, 72h boundary OK")
    print("8.6 transfer OK")


if __name__ == "__main__":
    main()
