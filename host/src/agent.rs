//! The local control API of this personal fork: JSON over HTTP on 127.0.0.1, used by the MCP bridge
//! (tools/mcp/tinydroid_mcp.py). The device stays the single device of the computer; this only
//! gives a program the hands, eyes and shell that a person at the window has.
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::sync::mpsc::{self, Receiver, Sender};
use std::time::{Duration, Instant};
use tinydroid_core::machine::Machine;

struct Job { req: Value, reply: Sender<Value> }

pub struct Agent {
    rx: Receiver<Job>,
    data: String,
    sys: String,
}

impl Agent {
    pub fn new(port: u16, data: &str, sys: &str) -> Result<Agent, String> {
        let l = TcpListener::bind((Ipv4Addr::LOCALHOST, port)).map_err(|e| format!("agent: port {port}: {e}"))?;
        let (tx, rx) = mpsc::channel::<Job>();
        std::thread::Builder::new().name("agent".into()).spawn(move || {
            for stream in l.incoming() {
                let Ok(mut s) = stream else { continue };
                let tx = tx.clone();
                let _ = handle_http(&mut s, tx);
            }
        }).map_err(|e| format!("agent thread: {e}"))?;
        Ok(Agent { rx, data: data.to_string(), sys: sys.to_string() })
    }

    /// Handle requests waiting for the device. Returns how long the caller may sleep.
    pub fn pump(&mut self, m: &mut Machine) -> u64 {
        let mut any = false;
        while let Ok(job) = self.rx.try_recv() {
            let r = self.dispatch(m, &job.req);
            let _ = job.reply.send(r);
            any = true;
        }
        if any { 0 } else { u64::MAX }
    }

    fn dispatch(&self, m: &mut Machine, v: &Value) -> Value {
        let op = s(v, "op").unwrap_or_default();
        let r = (|| -> Result<Value, String> {
            match op.as_str() {
                "info" | "ping" => Ok(json!({
                    "width": m.size().0, "height": m.size().1, "package": m.vm.ext.fw.pkg,
                    "data": self.data, "sys": self.sys, "now_ms": m.vm.host.now() / 1_000_000,
                })),
                "screenshot" => self.screenshot(m),
                "ui_dump" => self.ui_dump(m),
                "tap" => self.tap(m, v),
                "long_press" => self.long_press(m, v),
                "swipe" => self.swipe(m, v),
                "scroll" => self.scroll(m, v),
                "text" => self.text(m, v),
                "key" => self.key(m, v),
                "launch_app" => self.launch(m, v),
                "stop_app" => self.shell_json(m, &format!("am force-stop {}", need(v, "package")?), json!({})),
                "list_apps" => self.list_apps(m),
                "install_apk" => self.install_apk(m, v),
                "uninstall_app" => self.uninstall(m, v),
                "clear_app_data" => self.shell_json(m, &format!("pm clear {}", need(v, "package")?), json!({})),
                "grant_permission" => self.shell_json(m, &format!("pm grant {} {}", need(v, "package")?, need(v, "permission")?), json!({})),
                "revoke_permission" => self.shell_json(m, &format!("pm revoke {} {}", need(v, "package")?, need(v, "permission")?), json!({})),
                "shell" => self.shell_op(m, v),
                "logcat" => self.logcat(m, v),
                "push_file" => self.push_file(m, v),
                "pull_file" => self.pull_file(m, v),
                "current_activity" => Ok(json!({"package": m.vm.ext.fw.pkg})),
                "threads" => Ok(json!({"text": m.vm.dump_threads()})),
                "rotate" => { m.turn(&s(v, "orientation").unwrap_or_default()); Ok(json!({})) },
                _ => Err(format!("unknown op: {op}")),
            }
        })();
        match r {
            Ok(mut x) => { if let Value::Object(ref mut o) = x { o.insert("ok".into(), Value::Bool(true)); } x }
            Err(e) => json!({"ok": false, "error": e}),
        }
    }

