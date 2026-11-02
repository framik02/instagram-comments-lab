from contextlib import contextmanager
from pathlib import Path

# Firefox-family and Chromium profile locks: a profile open elsewhere cannot be launched twice.
LOCKS = ("parent.lock", "lockfile", "SingletonLock")


class BrowserBusy(RuntimeError):
    pass


def busy(profile):
    for name in LOCKS:
        lock = Path(profile) / name
        if not lock.exists():
            continue
        try:
            with open(lock, "a"):
                pass
        except OSError:
            return True
    return False


@contextmanager
def open_browser(engine, profile):
    profile.mkdir(parents=True, exist_ok=True)
    if engine == "camoufox":
        try:
            from camoufox.sync_api import Camoufox
        except ImportError as exc:
            raise RuntimeError('Installa prima: pip install -e ".[camoufox]" e python -m camoufox fetch') from exc
        with Camoufox(headless=False, persistent_context=True, user_data_dir=str(profile)) as context:
            yield context
    else:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            options = {"channel": "chrome"} if engine == "chrome" else {}
            context = pw.chromium.launch_persistent_context(str(profile), headless=False, **options)
            try:
                yield context
            finally:
                context.close()
