#!/usr/bin/env python3
"""Lint the Helium Orbit extension against its security contract.

Usage (from the helium-windows repo root):

    python3 scripts/lint_orbit_extension.py [--zip-out PATH] [--dir PATH]

The contract, enforced here so it cannot drift silently:

  * Manifest V3, name "Helium Orbit — Extension Control", popup + service
    worker, local icons at 16/32/48/128, and no "key" field (the Helium
    component wiring assigns Orbit's identity).
  * Base permissions exactly ["management", "alarms", "storage"], plus
    optional permissions exactly ["tabs", "system.memory"] (1.1.0 tab
    hibernation + RAM dashboard; requested only on user action). No host
    permissions, no optional host permissions, no content scripts, no
    externally connectable surface, no web-accessible resources.
  * Extension-pages CSP exactly:
        default-src 'self'; connect-src 'none'; script-src 'self';
        style-src 'self'; img-src 'self' chrome: data:; object-src 'none'
  * No external URLs anywhere in code, no network APIs, no dynamic code
    execution, no markup injection sinks, no inline scripts or handlers.
  * Every referenced file exists; icons are real PNGs of the declared size.

With --zip-out, a deterministic ZIP of the extension directory is written
(sorted entries, fixed 1980 timestamps, fixed permissions) for the release
fallback, and its SHA-256 is printed. The ZIP is only written when lint
passes. Exit status is nonzero on any violation.
"""

import argparse
import hashlib
import json
import re
import struct
import sys
import zipfile
from pathlib import Path

EXPECTED_NAME = "Helium Orbit — Extension Control"
EXPECTED_PERMISSIONS = ["management", "alarms", "storage"]
EXPECTED_OPTIONAL_PERMISSIONS = ["tabs", "system.memory"]
EXPECTED_VERSION = "1.2.1"
EXPECTED_CSP = (
    "default-src 'self'; connect-src 'none'; script-src 'self'; "
    "style-src 'self'; img-src 'self' chrome: data:; object-src 'none'; "
    "base-uri 'none'; form-action 'none'"
)
EXPECTED_ICONS = {
    "16": "icons/icon16.png",
    "32": "icons/icon32.png",
    "48": "icons/icon48.png",
    "128": "icons/icon128.png",
}
REQUIRED_FILES = [
    "manifest.json",
    "popup.html",
    "popup.css",
    "popup.js",
    "background.js",
    "shared.js",
    "README.md",
] + list(EXPECTED_ICONS.values())

FORBIDDEN_MANIFEST_KEYS = [
    "key",
    "host_permissions",
    "optional_host_permissions",
    "content_scripts",
    "externally_connectable",
    "web_accessible_resources",
    "sandbox",
    "oauth2",
    "update_url",
    "homepage_url",
]

# (pattern, why) checked against .js/.html/.css/.json sources.
FORBIDDEN_PATTERNS = [
    (r"https?://", "external URL"),
    (r"\bfetch\s*\(", "network request API"),
    (r"\bXMLHttpRequest\b", "network request API"),
    (r"\bWebSocket\b", "network socket API"),
    (r"\bEventSource\b", "network stream API"),
    (r"\bnavigator\s*\.\s*sendBeacon\b", "network beacon API"),
    (r"\beval\s*\(", "dynamic code execution"),
    (r"\bnew\s+Function\b", "dynamic code execution"),
    (r"\.innerHTML\b", "markup injection sink"),
    (r"\.outerHTML\b", "markup injection sink"),
    (r"\binsertAdjacentHTML\b", "markup injection sink"),
    (r"\bdocument\s*\.\s*write\b", "markup injection sink"),
    (r"\bchrome\s*\.\s*scripting\b", "scripting API is outside the contract"),
    (r"\bchrome\s*\.\s*webRequest\b", "webRequest API is outside the contract"),
    (r"\bchrome\s*\.\s*cookies\b", "cookies API is outside the contract"),
    (r"\bchrome\s*\.\s*history\b", "history API is outside the contract"),
    (r"javascript\s*:", "javascript: URL"),
    (r"@import\b", "CSS import"),
    (r"linear-gradient|radial-gradient", "gradients are outside the flat design contract"),
    (r"\bWebAssembly\b", "WASM rejected by measured decision (see README)"),
    (r"wasm-unsafe-eval", "CSP must not be weakened for WASM"),
]

