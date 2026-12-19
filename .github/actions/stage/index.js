const core = require('@actions/core');
const io = require('@actions/io');
const exec = require('@actions/exec');
const {DefaultArtifactClient} = require('@actions/artifact');
const glob = require('@actions/glob');

const path = require('path');
const os = require('os');

async function run() {
    const started_at = Number(process.env.HELIUM_JOB_STARTED_AT) || Math.floor(Date.now() / 1000);

    process.on('SIGINT', function() {
    })
    const from_artifact = core.getBooleanInput('from_artifact', {required: true});
    const upload_final = core.getBooleanInput('upload_final', {required: false});

    const arm = core.getBooleanInput('arm', {required: false})
    console.log(`artifact: ${from_artifact}, upload_final: ${upload_final}`);

    const artifact = new DefaultArtifactClient();
    const artifactName = arm ? 'build-artifact-arm64' : 'build-artifact-x86_64';
    if (from_artifact && !upload_final) {
        console.log(`checkpoint download start ${new Date().toISOString()}`);
        const artifactInfo = await artifact.getArtifact(artifactName);
        await artifact.downloadArtifact(artifactInfo.artifact.id, {path: 'C:\\helium-windows\\build'});
        const zipCode = await exec.exec('7z', ['x', 'C:\\helium-windows\\build\\artifacts.zip',
            '-oC:\\helium-windows\\build', '-y']);
        if (zipCode > 1) throw new Error(`7z checkpoint extract failed: ${zipCode}`);
        console.log(`checkpoint extract done ${new Date().toISOString()}`);
        await io.rmRF('C:\\helium-windows\\build\\artifacts.zip');
    }

    const args = ['build.py', '--ci', String(started_at)]
    if (process.env.HELIUM_BUILD_JOBS) {
        args.push('-j', process.env.HELIUM_BUILD_JOBS);
    } else if (process.env.RUNNER_ENVIRONMENT === 'github-hosted') {
        const jobs = Math.max(1, Math.min(os.availableParallelism(),
            Math.floor(os.freemem() / (3 * 1024 ** 3))));
        args.push('-j', String(jobs));
    }

    if (arm)
        args.push('--arm')

    if (upload_final) {
        const finalDirectory = core.getInput('final_directory', {required: true});
        const globber = await glob.create(path.join(finalDirectory, 'helium*'),
            {matchDirectories: false});
        let packageList = await globber.glob();
        const finalArtifactName = arm ? 'helium-arm64' : 'helium-x86_64';
        const maxUploadAttempts = 5;
        for (let attempt = 1; attempt <= maxUploadAttempts; ++attempt) {
            try {
                await artifact.deleteArtifact(finalArtifactName);
            } catch (e) {
                // ignored
            }
            try {
                await artifact.uploadArtifact(finalArtifactName, packageList,
                    finalDirectory, { retentionDays: 3, compressionLevel: 0 });
                break;
            } catch (e) {
                console.error(`Upload artifact failed: ${e}`);
                if (attempt === maxUploadAttempts) throw e;
                // Wait 10 seconds between the attempts
                await new Promise(r => setTimeout(r, 10000));
            }
        }

        const { exitCode, stdout } = await exec.getExecOutput('python', [
            'helium-chromium\\utils\\helium_version.py',
            '--print',
            '--tree', 'helium-chromium',
            '--platform-tree', '.'
        ]);

        if (exitCode !== 0) throw new Error(`failed getting version: ${exitCode}`);
        core.setOutput('version', stdout.trim());
        core.setOutput('finished', true);
        return;
    }

    await exec.exec('python', ['-m', 'pip', 'install', 'requests', 'Pillow'], {
        cwd: 'C:\\helium-windows',
        ignoreReturnCode: true
    });
    const retCode = await exec.exec('python', args, {
        cwd: 'C:\\helium-windows',
        ignoreReturnCode: true
    });

    if (retCode > 0 && retCode !== 42) {
        throw new Error(`Unexpected return code: ${retCode}`)
    }

    core.setOutput('finished', retCode === 0);

    // Package here if the build finished within 5h of job start:
    // packaging takes ~2 min (run 50204109978) and the ninja stage
    // budget caps finish at ~4.5h, so 5h leaves ~1h before the 6h
    // job kill. The old 4h window made run 50359081639 checkpoint
    // a finished 29 GiB tree instead of packaging, and the zip
    // died on a full disk (19 Dec 2026).
    const package_here = retCode === 0 && core.getBooleanInput('package_here') &&
        Date.now() / 1000 - started_at < 5 * 60 * 60;
    core.setOutput('package_here', package_here);

    if (!package_here && core.getBooleanInput('save_artifact')) {
        // Free the downloaded tarballs before zipping: the checkpoint
        // zip needs the disk more than the cache does (run 49918508648
        // was killed at 6h during checkpoint, no artifact uploaded).
        try { await io.rmRF('C:\\helium-windows\\build\\download_cache'); }
        catch (e) { console.error(`download_cache cleanup failed: ${e}`); }
        try {
            const fs = require('fs');
            const st = fs.statfsSync('C:\\');
            console.log(`checkpoint start ${new Date().toISOString()} disk free GB: ${(st.bavail * st.bsize / 1e9).toFixed(1)}`);
        } catch (e) { console.error(`disk check failed: ${e}`); }
        // Prune PDBs before zipping (run 50359081639, 19 Dec 2026):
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
            'C:\\helium-windows\\build\\src', '-mx=3', '-mtc=on', '-xr!*.pdb'], {ignoreReturnCode: true});
        if (zipCode > 1) throw new Error(`7z checkpoint failed: ${zipCode}`);
        console.log(`checkpoint zip done ${new Date().toISOString()}`);
        for (let i = 0; i < 5; ++i) {
            try {
                await artifact.deleteArtifact(artifactName);
            } catch (e) {
                // ignored
            }
            try {
                await artifact.uploadArtifact(artifactName, [zipPath],
                    path.dirname(zipPath), { retentionDays: 3, compressionLevel: 0 });
                console.log(`checkpoint upload done ${new Date().toISOString()}`);
                break;
            } catch (e) {
                console.error(`Upload artifact failed: ${e}`);
                if (i === 4) throw e;
                // Wait 10 seconds between the attempts
                await new Promise(r => setTimeout(r, 10000));
            }
        }
    }
}

run().catch(err => core.setFailed(err && err.message ? err.message : String(err)));