    fn screenshot(&self, m: &mut Machine) -> Result<Value, String> {
        let (sw, sh) = (m.size().0 as usize, m.size().1 as usize);
        let start = Instant::now();
        let px = loop {
            if let Some(p) = m.grab() { break p; }
            if start.elapsed() > Duration::from_secs(2) { return Err("nothing drawn yet".into()); }
            m.step(8_000_000);
        };
        let d = tinydroid_core::gfx::image::encode_png(sw, sh, false, &|x, y| px[y * sw + x]);
        Ok(json!({"width": sw, "height": sh, "mime": "image/png", "image": b64(&d)}))
    }

    fn ui_dump(&self, m: &mut Machine) -> Result<Value, String> {
        let (code, out) = shell(m, "uiautomator dump /dev/tty", 12000);
        let i = out.find("<hierarchy");
        let j = out.rfind("</hierarchy>");
        let xml = match (i, j) { (Some(a), Some(b)) if b >= a => out[a..b + "</hierarchy>".len()].to_string(), _ => String::new() };
        if xml.is_empty() {
            return Err(if out.trim().is_empty() { format!("uiautomator dump failed (exit {code})") } else { out.trim().to_string() });
        }
        Ok(json!({"xml": xml, "exit": code}))
    }

    fn tap(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let (x, y) = (fnum(v, "x")?, fnum(v, "y")?);
        m.touch(0, x, y); step_ms(m, 40); m.touch(1, x, y); step_ms(m, 120);
        Ok(json!({"x": x, "y": y}))
    }

    fn long_press(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let (x, y) = (fnum(v, "x")?, fnum(v, "y")?);
        let ms = v.get("duration_ms").and_then(Value::as_u64).unwrap_or(700);
        m.touch(0, x, y); step_ms(m, ms); m.touch(1, x, y); step_ms(m, 80);
        Ok(json!({"x": x, "y": y, "duration_ms": ms}))
    }

    fn swipe(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let (x1, y1, x2, y2) = (fnum(v, "x1")?, fnum(v, "y1")?, fnum(v, "x2")?, fnum(v, "y2")?);
        let ms = v.get("duration_ms").and_then(Value::as_u64).unwrap_or(300).max(40);
        let n = (ms / 16).max(1) as i32;
        m.touch(0, x1, y1);
        for k in 1..=n {
            step_ms(m, 16);
            let t = k as f32 / n as f32;
            m.touch(2, x1 + (x2 - x1) * t, y1 + (y2 - y1) * t);
        }
        m.touch(1, x2, y2);
        step_ms(m, 80);
        Ok(json!({"x1": x1, "y1": y1, "x2": x2, "y2": y2}))
    }

    fn scroll(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let (x, y) = (fnum(v, "x")?, fnum(v, "y")?);
        let dx = fnum_opt(v, "dx", 0.0);
        let dy = fnum_opt(v, "dy", 0.0);
        m.wheel(x, y, dx, dy, false);
        step_ms(m, 100);
        Ok(json!({"x": x, "y": y, "dx": dx, "dy": dy}))
    }

    fn text(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let t = need(v, "text")?;
        m.text(&t); step_ms(m, 100);
        if v.get("submit").and_then(Value::as_bool).unwrap_or(false) {
            m.key(0, 66, 0); step_ms(m, 30); m.key(1, 66, 0); step_ms(m, 100);
        }
        Ok(json!({"length": t.chars().count()}))
    }

    fn key(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let k = match v.get("key") {
            Some(Value::Number(n)) => n.as_i64().ok_or("key must be an integer")? as i32,
            Some(Value::String(s)) => keycode(s).ok_or_else(|| format!("unknown key: {s}"))?,
            _ => return Err("missing key".into()),
        };
        m.key(0, k, 0); step_ms(m, 30); m.key(1, k, 0); step_ms(m, 80);
        Ok(json!({"key": k}))
    }

