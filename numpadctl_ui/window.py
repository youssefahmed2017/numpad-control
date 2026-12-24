"""The settings window: the numpad on the left, the selected key's editor on the right."""

import copy
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QKeySequence, QLinearGradient, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPushButton, QSizePolicy, QStackedWidget, QToolButton, QVBoxLayout, QWidget)

import numpadctl
from numpadctl import (actions, config, devices, keys, logs, presets, profile_io, profile_sets, sticker_packs,
                       stickers, templates, ui_common)
from numpadctl.platform import IS_WINDOWS
from .checkbox import Switch
from . import action_icons, dialogs, effects, icons, motion, sticker_image, theme, tokens, tools, welcome
from .snackbar import Snackbar
from .buttons import FAB_HEIGHT, ComboBox, Fab, Menu, PushButton, SmoothScrollArea, SpinBox, ToolButton, _Morph
from .picker import ActionPicker
from .widgets import Dispatcher, add_param_widgets, card, label

FLASH_MS = 250
KEY_RADIUS = 20
KEY_HOVER_RADIUS = 30
KEY_PRESSED_RADIUS = 10
DEFAULTS_LOOK = {"appearance": "auto", "accent": tokens.DEFAULT_ACCENT, "contrast": "standard"}


def icon_button(symbol, tip):
    """An M3 standard icon button: a 40 px circle with one Material Symbol, no text (its menu opens on click)."""
    button = ToolButton(toolTip=tip)
    button.setObjectName("icon")
    button.setAccessibleName(tip)
    icons.set_symbol(button, symbol, icons.ICON_BUTTON)
    return button


