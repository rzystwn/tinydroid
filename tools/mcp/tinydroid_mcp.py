#!/usr/bin/env python3
"""MCP stdio bridge to a running Tinydroid agent API (`tinydroid --agent PORT`).

The device stays the one Tinydroid process on the computer; this bridge only translates MCP tool
calls to the local HTTP API in host/src/agent.rs. It uses only the Python standard library.
"""
import argparse
import http.client
import json
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

URL = "http://127.0.0.1:8765"
NAME = "tinydroid"


class ToolError(Exception):
    pass


def api(op, timeout=120, **args):
    body = json.dumps(dict(op=op, **args)).encode("utf-8")
    req = urllib.request.Request(URL + "/api", data=body, headers={"Content-Type": "application/json"})
    last = None
    # The device process is replaced when another app opens or the home screen refreshes after an
    # install; its API is down for a moment then, so retry connections for a few seconds.
    for attempt in range(30):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            if not data.get("ok"):
                raise ToolError(data.get("error") or "request failed")
            return data
        except urllib.error.HTTPError as e:
            last = e
            if e.code >= 500 and attempt < 29:
                time.sleep(0.25)
                continue
            raise ToolError("HTTP %s" % e.code)
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError, http.client.HTTPException) as e:
            last = e
            time.sleep(0.25)
    raise ToolError("cannot reach Tinydroid at %s: %s" % (URL, last))


def parse_bounds(s):
    try:
        a, b = s.split("][")
        x1, y1 = [int(v) for v in a.strip("[]").split(",")]
        x2, y2 = [int(v) for v in b.strip("[]").split(",")]
        return [x1, y1, x2, y2]
    except Exception:
        return [0, 0, 0, 0]


def parse_ui(xml):
    root = ET.fromstring(xml)
    def one(e):
        out = {}
        for k, attr in (("text", "text"), ("desc", "content-desc"), ("id", "resource-id"), ("class", "class"), ("pkg", "package")):
            v = e.attrib.get(attr, "")
            if v:
                out[k] = v
        for k in ("clickable", "long-clickable", "scrollable", "editable", "focused", "selected", "checked", "enabled", "password"):
            a = e.attrib.get(k)
            if a == "true":
                out[k] = True
            elif k == "enabled" and a == "false":
                out[k] = False
        b = e.attrib.get("bounds", "")
        if b:
            out["bounds"] = parse_bounds(b)
        kids = [one(c) for c in list(e)]
        if kids:
            out["children"] = kids
        return out
    node = root.find("node")
    return {"rotation": int(root.attrib.get("rotation", "0")), "root": one(node) if node is not None else None}


def dump_ui():
    return api("ui_dump", timeout=30)["xml"]


def ui_json():
    return parse_ui(dump_ui())


def all_nodes(n, out=None):
    if out is None:
        out = []
    if not n:
        return out
    out.append(n)
    for c in n.get("children", []):
        all_nodes(c, out)
    return out


