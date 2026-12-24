"""Profiles in the settings window (a part of MainWindow): switching, editing, profile sets, presets and templates, and
sharing a profile as a file or from the library."""

import copy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

import numpadctl
from numpadctl import presets, profile_io, profile_sets, templates
from . import dialogs


class ProfilesMixin:
    _set_on_save = None      # the profile set the service starts using when you save (see _use_set)

    def refresh_profiles(self):
        self.profile_combo.blockSignals(True)  # a new list isn't the user switching profiles
        self.profile_combo.clear()
        self.profile_combo.addItems([p["name"] for p in self.cfg["profiles"]])
        self.profile_index = min(self.profile_index, len(self.cfg["profiles"]) - 1)
        self.profile_combo.setCurrentIndex(self.profile_index)
        self.profile_combo.blockSignals(False)
        sets = self.cfg.get("sets") or []
        active = self.cfg.get("active_set", "")
        self.profile_heading.setText(f"Profile · {active}" if len(sets) > 1 and active else "Profile")

    def on_profile_changed(self, index):
        if index >= 0 and index != self.profile_index:
            self.profile_index = index
            self.refresh_pad()
            self.build_editor()

    def refresh_layer_switch(self):
        has_layer = bool(self.cfg.get("layer_key"))
        self.layer_frame.setVisible(has_layer)
        if not has_layer and self.layer:
            self.layer_group.button(0).setChecked(True)

    def on_layer_changed(self, layer):
        self.layer = layer
        self.refresh_pad()
        self.build_editor()

    def profile_dialog(self, index, copy_from=None):
        if index == 0:
            self.toast("The Default profile always applies and can't be edited.")
            return
        result = dialogs.ProfileDialog.ask(self, self.cfg["profiles"], index, copy_from)
        if result is None:
            return
        name, classes = result
        if index:
            self.profile.update(name=name, match=classes)
        else:
            copied = self.cfg["profiles"][copy_from] if copy_from is not None else {}
            self.cfg["profiles"].append({"name": name, "match": classes,
                                         "bindings": copy.deepcopy(copied.get("bindings", {})),
                                         "layer_bindings": copy.deepcopy(copied.get("layer_bindings", {})),
                                         "stickers": dict(copied.get("stickers", {}))})
            self.profile_index = len(self.cfg["profiles"]) - 1
            if not classes:
                self.toast("It won't apply until you add a window class (Edit profile…)")
        self.mark_dirty()
        self.refresh_profiles()
        self.refresh_pad()
        self.build_editor()

    def new_template(self):
        from .template_editor import TemplateEditor
        TemplateEditor(self, self).exec()

    def manage_templates(self):
        dialogs.TemplateListDialog(self).exec()

    def open_profile_sets(self):
        dialogs.ProfileSetsDialog(self).exec()

    def _set_name_taken(self, name, skip=None):
        wanted = name.strip().lower()
        return any(item["name"].lower() == wanted and item["name"] != skip
                   for item in self.cfg.get("sets") or [])

    def _sync_profiles_into_set(self):
        mine = profile_sets.pick(self.cfg.setdefault("sets", []), self.cfg.get("active_set"))
        mine["profiles"] = self.cfg["profiles"]

    def _use_set(self, name, now=True):
        """Have the service use set `name`: at once if its file has that set, else when you save (never if you discard)."""
        saved = any(item["name"] == name for item in self._saved_cfg["sets"])
        self._set_on_save = None if now and saved else name
        if self._set_on_save is None:
            profile_sets.set_active(name)

    def show_profile_set(self, name, now=True):
        """Show `name` on the pad. Unsaved key edits stay in the set they belong to."""
        self._sync_profiles_into_set()
        active = profile_sets.pick(self.cfg.get("sets") or [], name)
        if active["name"] == self.cfg.get("active_set") and self.cfg.get("profiles") is active["profiles"]:
            return False
        self.cfg["active_set"] = active["name"]
        self._use_set(active["name"], now)
        self.cfg["profiles"] = active["profiles"]
        self.forget_undo()
        self.profile_index = 0
        if self.layer:
            self.layer_group.button(0).setChecked(True)
        self.refresh_profiles()
        self.refresh_layer_switch()
        self.refresh_pad()
        self.build_editor()
        self.toast(f"Profile set: {active['name']}")
        return True

    def add_profile_set(self, name):
        name = name.strip()
        if not name:
            self.toast("A profile set needs a name.")
            return False
        if self._set_name_taken(name):
            self.toast(f"A profile set is already called “{name}”.")
            return False
        self._sync_profiles_into_set()
        self.cfg.setdefault("sets", []).append({
            "name": name,
            "profiles": [{"name": "Default", "match": "", "bindings": {}, "layer_bindings": {}}]})
        self.mark_dirty()
        self.refresh_profiles()
        self.toast(f"Added profile set “{name}”. Switch to it to edit its keys.")
        return True

    def rename_profile_set(self, old, name):
        name = name.strip()
        if not name:
            self.toast("A profile set needs a name.")
            return False
        if self._set_name_taken(name, skip=old):
            self.toast(f"A profile set is already called “{name}”.")
            return False
        for item in self.cfg.get("sets") or []:
            if item["name"] == old:
                item["name"] = name
                break
        else:
            return False
        if self.cfg.get("active_set") == old:
            self.cfg["active_set"] = name
            self._use_set(name, now=False)
        self.mark_dirty()
        self.refresh_profiles()
        return True

    def delete_profile_set(self, name):
        sets = self.cfg.get("sets") or []
        if len(sets) <= 1:
            self.toast("The last profile set can't be deleted.")
            return False
        if QMessageBox.question(self, "Delete profile set",
                                f"Delete “{name}”?\nIts profiles and keys will be removed.") != QMessageBox.Yes:
            return False
        if self.cfg.get("active_set") == name:
            other = next(item["name"] for item in sets if item["name"] != name)
            self.show_profile_set(other, now=False)
        self.cfg["sets"] = [item for item in self.cfg["sets"] if item["name"] != name]
        self.mark_dirty()
        self.refresh_profiles()
        return True

    def add_preset(self):
        preset = dialogs.PresetDialog.ask(self, self.profile["name"])
        if preset is None:
            return
        if isinstance(preset, templates.Template):
            return self.apply_template(preset)
        added, kept = presets.apply(preset, self.keymap())
        if added:
            self.mark_dirty()
            self.refresh_pad()
            self.build_editor()
        self.toast(f"{preset.name}: {added} key actions added" + (f", {kept} kept as they were" if kept else ""))

    def apply_template(self, template):
        """Run one of your Python templates (numpadctl/templates.py) and fill this profile's empty keys with it."""
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            result = templates.run(template, self.cfg, self.profile)
        except templates.TemplateError as e:
            QMessageBox.warning(self, "Template", str(e))
            return
        finally:
            QApplication.restoreOverrideCursor()
        added, kept = templates.apply(result, self.profile)
        if added:
            self.mark_dirty()
            self.refresh_pad()
            self.build_editor()
        self.toast(f"{template.name}: {added} key actions added" + (f", {kept} kept as they were" if kept else ""))
        lines = result.notes + ([f"Left out ({len(result.dropped)}):"] + result.dropped[:15] if result.dropped else [])
        if lines:
            QMessageBox.information(self, template.name, "\n".join(lines))

    def delete_profile(self):
        if self.profile_index == 0:
            self.toast("The Default profile can't be deleted.")
            return
        answer = QMessageBox.question(self, "Delete profile", f"Delete “{self.profile['name']}”?\n"
                                      "Its key setup will be removed.")
        if answer == QMessageBox.Yes:
            del self.cfg["profiles"][self.profile_index]
            self.forget_undo()
            self.profile_index = 0
            self.mark_dirty()
            self.refresh_profiles()
            self.refresh_pad()
            self.build_editor()

    # ---------------------------------------------------------------- share a profile
    def export_profile(self):
        safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in self.profile["name"]).strip() or "profile"
        path, _ = QFileDialog.getSaveFileName(self, "Export profile", str(Path.home() / f"{safe}.numpadprofile.json"),
                                              "NumpadControl profile (*.json)")
        if path:
            self.export_profile_to(path)

    def export_profile_to(self, path):
        """Write the selected profile to `path` (keys and actions only: no OBS password or other settings)."""
        data = profile_io.export_profile(self.profile, numpadctl.__version__)
        try:
            Path(path).write_text(profile_io.dumps(data), encoding="utf-8")
        except OSError as e:
            QMessageBox.warning(self, "Export profile", f"Couldn't save the file:\n{e}")
            return False
        self.toast(f"Exported “{self.profile['name']}” to {Path(path).name}")
        return True

    def import_profile(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import profile", str(Path.home()),
                                              "NumpadControl profile (*.json);;All files (*)")
        if path:
            self.import_profile_from(path)

    def import_profile_from(self, path, confirm=None):
        """Add the profile in the file at `path` as a new profile, once confirm(profile, dropped) says yes."""
        try:
            with open(path, "rb") as f:
                text = f.read(profile_io.MAX_BYTES + 1).decode("utf-8", "replace")
        except OSError as e:
            QMessageBox.warning(self, "Import profile", f"Couldn't read the file:\n{e}")
            return False
        return self.import_profile_text(text, confirm)

    def browse_library(self, ask=None):
        """Pick a profile from the library; it is imported like any file: checked, shown, then added."""
        from .library_dialog import LibraryDialog
        picked = (ask or LibraryDialog.ask)(self)
        if picked is None:
            return False
        entry, text = picked
        origin = "official profile" if entry.tier == "official" else f"community profile by @{entry.author or 'someone'}"
        return self.import_profile_text(text, source=f"From the profile library: {origin}.")

    def import_profile_text(self, text, confirm=None, source=None):
        """Add the profile in `text` (a profile file's contents) once confirm(profile, dropped) says yes.

        `source` says where it came from, shown when asking."""
        try:
            profile, dropped = profile_io.parse(text)
        except profile_io.ProfileFileError as e:
            QMessageBox.warning(self, "Import profile", f"This file can't be imported: {e}.")
            return False
        ask = confirm or (lambda p, d: self.confirm_import(p, d, source))
        if not ask(profile, dropped):
            return False
        profile["name"] = profile_io.unique_name(profile["name"], [p["name"] for p in self.cfg["profiles"]])
        self.cfg["profiles"].append(profile)
        self.profile_index = len(self.cfg["profiles"]) - 1
        self.mark_dirty()
        self.refresh_profiles()
        self.refresh_pad()
        self.build_editor()
        self.toast(f"Imported “{profile['name']}” ({profile_io.key_count(profile)} keys)"
                   + ("" if profile["match"] else ". It won't apply until you add a window class (Edit profile…)"))
        return True

    def confirm_import(self, profile, dropped, source=None):
        """Show what the profile will do and ask: it comes from a file, so its actions run here as you."""
        rows = profile_io.summary(profile)
        lines = [f"{'⚠ ' if risky else '   '}{label}" + (f"  ×{n}" if n > 1 else "") for label, n, risky in rows]
        box = QMessageBox(self)
        box.setWindowTitle("Import profile")
        box.setText(f"Add the profile “{profile['name']}”?")
        applies = f"windows of: {profile['match']}" if profile["match"] else "no program yet (you choose)"
        box.setInformativeText(
            (f"{source}\n" if source else "")
            + f"{profile_io.key_count(profile)} keys with actions. It applies to {applies}.\n\n"
            + ("\n".join(lines) if lines else "It has no actions.")
            + "\n\n⚠ marks actions that run programs, press keys for you or power the PC off. An imported profile "
              "runs on this computer as you: only import files from people you trust."
            + (f"\n\nLeft out: {len(dropped)} thing(s) this version can't use." if dropped else ""))
        if dropped:
            box.setDetailedText("\n".join(dropped))
        box.setStandardButtons(QMessageBox.Cancel | QMessageBox.Ok)
        box.button(QMessageBox.Ok).setText("Import")
        box.setDefaultButton(QMessageBox.Cancel)
        return box.exec() == QMessageBox.Ok
