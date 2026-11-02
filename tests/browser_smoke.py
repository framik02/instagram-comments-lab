from tempfile import TemporaryDirectory
from pathlib import Path
from camoufox.sync_api import Camoufox
import time

with TemporaryDirectory(prefix="ig-comments-smoke-") as d:
    profile = str(Path(d) / "profile")
    for first in (True, False):
        print('Opening', first, flush=True)
        with Camoufox(headless=True, persistent_context=True, user_data_dir=profile) as context:
            context.route("**/*", lambda route: route.abort())
            page = context.new_page()
            page.set_content("<html><head><title>Local smoke test</title></head><body>OK</body></html>")
            assert page.title() == "Local smoke test"
            if first:
                context.route('https://example.com/smoke', lambda route: route.fulfill(status=200, headers={'content-type':'text/html', 'set-cookie':'synthetic_test=ok; Max-Age=86400; Path=/; Secure; SameSite=Lax'}, body='<title>Local fixture</title>'))
                page.goto('https://example.com/smoke')
                print('Cookies immediately:', len(context.cookies()), flush=True)
                assert any(c['name']=='synthetic_test' for c in context.cookies())
                page.wait_for_timeout(2000)
            else:
                print('Cookies after reopening:', len(context.cookies()), flush=True)
                assert any(c["name"] == "synthetic_test" and c["value"] == "ok" for c in context.cookies())
        print('Closed', first, flush=True)
print("PASS: Camoufox launches, Playwright works, persistent cookie survives reopening. No Instagram access.")
