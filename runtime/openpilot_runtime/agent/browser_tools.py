"""One isolated Edge session per manual task. Only explicit tab handles cross the API."""

from concurrent.futures import Future
from contextlib import suppress
from queue import Empty, Queue
from threading import Lock, Thread
from urllib.parse import parse_qsl, urlsplit

from ..windows_uia import DesktopError
from .catalog import edge_path
from .workspace import MAX_FILE, PAGE, TEXT, page, reject


def _https(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
                and parsed.password is None and "\\" not in url and not any(ord(ch) < 32 for ch in url))
    except ValueError:
        return False


def allowed_address(url):
    if not _https(url):
        return False
    parts = urlsplit(url)
    sensitive = {"key", "api_key", "apikey", "token", "access_token", "password", "signature", "secret", "code"}
    return not any(key.lower() in sensitive for value in (parts.query, parts.fragment)
                   for key, _ in parse_qsl(value, keep_blank_values=True))


def _public_url(url):
    if url == "about:blank":
        return url
    if not _https(url):
        return "[redacted]"
    return urlsplit(url)._replace(query="", fragment="").geturl()


class BrowserTools:
    """Playwright sync objects stay on their creating thread until disposal."""

    def __init__(self):
        self._lock = Lock()
        self._jobs = Queue()
        self._thread = None
        self._closed = False
        self._next_id = 0

    def execute(self, task_id, tool, args, files):
        result = Future()
        with self._lock:
            if self._closed:
                reject("AGENT_STOPPING")
            if self._thread is None or not self._thread.is_alive():
                self._thread = Thread(target=self._serve, daemon=True, name="agent-browser")
                self._thread.start()
            self._jobs.put((task_id, tool, args, files, result))
        return result.result()

    def close(self):
        with self._lock:
            self._closed = True
            self._jobs.put(None)

    def _serve(self):
        driver = browser = None
        sessions = {}
        while True:
            try:
                job = self._jobs.get(timeout=600)
            except Empty:
                job = None
            if job is None:
                if browser:
                    with suppress(Exception):
                        browser.close()
                if driver:
                    with suppress(Exception):
                        driver.stop()
                browser = driver = None
                sessions.clear()
                if self._closed and self._jobs.empty():
                    return
                continue
            task_id, tool, args, files, result = job
            try:
                files.guard()
                if tool == "browser.tabs.open" and task_id not in sessions:
                    if not driver:
                        from playwright.sync_api import sync_playwright
                        driver = sync_playwright().start()
                    if not browser or not browser.is_connected():
                        browser = driver.chromium.launch(executable_path=str(edge_path()), headless=True,
                                                         chromium_sandbox=True, timeout=6000)
                        sessions.clear()
                    if len(sessions) >= 8:
                        reject("BROWSER_SESSION_LIMIT")
                    sessions[task_id] = Session(browser)
                if task_id not in sessions:
                    if tool == "browser.tabs.list":
                        result.set_result({"tabs": []})
                        continue
                    reject("BROWSER_SESSION_EXPIRED")
                session = sessions[task_id]
                files.guard()
                if tool == "browser.tabs.open":
                    self._next_id += 1
                    value = session.open(self._next_id)
                else:
                    value = session.call(tool, args, files)
                if not session.tabs:
                    sessions.pop(task_id).context.close()
                result.set_result(value)
            except DesktopError as error:
                result.set_exception(error)
            except Exception:
                uncertain = tool in ("browser.click", "browser.fill", "browser.select", "browser.scroll",
                                     "browser.navigate", "browser.tabs.close", "browser.tabs.open", "browser.download")
                result.set_exception(DesktopError("BROWSER_REQUEST_FAILED", 409, "Browser operation failed.",
                                                  uncertain=uncertain))


