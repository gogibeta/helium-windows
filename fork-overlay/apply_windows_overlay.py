#!/usr/bin/env python3
"""Apply the gogibeta fork overlay to imputnet/helium-windows.

Idempotent; designed to run on a fresh upstream checkout (the
upstream-sync job resets to the upstream release tag, then runs
this). Fails loudly if upstream changed a shape it expects.

    python3 fork-overlay/apply_windows_overlay.py [repo_root] [github_user]

Changes:
  - .gitmodules: helium-chromium -> <user>/helium
  - scripts/gn.py: WinSparkle enables with WINSPARKLE_ED_KEY alone
    (no Authenticode org required; Ed25519 stays strict)
  - main.yml: x86_64 only, no Azure/EVS secrets, publish-appcast
    job (sign mini-installer, deploy win/appcast.xml to Pages)
  - build-steps/build-stage: no Azure/EVS secret plumbing
    (upstream already chains 15 stages, enough for 4-vCPU runners)
  - package action: unsigned package.py packaging, no symbol upload
  - release action: x64 only, gh release create (full release,
    SHA-256 checksums) instead of immutable-release prerelease
  - stage action: checkpoint retention/threshold/fail-loud fixes; bump.yml removed
  - build.py: CI stage budget 5.5h -> 4.5h (checkpoint tail, run 49918508648)
  - build speed (17 Dec 2026): sccache install (prepare-environment,
    pinned+hash-verified, fail-open) + actions/cache restore/save of
    C:\\sccache-cache in build-stage (rolling 8G cache across stages
    and releases); flags.windows.gn symbol_level=0; main.yml runner
    input accepts 'blacksmith' alias for
    blacksmith-4vcpu-windows-2025 (default stays windows-2025).
    Chromium-change-only build policy lives in upstream_sync.py.
  - installs fork files: scripts/generate_win_appcast.py,
    scripts/upstream_sync.py, .github/workflows/upstream-sync.yml,
    and fork-overlay/ itself (so the next sync can replay this)
"""

from __future__ import annotations

import pathlib
import re
import shutil
import sys

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent


def fail(msg: str) -> None:
    print(f"apply_windows_overlay: ERROR: {msg}", file=sys.stderr)
    raise SystemExit(1)


def edit(root: pathlib.Path, rel: str, fn) -> None:
    path = root / rel
    if not path.is_file():
        fail(f"missing {rel}")
    old = path.read_text(encoding="utf-8")
    new = fn(old, rel)
    if new != old:
        path.write_text(new, encoding="utf-8")
        print(f"apply_windows_overlay: edited {rel}")
    else:
        print(f"apply_windows_overlay: {rel} already overlaid")


def sub_required(text: str, pattern: str, repl: str, rel: str,
                 flags: int = 0) -> str:
    new, n = re.subn(pattern, repl, text, flags=flags)
    if n == 0 and repl not in text:
        fail(f"{rel}: pattern not found: {pattern[:80]}")
    return new


def drop_lines(text: str, needles: list[str]) -> str:
    return "\n".join(
        line for line in text.splitlines()
        if not any(n in line for n in needles)) + "\n"



# L-01b: pin every external GitHub Action to a 40-char commit SHA.
ACTION_PINS = {
    "actions/checkout@v4": "actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0",
    "actions/setup-python@v5": "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0",
    "actions/setup-node@v4": "actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020 # v4.4.0",
    "actions/cache@v4": "actions/cache@0057852bfaa89a56745cba8c7296529d2fc39830 # v4.3.0",
    "actions/cache/restore@v4": "actions/cache/restore@0057852bfaa89a56745cba8c7296529d2fc39830 # v4.3.0",
    "actions/cache/save@v4": "actions/cache/save@0057852bfaa89a56745cba8c7296529d2fc39830 # v4.3.0",
    "actions/download-artifact@v4": "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0",
    "actions/configure-pages@v5": "actions/configure-pages@983d7736d9b0ae728b81ab479565c72886d7745b # v5.0.0",
    "actions/upload-pages-artifact@v3": "actions/upload-pages-artifact@56afc609e74202658d3ffba0e8f6dda462b719fa # v3.0.1",
    "actions/deploy-pages@v4": "actions/deploy-pages@d6db90164ac5ed86f2b6aed7e0febac5b3c0c03e # v4.0.5",
    "imputnet/helium-chromium/.github/actions/bump-platform@main": "imputnet/helium-chromium/.github/actions/bump-platform@0af98d0c4f1f1701d19318da4650605acb6d722c # main",
}


