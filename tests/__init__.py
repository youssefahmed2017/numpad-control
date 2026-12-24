# Python 3.15 makes concurrent.futures.ThreadPoolExecutor a lazy import, and importing PySide6 first breaks the
# lazy lookup ("'lazy_import' object is not callable" from asyncio.to_thread). The tests import Qt (test_action_icons)
# before the daemon tests, so resolve it here, before any test module loads Qt. The service itself never imports Qt.
from concurrent.futures import ThreadPoolExecutor  # noqa: F401
