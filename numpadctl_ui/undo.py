"""Undo and redo of the last key change in the settings window (a part of MainWindow)."""

import copy


class UndoMixin:
    _undo = _redo = None     # the key setup before the last change, and after an undone one
    _replaying = False

    def begin_key_edit(self):
        """Remember the key setup before this edit. Only the last key change can be undone."""
        if self._replaying or getattr(self, "_building_editor", False):
            return
        self._undo = self._capture_keys()
        self._redo = None
        self._refresh_undo_buttons()

    def _capture_keys(self):
        return copy.deepcopy({
            "profiles": [{"bindings": p.get("bindings", {}), "layer_bindings": p.get("layer_bindings", {}),
                          "stickers": p["stickers"] if "stickers" in p else None} for p in self.cfg["profiles"]],
            "extra_keys": self.cfg["extra_keys"] if "extra_keys" in self.cfg else None,
            "device_extras": {d["id"]: d["extra_keys"] if "extra_keys" in d else None for d in self.cfg.get("devices", [])},
            "layer_key": self.cfg.get("layer_key"),
            "selected": self.selected,
            "profile_index": self.profile_index,
            "layer": self.layer,
        })

    def _restore_keys(self, state):
        self._replaying = True
        try:
            for profile, snap in zip(self.cfg["profiles"], state["profiles"]):
                profile["bindings"] = copy.deepcopy(snap["bindings"])
                profile["layer_bindings"] = copy.deepcopy(snap["layer_bindings"])
                if snap["stickers"] is None:
                    profile.pop("stickers", None)
                else:
                    profile["stickers"] = copy.deepcopy(snap["stickers"])
            if state["extra_keys"] is None:
                self.cfg.pop("extra_keys", None)
            else:
                self.cfg["extra_keys"] = copy.deepcopy(state["extra_keys"])
            for device in self.cfg.get("devices", []):
                extras = state["device_extras"].get(device["id"])
                if device["id"] not in state["device_extras"]:
                    continue
                if extras is None:
                    device.pop("extra_keys", None)
                else:
                    device["extra_keys"] = copy.deepcopy(extras)
            self.cfg["layer_key"] = state["layer_key"]
            self.profile_index = min(state["profile_index"], len(self.cfg["profiles"]) - 1)
            self.rebuild_extras()
            self.rebuild_device_extras()
            self.refresh_profiles()
            self.refresh_layer_switch()
            self.layer_group.button(1 if state["layer"] else 0).setChecked(True)
            key = state["selected"] if state["selected"] in self.key_buttons else self.default_key()
            self.selected = None
            self.select(key)
            if self.cfg == self._saved_cfg:
                self.dirty = False
                self.dirty_label.setText("")
                self.fit_appbar()
            else:
                self.mark_dirty()
        finally:
            self._replaying = False
        self._refresh_undo_buttons()

    def undo(self):
        if not self._undo:
            return
        self._redo = self._capture_keys()
        state, self._undo = self._undo, None
        self._restore_keys(state)

    def redo(self):
        if not self._redo:
            return
        self._undo = self._capture_keys()
        state, self._redo = self._redo, None
        self._restore_keys(state)

    def forget_undo(self):
        """The profiles changed places: a remembered key setup would go into the wrong ones."""
        self._undo = self._redo = None
        self._refresh_undo_buttons()

    def _refresh_undo_buttons(self):
        self.undo_button.setEnabled(bool(self._undo))
        self.redo_button.setEnabled(bool(self._redo))
