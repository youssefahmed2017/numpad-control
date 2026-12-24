import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


from numpadctl import daemon

# Shrink the timings so the tests run fast.
FAST = dict(ZERO_BURST_WINDOW=0.02, HOLD_TIME=0.1, DOUBLE_TAP_TIME=0.08,
            REPEAT_DELAY=0.1, REPEAT_INTERVAL=0.03, RAPID_DELAY=0.2)


def b(action, **params):
    return {"action": action, "params": params}


def make_cfg(bindings, layer_bindings=None, layer_key=None, profiles=()):
    cfg = {"device": {"vendor": "c0f4", "product": "05f5"}, "grab": True,
           "feedback": True, "layer_key": layer_key, "obs": {},
           "profiles": [{"name": "Default", "match": "", "bindings": bindings,
                         "layer_bindings": layer_bindings or {}}, *profiles]}
    return cfg


class DaemonTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.patches = [mock.patch.object(daemon, k, v) for k, v in FAST.items()]
        self.patches.append(mock.patch.object(daemon.Daemon, "reload_if_changed", lambda self: None))
        for p in self.patches:
            p.start()
        self.fired = []
        self.d = daemon.Daemon(run_action=lambda key, binding, slot: self.fired.append(binding["action"]))

    def tearDown(self):
        self.d.reset()
        for p in self.patches:
            p.stop()

    async def tap(self, key, hold=0.0):
        self.d.on_key(key, True)
        await asyncio.sleep(hold)
        self.d.on_key(key, False)

    async def test_tap_fires_immediately(self):
        self.d.cfg = make_cfg({"5": {"tap": b("media_play_pause")}})
        self.d.on_key("5", True)
        self.assertEqual(self.fired, ["media_play_pause"])
        self.d.on_key("5", False)

    async def test_hold_vs_tap(self):
        self.d.cfg = make_cfg({"5": {"tap": b("obs_start_recording"), "hold": b("obs_stop_recording")}})
        await self.tap("5", hold=0.02)
        self.assertEqual(self.fired, ["obs_start_recording"])
        await self.tap("5", hold=0.2)
        self.assertEqual(self.fired, ["obs_start_recording", "obs_stop_recording"])

    async def test_double_tap(self):
        self.d.cfg = make_cfg({"5": {"tap": b("media_next"), "double": b("media_previous")}})
        await self.tap("5")
        await asyncio.sleep(0.02)
        await self.tap("5")
        await asyncio.sleep(0.15)
        self.assertEqual(self.fired, ["media_previous"])
        await self.tap("5")
        await asyncio.sleep(0.15)
        self.assertEqual(self.fired, ["media_previous", "media_next"])

    async def test_repeat_while_held(self):
        self.d.cfg = make_cfg({"-": {"tap": b("volume_down")}})
        await self.tap("-", hold=0.25)
        count = len(self.fired)
        self.assertGreaterEqual(count, 4)  # 1 + repeats every 0.03s after 0.1s
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.fired), count, "must stop repeating on release")

    async def test_turbo_repeats_any_safe_action_while_held(self):
        with mock.patch.object(daemon, "TURBO_DELAY", 0.05):
            self.d.cfg = make_cfg({"5": {"tap": {**b("media_play_pause"), "turbo": 60}}})
            await self.tap("5", hold=0.4)
            count = len(self.fired)
            self.assertGreaterEqual(count, 8, "about 60 a second after the short delay")
            await asyncio.sleep(0.1)
            self.assertEqual(len(self.fired), count, "must stop on release")

    async def test_turbo_off_or_not_a_number_is_a_normal_press(self):
        for turbo in (0, None, "fast"):
            self.fired.clear()
            self.d.cfg = make_cfg({"5": {"tap": {**b("media_play_pause"), "turbo": turbo}}})
            await self.tap("5", hold=0.3)
            self.assertEqual(self.fired, ["media_play_pause"], f"turbo={turbo!r}")

    async def test_turbo_never_repeats_an_action_that_needs_confirming(self):
        self.d.cfg = make_cfg({"5": {"tap": {**b("shutdown"), "turbo": 60}}})
        await self.tap("5", hold=0.4)
        self.assertEqual(len(self.fired), 1)

    async def test_turbo_does_not_apply_to_a_hold_action(self):
        self.d.cfg = make_cfg({"5": {"hold": {**b("media_play_pause"), "turbo": 60}}})
        await self.tap("5", hold=0.15)
        self.assertEqual(self.fired, ["media_play_pause"], "fired once by the hold, no turbo")

    async def test_non_repeating_action_fires_once(self):
        self.d.cfg = make_cfg({"5": {"tap": b("media_play_pause")}})
        await self.tap("5", hold=0.25)
        self.assertEqual(self.fired, ["media_play_pause"])

    async def hold(self, binding, seconds):
        self.d.cfg = make_cfg({"5": {"hold": binding}})
        await self.tap("5", hold=seconds)
        count = len(self.fired)
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.fired), count, "must stop when the key is let go")
        return count

    async def test_hold_fires_once_before_the_rapid_delay(self):
        # hold time 0.1 + rapid delay 0.2: held 0.25 s is past the hold but before rapid-fire
        self.assertEqual(await self.hold(b("volume_down"), 0.25), 1)

    async def test_hold_rapid_fires_after_the_delay_for_safe_actions(self):
        self.assertGreaterEqual(await self.hold(b("volume_down"), 0.5), 4)

    async def test_rapid_fire_switched_off(self):
        self.assertEqual(await self.hold(dict(b("volume_down"), rapid=False), 0.5), 1)

    async def test_unsafe_actions_fire_once_unless_switched_on(self):
        self.assertEqual(await self.hold(b("open_browser"), 0.5), 1)
        self.fired.clear()
        self.assertGreaterEqual(await self.hold(dict(b("open_browser"), rapid=True), 0.5), 4)

    async def test_confirm_actions_never_rapid_fire(self):
        self.assertEqual(await self.hold(dict(b("shutdown"), rapid=True), 0.5), 1)

    async def test_slow_actions_do_not_pile_up(self):
        import concurrent.futures
        still_running = concurrent.futures.Future()  # never finishes, like a long macro
        calls = []
        self.d.run_action = lambda key, binding, slot: calls.append(slot) or still_running
        await self.hold(dict(b("macro", steps=[]), rapid=True), 0.5)
        self.assertEqual(calls, ["hold", "hold"], "the first run, then one rapid-fire run that never ends")

    async def test_000_burst_and_single_zero(self):
        self.d.cfg = make_cfg({"0": {"tap": b("media_stop")}, "000": {"tap": b("open_browser")}})
        for _ in range(3):
            self.d.on_key("0", True)
            self.d.on_key("0", False)
        await asyncio.sleep(0.05)
        self.assertEqual(self.fired, ["open_browser"])
        await self.tap("0")
        await asyncio.sleep(0.05)
        self.assertEqual(self.fired, ["open_browser", "media_stop"])

    async def test_zero_can_be_held(self):
        self.d.cfg = make_cfg({"0": {"tap": b("media_stop"), "hold": b("lock_screen")}})
        await self.tap("0", hold=0.2)
        await asyncio.sleep(0.05)
        self.assertEqual(self.fired, ["lock_screen"])

    async def test_layer_key(self):
        self.d.cfg = make_cfg({"5": {"tap": b("media_next")}},
                              layer_bindings={"5": {"tap": b("media_previous")}},
                              layer_key="Enter")
        await self.tap("5")
        self.d.on_key("Enter", True)
        await self.tap("5")
        self.d.on_key("Enter", False)
        await self.tap("5")
        self.assertEqual(self.fired, ["media_next", "media_previous", "media_next"])

    async def test_profile_overrides_and_falls_back(self):
        obs_profile = {"name": "OBS", "match": "com.obsproject.Studio",
                       "bindings": {"5": {"tap": b("obs_toggle_recording")}}, "layer_bindings": {}}
        self.d.cfg = make_cfg({"5": {"tap": b("media_play_pause")}, "6": {"tap": b("media_next")}},
                              profiles=[obs_profile])
        with mock.patch.object(daemon, "active_window_class", return_value="com.obsproject.Studio"):
            await self.tap("5")
            await self.tap("6")
        with mock.patch.object(daemon, "active_window_class", return_value="firefox"):
            await self.tap("5")
        self.assertEqual(self.fired, ["obs_toggle_recording", "media_next", "media_play_pause"])

    async def test_capture_mode_runs_nothing_but_reports_keys(self):
        self.d.cfg = make_cfg({"5": {"tap": b("media_play_pause")}})
        writer = mock.Mock()
        self.d.clients.add(writer)
        self.d.capturing.add(writer)
        await self.tap("5")
        self.assertEqual(self.fired, [])
        self.assertIn(b'"key": "5"', writer.write.call_args_list[-1].args[0])


    async def test_following_clients_hold_the_keys_without_learning_new_ones(self):
        writer = mock.Mock()
        self.d.capturing.add(writer)
        self.d.following.add(writer)
        self.assertFalse(self.d.learning())
        self.assertFalse(self.d.double_zero_wanted())
        self.d.following.discard(writer)
        self.assertTrue(self.d.learning())

    async def test_daemon_passes_the_slot_that_fired(self):
        slots = []
        self.d.run_action = lambda key, binding, slot: slots.append(slot)
        self.d.cfg = make_cfg({"5": {"tap": b("media_next"), "hold": b("shutdown"),
                                     "double": b("reboot")}})
        await self.tap("5", hold=0.2)            # hold
        await self.tap("5")                       # double tap
        await asyncio.sleep(0.02)
        await self.tap("5")
        await asyncio.sleep(0.15)
        self.assertEqual(slots, ["hold", "double"])