def pin_actions(root: pathlib.Path) -> None:
    for base in (root / ".github" / "workflows",
                 root / ".github" / "actions"):
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.yml")):
            text = path.read_text(encoding="utf-8")
            new = text
            for ref, pinned in ACTION_PINS.items():
                new = new.replace(f"uses: {ref}", f"uses: {pinned}")
                new = new.replace(f"uses: '{ref}'", f"uses: '{pinned}'")
            if new != text:
                path.write_text(new, encoding="utf-8")
                print(f"apply_windows_overlay: SHA-pinned actions in "
                      f"{path.relative_to(root)}")

AZURE_SECRET_LINES = [
    "AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET",
    "AZURE_SIGNING_ENDPOINT", "AZURE_SIGNING_ACCOUNT",
    "AZURE_SIGNING_CERTIFICATE_NAME", "EVS_PASSWD",
    "azure-tenant-id", "azure-client-id", "azure-client-secret",
    "azure-signing-endpoint", "azure-signing-account",
    "azure-signing-certificate-name", "evs-account-name", "evs-passwd",
]


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    gh_user = sys.argv[2] if len(sys.argv) > 2 else "gogibeta"

    # .gitmodules -> fork core
    edit(root, ".gitmodules", lambda t, rel: sub_required(
        t, r"https://github\.com/imputnet/helium\.git",
        f"https://github.com/{gh_user}/helium.git", rel))

    # scripts/gn.py: WinSparkle with Ed key alone
    def gn_py(t: str, rel: str) -> str:
        old = """    if winsparkle_ed_key and authenticode_org:
        gn_flags += 'enable_winsparkle=true\\n'
        gn_flags += f'winsparkle_ed_key="{winsparkle_ed_key}"\\n'
        gn_flags += f'winsparkle_authenticode_org="{authenticode_org}"\\n'"""
        new = """    # Fork overlay: unsigned builds have no Authenticode org;
    # Ed25519 appcast verification stays strict on its own.
    if winsparkle_ed_key:
        gn_flags += 'enable_winsparkle=true\\n'
        gn_flags += f'winsparkle_ed_key="{winsparkle_ed_key}"\\n'
        if authenticode_org:
            gn_flags += f'winsparkle_authenticode_org="{authenticode_org}"\\n'"""
        if new in t:
            return t
        if old not in t:
            fail(f"{rel}: WinSparkle gate shape changed upstream")
        return t.replace(old, new)
    edit(root, "scripts/gn.py", gn_py)

    # build.py: stage budget 5.5h -> 4.5h. Run 49918508648 hit the 6h
    # job kill during checkpoint zip/upload and lost the whole stage;
    # free runners need a 1.5h checkpoint tail.
    def build_py(t: str, rel: str) -> str:
        old = '# CI jobs are stopped after 6 hours. Leave time to save the build tree.\n_CI_STAGE_SECONDS = 5.5 * 60 * 60'
        new = '# CI jobs are stopped after 6 hours. Leave time to save the build tree:\n# run 49918508648 (17 Dec 2026) hit the 6h kill during checkpoint\n# zip/upload with a 5.5h budget and lost the whole stage, so budget\n# 4.5h and leave 1.5h for the checkpoint tail on free runners.\n_CI_STAGE_SECONDS = 4.5 * 60 * 60'
        if new not in t:
            if old not in t:
                fail(f"{rel}: _CI_STAGE_SECONDS shape changed upstream")
            t = t.replace(old, new)
        # sccache resume guard: resumed stages keep stage-1
        # args.gn/build.ninja; if cc_wrapper="sccache" is baked in
        # but the fail-open sccache install failed this stage, drop
        # the wrapper and regen instead of dying on every compile.
        if "sccache missing on resumed stage" not in t:
            if "import argparse\nimport time\n" not in t:
                fail(f"{rel}: import block shape changed upstream")
            t = t.replace("import argparse\nimport time\n",
                          "import argparse\nimport shutil\nimport time\n", 1)
            guard = '''    # Fork overlay: resumed stages keep stage-1 args.gn/build.ninja.
    # If that args.gn has cc_wrapper="sccache" but the sccache install
    # failed this stage (fail-open in prepare-environment), every
    # compile would die on the missing wrapper. Drop it and regen.
    if args.ci and (OUT_DIR / 'args.gn').exists():
        args_gn_path = OUT_DIR / 'args.gn'
        args_gn = args_gn_path.read_text(encoding='utf-8')
        if 'cc_wrapper = "sccache"' in args_gn and not shutil.which('sccache'):
            print('sccache missing on resumed stage; '
                  'dropping cc_wrapper and regenerating')
            args_gn_path.write_text(
                args_gn.replace('cc_wrapper = "sccache"\\n', ''),
                encoding='utf-8')
            gn.gen()

    timeout = None
'''
            if "    timeout = None\n" not in t:
                fail(f"{rel}: timeout anchor not found")
            t = t.replace("    timeout = None\n", guard, 1)
        return t
    edit(root, "build.py", build_py)

    # main.yml: x64 only, no signing secrets, + publish-appcast job
    def main_yml(t: str, rel: str) -> str:
        if "concurrency:" not in t:
            t = t.replace("permissions:\n  contents: read\n",
                          "permissions:\n  contents: read\n\n"
                          "concurrency:\n  group: helium-fork-build\n"
                          "  cancel-in-progress: false\n", 1)
        t = sub_required(t, r"arch: \[x86_64, arm64\]", "arch: [x86_64]", rel)
        t = re.sub(r"    secrets:\n(?:      [A-Z_]+: .*\n)+", "", t)
        if "publish-appcast:" not in t:
            t = t.rstrip("\n") + f"""

  publish-appcast:
    needs: publish-release
    if: ${{{{ inputs.do-release }}}}
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pages: write
      id-token: write
    environment:
      name: github-pages
      url: ${{{{ steps.deployment.outputs.page_url }}}}
    steps:
      - uses: actions/checkout@v4
        with:
          submodules: true
      - name: Get release version
        id: version
        shell: bash
        run: |
          version=$(python3 helium-chromium/utils/helium_version.py --print --tree helium-chromium --platform-tree .)
          echo "version=$version" >> "$GITHUB_OUTPUT"
      - name: Download mini-installer from release
        env:
          GH_TOKEN: ${{{{ github.token }}}}
          VERSION: ${{{{ steps.version.outputs.version }}}}
        run: |
          mkdir -p release-assets
          gh release download "$VERSION" --repo "$GITHUB_REPOSITORY" \\
            --pattern "helium_${{VERSION}}_x64-mini-installer.exe" \\
            --dir release-assets
      - name: Sign and generate appcast
        env:
          WINSPARKLE_ED_PRIVATE_KEY: ${{{{ secrets.WINSPARKLE_ED_PRIVATE_KEY }}}}
          WINSPARKLE_ED_KEY: ${{{{ vars.WINSPARKLE_ED_KEY }}}}
          VERSION: ${{{{ steps.version.outputs.version }}}}
        run: |
          python3 -m pip install --quiet cryptography
          mkdir -p public/win
          python3 scripts/generate_win_appcast.py \\
            --version "$VERSION" \\
            --installer "release-assets/helium_${{VERSION}}_x64-mini-installer.exe" \\
            --download-url "https://github.com/$GITHUB_REPOSITORY/releases/download/$VERSION/helium_${{VERSION}}_x64-mini-installer.exe" \\
            --output public/win/appcast.xml
          cat > public/index.html <<HTML
          <!doctype html><title>Helium fork updates</title>
          <p>WinSparkle appcast for the {gh_user} Helium fork
          (password manager enabled): <a href="win/appcast.xml">win/appcast.xml</a></p>
          HTML
      - uses: actions/configure-pages@v5
      - uses: actions/upload-pages-artifact@v3
        with:
          path: public
      - name: Deploy to GitHub Pages
        id: deployment
        uses: actions/deploy-pages@v4
"""
        return t
    edit(root, ".github/workflows/main.yml", main_yml)

    # build-steps / build-stage: drop Azure/EVS secret plumbing.
    # (15 chained stages upstream: enough for 4-vCPU windows-2025.)
    for rel in (".github/workflows/build-steps.yml",
                ".github/workflows/build-stage.yml"):
        def strip_secrets(t: str, rel: str = rel) -> str:
            t = re.sub(r"    secrets:\n(?:      [A-Z_]+:\n(?:        required: .*\n)?)+",
                       "", t)
            t = drop_lines(t, AZURE_SECRET_LINES)
            return t
        edit(root, rel, strip_secrets)

    # prepare-environment: free runner disk (run 49911534531 died
    # unpacking Chromium: "not enough space on the disk")
    def prepare_yml(t: str, rel: str) -> str:
        if "Free disk space" in t:
            return t
        step = r"""    - name: Free disk space (fork overlay)
      shell: pwsh
      run: |
        $before = (Get-PSDrive C).Free / 1GB
        $paths = @(
          'C:\Android', 'C:\ghcup', 'C:\vcpkg', 'C:\Miniconda',
          'C:\Strawberry', 'C:\Julia*',
          'C:\Program Files\dotnet', 'C:\Program Files\PostgreSQL',
          'C:\Program Files\MySQL', 'C:\Program Files\MongoDB',
          'C:\Program Files\Microsoft SQL Server',
          'C:\Program Files (x86)\Microsoft SQL Server',
          'C:\Program Files\Google\Cloud SDK',
          'C:\Program Files\Docker', 'C:\Program Files\R',
          'C:\hostedtoolcache\windows\Java*',
          'C:\hostedtoolcache\windows\Ruby',
          'C:\hostedtoolcache\windows\go'
        )
        foreach ($p in $paths) {
          Remove-Item -Path $p -Recurse -Force -ErrorAction SilentlyContinue
        }
        $after = (Get-PSDrive C).Free / 1GB
        Write-Host ("Disk free C: {0:N1} GB -> {1:N1} GB" -f $before, $after)
"""
        anchor = "    - name: Set up Python 3.12\n"
        if anchor not in t:
            fail(f"{rel}: setup-python anchor not found")
        return t.replace(anchor, step + anchor, 1)
    edit(root, ".github/actions/prepare-environment/action.yml", prepare_yml)

    # package action: unsigned packaging, no symbols, no Azure/EVS
    def package_yml(t: str, rel: str) -> str:
        if "package.py --cpu-arch" in t:
            # installer.py names files helium_<version>_x64-... ;
            # run 50204109978 packaged fine, then the old glob
            # helium_*-x64-* matched none and failed the package step.
            t = t.replace("helium_*-x64-*", "helium_*_x64-*")
            if "lint_orbit_extension" not in t:
                t = t.replace(
                    '        python package.py --cpu-arch 64bit\n'
                    '        if ($LASTEXITCODE) { exit $LASTEXITCODE }\n',
                    '        python package.py --cpu-arch 64bit\n'
                    '        if ($LASTEXITCODE) { exit $LASTEXITCODE }\n'
                    '        python scripts/lint_orbit_extension.py '
                    '--zip-out "C:\\\\helium-windows\\\\build'
                    '\\\\helium-orbit-extension.zip"\n'
                    '        if ($LASTEXITCODE) { exit $LASTEXITCODE }\n', 1)
            return t
        # Drop azure/evs input declarations (2-line blocks).
        t = re.sub(r"  (?:azure|evs)-[a-z-]+:\n(?:    .*\n)+", "", t)
        # Replace signing runtime + sign/package steps.
        start = t.find("    - name: Set up signing runtime")
        end = t.find("    - name: Upload symbols")
        if start == -1 or end == -1 or end <= start:
            fail(f"{rel}: signing step anchors not found")
        unsigned = """    - name: Package unsigned release (fork overlay)
      id: release
      shell: pwsh
      working-directory: C:\\helium-windows
      run: |
        python package.py --cpu-arch 64bit
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        python scripts/lint_orbit_extension.py --zip-out "C:\\helium-windows\\build\\helium-orbit-extension.zip"
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
        $artifacts = "C:\\helium-windows\\build"
        $found = Get-ChildItem "$artifacts\\helium_*_x64-*" -File
        if ($found.Count -lt 3) { throw "Expected installer, mini-installer and zip in $artifacts, found: $($found.Name -join ', ')" }
        "artifacts=$artifacts" >> $env:GITHUB_OUTPUT

"""
        t = t[:start] + unsigned + t[end:]
        # Drop symbol upload step entirely.
        t = re.sub(r"    - name: Upload symbols\n(?:      .*\n|        .*\n|          .*\n)+",
                   "", t)
        if "Upload symbols" in t or "azure" in t.lower():
            fail(f"{rel}: azure/symbols remnants after overlay")
        return t
    edit(root, ".github/actions/package/action.yml", package_yml)

    # release action: x64 only, full gh release with checksums
    def release_yml(t: str, rel: str) -> str:
        if "gh release create" in t:
            return t
        t = re.sub(r"    - name: Download arm package\n(?:      .*\n|        .*\n)+",
                   "", t)
        # Robust notes: no tags in a fresh fork must not fail.
        t = t.replace('LAST_TAG=$(git describe --tags --abbrev=0)',
                      'LAST_TAG=$(git describe --tags --abbrev=0 2>/dev/null || true)')
        t = t.replace('COMMIT_THEN=$(submodule_commit_at "$LAST_TAG")',
                      'COMMIT_THEN=$([ -n "$LAST_TAG" ] && submodule_commit_at "$LAST_TAG" || true)')
        t = t.replace('git log --oneline "$LAST_TAG..HEAD"',
                      '[ -n "$LAST_TAG" ] && git log --oneline "$LAST_TAG..HEAD" || git log --oneline -5')
        t = t.replace('git -C helium-chromium log --oneline "$COMMIT_THEN..$COMMIT_NOW"',
                      '[ -n "$COMMIT_THEN" ] && git -C helium-chromium log --oneline "$COMMIT_THEN..$COMMIT_NOW" 2>/dev/null || true')
        if "hardening-summary" not in t:
            t = t.replace("          printf 'See [this GitHub Actions Run]",
                          "          printf '### Fork overlay hooks\\n```\\n'\n"
                          "          cat fork-overlay/hardening-summary.txt 2>/dev/null || printf 'summary unavailable (manual build)\\n'\n"
                          "          printf '```\\nHelium Orbit — Extension Control is bundled in every profile; helium-orbit-extension.zip is a fallback copy.\\n\\n'\n"
                          "          printf 'See [this GitHub Actions Run]")
        start = t.find("    - name: Publish release")
        if start == -1:
            fail(f"{rel}: publish step anchor not found")
        publish = """    - name: Publish release (fork overlay, full unsigned release)
      shell: bash
      env:
        GH_TOKEN: ${{ github.token }}
        VERSION: ${{ inputs.version }}
      run: |
        cd release-artifacts
        sha256sum helium* > SHA256SUMS.txt
        cd ..
        if gh release view "$VERSION" --repo "$GITHUB_REPOSITORY" >/dev/null 2>&1; then
          gh release upload "$VERSION" release-artifacts/helium* \\
            release-artifacts/SHA256SUMS.txt \\
            --repo "$GITHUB_REPOSITORY" --clobber
        else
          gh release create "$VERSION" release-artifacts/helium* \\
            release-artifacts/SHA256SUMS.txt \\
            --repo "$GITHUB_REPOSITORY" \\
            --title "$VERSION" \\
            --notes-file ./github_release_note.md
        fi
"""
        return t[:start] + publish
    edit(root, ".github/actions/release/action.yml", release_yml)

    # stage action: checkpoint retention 4 -> 3 days, 7z/upload
    # failures must throw instead of silently losing the checkpoint
    # (simulation findings 1-3, 17 Dec 2026). package_here stays at
    # upstream 5h: the 4h lowering made run 50359081639 checkpoint
    # a finished 29 GiB tree instead of packaging and the zip died
    # on a full disk (19 Dec 2026); packaging takes ~2 min and the
    # ninja budget caps finish at ~4.5h, so 5h is safe. Checkpoint
    # also prunes PDBs, zips at -mx=3 excluding PDBs, and puts the
    # zip on the drive (C:/D:) with more free space.
    def stage_js(t, rel):
        pkg_anchor = r'''    const package_here = retCode === 0 && core.getBooleanInput('package_here') &&
        Date.now() / 1000 - started_at < 5 * 60 * 60;'''
        pkg_new = r'''    // Package here if the build finished within 5h of job start:
    // packaging takes ~2 min (run 50204109978) and the ninja stage
    // budget caps finish at ~4.5h, so 5h leaves ~1h before the 6h
    // job kill. The old 4h window made run 50359081639 checkpoint
    // a finished 29 GiB tree instead of packaging, and the zip
    // died on a full disk (19 Dec 2026).
    const package_here = retCode === 0 && core.getBooleanInput('package_here') &&
        Date.now() / 1000 - started_at < 5 * 60 * 60;'''
        zip_anchor = r'''        const zipCode = await exec.exec('7z', ['a', '-tzip', 'C:\\helium-windows\\artifacts.zip',
            'C:\\helium-windows\\build\\src', '-mx=3', '-mtc=on'], {ignoreReturnCode: true});'''
        zip_new = r'''        // Prune PDBs before zipping (run 50359081639, 19 Dec 2026):
        // a near-finished tree is ~29 GiB with only ~5.8 GB free, so
        // the checkpoint zip died with "not enough space on the disk".
        // PDBs are not needed to resume or package; deleting them
        // frees disk for the zip and shrinks it. A missing PDB may
        // relink chrome/mini_installer next stage (seconds).
        let pdbCount = 0, pdbBytes = 0;
        try {
            const fs = require('fs');
            const walk = (dir) => {
                for (const e of fs.readdirSync(dir, {withFileTypes: true})) {
                    const p = path.join(dir, e.name);
                    if (e.isDirectory()) walk(p);
                    else if (e.name.toLowerCase().endsWith('.pdb')) {
                        pdbBytes += fs.statSync(p).size;
                        fs.rmSync(p, {force: true});
                        pdbCount++;
                    }
                }
            };
            walk('C:\\helium-windows\\build\\src\\out');
        } catch (e) { console.error(`pdb prune failed: ${e}`); }
        console.log(`pdb prune: ${pdbCount} files, ${(pdbBytes / 1e9).toFixed(2)} GB freed`);
        // Put the checkpoint zip on whichever drive has more free
        // space (C: build tree vs D: workspace temp on GitHub runners).
        let zipPath = 'C:\\helium-windows\\artifacts.zip';
        try {
            const fs = require('fs');
            const free = (d) => { const s = fs.statfsSync(d); return s.bavail * s.bsize; };
            const cFree = free('C:\\'), dFree = free('D:\\');
            console.log(`checkpoint zip drive free GB: C ${(cFree / 1e9).toFixed(1)}, D ${(dFree / 1e9).toFixed(1)}`);
            if (dFree > cFree) zipPath = 'D:\\artifacts.zip';
        } catch (e) { console.error(`zip drive probe failed: ${e}`); }
        console.log(`checkpoint zip path: ${zipPath}`);
        const zipCode = await exec.exec('7z', ['a', '-tzip', zipPath,
            'C:\\helium-windows\\build\\src', '-mx=3', '-mtc=on', '-xr!*.pdb'], {ignoreReturnCode: true});'''
        up_anchor = r'''                await artifact.uploadArtifact(artifactName, ['C:\\helium-windows\\artifacts.zip'],
                    'C:\\helium-windows', { retentionDays: 3, compressionLevel: 0 });'''
        up_new = r'''                await artifact.uploadArtifact(artifactName, [zipPath],
                    path.dirname(zipPath), { retentionDays: 3, compressionLevel: 0 });'''
        for a, b in [
            ("retentionDays: 4", "retentionDays: 3"),
            ("retentionDays: 1", "retentionDays: 3"),
            ("< 4 * 60 * 60", "< 5 * 60 * 60"),
            ("await exec.exec('7z'", "const zipCode = await exec.exec('7z'"),
            ("'-mx=1'", "'-mx=3'"),
            ("{ignoreReturnCode: true});\n        for (let i = 0; i < 5; ++i) {",
             "{ignoreReturnCode: true});\n        if (zipCode > 1) "
             "throw new Error(`7z checkpoint failed: ${zipCode}`);"
             "\n        for (let i = 0; i < 5; ++i) {"),
            ("console.error(`Upload artifact failed: ${e}`);\n"
             "                // Wait 10 seconds",
             "console.error(`Upload artifact failed: ${e}`);\n"
             "                if (i === 4) throw e;\n"
             "                // Wait 10 seconds"),
            ("throw `failed getting version: ${exitCode}`;",
             "throw new Error(`failed getting version: ${exitCode}`);"),
            ("throw `Unexpected return code: ${retCode}`",
             "throw new Error(`Unexpected return code: ${retCode}`)"),
            ("core.setFailed(err.message)",
             "core.setFailed(err && err.message ? err.message : String(err))"),
            ('    if (from_artifact && !upload_final) {\n',
             '    if (from_artifact && !upload_final) {\n        console.log(`checkpoint download start ${new Date().toISOString()}`);\n'),
            ('        await io.rmRF(',
             '        if (zipCode > 1) throw new Error(`7z checkpoint extract failed: ${zipCode}`);\n        console.log(`checkpoint extract done ${new Date().toISOString()}`);\n        await io.rmRF('),
            ("    if (!package_here && core.getBooleanInput('save_artifact')) {\n",
             "    if (!package_here && core.getBooleanInput('save_artifact')) {\n        // Free the downloaded tarballs before zipping: the checkpoint\n        // zip needs the disk more than the cache does (run 49918508648\n        // was killed at 6h during checkpoint, no artifact uploaded).\n        try { await io.rmRF('C:\\\\helium-windows\\\\build\\\\download_cache'); }\n        catch (e) { console.error(`download_cache cleanup failed: ${e}`); }\n        try {\n            const fs = require('fs');\n            const st = fs.statfsSync('C:\\\\');\n            console.log(`checkpoint start ${new Date().toISOString()} disk free GB: ${(st.bavail * st.bsize / 1e9).toFixed(1)}`);\n        } catch (e) { console.error(`disk check failed: ${e}`); }\n"),
            ('        if (zipCode > 1) throw new Error(`7z checkpoint failed: ${zipCode}`);\n',
             '        if (zipCode > 1) throw new Error(`7z checkpoint failed: ${zipCode}`);\n        console.log(`checkpoint zip done ${new Date().toISOString()}`);\n'),
            ('                break;\n            } catch (e) {\n                console.error(`Upload artifact failed: ${e}`);\n                if (i === 4) throw e;',
             '                console.log(`checkpoint upload done ${new Date().toISOString()}`);\n                break;\n            } catch (e) {\n                console.error(`Upload artifact failed: ${e}`);\n                if (i === 4) throw e;'),
            (pkg_anchor, pkg_new),
            (zip_anchor, zip_new),
            (up_anchor, up_new),
        ]:
            if a in t and b not in t:  # idempotent replay guard
                t = t.replace(a, b)
        for marker in ("retentionDays: 3", "zipCode > 1", "i === 4",
                       "checkpoint zip done", "download_cache",
                       "checkpoint extract failed", "pdb prune",
                       "zipPath", "< 5 * 60 * 60", "-xr!*.pdb"):
            if marker not in t:
                fail(f"stage index.js transform missing {marker!r}")
        return t
    edit(root, ".github/actions/stage/index.js", stage_js)


    # --- Build speed (17 Dec 2026): sccache + symbol_level=0 +
    # Blacksmith runner alias. Default runner stays windows-2025;
    # 'blacksmith' only works after the Blacksmith GitHub App is
    # installed on an organization repo (personal repos unsupported).
    def main_runner(t: str, rel: str) -> str:
        old_desc = ("        description: 'Runner image name'\n")
        new_desc = ("        description: 'Runner: windows-2025 (GitHub "
                    "free, default) or blacksmith "
                    "(blacksmith-4vcpu-windows-2025; needs Blacksmith "
                    "GitHub App on an organization repo)'\n")
        if new_desc not in t:
            if old_desc not in t:
                fail(f"{rel}: runner description shape changed")
            t = t.replace(old_desc, new_desc, 1)
        old_runs = "      runs-on: ${{ inputs.runner }}\n"
        new_runs = ("      runs-on: ${{ inputs.runner == 'blacksmith' "
                    "&& 'blacksmith-4vcpu-windows-2025' || "
                    "inputs.runner }}\n")
        if new_runs not in t:
            if old_runs not in t:
                fail(f"{rel}: runs-on shape changed")
            t = t.replace(old_runs, new_runs, 1)
        return t
    edit(root, ".github/workflows/main.yml", main_runner)

    def build_stage_sccache(t: str, rel: str) -> str:
        if "sccache-win-x64" in t:
            # github.job_id is empty here (run 50204109978 log: save
            # key ended "...-<run_id>-"), so all stages saved under
            # one key and only stage-1 cache persisted. Unique save
            # key per job; restore still prefix-matches most recent.
            head, sep, tail = t.partition("- name: Save sccache")
            if sep:
                tail = tail.replace(
                    "key: sccache-win-x64-v1-${{ github.run_id }}-${{ github.job_id }}",
                    "key: sccache-win-x64-v1-${{ github.run_id }}-${{ env.HELIUM_JOB_STARTED_AT }}", 1)
                t = head + sep + tail
            return t
        anchor = "      - uses: ./.github/actions/prepare-environment\n"
        if anchor not in t:
            fail(f"{rel}: prepare-environment anchor not found")
        t = t.replace(anchor, '      - name: Restore sccache (fork overlay)\n        continue-on-error: true\n        uses: actions/cache/restore@0057852bfaa89a56745cba8c7296529d2fc39830 # v4.3.0\n        with:\n          path: C:\\sccache-cache\n          key: sccache-win-x64-v1-${{ github.run_id }}-${{ github.job_id }}\n          restore-keys: |\n            sccache-win-x64-v1-\n' + anchor, 1)
        return t.rstrip("\n") + "\n" + "      - name: sccache stats (fork overlay)\n        if: always()\n        continue-on-error: true\n        shell: pwsh\n        run: |\n          if (Test-Path 'C:\\sccache\\sccache.exe') {\n            & 'C:\\sccache\\sccache.exe' --show-stats\n            & 'C:\\sccache\\sccache.exe' --stop-server\n          }\n          exit 0\n      - name: Save sccache (fork overlay)\n        if: always()\n        continue-on-error: true\n        uses: actions/cache/save@0057852bfaa89a56745cba8c7296529d2fc39830 # v4.3.0\n        with:\n          path: C:\\sccache-cache\n          key: sccache-win-x64-v1-${{ github.run_id }}-${{ env.HELIUM_JOB_STARTED_AT }}\n"
    edit(root, ".github/workflows/build-stage.yml",
         build_stage_sccache)

    def prepare_sccache(t: str, rel: str) -> str:
        if "Install sccache" in t:
            return t
        anchor = "    - name: Set up Python 3.12\n"
        if anchor not in t:
            fail(f"{rel}: setup-python anchor not found")
        return t.replace(anchor, '    - name: Install sccache (fork overlay)\n      shell: pwsh\n      run: |\n        # scripts/gn.py adds cc_wrapper="sccache" iff sccache is on\n        # PATH. Pinned + SHA-256 verified; any failure leaves PATH\n        # untouched so the build proceeds uncached instead of dying.\n        $ErrorActionPreference = \'Stop\'\n        try {\n          $zip = "$env:RUNNER_TEMP\\sccache.zip"\n          $url = \'https://github.com/mozilla/sccache/releases/download/v0.9.1/sccache-v0.9.1-x86_64-pc-windows-msvc.zip\'\n          $want = \'9c862bcaef62804f2124dfc2605a0204f4fe0c5fa337ba4264e9bcae9d2ba487\'\n          $ok = $false\n          foreach ($try in 1..3) {\n            try {\n              Invoke-WebRequest $url -OutFile $zip\n              if ((Get-FileHash $zip -Algorithm SHA256).Hash.ToLower() -eq $want) { $ok = $true; break }\n              Write-Host "sccache zip hash mismatch (try $try)"\n            } catch { Write-Host "sccache download failed (try $try): $_" }\n            Start-Sleep -Seconds 10\n          }\n          if (-not $ok) { throw \'sccache download/hash failed after 3 tries\' }\n          Expand-Archive $zip -DestinationPath \'C:\\sccache-dist\' -Force\n          New-Item -ItemType Directory -Force \'C:\\sccache\' | Out-Null\n          Copy-Item \'C:\\sccache-dist\\sccache-v0.9.1-x86_64-pc-windows-msvc\\sccache.exe\' \'C:\\sccache\\sccache.exe\' -Force\n          & \'C:\\sccache\\sccache.exe\' --version\n          if ($LASTEXITCODE) { throw "sccache --version failed: $LASTEXITCODE" }\n          New-Item -ItemType Directory -Force \'C:\\sccache-cache\' | Out-Null\n          \'C:\\sccache\' >> $env:GITHUB_PATH\n          \'SCCACHE_DIR=C:\\sccache-cache\' >> $env:GITHUB_ENV\n          \'SCCACHE_CACHE_SIZE=8G\' >> $env:GITHUB_ENV\n          \'SCCACHE_IDLE_TIMEOUT=0\' >> $env:GITHUB_ENV\n          Write-Host \'sccache installed; cc_wrapper will be enabled by gn.py\'\n        } catch {\n          Write-Host "WARNING: sccache unavailable, building uncached: $_"\n          Remove-Item \'C:\\sccache\' -Recurse -Force -ErrorAction SilentlyContinue\n        }\n        exit 0\n' + anchor, 1)
    edit(root, ".github/actions/prepare-environment/action.yml",
         prepare_sccache)

    def flags_gn(t: str, rel: str) -> str:
        if "symbol_level=0" in t:
            return t
        return (t.rstrip("\n") + "\n# Fork overlay: no PDB/debug "
                "info (core flags.gn symbol_level=1,\n# blink/v8 "
                "already 0). Faster link, less disk, smaller sccache\n"
                "# objects; only cost is useless crash stack traces.\n"
                "symbol_level=0\n")
    edit(root, "flags.windows.gn", flags_gn)

    # Remove upstream bump workflow: manual dispatch would bump the
    # submodule to un-overlaid imputnet core (simulation finding 5).
    bump = root / ".github/workflows/bump.yml"
    if bump.exists():
        bump.unlink()
        print("apply_windows_overlay: removed bump.yml")

    # Install fork files + fork-overlay itself.
    files_src = SCRIPT_DIR / "files"
    if not files_src.is_dir():
        fail(f"missing {files_src}")
    for src in sorted(files_src.rglob("*")):
        if src.is_file():
            dst = root / src.relative_to(files_src)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            print(f"apply_windows_overlay: installed {dst.relative_to(root)}")
    overlay_dst = root / "fork-overlay"
    if overlay_dst.resolve() != SCRIPT_DIR:
        if overlay_dst.exists():
            shutil.rmtree(overlay_dst)
        shutil.copytree(SCRIPT_DIR, overlay_dst)
        print("apply_windows_overlay: installed fork-overlay/")

    pin_actions(root)
    print("apply_windows_overlay: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
