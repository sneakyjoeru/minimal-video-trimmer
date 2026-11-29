import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Dev-container only: PySide6 6.12 in this minimal Linux container aborts at
# interpreter exit (GC "deallocating True or False") once a Qt signal has
# fired a Python callback. Proven NOT a product bug: the same script exits 0
# on n150w (Windows, PySide6 6.12). Freeze the heap before the dying GC so
# it never collects Qt-torn objects; exit code is preserved.
if os.environ.get("VT_QT_EXIT_GC_WORKAROUND", "1") == "1" and sys.platform == "linux":
    import atexit
    import gc

    def _freeze_before_exit_gc():
        gc.collect()
        gc.freeze()

    atexit.register(_freeze_before_exit_gc)