TOOLS = [
    ("device_info", "Screen size, current package, data folder and device time.",
     {"type": "object", "properties": {}}),
    ("screenshot", "PNG picture of the current screen (returns an image).",
     {"type": "object", "properties": {}}),
    ("ui_dump", "Accessibility tree of the focused window as JSON with text, content-desc, resource id, class, package, bounds and flags.",
     {"type": "object", "properties": {"raw": {"type": "boolean", "description": "Return the raw uiautomator XML instead of JSON."}}}),
    ("tap", "Tap at screen coordinates in pixels.",
     {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}}, "required": ["x", "y"]}),
    ("long_press", "Press and hold at screen coordinates.",
     {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "duration_ms": {"type": "integer", "default": 700}}, "required": ["x", "y"]}),
    ("swipe", "Swipe from (x1,y1) to (x2,y2) over duration_ms.",
     {"type": "object", "properties": {"x1": {"type": "number"}, "y1": {"type": "number"}, "x2": {"type": "number"}, "y2": {"type": "number"}, "duration_ms": {"type": "integer", "default": 300}}, "required": ["x1", "y1", "x2", "y2"]}),
    ("scroll", "Send a wheel scroll at (x,y); dx/dy are wheel deltas.",
     {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "dx": {"type": "number", "default": 0}, "dy": {"type": "number", "default": 0}}, "required": ["x", "y"]}),
    ("text", "Type text into the focused field. submit=true presses Enter afterwards.",
     {"type": "object", "properties": {"text": {"type": "string"}, "submit": {"type": "boolean", "default": False}}, "required": ["text"]}),
    ("key", "Send a key event by name (back, home, recents, enter, delete, tab, escape, up, down, left, right, volume_up, volume_down, power, menu, search, space) or Android keycode number.",
     {"type": "object", "properties": {"key": {"type": ["string", "integer"]}}, "required": ["key"]}),
    ("launch_app", "Launch an installed app by package; activity is optional (e.g. .MainActivity).",
     {"type": "object", "properties": {"package": {"type": "string"}, "activity": {"type": "string"}}, "required": ["package"]}),
    ("stop_app", "Force-stop an app by package.",
     {"type": "object", "properties": {"package": {"type": "string"}}, "required": ["package"]}),
    ("list_apps", "List installed packages with their APK paths.",
     {"type": "object", "properties": {}}),
    ("install_apk", "Install an APK from a path on the computer running Tinydroid (uses the device shell `pm install -r`).",
     {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}),
    ("uninstall_app", "Uninstall a package; keep_data=true keeps its data.",
     {"type": "object", "properties": {"package": {"type": "string"}, "keep_data": {"type": "boolean", "default": False}}, "required": ["package"]}),
    ("clear_app_data", "Clear an app's data with `pm clear`.",
     {"type": "object", "properties": {"package": {"type": "string"}}, "required": ["package"]}),
    ("grant_permission", "Grant a runtime permission with `pm grant`.",
     {"type": "object", "properties": {"package": {"type": "string"}, "permission": {"type": "string"}}, "required": ["package", "permission"]}),
    ("revoke_permission", "Revoke a runtime permission with `pm revoke`.",
     {"type": "object", "properties": {"package": {"type": "string"}, "permission": {"type": "string"}}, "required": ["package", "permission"]}),
    ("shell", "Run a shell command in the device (the same shell as adb/console). Returns exit code and combined output.",
     {"type": "object", "properties": {"command": {"type": "string"}, "timeout_ms": {"type": "integer", "default": 30000}}, "required": ["command"]}),
    ("logcat", "Read the last N lines of the device logcat.",
     {"type": "object", "properties": {"lines": {"type": "integer", "default": 200}}}),
    ("push_file", "Copy a file from the computer into the device (/sdcard/... or /data/...).",
     {"type": "object", "properties": {"local_path": {"type": "string"}, "device_path": {"type": "string"}}, "required": ["local_path", "device_path"]}),
    ("pull_file", "Copy a file from the device (/sdcard/..., /data/..., /system/...) to the computer.",
     {"type": "object", "properties": {"device_path": {"type": "string"}, "local_path": {"type": "string"}}, "required": ["device_path", "local_path"]}),
    ("current_activity", "Current foreground package and activity if known.",
     {"type": "object", "properties": {}}),
    ("rotate", "Set device rotation: 0 portrait, 1 landscape, 2 reverse portrait, 3 reverse landscape.",
     {"type": "object", "properties": {"orientation": {"type": "string", "enum": ["0", "1", "2", "3"]}}, "required": ["orientation"]}),
    ("wait", "Wait for milliseconds while the device keeps running.",
     {"type": "object", "properties": {"ms": {"type": "integer"}}, "required": ["ms"]}),
    ("wait_for_text", "Wait until a node with matching text, content-desc or resource id appears; returns the node or an error on timeout.",
     {"type": "object", "properties": {"text": {"type": "string"}, "timeout_ms": {"type": "integer", "default": 10000}, "exact": {"type": "boolean", "default": False}}, "required": ["text"]}),
    ("wait_for_app", "Wait until the foreground package equals package, or timeout.",
     {"type": "object", "properties": {"package": {"type": "string"}, "timeout_ms": {"type": "integer", "default": 15000}}, "required": ["package"]}),
]


def text_result(obj, is_error=False):
    if isinstance(obj, str):
        t = obj
    else:
        t = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return {"content": [{"type": "text", "text": t}], "isError": is_error}