class SocketTest(unittest.IsolatedAsyncioTestCase):
    """Window <-> service messages, over the Linux Unix socket."""
    transport = "unix"

    async def asyncSetUp(self):
        import os
        import tempfile
        from pathlib import Path
        from numpadctl.platform import ipc, paths
        self.tmp = tempfile.TemporaryDirectory()
        self.path_patch = mock.patch.object(paths, "runtime_dir", lambda: Path(self.tmp.name))
        self.path_patch.start()
        self.env_patch = mock.patch.dict(os.environ, {"NUMPADCTL_IPC": self.transport})
        self.env_patch.start()
        self.reload_patch = mock.patch.object(daemon.Daemon, "reload_if_changed", lambda self: None)
        self.reload_patch.start()
        self.fired = []
        self.d = daemon.Daemon(run_action=lambda key, binding, slot: self.fired.append(binding["action"]))
        self.d.cfg = make_cfg({"5": {"tap": b("media_play_pause")}})
        await self.d.serve()
        self.reader, self.writer = await asyncio.open_connection(sock=ipc.connect())

    async def asyncTearDown(self):
        self.writer.close()
        self.path_patch.stop()
        self.env_patch.stop()
        self.reload_patch.stop()
        self.tmp.cleanup()

    async def message(self):
        import json
        return json.loads(await asyncio.wait_for(self.reader.readline(), 10))

    async def send(self, message):
        import json
        self.writer.write((json.dumps(message) + "\n").encode())
        await self.writer.drain()
        await asyncio.sleep(0.02)

    async def test_status_then_key_events(self):
        self.assertEqual(await self.message(), {"event": "status", "connected": False, "devices": [], "paused_for": None, "hook_off_for": None, "extra": {}})
        self.d.key_event("5", True)
        self.d.key_event("5", False)
        self.assertEqual(await self.message(), {"event": "key", "key": "5", "label": "5", "unknown": False})
        self.assertEqual(self.fired, ["media_play_pause"])

    async def test_garbage_is_ignored_and_the_connection_keeps_working(self):
        await self.message()
        for junk in (b"[]\n", b"123\n", b'"text"\n', b"null\n", b"\xff\xfe\n", b"[" * 30000 + b"\n"):
            self.writer.write(junk)
        await self.send({"cmd": "status"})
        self.assertEqual((await self.message())["event"], "status")

    async def test_too_many_clients_are_hung_up_on_and_room_comes_back(self):
        from numpadctl.platform import ipc
        await self.message()  # the client from setUp counts as one
        with mock.patch.object(ipc, "MAX_CLIENTS", 3):
            kept = [await asyncio.open_connection(sock=ipc.connect()) for _ in range(2)]
            for reader, _ in kept:
                self.assertEqual(json.loads(await asyncio.wait_for(reader.readline(), 2))["event"], "status")
            extra_reader, extra_writer = await asyncio.open_connection(sock=ipc.connect())
            try:
                self.assertEqual(await asyncio.wait_for(extra_reader.read(), 2), b"", "the fourth got nothing")
            except ConnectionResetError:
                pass  # also how being hung up on looks
            extra_writer.close()
            kept[0][1].close()
            await asyncio.sleep(0.1)
            again_reader, again_writer = await asyncio.open_connection(sock=ipc.connect())
            self.assertEqual(json.loads(await asyncio.wait_for(again_reader.readline(), 2))["event"], "status")
            for _, writer in (kept[1], (None, again_writer)):
                writer.close()

    async def test_a_huge_line_hangs_up_that_client_only(self):
        from numpadctl.platform import ipc
        await self.message()
        self.writer.write(b"A" * 5_000_000)
        try:
            await asyncio.wait_for(self.writer.drain(), 2)
        except (ConnectionError, asyncio.TimeoutError):
            pass
        try:
            self.assertEqual(await asyncio.wait_for(self.reader.read(), 2), b"", "the service hung up")
        except ConnectionResetError:
            pass  # also how a hang-up with unread data looks
        reader, writer = await asyncio.open_connection(sock=ipc.connect())  # everyone else is fine
        self.assertEqual(json.loads(await asyncio.wait_for(reader.readline(), 2))["event"], "status")
        writer.close()

    async def test_learn_mode_blocks_actions_until_turned_off(self):
        await self.message()
        await self.send({"cmd": "capture", "on": True})
        self.d.key_event("5", True)
        self.d.key_event("5", False)
        self.assertEqual(self.fired, [])
        await self.send({"cmd": "capture", "on": False})
        self.d.key_event("5", True)
        self.d.key_event("5", False)
        self.assertEqual(self.fired, ["media_play_pause"])

    async def test_capture_ends_when_window_disconnects(self):
        await self.message()
        await self.send({"cmd": "capture", "on": True})
        self.writer.close()
        await asyncio.sleep(0.05)
        self.d.key_event("5", True)
        self.assertEqual(self.fired, ["media_play_pause"])

    async def test_raw_feed_shows_every_event_only_while_asked(self):
        class Fake:
            def __init__(self, items):
                self.items = items

            async def events(self):
                for item in self.items:
                    yield item
        await self.message()
        await self.send({"cmd": "raw", "on": True})
        await self.d.read(Fake([("0", True), ("0", False)]))
        first, second = await self.message(), await self.message()
        self.assertEqual((first["event"], first["key"], first["down"]), ("raw", "0", True))
        self.assertFalse(second["down"])
        await self.send({"cmd": "raw", "on": False})
        self.assertEqual(self.d.raw_clients, set())

    async def test_detect_uses_next_key_on_our_device(self):
        await self.message()
        self.d.numpad = SimpleNamespace(spec={"vendor": "c0f4", "product": "05f5", "name": "Usb KeyBoard"})
        with mock.patch.object(daemon.numpad_input, "detect_device", return_value=None):
            await self.send({"cmd": "detect"})
            self.d.key_event("7", True)
            self.assertEqual(self.fired, [], "the detect press must not run an action")
            await self.message()  # the key event
            self.assertEqual(await self.message(), {"event": "detected", "spec": {
                "vendor": "c0f4", "product": "05f5", "name": "Usb KeyBoard"}})


