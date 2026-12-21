# Application Updates

Open Desktop AI updates itself through the Tauri updater.

## How it works

- On launch (and via **Settings → Application Updates → Check Now**) the app
  fetches `latest.json` from the latest GitHub release:
  `https://github.com/vignesh2396/NOCA_Open-Desktop-AI-App/releases/latest/download/latest.json`
- If a newer version exists, a banner offers **Restart & Update**. The update is
  downloaded and installed only after you click it (a task may be running).
- Every update artifact is signed. The app refuses anything that does not match
  the public key baked into `desktop/src-tauri/tauri.conf.json`.
- Installs are per-user; app data in `%LOCALAPPDATA%\OpenDesktopAI` is preserved.

## Signing material (never commit)

| File | Purpose |
|---|---|
| `%USERPROFILE%\.tauri\oda-updater.key` | Private signing key - back it up |
| `%USERPROFILE%\.tauri\oda-updater.key.pub` | Public key (also in `tauri.conf.json`) |
| `%USERPROFILE%\.tauri\oda-updater.password` | Password for the private key |

Losing the private key means existing installs can no longer be updated (a
reinstall with a new key would be required). Never share or commit it.

## Publishing a release

1. Bump the version in `desktop/src-tauri/tauri.conf.json`,
   `desktop/src-tauri/Cargo.toml`, `pyproject.toml`, and `desktop/package.json`.
2. Commit and push.
3. Build and publish:
   ```powershell
   python scripts/publish_release.py --version 0.2.1 --notes "What changed"
   ```
   `--dry-run` builds and writes `latest.json` without publishing.
4. The script uploads the NSIS installer, its updater signature, and
   `latest.json` to a GitHub release marked *latest*.

## Bootstrapping

Only an installed build that already contains the updater can update itself.
Install one updater-enabled build manually; every later release is automatic.

## Verifying an update round trip

1. Install version N, then publish version N+1.
2. Launch the app: the update banner appears.
3. Click **Restart & Update**: the installer runs and the app relaunches as N+1.

## Build notes on this machine

`npm --prefix desktop run tauri build` needs `~/.cargo/bin` on PATH. If the
NSIS tooling download times out, set `NSIS_PATH` to a local NSIS distribution
and `TAURI_BUNDLER_TOOLS_GITHUB_MIRROR` to a local mirror serving the NSIS
plugin zip, as done during the Batch 4 installer work.
