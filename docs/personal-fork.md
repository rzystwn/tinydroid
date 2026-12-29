# Personal fork: AI agent control and Google Play / GMS

This fork (`rzystwn/tinydroid`) is for personal use on a Linux server (running under WSL2 on
Windows is the same Linux build). It deliberately goes beyond the upstream limits:

- Every app can be automated, not only apps built with `android:debuggable`.
- The agent shell runs as root (uid 0) and can read and write all app data and system paths the
  device exposes.
- Telemetry is not wanted; run with `--no-stats`.
- Google Play services and the Play Store may be installed for personal use (see below).
- Nothing here is sent to upstream and the fork is not intended as an upstream pull request.

## Build (Ubuntu 24.04, also WSL2)

```bash
sudo apt install clang lld openjdk-17-jdk zip unzip curl python3 e2fsprogs ca-certificates git build-essential
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
git clone https://github.com/rzystwn/tinydroid
cd tinydroid
tools/dev/siapkan.sh -y       # Android SDK tools and the Android 11 image (accepts the SDK licence)
tools/dev/java.sh              # builds tinydroid.dex / home.apk into image/
source "$HOME/.cargo/env"
cargo build --profile quick -p tinydroid
```

The system image is generated in `image/` and is not committed. Java changes need
`tools/dev/java.sh`; Rust changes need `cargo build`.

## Run the headless agent

The control API listens on `127.0.0.1:8765` (loopback only):

```bash
target/quick/tinydroid --agent 8765 --net --no-stats --data /tmp/tinydroid-data
```

Options useful with it:

- `--serve 8080` also shows the screen in a browser on the same computer.
- `--data DIR` isolates apps and data from `storage/`.
- `--agent PORT` keeps one device running in the foreground; open apps are replaced the same
  way as upstream (the API is unreachable for about a second while the process is replaced).
- `--app FILE` installs an APK for the run; `--share DIR` exposes a computer folder as
  `/sdcard/Computer`.

From another machine, tunnel the API and/or the browser page over SSH:

```bash
ssh -L 8765:127.0.0.1:8765 -L 8080:127.0.0.1:8080 user@server
```

Never expose the port with an unauthenticated public listener: it can tap, type, install apps
and run root shell commands in the device.

## MCP bridge

`tools/mcp/tinydroid_mcp.py` is a stdio MCP server using only the Python standard library. It
talks to the running agent API; it does not start a second device.

Example MCP client configuration (OpenCode, Claude Desktop, Cursor, etc.):

```json
{
  "mcpServers": {
    "tinydroid": {
      "command": "python3",
      "args": ["/absolute/path/to/tinydroid/tools/mcp/tinydroid_mcp.py", "--url", "http://127.0.0.1:8765"]
    }
  }
}
```

Tools:

| Tool | What it does |
|---|---|
| `device_info` | Screen size, current package, data folder |
| `screenshot` | PNG image of the screen |
| `ui_dump` | Accessibility tree as JSON (text, content-desc, resource id, class, package, bounds, flags); `raw: true` gives the uiautomator XML |
| `tap`, `long_press`, `swipe`, `scroll` | Touch input in screen pixels |
| `text`, `key` | Type text (optional `submit`), send Android key names or keycodes |
| `launch_app`, `stop_app`, `current_activity` | App lifecycle |
| `list_apps`, `install_apk`, `uninstall_app`, `clear_app_data` | Package operations |
| `grant_permission`, `revoke_permission` | Runtime permissions |
| `shell` | Root shell command (combined output and exit code) |
| `logcat` | Last N lines of logcat |
| `push_file`, `pull_file` | Files between the computer and `/sdcard`, `/data`, `/system` |
| `rotate` | Set rotation 0..3 |
| `wait`, `wait_for_text`, `wait_for_app` | Waiting helpers for agents |

The HTTP API itself (used by the bridge) is `POST http://127.0.0.1:8765/api` with a JSON body
such as `{"op":"tap","x":360,"y":640}`; `GET /health` answers. For debugging, an `info`/`ping`
request returns the screen size/package, and `{"op":"threads"}` returns a Java thread dump.
Set `TINYDROID_AGENT_EVENTS=1` before starting Tinydroid to also log UI events and
`start`/`finish`/`leave`/package/signature details to stderr.

## Google Play services and the Play Store

Official GMS/GSF/Play Store APKs are read from an official Android 11 emulator system image
and are **not** committed or redistributed. The tested pairing is the ARM64 Android 11
(API 30) `google_apis_playstore` image (`arm64-v8a-30_r10-linux.zip`):

