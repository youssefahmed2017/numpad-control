"""Check a folder of pictures and zip it into a NumpadControl sticker pack.

    python tools/make-sticker-pack.py my-pictures --name "Pastel" --author "Your name" --license "Personal use only"

The folder holds one picture per key, named after it: 0.png ... 9.png, 000.png, dot.png, plus.png, minus.png, star.png,
slash.png, enter.png, numlock.png, backspace.png (png, jpg, gif, webp, bmp or svg). The pack is checked with the same code
the settings window uses to read it (numpadctl/sticker_packs.py), then written as NumpadControl-stickers-<name>.zip next
to the folder (or where -o says) with a pack.json that shows the name, author and license when someone applies it:
Tools ▾ → Apply sticker pack…

PNGs under 128 pixels are flagged: stickers are kept at up to 128 px, so a smaller picture is blurry. Draw them at 256 px
or more, square, with a transparent background.
"""

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path[:0] = [str(TOOLS.parent), str(TOOLS)]
import pack_tool  # noqa: E402
from numpadctl import sticker_packs  # noqa: E402


def main(argv=None):
    args = pack_tool.arguments(argv, "sticker pack", "the folder with one picture per key",
                               "the pack's name, shown when it is applied")
    try:
        pack = sticker_packs.read_pack(Path(args.folder))
    except sticker_packs.PackError as e:
        print(f"error: {e}")
        return 1
    problems = pack_tool.check_pictures(pack, "key ")
    missing = [k for k in sticker_packs.ALL_KEYS if k not in pack.files]
    print(f"{len(pack.files)} of {len(sticker_packs.ALL_KEYS)} keys have a picture" + (f"; missing: {' '.join(missing)}" if missing else ""))
    file_names = {key: name for name, key in reversed(sticker_packs.KEY_FILE_NAMES.items()) if name != "period"}
    out = pack_tool.write_zip(args, "stickers", {file_names[key] + extension: data
                                                 for key, (extension, data) in sorted(pack.files.items())})
    check = sticker_packs.read_pack(out)          # read it back the way the settings window will
    assert set(check.files) == set(pack.files) and check.name == args.name[:sticker_packs.MAX_TEXT]
    pack_tool.done(out, problems)
    return 0


if __name__ == "__main__":
    sys.exit(main())