    fn launch(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let pkg = need(v, "package")?;
        check_component(&pkg)?;
        let cmd = match s(v, "activity") {
            Some(a) if !a.is_empty() => { check_component(&a)?; format!("am start -n {}/{}", pkg, a) }
            _ => format!("monkey -p {} 1", pkg),
        };
        let (code, out) = shell(m, &cmd, 10000);
        if code != 0 && !out.contains("Events injected") && !out.contains("Status:") {
            return Err(format!("launch failed (exit {code}): {}", out.trim()));
        }
        Ok(json!({"package": pkg, "exit": code, "output": out}))
    }

    fn list_apps(&self, m: &mut Machine) -> Result<Value, String> {
        let (code, out) = shell(m, "pm list packages -f", 10000);
        if code != 0 { return Err(format!("pm list packages failed (exit {code}): {}", out.trim())); }
        let mut packages = vec![];
        for line in out.lines() {
            if let Some(r) = line.trim().strip_prefix("package:") {
                if let Some((_, pkg)) = r.rsplit_once('=') { packages.push(pkg.to_string()); }
                else if !r.is_empty() { packages.push(r.to_string()); }
            }
        }
        Ok(json!({"packages": packages, "output": out}))
    }

    fn install_apk(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let src = need(v, "path")?;
        let srcp = std::path::Path::new(&src);
        if !srcp.is_file() { return Err(format!("file not found: {src}")); }
        let tmp = format!("{}/data/local/tmp", self.data);
        std::fs::create_dir_all(&tmp).map_err(|e| format!("create {tmp}: {e}"))?;
        let name = srcp.file_name().and_then(|x| x.to_str()).unwrap_or("agent.apk");
        let safe: String = name.chars().map(|c| if c.is_ascii_alphanumeric() || "._-".contains(c) { c } else { '_' }).collect();
        let local = format!("{tmp}/agent-{safe}");
        std::fs::copy(srcp, &local).map_err(|e| format!("copy to {local}: {e}"))?;
        let dev = format!("/data/local/tmp/agent-{safe}");
        let (code, out) = shell(m, &format!("pm install -r '{}'", dev), 120000);
        let _ = std::fs::remove_file(&local);
        if code != 0 && !out.contains("Success") { return Err(format!("pm install failed (exit {code}): {}", out.trim())); }
        Ok(json!({"exit": code, "output": out}))
    }

    fn uninstall(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let pkg = need(v, "package")?;
        let keep = v.get("keep_data").and_then(Value::as_bool).unwrap_or(false);
        self.shell_json(m, &format!("pm uninstall {}{}", if keep { "-k " } else { "" }, pkg), json!({}))
    }

    fn shell_json(&self, m: &mut Machine, cmd: &str, extra: Value) -> Result<Value, String> {
        let (code, out) = shell(m, cmd, 30000);
        let mut x = extra;
        if let Value::Object(ref mut o) = x {
            o.insert("exit".into(), json!(code));
            o.insert("output".into(), json!(out));
        }
        Ok(x)
    }

    fn shell_op(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let cmd = need(v, "command")?;
        let ms = v.get("timeout_ms").and_then(Value::as_u64).unwrap_or(30000).min(600000);
        let (code, out) = shell(m, &cmd, ms);
        Ok(json!({"exit": code, "output": out}))
    }

    fn logcat(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let lines = v.get("lines").and_then(Value::as_u64).unwrap_or(200).min(20000) as usize;
        let (code, out) = shell(m, "logcat -d", 15000);
        let all: Vec<&str> = out.lines().collect();
        let start = all.len().saturating_sub(lines);
        Ok(json!({"exit": code, "output": all[start..].join("\n")}))
    }

    fn push_file(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let _ = m;
        let src = need(v, "local_path")?;
        let dst = need(v, "device_path")?;
        let host = self.device_host(&dst, false).ok_or_else(|| format!("unsupported device path: {dst}"))?;
        if let Some(p) = std::path::Path::new(&host).parent() { std::fs::create_dir_all(p).map_err(|e| e.to_string())?; }
        let n = std::fs::copy(&src, &host).map_err(|e| format!("copy {src} -> {dst}: {e}"))?;
        Ok(json!({"bytes": n}))
    }

