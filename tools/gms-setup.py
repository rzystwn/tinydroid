#!/usr/bin/env python3
"""Put the official Android 11 GMS/GSF/Play Store APKs into a Tinydroid --data folder.

Tested with the ARM64 Android 11 (API 30) google_apis_playstore emulator image:

  curl -fL -o playstore-30.zip \
    https://dl.google.com/android/repository/sys-img/google_apis_playstore/arm64-v8a-30_r10-linux.zip

  python3 tools/gms-setup.py --image playstore-30.zip --data /root/td-gms

The APKs stay outside the repository: this script only reads the downloaded image,
extracts product/system_ext with debugfs, patches the GMS versionCode so Play Store
23.0.21 accepts it (it asks for 202390000; the image ships 201817019), and copies
the three packages into <data>/data/app/.  Requires `debugfs` (e2fsprogs).
"""
import argparse
import io
import os
import shutil
import struct
import subprocess
import sys
import zipfile

GMS_VERSION = 202390000

APKS = {
    "product": {
        "/priv-app/PrebuiltGmsCore/PrebuiltGmsCore.apk": "gms",
        "/priv-app/Phonesky/Phonesky.apk": "phonesky",
    },
    "system_ext": {
        "/priv-app/GoogleServicesFramework/GoogleServicesFramework.apk": "gsf",
    },
}

OUT = {
    "gms": "com.google.android.gms.apk",
    "gsf": "com.google.android.gsf.apk",
    "phonesky": "com.android.vending.apk",
}


def extract_super(img, outdir, names):
    """Extract logical partitions from an Android 11 super (GPT + LP metadata)."""
    os.makedirs(outdir, exist_ok=True)
    with open(img, "rb") as f:
        b = f.read(1 << 20)
        assert b[512:520] == b"EFI PART", "not a GPT disk image"
        first = struct.unpack_from("<Q", b, 512 + 72)[0]
        n, size = struct.unpack_from("<II", b, 512 + 80)
        sup = None
        for i in range(n):
            p = b[first * 512 + i * size:][:size]
            if p[56:].decode("utf-16le").rstrip("\0") == "super":
                sup = struct.unpack_from("<Q", p, 32)[0] * 512
        assert sup is not None, "no super partition"
        f.seek(sup + 12288)
        h = f.read(1 << 16)
        assert h[:4] == b"0PLA", "unsupported super layout (not Android 11 LP metadata)"
        head = struct.unpack_from("<I", h, 8)[0]
        t = struct.unpack_from("<12I", h, 80)
        for i in range(t[1]):
            p = h[head + t[0] + i * t[2]:]
            name = p[:36].rstrip(b"\0").decode()
            attrs, e, k, g = struct.unpack_from("<IIII", p, 36)
            if name not in names:
                continue
            out = os.path.join(outdir, name + ".ext4")
            with open(out, "wb") as o:
                for j in range(k):
                    sectors, kind, start = struct.unpack_from("<QIQ", h, head + t[3] + (e + j) * t[5])
                    if kind != 0:
                        raise SystemExit("non-linear extent in " + name)
                    f.seek(sup + start * 512)
                    left = sectors * 512
                    while left > 0:
                        d = f.read(min(1 << 20, left))
                        if not d:
                            break
                        o.write(d)
                        left -= len(d)
            print("extracted", name, out)


