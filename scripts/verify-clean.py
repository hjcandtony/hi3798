#!/usr/bin/env python3
"""Cleanliness gate for the built rootfs. Fails the build on any third-party residue.

Usage: python3 verify-clean.py ROOTFS_DIR REPORT_OUT
"""
import os
import re
import stat
import sys

BANNED_PKG_RE = re.compile(
    r"histb|linkease|alist|frpc|ddnsto|tailscale|photoalbum|filebrowser|nas-media"
    r"|vsftpd-web|root-passwd|root-password|^install-|vipupgrade|pip-select|vlmcsd"
    r"|transmission|aria2|samba|nfs-kernel|vsftpd|nginx|php"
)
BANNED_BYTES = [b"ecoo.top", b"slitaz.tk", b"ecoo1234", b"register-api"]
EXTRA_ROOT_ALLOW = {
    "/etc/hostname", "/etc/hosts", "/etc/fstab", "/etc/resolv.conf",
    "/etc/apt/sources.list", "/etc/netplan/10-dhcp-all-interfaces.yaml",
    "/etc/ssh/sshd_config.d/10-clean.conf",
    "/root/.ssh/authorized_keys",
    "/etc/ld.so.cache", "/etc/group-", "/etc/shadow-", "/etc/passwd-",
    "/etc/subuid", "/etc/subgid", "/etc/subuid-", "/etc/subgid-",
    "/etc/ssh/ssh_host_rsa_key", "/etc/ssh/ssh_host_rsa_key.pub",
    "/etc/ssh/ssh_host_ecdsa_key", "/etc/ssh/ssh_host_ecdsa_key.pub",
    "/etc/ssh/ssh_host_ed25519_key", "/etc/ssh/ssh_host_ed25519_key.pub",
    "/etc/ssh/ssh_host_dsa_key", "/etc/ssh/ssh_host_dsa_key.pub",
    "/usr/local/sbin/factory-reset", "/usr/local/sbin/reset-clean",
    "/etc/motd", "/root/RECOVERY-README.txt",
}
STRICT_DIRS = ["/opt", "/usr/local/bin", "/usr/local/sbin", "/usr/local/lib",
               "/etc/sudoers.d", "/etc/cron.d", "/etc/cron.daily",
               "/etc/cron.hourly", "/etc/cron.weekly", "/etc/cron.monthly",
               "/etc/profile.d", "/etc/system-init.d", "/etc/first_init.d"]