    fn pull_file(&self, m: &mut Machine, v: &Value) -> Result<Value, String> {
        let _ = m;
        let src = need(v, "device_path")?;
        let dst = need(v, "local_path")?;
        let host = self.device_host(&src, true).ok_or_else(|| format!("unsupported device path: {src}"))?;
        let n = std::fs::copy(&host, &dst).map_err(|e| format!("pull {src} -> {dst}: {e}"))?;
        Ok(json!({"bytes": n}))
    }

    fn device_host(&self, p: &str, read: bool) -> Option<String> {
        if p.contains("..") { return None; }
        let p = if let Some(r) = p.strip_prefix("/sdcard") { format!("/storage/emulated/0{r}") } else { p.to_string() };
        if read && (p == "/system" || p.starts_with("/system/") || p == "/apex" || p.starts_with("/apex/")) {
            return Some(format!("{}{p}", self.sys));
        }
        if p == "/data" || p.starts_with("/data/") || p == "/storage" || p.starts_with("/storage/") {
            return Some(format!("{}{p}", self.data));
        }
        None
    }
}

fn handle_http(s: &mut TcpStream, tx: Sender<Job>) -> Result<(), String> {
    let _ = s.set_read_timeout(Some(Duration::from_secs(30)));
    let _ = s.set_write_timeout(Some(Duration::from_secs(120)));
    let mut buf = Vec::new();
    let mut tmp = [0u8; 8192];
    let head_end;
    loop {
        if let Some(i) = buf.windows(4).position(|w| w == b"\r\n\r\n") { head_end = i; break; }
        if buf.len() > 128 << 10 { return Err("headers too large".into()); }
        let n = s.read(&mut tmp).map_err(|e| e.to_string())?;
        if n == 0 { return Err("eof".into()); }
        buf.extend_from_slice(&tmp[..n]);
    }
    let head = String::from_utf8_lossy(&buf[..head_end]).into_owned();
    let mut lines = head.lines();
    let first = lines.next().unwrap_or("");
    let mut parts = first.split_whitespace();
    let method = parts.next().unwrap_or("");
    let path = parts.next().unwrap_or("");
    let mut clen = 0usize;
    for l in lines {
        if let Some((k, v)) = l.split_once(':') {
            if k.eq_ignore_ascii_case("content-length") { clen = v.trim().parse().unwrap_or(0); }
        }
    }
    if clen > 64 << 20 { return Err("body too large".into()); }
    let mut body = buf[head_end + 4..].to_vec();
    while body.len() < clen {
        let n = s.read(&mut tmp).map_err(|e| e.to_string())?;
        if n == 0 { break; }
        body.extend_from_slice(&tmp[..n]);
    }
    body.truncate(clen);
    let (status, ans) = if method == "GET" && (path == "/" || path == "/health") {
        (200, json!({"ok": true, "service": "tinydroid-agent"}))
    } else if method == "POST" && path == "/api" {
        match serde_json::from_slice::<Value>(&body) {
            Ok(v) => {
                let (rtx, rrx) = mpsc::channel();
                if tx.send(Job { req: v, reply: rtx }).is_err() { (500, json!({"ok": false, "error": "agent is stopping"})) }
                else { match rrx.recv_timeout(Duration::from_secs(120)) { Ok(x) => (200, x), Err(_) => (504, json!({"ok": false, "error": "device did not answer"})) } }
            }
            Err(e) => (400, json!({"ok": false, "error": format!("bad json: {e}")})),
        }
    } else { (404, json!({"ok": false, "error": "not found"})) };
    let b = serde_json::to_vec(&ans).unwrap_or_else(|_| b"{\"ok\":false}".to_vec());
    let head = format!("HTTP/1.1 {} {}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", status, if status == 200 { "OK" } else { "Error" }, b.len());
    s.write_all(head.as_bytes()).and_then(|_| s.write_all(&b)).and_then(|_| s.flush()).map_err(|e| e.to_string())
}

