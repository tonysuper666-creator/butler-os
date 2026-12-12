#!/usr/bin/env python3
"""Offline standalone Chrome app regression, using a dedicated profile and synthetic attachments.
Run: python3 sync/test_pwa_download.py (Chrome + agent-browser installed).
"""
import http.server, json, os, pathlib, re, shutil, subprocess, tempfile, threading, time, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent / 'public'
PAYLOAD = b'Butler native attachment fixture\n'
START = time.monotonic()
saved = {}
ready_at = [0.0]
SNAPSHOT_TIMEOUT = 15.0
SNAPSHOT_INTERVAL = 0.15
CLICK_ATTEMPTS = 3


def find_label_line(output: str, label: str) -> str:
    """Snapshot line whose accessible name is exactly `label`, or '' when it is not there."""
    needle = '"' + label + '"'
    for line in output.splitlines():
        if needle in line:
            return line
    return ''


def wait_for_label(cmd, label: str, timeout: float = SNAPSHOT_TIMEOUT, interval: float = SNAPSHOT_INTERVAL) -> str:
    """Poll interactive snapshots until `label` shows up.

    A single snapshot is not enough: while the app page is still loading, or while the
    document is being replaced after a navigation, the snapshot legitimately does not
    contain the control yet (agent-browser even fails the capture outright). Waiting here
    keeps a slow machine from turning that timing into a missing element.
    """
    deadline = time.monotonic() + timeout
    last = ''
    while True:
        try:
            last = cmd('snapshot', '-i')
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            last = ''
        line = find_label_line(last, label)
        if line:
            return line
        if time.monotonic() >= deadline:
            raise AssertionError(
                f'「{label}」在 {timeout:g}s 内没有出现在页面快照里；最后一次快照：{(last or "(空)").strip()[:400]}'
            )
        time.sleep(interval)


def click_label(cmd, label: str, timeout: float = SNAPSHOT_TIMEOUT, interval: float = SNAPSHOT_INTERVAL) -> None:
    """Click the control named `label`, taking a fresh snapshot when a ref goes stale."""
    last_error = None
    for _ in range(CLICK_ATTEMPTS):
        line = wait_for_label(cmd, label, timeout, interval)
        found = re.search(r'(?:ref=|@)(e\d+)', line)
        if not found:
            last_error = f'快照行里没有可点击的 ref：{line.strip()[:200]}'
            time.sleep(interval)
            continue
        try:
            cmd('click', '@' + found.group(1))
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            last_error = exc
            time.sleep(interval)
    raise AssertionError(f'点击「{label}」连续 {CLICK_ATTEMPTS} 次失败：{last_error}')


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status, data=b'', mime='text/plain', extra={}):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if self.path.startswith('/file-delivery.'):
            p = ROOT / self.path.split('?')[0].lstrip('/')
            self.reply(200, p.read_bytes(), 'application/javascript' if p.suffix == '.js' else 'text/css')
            return
        if self.path.startswith('/api/vault/file/'):
            if self.path.startswith('/api/vault/file/ready') or time.monotonic() >= ready_at[0] > 0:
                self.reply(200, PAYLOAD, 'application/octet-stream', {'Content-Disposition': 'attachment; filename="native-fixture.txt"'})
                return
            self.reply(404)
            return
        if self.path.startswith('/api/files/delivery/'):
            done = time.monotonic() >= ready_at[0] > 0
            body = {'id': 'fl_test_abcdef', 'status': 'done' if done else 'running'}
            if done:
                body.update(download='/api/vault/file/delayed?dl=1', name='native-fixture.txt', bytes=len(PAYLOAD))
            self.reply(200, json.dumps(body).encode(), 'application/json')
            return
        if self.path in ('/', '/delayed'):
            spec = {'path': '/fixture/native-fixture.txt', 'name': 'native-fixture.txt'}
            if self.path == '/':
                spec['download'] = '/api/vault/file/ready?dl=1'
            doc = '<!doctype html><html><meta charset="utf-8"><link rel="stylesheet" href="/file-delivery.css"><body><button id="open">打开文件分发</button><script src="/file-delivery.js"></script><script>document.getElementById("open").onclick=()=>window.openFileDelivery(' + json.dumps(spec) + ');</script></body></html>'
            self.reply(200, doc.encode(), 'text/html')
            return
        self.reply(404)

    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', '0')))
        ready_at[0] = time.monotonic() + 6
        self.reply(202, b'{"id":"fl_test_abcdef","status":"queued"}', 'application/json')


