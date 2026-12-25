from app.core.diagnostics import trace_function
# Sync API, not async — the async API launches Chromium via
# asyncio.create_subprocess_exec on whatever event loop is currently running,
# which fails with NotImplementedError under uvicorn's default Windows loop
# (uvicorn forces WindowsSelectorEventLoopPolicy, which has no subprocess
# transport; only WindowsProactorEventLoopPolicy supports it). The sync API
# manages its browser process through Playwright's own driver connection
# instead, so it's unaffected by the calling loop's policy — callers must
# invoke this via asyncio.to_thread(), never awaited directly.
import concurrent.futures
import logging
import queue
import re
import threading

from playwright.sync_api import sync_playwright

from app.utils.net import assert_url_allowed

logger = logging.getLogger("app.services.pdf_render")


def _guard_request(route):
    """
    SSRF guard for sub-resource loads. The HTML rendered here is built from
    OCR'd answer text / AI output / user input, so an <img src>, <iframe> or
    fetch() inside it must not be allowed to reach 169.254.169.254 (cloud
    metadata) or an internal service. data: URIs and the about:blank main
    document are always fine; every http(s) URL must clear the same
    public-IP / allow-list check as safe_get(); anything else is aborted.
    """
    url = route.request.url
    if url.startswith("data:") or url == "about:blank":
        route.continue_()
        return
    if url.startswith(("http://", "https://")):
        try:
            assert_url_allowed(url)
        except Exception as exc:
            logger.warning("pdf_render: blocked sub-resource %s (%s)", url, exc)
            route.abort()
            return
        route.continue_()
        return
    logger.warning("pdf_render: blocked non-http sub-resource %s", url)
    route.abort()


# Self-contained HTML (inline styles, data: images) is complete at the "load" event; waiting for
# "networkidle" adds at least half a second of enforced silence (about 1-2 s per PDF in practice).
# Anything that can still fetch or run code after load keeps the full network-idle wait.
_LIVE_CONTENT = re.compile(r'<script|<link\b|<iframe|<object|<embed|@import|(?:src|href)\s*=\s*[\x22\x27]?\s*(?:https?:)?//|url\(\s*[\x22\x27]?\s*(?:https?:)?//', re.I)


def _wait_mode(html_content):
    return "networkidle" if _LIVE_CONTENT.search(html_content or "") else "load"


def _render_page(browser, html_content, footer_template):
    # A fresh browser context per PDF: no cookies, storage or pages carry over between documents.
    context = browser.new_context()
    try:
        page = context.new_page()
        page.route("**/*", _guard_request)
        page.set_content(html_content, wait_until=_wait_mode(html_content))
        options = {}
        if footer_template:                       # e.g. page numbers; callers that pass nothing render as before
            options = {"display_header_footer": True, "header_template": "<span></span>",
                       "footer_template": footer_template}
        return page.pdf(
            format="A4",
            print_background=True,
            margin={"top": "15mm", "right": "15mm", "bottom": "15mm", "left": "15mm"},
            **options,
        )
    finally:
        context.close()


class _WarmRenderer:
    """Keeps Chromium running between PDFs instead of starting Playwright and a browser for every document.

    Sync Playwright objects belong to the thread that created them, so each worker thread owns its own
    Playwright and browser and takes jobs from a queue. A browser idle for IDLE_SECONDS is closed; a failed
    browser is discarded and relaunched for the next job.
    """
    WORKERS = 2
    IDLE_SECONDS = 600
    TIMEOUT_SECONDS = 180

    def __init__(self):
        self.jobs = queue.Queue()
        self.lock = threading.Lock()
        self.threads = []

    def _work(self):
        playwright = browser = None
        while True:
            try:
                job = self.jobs.get(timeout=self.IDLE_SECONDS)
            except queue.Empty:
                job = None
            if job is None:                               # idle: release Chromium until the next PDF
                for close in (lambda: browser and browser.close(), lambda: playwright and playwright.stop()):
                    try:
                        close()
                    except Exception:
                        pass
                playwright = browser = None
                continue
            html_content, footer_template, result = job
            if result.set_running_or_notify_cancel() is False:
                continue
            try:
                if browser is None or not browser.is_connected():
                    if playwright is None:
                        playwright = sync_playwright().start()
                    browser = playwright.chromium.launch()
                result.set_result(_render_page(browser, html_content, footer_template))
            except Exception as exc:
                result.set_exception(exc)
                try:
                    browser and browser.close()
                except Exception:
                    pass
                browser = None

    def render(self, html_content, footer_template):
        with self.lock:
            self.threads = [t for t in self.threads if t.is_alive()]
            while len(self.threads) < self.WORKERS:
                thread = threading.Thread(target=self._work, name="pdf-renderer", daemon=True)
                thread.start()
                self.threads.append(thread)
        result = concurrent.futures.Future()
        self.jobs.put((html_content, footer_template, result))
        return result.result(timeout=self.TIMEOUT_SECONDS)


_renderer = _WarmRenderer()


def _render_once(html_content, footer_template):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            return _render_page(browser, html_content, footer_template)
        finally:
            browser.close()


@trace_function('report.pdf_render')
def render_html_to_pdf(html_content: str, footer_template: str = None) -> bytes:
    try:
        try:
            return _renderer.render(html_content, footer_template)
        except Exception as warm_error:               # fall back to a one-off browser, as before
            logger.warning("pdf_render: warm browser failed (%s); using a one-off browser", warm_error)
            return _render_once(html_content, footer_template)
    except Exception as e:
        raise RuntimeError(f"PDF rendering failed: {e}") from e
