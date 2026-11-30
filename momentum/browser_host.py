"""The always-on browser: a Chromium of the tool's own, with the Momentum Bridge extension, that keeps a Momentum tab open.

The person signs in to Momentum in this browser themselves, two-step code included (on a PC in its window; on a cloud
server through the Autopilot page, which shows this browser's screen and passes clicks and typing to it). The tool
never types or stores the Momentum password. While the session lasts, Autopilot's report reads keep it in use; the
browser is restarted if it closes or crashes, and the Momentum session cookies are carried over a restart."""
import json
import os
import queue
import re
import shlex
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from .bridge import get_bridge

HOME_PATH = "/acrm/servlet/general?cmd=home"
REPORT_TAB = re.compile(r"displayprompts|customreportresults")
# A question from Momentum asking whether to keep the session going is answered Yes; every other question No.
# (A browser run by automation otherwise answers every question No, which would end the session.)
STAY = re.compile(r"(stay|remain|keep(?: me| you)?)\s+(signed|logged)\s*in|continue (your |the |my )?(session|working)|extend (your |the |my )?session|still there|are you there"
                  r"|still working|keep (your |the )?session", re.I)
LEAVE = re.compile(r"(log|sign) ?(me )?(out|off)\b.*\?|are you sure you want to (log|sign)", re.I)
# Momentum's own "your session is about to expire" box in the page: its keep-going button is clicked.
KEEP_SESSION_JS = r"""() => {
  const stay = /^(continue|ok|yes|stay (signed|logged) in|keep me (signed|logged) in|extend( session)?|continue session|continue working|i'?m still here|yes,? keep me (signed|logged) in)$/i;
  const about = /session|inactiv|idle|time ?out|expire|still there|logged out|signed out/i;
  const clicked = [];
  const visit = win => {
    let d; try { d = win.document; } catch (e) { return; }
    const vis = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
    for (const box of d.querySelectorAll('.ui-dialog, [role=dialog], [role=alertdialog], .modal, .modal-dialog, dialog[open]')) {
      if (!vis(box) || !about.test(box.innerText || '')) continue;
      const b = [...box.querySelectorAll('button, input[type=button], input[type=submit], a')].find(x => vis(x) && stay.test((x.innerText || x.value || '').trim()));
      if (b) { b.click(); clicked.push((box.innerText || '').trim().slice(0, 120)); }
    }
    for (let i = 0; i < win.frames.length; i++) visit(win.frames[i]);
  };
  visit(window);
  return clicked;
}"""
VIEW = {"width": 1280, "height": 860}
KEYS = {"Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"}