class KeyButton(_Morph, QPushButton):
    """A numpad key: its name, and below it what it does (a compact key of a keyboard picture shows only its
    name; what it does is in the tooltip and a tinted tile)."""

    def __init__(self, key, name=None, compact=False):
        super().__init__()
        self.key = key
        self.compact = compact
        self.setObjectName("numkey")
        self.setProperty("compact", compact)
        self._morph_setup()  # hover and press animation (buttons.py)
        self._sel = 0.0      # 0..1, animated
        self._sel_animation = self._animation(lambda v: setattr(self, "_sel", v))
        self.setToolTip(name or key)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)  # Enter fills its two rows
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*(1, 1, 1, 1) if compact else (4, 4, 4, 4))
        layout.setSpacing(0)
        self.name = label(name or ui_common.KEY_LABELS.get(key, key), "keyname")
        self.action = label("", "keyaction")
        for part in (self.name, self.action):   # the keys are cramped: no BeerCSS body letter spacing here, or the labels cut off sooner
            spaced = part.font()
            spaced.setLetterSpacing(QFont.AbsoluteSpacing, 0)
            part.setFont(spaced)
        self.picture = QLabel()   # the key's sticker in place of its name, or its action's icon under a small name
        self.picture.setVisible(False)
        for part in (self.name, self.picture, self.action):
            layout.addWidget(part)
        for part in (self.name, self.action):
            part.setAlignment(Qt.AlignCenter)
            part.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.picture.setAlignment(Qt.AlignCenter)
        self.picture.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.action.setVisible(not compact)
        self.sticker = ""
        self.icon_action = None   # the action whose built-in icon shows (action_icons.py), when there's no sticker
        self._icon_key = None     # (action, colour, background) the icon was last drawn with
        self._mode = None         # "sticker", "icon" or None: what the picture label shows right now
        self._packed = False      # the icon on show is a picture from the icon pack in use (settings -> Appearance)

    def set_sticker(self, name):
        """Show the sticker `name` instead of the key's name ("" for none)."""
        if name == self.sticker:
            return
        self.sticker = name
        self._sticker_side_now = self._sticker_side()
        pix = sticker_image.pixmap(name, self._sticker_side_now) if name else None
        self.sticker = name if pix else ""
        self._sticker_pix = pix
        self._show()

    STICKER_MAX = 64    # stickers are stored at most 128 px wide: 64 logical px is sharp on a 2x screen

    def _sticker_side(self):
        """The biggest square the key has room for: its width, or its height less the margins and the line below."""
        margin = 2 if self.compact else 8
        room_h = self.height() - margin - (0 if self.compact else self.action.sizeHint().height())
        side = min(self.width() - margin, room_h) // 2 * 2
        return max(14 if self.compact else 24, min(self.STICKER_MAX, side))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._packed:
            self._icon_key = None      # drawn again, at the new size, in the next paint
        if self.sticker and self._sticker_side() != getattr(self, "_sticker_side_now", None):   # the key got bigger or smaller
            self._sticker_side_now = self._sticker_side()
            pix = sticker_image.pixmap(self.sticker, self._sticker_side_now)
            if pix:
                self._sticker_pix = pix
                self.picture.setPixmap(pix)

    def set_icon(self, action_id):
        """The built-in icon of `action_id` (None: no icon). A sticker always wins over it."""
        if action_id == self.icon_action:
            return
        self.icon_action = action_id
        self._show()

    def pack_icon(self):
        """True when this key's action has a picture in the icon pack in use (it then shows instead of the built-in icon)."""
        return (self.wants_icon() and not self.sticker
                and action_icons.pack_has(theme.look.get("icon_pack", ""), self.icon_action))

    def wants_icon(self):
        return (bool(self.icon_action) and action_icons.has_icon(self.icon_action) and not self.compact
                and theme.look.get("action_icons", True) and bool(theme.painted()))

    def _show(self):
        """Sticker (big, the name hidden), else icon (the name small above it), else just the name."""
        mode = "sticker" if self.sticker else "icon" if self.wants_icon() else None
        packed = mode == "icon" and self.pack_icon()
        if mode == self._mode and packed == self._packed and mode != "sticker":
            return
        self._mode, self._packed = mode, packed
        if mode == "sticker":
            self.picture.setPixmap(self._sticker_pix)
        elif mode is None:
            self.picture.clear()
        self._icon_key = None   # drawn in paintEvent, in the key's own colours
        self.picture.setVisible(mode is not None)
        self.name.setVisible(mode != "sticker" and not packed)     # a pack's tile takes the room, like a sticker
        if bool(self.name.property("small")) != (mode == "icon" and not packed):
            self.name.setProperty("small", mode == "icon" and not packed)
            self.name.style().unpolish(self.name)
            self.name.style().polish(self.name)
        self.update()

    def _animation(self, apply):
        return motion.Spring(self, "default_effects", lambda value: (apply(value), self.update()))

    def _fade(self, spring, current, target):
        spring.go(current, target)

    def _set(self, prop, value):
        if self.property(prop) == value:  # re-styling is slow: only when something changed
            return
        self.setProperty(prop, value)
        for widget in (self, self.name, self.action):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self.update()

    def set_selected(self, on):
        if bool(self.property("selected")) != on:
            self._fade(self._sel_animation, self._sel, on)
        self._set("selected", on)

    def flash(self):
        self._set("flash", True)
        QTimer.singleShot(FLASH_MS, lambda: self._set("flash", False))

    def current_radius(self):
        """Rounded tile at rest, rounder on hover, squeezed while pressed (like the other buttons)."""
        radius = KEY_RADIUS + (KEY_HOVER_RADIUS - KEY_RADIUS) * self._hover
        radius += (KEY_PRESSED_RADIUS - radius) * self._press
        radius *= theme.shape_factor()   # Settings → Appearance → Shape
        return radius * 0.35 if self.compact else radius

    def ripple_color(self):
        c = theme.current
        return QColor(c["onPrimaryContainer" if self.property("selected") else "onSurface"] if c else "#000000")

    def paintEvent(self, event):
        """The tile: tonal container, state layers that fade in and out, a selected look that cross-fades."""
        c = theme.painted()
        if not c:
            if self._mode == "icon":   # Material switched off: the classic key has no icons
                QTimer.singleShot(0, self._show)
            return super().paintEvent(event)
        resting = c["tertiaryContainer"] if self.property("layer") else c["surfaceContainerHigh"]
        content = c["onTertiaryContainer"] if self.property("layer") else c["onSurface"]
        if self.property("bound") and not self.property("layer"):  # a key of a keyboard picture that does something
            resting, content = c["secondaryContainer"], c["onSecondaryContainer"]
        look = tokens.blend(resting, content, tokens.STATE["hover"] * self._hover)
        chosen = tokens.blend(c["primaryContainer"], c["onPrimaryContainer"], tokens.STATE["hover"] * self._hover)
        color = QColor(tokens.blend(look, chosen, self._sel))
        color = QColor(tokens.blend(color.name(), content, tokens.STATE["pressed"] * min(1.0, max(0.0, self._press))))
        self._update_press()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        top = QColor(tokens.blend(color.name(), "#ffffff", 0.05))  # the same barely-there gradient as the app bar
        gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        gradient.setColorAt(0, top)
        gradient.setColorAt(1, color)
        painter.setPen(Qt.NoPen)
        painter.setBrush(gradient)
        radius = self.current_radius()
        painter.drawRoundedRect(rect, radius, radius)
        if self.property("flash"):
            painter.setPen(QPen(QColor(c["primary"]), 2.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius - 1, radius - 1)
        painter.end()
        if (self.wants_icon() and not self.sticker) != (self._mode == "icon") \
                or (self._mode == "icon" and self.pack_icon() != self._packed):
            QTimer.singleShot(0, self._show)   # the setting, the theme or the icon pack changed: re-arrange after this paint
        elif self._mode == "icon":   # the icon in the key's current text colour, its badge cut out of the key colour
            chosen_now = self._sel > 0.5   # resting or selected colours only: never redrawn per animation frame
            ink = c["onPrimaryContainer"] if chosen_now else content
            behind = c["primaryContainer"] if chosen_now else resting
            pack = theme.look.get("icon_pack", "") if self._packed else ""
            side = self._sticker_side() if self._packed else 26     # a pack's tile is as big as the key has room for
            key = (self.icon_action, ink, behind, pack, side)
            if key != self._icon_key:
                self._icon_key = key
                self.picture.setPixmap(action_icons.pixmap(self.icon_action, ink, side, behind=behind,
                                                           record=c["error"], pack=pack))


class MainWindow(QMainWindow):
    def __init__(self, keep_running=False):
        super().__init__()
        self.setWindowTitle("NumpadControl")
        self.resize(1280, 760)   # room for the top bar's hint next to a numpad's name
        self.keep_running = keep_running  # closing only hides the window
        self.dispatch = Dispatcher()
        self.first_run = not config.CONFIG_PATH.exists()  # a new install gets the welcome
        self.cfg = config.load()
        self.tour = None  # the open WelcomeDialog
        self.profile_index, self.layer, self.selected = 0, False, None
        self.device = ""  # the id of the keyboard shown on the left ("" is the numpad)
        self.dirty = False
        self._undo = self._redo = None
        self._replaying = False
        self._saved_cfg = copy.deepcopy(self.cfg)
        self.on_detected = None
        self.last_status = {"running": False}
        self.tester = None
        self.key_buttons = {}

        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(12, 12, 12, 8)
        outer.setSpacing(12)
        self.snackbar = Snackbar(self)
        self.appbar = self._build_header()
        outer.addWidget(self.appbar)
        outer.addWidget(self._build_banner())
        body = QHBoxLayout()
        body.addWidget(self._build_left())
        line = QFrame()
        line.setObjectName("separator")
        body.addWidget(line)
        self.editor_scroll = SmoothScrollArea()
        self.editor_scroll.setWidgetResizable(True)
        body.addWidget(self.editor_scroll, 1)
        outer.addLayout(body, 1)
        self.setCentralWidget(central)
        effects.elevate(self.appbar, 1, dark=theme.current.get("surface", "#000000") < "#808080")

        def restyle(c):
            try:
                effects.elevate(self.appbar, 1, dark=c["surface"] < "#808080")
            except RuntimeError:  # this window is gone
                theme.listeners.remove(restyle)
        theme.listeners.append(restyle)

        self.refresh_profiles()
        self.refresh_layer_switch()
        self.select("1")
        self._refresh_undo_buttons()
        self.link = ui_common.ServiceLink(self.on_service_message, self.dispatch)
        self.fit_appbar()   # before the window is first shown, so it opens able to shrink

    # ---------------------------------------------------------------- layout
    def _build_header(self):
        """The top app bar: name, connection status, Learn and Tools, and the Settings and Save FABs."""
        bar = QFrame()
        bar.setObjectName("appbar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(20, 8, 16, 12)
        row.setSpacing(12)
        row.addWidget(label("NumpadControl", "appname"))
        self.status = label("Connecting…", "dim")
        self.status.setContentsMargins(10, 4, 10, 4)  # the chip's padding (a stylesheet padding doesn't size a label)
        row.addWidget(self.status)
        self.keys_chip = ToolButton(text=self.KEYS_HINTS[0])
        self.keys_chip.setToolTip("While this window is in front, a numpad key selects its key here. Press the same key again "
                                  "to run it. Click to make keys run at once instead.")
        self.keys_chip.clicked.connect(self.run_keys_instead)
        self.keys_chip.setVisible(False)
        row.addWidget(self.keys_chip)
        row.addStretch()
        self.dirty_label = label("", "dim")
        row.addWidget(self.dirty_label)
        self.undo_button = icon_button("undo", "Undo the last key change (Ctrl+Z)")
        self.undo_button.clicked.connect(self.undo)
        row.addWidget(self.undo_button)
        self.redo_button = icon_button("replay", "Redo the last key change (Ctrl+Y)")
        self.redo_button.clicked.connect(self.redo)
        row.addWidget(self.redo_button)
        self.learn = ToolButton(text="Learn")
        self.learn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        icons.set_symbol(self.learn, "keyboard")   # filled while Learn is on (buttons.py)
        self.learn.setCheckable(True)
        self.learn.setToolTip("Learn mode: press a numpad key to select it here (its action won't run)")
        self.learn.toggled.connect(self.on_learn_toggled)
        row.addWidget(self.learn)
        extra = ToolButton(text="Tools")
        extra.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        extra.setLayoutDirection(Qt.RightToLeft)   # the arrow after the word, like Google's menu buttons
        icons.set_symbol(extra, "arrow_drop_down")
        extra.setPopupMode(QToolButton.InstantPopup)
        menu = Menu(extra)
        menu.addSection("Templates")
        menu.addAction("New template…", self.new_template)
        menu.addAction("Manage templates…", self.manage_templates)
        menu.addSection("Profiles")
        menu.addAction("New profile…", lambda: self.profile_dialog(None))
        menu.addAction("Edit profile…", lambda: self.profile_dialog(self.profile_index))
        menu.addAction("Duplicate profile…", lambda: self.profile_dialog(None, copy_from=self.profile_index))
        menu.addAction("Delete profile", self.delete_profile)
        menu.addAction("Import profile…", self.import_profile)
        menu.addAction("Export profile…", self.export_profile)
        menu.addAction("Browse library…", lambda: self.browse_library())
        menu.addAction("Profile sets…", self.open_profile_sets)
        menu.addSection("Fill the pad")
        menu.addAction("Add a starter preset…", self.add_preset)
        menu.addAction("Apply sticker pack…", self.apply_sticker_pack)
        menu.addSection("Check")
        menu.addAction("Key tester…", self.open_tester)
        menu.addAction("Diagnostics…", self.open_diagnostics)
        menu.addAction("Copy the log", self.copy_log)
        menu.addSection("Help")
        menu.addAction("Welcome tour…", self.open_welcome)
        menu.addSeparator()
        self.follow = menu.addAction("Select a key when I press it")
        self.follow.setCheckable(True)
        self.follow.setChecked(True)
        self.follow.setToolTip("While this window is in front, pressing a numpad key selects it here "
                               "instead of running its action")
        self.follow.toggled.connect(lambda _: self.sync_capture())
        extra.setMenu(menu)
        row.addWidget(extra)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self.redo)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self.redo)
        self.settings_button = Fab("Settings", "settings", "fab_secondary")
        self.settings_button.clicked.connect(self.open_settings)
        row.addWidget(self.settings_button)
        self.save_button = Fab("Save", "save", "fab")
        self.save_button.clicked.connect(self.save)
        row.addWidget(self.save_button)
        return bar

    def _build_banner(self):
        self.banner = QFrame()
        self.banner.setObjectName("banner")
        row = QHBoxLayout(self.banner)
        row.addWidget(label("The background service isn't running, so the numpad does nothing."), 1)
        start = PushButton("Start service")
        start.clicked.connect(self.start_service)
        row.addWidget(start)
        self.banner.hide()
        return self.banner

    def _build_left(self):
        panel = QWidget()
        panel.setObjectName("left_panel")
        panel.setFixedWidth(470)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 8, 14, 8)
        layout.setSpacing(10)

        profiles = QHBoxLayout()
        self.profile_heading = label("Profile", "heading")
        profiles.addWidget(self.profile_heading)
        self.profile_combo = ComboBox()
        self.profile_combo.currentIndexChanged.connect(self.on_profile_changed)
        profiles.addWidget(self.profile_combo, 1)
        menu_button = icon_button("more_vert", "Profiles: different keys per app")
        menu_button.setPopupMode(QToolButton.InstantPopup)
        menu = Menu(menu_button)
        menu.addAction("New profile…", lambda: self.profile_dialog(None))
        menu.addAction("Edit profile…", lambda: self.profile_dialog(self.profile_index))
        menu_button.setMenu(menu)
        profiles.addWidget(menu_button)
        layout.addLayout(profiles)

        self.device_row = QWidget()
        devices = QHBoxLayout(self.device_row)
        devices.setContentsMargins(0, 0, 0, 0)
        devices.addWidget(label("Device", "heading"))
        self.device_combo = ComboBox()
        self.device_combo.currentIndexChanged.connect(self.on_device_changed)
        devices.addWidget(self.device_combo, 1)
        device_button = icon_button("more_vert", "Use a keyboard as an extra pad")
        device_button.setPopupMode(QToolButton.InstantPopup)
        device_menu = Menu(device_button)
        device_menu.addAction("Add a keyboard…", self.add_device)
        self.grab_action = device_menu.addAction("Stop this keyboard typing")
        self.grab_action.setCheckable(True)
        self.grab_action.setToolTip("On: its keys only run actions. Holding Ctrl+Alt+Esc on it gives it back.")
        self.grab_action.toggled.connect(self.on_grab_toggled)
        self.remove_device_action = device_menu.addAction("Remove this keyboard", self.remove_device)
        device_button.setMenu(device_menu)
        devices.addWidget(device_button)
        layout.addWidget(self.device_row)
        self.device_row.setVisible(not IS_WINDOWS)  # extra keyboards are Linux-only so far

        self.layer_frame = QFrame()
        self.layer_frame.setObjectName("segments")
        segments = QHBoxLayout(self.layer_frame)
        segments.setContentsMargins(3, 3, 3, 3)
        group = QButtonGroup(self)
        for i, text in enumerate(("Normal", "Layer (key held)")):
            button = PushButton(text)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.setChecked(i == 0)
            group.addButton(button, i)
            segments.addWidget(button)
        group.idToggled.connect(lambda i, on: on and self.on_layer_changed(i == 1))
        self.layer_group = group
        layout.addWidget(self.layer_frame)

        self.pad_stack = QStackedWidget()
        self.pad_stack.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        numpad_page = QWidget()
        page_layout = QVBoxLayout(numpad_page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)
        self.numpad_grid = QGridLayout()
        self.numpad_grid.setSpacing(8)
        for key, *_ in ui_common.LAYOUT:
            button = KeyButton(key)
            button.clicked.connect(lambda _=False, k=key: self.select(k))
            self.key_buttons[key] = button
        self.arrange_keys()
        page_layout.addLayout(self.numpad_grid)

        self.extra_title = label("Extra keys", "heading")
        page_layout.addWidget(self.extra_title)
        self.extra_grid = QGridLayout()
        self.extra_grid.setSpacing(8)
        page_layout.addLayout(self.extra_grid)
        self.pad_stack.addWidget(numpad_page)

        keyboard_page = QWidget()
        page_layout = QVBoxLayout(keyboard_page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(10)
        self.keyboard_grid = QGridLayout()
        self.keyboard_grid.setSpacing(3)
        page_layout.addLayout(self.keyboard_grid)
        self.keyboard_extra_title = label("Other keys of this keyboard", "heading")
        page_layout.addWidget(self.keyboard_extra_title)
        self.keyboard_extra_grid = QGridLayout()
        self.keyboard_extra_grid.setSpacing(8)
        page_layout.addLayout(self.keyboard_extra_grid)
        self.pad_stack.addWidget(keyboard_page)
        layout.addWidget(self.pad_stack)
        self.rebuild_extras()
        self.refresh_devices()

        self.pad_help = label("", "small", wrap=True)
        layout.addWidget(self.pad_help)
        self.set_pad_help()
        layout.addStretch()
        return panel

    # ---------------------------------------------------------------- extra keys
    EXTRA_COLUMNS = 4

    def rebuild_extras(self):
        """The pad's extra keys (added in Learn mode) below the standard ones."""
        for key in [k for k in self.key_buttons if k not in keys.BUILTIN and not keys.split(k)[0]]:
            self.key_buttons.pop(key).deleteLater()
        for i in reversed(range(self.extra_grid.count())):
            self.extra_grid.takeAt(i)
        for index, extra in enumerate(self.cfg.get("extra_keys", [])):
            button = KeyButton(extra["id"], extra.get("label") or keys.label_for(extra["id"]))
            button.clicked.connect(lambda _=False, k=extra["id"]: self.select(k))
            self.extra_grid.addWidget(button, index // self.EXTRA_COLUMNS, index % self.EXTRA_COLUMNS)
            self.key_buttons[extra["id"]] = button
        self.extra_title.setVisible(bool(self.cfg.get("extra_keys")))

    def extra_list(self, key):
        """Where the extra keys of this key's device are kept in the config."""
        device = keys.split(key)[0]
        return keys.device_extras(self.cfg, device) if device else self.cfg.setdefault("extra_keys", [])

    def add_extra_key(self, key, name=None):
        device = keys.split(key)[0]
        if device and key in self.key_buttons or not device and keys.known(key, self.cfg):
            return
        self.begin_key_edit()
        self.extra_list(key).append({"id": key, "label": name or keys.label_for(key)})
        self.rebuild_extras()
        self.rebuild_device_extras()
        self.mark_dirty()
        self.refresh_pad()

    def rename_extra_key(self, key, name):
        self.begin_key_edit()
        for extra in self.extra_list(key):
            if extra["id"] == key:
                extra["label"] = name
        button = self.key_buttons.get(key)
        if button:
            button.name.setText(name or keys.label_for(key))
            button.setToolTip(name or key)
        self.mark_dirty()

    def remove_extra_key(self, key):
        self.begin_key_edit()
        device = keys.split(key)[0]
        remaining = [e for e in self.extra_list(key) if e["id"] != key]
        if device:
            self.device_config()["extra_keys"] = remaining
        else:
            self.cfg["extra_keys"] = remaining
        if self.cfg.get("layer_key") == key:
            self.cfg["layer_key"] = None
            self.refresh_layer_switch()
        self.rebuild_extras()
        self.rebuild_device_extras()
        self.mark_dirty()
        self.select(self.default_key())

    # ---------------------------------------------------------------- extra keyboards
    def device_config(self):
        """The config entry of the keyboard shown now (None for the numpad)."""
        return next((d for d in self.cfg.get("devices", []) if d["id"] == self.device), None)

    def default_key(self):
        return f"{self.device}:KEY_ESC" if self.device else "1"

    def set_pad_help(self):
        if self.device:
            self.pad_help.setText("Click a key to choose what it does; tinted keys already do something. A key that "
                                  "isn't drawn (media keys…): turn on Learn and press it, and it's added below.")
        else:
            self.pad_help.setText("Click a key to choose what it does. A key that isn't here (a “(”, Tab, a macro key…): "
                                  "turn on Learn and press it, and it's added.")

    def refresh_devices(self):
        """The Device list: the numpad, then the keyboards added in the config."""
        devices = self.cfg.get("devices", [])
        if self.device and not self.device_config():
            self.device = ""
        extra = self.last_status.get("extra", {})
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        self.device_combo.addItem("Numpad")
        for device in devices:
            state = extra.get(device["id"], {})
            note = " (given back)" if state.get("released") else \
                " (not connected)" if state and not state.get("connected") else ""
            self.device_combo.addItem(device["name"] + note)
        self.device_combo.setCurrentIndex(1 + [d["id"] for d in devices].index(self.device) if self.device else 0)
        self.device_combo.blockSignals(False)
        config_entry = self.device_config()
        self.grab_action.blockSignals(True)
        self.grab_action.setChecked(bool(config_entry and config_entry.get("grab", True)))
        self.grab_action.blockSignals(False)
        self.grab_action.setEnabled(config_entry is not None)
        self.remove_device_action.setEnabled(config_entry is not None)

    def say_given_back(self, before, after):
        """A keyboard just went back to typing (its escape chord was held): say so here as well."""
        for device in self.cfg.get("devices", []):
            if after.get(device["id"], {}).get("released") and not before.get(device["id"], {}).get("released"):
                self.toast(f"{device['name']} is typing again (Ctrl+Alt+Esc). Remove it and add it again to use it as a pad.")

    def on_device_changed(self, index):
        devices = self.cfg.get("devices", [])
        self.set_device(devices[index - 1]["id"] if 0 < index <= len(devices) else "")

    def set_device(self, device):
        self.device = device
        for key in [k for k in self.key_buttons if keys.split(k)[0]]:
            self.key_buttons.pop(key).deleteLater()
        if device:
            self.build_keyboard()
        self.pad_stack.setCurrentIndex(1 if device else 0)
        self.pad_stack.currentWidget().adjustSize()
        self.pad_stack.setFixedHeight(self.pad_stack.currentWidget().sizeHint().height())
        self.centralWidget().findChild(QWidget, "left_panel").setFixedWidth(620 if device else 470)
        self.refresh_devices()
        self.set_pad_help()
        self.select(self.default_key())

    def build_keyboard(self):
        for i in reversed(range(self.keyboard_grid.count())):
            self.keyboard_grid.takeAt(i)
        for name, text, row, col, width, height in ui_common.KEYBOARD_LAYOUT:
            key = f"{self.device}:{name}"
            button = KeyButton(key, text, compact=True)
            button.clicked.connect(lambda _=False, k=key: self.select(k))
            self.keyboard_grid.addWidget(button, row, col, height, width)
            self.key_buttons[key] = button
        for column in range(60):
            self.keyboard_grid.setColumnStretch(column, 1)
        self.rebuild_device_extras()

    def rebuild_device_extras(self):
        """Keys of this keyboard that the picture doesn't have, added in Learn mode."""
        if not self.device:
            return
        for key in [k for k in self.key_buttons if keys.split(k)[0] and k not in self.layout_keys()]:
            self.key_buttons.pop(key).deleteLater()
        for i in reversed(range(self.keyboard_extra_grid.count())):
            self.keyboard_extra_grid.takeAt(i)
        extras = keys.device_extras(self.cfg, self.device)
        for index, extra in enumerate(extras):
            button = KeyButton(extra["id"], extra.get("label") or keys.label_for(extra["id"]))
            button.clicked.connect(lambda _=False, k=extra["id"]: self.select(k))
            self.keyboard_extra_grid.addWidget(button, index // self.EXTRA_COLUMNS, index % self.EXTRA_COLUMNS)
            self.key_buttons[extra["id"]] = button
        self.keyboard_extra_title.setVisible(bool(extras))

    def layout_keys(self):
        return {f"{self.device}:{name}" for name, *_ in ui_common.KEYBOARD_LAYOUT}

    def add_device(self):
        taken = {(self.cfg["device"]["vendor"], self.cfg["device"]["product"])}
        taken |= {(d["vendor"], d["product"]) for d in self.cfg.get("devices", [])}
        dialog = dialogs.AddDeviceDialog(self, taken, {d["id"] for d in self.cfg.get("devices", [])})
        if dialog.exec():
            spec = dialog.values()
            self.cfg.setdefault("devices", []).append(spec)
            self.mark_dirty()
            self.set_device(spec["id"])
            self.toast("Keyboard added. Save to start using it.")

    def remove_device(self):
        device = self.device_config()
        if device is None:
            return
        answer = QMessageBox.question(self, "Remove keyboard",
                                      f"Remove {device['name']} and the actions you set on its keys?")
        if answer != QMessageBox.Yes:
            return
        self.cfg["devices"].remove(device)
        for profile in self.cfg["profiles"]:
            for kind in ("bindings", "layer_bindings"):
                profile[kind] = {k: v for k, v in profile[kind].items() if keys.split(k)[0] != device["id"]}
        if keys.split(self.cfg.get("layer_key") or "")[0] == device["id"]:
            self.cfg["layer_key"] = None
            self.refresh_layer_switch()
        self.mark_dirty()
        self.set_device("")
        self.offer_to_remove_access(device)

    def offer_to_remove_access(self, device):
        """The system permission to read this keyboard outlives it in NumpadControl: offer to take it away."""
        try:
            if not devices.has_rule(device["vendor"], device["product"]):
                return
        except ValueError:
            return
        if QMessageBox.question(self, "Take access away?",
                                f"Programs you run are still allowed to read {device['name']}. Take that away too? "
                                "(It asks for your password.)") != QMessageBox.Yes:
            return

        def done(_output, error):
            if error:
                QMessageBox.information(self, "Couldn't do it from here",
                                        f"{error}\n\nRun this in a terminal instead:\n"
                                        f"{devices.manual_remove_command(device['vendor'], device['product'])}")
            else:
                self.toast("Access taken away.")
        ui_common.run_in_background(lambda: devices.remove_rule(device["vendor"], device["product"]), done, self.dispatch)

    def on_grab_toggled(self, on):
        device = self.device_config()
        if device is not None:
            device["grab"] = on
            self.mark_dirty()

    # ---------------------------------------------------------------- model
    @property
    def profile(self):
        return self.cfg["profiles"][self.profile_index]

    def keymap(self):
        return self.profile["layer_bindings" if self.layer else "bindings"]

    def slot_binding(self, key, slot):
        return self.keymap().get(key, {}).get(slot) or ui_common.NONE_BINDING

    @staticmethod
    def slots_for(key):
        return ("tap",) if key in config.TAP_ONLY_KEYS else config.SLOTS

    def mark_dirty(self):
        self.dirty = True
        self.dirty_label.setText("Unsaved changes")
        self.fit_appbar()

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

    def _refresh_undo_buttons(self):
        self.undo_button.setEnabled(bool(self._undo))
        self.redo_button.setEnabled(bool(self._redo))

    # ---------------------------------------------------------------- the numpad
    def refresh_pad(self, only=None):
        """Update the keys' look and labels: all of them, or just `only` (typing changes one key)."""
        layer_key = self.cfg.get("layer_key")
        for key, button in ([(only, self.key_buttons[only])] if only in self.key_buttons else
                            [] if only else self.key_buttons.items()):
            button._set("layer", key == layer_key)
            if key == layer_key:
                text = "Layer key"
            else:
                tap = actions.BY_ID.get(self.slot_binding(key, "tap")["action"], actions.BY_ID["none"])
                extra = sum(actions.is_set(self.slot_binding(key, s)) for s in ("hold", "double"))
                text = "-" if tap.id == "none" else tap.label
                if extra:
                    text = ("" if tap.id == "none" else text + " ") + f"+{extra}"
            if button.compact:
                button._set("bound", text != "-" and key != layer_key)
                tip = f"{button.name.text()}: {text}"
                if button.toolTip() != tip:
                    button.setToolTip(tip)
            elided = button.action.fontMetrics().elidedText(text, Qt.ElideRight, 96)
            if button.action.text() != elided:
                button.action.setText(elided)
            button.set_sticker(stickers.lookup(self.cfg["profiles"], key, index=self.profile_index))
            button.set_icon(None if key == layer_key else
                            action_icons.action_of({s: self.slot_binding(key, s) for s in ("tap", "hold", "double")}))
            button.set_selected(key == self.selected)

    def select(self, key):
        changed = key != self.selected
        self.selected = key
        self.refresh_pad()
        self.build_editor(fade=changed)

    # ---------------------------------------------------------------- the editor
    def build_editor(self, fade=False):
        self._building_editor = True
        try:
            self._fill_editor(fade)
        finally:
            self._building_editor = False

    def _fill_editor(self, fade=False):
        key = self.selected
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 8, 14, 14)
        layout.setSpacing(12)
        device = self.device_config() if keys.split(key)[0] else None
        layout.addWidget(label(f"Key  {keys.display(key, self.cfg)}" + (f" on {device['name']}" if device else ""), "title"))
        context = self.profile["name"] + (" profile" if self.profile_index else " profile · applies everywhere")
        layout.addWidget(label(context + (" · layer" if self.layer else ""), "dim"))

        if key in keys.extra_ids(self.cfg) or key in (e["id"] for e in keys.device_extras(self.cfg, keys.split(key)[0])):
            frame, inner = card()
            inner.addWidget(label("Extra key", "heading"))
            inner.addWidget(label(f"Added in Learn mode (it reports itself as {key}).", "small"))
            row = QHBoxLayout()
            name = QLineEdit(keys.display(key, self.cfg))
            name.setAccessibleName("Key name")
            name.setPlaceholderText("Name shown on the pad")
            name.textEdited.connect(lambda text, k=key: self.rename_extra_key(k, text.strip()))
            row.addWidget(name, 1)
            remove = PushButton("Remove key")
            remove.setObjectName("flat")
            remove.clicked.connect(lambda _=False, k=key: self.remove_extra_key(k))
            row.addWidget(remove)
            inner.addLayout(row)
            layout.addWidget(frame)

        if key == self.cfg.get("layer_key"):
            frame, inner = card()
            inner.addWidget(label("This is your layer key", "heading"))
            inner.addWidget(label("Hold it and press another key to run that key's Layer actions. "
                                  "Change or turn it off in Settings.", "dim", wrap=True))
            layout.addWidget(frame)
        else:
            slots = self.slots_for(key)
            has_extra = any(actions.is_set(self.slot_binding(key, s)) for s in slots if s != "tap")
            layout.addWidget(self._slot_card(key, "tap", has_extra))
            if self.profile_index:
                layout.addWidget(label("Anything left as “(nothing)” here uses the Default profile's action.",
                                       "dim", wrap=True))
            if key == "000":
                layout.addWidget(label("The 000 key sends three 0s at once, so it can't be held or double-tapped.",
                                       "dim", wrap=True))

        more = PushButton("More")
        more.setCheckable(True)
        more.setToolTip("Hold, double tap, turbo and the sticker")
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(12)
        if key != self.cfg.get("layer_key"):
            tap = self.keymap().get(key, {}).get("tap")
            action = actions.BY_ID.get((tap or {}).get("action"), actions.BY_ID["none"])
            if tap and action.id != "none" and not action.confirm:
                frame, inner = card()
                inner.addWidget(label("Turbo", "heading"))
                self._turbo_row(inner, key, tap)
                body_layout.addWidget(frame)
            slots = self.slots_for(key)
            has_extra = any(actions.is_set(self.slot_binding(key, s)) for s in slots if s != "tap")
            for slot in slots:
                if slot != "tap":
                    body_layout.addWidget(self._slot_card(key, slot, has_extra))
        body_layout.addWidget(self._sticker_card(key))
        body.setVisible(False)   # stays closed even when this key already uses one of these
        more.toggled.connect(body.setVisible)
        layout.addWidget(more)
        layout.addWidget(body)
        layout.addStretch()
        old = self.editor_scroll.takeWidget()
        self.editor_scroll.setWidget(page)
        if fade:
            effects.fade_in(page)
        if old is not None:
            old.deleteLater()

    def _sticker_card(self, key):
        """Pick a picture for the key: it shows on the key here and on the key map overlay."""
        frame, inner = card()
        inner.addWidget(label("Sticker", "heading"))
        own = self.profile.get("stickers", {}).get(key, "")
        shown = stickers.lookup(self.cfg["profiles"], key, index=self.profile_index)
        row = QHBoxLayout()
        preview = QLabel()
        preview.setFixedSize(48, 48)
        preview.setAlignment(Qt.AlignCenter)
        pix = sticker_image.pixmap(shown, 44) if shown else None
        if pix:
            preview.setPixmap(pix)
        else:
            preview.setPixmap(icons.pixmap("image", theme.current.get("onSurfaceVariant", "#888888"), 24))
        preview.setAccessibleName("Sticker preview")
        row.addWidget(preview)
        text = ("A picture shown on this key." if not shown else
                "This profile's sticker." if own else "From the Default profile. Choose one to give this profile its own.")
        row.addWidget(label(text, "dim", wrap=True), 1)
        choose = PushButton("Change…" if shown else "Choose image…")
        choose.clicked.connect(lambda _=False, k=key: self.choose_sticker(k))
        row.addWidget(choose)
        if own:
            remove = PushButton("Remove")
            remove.setObjectName("flat")
            remove.clicked.connect(lambda _=False, k=key: self.set_sticker(k, ""))
            row.addWidget(remove)
        inner.addLayout(row)
        return frame

    def choose_sticker(self, key, path=None):
        """Ask for a picture file (or use `path`) and make it this key's sticker. True when it was set."""
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, "Choose a sticker", "", sticker_image.FILTER)
            if not path:
                return False
        try:
            name = sticker_image.make(path)
        except sticker_image.StickerError as e:
            QMessageBox.warning(self, "Sticker", str(e))
            return False
        self.set_sticker(key, name)
        return True

    def apply_sticker_pack(self, path=None, confirm=None):
        """Give this profile's keys the pictures in a sticker pack (a zip, see sticker_packs.py). True when it was applied.

        `confirm(pack, keys, replacing)` says yes or no after showing what will change (the tests pass their own)."""
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, "Choose a sticker pack", "", "Sticker packs (*.zip);;All files (*)")
            if not path:
                return False
        try:
            pack = sticker_packs.read_pack(path)
        except sticker_packs.PackError as e:
            QMessageBox.warning(self, "Sticker pack", f"This pack can't be used: {e}.")
            return False
        here = [key for key in pack.files if key in self.key_buttons]    # the pack may have a key this pad doesn't show
        if not here:
            QMessageBox.warning(self, "Sticker pack", "None of this pack's pictures is for a key on this pad.")
            return False
        replacing = [key for key in here if key in self.profile.get("stickers", {})]
        if not (confirm or self.confirm_sticker_pack)(pack, here, replacing):
            return False
        made, failed = {}, []
        for key in here:
            extension, data = pack.files[key]
            try:
                made[key] = sticker_image.make_from_bytes(data, extension)
            except sticker_image.StickerError as e:
                failed.append(f"key {key}: {e}")
        if not made:
            QMessageBox.warning(self, "Sticker pack", "None of the pictures could be used.\n\n" + "\n".join(failed[:5]))
            return False
        self.begin_key_edit()
        self.profile.setdefault("stickers", {}).update(made)
        self.mark_dirty()
        self.refresh_pad()
        self.build_editor()
        self.toast(f"Applied {len(made)} stickers" + (f" from “{pack.name}”" if pack.name else "")
                   + (f". {len(failed)} picture(s) couldn't be used" if failed else ""))
        return True

    def confirm_sticker_pack(self, pack, keys_here, replacing):
        box = QMessageBox(self)
        box.setWindowTitle("Apply sticker pack")
        box.setText(f"Apply {('“' + pack.name + '”') if pack.name else 'this sticker pack'} to the profile “{self.profile['name']}”?")
        lines = [f"{len(keys_here)} keys get a new picture."]
        if replacing:
            lines.append(f"{len(replacing)} of them already have one, which is replaced.")
        if pack.author:
            lines.append(f"By {pack.author}.")
        if pack.license:
            lines.append(f"License: {pack.license}.")
        lines.append("The pictures stay on this computer, and you can change any key's sticker afterwards.")
        box.setInformativeText("\n".join(lines))
        box.setStandardButtons(QMessageBox.Cancel | QMessageBox.Ok)
        box.button(QMessageBox.Ok).setText("Apply")
        box.setDefaultButton(QMessageBox.Cancel)
        return box.exec() == QMessageBox.Ok

    def set_sticker(self, key, name):
        """Give `key` the sticker `name` in this profile ("" takes it away)."""
        self.begin_key_edit()
        found = self.profile.setdefault("stickers", {})
        if name:
            found[key] = name
        else:
            found.pop(key, None)
        self.mark_dirty()
        self.refresh_pad()
        self.build_editor()

    def _slot_card(self, key, slot, has_extra):
        binding = self.slot_binding(key, slot)
        action = actions.BY_ID.get(binding["action"], actions.BY_ID["none"])
        frame, layout = card()
        layout.addWidget(label(ui_common.SLOT_TITLES[slot], "heading"))
        layout.addWidget(label(ui_common.slot_description(slot, has_extra), "dim", wrap=True))

        layout.addWidget(label("Action", "small"))
        picker = ActionPicker(actions.ACTIONS, actions.ACTIONS.index(action), ui_common.ACTION_NAMES)
        picker.setAccessibleName(f"{ui_common.SLOT_TITLES[slot]} action")
        picker.picked.connect(lambda i: self.on_action_changed(slot, i))
        layout.addWidget(picker)
        hint = None
        if action.repeat and slot == "tap":
            hint = "Repeats while held"
        if action.confirm:
            how = {"tap": "Press once, then again", "hold": "Hold once, then hold again",
                   "double": "Double-tap, then double-tap again"}[slot]
            hint = f"{how} within {actions.CONFIRM_MAX_SECONDS:g} s to confirm"
        if hint:
            layout.addWidget(label(hint, "small"))

        if action.id != "none":
            add_param_widgets(layout, action, binding["params"], self, self.on_param_changed)
            if slot == "hold" and not action.confirm:
                rapid = Switch("Rapid-fire after holding 2 s")
                rapid.setToolTip("Fires once, then keeps firing if you hold 2 more seconds")
                rapid.setChecked(actions.rapid_fire(binding))
                rapid.toggled.connect(lambda on: (self.begin_key_edit(), binding.__setitem__("rapid", on), self.mark_dirty()))
                layout.addWidget(rapid)
            test = PushButton("Test now")
            icons.set_symbol(test, "play_arrow")
            test.clicked.connect(lambda: self.test(slot))
            layout.addWidget(test)
        return frame

    def _turbo_row(self, layout, key, binding):
        """Turbo: keep firing the Press action while the key is held, N times a second."""
        others = any(actions.is_set(self.slot_binding(key, slot)) for slot in ("hold", "double") if slot in self.slots_for(key))
        row = QHBoxLayout()
        turbo = Switch("Turbo: repeat while held")
        turbo.setToolTip("Fires once, then keeps firing as fast as you choose for as long as the key is down")
        rate = SpinBox()
        rate.setRange(1, actions.TURBO_MAX)
        rate.setSuffix(" per second")
        rate.setValue(actions.turbo_rate(binding) or 20)
        rate.setAccessibleName("Turbo rate")
        turbo.setChecked(bool(actions.turbo_rate(binding)))

        def update(*_):
            self.begin_key_edit()
            binding["turbo"] = rate.value() if turbo.isChecked() else 0
            rate.setEnabled(turbo.isChecked())
            self.mark_dirty()
        turbo.toggled.connect(update)
        rate.valueChanged.connect(update)
        rate.setEnabled(turbo.isChecked())
        row.addWidget(turbo)
        row.addWidget(rate)
        row.addStretch()
        layout.addLayout(row)
        if others:
            turbo.setEnabled(False)
            layout.addWidget(label("Turbo needs a key with only a Press action (this key also has Hold or Double tap).",
                                   "small", wrap=True))

    def on_action_changed(self, slot, index):
        action = actions.ACTIONS[index]
        self.begin_key_edit()
        self.keymap().setdefault(self.selected, {})[slot] = ui_common.new_binding(action)
        self.mark_dirty()
        self.refresh_pad()
        QTimer.singleShot(0, self.build_editor)  # not while the dropdown's signal is running

    def on_param_changed(self):
        self.mark_dirty()
        self.refresh_pad(only=self.selected)

    # ---------------------------------------------------------------- profiles & layer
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

    def show_profile_set(self, name):
        """Show `name` on the pad. Unsaved key edits stay in the set they belong to."""
        self._sync_profiles_into_set()
        active = profile_sets.pick(self.cfg.get("sets") or [], name)
        if active["name"] == self.cfg.get("active_set") and self.cfg.get("profiles") is active["profiles"]:
            return False
        profile_sets.set_active(active["name"])
        self.cfg["active_set"] = active["name"]
        self.cfg["profiles"] = active["profiles"]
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
            profile_sets.set_active(name)
            self.cfg["active_set"] = name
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
            self.show_profile_set(other)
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

    def arrange_keys(self):
        """Put the key buttons where the numpad_layout setting says (the key names stay what they are)."""
        placed = ui_common.layout_for(self.cfg)
        for key, *_ in placed:
            self.numpad_grid.removeWidget(self.key_buttons[key])
        for key, row, col, span in placed:
            self.numpad_grid.addWidget(self.key_buttons[key], row, col, span, 1)

    # ---------------------------------------------------------------- settings
    def open_settings(self):
        dialog = dialogs.SettingsDialog(self)
        dialog.exec()
        new = dialog.values()
        if any(self.cfg.get(k) != v for k, v in new.items()):
            look = ("appearance", "accent", "contrast")
            look_changed = any(new[k] != self.cfg.get(k, DEFAULTS_LOOK[k]) for k in look) \
                or new["look"] != config.look_settings(self.cfg)
            self.cfg.update(new)
            self.arrange_keys()
            self.mark_dirty()
            self.refresh_layer_switch()
            self.refresh_pad()
            self.build_editor()
            if look_changed:
                self.preview_look(new)
                if getattr(self, "rewatch_look", None):   # a new theme file or picture to watch (app.py)
                    self.rewatch_look()
        elif getattr(dialog, "previewed", False):
            self.preview_look(self.cfg)   # previewed, then put back as it was: show the look you have again

    def preview_look(self, values):
        """Show an appearance on the whole app now (Settings → Appearance previews every change with this).
        `values`: "appearance", "accent", "contrast" and "look" (config.look_settings), as in the config."""
        from PySide6.QtWidgets import QApplication
        theme.apply(QApplication.instance(), values.get("appearance", "auto"),
                    values.get("accent", tokens.DEFAULT_ACCENT), values.get("contrast", "standard"),
                    config.look_settings(values))

    # ---------------------------------------------------------------- tools
    def open_diagnostics(self):
        tools.DiagnosticsDialog(self).exec()

    def open_welcome(self):
        if self.tour is None:
            welcome.WelcomeDialog(self).exec()

    def save_welcomed(self):
        if not self.dirty:  # remember the tour was seen (with nothing half-edited to write along)
            config.save(self.cfg)

    def showEvent(self, event):
        super().showEvent(event)
        if self.first_run and not self.cfg.get("welcomed"):
            self.first_run = False
            QTimer.singleShot(300, self.open_welcome)

    def open_tester(self):
        if self.tester is None:
            self.tester = tools.KeyTesterDialog(self)
            self.tester.finished.connect(lambda _: setattr(self, "tester", None))
        self.tester.show()
        self.tester.raise_()

    # ---------------------------------------------------------------- service link
    def on_service_message(self, message):
        event = message.get("event")
        if event == "status":
            self.say_given_back(self.last_status.get("extra", {}), message.get("extra", {}))
            self.last_status = message
            self.update_status(message)
            self.fit_appbar()
            self.refresh_devices()
            if self.tour:
                self.tour.refresh_status()
            if self.tester:  # the service (re)started: ask for the raw keys again
                self.tester.start()
        elif event == "raw" and self.tester:
            self.tester.add_raw(message["key"], message["down"], message["t"])
        elif event == "key":
            if self.tester:
                self.tester.add_key(message["key"])
            key_device = keys.split(message["key"])[0]
            if self.learn.isChecked() and key_device == self.device and key_device and message["key"] not in self.key_buttons:
                self.add_extra_key(message["key"], message.get("label"))
                self.toast(f"Added the key “{keys.display(message['key'], self.cfg)}” to the keyboard")
            elif self.learn.isChecked() and message.get("unknown") and not keys.known(message["key"], self.cfg):
                self.add_extra_key(message["key"], message.get("label"))
                self.toast(f"Added the key “{keys.display(message['key'], self.cfg)}” to the pad")
            if key_device and key_device != self.device and key_device in keys.device_ids(self.cfg) \
                    and (self.learn.isChecked() or self.following_keys()):
                self.set_device(key_device)  # pressed on another keyboard: show that one
            elif not key_device and self.device and (self.learn.isChecked() or self.following_keys()):
                self.set_device("")
            if self.tour:
                self.tour.on_key(message["key"])
            button = self.key_buttons.get(message["key"])
            if button:
                button.flash()
            if message["key"] in self.key_buttons and (self.learn.isChecked() or self.following_keys()):
                self.select(message["key"])
        elif event == "detected" and self.on_detected:
            callback, self.on_detected = self.on_detected, None
            callback(message.get("spec"), None)

    def update_status(self, message):
        if not message.get("running"):
            self.status.setText("Service not running")
            self.status.setObjectName("bad")
            self.banner.show()
            if self.learn.isChecked():
                self.learn.setChecked(False)
        else:
            self.banner.hide()
            if message.get("connected"):
                devices = message.get("devices") or ["numpad"]
                self.status.setText(f"{min(devices, key=len)} connected")
                self.status.setObjectName("ok")
            else:
                self.status.setText("Numpad not plugged in")
                self.status.setObjectName("warn")
            self.sync_capture()  # reconnected: turn capture back on if it should be
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def following_keys(self):
        """True while the window is in front and pressed keys select instead of act."""
        return self.follow.isChecked() and self.isActiveWindow() and self.link.connected

    KEYS_HINTS = ("Keys select here: press twice to run", "Keys select here")   # the longest that fits is shown

    def fit_appbar(self):
        """Make the top bar fit the window: the hint gets shorter, then goes, then the FABs shrink to icons. Measured, not
        a fixed width, because the numpad's name, "Unsaved changes" and the text size all change what fits.

        The hint shows while a pressed numpad key selects its key here instead of running (a quick second press runs it):
        from outside, that looks like a numpad that does nothing."""
        row, chip, fabs = self.appbar.layout(), self.keys_chip, (self.settings_button, self.save_button)
        margins = self.centralWidget().layout().contentsMargins()
        room = self.width() - margins.left() - margins.right()
        labelled = {fab: fab.extended_width() for fab in fabs}
        full = row.minimumSize().width() + sum(width - (fab.minimumWidth() or width) for fab, width in labelled.items())
        if not chip.isHidden():
            full -= chip.minimumSizeHint().width() + row.spacing()
        # The bar may shrink to its icon-only size: without this its labels would hold the window open.
        self.appbar.setMinimumWidth(full - sum(width - FAB_HEIGHT for width in labelled.values()))
        for fab in fabs:
            fab.set_collapsed(room < full)
        show = False
        if self.following_keys() and not self.learn.isChecked():
            for hint in self.KEYS_HINTS:
                chip.setText(hint)
                show = full + row.spacing() + chip.minimumSizeHint().width() <= room
                if show:
                    break
        chip.setVisible(show)

    def run_keys_instead(self):
        self.follow.setChecked(False)
        self.toast("Numpad keys run at once now. Tools > Select a key when I press it brings the selecting back")

    def sync_capture(self):
        """Keep the service in step: in Learn mode, or while this window is in front, keys report but don't run."""
        self.fit_appbar()
        learn = self.learn.isChecked()
        self.link.send({"cmd": "capture", "on": learn or self.following_keys() or bool(self.tour and self.tour.wants_capture()),
                        "learn": learn})

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and hasattr(self, "follow"):
            self.sync_capture()

    def on_learn_toggled(self, on):
        if on and not self.link.connected:
            self.toast("Learn mode needs the background service running.")
            self.learn.setChecked(False)
            return
        self.sync_capture()
        if on:
            self.toast("Learn mode: press a key on the numpad")

    def start_service(self):
        ui_common.start_service()
        self.toast("Starting the service…")

    def detect(self, done):
        """Find the numpad: via the service if it runs (it holds the device), else directly."""
        if self.link.connected:
            self.on_detected = done
            self.link.send({"cmd": "detect"})
        else:
            from numpadctl.platform import numpad_input
            ui_common.run_in_background(numpad_input.detect_device, done, self.dispatch)

    # ---------------------------------------------------------------- feedback
    def toast(self, message):
        self.snackbar.show_message(message)

    COPY_LOG_LINES = 200

    def copy_log(self):
        """Tools > Copy the log: the end of the service's log file on the clipboard, to paste into a bug report."""
        lines = logs.tail(self.COPY_LOG_LINES)
        if not lines:
            self.toast("No log yet: the service writes it as it runs")
            return
        QApplication.clipboard().setText("\n".join(lines))
        self.toast(f"Copied the last {len(lines)} lines of the log")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.snackbar.reposition()
        if hasattr(self, "save_button"):
            self.fit_appbar()

    def show_problems(self, problems, ok_message):
        if problems:
            QMessageBox.warning(self, "Problem", "\n".join(problems))
        else:
            self.toast(ok_message)

    def test(self, slot):
        key, binding = self.selected, self.slot_binding(self.selected, slot)
        if actions.BY_ID[binding["action"]].confirm:
            self.toast("Not run from here, to keep your session safe. On the numpad: press once, then again.")
            return
        self.toast(f"Running key {key} ({ui_common.SLOT_TITLES[slot].lower()})…")

        def done(output, error):
            if error:
                QMessageBox.warning(self, f"Key {key} failed", str(error))
            else:
                self.toast(f"Key {key} ran OK" + (f": {output}" if output else ""))
        ui_common.run_in_background(lambda: actions.run(self.cfg, binding), done, self.dispatch)

    # ---------------------------------------------------------------- save / close
    def save(self):
        for profile in self.cfg["profiles"]:
            for kind in ("bindings", "layer_bindings"):
                for key, slots in profile[kind].items():
                    for slot, binding in slots.items():
                        problems = actions.binding_problems(binding, self.cfg)
                        if problems:
                            QMessageBox.warning(self, "Can't save",
                                                f"{profile['name']}: key {key} ({ui_common.SLOT_TITLES[slot]}):\n\n"
                                                + "\n".join(problems))
                            return False
        for profile in self.cfg["profiles"]:  # drop empty slots and keys
            for kind in ("bindings", "layer_bindings"):
                profile[kind] = {key: kept for key, slots in profile[kind].items()
                                 if (kept := {s: b for s, b in slots.items() if actions.is_set(b)})}
        config.save(self.cfg)
        stickers.prune(self.cfg)   # pictures no profile uses any more
        self._saved_cfg = copy.deepcopy(self.cfg)
        self.dirty = False
        self.dirty_label.setText("")
        self.fit_appbar()
        self.toast("Saved. The service picks it up automatically.")
        return True

    def discard_changes(self):
        self.cfg = config.load()
        self._saved_cfg = copy.deepcopy(self.cfg)
        self._undo = self._redo = None
        self._refresh_undo_buttons()
        self.dirty = False
        self.dirty_label.setText("")
        self.fit_appbar()
        self.refresh_profiles()
        self.refresh_layer_switch()
        self.refresh_devices()
        self.set_device(self.device)

    def closeEvent(self, event):
        if self.dirty:
            answer = dialogs.ask_save_changes(self)
            if answer == "cancel" or (answer == "save" and not self.save()):
                event.ignore()
                return
            if answer == "discard":
                self.discard_changes()
        if self.learn.isChecked():
            self.learn.setChecked(False)  # never leave the numpad blocked while hidden
        if self.keep_running:
            event.ignore()
            self.hide()
        else:
            event.accept()