fn s(v: &Value, k: &str) -> Option<String> { v.get(k).and_then(Value::as_str).map(String::from) }
fn need(v: &Value, k: &str) -> Result<String, String> { s(v, k).filter(|x| !x.is_empty()).ok_or_else(|| format!("missing {k}")) }
fn fnum(v: &Value, k: &str) -> Result<f32, String> { v.get(k).and_then(Value::as_f64).map(|x| x as f32).ok_or_else(|| format!("missing number {k}")) }
fn fnum_opt(v: &Value, k: &str, d: f32) -> f32 { v.get(k).and_then(Value::as_f64).map(|x| x as f32).unwrap_or(d) }

fn check_component(x: &str) -> Result<(), String> {
    if x.is_empty() || !x.chars().all(|c| c.is_ascii_alphanumeric() || "._$-/".contains(c)) { return Err(format!("invalid component: {x}")); }
    Ok(())
}

fn keycode(s: &str) -> Option<i32> {
    if let Ok(n) = s.parse::<i32>() { return Some(n); }
    Some(match s.to_ascii_lowercase().as_str() {
        "home" => 3, "back" => 4, "call" => 5, "endcall" => 6, "up" => 19, "down" => 20, "left" => 21, "right" => 22,
        "volume_up" => 24, "volume_down" => 25, "power" => 26, "camera" => 27, "clear" => 28, "tab" => 61, "space" => 62,
        "enter" => 66, "del" | "delete" | "backspace" => 67, "menu" => 82, "search" => 84, "escape" | "esc" => 111,
        "move_home" => 122, "move_end" => 123, "app_switch" | "recents" => 187, "volume_mute" => 164,
        _ => return None,
    })
}

fn step_ms(m: &mut Machine, ms: u64) {
    let end = m.vm.host.now().saturating_add(ms.max(1) * 1_000_000);
    while m.vm.host.now() < end && m.vm.exit_code.is_none() { m.step(8_000_000); }
}

/// Run one shell command and return its exit code and combined output. The device is stepped while
/// the command runs, so commands that ask Java or wait for an app can finish.
fn shell(m: &mut Machine, cmd: &str, timeout_ms: u64) -> (i32, String) {
    if m.vm.ext.adb.is_none() { crate::adb::on(m); }
    let marker = "__TID_EXIT__";
    let full = format!("{cmd}\necho {marker}$?");
    let mut c = tinydroid_core::adb::Console::command_root(full);
    let start = Instant::now();
    let mut out: Vec<u8> = Vec::new();
    loop {
        let (_, b, over) = c.run(m);
        out.extend_from_slice(&b);
        if over { break; }
        if start.elapsed() > Duration::from_millis(timeout_ms.max(1000)) { break; }
        if out.len() > 16 << 20 { break; }
        let _ = m.step(8_000_000);
    }
    let text = String::from_utf8_lossy(&out).into_owned();
    match text.rfind(marker) {
        Some(i) => {
            let rest = text[i + marker.len()..].trim();
            let code = rest.split_whitespace().next().and_then(|x| x.parse::<i32>().ok()).unwrap_or(-1);
            let mut body = text[..i].to_string();
            while body.ends_with(['\r', '\n']) { body.pop(); }
            (code, body)
        }
        None => (-1, text),
    }
}

fn b64(d: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut o = String::with_capacity((d.len() + 2) / 3 * 4);
    for c in d.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        o.push(T[(n >> 18 & 63) as usize] as char);
        o.push(T[(n >> 12 & 63) as usize] as char);
        o.push(if c.len() > 1 { T[(n >> 6 & 63) as usize] as char } else { '=' });
        o.push(if c.len() > 2 { T[(n & 63) as usize] as char } else { '=' });
    }
    o
}