class Session:
    def __init__(self, browser):
        self.context = browser.new_context(accept_downloads=True, service_workers="block")
        self.context.set_default_timeout(4000)
        self.context.route("**/*", lambda route: route.continue_() if _https(route.request.url) else route.abort())
        self.tabs = {}
        self.selected = None

    def open(self, tab):
        if len(self.tabs) >= 16:
            reject("BROWSER_TAB_LIMIT")
        current = self.context.new_page()
        current.on("popup", lambda popup: popup.close())
        self.tabs[tab] = current
        self.selected = tab
        return {"tab": tab}

    def call(self, tool, args, files):
        self.tabs = {key: tab for key, tab in self.tabs.items() if not tab.is_closed()}
        if tool == "browser.tabs.list":
            return {"tabs": [{"tab": key, "selected": self.selected == key, "url": _public_url(tab.url), "title": tab.title()}
                             for key, tab in self.tabs.items()]}
        key = args["tab"]
        if key not in self.tabs:
            reject("BROWSER_TAB_EXPIRED")
        tab = self.tabs[key]
        if tool == "browser.tabs.close":
            tab.close()
            del self.tabs[key]
            if self.selected == key:
                self.selected = next(iter(self.tabs), None)
            return {"closed": key}
        if tool == "browser.tabs.select":
            tab.bring_to_front()
            self.selected = key
            return {"tab": key, "url": _public_url(tab.url), "title": tab.title()}
        if key != self.selected:
            reject("BROWSER_TAB_NOT_SELECTED")
        if tool == "browser.navigate":
            if not allowed_address(args["url"]):
                reject("BROWSER_URL_INVALID")
            tab.goto(args["url"], wait_until="domcontentloaded")
            return {"title": tab.title(), "url": _public_url(tab.url)}
        if tool == "browser.screenshot":
            return files.publish(args["destination"], tab.screenshot(), {".png"})
        if tool == "browser.scroll":
            y = tab.evaluate("(delta) => { window.scrollBy({top: delta, behavior: 'instant'}); return Math.round(window.scrollY) }",
                             args["delta"])
            return {"y": max(y, 0)}
        if tool in ("browser.inspect", "browser.links"):
            if tool == "browser.links":
                items = tab.locator("a[href]").evaluate_all(
                    "(nodes,n) => nodes.slice(0,n).map(a=>a.href.slice(0,2048))", PAGE + 1)
                items = [_public_url(url) for url in items]
            else:
                items = tab.locator("button,a,input,select,textarea,[role=button]").evaluate_all(
                    """(nodes,n) => nodes.slice(0,n).map(e =>
                        [e.tagName, e.id, e.getAttribute('aria-label'), e.innerText].filter(Boolean).join(' ').slice(0,512))""",
                    PAGE + 1)
            return page(items)
        element = tab.locator("css=" + args["selector"])
        if tool == "browser.wait":
            element.wait_for(state="visible")
            return {"visible": element.is_visible()}
        if tool == "browser.extract":
            if not element.is_visible():
                reject("BROWSER_ELEMENT_HIDDEN")
            value = element.evaluate("e => e.innerText.slice(0,16385)")
            return {"text": value[:16384], "truncated": len(value) > 16384}
        if tool == "browser.click":
            element.click()
            return {"url": _public_url(tab.url)}
        if tool == "browser.fill":
            field = element.element_handle()
            if not field.evaluate("e => e.tagName === 'TEXTAREA' || (e.tagName === 'INPUT' && ['text','search','email','tel','url'].includes(e.type))"):
                reject("BROWSER_FIELD_UNSUPPORTED")
            files.guard()
            field.fill(args["text"])
            return {"matches": field.input_value() == args["text"]}
        if tool == "browser.select":
            element.select_option(value=args["value"])
            return {"selected": element.input_value()}
        if tool == "browser.download":
            with tab.expect_download() as download:
                element.click()
            path = download.value.path()
            if path.stat().st_size > MAX_FILE:
                reject("WORKSPACE_FILE_TOO_LARGE")
            return files.publish(args["destination"], path.read_bytes(), TEXT | {".pdf", ".png", ".jpg", ".jpeg"})
        reject("TOOL_UNAVAILABLE")