class SocketOverTCPTest(SocketTest):
    """The same messages over the localhost connection Windows will use."""
    transport = "tcp"

    async def test_wrong_key_is_rejected(self):
        import json
        from numpadctl.platform import ipc
        await self.message()  # the real client got its status
        info = json.loads(ipc._tcp_info_path().read_text())
        reader, writer = await asyncio.open_connection("127.0.0.1", info["port"])
        writer.write(b"not-the-key\n")
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"", "connection closed, nothing sent")
        writer.close()


class SettingsFileTest(unittest.TestCase):
    """A mistake in config.json must not stop the service: the last good settings stay, and it says where the mistake is."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"
        self.said = []
        for patch in (mock.patch.object(daemon.config, "CONFIG_PATH", self.path),
                      mock.patch.object(daemon.actions, "notify", lambda title, text: self.said.append(text))):
            patch.start()
            self.addCleanup(patch.stop)
        self.stamp = 1_000_000_000

    def write(self, text):
        self.path.write_text(text)
        self.stamp += 10
        os.utime(self.path, (self.stamp, self.stamp))

    def test_a_mistake_while_running_keeps_the_settings_that_worked(self):
        self.write('{"layer_key": "."}')
        d = daemon.Daemon(run_action=lambda *a: None)
        self.write('{"layer_key": ".",}')
        d.reload_if_changed()
        d.reload_if_changed()
        self.assertEqual(d.cfg["layer_key"], ".")
        self.assertEqual(len(self.said), 1, "said once, not at every check")
        self.assertIn("line 1", self.said[0])
        self.write('{"layer_key": "/"}')
        d.reload_if_changed()
        self.assertEqual(d.cfg["layer_key"], "/", "picked up once it is fixed")

    def test_starting_with_a_mistake_waits_for_the_fix(self):
        self.write("{")
        d = daemon.Daemon(run_action=lambda *a: None)
        self.assertFalse(d.cfg["grab"])
        self.assertEqual(len(self.said), 1)
        self.write('{"layer_key": "/"}')
        d.reload_if_changed()
        self.assertEqual(d.cfg["layer_key"], "/")


class WaitingMacroTest(unittest.TestCase):
    def test_four_waiting_macros_do_not_hold_up_the_next_key(self):
        go, ran = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def run(cfg, binding, trigger):
            ran.set() if binding["action"] == "next" else go.wait(10)
        with mock.patch.object(daemon.actions, "run", run), mock.patch.dict(daemon.actions.BY_ID, {"next": mock.Mock()}):
            d = daemon.Daemon()
            waiting = [d.run_action("1", b("wait"), "tap") for _ in range(4)]
            d.run_action("2", b("next"), "tap")
            self.assertTrue(ran.wait(5))
            go.set()
            for job in waiting:
                job.result(5)


if __name__ == "__main__":
    unittest.main()
