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
such as `{"op":"tap","x":360,"y":640}`; `GET /health` answers.

## Google Play services and the Play Store

This is a work in progress in the fork. Official GMS/GSF/Play Store APKs for Android 11
(API 30) are kept outside the repository (for example under `/tmp/google_apis-30/` or a folder
the user supplies). They must not be committed, and the fork does not redistribute them.

The upstream runtime is one process and one app at a time, with no Binder between processes;
GMS and the Play Store need several processes and services that stay alive while another app is
open. Any work here keeps that reality in mind and records what is required for the device in
this document when it is implemented.

## Known limitations

- One device per computer, as upstream. In Docker, pass `-v /dev/full:/dev/full` for the lock.
- Installing/uninstalling/clearing the current app or refreshing the home screen replaces the
  process; MCP calls retry connections for a few seconds.
- WebView pages need Chrome/Chromium on the Linux machine; Play Store sign-in will need it.
- `ui_dump` is empty for apps that draw their whole screen without accessibility nodes; use
  `screenshot` with a vision-capable agent then.
- Play Integrity, banking/DRM checks and apps that reject uncertified devices are not solved by
  making GMS run; those are separate limitations.