def run_pwa_e2e() -> None:
    chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
    # Chrome/agent-browser require the OS home on macOS; the browser profile
    # and downloads are separately isolated below. Keep provider paths isolated.
    import pwd
    browser_env = dict(os.environ, HOME=pwd.getpwuid(os.getuid()).pw_dir)
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}'
    with tempfile.TemporaryDirectory(prefix='butler-chrome-app-test-') as td:
        p = pathlib.Path(td)
        profile = p / 'profile'
        download = p / 'downloads'
        download.mkdir()
        (profile / 'Default').mkdir(parents=True)
        (profile / 'Default' / 'Preferences').write_text(
            json.dumps({'download': {'default_directory': str(download), 'prompt_for_download': False, 'directory_upgrade': True}})
        )
        proc = subprocess.Popen(
            [chrome, '--headless=new', '--no-first-run', '--no-default-browser-check', '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', '--user-data-dir=' + str(profile), '--app=' + url + '/'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=browser_env,
        )
        sid = 'pwa-download-test-' + str(os.getpid())
        a = ['agent-browser', '--session', sid]
        try:
            for _ in range(70):
                if (profile / 'DevToolsActivePort').is_file():
                    break
                if proc.poll() is not None:
                    raise RuntimeError('Test Chrome exited')
                time.sleep(.15)
            port = (profile / 'DevToolsActivePort').read_text().splitlines()[0]
            subprocess.run(a + ['connect', port], check=True, capture_output=True, text=True, timeout=15, env=browser_env)

            def cmd(*args):
                return subprocess.check_output(a + list(args), text=True, stderr=subprocess.DEVNULL, timeout=15, env=browser_env)

            def click(label):
                # CDP can attach before the app document has committed, so wait for
                # the actual visible control instead of trusting one snapshot.
                click_label(cmd, label)

            def check_saved():
                for _ in range(40):
                    matches = [f for f in download.iterdir() if f.is_file() and f.suffix == '.txt']
                    if matches and any(f.read_bytes() == PAYLOAD for f in matches):
                        return True
                    time.sleep(.2)
                return False

            print('Chrome app display mode:', cmd('eval', 'JSON.stringify({standalone:matchMedia("(display-mode: standalone)").matches,minimal:matchMedia("(display-mode: minimal-ui)").matches})').strip(), flush=True)
            click('打开文件分发')
            click('浏览器下载 · 保存文件')
            assert check_saved(), 'Cached native download did not save'
            print('Cached attachment: actual file saved by one trusted button click', flush=True)
            for f in download.iterdir():
                f.unlink()
            cmd('open', url + '/delayed')
            click('打开文件分发')
            click('准备浏览器下载')
            time.sleep(7.3)
            assert not any(download.iterdir()), 'File was started without fresh user click'
            click('浏览器下载 · 保存文件')
            assert check_saved(), 'Prepared native download did not save'
            print('Delayed attachment: no synthetic download, fresh trusted click saved actual file', flush=True)
        finally:
            subprocess.run(a + ['close'], capture_output=True, timeout=15, env=browser_env)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            server.shutdown()
            server.server_close()


class PwaStandaloneDownloadTest(unittest.TestCase):
    def test_pwa_standalone_download(self):
        chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
        if not os.path.isfile(chrome) or not shutil.which('agent-browser'):
            self.skipTest('macOS Chrome + agent-browser required for standalone PWA E2E')
        run_pwa_e2e()


class _FakeBrowser:
    """Offline stand-in for the agent-browser command wrapper."""

    def __init__(self, snapshots=(), steady=None, click_failures=0):
        self.snapshots = list(snapshots)
        self.steady = steady
        self.click_failures = click_failures
        self.clicks = []
        self.snapshots_taken = 0

    def __call__(self, *args):
        if args[0] == 'snapshot':
            self.snapshots_taken += 1
            if self.snapshots:
                item = self.snapshots.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item
            return self.steady if self.steady is not None else ''
        if args[0] == 'click':
            self.clicks.append(args[1])
            if self.click_failures:
                self.click_failures -= 1
                raise subprocess.CalledProcessError(1, 'click')
            return ''
        raise AssertionError('unexpected command ' + repr(args))


class ClickWaitTest(unittest.TestCase):
    """Regression: a control that is not in the snapshot yet must not fail the run."""

    LABEL = '打开文件分发'
    LINE = '- button "打开文件分发" [ref=e7]'
    FAST = dict(timeout=0.4, interval=0.01)

    def test_find_label_line_matches_only_the_quoted_name(self):
        output = '\n'.join(['- heading "文件分发" [ref=e1]', self.LINE, '- button "关闭" [ref=e9]'])
        self.assertEqual(find_label_line(output, self.LABEL), self.LINE)
        self.assertEqual(find_label_line(output, '准备浏览器下载'), '')

    def test_late_element_is_found_by_waiting(self):
        browser = _FakeBrowser(['', '', self.LINE])
        self.assertEqual(wait_for_label(browser, self.LABEL, **self.FAST), self.LINE)
        self.assertEqual(browser.snapshots_taken, 3)

    def test_missing_element_reports_the_label_instead_of_stopiteration(self):
        browser = _FakeBrowser()
        with self.assertRaises(AssertionError) as caught:
            wait_for_label(browser, self.LABEL, **self.FAST)
        self.assertIn(self.LABEL, str(caught.exception))

    def test_snapshot_failing_mid_navigation_is_retried(self):
        browser = _FakeBrowser([subprocess.CalledProcessError(1, 'snapshot'), self.LINE])
        self.assertEqual(wait_for_label(browser, self.LABEL, **self.FAST), self.LINE)

    def test_stale_ref_click_takes_a_fresh_snapshot(self):
        browser = _FakeBrowser(['- button "打开文件分发" [ref=e1]', self.LINE], steady=self.LINE, click_failures=1)
        click_label(browser, self.LABEL, **self.FAST)
        self.assertEqual(browser.clicks, ['@e1', '@e7'])

    def test_repeated_click_failure_reports_the_label(self):
        browser = _FakeBrowser(steady=self.LINE, click_failures=99)
        with self.assertRaises(AssertionError) as caught:
            click_label(browser, self.LABEL, **self.FAST)
        self.assertIn(self.LABEL, str(caught.exception))


if __name__ == '__main__':
    unittest.main()
