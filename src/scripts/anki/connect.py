"""AnkiConnect (version 6) client. It talks only to an Anki on this computer.

    connect.py ping [--url http://127.0.0.1:8765]

The address is an argument or ANKI_CONNECT_URL only so that tests can use a stand-in. ANKI_CONNECT_KEY is the
add-on's key, when the student set one. Exit 1 with a plain message when Anki does not answer.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional, Sequence

import deck

DEFAULT_URL = "http://127.0.0.1:8765"
HOSTS = ("127.0.0.1", "localhost")


class AnkiError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:
        return None


class Client:
    def __init__(self, url: Optional[str] = None, key: Optional[str] = None) -> None:
        self.url = url or os.environ.get("ANKI_CONNECT_URL") or DEFAULT_URL
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme != "http" or parts.hostname not in HOSTS:
            raise AnkiError(f"Anki must be on this computer (127.0.0.1 or localhost), not {self.url}")
        self.key = key or os.environ.get("ANKI_CONNECT_KEY")
        # no proxy and no redirect: the request never leaves this computer
        self._open = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open

    def call(self, action: str, timeout_key: str = "ankiTimeoutMs", **params: Any) -> Any:
        body = {"action": action, "version": 6, "params": params}
        if self.key:
            body["key"] = self.key
        request = urllib.request.Request(self.url, json.dumps(body).encode("utf-8"),
                                         {"Content-Type": "application/json"})
        try:
            with self._open(request, timeout=deck.thresholds()[timeout_key] / 1000) as response:
                reply = json.loads(response.read().decode("utf-8"))
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise AnkiError("Anki is not answering. Open Anki (with the AnkiConnect add-on) and try again. "
                            f"({action}: {getattr(exc, 'reason', exc)})")
        if not isinstance(reply, dict) or "result" not in reply or "error" not in reply:
            raise AnkiError(f"{action}: this is not an AnkiConnect answer")
        if reply["error"] is not None:
            raise AnkiError(f"Anki refused {action}: {reply['error']}")
        return reply["result"]


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Check that Anki is open.")
    ap.add_argument("command", choices=["ping"])
    ap.add_argument("--url", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        client = Client(args.url)
        version = client.call("version")
        profile = client.call("getActiveProfile")
    except AnkiError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"AnkiConnect version {version}, open profile: {profile}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
