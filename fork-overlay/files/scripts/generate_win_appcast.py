#!/usr/bin/env python3
"""Generate the fork's WinSparkle appcast (win/appcast.xml).

Signs the x64 mini-installer with Ed25519 (raw 64-byte signature of
the file bytes, base64) exactly like upstream Helium's appcast at
https://updates.helium.computer/win/appcast.xml, and verifies the
signature against the public key before writing anything.

Environment:
  WINSPARKLE_ED_PRIVATE_KEY  base64 raw 32-byte Ed25519 seed (secret)
  WINSPARKLE_ED_KEY          base64 raw 32-byte Ed25519 public key

Usage:
  generate_win_appcast.py --version 0.23.3.1 \
      --installer helium_0.23.3.1_x64-mini-installer.exe \
      --download-url https://github.com/gogibeta/helium-windows/releases/download/0.23.3.1/helium_0.23.3.1_x64-mini-installer.exe \
      --output public/win/appcast.xml
"""

from __future__ import annotations

import argparse
import base64
import os
import pathlib
import sys
import xml.sax.saxutils as sax


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--installer", required=True, type=pathlib.Path)
    parser.add_argument("--download-url", required=True)
    parser.add_argument("--output", required=True, type=pathlib.Path)
    args = parser.parse_args()

    priv_b64 = os.environ.get("WINSPARKLE_ED_PRIVATE_KEY", "")
    pub_b64 = os.environ.get("WINSPARKLE_ED_KEY", "")
    if not priv_b64 or not pub_b64:
        print("ERROR: WINSPARKLE_ED_PRIVATE_KEY and WINSPARKLE_ED_KEY "
              "must be set", file=sys.stderr)
        return 1

    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )
    from cryptography.exceptions import InvalidSignature

    seed = base64.b64decode(priv_b64)
    if len(seed) != 32:
        print(f"ERROR: private key seed must be 32 bytes, got {len(seed)}",
              file=sys.stderr)
        return 1
    private_key = Ed25519PrivateKey.from_private_bytes(seed)
    public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64))

    data = args.installer.read_bytes()
    signature = private_key.sign(data)
    if len(signature) != 64:
        print("ERROR: unexpected signature length", file=sys.stderr)
        return 1
    try:
        public_key.verify(signature, data)
    except InvalidSignature:
        print("ERROR: signature does not verify against WINSPARKLE_ED_KEY; "
              "refusing to publish appcast", file=sys.stderr)
        return 1

    version = sax.escape(args.version)
    url = sax.escape(args.download_url, {'"': "&quot;"})
    sig_b64 = base64.b64encode(signature).decode()
    xml = f"""<?xml version="1.0" standalone="yes"?>
<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
  <channel>
    <title>Helium</title>
    <item>
      <title>{version}</title>
      <sparkle:version>{version}</sparkle:version>
      <sparkle:shortVersionString>{version}</sparkle:shortVersionString>
      <sparkle:minimumSystemVersion>10.0</sparkle:minimumSystemVersion>
      <enclosure
        url="{url}"
        sparkle:os="windows-x64"
        sparkle:edSignature="{sig_b64}"
        length="{len(data)}"
        type="application/octet-stream"/>
    </item>
  </channel>
</rss>
"""
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(xml, encoding="utf-8")
    print(f"Wrote {args.output} for version {args.version} "
          f"({len(data)} bytes, Ed25519 signature verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
