# Security

## Reporting a problem

Please report a vulnerability privately, through GitHub: this repository's **Security** tab →
**Report a vulnerability**. Don't open a public issue for it. A fix and a new release come first,
and the details are public afterwards.

## What is protected, and how

- **Updates.** Releases are signed offline with an Ed25519 key (`numpadctl/release_key.py` has the
  public half; `tools/sign-release` signs). The updater checks the signature, then that the commit
  (git copies), the `source.zip` hash (zip copies) or the Windows installer's hash (installer copies,
  which update by running the new Setup silently) is exactly what was signed, before it changes or runs
  anything. The installer is built by CI and signed after you have looked at the run. A stolen GitHub account, a moved tag or a swapped download is therefore refused. It does
  **not** protect against a stolen *signing key* (keep it offline, with a second copy) or against
  code you sign by mistake. The first signed release is the one that starts this: earlier copies trusted
  GitHub alone.
- **A new install on Linux** (`install.sh` / `setup.sh`). It goes to the newest release whose `release.sig` is signed
  by the release key for that exact commit, and installs nothing at all if no release verifies (a tag someone else
  pushed, a moved tag, another key, a copied signature are all skipped or refused: `tests/test_setup_release.py`). The
  key the script trusts is written in the script, not read from the code it is checking. A first install still
  trusts the script you were given, because it can't check itself: if the GitHub account were stolen, that script
  could be changed too. So the key's fingerprint is published here and should be compared from another place
  (another site, a post from another account) before a first install you care about:
  `sha256 of the 32 raw public-key bytes = 2d0318829e0b5d00a1c909c3edbf41611b26354053a8891d7eb873024e461b40`
  (print it with `python3 -c "import base64,hashlib;print(hashlib.sha256(base64.b64decode('YM2e0vgEBBJ7IBL7YBERWofJAwPBXEQnudhcUuqB060=')).hexdigest())"`).
  The Windows `setup.ps1` does not check signatures yet; the Windows installer and winget are the safer ways in.
- **Run Python.** Snippets are checked before saving and before running, run in a separate process with
  CPU, memory, file and process limits, and can only *ask* the app to open a web page or show a
  notification (a few times, with short text). It is a guardrail, not a perfect jail: don't run
  snippets from people you don't trust. The restrictions are tested with real escape attempts
  (`tests/test_sandbox.py`).
- **The service's connection.** Linux: a socket only your user can open. Windows: a localhost port
  that needs a random key kept in a file only your user can read. It accepts at most 16 clients
  and ignores or drops anything malformed. It can't run actions or change settings; only report keys.
- **Pictures on the Issues page.** Up to 3 per report, PNG/JPG/GIF/WEBP only (checked by their first bytes; SVG and video are refused), 4 MB each, random names, served with `nosniff` and a sandboxing CSP, and hidden until the maintainer approves them. See `api/attachment.js`.
- **Maintainer token in the browser.** Maintainer mode keeps the token in that browser's local storage for 30 days; use "Leave maintainer mode" on a shared computer. The page only ever writes server text into the page as plain text, so a report can't run script there.
- **Crash reports.** Nothing is sent by itself. The crash dialog shows what would be sent and only Yes sends it, to `numpad.youssefcoder.dev/api/crash` (no account, no IP stored, listed on the Issues page). The endpoint is in `api/`: it checks size and shape, rate-limits, and keeps notes and system details private.
- **Commands.** Every program NumpadControl starts gets its arguments as a list (never through a shell),
  with text kept apart from options.

## Limits you should know about

- **Anything running as you can do what you can do.** NumpadControl doesn't try to protect itself from
  other programs running as the same user: they can edit `config.json`, whose actions run as you.
  Treat a settings file from someone else like a script from someone else.
  The same goes for an imported profile (*Tools ▾ → Import profile…*): it is checked and you see what it does before
  it is added, but its actions then run as you.
- **The Windows keyboard hook DLL** (`numpadhook.dll`) is loaded into other programs and sits in the
  per-user install folder (`%LOCALAPPDATA%\Programs\NumpadControl`), which your account can write. So
  malware already running as you could replace it, and the same malware could equally replace
  NumpadControl's own files; a per-user install can't prevent either. What would: installing for all
  users (so the files need administrator rights to change) and signing the DLL with a code-signing
  certificate (see [docs/code-signing.md](docs/code-signing.md)). Neither is done yet. The DLL in the Windows installer is
  compiled from `numpadhook.c` in the CI build (not the copy committed to git, which is for installs from source).
- **Extra keyboards (Linux).** Letting NumpadControl use a whole keyboard as a pad installs a udev rule
  that lets every program you run read that keyboard. The app asks before it does so, **Remove this
  keyboard** offers to take it away, and the uninstall removes them all. Don't allow a keyboard you
  type passwords on.
- **First install.** `curl … | bash` and `irm … | iex` trust GitHub and this repository at the moment
  you run them (they install the newest release, not unfinished work). Later updates are signed.
