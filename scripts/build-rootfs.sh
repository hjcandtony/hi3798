#!/usr/bin/env bash
# Build a clean Ubuntu 20.04.5 armhf minimal rootfs image for Hi3798MV100.
# Only official Ubuntu packages + factory kernel modules are included.
# Must run on an x86_64 Linux host with qemu-user-static (GitHub Actions ubuntu-22.04).
set -euo pipefail

if [ "$#" -ne 8 ]; then
  echo "Usage: $0 BASE_TAR BLOBS_DIR IMAGE_OUT SIZE_MB HOSTNAME APT_MIRROR ROOT_HASH_FILE SSH_PUBKEY_FILE" >&2
  exit 2
fi

BASE_TAR="$1"
BLOBS_DIR="$2"
IMAGE_OUT="$3"
IMAGE_SIZE_MB="$4"
HOST_NAME="EC6108V9C"
APT_MIRROR="$6"
ROOT_HASH_FILE="$7"
SSH_PUBKEY_FILE="$8"

WORKDIR="$(pwd)"
ROOTFS_DIR="$WORKDIR/_rootfs"
KVER="4.4.35_ecoo_81082668"

cleanup() {
  for p in dev/pts dev proc sys; do
    if mountpoint -q "$ROOTFS_DIR/$p" 2>/dev/null; then
      sudo umount -l "$ROOTFS_DIR/$p" 2>/dev/null || true
    fi
  done
}
trap cleanup EXIT

echo "==> Preparing rootfs directory"
sudo rm -rf "$ROOTFS_DIR"
mkdir -p "$ROOTFS_DIR"
sudo tar --numeric-owner -xzf "$BASE_TAR" -C "$ROOTFS_DIR"