def call_tool(name, a):
    if name == "device_info":
        return text_result(api("info"))
    if name == "screenshot":
        r = api("screenshot", timeout=60)
        return {"content": [
            {"type": "image", "data": r["image"], "mimeType": "image/png"},
            {"type": "text", "text": "%dx%d PNG" % (r["width"], r["height"])},
        ]}
    if name == "ui_dump":
        xml = dump_ui()
        if a.get("raw"):
            return text_result(xml)
        return text_result(parse_ui(xml))
    if name == "tap":
        return text_result(api("tap", x=a["x"], y=a["y"]))
    if name == "long_press":
        return text_result(api("long_press", x=a["x"], y=a["y"], duration_ms=a.get("duration_ms", 700)))
    if name == "swipe":
        return text_result(api("swipe", x1=a["x1"], y1=a["y1"], x2=a["x2"], y2=a["y2"], duration_ms=a.get("duration_ms", 300)))
    if name == "scroll":
        return text_result(api("scroll", x=a["x"], y=a["y"], dx=a.get("dx", 0), dy=a.get("dy", 0)))
    if name == "text":
        return text_result(api("text", text=a["text"], submit=bool(a.get("submit", False))))
    if name == "key":
        return text_result(api("key", key=a["key"]))
    if name == "launch_app":
        return text_result(api("launch_app", package=a["package"], activity=a.get("activity", "")))
    if name == "stop_app":
        return text_result(api("stop_app", package=a["package"]))
    if name == "list_apps":
        return text_result(api("list_apps"))
    if name == "install_apk":
        return text_result(api("install_apk", path=a["path"], timeout=180))
    if name == "uninstall_app":
        return text_result(api("uninstall_app", package=a["package"], keep_data=bool(a.get("keep_data", False))))
    if name == "clear_app_data":
        return text_result(api("clear_app_data", package=a["package"]))
    if name == "grant_permission":
        return text_result(api("grant_permission", package=a["package"], permission=a["permission"]))
    if name == "revoke_permission":
        return text_result(api("revoke_permission", package=a["package"], permission=a["permission"]))
    if name == "shell":
        return text_result(api("shell", command=a["command"], timeout_ms=a.get("timeout_ms", 30000), timeout=180))
    if name == "logcat":
        return text_result(api("logcat", lines=a.get("lines", 200), timeout=30))
    if name == "push_file":
        return text_result(api("push_file", local_path=a["local_path"], device_path=a["device_path"]))
    if name == "pull_file":
        return text_result(api("pull_file", device_path=a["device_path"], local_path=a["local_path"]))
    if name == "current_activity":
        return text_result(api("current_activity"))
    if name == "rotate":
        return text_result(api("rotate", orientation=str(a["orientation"])))
    if name == "wait":
        time.sleep(max(0, int(a["ms"])) / 1000.0)
        return text_result({"waited_ms": int(a["ms"])})
    if name == "wait_for_text":
        needle = a["text"]
        exact = bool(a.get("exact", False))
        end = time.time() + max(0, int(a.get("timeout_ms", 10000))) / 1000.0
        last_error = None
        while True:
            try:
                tree = ui_json()
                for n in all_nodes(tree.get("root")):
                    vals = [n.get("text", ""), n.get("desc", ""), n.get("id", "")]
                    if any((v == needle if exact else needle in v) for v in vals if v):
                        return text_result({"found": True, "node": n})
            except Exception as e:
                last_error = e
            if time.time() >= end:
                raise ToolError("text not found in time: %s%s" % (needle, (" (%s)" % last_error) if last_error else ""))
            time.sleep(0.4)
    if name == "wait_for_app":
        pkg = a["package"]
        end = time.time() + max(0, int(a.get("timeout_ms", 15000))) / 1000.0
        while True:
            r = api("info")
            if r.get("package") == pkg:
                return text_result({"found": True, **r})
            if time.time() >= end:
                raise ToolError("app not in foreground in time: %s (current: %s)" % (pkg, r.get("package")))
            time.sleep(0.3)
    raise ToolError("unknown tool: %s" % name)


def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        pv = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": pv,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": NAME, "version": "0.11.4-personal"},
        }}
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": n, "description": d, "inputSchema": s} for n, d, s in TOOLS
        ]}}
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            r = call_tool(p.get("name"), p.get("arguments") or {})
        except Exception as e:
            r = text_result("error: %s" % e, True)
        return {"jsonrpc": "2.0", "id": mid, "result": r}
    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: %s" % method}}


def read_message():
    first = sys.stdin.buffer.readline()
    if not first:
        return None
    if first.lower().startswith(b"content-length:"):
        try:
            n = int(first.split(b":", 1)[1].strip())
        except Exception:
            return None
        while True:
            line = sys.stdin.buffer.readline()
            if not line or line in (b"\r\n", b"\n"):
                break
        raw = sys.stdin.buffer.read(n)
    else:
        raw = first.strip()
        if not raw:
            return read_message()
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        print("mcp: bad json: %s" % e, file=sys.stderr)
        return None


def write_message(msg):
    sys.stdout.buffer.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def main():
    global URL
    p = argparse.ArgumentParser(description="MCP bridge for Tinydroid's agent API")
    p.add_argument("--url", default=URL, help="Tinydroid agent API base URL (default %(default)s)")
    args = p.parse_args()
    URL = args.url.rstrip("/")
    while True:
        msg = read_message()
        if msg is None:
            if not sys.stdin.buffer.readable():
                break
            # EOF on stdin ends the bridge
            try:
                if sys.stdin.closed:
                    break
            except Exception:
                pass
            break
        if isinstance(msg, list):
            msgs = msg
        else:
            msgs = [msg]
        out = []
        for m in msgs:
            r = handle(m)
            if r is not None:
                out.append(r)
        if len(msgs) == 1 and out:
            write_message(out[0])
        elif out:
            write_message(out)


if __name__ == "__main__":
    main()