CODE_SUFFIXES = {".js", ".html", ".css", ".json"}
ZIP_EXCLUDED_NAMES = {".DS_Store"}
ZIP_EXCLUDED_DIRS = {"__pycache__", ".git"}


class Lint:
    def __init__(self, root: Path):
        self.root = root
        self.errors = []
        self.checks = 0

    def check(self, ok, message):
        self.checks += 1
        if not ok:
            self.errors.append(message)
        return ok

    def read_text(self, rel):
        return (self.root / rel).read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    def lint_manifest(self):
        manifest_path = self.root / "manifest.json"
        if not self.check(manifest_path.is_file(), "manifest.json is missing"):
            return None
        try:
            manifest = json.loads(self.read_text("manifest.json"))
        except (ValueError, UnicodeDecodeError) as exc:
            self.check(False, f"manifest.json does not parse: {exc}")
            return None

        self.check(
            manifest.get("manifest_version") == 3,
            "manifest_version must be 3",
        )
        self.check(
            manifest.get("name") == EXPECTED_NAME,
            f"name must be exactly {EXPECTED_NAME!r}",
        )
        version = manifest.get("version", "")
        self.check(
            version == EXPECTED_VERSION,
            f"version must be exactly {EXPECTED_VERSION!r}, got {version!r}",
        )
        self.check(
            manifest.get("permissions") == EXPECTED_PERMISSIONS,
            "permissions must be exactly "
            f"{EXPECTED_PERMISSIONS}, got {manifest.get('permissions')!r}",
        )
        self.check(
            manifest.get("optional_permissions")
            == EXPECTED_OPTIONAL_PERMISSIONS,
            "optional_permissions must be exactly "
            f"{EXPECTED_OPTIONAL_PERMISSIONS}, "
            f"got {manifest.get('optional_permissions')!r}",
        )
        for key in FORBIDDEN_MANIFEST_KEYS:
            self.check(key not in manifest, f"manifest must not contain {key!r}")

        action = manifest.get("action") or {}
        self.check(
            action.get("default_popup") == "popup.html",
            "action.default_popup must be 'popup.html'",
        )
        self.check(
            action.get("default_icon") == EXPECTED_ICONS,
            "action.default_icon must be the local 16/32/48/128 icons",
        )
        background = manifest.get("background") or {}
        self.check(
            background == {"service_worker": "background.js"},
            "background must be exactly the background.js service worker, "
            f"got {background!r}",
        )
        self.check(
            manifest.get("icons") == EXPECTED_ICONS,
            "icons must be the local 16/32/48/128 icons",
        )
        csp = (manifest.get("content_security_policy") or {}).get(
            "extension_pages"
        )
        self.check(
            csp == EXPECTED_CSP,
            f"extension_pages CSP must be exactly {EXPECTED_CSP!r}, "
            f"got {csp!r}",
        )
        return manifest

    # ------------------------------------------------------------------
    def lint_files_and_icons(self):
        for rel in REQUIRED_FILES:
            self.check((self.root / rel).is_file(), f"required file missing: {rel}")
        for size, rel in EXPECTED_ICONS.items():
            path = self.root / rel
            if not path.is_file():
                continue  # already reported above
            data = path.read_bytes()
            ok = (
                len(data) > 24
                and data[:8] == b"\x89PNG\r\n\x1a\n"
                and data[12:16] == b"IHDR"
            )
            if ok:
                width, height = struct.unpack(">II", data[16:24])
                ok = width == int(size) and height == int(size)
            self.check(ok, f"{rel} must be a {size}x{size} PNG")

    # ------------------------------------------------------------------
    def lint_sources(self):
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.suffix not in CODE_SUFFIXES:
                continue
            if any(part in ZIP_EXCLUDED_DIRS for part in path.parts):
                continue
            rel = path.relative_to(self.root).as_posix()
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                self.check(False, f"{rel} is not valid UTF-8")
                continue
            for pattern, why in FORBIDDEN_PATTERNS:
                match = re.search(pattern, text)
                if match:
                    line = text.count("\n", 0, match.start()) + 1
                    self.check(
                        False,
                        f"{rel}:{line}: forbidden pattern {pattern!r} ({why})",
                    )
                else:
                    self.checks += 1
            if path.suffix == ".css":
                self.check(
                    "url(" not in text.replace(" ", ""),
                    f"{rel}: CSS url() references are not allowed",
                )
            if path.suffix == ".html":
                self.lint_html(rel, text)

    def lint_html(self, rel, text):
        for tag in re.findall(r"<script\b[^>]*>", text, flags=re.IGNORECASE):
            src = re.search(r"""\bsrc\s*=\s*["']([^"']+)["']""", tag)
            self.check(
                src is not None,
                f"{rel}: inline <script> is not allowed: {tag}",
            )
            if src:
                target = src.group(1)
                self.check(
                    not target.startswith(("/", "//"))
                    and ":" not in target
                    and (self.root / target).is_file(),
                    f"{rel}: script src must be an existing local file: "
                    f"{target}",
                )
        for tag in re.findall(r"<link\b[^>]*>", text, flags=re.IGNORECASE):
            href = re.search(r"""\bhref\s*=\s*["']([^"']+)["']""", tag)
            if href:
                target = href.group(1)
                self.check(
                    not target.startswith(("/", "//"))
                    and ":" not in target
                    and (self.root / target).is_file(),
                    f"{rel}: link href must be an existing local file: "
                    f"{target}",
                )
        handler = re.search(r"\son[a-z]+\s*=", text, flags=re.IGNORECASE)
        self.check(
            handler is None,
            f"{rel}: inline event handler attributes are not allowed",
        )

    # ------------------------------------------------------------------
    def lint_api_surface(self):
        """Spot-check that the real feature wiring is present, not a stub."""
        expectations = {
            "popup.js": [
                "chrome.management.getAll",
                "chrome.management.setEnabled",
                "chrome.tabs.query",
                "orbit-free-recommended",
                "orbit-free-recommended-item",
                "computeRecommendations",
                "hibernate-aggressive",
                "hibernate-whitelist",
                "tab-show-more",
            ],
            "background.js": [
                "chrome.alarms.onAlarm",
                "chrome.management.onEnabled",
                "chrome.management.setEnabled",
                "chrome.tabs.onActivated",
                "chrome.permissions.onAdded",
                "orbit-free-recommended",
                "orbit-free-recommended-item",
                "recordExtensionStarted",
                "runStartupDiscard",
                "markStartupPending",
                "chrome.runtime.onStartup",
            ],
            "shared.js": [
                "chrome.storage.local",
                "chrome.alarms.create",
                "chrome.tabs.discard",
                "chrome.permissions.contains",
                "chrome.permissions.request",
                "chrome.system.memory",
                "computeRecommendations",
                "selectAutoDiscardTabs",
                "selectStartupDiscardTabs",
                "sanitizeWhitelist",
                "freeRecommended",
                "freeRecommendedItem",
            ],
        }
        for rel, needles in expectations.items():
            path = self.root / rel
            if not path.is_file():
                continue  # already reported
            text = self.read_text(rel)
            for needle in needles:
                self.check(needle in text, f"{rel} must use {needle}")

    # ------------------------------------------------------------------
    def run(self):
        if not self.check(self.root.is_dir(), f"directory not found: {self.root}"):
            return self.errors
        self.lint_manifest()
        self.lint_files_and_icons()
        self.lint_sources()
        self.lint_api_surface()
        return self.errors


