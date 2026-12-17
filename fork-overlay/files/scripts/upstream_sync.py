#!/usr/bin/env python3
"""Daily upstream sync for the gogibeta Helium Windows fork.

Flow (see fork-overlay/README.md):
  1. Find the latest imputnet/helium-windows release tag.
  2. If this fork already released that version (and not forced),
     exit 0 doing nothing.
  2b. Build-speed policy (17 Dec 2026): if the upstream release
     ships the SAME Chromium version as this fork's latest release
     (UI-only maintenance), skip it entirely -- no reset, no build.
     The next Chromium patch/milestone release includes those UI
     changes. Manual force_build always builds; any doubt about
     either version also builds (fail-safe).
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
SKIP_HARDENING = os.environ.get("SKIP_HARDENING", "")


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



def open_issue(title: str, body: str, label: str) -> None:
    """Best-effort GitHub issue for sync drift; never blocks sync."""
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{GH_USER}/helium-windows/issues",
            data=json.dumps({"title": title, "body": body,
                             "labels": [label]}).encode(),
            method="POST",
            headers={"Accept": "application/vnd.github+json",
                     "Authorization": f"Bearer {PAT}",
                     "User-Agent": "helium-fork-upstream-sync"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"Opened issue: {json.loads(resp.read())['html_url']}")
    except Exception as exc:  # noqa: BLE001 - reporting must not block
        print(f"WARNING: could not open {label} issue: {exc}",
              file=sys.stderr)


def decide_build(last_built_chromium, upstream_chromium, force):
    """Chromium-change-only policy. Returns (build, reason).

    UI-only upstream releases (same chromium_version.txt as the
    fork's latest release) are skipped; Chromium patch and
    milestone bumps build; force always builds; unknown versions
    build (fail-safe, never silently skip a security update).
    """
    if force:
        return True, "force_build requested"
    if not last_built_chromium or not upstream_chromium:
        return True, ("chromium version unknown "
                      f"(last={last_built_chromium!r} "
                      f"upstream={upstream_chromium!r}); fail-safe build")
    if last_built_chromium.strip() == upstream_chromium.strip():
        return False, (f"UI-only release: Chromium "
                       f"{upstream_chromium.strip()} already built")
    return True, (f"Chromium changed {last_built_chromium.strip()} "
                  f"-> {upstream_chromium.strip()}")


def chromium_version_at(core, sha):
    """chromium_version.txt at a helium core commit, or None."""
    # Full-SHA fetch: fork overlay commits live on origin, upstream
    # pinned commits on upstream; try both (verified GitHub allows
    # fetching a full SHA that exists in the repo).
    for remote in ("origin", "upstream"):
        subprocess.run(["git", "fetch", remote, sha], cwd=core,
                       capture_output=True, text=True)
    try:
        out = subprocess.run(
            ["git", "show", f"{sha}:chromium_version.txt"], cwd=core,
            check=True, capture_output=True, text=True).stdout
        return out.strip() or None
    except Exception as exc:  # noqa: BLE001 - fail-safe: build
        print(f"WARNING: chromium version lookup failed: {exc}",
              file=sys.stderr)
        return None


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

    # --- Core repo clone (reset happens after the policy check).
    core = work / "helium"
    run(["git", "clone", f"{auth}/{GH_USER}/helium.git", str(core)])
    run(["git", "remote", "add", "upstream",
         "https://github.com/imputnet/helium.git"], cwd=core)

    # --- Build-speed policy: skip UI-only upstream releases.
    upstream_chromium = chromium_version_at(core, pinned)
    last_built_chromium = None
    try:
        fork_latest = api(
            f"/repos/{GH_USER}/helium-windows/releases/latest")
        fork_tag = fork_latest["tag_name"]
        run(["git", "fetch", "--tags", "origin"], cwd=win)
        fork_pinned = subprocess.run(
            ["git", "ls-tree", fork_tag, "helium-chromium"], cwd=win,
            check=True, capture_output=True, text=True).stdout.split()[2]
        last_built_chromium = chromium_version_at(core, fork_pinned)
        print(f"Fork latest release {fork_tag}: Chromium "
              f"{last_built_chromium}")
    except Exception as exc:  # noqa: BLE001 - fail-safe: build
        print(f"WARNING: fork release lookup failed: {exc}",
              file=sys.stderr)
    print(f"Upstream {tag}: Chromium {upstream_chromium}")
    build, reason = decide_build(last_built_chromium,
                                 upstream_chromium, FORCE)
    print(f"Build policy: {'BUILD' if build else 'SKIP'} ({reason})")
    if not build:
        print("Skipping UI-only release; repos untouched. "
              "Use force_build to build it anyway.")
        return 0

    # --- Core repo: reset to pinned commit + overlay, force-push.
    run(["git", "fetch", "upstream", pinned], cwd=core)
    run(["git", "checkout", "-B", "main", pinned], cwd=core)
    drift_file = work / "hardening-drift.txt"
    os.environ["HARDENING_DRIFT_FILE"] = str(drift_file)
    overlay_cmd = [sys.executable, str(overlay / "apply_fork_overlay.py"),
                   str(core), GH_USER]
    if SKIP_HARDENING:
        overlay_cmd += ["--skip-hardening", SKIP_HARDENING]
    summary_file = work / "hardening-summary.txt"
    os.environ["HARDENING_SUMMARY_FILE"] = str(summary_file)
    try:
        run(overlay_cmd)
    except subprocess.CalledProcessError:
        open_issue(f"Tier 1 sync blocked for {tag}",
                   "apply_fork_overlay.py Tier 1 (password manager / "
                   "update URL / verifier) failed against upstream "
                   f"{tag} pinned core {pinned}. Sync aborted; no "
                   "release shipped. See the upstream-sync run log.",
                   "sync-blocked")
        raise
    if drift_file.is_file() and drift_file.read_text().strip():
        drifted = drift_file.read_text().strip()
        open_issue(f"Tier 2 hardening drift for {tag}: {drifted}",
                   "These Tier 2 hooks no longer match upstream and "
                   "were skipped (non-blocking): " + drifted,
                   "hardening-drift")
    shutil.copy2(overlay / "apply_fork_overlay.py",
                 core / "scripts" / "apply_fork_overlay.py")
    orbit_dst = core / "scripts" / "orbit-assets"
    if orbit_dst.exists():
        shutil.rmtree(orbit_dst)
    shutil.copytree(overlay / "orbit-assets", orbit_dst)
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
    if summary_file.is_file():
        (win / "fork-overlay" / "hardening-summary.txt").write_text(
            summary_file.read_text())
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
