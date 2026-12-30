#!/usr/bin/env python3
"""Generate a HiTool flash XML that points rootfs at the clean minimal image."""
import argparse
import re
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", required=True, help="Original emmc_TTL-hi3798mv100-32.xml")
    ap.add_argument("--rootfs-image", default="rootfs-clean.img")
    ap.add_argument("--output", required=True)
    ap.add_argument("--only-rootfs", action="store_true",
                    help="Uncheck all partitions except rootfs (safe incremental flash)")
    args = ap.parse_args()

    with open(args.template, "rb") as f:
        raw = f.read()
    text = raw.decode("gb2312", errors="replace")

    def patch_part(m):
        line = m.group(0)
        name = re.search(r'PartitionName="([^"]+)"', line)
        if not name:
            return line
        if name.group(1) == "rootfs":
            line = re.sub(r'SelectFile="[^"]*"', 'SelectFile="%s"' % args.rootfs_image, line)
            line = re.sub(r'Sel="\d"', 'Sel="1"', line)
        elif args.only_rootfs:
            line = re.sub(r'Sel="\d"', 'Sel="0"', line)
        return line

    out = re.sub(r"<Part\b[^>]*/>", patch_part, text)
    # Keep GB2312 declaration (content is pure ASCII) for maximum HiTool compatibility
    out = out.replace('encoding="UTF-8"', 'encoding="GB2312"')
    if 'PartitionName="rootfs"' not in out or args.rootfs_image not in out:
        sys.exit("ERROR: failed to patch rootfs entry in XML")

    with open(args.output, "wb") as f:
        f.write(out.encode("ascii", errors="strict"))
    print("Wrote", args.output)
    print(out.strip())


if __name__ == "__main__":
    main()