def write_deterministic_zip(root: Path, out: Path) -> str:
    files = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if path.name in ZIP_EXCLUDED_NAMES:
            continue
        if any(part in ZIP_EXCLUDED_DIRS for part in rel.parts):
            continue
        if out.resolve() == path.resolve():
            continue
        files.append(rel)
    files.sort(key=lambda p: p.as_posix())

    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=9) as archive:
        for rel in files:
            info = zipfile.ZipInfo(rel.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix, so external_attr is stable
            info.external_attr = 0o644 << 16
            archive.writestr(info, (root / rel).read_bytes())
    return hashlib.sha256(out.read_bytes()).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Lint the Helium Orbit extension contract."
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent
        / "extensions"
        / "helium-orbit",
        help="extension directory (default: ../extensions/helium-orbit "
        "relative to this script)",
    )
    parser.add_argument(
        "--zip-out",
        type=Path,
        default=None,
        help="also write a deterministic ZIP of the extension to this path",
    )
    args = parser.parse_args(argv)

    root = args.dir.resolve()
    lint = Lint(root)
    errors = lint.run()
    if errors:
        print(f"FAIL: Helium Orbit lint found {len(errors)} violation(s) "
              f"in {root}:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    print(f"OK: Helium Orbit lint passed ({lint.checks} checks) in {root}")
    if args.zip_out is not None:
        digest = write_deterministic_zip(root, args.zip_out)
        print(f"ZIP: {args.zip_out} sha256={digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
