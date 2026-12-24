#!/usr/bin/env bash
# NumpadControl setup: install, uninstall, or reinstall/update. Run it and pick from the menu.
#
#   curl -fsSL numpad.youssefcoder.dev/install.sh | bash
#   site/setup.sh               # from a clone
#
# Options (skip the menu):
#   --install | --uninstall | --update    do that and quit (--update = reinstall: keeps your settings)
#   --dir PATH    where to put the code (default: ~/numpad-control)
#   --no-deps     don't install system packages
#   --no-prune    keep all of Qt (by default only the parts the window uses are kept: about 90 MB, not 250 MB)
#   --yes         don't ask questions (skips the optional boot/sleep fix)
#   --dry-run     only print what would be changed
set -euo pipefail

REPO_URL="${NUMPAD_CONTROL_REPO:-https://github.com/youssefahmed2017/numpad-control.git}"
DIR="${NUMPAD_CONTROL_DIR:-$HOME/numpad-control}"
RAW_URL="https://raw.githubusercontent.com/youssefahmed2017/numpad-control/main"
ANIMATE=0 PRUNE=1 DEPS=1 ASSUME_YES=0 DRY_RUN=0 ACTION=
DEFAULT_VENDOR=c0f4 DEFAULT_PRODUCT=05f5   # the numpad this was built with

while [ $# -gt 0 ]; do
    case "$1" in
        --dir) DIR="$2"; shift ;;
        --no-deps) DEPS=0 ;;
        --no-prune) PRUNE=0 ;;
        --yes) ASSUME_YES=1 ;;
        --dry-run) DRY_RUN=1 ;;
        --install) ACTION=install ;;
        --uninstall) ACTION=uninstall ;;
        --update|--reinstall) ACTION=update ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
warn() { printf '  \033[33m! %s\033[0m\n' "$*"; }

# Every change goes through run / write so --dry-run can show it instead.
run() {
    if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] %s\n' "$*"; else "$@"; fi
}
write() {  # write DEST MODE  (content on stdin)
    if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] write %s\n' "$1"; cat > /dev/null; return; fi
    mkdir -p "$(dirname "$1")"
    # Whole file or nothing: a launcher watching the folder must never see it half-written (hyprlauncher
    # forgets the app then), and an unchanged file isn't touched at all.
    local tmp="$1.new"
    cat > "$tmp"
    chmod "$2" "$tmp"
    if cmp -s "$tmp" "$1"; then rm -f "$tmp"; else mv -f "$tmp" "$1"; fi
}
render() {  # fill a template from dist/
    sed -e "s|@DIR@|$DIR|g" -e "s|@HOME@|$HOME|g" \
        -e "s|@VENDOR@|${VENDOR:-}|g" -e "s|@PRODUCT@|${PRODUCT:-}|g" "$DIR/dist/$1"
}
ask() {  # ask "question" -> 0 for yes (reads the terminal even when piped from curl)
    [ "$ASSUME_YES" = 1 ] && return 1
    local answer=""
    printf '  %s [y/N] ' "$1"
    read -r answer < /dev/tty || true
    [[ "$answer" =~ ^[Yy] ]]
}


has_desktop() { command -v "$1" > /dev/null 2>&1; }

# ---------------------------------------------------------------- the look
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != dumb ]; then
    if [[ "${COLORTERM:-}" == *truecolor* || "${COLORTERM:-}" == *24bit* ]]; then
        TILE=$'\e[48;2;124;78;127m' KEY=$'\e[48;2;255;255;255m' INK=$'\e[38;2;236;190;255m'
        ACCENT=$'\e[1;38;2;236;190;255m'
    else
        TILE=$'\e[48;5;96m' KEY=$'\e[48;5;255m' INK=$'\e[38;5;219m' ACCENT=$'\e[1;38;5;219m'
    fi
    DIM=$'\e[2m' RST=$'\e[0m' COLOR=1
    [ -z "${NUMPAD_NO_ANIM:-}" ] && ANIMATE=1
else
    TILE="" KEY="" INK="" ACCENT="" DIM="" RST="" COLOR=0
fi

