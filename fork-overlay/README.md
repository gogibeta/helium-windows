# Helium fork overlay (gogibeta)

This fork of Helium for Windows differs from official Helium in
exactly one user-facing way: **Chromium's built-in password manager
and autofill settings are enabled** (official Helium disables them
by design). Everything else — branding, install directory, profile
path (`%LOCALAPPDATA%\imput\Helium\User Data`) — is identical, so
installing this build over official Helium keeps all existing data.

## How it stays updated

- `upstream-sync.yml` runs daily. When `imputnet/helium-windows`
  publishes a new release, it resets both forks to that release,
  re-applies the overlays below, and dispatches the staged build.
- The build runs on free GitHub-hosted `windows-2025` runners
  (15 chained stages checkpointing the build tree), publishes a
  GitHub Release, then signs the mini-installer with Ed25519 and
  deploys `win/appcast.xml` to GitHub Pages.
- Build-speed policy (17 Dec 2026): upstream-sync builds ONLY when
  the Chromium version changes (patch/milestone, ~2/month); UI-only
  Helium releases are skipped and picked up by the next Chromium
  build. Manual `force_build` / main.yml dispatch always builds.
  sccache (pinned, hash-verified, fail-open) caches compiles in
  `C:\sccache-cache`, persisted across stages and releases via
  Actions cache (rolling key, 8G cap of the 10GB quota);
  `symbol_level=0` for faster links. Optional Blacksmith trial:
  dispatch main.yml with runner=`blacksmith`
  (`blacksmith-4vcpu-windows-2025`) -- requires the Blacksmith
  GitHub App installed on an ORGANIZATION repo (personal repos are
  not supported by Blacksmith), so the default stays GitHub.
- The browser's built-in updater points at
  `https://gogibeta.github.io/helium-windows/win/appcast.xml`
  (compiled in via `kUpdateBaseUrl`), so it auto-updates from this
  fork — never from official Helium, which would remove the
  password manager again.

## Overlay pieces

- `apply_fork_overlay.py` — core repo (`gogibeta/helium`): removes
  the 3 password-disable patches from `patches/series`, redirects
  `kUpdateBaseUrl`, and makes the elevated update helper require a
  valid Ed25519 signature when no Authenticode org is compiled in.
- `apply_windows_overlay.py` — this repo: submodule → fork core,
  WinSparkle without Authenticode org, unsigned packaging
  (`package.py`), no Azure/EVS signing, no symbol uploads, x64
  only, full GitHub Release + signed appcast publish.
- `files/` — fork-only files installed by the overlay
  (`scripts/generate_win_appcast.py`, `scripts/upstream_sync.py`,
  `.github/workflows/upstream-sync.yml`).

## Secrets / variables

- Variable `WINSPARKLE_ED_KEY` — Ed25519 public key (compiled in).
- Secret `WINSPARKLE_ED_PRIVATE_KEY` — Ed25519 private seed; signs
  each release's mini-installer for the appcast. Never committed.
- Secret `FORK_SYNC_PAT` — fine-grained PAT scoped to only
  `gogibeta/helium` + `gogibeta/helium-windows` (Contents +
  Workflows + Actions read/write). Fine-grained PATs expire
  (max 1 year): renew before expiry or daily sync stops.

## Known trade-offs vs official Helium

- Installers are **unsigned** (no Authenticode): SmartScreen warns
  on first install ("More info → Run anyway"). Auto-updates are
  still cryptographically verified via Ed25519.
- No castLabs EVS Widevine VMP signing: DRM streaming sites may
  not play in this build.
- x64 only (no arm64 build).
