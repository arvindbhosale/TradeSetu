# Desktop and Android app

A native window (Tauri) with the desk backend frozen by PyInstaller inside it. Installers for macOS (Intel), Windows and Linux are built by [`.github/workflows/desktop.yml`](../.github/workflows/desktop.yml) and published as GitHub releases tagged `desktop-v<version>`. Apple Silicon Macs have no build after 0.8.2, because GitHub's arm64 macOS runners were often unavailable and held up every release; on those, [build locally](#build-locally) or run from source.

## How it works

- **On this computer (default)**: the app starts `desk-backend --port <free port>` (the desk run with `--desktop`) on 127.0.0.1 and shows it. The backend quits when the app closes its stdin, so it never outlives the window, even after a crash. Data lives in `~/.tradingagents/desk`, shared with a pip install.
- **My server**: Desk menu > Connection settings stores a URL in the app's config folder (`desktop.json`); the window then opens that hosted desk.
- Kite: save your own Kite Connect API key and secret in Settings → Broker and set the app's redirect URL to `http://127.0.0.1:47800/broker/callback` (the local desk uses port 47800 when it is free). No Node.js or Kite MCP server is needed, and one login lasts until 6 AM. API orders still need the static IP registered on your Kite app.
- Links to other sites and the Kite sign-in open in the system browser. Downloads (Excel exports) go to the Downloads folder.
- Backend log: Desk menu > Show backend log.

## Android

The same Tauri app builds an APK (job `android` in the workflow). A phone cannot run the Python desk, so the Android app has server mode only: on first start it asks for the https address of your hosted desk and opens it full screen. Links to other sites and the Kite login go to the phone's browser. The website and its PWA are unchanged.

The APK is signed with the key in repository secrets `ANDROID_KEYSTORE_BASE64` (base64 of a .jks), `ANDROID_KEYSTORE_PASSWORD` and `ANDROID_KEY_ALIAS`. Without them each build is signed with a one-off key, so installing a newer version means uninstalling the old one first (only the server address is lost). Create a key once with:

```bash
keytool -genkeypair -keystore release.jks -alias upload -keyalg RSA -keysize 3072 -validity 10000
base64 -w0 release.jks      # paste into ANDROID_KEYSTORE_BASE64; keep release.jks safe, it cannot be replaced
```

## Build locally

```bash
pip install ".[desk]" pyinstaller
pyinstaller desktop/backend/desk-backend.spec --noconfirm --distpath dist
python desktop/backend/smoke.py dist/desk-backend/desk-backend
cd desktop/app && npm ci && npx tauri build
```

Needs Rust and Node.js 20+; on Linux also `libwebkit2gtk-4.1-dev libappindicator3-dev librsvg2-dev patchelf`.

## Release

Merging to main never publishes a release. Pull requests that touch the app build the installers as workflow artifacts only, so you can merge many changes first and release when you choose:

1. On GitHub open **Actions > Desktop app > Run workflow**.
2. Keep branch **main**, type the new version (for example `0.8.0`, higher than the last `desktop-v…` release), and press **Run workflow**.
3. In about 15 minutes release `desktop-v<version>` appears under Releases with the macOS, Windows, Linux and Android installers.

Pushing a tag `desktop-v<version>` does the same. The version you type is stamped into the build; `tauri.conf.json` and `package.json` in the repository do not need a bump. A version that is already released is refused. Run workflow on any branch other than main builds the installers without publishing.

## App updates

Installed apps update only to releases you publish (above); merging to main never reaches them.

- **Desktop**: about 10 seconds after start, and from **Desk menu > Check for updates…**, the app reads `latest.json` from the fixed release `desktop-updates`. The release workflow rewrites that file each time it publishes. When a newer version is listed, the app asks: **Update now** (download, check the signature, stop the desk backend, install, reopen), **When I close the app** (download now, install on close), or **Later**. **Connection settings > Updates** turns the check at start off, switches to "Install when I close the app", checks now, and skips a version. During market hours (weekdays 09:00 to 15:40 IST) the box warns that a restart pauses algos for about 30 seconds.
- What updates itself: Windows Setup.exe and MSI, macOS (Intel), Linux AppImage. A `.deb` install, or an Apple Silicon app from 0.8.2 or earlier, is told to download the new version.
- Your data stays: settings, keys, paper book and algos are in `~/.tradingagents/desk`, the connection choice in the app's config folder, both outside the install. The bundled backend is replaced with the app.
- **Android**: an APK from outside the Play Store cannot replace itself. On start the phone app checks GitHub for a newer `desktop-v…` release with an APK and shows **Download**; the browser downloads it and Android asks to install. This needs the fixed signing key above, otherwise Android refuses to install over the old app. The desk inside the phone app comes from your server, so it is already current after each server deploy; only the app shell changes with a release.
- "What is new" in the update box comes from the **notes** field of Run workflow (use `\n` between lines).

### The update signing key

Installed apps accept only files signed with the key whose public half is `plugins.updater.pubkey` in `desktop/app/src-tauri/tauri.conf.json`. Add the private half as repository secret `TAURI_SIGNING_PRIVATE_KEY` (and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` if it has a password). Without the secret installers still build, but publishing is refused, since installed apps could not update to that release. Keep a copy of the key outside GitHub: if it is lost, apps already installed can never update again and everyone must reinstall by hand. To start over with a new key: `npx tauri signer generate -w tradesetu-updater.key` in `desktop/app`, put the new `.pub` contents in `pubkey`, and replace the secret.

A build without `plugins.updater` in `tauri.conf.json` has no updater: no check, no menu item, no Updates section.

## Signing

Builds are unsigned: macOS Gatekeeper and Windows SmartScreen warn on first start. To sign, add an Apple Developer ID certificate (`APPLE_CERTIFICATE`, `APPLE_CERTIFICATE_PASSWORD`, `APPLE_SIGNING_IDENTITY`, `APPLE_ID`, `APPLE_PASSWORD`, `APPLE_TEAM_ID`) and a Windows code-signing certificate as repository secrets and pass them as environment variables to the "Build the app and installers" step (Tauri reads the Apple ones from there; drop `signingIdentity: "-"` from tauri.conf.json then).