# Draws the banner once from the ART rows (letters from assets/banner.txt). POS is where the light sweep
# is (a far-off number = no sweep), FRAME makes the sparkles twinkle.
draw_art() {
    local pos=$1 frame=$2 r c ch d out="" line fg bg glyph
    local glyphs=(" " " " "·" "+" "✦" "+" "·" " ")
    for ((r = 0; r < ${#ART[@]}; r++)); do
        line="  "
        for ((c = 0; c < ART_WIDTH; c++)); do
            ch="${ART[r]:c:1}"
            d=$((c + 2 * r - pos)); d=${d#-}   # distance from the sweep
            case "$ch" in
                p) bg="124;78;127"; [ "$d" -le 4 ] && bg="170;120;175"; line+=$'\e[48;2;'"${bg}m "$'\e[0m' ;;
                w) line+=$'\e[48;2;255;255;255m '$'\e[0m' ;;
                l) fg="236;190;255"; [ "$d" -le 6 ] && fg="248;225;255"; [ "$d" -le 2 ] && fg="255;255;255"
                   line+=$'\e[38;2;'"${fg}m█"$'\e[0m' ;;
                *) if [ -n "${SPARKLE[$r,$c]:-}" ] && [ "$pos" -gt -900 ]; then
                       glyph=${glyphs[(frame + SPARKLE[$r,$c]) % 8]}
                       line+=$'\e[38;2;255;240;190m'"${glyph}"$'\e[0m'
                   else line+=" "; fi ;;
            esac
        done
        out+="$line"$'\n'
    done
    printf '%s' "$out"
}