echo "==> Writing official apt sources"
sudo tee "$ROOTFS_DIR/etc/apt/sources.list" >/dev/null <<EOF
deb ${APT_MIRROR} focal main restricted universe multiverse
deb ${APT_MIRROR} focal-updates main restricted universe multiverse
deb ${APT_MIRROR} focal-security main restricted universe multiverse
EOF
sudo rm -f "$ROOTFS_DIR"/etc/apt/sources.list.d/*

echo "==> Installing minimal official packages via qemu-arm-static"
sudo cp /usr/bin/qemu-arm-static "$ROOTFS_DIR/usr/bin/"
# Write reliable public DNS into chroot (host resolv.conf may point to 127.0.0.53)
sudo rm -f "$ROOTFS_DIR/etc/resolv.conf"
sudo tee "$ROOTFS_DIR/etc/resolv.conf" >/dev/null <<'EOF'
nameserver 223.5.5.5
nameserver 8.8.8.8
EOF
sudo tee "$ROOTFS_DIR/usr/sbin/policy-rc.d" >/dev/null <<'EOF'
#!/bin/sh
# Do not start services while building the rootfs
exit 101
EOF
sudo chmod 755 "$ROOTFS_DIR/usr/sbin/policy-rc.d"

sudo mkdir -p "$ROOTFS_DIR/dev/pts" "$ROOTFS_DIR/proc" "$ROOTFS_DIR/sys"
sudo mount --bind /dev "$ROOTFS_DIR/dev"
sudo mount --bind /proc "$ROOTFS_DIR/proc"
sudo mount --bind /sys "$ROOTFS_DIR/sys"
sudo mount --bind /dev/pts "$ROOTFS_DIR/dev/pts"

sudo chroot "$ROOTFS_DIR" /usr/bin/qemu-arm-static /bin/bash -c '
set -e
export DEBIAN_FRONTEND=noninteractive
export LANG=C.UTF-8
apt-get update -o Acquire::Retries=3
apt-get install -y --no-install-recommends \
  ubuntu-minimal \
  openssh-server \
  netplan.io \
  ca-certificates \
  busybox-static
apt-get clean
rm -rf /var/lib/apt/lists/*
'
cleanup

echo "==> Removing qemu / policy-rc.d build helpers"
sudo rm -f "$ROOTFS_DIR/usr/bin/qemu-arm-static" "$ROOTFS_DIR/usr/sbin/policy-rc.d"

echo "==> Copying factory kernel modules (${KVER})"
sudo mkdir -p "$ROOTFS_DIR/usr/lib/modules/${KVER}"
sudo cp -a "${BLOBS_DIR}/modules/${KVER}/." "$ROOTFS_DIR/usr/lib/modules/${KVER}/"

echo "==> Writing clean system configuration"
echo "$HOST_NAME" | sudo tee "$ROOTFS_DIR/etc/hostname" >/dev/null
sudo tee "$ROOTFS_DIR/etc/hosts" >/dev/null <<EOF
127.0.0.1 localhost
127.0.1.1 ${HOST_NAME}
EOF

# Same netplan config as the working reference device (networkd + DHCP on eth*)
sudo mkdir -p "$ROOTFS_DIR/etc/netplan"
sudo tee "$ROOTFS_DIR/etc/netplan/10-dhcp-all-interfaces.yaml" >/dev/null <<'EOF'
network:
  version: 2
  renderer: networkd
  ethernets:
    all-eth-interfaces:
      match:
        name: "e*"
      dhcp4: yes
      dhcp6: yes
      ipv6-privacy: yes
EOF
sudo chmod 600 "$ROOTFS_DIR/etc/netplan/10-dhcp-all-interfaces.yaml"

sudo tee "$ROOTFS_DIR/etc/fstab" >/dev/null <<'EOF'
/dev/mmcblk0p9 / ext4 defaults 0 1
tmpfs /tmp tmpfs defaults,nosuid 0 0
EOF

# Root password: 1234 (SHA-512 crypt hash), forced to change on first login (lastchg=0)
PASS_HASH='$6$h378EC61$42GNX9olBBpWv/FZNToeEC6HnJRYxqBEyZOHIoBJIU1U9N/hzFWS2tnBJ/ebG1eDO101KIXkxIpCcP.cR65Rs1'
sudo python3 - "$ROOTFS_DIR/etc/shadow" "$PASS_HASH" <<'PY'
import sys
path, phash = sys.argv[1], sys.argv[2]
lines = open(path, "r", encoding="utf-8").read().splitlines()
out = []
for line in lines:
    if line.startswith("root:"):
        parts = line.split(":")
        parts[1] = phash
        if len(parts) < 9:
            parts += [""] * (9 - len(parts))
        parts[2] = "0"   # last password change = day 0 -> must change at next login
        parts[3] = "0"
        parts[4] = "99999"
        line = ":".join(parts)
    out.append(line)
open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
PY
sudo chmod 640 "$ROOTFS_DIR/etc/shadow"

# SSH: allow root login with password (plus keyboard-interactive for forced password change)
sudo mkdir -p "$ROOTFS_DIR/etc/ssh/sshd_config.d"
sudo tee "$ROOTFS_DIR/etc/ssh/sshd_config.d/10-clean.conf" >/dev/null <<'EOF'
PermitRootLogin yes
PasswordAuthentication yes
KbdInteractiveAuthentication yes
ChallengeResponseAuthentication yes
PubkeyAuthentication yes
PermitEmptyPasswords no
UsePAM yes
X11Forwarding no
EOF
sudo chmod 644 "$ROOTFS_DIR/etc/ssh/sshd_config.d/10-clean.conf"

# Default MAC address 84:21:F1:51:0F:AC on ethernet interfaces
MAC_ADDR="84:21:F1:51:0F:AC"
sudo mkdir -p "$ROOTFS_DIR/etc/systemd/network"
sudo tee "$ROOTFS_DIR/etc/systemd/network/10-hi3798.link" >/dev/null <<EOF
[Match]
OriginalName=e*

[Link]
MACAddress=${MAC_ADDR}
EOF
# Filename 05- sorts before netplan's 10-netplan-*.network so networkd uses this one
sudo tee "$ROOTFS_DIR/etc/systemd/network/05-dhcp-mac.network" >/dev/null <<EOF
[Match]
Name=e*

[Link]
MACAddress=${MAC_ADDR}

[Network]
DHCP=yes
EOF

# systemd-networkd + resolved for DHCP/DNS; sshd; serial console on ttyAMA0 for TTL rescue
sudo mkdir -p "$ROOTFS_DIR/etc/systemd/system/multi-user.target.wants"
unit_path() {
  for base in /lib/systemd/system /usr/lib/systemd/system; do
    if [ -e "$ROOTFS_DIR$base/$1" ]; then echo "$base/$1"; return 0; fi
  done
  return 1
}
for unit in ssh.service systemd-networkd.service systemd-resolved.service; do
  sudo ln -sf "$(unit_path "$unit")" \
    "$ROOTFS_DIR/etc/systemd/system/multi-user.target.wants/${unit}"
done
sudo ln -sf "$(unit_path serial-getty@.service)" \
  "$ROOTFS_DIR/etc/systemd/system/multi-user.target.wants/serial-getty@ttyAMA0.service"
sudo rm -f "$ROOTFS_DIR/etc/resolv.conf"
sudo ln -s /run/systemd/resolve/stub-resolv.conf "$ROOTFS_DIR/etc/resolv.conf"
if [ -f "$ROOTFS_DIR/etc/securetty" ] && ! grep -qx "ttyAMA0" "$ROOTFS_DIR/etc/securetty"; then
  echo "ttyAMA0" | sudo tee -a "$ROOTFS_DIR/etc/securetty" >/dev/null
fi

# Remove official 'unminimize' helper (it lives in /usr/local/sbin outside dpkg lists and
# would apt-install ubuntu-standard/manpages if ever run). Keep the system truly minimal.
sudo rm -f "$ROOTFS_DIR/usr/local/sbin/unminimize" "$ROOTFS_DIR/etc/update-motd.d/60-unminimize"

# Clear build-time logs/apt caches
sudo rm -rf "$ROOTFS_DIR"/var/cache/apt/archives/*.deb \
            "$ROOTFS_DIR"/var/log/*.log \
            "$ROOTFS_DIR"/var/log/apt/*

echo "==> Integrating built-in factory-reset (backup partition mmcblk0p8 recovery)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REC_SRC="$SCRIPT_DIR/recovery"
[ -f "$REC_SRC/backup-part.py" ] || { echo "Missing $REC_SRC/backup-part.py" >&2; exit 1; }
[ -f "$REC_SRC/factory-reset" ] || { echo "Missing $REC_SRC/factory-reset" >&2; exit 1; }
[ -x "$ROOTFS_DIR/bin/busybox" ] || { echo "Static busybox not found at /bin/busybox" >&2; exit 1; }

sudo mkdir -p "$ROOTFS_DIR/usr/lib/recovery"
sudo cp -a "$REC_SRC/backup-part.py" "$ROOTFS_DIR/usr/lib/recovery/backup-part.py"
sudo cp -f "$ROOTFS_DIR/bin/busybox" "$ROOTFS_DIR/usr/lib/recovery/busybox"
sudo chmod 755 "$ROOTFS_DIR/usr/lib/recovery/backup-part.py" "$ROOTFS_DIR/usr/lib/recovery/busybox"
sudo cp -a "$REC_SRC/factory-reset" "$ROOTFS_DIR/usr/local/sbin/factory-reset"
sudo chmod 755 "$ROOTFS_DIR/usr/local/sbin/factory-reset"
sudo ln -sf /usr/local/sbin/factory-reset "$ROOTFS_DIR/usr/local/sbin/reset-clean"
# Shell syntax check of recovery script before packing
bash -n "$ROOTFS_DIR/usr/local/sbin/factory-reset"

# Include Chinese recovery guide inside rootfs (also packed into payload for persistence after reset)
[ -f "$REC_SRC/RECOVERY-README.txt" ] || { echo "Missing $REC_SRC/RECOVERY-README.txt" >&2; exit 1; }
sudo cp -f "$REC_SRC/RECOVERY-README.txt" "$ROOTFS_DIR/root/RECOVERY-README.txt"
sudo chmod 644 "$ROOTFS_DIR/root/RECOVERY-README.txt"

# Static SSH login banner (/etc/motd is printed by pam_motd on Ubuntu 20.04)
sudo rm -f "$ROOTFS_DIR/etc/motd"
sudo tee "$ROOTFS_DIR/etc/motd" >/dev/null <<'EOF'
========================================================================
  EC6108V9C 纯净最小系统 | 内置免 TTL 恢复出厂 (factory-reset)
========================================================================
  恢复出厂干净系统（会清空个人数据和已装软件）:
      factory-reset            # 交互确认，输入 YES 后自动还原并重启
      factory-reset -y         # 免确认，立即还原并重启

  预先把干净底包写入 backup 分区 (mmcblk0p8):
      factory-reset --seed-only

  还原后登录: root / 1234 (首登强制改密；IP 由路由器 DHCP 分配)
  完整中文说明:  cat /root/RECOVERY-README.txt
========================================================================
EOF
sudo chmod 644 "$ROOTFS_DIR/etc/motd"

# Build the pristine rootfs tarball OUTSIDE ROOTFS_DIR (avoids tar reading its own output file)
echo "==> Creating pristine recovery payload archive"
sudo rm -f "$ROOTFS_DIR/usr/lib/recovery/payload.tar.gz" "$ROOTFS_DIR/usr/lib/recovery/payload.tar.gz.tmp"
PAYLOAD_BUILD_OUT="$WORKDIR/payload-build.tar.gz"
sudo rm -f "$PAYLOAD_BUILD_OUT"
sudo tar --numeric-owner -cpf - \
  --exclude='./proc/*' \
  --exclude='./sys/*' \
  --exclude='./dev/*' \
  --exclude='./run/*' \
  --exclude='./tmp/*' \
  --exclude='./var/tmp/*' \
  --exclude='./usr/lib/recovery/payload.tar.gz' \
  --exclude='./usr/lib/recovery/payload.tar.gz.tmp' \
  -C "$ROOTFS_DIR" . | sudo gzip -6 > "$PAYLOAD_BUILD_OUT"
sudo mv "$PAYLOAD_BUILD_OUT" "$ROOTFS_DIR/usr/lib/recovery/payload.tar.gz"
sudo chmod 644 "$ROOTFS_DIR/usr/lib/recovery/payload.tar.gz"
ls -lh "$ROOTFS_DIR/usr/lib/recovery/payload.tar.gz"
# Self-check: actually test-extract payload into a temp dir outside rootfs and verify runtime paths.
# Note: Ubuntu 20.04 uses usrmerge (bin -> usr/bin, sbin -> usr/sbin, lib -> usr/lib symlinks),
# so checking raw tar entry strings like './bin/busybox' would be a false negative.
PAYLOAD_VERIFY_DIR="$WORKDIR/_payload_verify"
sudo rm -rf "$PAYLOAD_VERIFY_DIR"
sudo mkdir -p "$PAYLOAD_VERIFY_DIR"
sudo tar -xzf "$ROOTFS_DIR/usr/lib/recovery/payload.tar.gz" -C "$PAYLOAD_VERIFY_DIR"
for req in etc/shadow usr/bin/busybox bin/busybox usr/local/sbin/factory-reset usr/lib/recovery/busybox etc/systemd/network/05-dhcp-mac.network root/RECOVERY-README.txt etc/motd; do
  if [ ! -e "$PAYLOAD_VERIFY_DIR/$req" ] && [ ! -L "$PAYLOAD_VERIFY_DIR/$req" ]; then
    echo "Payload archive missing runtime path $req after test extraction" >&2
    exit 1
  fi
done
if [ ! -x "$PAYLOAD_VERIFY_DIR/usr/local/sbin/factory-reset" ] || [ ! -x "$PAYLOAD_VERIFY_DIR/usr/lib/recovery/busybox" ]; then
  echo "Executable bit missing on recovery binaries inside payload" >&2
  exit 1
fi
if [ -e "$PAYLOAD_VERIFY_DIR/usr/lib/recovery/payload.tar.gz" ]; then
  echo "Payload archive must not contain payload.tar.gz itself" >&2
  exit 1
fi
sudo rm -rf "$PAYLOAD_VERIFY_DIR"
echo "==> Recovery payload archive self-check OK (test-extracted and verified)"

echo "==> Running cleanliness gate (fails build on any residue/broken package)"
python3 "$SCRIPT_DIR/verify-clean.py" "$ROOTFS_DIR" "$WORKDIR/CLEANLINESS-REPORT.txt"

echo "==> Creating ext4 image: ${IMAGE_OUT} (${IMAGE_SIZE_MB} MiB)"
sudo rm -f "$IMAGE_OUT"
sudo mkfs.ext4 -F -L rootfs -b 4096 -O ^64bit,^metadata_csum \
  -d "$ROOTFS_DIR" "$IMAGE_OUT" "${IMAGE_SIZE_MB}M"
sudo chown "$(id -u):$(id -g)" "$IMAGE_OUT"
ls -lh "$IMAGE_OUT"
