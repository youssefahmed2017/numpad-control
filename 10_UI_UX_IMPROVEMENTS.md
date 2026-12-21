# 10 UI/UX improvements for NumpadControl

Based on a read of the code structure (`window.py`, `picker.py`, `welcome.py`, profile and layer code) and common Stream Deck user feedback. The app was not run, so claims about what is hard to find are hypotheses to check.

1. **Drag-and-drop binding.** Keep the action picker, and also let people drag an action from a searchable side list onto a key on the pad. Dragging one key onto another should swap or copy them.

2. **Always-visible action library.** Add a sidebar with categories, search and "recent" next to the pad. Today the picker is a popup, so people can't browse what's possible.

3. **Show the label and icon on the key.** `KeyButton` already supports icons and stickers. Add a short title under the icon and a "show labels" toggle, so the pad shows what each key does without selecting it.

4. **Undo and redo.** Add Ctrl+Z / Ctrl+Y and an "unsaved changes" indicator that says what changed.

5. **Per-app auto-switching profiles.** Expose `active_window_class` as a clear "Switch to this profile when [app] is focused" setting, with an app picker, in the profile dialog.

6. **Layers and folders as a visible state.** Show a persistent coloured layer badge on the pad and in the OSD (`hud.py`). Mark keys that jump to another layer.

7. **Test a key without leaving the editor.** Add a "Test this key" button in each slot card, and flash the key on the pad when it's pressed on the real device.

8. **Guided first run that ends in one working key.** Have `WelcomeDialog` finish by making the user bind one key and press it. Surface "access needed" problems in the banner with a one-click fix.

9. **Progressive disclosure for advanced options.** Show the action and its parameter first. Put turbo rows, templates, extra keys and extra slots under a collapsed "More" section.

10. **Discoverable library and sharing.** In `LibraryDialog`, add mini pad previews, tags and "Use this profile". Support dropping a profile file onto the window and a one-click share.

## Priority

Best value for the least code: #3 (labels on keys) and #9 (collapse advanced options). Biggest changes: #1 and #2.