banner() {
    # The picture is assets/banner.txt (plain letters, see its header). From a clone we read that file;
    # run through "curl | bash" there is none, so fetch it, or skip the picture.
    local art="" r c pos frame
    if [ -f "${here:-.}/assets/banner.txt" ]; then
        art=$(cat "${here:-.}/assets/banner.txt")
    else
        art=$(curl -fsSL "$RAW_URL/assets/banner.txt" 2> /dev/null || true)
    fi
    mapfile -t ART < <(printf '%s\n' "$art" | grep -v '^//' || true)
    echo
    if [ "$COLOR" != 1 ]; then
        # no colour: the purple tile becomes light blocks, the keys and letters solid ones
        printf '%s\n' "${ART[@]}" | sed 's/p/░/g; s/w/█/g; s/l/█/g; s/^/  /'
    else
        ART_WIDTH=0   # the widest row, plus room for sparkles past the end of the letters
        for r in "${!ART[@]}"; do [ "${#ART[r]}" -gt "$ART_WIDTH" ] && ART_WIDTH=${#ART[r]}; done
        ART_WIDTH=$((ART_WIDTH + 6))
        declare -gA SPARKLE=()
        for _ in 1 2 3 4 5 6 7 8 9; do   # nine sparkles on empty cells right of the logo
            r=$((RANDOM % ${#ART[@]})); c=$((28 + RANDOM % (ART_WIDTH - 28)))
            [ "${ART[r]:c:1}" = "l" ] || SPARKLE[$r,$c]=$((RANDOM % 8))
        done
        if [ "$ANIMATE" = 1 ]; then
            printf '\e[?25l'   # hide the cursor while the light sweeps across, then draw the final picture over it
            for ((frame = 0, pos = -8; pos < ART_WIDTH + 2 * ${#ART[@]} + 8; frame++, pos += 4)); do
                draw_art "$pos" "$frame"
                printf '\e[%dA' "${#ART[@]}"
                sleep 0.02
            done
            printf '\e[?25h'
        fi
        draw_art -999 0
    fi
    echo
    echo "  ${ACCENT}NumpadControl${RST}${DIM}  your \$10 numpad, now a control deck${RST}"
    echo
}

menu() {
    # Sets ACTION from the menu (or to "install" when there is no terminal to ask on).
    if [ ! -r /dev/tty ]; then ACTION=install; return; fi
    local choice
    while :; do
        printf '  %sOptions:%s\n' "$ACCENT" "$RST"
        printf '    %s[1]%s Install\n    %s[2]%s Uninstall\n    %s[3]%s Reinstall / Update\n    %s[0]%s Quit\n\n' \
            "$ACCENT" "$RST" "$ACCENT" "$RST" "$ACCENT" "$RST" "$ACCENT" "$RST"
        printf '  Choose %s[0-3]%s: ' "$ACCENT" "$RST"
        read -r choice < /dev/tty || choice=0
        case "$choice" in
            1) ACTION=install; return ;;
            2) ACTION=uninstall; return ;;
            3) ACTION=update; return ;;
            0|q|Q) ACTION=quit; return ;;
            *) printf '\n  %sPlease type 1, 2, 3 or 0.%s\n\n' "$DIM" "$RST" ;;
        esac
    done
}

# ---------------------------------------------------------------- uninstall
do_uninstall() {  # do_uninstall [keep]: "keep" never asks about deleting your settings
    bold "Removing NumpadControl"
    run systemctl --user disable --now numpad-control 2> /dev/null || true
    run rm -f "$HOME/.config/systemd/user/numpad-control.service"
    if [ "${1:-}" != keep ]; then  # an update rewrites these in place: deleting them makes launchers forget the app
        run rm -f "$HOME/.local/bin/numpad-control" "$HOME/.local/share/applications/numpad-control.desktop" \
            "$HOME/.config/autostart/numpad-control.desktop" "$HOME"/.local/share/icons/hicolor/*/apps/numpad-control.png
    fi
    run systemctl --user daemon-reload
    if [ "${1:-}" != keep ] && [ -e /etc/udev/rules.d/70-numpad-control.rules ]; then  # an update keeps the system parts, so it needs no sudo
        note "removing the numpad permission rule (needs sudo)"
        run sudo rm -f /etc/udev/rules.d/70-numpad-control.rules
        run sudo udevadm control --reload
    fi
    if [ "${1:-}" != keep ] && [ -e /etc/systemd/system/numpad-control-usb.service ]; then
        note "removing the automatic re-detect fix (needs sudo)"
        run sudo systemctl disable --now numpad-control-usb.service || true
        run sudo rm -f /etc/systemd/system/numpad-control-usb.service /usr/local/bin/numpad-control-usb-kick \
            /usr/lib/systemd/system-sleep/numpad-control
        run sudo rm -rf /etc/numpad-control
        run sudo systemctl daemon-reload
    fi
    if [ "${1:-}" != keep ]; then
        if ask "Also delete your settings (~/.config/numpad-control) and the program folder ($DIR)?"; then
            run rm -rf "$HOME/.config/numpad-control" "$DIR"
        else
            note "Your settings stay in ~/.config/numpad-control, the program in $DIR."
        fi
    fi
    bold "Done"
}

# ---------------------------------------------------------------- install
do_install() {

# ---------------------------------------------------------------- 1. packages

if [ "$DEPS" = 1 ]; then
    bold "1/7  System packages"
    if command -v pacman > /dev/null; then
        packages=(git python python-gobject libnotify xdg-utils wl-clipboard
                  ydotool playerctl wireplumber libpulse)
        has_desktop Hyprland && packages+=(swayosd grim slurp dunst hyprlock)
        has_desktop plasmashell && packages+=(spectacle)
        run sudo pacman -S --needed --noconfirm "${packages[@]}"
        if has_desktop plasmashell && ! command -v kdotool > /dev/null; then
            helper=$(command -v yay || command -v paru || true)
            if [ -n "$helper" ]; then
                run "$helper" -S --needed --noconfirm kdotool
            else
                warn "KDE window actions need kdotool from the AUR (no yay/paru found): https://aur.archlinux.org/packages/kdotool"
            fi
        fi
    elif command -v apt-get > /dev/null; then
        # python3-evdev: pip would have to compile evdev (no wheel), which needs a compiler and Python headers.
        # The xcb libraries are what Qt's X11 backend loads: the key map overlay and every X11 desktop need them,
        # and a stock Ubuntu image doesn't have them all (tested on 24.04).
        # libglib2.0-bin: the "gio" command that "Launch an app" runs; a minimal Debian (Hyprland, no GNOME) doesn't have it.
        run sudo apt-get install -y git python3 python3-venv python3-gi python3-evdev libglib2.0-bin \
            libnotify-bin xdg-utils wl-clipboard ydotool playerctl wireplumber pulseaudio-utils \
            libegl1 libgl1 libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-image0 \
            libxcb-keysyms1 libxcb-render-util0 libxcb-xkb1 || {
            warn "apt couldn't install everything above (see its message)."
            # Debian 13 only has Hyprland in trixie-backports. That pulls newer libraries (pipewire, libxkbcommon) from
            # backports, and then these stable packages no longer fit them.
            policy=$(apt-cache policy 2> /dev/null || true)   # (not piped into grep -q: with pipefail that can fail on SIGPIPE)
            case "$policy" in *backports*)
                warn "If you installed Hyprland (or anything else) from backports, take the rest from there too, then run this again:"
                warn "  sudo apt install -t $(. /etc/os-release && echo "${VERSION_CODENAME:-trixie}")-backports wireplumber pipewire pulseaudio-utils" ;;
            esac
            exit 1
        }
        warn "Install your desktop's extras yourself if needed (Hyprland: swayosd grim slurp dunst; KDE: kde-spectacle, kdotool is not packaged: see https://github.com/jinliu/kdotool)."
        warn "Ubuntu's ydotool is the old 0.1.8: the Type text and Press keys actions may need a newer ydotool (1.0+) and access to /dev/uinput."
    elif command -v dnf > /dev/null; then
        # python3-evdev: a brand-new Python (Fedora 45 has 3.15) has no evdev wheel on PyPI yet, and pip would have to
        # compile it, which needs a compiler and Python headers that a stock Fedora doesn't have.
        run sudo dnf install -y git python3 python3-gobject python3-evdev libnotify xdg-utils \
            wl-clipboard ydotool playerctl wireplumber pulseaudio-utils
        warn "Install your desktop's extras yourself if needed (KDE: spectacle and kdotool; Hyprland is not in Fedora's own repos, it needs a COPR)."
    else
        warn "Unknown package manager: install git, Python 3 and python-gobject yourself."
    fi
else
    bold "1/7  System packages (skipped)"
fi

# ---------------------------------------------------------------- 2. code
bold "2/7  Code"
# A fresh install or an update goes to the newest *signed* release, never to unfinished work on main (the same
# promise the in-app updater makes). Nothing is trusted until the author's signature on it checks out: anyone who
# gets control of the GitHub account can push a tag, but only the offline release key can sign one.
# This is the same key and statement as numpadctl/release_key.py and updater.py (a test keeps the two equal).
RELEASE_KEY="${NUMPAD_CONTROL_RELEASE_KEY:-YM2e0vgEBBJ7IBL7YBERWofJAwPBXEQnudhcUuqB060=}"
RELEASES_URL="${NUMPAD_CONTROL_RELEASES:-https://github.com/youssefahmed2017/numpad-control/releases/download}"
UNVERIFIED="${NUMPAD_CONTROL_UNVERIFIED:-0}"   # 1: skip the check (a fork with its own releases); never the default

verify_release() {  # verify_release TAG: 0 only if release.sig for TAG is signed by RELEASE_KEY for this very commit
    local tag="$1" commit tmp
    command -v openssl > /dev/null || { warn "openssl isn't installed, so the signature of $tag can't be checked (install it and run this again)"; return 1; }
    commit=$(git -C "$DIR" rev-parse --verify --quiet "refs/tags/$tag^{commit}") || return 1
    tmp=$(mktemp -d) || return 1
    if curl -fsSL -o "$tmp/release.sig" "$RELEASES_URL/$tag/release.sig" 2> /dev/null &&
       python3 - "$tmp" "$tag" "$commit" "$RELEASE_KEY" << 'PY'
import base64, json, re, subprocess, sys
tmp, tag, commit, key = sys.argv[1:5]
try:
    document = json.loads(open(f"{tmp}/release.sig", "rb").read(8192))
    statement = document["statement"]
    signature = base64.b64decode(document["signature"], validate=True)
    raw = base64.b64decode(key, validate=True)
    if len(raw) != 32 or len(signature) != 64:
        raise ValueError
    open(f"{tmp}/key.der", "wb").write(bytes.fromhex("302a300506032b6570032100") + raw)   # Ed25519 public key, DER
    open(f"{tmp}/statement", "wb").write(statement.encode())
    open(f"{tmp}/signature", "wb").write(signature)
    checked = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", f"{tmp}/key.der",
                              "-rawin", "-in", f"{tmp}/statement", "-sigfile", f"{tmp}/signature"],
                             capture_output=True, timeout=30)
    signed = json.loads(statement)
    ok = (checked.returncode == 0 and signed.get("app") in ("numpad-pilot", "numpad-control")
          and signed.get("tag") == tag and signed.get("commit") == commit
          and re.fullmatch(r"[0-9a-f]{40}", commit))
except Exception:
    ok = False
sys.exit(0 if ok else 1)
PY
    then rm -rf "$tmp"; return 0; fi
    rm -rf "$tmp"; return 1
}

use_latest_release() {
    if [ "$DRY_RUN" = 1 ]; then note "[dry-run] would move $DIR to the newest signed release"; return; fi
    git -C "$DIR" fetch --quiet --tags origin || { warn "couldn't reach GitHub for the newest release"; return; }
    local tag="" candidate tried=0
    for candidate in $(git -C "$DIR" tag --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -10); do
        tried=$((tried + 1))
        if [ "$UNVERIFIED" = 1 ] || verify_release "$candidate"; then tag="$candidate"; break; fi
        warn "$candidate is not signed with the NumpadControl release key: skipping it"
    done
    if [ -z "$tag" ]; then
        if [ "$UNVERIFIED" = 1 ] && [ "$tried" = 0 ]; then warn "no release published yet; staying on the latest work"; return; fi
        echo "No release of NumpadControl with a valid signature was found, so nothing was installed." >&2
        echo "  (If this is a surprise, the GitHub account may have been tampered with: see numpad.youssefcoder.dev/code-signing.html)" >&2
        exit 1
    fi
    [ "$UNVERIFIED" = 1 ] && warn "NUMPAD_CONTROL_UNVERIFIED=1: the signature of $tag was NOT checked"
    if git -C "$DIR" merge-base --is-ancestor HEAD origin/main; then
        git -C "$DIR" checkout -q -B main "$tag" && note "using release $tag (signature checked)"
    else
        warn "$DIR has commits of its own; not moving it to $tag"
    fi
}

here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
[ -d "$here/../numpadctl" ] && here="$(cd "$here/.." && pwd)"   # this script lives in site/
if [ -n "$here" ] && [ -d "$here/numpadctl" ] && [ -f "$here/dist/numpad-control.service" ]; then
    DIR="$here"   # running from a clone: install that one
    note "using $DIR"
elif [ -d "$DIR/.git" ]; then
    if [ -n "$(git -C "$DIR" status --porcelain)" ]; then
        warn "$DIR has local changes; not updating it"
    else
        use_latest_release
    fi
else
    run git clone "$REPO_URL" "$DIR"
    use_latest_release
fi

# ---------------------------------------------------------------- 3. python
bold "3/7  Python environment"
# --system-site-packages: GTK's Python bindings come from the system packages.
[ -x "$DIR/.venv/bin/python" ] || run python3 -m venv --system-site-packages "$DIR/.venv"
# pip would replace a system python-evdev with the newest PyPI release, and compile it when there is no wheel for this
# Python (it fails on a fresh Fedora). When the system copy is new enough (requirements.txt asks for >= 1.7), keep it.
req="$DIR/requirements.txt"
if [ "$DRY_RUN" = 0 ] && "$DIR/.venv/bin/python" -c 'import sys; from importlib.metadata import version; sys.exit(tuple(int(x) for x in version("evdev").split(".")[:2]) < (1, 7))' 2> /dev/null; then
    req=$(mktemp)
    grep -v '^evdev' "$DIR/requirements.txt" > "$req"
    note "using the system's python-evdev"
fi
run "$DIR/.venv/bin/pip" install --quiet --upgrade -r "$req"
[ "$req" = "$DIR/requirements.txt" ] || rm -f "$req"
if [ "$DRY_RUN" = 0 ]; then
    "$DIR/.venv/bin/python" -c 'import PySide6.QtWidgets' \
        || { echo "Qt for Python (PySide6) didn't install - see the messages above." >&2; exit 1; }
fi

# pip brings all of Qt (QML, translations, developer tools, ...); the window uses four modules. Keep only those,
# prove the window still opens, and put the full Qt back if it doesn't. (A release from before tools/prune-qt.py
# existed, a Qt from the system packages, and --no-prune are left alone.)
prune_qt() {
    local site
    [ "$PRUNE" = 1 ] && [ -f "$DIR/tools/prune-qt.py" ] || return 0
    if [ "$DRY_RUN" = 1 ]; then note "[dry-run] would keep only the parts of Qt the window uses"; return 0; fi
    site=$("$DIR/.venv/bin/python" -c 'import os, PySide6; print(os.path.dirname(os.path.dirname(PySide6.__file__)))')
    case "$site" in "$DIR/.venv/"*) ;; *) note "Qt comes from the system packages; leaving it as it is"; return 0 ;; esac
    local report
    report=$("$DIR/.venv/bin/python" "$DIR/tools/prune-qt.py" "$site") || { warn "couldn't slim down Qt; keeping all of it"; return 0; }
    note "$(printf '%s\n' "$report" | head -1)"
    if ! QT_QPA_PLATFORM=offscreen PYTHONPATH="$DIR" "$DIR/.venv/bin/python" "$DIR/tools/qt_check.py" offscreen > /dev/null 2>&1; then
        warn "the slimmed-down Qt failed its check; putting the full Qt back"
        "$DIR/.venv/bin/pip" install --quiet --force-reinstall --no-deps PySide6-Essentials
    fi
}
prune_qt

# ---------------------------------------------------------------- 4. numpad
bold "4/7  Your numpad"
VENDOR="" PRODUCT=""
config="${XDG_CONFIG_HOME:-$HOME/.config}/numpad-control/config.json"
if [ -f "$config" ]; then
    read -r VENDOR PRODUCT < <("$DIR/.venv/bin/python" -c 'import sys; sys.path.insert(0, sys.argv[1])
from numpadctl import config
d = config.load()["device"]; print(d["vendor"], d["product"])' "$DIR")
    note "using the numpad from your settings ($VENDOR:$PRODUCT)"
elif [ "$DRY_RUN" = 0 ]; then
    note "Press any key on the numpad you want to use (15 seconds)…"
    # Reading keyboards needs more than a user has until the permission rule below exists. Root must not run
    # code from this folder for that (whatever can write here would then become root), so for these few
    # seconds the keyboards are opened up to you alone, and closed again afterwards (also on Ctrl+C).
    me=$(id -un)
    revoke_input() { sudo setfacl -x "u:$me" /dev/input/event* 2> /dev/null || true; }
    if command -v setfacl > /dev/null && sudo setfacl -m "u:$me:rw" /dev/input/event*; then
        trap revoke_input EXIT INT TERM
        spec=$("$DIR/.venv/bin/python" -c 'import sys; sys.path.insert(0, sys.argv[1])
from numpadctl import daemon
import json; print(json.dumps(daemon.detect_device()))' "$DIR" || echo null)
        revoke_input
        trap - EXIT INT TERM
    else
        spec=null
        warn "can't look for the numpad without the setfacl tool (the acl package)."
    fi
    if [ "$spec" != "null" ]; then
        read -r VENDOR PRODUCT < <(python3 -c 'import json, sys; d = json.loads(sys.argv[1]); print(d["vendor"], d["product"])' "$spec")
        note "found $VENDOR:$PRODUCT"
        "$DIR/.venv/bin/python" -c 'import json, sys; sys.path.insert(0, sys.argv[1])
from numpadctl import config
c = config.load(); c["device"] = json.loads(sys.argv[2]); config.save(c)' "$DIR" "$spec"
    else
        VENDOR=$DEFAULT_VENDOR PRODUCT=$DEFAULT_PRODUCT
        warn "no key press seen; using $VENDOR:$PRODUCT. Use Settings → Detect later, then run this again."
    fi
else
    VENDOR=$DEFAULT_VENDOR PRODUCT=$DEFAULT_PRODUCT
    note "[dry-run] would ask you to press a key on the numpad"
fi

# ---------------------------------------------------------------- 5. permission
bold "5/7  Permission to read the numpad"
if [ "$DRY_RUN" != 1 ] && [ "$(render 70-numpad-control.rules)" = "$(cat /etc/udev/rules.d/70-numpad-control.rules 2> /dev/null)" ]; then
    note "already in place"  # no sudo needed
else
    render 70-numpad-control.rules | if [ "$DRY_RUN" = 1 ]; then
        printf '  [dry-run] write /etc/udev/rules.d/70-numpad-control.rules:\n'; sed 's/^/    /'
    else
        sudo tee /etc/udev/rules.d/70-numpad-control.rules > /dev/null
    fi
    run sudo udevadm control --reload
    run sudo udevadm trigger --subsystem-match=input
fi

# ---------------------------------------------------------------- 6. service
bold "6/7  Background service"
render numpad-control.service | write "$HOME/.config/systemd/user/numpad-control.service" 644
run systemctl --user daemon-reload
run systemctl --user enable numpad-control
run systemctl --user restart numpad-control
# The settings app lives in the tray with the old code; restart it too (only if it was running).
if pgrep -f '^[^ ]*python -m numpadctl gui' > /dev/null && [ "$DRY_RUN" != 1 ]; then
    pkill -f '^[^ ]*python -m numpadctl gui'
    sleep 1
    setsid "$HOME/.local/bin/numpad-control" --hidden > /dev/null 2>&1 < /dev/null &
    note "restarted the settings app (hidden in the tray)"
fi
if systemctl --user cat ydotool.service > /dev/null 2>&1; then
    run systemctl --user enable --now ydotool   # for the Type text / Press keys actions
fi

# ---------------------------------------------------------------- 7. launcher
bold "7/7  Launcher and login"
render numpad-control | write "$HOME/.local/bin/numpad-control" 755
render numpad-control.desktop | write "$HOME/.local/share/applications/numpad-control.desktop" 644
# The icon by name, from the icon theme: launchers (hyprlauncher, rofi, ...) often ignore a file path.
for size in 16 24 32 48 64 128 256 512; do
    run install -Dm644 "$DIR/assets/icon-$size.png" "$HOME/.local/share/icons/hicolor/${size}x${size}/apps/numpad-control.png"
done
# Without an index.theme launchers skip the whole folder (hyprlauncher does), and so every icon in it.
[ -e "$HOME/.local/share/icons/hicolor/index.theme" ] || run cp /usr/share/icons/hicolor/index.theme "$HOME/.local/share/icons/hicolor/index.theme" 2> /dev/null || true
run gtk-update-icon-cache -q -t "$HOME/.local/share/icons/hicolor" 2> /dev/null || true
# KDE starts it hidden at login (with a tray icon); the entry is ignored elsewhere.
render numpad-control-autostart.desktop | write "$HOME/.config/autostart/numpad-control.desktop" 644
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) warn "add ~/.local/bin to your PATH to run 'numpad-control' from a terminal" ;; esac

bold "Optional: numpads that need replugging after boot or sleep"
note "Some cheap numpads aren't detected at boot, or go silent after sleep, until replugged."
if ask "Install the automatic re-detect fix (needs sudo)?"; then
    run "$DIR/site/install-usb-fix.sh"
fi

bold "Done"
note "Open \"NumpadControl\" from your app menu to choose what each key does."
has_desktop Hyprland && note "Hyprland: to start it hidden at login, add to your Hyprland autostart:  $HOME/.local/bin/numpad-control --hidden"
note "Service log: journalctl --user -u numpad-control -f"
}

# ---------------------------------------------------------------- go
[ "$(id -u)" = 0 ] && { echo "Run this as your normal user (it uses sudo when needed)." >&2; exit 1; }
if [ -z "$ACTION" ]; then
    banner
    menu
fi
case "$ACTION" in
    install) do_install ;;
    uninstall) do_uninstall ;;
    update) do_uninstall keep; do_install ;;
    quit) echo "  Nothing changed." ;;
esac