- `com.google.android.gms` 20.18.17 (`PrebuiltGmsCore.apk`)
- `com.google.android.gsf` (`GoogleServicesFramework.apk`)
- `com.android.vending` 23.0.21 (`Phonesky.apk`)

The GMS versionCode is patched from 201817019 to 202390000 because Play Store 23.0.21 checks
that GMS is at least 202390000. The APK signing block is left untouched, so the Google
certificate (`f0fd6c5b...`, the same as Play Store) is still reported by PackageManager.
Do not mix the Android 12 (API 31) image's GMS 21.42 (`7ce83c1b...`): it needs API 31
`SdkExtensions` methods and the old verifier embedded in GSF/Play Store rejects its certificate.

Prepare a data folder and install the three packages (needs `debugfs` from `e2fsprogs`):

```bash
curl -fL -o playstore-30.zip \
  https://dl.google.com/android/repository/sys-img/google_apis_playstore/arm64-v8a-30_r10-linux.zip
python3 tools/gms-setup.py --image playstore-30.zip --data /root/td-gms
target/quick/tinydroid --data /root/td-gms --net --no-stats --agent 8765
```

How it works in this single-process runtime:

- `Pm.FRIENDS` (`com.google.android.gms`, `com.google.android.gsf`) are loaded beside the
  foreground app. Play Store is the foreground app; GMS/GSF Application objects are created
  from their real manifest classes by `Boot.beside` (on demand, serialized per package) and
  their activities, services, receivers and providers are resolved and run in the same process.
- `Pm` maps friend components, permissions, GSF/GMS providers and package lookups into the
  process; `Am` starts friend services, binds providers (`gservices`, fonts, ...) with their own
  package context and defers broadcasts while a friend Application is still being created.
- Trusted Google packages may write settings; `getSerial` returns `Build.UNKNOWN` for them;
  a stub `rollback` service avoids Play Store's "Android is missing rollback service" crash.
- `Compat.java` supplies the disabled compat changes for each target SDK to `bindApplication`.
- The Play Store sign-in flow reaches GMS `PreAddAccountActivity`/`MinuteMaidActivity` and renders
  `accounts.google.com/v3/signin/identifier` in WebView. On Windows the web engine runs a real
  headed Chrome/Chromium and presents an Android Chrome (not `; wv)` WebView) profile; with a
  non-existent account Google answers "Couldn't find this account" instead of the old
  "This browser or app may not be secure" block. An actual account login with password/2FA,
  Play Store app install, and third-party Google Sign-In still need real credentials and have not
  been automated.

WebView pages need Chrome/Chromium on Linux. On Windows the generic engine launches a visible
Chrome/Chromium window (`--headless=new` is only used with `TINYDROID_WEB_HEADLESS=1`); this is
deliberate, because Google rejects headless/embedded browser sign-ins. The page user agent is
controlled by `TINYDROID_WEB_UA`: `chrome` (default on Windows: mobile Chrome without `wv`, with a
Pixel 5 profile), `webview` (old Android WebView UA, default on Linux/WSL), `native` (no UA
override, real desktop Chrome) or `firefox`. On Linux `TINYDROID_WEB_HEADED=1` runs Chrome headed
instead of headless (requires a display). `TINYDROID_BROWSER=edge` selects WebView2 on Windows
when using the normal window, and `TINYDROID_BROWSER=/path/to/wrapper` selects another browser.

When running Tinydroid as root (for example the root user of WSL2), Chrome refuses to start
without `--no-sandbox`; either run Tinydroid as a normal user or point `TINYDROID_BROWSER` at a
wrapper script:

```sh
#!/bin/sh
exec /opt/google/chrome/chrome --no-sandbox "$@"
```

## Known limitations

- One device per computer, as upstream. In Docker, pass `-v /dev/full:/dev/full` for the lock.
- Installing/uninstalling/clearing the current app or refreshing the home screen replaces the
  process; MCP calls retry connections for a few seconds.
- WebView pages need Chrome/Chromium on the Linux machine, and Play Store sign-in needs a
  Google account and 2FA.
- GMS/GSF are co-resident approximations, not separate Android processes: services declared
  for other processes are not bound, providers of friends run in the foreground process, and
  all packages share one uid. Some Google features may still expect real multi-process Binder.
- Play Integrity, banking/DRM checks and apps that reject uncertified devices are not solved by
  making GMS run; those are separate limitations.