def main():
    root = sys.argv[1]
    report_path = sys.argv[2]
    failures = []
    warnings = []
    lines = []

    def log(s):
        lines.append(s)
        print(s)

    log("=== CLEANLINESS GATE REPORT ===")

    # 1. dpkg status: only "install ok installed" allowed; no half-configured/broken packages
    status_path = os.path.join(root, "var/lib/dpkg/status")
    text = open(status_path, encoding="utf-8", errors="replace").read()
    pkgs = []
    bad_status = []
    for block in text.split("\n\n"):
        m = re.search(r"^Package: (\S+)", block, re.M)
        st = re.search(r"^Status: (.+)$", block, re.M)
        if m and st:
            name, state = m.group(1), st.group(1).strip()
            pkgs.append(name)
            if state != "install ok installed":
                bad_status.append("%s (%s)" % (name, state))
    log("Installed packages: %d" % len(pkgs))
    if bad_status:
        failures.append("Non-clean package states: %s" % ", ".join(bad_status[:20]))
    hit_pkgs = [p for p in pkgs if BANNED_PKG_RE.search(p)]
    if hit_pkgs:
        failures.append("Banned packages present: %s" % ", ".join(hit_pkgs))
    else:
        log("PASS: no histb / NAS / third-party packages")

    # 2. Package-owned files list (includes conffiles) for orphan detection
    info_dir = os.path.join(root, "var/lib/dpkg/info")
    owned = set()
    for fn in os.listdir(info_dir):
        if fn.endswith(".list") or fn.endswith(".conffiles"):
            for ln in open(os.path.join(info_dir, fn), encoding="utf-8", errors="replace"):
                p = ln.strip()
                if p.startswith("/"):
                    owned.add(p.rstrip("/") or "/")
    allowed = owned | EXTRA_ROOT_ALLOW

    # 3. Orphan files in strict third-party hotspots -> hard fail
    for d in STRICT_DIRS:
        dp = os.path.join(root, d.lstrip("/"))
        if not os.path.isdir(dp):
            continue
        for dirpath, dirnames, filenames in os.walk(dp):
            rel_dir = dirpath[len(root):].replace(os.sep, "/") or "/"
            if rel_dir == "/opt":
                # /opt must be completely empty
                if dirnames or filenames:
                    failures.append("/opt is not empty: %s" % (filenames + dirnames))
            for fn in filenames:
                rel = (rel_dir.rstrip("/") + "/" + fn)
                if rel not in allowed:
                    if d in ("/usr/local/bin", "/usr/local/sbin") or d.startswith("/opt") \
                       or d.startswith("/etc/cron") or d == "/etc/system-init.d" \
                       or d == "/etc/first_init.d" or d.startswith("/usr/local/lib") \
                       or d == "/etc/sudoers.d":
                        failures.append("Orphan file in %s: %s" % (d, rel))
                    else:
                        warnings.append("Non-package file in %s: %s" % (d, rel))

    # 4. systemd units: nothing custom directly inside /etc/systemd/system
    sysd_etc = os.path.join(root, "etc/systemd/system")
    for dirpath, dirnames, filenames in os.walk(sysd_etc):
        rel_dir = dirpath[len(root):].replace(os.sep, "/")
        # skip wants/ and *.wants/ directories (only symlinks to packaged units allowed)
        in_wants = ".wants" in rel_dir
        for fn in filenames:
            if not (fn.endswith(".service") or fn.endswith(".timer") or fn.endswith(".target")):
                continue
            full = os.path.join(dirpath, fn)
            rel = (rel_dir.rstrip("/") + "/" + fn)
            if in_wants:
                if not os.path.islink(full):
                    failures.append("Non-symlink unit in .wants: %s" % rel)
                else:
                    # Resolve symlink inside ROOTFS, not on the GitHub host filesystem
                    link = os.readlink(full)
                    target_full = (os.path.normpath(os.path.join(root, link.lstrip("/")))
                                   if link.startswith("/")
                                   else os.path.normpath(os.path.join(dirpath, link)))
                    rel_target = target_full[len(root):].replace(os.sep, "/")
                    if not os.path.isfile(target_full):
                        failures.append("Broken unit symlink in rootfs: %s -> %s" % (rel, link))
                    elif rel_target not in owned:
                        failures.append("Unit symlink points to unpackaged file: %s -> %s" % (rel, rel_target))
            else:
                # must correspond to a packaged unit or be explicitly enabled symlink
                if os.path.islink(full):
                    link = os.readlink(full)
                    target_full = (os.path.normpath(os.path.join(root, link.lstrip("/")))
                                   if link.startswith("/")
                                   else os.path.normpath(os.path.join(dirpath, link)))
                    rel_target = target_full[len(root):].replace(os.sep, "/")
                else:
                    rel_target = rel
                if rel not in owned and rel_target not in owned:
                    failures.append("Custom/unpackaged systemd unit: %s" % rel)
    log("PASS: systemd unit ownership check done")

    # 5. sudoers: no NOPASSWD, sudoers.d only official files
    for sp in [os.path.join(root, "etc/sudoers")] + [
        os.path.join(root, "etc/sudoers.d", f)
        for f in (os.listdir(os.path.join(root, "etc/sudoers.d")) if os.path.isdir(os.path.join(root, "etc/sudoers.d")) else [])
        if os.path.isfile(os.path.join(root, "etc/sudoers.d", f))
    ]:
        if os.path.isfile(sp):
            content = open(sp, encoding="utf-8", errors="replace").read()
            if "NOPASSWD" in content:
                failures.append("NOPASSWD in %s" % sp[len(root):])
    log("PASS: sudoers NOPASSWD check")

    # 6. apt sources & keys: no third-party repos / keys
    src = open(os.path.join(root, "etc/apt/sources.list"), encoding="utf-8").read()
    if "ports.ubuntu.com" not in src and "ubuntu-ports" not in src and "mirror" not in src:
        failures.append("Unexpected sources.list content")
    sdir = os.path.join(root, "etc/apt/sources.list.d")
    if os.path.isdir(sdir) and os.listdir(sdir):
        failures.append("Non-empty /etc/apt/sources.list.d: %s" % os.listdir(sdir))
    kdir = os.path.join(root, "etc/apt/trusted.gpg.d")
    if os.path.isdir(kdir):
        keys = os.listdir(kdir)
        for k in keys:
            if "ubuntu" not in k.lower():
                failures.append("Non-Ubuntu apt key: %s" % k)
        log("APT trusted keys: %s" % ", ".join(keys))

    # 7. rc.local / login-prompt / users
    rcl = os.path.join(root, "etc/rc.local")
    if os.path.isfile(rcl):
        for ln in open(rcl, encoding="utf-8", errors="replace"):
            s = ln.strip()
            if s and not s.startswith("#") and s != "exit 0":
                failures.append("Active command in /etc/rc.local: %s" % s)
    for p in ["usr/bin/login-prompt.txt", "etc/login-prompt.txt"]:
        if os.path.exists(os.path.join(root, p)):
            failures.append("Found login-prompt: %s" % p)
    # root password hash present and non-trivial
    for ln in open(os.path.join(root, "etc/shadow"), encoding="utf-8"):
        if ln.startswith("root:"):
            h = ln.split(":")[1]
            if not h.startswith("$6$") or len(h) < 40:
                failures.append("Root password hash missing/weak")

    # 8. Byte scan of text/script/config files for known third-party domains & default password
    skip_ext = (".ko", ".so", ".pyc", ".gz")
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            if os.path.islink(p) or not os.path.isfile(p) or fn.endswith(skip_ext):
                continue
            sz = os.path.getsize(p)
            if sz > 20 * 1024 * 1024:
                continue
            try:
                data = open(p, "rb").read()
            except OSError:
                continue
            if b"\x7fELF" == data[:4] and sz > 2 * 1024 * 1024:
                continue
            scanned += 1
            for needle in BANNED_BYTES:
                if needle in data:
                    failures.append("Found %r in %s" % (needle.decode(), p[len(root):].replace(os.sep, "/")))
    log("Scanned %d files for third-party domains/default password strings" % scanned)

    log("Warnings (non-package but benign files): %d" % len(warnings))
    for w in warnings[:50]:
        log("  WARN " + w)
    if failures:
        log("RESULT: FAIL")
        for f in failures:
            log("  FAIL " + f)
        open(report_path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        sys.exit(1)
    log("RESULT: ALL CHECKS PASSED - CLEAN ROOTFS")
    open(report_path, "w", encoding="utf-8").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