def debugfs_dump(ext4, src, dst):
    if not shutil.which("debugfs"):
        raise SystemExit("debugfs not found: install e2fsprogs")
    r = subprocess.run(["debugfs", "-R", "dump %s %s" % (src, dst), ext4],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0 or not os.path.exists(dst) or os.path.getsize(dst) == 0:
        raise SystemExit("debugfs dump failed for %s in %s: %s" % (
            src, ext4, (r.stderr or r.stdout).decode("utf-8", "replace").strip()))


def manifest_strings_and_find(data, elem, attr, new_val=None):
    """Find (or patch) an integer attribute in an Android binary XML manifest."""
    pos = 8
    strings = None
    utf8 = False
    while pos + 8 <= len(data):
        typ, hsz, sz = struct.unpack_from("<HHI", data, pos)
        if sz == 0:
            break
        if typ == 1:
            count, style_count, flags, strings_start, styles_start = struct.unpack_from("<IIIII", data, pos + 8)
            utf8 = bool(flags & 0x100)
            strs = []
            for i in range(count):
                o = pos + strings_start + struct.unpack_from("<I", data, pos + hsz + i * 4)[0]
                if utf8:
                    n = data[o]; o += 1
                    if n & 0x80:
                        n = ((n & 0x7f) << 8) | data[o]; o += 1
                    m = data[o]; o += 1
                    if m & 0x80:
                        m = ((m & 0x7f) << 8) | data[o]; o += 1
                    strs.append(data[o:o + m].decode("utf-8", "replace"))
                else:
                    n = struct.unpack_from("<H", data, o)[0]; o += 2
                    if n & 0x8000:
                        n = ((n & 0x7fff) << 16) | struct.unpack_from("<H", data, o)[0]; o += 2
                    strs.append(data[o:o + n * 2].decode("utf-16le", "replace"))
            strings = strs
        pos += sz
    if strings is None or attr not in strings:
        raise SystemExit("attribute %s not found in manifest strings" % attr)
    aname_idx = strings.index(attr)
    found = []
    pos = 8
    while pos + 8 <= len(data):
        typ, hsz, sz = struct.unpack_from("<HHI", data, pos)
        if sz == 0:
            break
        if typ == 0x0102:
            ns, name = struct.unpack_from("<II", data, pos + 16)
            a_start, a_size, a_count = struct.unpack_from("<HHH", data, pos + 24)
            if name < len(strings) and strings[name] == elem:
                for i in range(a_count):
                    apos = pos + 16 + a_start + i * a_size
                    ans, aname, raw, vsize, vres0, vtype, vdata = struct.unpack_from("<IIIHBBI", data, apos)
                    if aname == aname_idx:
                        found.append((apos + 16, vdata))
        pos += sz
    if not found:
        raise SystemExit("attribute %s of <%s> not found" % (attr, elem))
    if new_val is None:
        return found
    out = bytearray(data)
    for off, old in found:
        struct.pack_into("<I", out, off, new_val)
    return bytes(out), [old for _, old in found]


def patch_gms_version(src, dst, version):
    raw = open(src, "rb").read()
    z = zipfile.ZipFile(io.BytesIO(raw))
    eocd = raw.rfind(b"PK\x05\x06")
    cd_size, cd_off = struct.unpack_from("<II", raw, eocd + 12)
    foot = raw[cd_off - 24:cd_off]
    if not foot.endswith(b"APK Sig Block 42"):
        raise SystemExit("no APK signing block in " + src)
    block_size = struct.unpack_from("<Q", foot, 0)[0]
    block = raw[cd_off - block_size:cd_off]  # kept as-is: certificates stay the same
    buf = io.BytesIO()
    old = None
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in z.infolist():
            b = z.read(info.filename)
            if info.filename == "AndroidManifest.xml":
                b, olds = manifest_strings_and_find(b, "manifest", "versionCode", version)
                old = olds[0]
            zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            zi.compress_type = info.compress_type
            zi.external_attr = info.external_attr
            zi.internal_attr = info.internal_attr
            zi.create_system = info.create_system
            zout.writestr(zi, b)
    new = buf.getvalue()
    e2 = new.rfind(b"PK\x05\x06")
    cd2_size, cd2_off = struct.unpack_from("<II", new, e2 + 12)
    out = bytearray(new[:cd2_off])
    out += block
    out += new[cd2_off:e2]
    eocd2 = bytearray(new[e2:])
    struct.pack_into("<I", eocd2, 16, cd2_off + len(block))
    out += eocd2
    with open(dst, "wb") as f:
        f.write(out)
    print("patched GMS versionCode %s -> %s" % (old, version))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", required=True, help="android-11 google_apis_playstore arm64-v8a zip (or its system.img)")
    ap.add_argument("--data", required=True, help="Tinydroid --data folder (APKs go to <data>/data/app/)")
    ap.add_argument("--work", default="/root/tinydroid-gms-work", help="temporary extraction folder")
    a = ap.parse_args()

    work = os.path.abspath(a.work)
    os.makedirs(work, exist_ok=True)
    img = a.image
    if zipfile.is_zipfile(img):
        with zipfile.ZipFile(img) as z:
            names = [n for n in z.namelist() if n.endswith("system.img")]
            if not names:
                raise SystemExit("no system.img inside " + img)
            img = os.path.join(work, "system.img")
            print("extracting", names[0], "->", img)
            with z.open(names[0]) as s, open(img, "wb") as d:
                shutil.copyfileobj(s, d)
    extract_super(img, work, {"product", "system_ext"})

    apks = os.path.join(work, "apks")
    os.makedirs(apks, exist_ok=True)
    raw_paths = {}
    for part, files in APKS.items():
        ext4 = os.path.join(work, part + ".ext4")
        for src, key in files.items():
            dst = os.path.join(apks, OUT[key])
            debugfs_dump(ext4, src, dst)
            raw_paths[key] = dst
            print("dumped", key, os.path.getsize(dst), "bytes")

    appdir = os.path.join(a.data, "data", "app")
    os.makedirs(appdir, exist_ok=True)
    patch_gms_version(raw_paths["gms"], os.path.join(appdir, OUT["gms"]), GMS_VERSION)
    for key in ("gsf", "phonesky"):
        shutil.copyfile(raw_paths[key], os.path.join(appdir, OUT[key]))
    for f in OUT.values():
        p = os.path.join(appdir, f)
        print("ready", p, os.path.getsize(p), "bytes")
    print("\nStart Tinydroid with: target/quick/tinydroid --data %s --net --no-stats --agent 8765" % a.data)


if __name__ == "__main__":
    main()
