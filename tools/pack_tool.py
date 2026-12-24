"""What make-icon-pack.py and make-sticker-pack.py share: the options, the picture checks and writing the zip."""

import argparse
import json
import re
import struct
import zipfile
from pathlib import Path

MIN_SIDE = 128   # pictures are kept at up to 128 px


def arguments(argv, what, folder, name):
    ap = argparse.ArgumentParser(description=f"Check a folder of pictures and zip it into a NumpadControl {what}.")
    ap.add_argument("folder", help=folder)
    ap.add_argument("--name", required=True, help=name)
    ap.add_argument("--author", default="", help="who made it")
    ap.add_argument("--license", default="", help='how it may be used, e.g. "Personal use only, no resale"')
    ap.add_argument("--license-file", help="a text file to include as LICENSE.txt")
    ap.add_argument("-o", "--output", help="where to write the zip (default: next to the folder)")
    return ap.parse_args(argv)


def png_size(data):
    """(width, height) of a PNG, or None for anything else."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    return None


def check_pictures(pack, prefix=""):
    """Print what is wrong with the pack's pictures, and what was ignored; returns how many warnings."""
    problems = 0
    for name, (extension, data) in sorted(pack.files.items()):
        size = png_size(data) if extension == ".png" else None
        if size and min(size) < MIN_SIDE:
            print(f"warning: {prefix}{name}: {size[0]}x{size[1]} is smaller than {MIN_SIDE} px, so it will look blurry")
            problems += 1
        if size and abs(size[0] - size[1]) > 0.1 * max(size):
            print(f"warning: {prefix}{name}: {size[0]}x{size[1]} isn't square")
            problems += 1
    for note in pack.ignored:
        print(f"note: {note}")
    return problems


def write_zip(args, kind, files):
    """Write NumpadControl-<kind>-<name>.zip with `files` ({name in the zip: data}, in that order); returns its path."""
    slug = re.sub(r"[^a-z0-9]+", "-", args.name.lower()).strip("-") or "pack"
    out = Path(args.output) if args.output else Path(args.folder).resolve().parent / f"NumpadControl-{kind}-{slug}.zip"
    info = {"name": args.name, "author": args.author, "license": args.license}
    first = {"pack.json": json.dumps(info, indent=2, ensure_ascii=False) + "\n"}
    if args.license_file:
        first["LICENSE.txt"] = Path(args.license_file).read_bytes()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in [*first.items(), *files.items()]:
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))    # a fixed time: the same pack gives the same zip
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)
    return out


def done(out, problems):
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)" + (f"; {problems} warning(s) above" if problems else ""))
