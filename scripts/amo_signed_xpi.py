"""Download the signed XPI of an extension version already uploaded to AMO.

    python scripts/amo_signed_xpi.py build/extension-signed kitsune-<version>.xpi

Reads the add-on ID and version from the build's manifest.json and looks that version up
on AMO, authenticated with WEB_EXT_API_KEY and WEB_EXT_API_SECRET (the JWT issuer and
secret web-ext uses). AMO accepts each version only once, so a release that resumes after
a manual review takes the approved file from here instead of signing again.

Exit status: 0 when the signed XPI was written, 3 when AMO has no such version (sign
it), 1 otherwise, such as a version still awaiting review or one AMO rejected.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://addons.mozilla.org/api/v5/addons/addon"
NOT_UPLOADED = 3


class AmoError(RuntimeError):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwt(issuer: str, secret: str, now: float | None = None) -> str:
    """An HS256 token for AMO's API: https://mozilla.github.io/addons-server/topics/api/auth.html"""
    iat = int(time.time() if now is None else now)
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(json.dumps({"iss": issuer, "jti": secrets.token_hex(16), "iat": iat, "exp": iat + 60}).encode())
    signature = hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(signature)}"


def signed_xpi(source: Path, out: Path, issuer: str, secret: str, urlopen=urllib.request.urlopen) -> bool:
    """Write the signed XPI to out and return True, or return False if AMO has no such version."""
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    addon = manifest["browser_specific_settings"]["gecko"]["id"]
    version = manifest["version"]

    def get(url):
        headers = {"Authorization": f"JWT {jwt(issuer, secret)}", "User-Agent": "kitsune-release"}
        return urlopen(urllib.request.Request(url, headers=headers))

    # The v prefix looks the version up by number rather than by ID.
    url = f"{API}/{addon}/versions/v{version}/"
    try:
        with get(url) as response:
            detail = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise AmoError(f"{url}: HTTP {exc.code}") from exc
    file = detail.get("file") or {}
    if file.get("status") != "public":
        raise AmoError(f"{addon} {version} is {file.get('status')!r} on AMO, not signed; "
                       "wait for the review, or release a new version if AMO rejected it")
    with get(file["url"]) as response:
        out.write_bytes(response.read())
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="built extension directory (its manifest.json names the version)")
    parser.add_argument("out", type=Path, help="where to write the signed XPI")
    args = parser.parse_args(argv)
    try:
        found = signed_xpi(args.source, args.out, os.environ["WEB_EXT_API_KEY"], os.environ["WEB_EXT_API_SECRET"])
    except AmoError as exc:
        print(f"amo_signed_xpi: {exc}", file=sys.stderr)
        return 1
    if not found:
        print("amo_signed_xpi: this version is not on AMO yet", file=sys.stderr)
        return NOT_UPLOADED
    print(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
