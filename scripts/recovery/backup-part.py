#!/usr/bin/env python3
"""Manage the clean recovery payload stored in the eMMC backup partition (mmcblk0p8).

Layout on the partition:
  [0 .. 1MiB)                 Header block (zero padded)
    magic (offset 0)          b"HI3798-CLEAN-RECOVERY-V1\n"
    payload_size (offset 32)  16 ASCII decimal digits (right padded with spaces)
    payload_sha256 (offset 48) 64 lowercase hex chars
  [1MiB .. 1MiB+size)         gzip-compressed tar archive of clean rootfs

Commands:
  status   DEV [PAYLOAD]       -> exit 0 if DEV holds a valid payload (matching PAYLOAD sha256 if given)
  verify   DEV                 -> exit 0 if DEV holds an intact payload (header + sha256 check)
  seed     DEV PAYLOAD         -> write PAYLOAD into DEV and verify by full read-back
  extract  DEV OUT             -> verify and extract payload from DEV to OUT
"""
import hashlib
import os
import sys

MAGIC = b"HI3798-CLEAN-RECOVERY-V1\n"
HDR_SIZE = 1024 * 1024
CHUNK = 4 * 1024 * 1024


def parse_header(buf):
    if len(buf) < 64 or not buf.startswith(MAGIC):
        return None
    try:
        size = int(buf[32:48].decode("ascii").strip())
        sha = buf[48:112].decode("ascii").strip()
    except Exception:
        return None
    if size <= 0 or len(sha) != 64:
        return None
    return size, sha


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def dev_size(dev):
    return os.lseek(os.open(dev, os.O_RDONLY), 0, os.SEEK_END)


def read_partition_payload(dev, out_path=None):
    with open(dev, "rb", buffering=0) as f:
        f.seek(0)
        hdr = f.read(HDR_SIZE)
        meta = parse_header(hdr)
        if not meta:
            raise RuntimeError("backup partition does not contain a valid recovery header")
        size, expected_sha = meta
        h = hashlib.sha256()
        pos = 0
        out = open(out_path, "wb") if out_path else None
        try:
            f.seek(HDR_SIZE)
            while pos < size:
                n = min(CHUNK, size - pos)
                buf = f.read(n)
                if len(buf) != n:
                    raise RuntimeError("short read from backup partition")
                h.update(buf)
                if out:
                    out.write(buf)
                pos += n
        finally:
            if out:
                out.close()
        got = h.hexdigest()
        if got != expected_sha:
            raise RuntimeError("sha256 mismatch on backup partition: %s != %s" % (got, expected_sha))
        return size, got


def main():
    cmd = sys.argv[1]
    dev = sys.argv[2]
    path = sys.argv[3] if len(sys.argv) > 3 else None
    expected_dev_size = 512 * 1024 * 1024
    ds = dev_size(dev)
    if not (500 * 1024 * 1024 <= ds <= 540 * 1024 * 1024):
        raise SystemExit("Refusing to touch %s: size %d is not the 512MiB backup partition" % (dev, ds))

    if cmd == "verify" or (cmd == "status" and not path):
        try:
            size, sha = read_partition_payload(dev)
        except Exception as e:
            print("BACKUP_NOT_READY: %s" % e)
            sys.exit(1)
        print("BACKUP_OK: partition payload %d bytes sha256 %s" % (size, sha))
        return

    if not path:
        raise SystemExit("Usage: %s %s DEV PAYLOAD" % (os.path.basename(__file__), cmd))
    if cmd == "status":
        try:
            size, sha = read_partition_payload(dev)
        except Exception as e:
            print("BACKUP_NOT_READY: %s" % e)
            sys.exit(1)
        want = sha256_file(path)
        if sha != want:
            print("BACKUP_DIFFERS: partition=%s current=%s" % (sha[:16], want[:16]))
            sys.exit(1)
        print("BACKUP_OK: payload %d bytes sha256 %s" % (size, sha))
        return

    if cmd == "seed":
        size = os.path.getsize(path)
        if size + HDR_SIZE > ds:
            raise SystemExit("Payload too large for backup partition")
        sha = sha256_file(path)
        hdr = bytearray(HDR_SIZE)
        hdr[0:len(MAGIC)] = MAGIC
        sb = ("%d" % size).encode("ascii").ljust(16, b" ")
        hdr[32:48] = sb
        hdr[48:112] = sha.encode("ascii")
        print("Seeding %d-byte payload into %s ..." % (size, dev), flush=True)
        with open(dev, "r+b", buffering=0) as fd:
            # Write data first, header magic last so partial writes never look valid
            pos = 0
            fd.seek(HDR_SIZE)
            with open(path, "rb") as f:
                while True:
                    buf = f.read(CHUNK)
                    if not buf:
                        break
                    fd.write(buf)
                    pos += len(buf)
            fd.seek(0)
            fd.write(b"\0" * 64)
            fd.seek(0)
            fd.write(bytes(hdr))
            os.fsync(fd.fileno())
        print("Verifying read-back from backup partition ...", flush=True)
        rsize, rsha = read_partition_payload(dev)
        if rsha != sha:
            raise SystemExit("Read-back verification failed")
        print("BACKUP_SEEDED_OK: %d bytes sha256 %s" % (rsize, rsha))
        return

    if cmd == "extract":
        tmp_out = path + ".partial"
        try:
            size, sha = read_partition_payload(dev, tmp_out)
            os.replace(tmp_out, path)
        except Exception as e:
            if os.path.exists(tmp_out):
                try:
                    os.remove(tmp_out)
                except OSError:
                    pass
            raise SystemExit("extract failed: %s" % e)
        print("Extracted from backup partition: %d bytes sha256 %s" % (size, sha))
        return

    raise SystemExit("Unknown command: %s" % cmd)


if __name__ == "__main__":
    main()
