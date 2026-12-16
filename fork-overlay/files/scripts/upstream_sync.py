#!/usr/bin/env python3
"""Daily upstream sync for the gogibeta Helium Windows fork.

Flow (see fork-overlay/README.md):
  1. Find the latest imputnet/helium-windows release tag.
  2. If this fork already released that version (and not forced),
     exit 0 doing nothing.
  3. Reset gogibeta/helium to the exact helium-chromium commit
     pinned by that upstream release, re-apply the core overlay
     (password manager on, fork update feed), force-push.
  4. Reset gogibeta/helium-windows to the upstream release tag,
     re-apply the Windows overlay, point the submodule at the new
     core commit, push.
  5. Dispatch main.yml (do-release, windows-2025) to build,
     release and publish the signed appcast.

Requires secret FORK_SYNC_PAT: fine-grained PAT scoped to ONLY
gogibeta/helium + gogibeta/helium-windows with Contents,
Workflows and Actions read/write. Without it this script fails
with a clear message and changes nothing.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request

GH_USER = os.environ.get("GH_USER", "gogibeta")
FORCE = os.environ.get("FORCE_BUILD", "false").lower() == "true"
PAT = os.environ.get("FORK_SYNC_PAT", "")


def run(cmd, cwd=None, check=True):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run(cmd, cwd=cwd, check=check, text=True)


def api(path: str):
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": f"Bearer {PAT}",
                 "User-Agent": "helium-fork-upstream-sync"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def main() -> int:
    if not PAT:
        print("ERROR: secret FORK_SYNC_PAT is not set. Create a "
              "fine-grained PAT scoped to only "
              f"{GH_USER}/helium and {GH_USER}/helium-windows "
              "(Contents + Workflows + Actions: read/write) and add "
              "it as a repository secret named FORK_SYNC_PAT on "
              f"{GH_USER}/helium-windows. Nothing was changed.",
              file=sys.stderr)
        return 1

    latest = api("/repos/imputnet/helium-windows/releases/latest")
    tag = latest["tag_name"]
    print(f"Latest upstream release: {tag}")

    try:
        existing = api(f"/repos/{GH_USER}/helium-windows/releases/tags/{tag}")
        already = bool(existing.get("id"))
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        already = False
    if already and not FORCE:
        print(f"{tag} already released in fork; nothing to do.")
        return 0

    work = pathlib.Path(tempfile.mkdtemp(prefix="helium-sync-"))
    auth = f"https://x-access-token:{PAT}@github.com"
    run(["git", "config", "--global", "user.name", "helium-fork-sync"])
    run(["git", "config", "--global", "user.email",
         "helium-fork-sync@users.noreply.github.com"])

    # Preserve the overlay before any reset wipes it.
    overlay_src = pathlib.Path(__file__).resolve().parent.parent / "fork-overlay"
    overlay = work / "fork-overlay"
    shutil.copytree(overlay_src, overlay)

    # --- Windows repo: learn the pinned core commit for this tag.
    win = work / "helium-windows"
    run(["git", "clone", f"{auth}/{GH_USER}/helium-windows.git", str(win)])
    run(["git", "remote", "add", "upstream",
         "https://github.com/imputnet/helium-windows.git"], cwd=win)
    run(["git", "fetch", "--tags", "upstream"], cwd=win)
    pinned = subprocess.run(
        ["git", "ls-tree", tag, "helium-chromium"], cwd=win,
        check=True, capture_output=True, text=True).stdout.split()[2]
    print(f"Pinned helium-chromium commit for {tag}: {pinned}")

    # --- Core repo: reset to pinned commit + overlay, force-push.
    core = work / "helium"
    run(["git", "clone", f"{auth}/{GH_USER}/helium.git", str(core)])
    run(["git", "remote", "add", "upstream",
         "https://github.com/imputnet/helium.git"], cwd=core)
    run(["git", "fetch", "upstream", pinned], cwd=core)
    run(["git", "checkout", "-B", "main", pinned], cwd=core)
    run([sys.executable, str(overlay / "apply_fork_overlay.py"),
         str(core), GH_USER])
    shutil.copy2(overlay / "apply_fork_overlay.py",
                 core / "scripts" / "apply_fork_overlay.py")
    run(["git", "add", "-A"], cwd=core)
    run(["git", "commit", "-m",
         f"fork overlay on upstream {pinned[:12]} (helium-windows {tag})"],
        cwd=core)
    run(["git", "push", "--force", "origin", "main"], cwd=core)
    core_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=core,
        check=True, capture_output=True, text=True).stdout.strip()
    print(f"Core overlay commit: {core_sha}")

    # --- Windows repo: reset to upstream tag + overlay + submodule.
    run(["git", "checkout", "-B", "main", tag], cwd=win)
    run([sys.executable, str(overlay / "apply_windows_overlay.py"),
         str(win), GH_USER])
    run(["git", "update-index", "--cacheinfo",
         f"160000,{core_sha},helium-chromium"], cwd=win)
    run(["git", "add", "-A"], cwd=win)
    run(["git", "commit", "-m",
         f"fork overlay for upstream {tag} (password manager on, "
         "unsigned, fork appcast)"], cwd=win)
    run(["git", "push", "--force", "origin", "main"], cwd=win)

    # --- Build + release + appcast.
    run(["gh", "workflow", "run", "main.yml",
         "--repo", f"{GH_USER}/helium-windows",
         "-f", "do-release=true", "-f", "runner=windows-2025"],
        cwd=win)
    print(f"Dispatched main.yml for {tag}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
