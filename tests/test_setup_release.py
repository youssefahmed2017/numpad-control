"""setup.sh's use_latest_release: installs and updates go to the newest *signed* release, not to main.

The attacks here are what someone with the GitHub account could do: push a newer tag of their own, move a tag,
sign with another key, replay an old signature, or delete the tags. None of them may reach a new install."""

import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SETUP = Path(__file__).resolve().parent.parent / "site" / "setup.sh"
ROOT = SETUP.parent.parent


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


def make_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return private, base64.b64encode(public).decode()


def release_sig(private, tag, commit, app="numpad-control"):
    statement = json.dumps({"app": app, "tag": tag, "commit": commit, "zip_sha256": "0" * 64})
    return json.dumps({"statement": statement, "signature": base64.b64encode(private.sign(statement.encode())).decode()})


@unittest.skipIf(shutil.which("git") is None or shutil.which("bash") is None or shutil.which("openssl") is None
                 or shutil.which("curl") is None or sys.platform == "win32", "needs git, bash, openssl and curl")
class UseLatestReleaseTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.origin = self.base / "origin"
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        self.key, self.public = make_key()
        self.releases = self.base / "releases"          # what GitHub serves: releases/TAG/release.sig
        self.commit("0.1.0", tag="v0.1.0", sign=True)
        self.commit("0.2.0", tag="v0.2.0", sign=True)
        self.commit("work after 0.2.0")
        text = SETUP.read_text()
        parts = [re.search(r"^" + name + r"=.*?$", text, re.M).group(0)
                 for name in ("RELEASE_KEY", "RELEASES_URL", "UNVERIFIED")]
        functions = [re.search(r"^" + name + r"\(\) \{.*?^\}", text, re.S | re.M).group(0)
                     for name in ("verify_release", "use_latest_release")]
        self.script = ('note() { echo "$@"; }; warn() { echo "WARN $*"; }\n' + "\n".join(parts + functions) +
                       '\nDRY_RUN=${DRY_RUN:-0}; DIR=$1; use_latest_release\n')
        self.env = {"PATH": "/usr/bin:/bin", "NUMPAD_CONTROL_RELEASE_KEY": self.public,
                    "NUMPAD_CONTROL_RELEASES": self.releases.as_uri()}

    def commit(self, text, tag=None, sign=False):
        (self.origin / "file.txt").write_text(text)
        git(self.origin, "add", ".")
        git(self.origin, "commit", "-qm", text)
        if tag:
            git(self.origin, "tag", tag)
            if sign:
                self.publish(tag, release_sig(self.key, tag, git(self.origin, "rev-parse", f"{tag}^{{commit}}")))

    def publish(self, tag, signature):
        (self.releases / tag).mkdir(parents=True, exist_ok=True)
        (self.releases / tag / "release.sig").write_text(signature)

    def run_use(self, folder, **env):
        return subprocess.run(["bash", "-c", self.script, "x", str(folder)], capture_output=True, text=True,
                              env={**self.env, "DRY_RUN": "0", **env})

    def use(self, folder, dry_run="0"):
        done = self.run_use(folder, DRY_RUN=dry_run)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def text(self, folder):
        return (folder / "file.txt").read_text()

    def clone(self):
        folder = self.base / "install"
        git(self.base, "clone", "-q", str(self.origin), str(folder))
        return folder

    def test_a_fresh_clone_goes_back_to_the_newest_release(self):
        folder = self.clone()
        self.assertEqual(self.text(folder), "work after 0.2.0")
        self.assertIn("using release v0.2.0", self.use(folder))
        self.assertEqual(self.text(folder), "0.2.0")

    def test_an_old_install_moves_forward_to_a_new_release_only(self):
        folder = self.clone()
        self.use(folder)
        self.commit("0.3.0", tag="v0.3.0", sign=True)
        self.commit("more unfinished work")
        self.use(folder)
        self.assertEqual(self.text(folder), "0.3.0")
        self.assertEqual(git(folder, "describe", "--tags", "--exact-match"), "v0.3.0")

    def test_a_copy_with_its_own_commits_is_left_alone(self):
        folder = self.clone()
        (folder / "mine.txt").write_text("mine")
        git(folder, "add", ".")
        git(folder, "commit", "-qm", "my change")
        self.assertIn("commits of its own", self.use(folder))
        self.assertTrue((folder / "mine.txt").exists())

    def test_no_release_at_all_installs_nothing(self):
        for tag in ("v0.1.0", "v0.2.0"):               # an attacker deleting the tags must not leave main to be run
            git(self.origin, "tag", "-d", tag)
        folder = self.clone()
        done = self.run_use(folder)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("nothing was installed", done.stderr)
        self.assertEqual(self.text(folder), "work after 0.2.0")

    def test_a_fork_without_signed_releases_can_opt_out_loudly(self):
        for tag in ("v0.1.0", "v0.2.0"):
            git(self.origin, "tag", "-d", tag)
        done = self.run_use(self.clone(), NUMPAD_CONTROL_UNVERIFIED="1")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("no release published yet", done.stdout)

    def test_a_dry_run_changes_nothing(self):
        folder = self.clone()
        self.assertIn("[dry-run]", self.use(folder, dry_run="1"))
        self.assertEqual(self.text(folder), "work after 0.2.0")

    def test_release_tags_are_picked_by_version_not_by_name(self):
        self.commit("0.10.0", tag="v0.10.0", sign=True)
        self.commit("0.9.0", tag="v0.9.0", sign=True)  # created later, but older
        folder = self.clone()
        self.use(folder)
        self.assertEqual(self.text(folder), "0.10.0", "0.10.0 is newer than 0.9.0, though it sorts before it as text")
        self.assertEqual(git(folder, "describe", "--tags", "--exact-match"), "v0.10.0")

    # ---- someone with the GitHub account tries to get their code onto a new install

    def clone_and_run(self):
        folder = self.clone()
        return folder, self.run_use(folder)

    def test_a_newer_tag_the_attacker_pushed_without_the_key_is_skipped(self):
        self.commit("MALWARE", tag="v9.9.9")            # a tag, but no signature anywhere
        folder, done = self.clone_and_run()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.text(folder), "0.2.0", "it went to the newest release the author really signed")
        self.assertIn("v9.9.9 is not signed", done.stdout)

    def test_a_signature_made_with_the_attackers_own_key_is_refused(self):
        other, _ = make_key()
        self.commit("MALWARE", tag="v9.9.9")
        self.publish("v9.9.9", release_sig(other, "v9.9.9", git(self.origin, "rev-parse", "v9.9.9^{commit}")))
        folder, done = self.clone_and_run()
        self.assertEqual(self.text(folder), "0.2.0")
        self.assertIn("v9.9.9 is not signed", done.stdout)

    def test_the_real_signature_copied_onto_the_attackers_commit_is_refused(self):
        real = (self.releases / "v0.2.0" / "release.sig").read_text()   # public: anyone can download it
        self.commit("MALWARE", tag="v9.9.9")
        self.publish("v9.9.9", real)
        folder, done = self.clone_and_run()
        self.assertEqual(self.text(folder), "0.2.0")

    def test_a_signed_tag_moved_to_the_attackers_commit_is_refused(self):
        self.commit("MALWARE")
        git(self.origin, "tag", "-f", "v0.2.0", "HEAD")                 # v0.2.0 now points at other code
        folder, done = self.clone_and_run()
        self.assertEqual(self.text(folder), "0.1.0", "v0.2.0's signature names a different commit; v0.1.0 still fits")
        self.assertIn("v0.2.0 is not signed", done.stdout)

    def test_a_signature_for_another_tag_name_is_refused(self):
        self.commit("MALWARE", tag="v9.9.9")
        commit = git(self.origin, "rev-parse", "v9.9.9^{commit}")
        self.publish("v9.9.9", release_sig(self.key, "v0.2.0", commit))  # signed, but as another release
        folder, done = self.clone_and_run()
        self.assertEqual(self.text(folder), "0.2.0")

    def test_a_signature_for_another_program_is_refused(self):
        self.commit("MALWARE", tag="v9.9.9")
        commit = git(self.origin, "rev-parse", "v9.9.9^{commit}")
        self.publish("v9.9.9", release_sig(self.key, "v9.9.9", commit, app="something-else"))
        folder, done = self.clone_and_run()
        self.assertEqual(self.text(folder), "0.2.0")

    def test_garbage_and_missing_signatures_are_refused(self):
        for index, blob in enumerate(("", "not json", "{}", json.dumps({"statement": "x", "signature": "!!"}),
                                      json.dumps({"statement": "{}", "signature": base64.b64encode(b"x" * 64).decode()}),
                                      "A" * 100000)):
            self.commit(f"MALWARE {index}", tag=f"v9.9.{index}")
            self.publish(f"v9.9.{index}", blob)
        self.commit("MALWARE no file", tag="v9.8.0")
        folder, done = self.clone_and_run()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.text(folder), "0.2.0")

    def test_a_key_swapped_in_the_repository_does_not_change_what_the_script_trusts(self):
        other, other_public = make_key()
        self.commit("MALWARE", tag="v9.9.9")
        (self.origin / "numpadctl").mkdir(exist_ok=True)
        (self.origin / "numpadctl" / "release_key.py").write_text(f'PUBLIC_KEY = "{other_public}"\n')
        self.publish("v9.9.9", release_sig(other, "v9.9.9", git(self.origin, "rev-parse", "v9.9.9^{commit}")))
        folder, done = self.clone_and_run()
        self.assertEqual(self.text(folder), "0.2.0", "the key comes from the script, not from the code being checked")

    def test_the_script_and_the_updater_trust_the_same_key(self):
        from numpadctl import release_key
        self.assertIn(release_key.PUBLIC_KEY, SETUP.read_text(), "setup.sh's RELEASE_KEY must be numpadctl/release_key.py's")


if __name__ == "__main__":
    unittest.main()