class BrowserHost:
    def __init__(self, config, port, headless, extra_args=()):
        self.config = config
        self.extra_args = list(extra_args)
        self.port = port
        self.headless = headless
        self.data = Path(config["data_dir"])
        self.profile = self.data / "browser-profile"
        self.cookies = self.data / "momentum-session.json"
        self.extension = Path(__file__).resolve().parent / "extension"
        self.origin = (config.get("allowed_origin") or "").rstrip("/")
        self.jobs = queue.Queue()
        self.quit = threading.Event()
        self.thread = None
        self.context = None
        self.started = None
        self.restarts = 0
        self.error = ""
        self.url = ""
        self.events = []  # what Momentum asked and what was answered, newest last (shown on the Autopilot page)

    # --- life cycle -----------------------------------------------------------------------------
    def start(self):
        if not self.origin:
            raise ValueError("Set the Momentum address (allowed_origin) in config.json first")
        self.thread = threading.Thread(target=self._main, daemon=True, name="browser-host")
        self.thread.start()

    def stop(self):
        self.quit.set()
        if self.thread:
            self.thread.join(timeout=20)

    def _main(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            while not self.quit.is_set():
                try:
                    self._launch(pw)
                    self._serve()
                except Exception as exc:
                    self.error = str(exc).splitlines()[0][:300] if str(exc) else exc.__class__.__name__
                    print(time.strftime("%Y-%m-%d %H:%M:%S"), "always-on browser:", self.error, flush=True)
                finally:
                    self._close()
                if not self.quit.is_set():
                    self.restarts += 1
                    # A browser that keeps crashing is not restarted in a tight loop; one that ran a while starts over quickly.
                    self.backoff = 1 if self.started and time.time() - self.started > 600 else getattr(self, "backoff", 0) + 1
                    self.quit.wait(min(60, 5 * self.backoff))

    def _launch(self, pw):
        self.profile.mkdir(parents=True, exist_ok=True)
        args = [f"--disable-extensions-except={self.extension}", f"--load-extension={self.extension}", "--no-first-run",
                "--no-default-browser-check", "--disable-popup-blocking", "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows", f"--window-size={VIEW['width']},{VIEW['height'] + 100}"]
        args += self.extra_args + shlex.split(os.environ.get("MOMENTUM_BROWSER_ARGS", "")) + list(self.config.get("browser_args") or [])
        if os.environ.get("MOMENTUM_BROWSER_NO_SANDBOX") == "1":  # some cloud containers have no user namespaces
            args.append("--no-sandbox")
        # Chromium (not branded Chrome): branded Chrome no longer loads an extension from the command line.
        self.closed = threading.Event()
        agent = None
        if self.headless and self._agent_file().exists():
            saved = self._agent_file().read_text(encoding="utf-8").split("\n", 1)
            if len(saved) == 2 and saved[0] == pw.chromium.executable_path:
                agent = saved[1].strip()  # only for the same Chromium: an update gets its own version number again
        self.context = pw.chromium.launch_persistent_context(str(self.profile), channel="chromium", headless=self.headless,
                                                             viewport=VIEW, args=args, user_agent=agent)
        if self.headless and not agent:
            seen = self.context.pages[0].evaluate("navigator.userAgent") if self.context.pages else self.context.new_page().evaluate("navigator.userAgent")
            if "Headless" in seen:
                self._agent_file().write_text(pw.chromium.executable_path + "\n" + seen.replace("HeadlessChrome", "Chrome"), encoding="utf-8")
                self.context.close()
                return self._launch(pw)
        self.context.on("close", lambda *_: self.closed.set())
        for page in self.context.pages:
            page.on("dialog", self._on_dialog)
        self.context.on("page", lambda page: page.on("dialog", self._on_dialog))
        self._restore_cookies()
        worker = self._bridge_worker()
        # Pair this browser's extension with the tool directly (no pairing window, no other browser can take its place).
        extension_origin = "chrome-extension://" + urlparse(worker.url).netloc
        token = get_bridge(self.config["data_dir"]).pair(extension_origin)
        worker.evaluate("([base, token]) => chrome.storage.local.set({base, token})", [f"http://127.0.0.1:{self.port}", token])
        self._momentum_page()
        self.started, self.error = time.time(), ""
        print(time.strftime("%Y-%m-%d %H:%M:%S"), "always-on browser started and paired with Momentum Bridge", flush=True)

    def _event(self, text):
        self.events = (self.events + [(time.time(), text[:200])])[-20:]

    def _on_dialog(self, dialog):
        """Momentum's message boxes outside the tool's own actions (those are handled by the extension's guard)."""
        message = dialog.message or ""
        try:
            if dialog.type in ("confirm", "prompt", "beforeunload") and STAY.search(message) and not LEAVE.search(message):
                dialog.accept()
                self._event("Kept the Momentum session going: " + message)
            elif dialog.type == "alert":
                dialog.accept()
                self._event("Momentum said: " + message)
            else:
                dialog.dismiss()
                self._event("Answered No to: " + message)
        except Exception:
            pass

    def _keep_session(self):
        """What a person at the screen would do: move the mouse now and then, and answer Momentum's "still there?" box."""
        page = self._momentum_page()
        if "login" in (urlparse(page.url).path or "").lower():
            return  # a sign-in in progress is never touched
        step = int(time.time() // 120) % 4
        page.mouse.move(6 + step, 6)  # a real (trusted) mouse move at the window's edge, where nothing reacts to it
        for text in page.evaluate(KEEP_SESSION_JS) or []:
            self._event("Kept the Momentum session going: " + text)

    def _agent_file(self):
        return self.data / "browser-agent.txt"

    def _bridge_worker(self):
        """Momentum Bridge's background worker (it needs a moment to start)."""
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            for worker in self.context.service_workers:
                try:
                    if worker.evaluate("typeof chrome !== 'undefined' && !!chrome.storage && chrome.runtime.getManifest().name === 'Momentum Bridge'"):
                        return worker
                except Exception:
                    pass  # still starting
            try:
                self.context.wait_for_event("serviceworker", timeout=1000)
            except Exception:
                pass
        raise RuntimeError("Momentum Bridge did not start in the always-on browser")

    def _close(self):
        try:
            if self.context:
                self._save_cookies()
                self.context.close()
        except Exception:
            pass
        self.context = None

    def _serve(self):
        """Runs page jobs from the server (screens, clicks, typing) and keeps a Momentum tab open."""
        last_check = last_keep = 0
        while not self.quit.is_set():
            if self.closed.is_set():
                raise RuntimeError("The browser was closed; starting it again")
            try:
                job = self.jobs.get(timeout=1)
            except queue.Empty:
                job = None
            if job:
                fn, args, done, box = job
                try:
                    box["value"] = fn(*args)
                except Exception as exc:
                    box["error"] = str(exc).splitlines()[0][:300] if str(exc) else exc.__class__.__name__
                done.set()
            if time.monotonic() - last_check > 20:
                last_check = time.monotonic()
                page = self._momentum_page()
                self.url = page.url
                self._save_cookies()
            if time.monotonic() - last_keep > 120:
                last_keep = time.monotonic()
                try:
                    self._keep_session()
                except Exception:
                    pass  # a page in the middle of loading: next time

    # --- Momentum tab -----------------------------------------------------------------------------
    def _momentum_page(self):
        """The tab the person signs in and Momentum runs in. Report tabs (opened and closed by each check) are never it,
        and a tab in the middle of a sign-in (which may pass through another address) is never navigated away."""
        pages = [p for p in self.context.pages if not REPORT_TAB.search(p.url or "")]
        host = urlparse(self.origin).hostname
        mine = [p for p in pages if urlparse(p.url).hostname == host]
        if mine:
            return mine[0]
        busy = [p for p in pages if p.url not in ("about:blank", "chrome://newtab/", "")]
        if busy:
            return busy[0]
        page = pages[0] if pages else self.context.new_page()
        page.goto(self.origin + HOME_PATH, wait_until="domcontentloaded", timeout=60000)
        return page

    def _restore_cookies(self):
        """Momentum's session cookie lives only as long as the browser; it is kept so a restart does not sign out."""
        try:
            saved = json.loads(self.cookies.read_text(encoding="utf-8"))
            if saved:
                self.context.add_cookies(saved)
        except (OSError, ValueError):
            pass
        except Exception:
            pass

    def _save_cookies(self):
        host = urlparse(self.origin).hostname or ""
        try:
            mine = [c for c in self.context.cookies() if host.endswith(c["domain"].lstrip("."))]
            temp = self.cookies.with_suffix(".tmp")
            temp.write_text(json.dumps(mine), encoding="utf-8")
            try:
                temp.chmod(0o600)
            except OSError:
                pass
            os.replace(temp, self.cookies)
        except Exception:
            pass

    # --- jobs from the server ---------------------------------------------------------------------
    def _do(self, fn, *args, timeout=30):
        if not self.thread or not self.thread.is_alive() or not self.context:
            raise ValueError("The always-on browser is not running")
        done, box = threading.Event(), {}
        self.jobs.put((fn, args, done, box))
        if not done.wait(timeout):
            raise ValueError("The always-on browser did not answer in time")
        if "error" in box:
            raise ValueError(box["error"])
        return box.get("value")

    def screen(self):
        return self._do(lambda: self._momentum_page().screenshot(type="jpeg", quality=70))

    def click(self, x, y):
        x, y = float(x), float(y)
        if not (0 <= x <= VIEW["width"] and 0 <= y <= VIEW["height"]):
            raise ValueError("Click outside the screen")
        def go():
            page = self._momentum_page()
            page.bring_to_front()
            page.mouse.click(x, y)
            return True
        return self._do(go)

    def type(self, text):
        if not isinstance(text, str) or len(text) > 200:
            raise ValueError("Type at most 200 characters at a time")
        return self._do(lambda: self._momentum_page().keyboard.type(text, delay=20) or True)

    def key(self, name):
        if name not in KEYS:
            raise ValueError("Unknown key")
        return self._do(lambda: self._momentum_page().keyboard.press(name) or True)

    def home(self):
        """Opens Momentum's home page in the Momentum tab (which shows Momentum's sign-in page when signed out)."""
        def go():
            self._momentum_page().goto(self.origin + HOME_PATH, wait_until="domcontentloaded", timeout=60000)
            return True
        return self._do(go, timeout=70)

    def status(self):
        running = bool(self.thread and self.thread.is_alive() and self.context)
        path = urlparse(self.url).path if self.url else ""
        return {"running": running, "headless": self.headless, "restarts": self.restarts, "error": self.error,
                "on_login_page": "login" in path.lower(), "since": self.started,
                "events": [{"at": t, "text": x} for t, x in self.events[-8:]]}
