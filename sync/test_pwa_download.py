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
        )
        sid = 'sol-native-download-test-' + str(os.getpid())
        a = ['agent-browser', '--session', sid]
        try:
            for _ in range(70):
                if (profile / 'DevToolsActivePort').is_file():
                    break
                if proc.poll() is not None:
                    raise RuntimeError('Test Chrome exited')
                time.sleep(.15)
            port = (profile / 'DevToolsActivePort').read_text().splitlines()[0]
            subprocess.run(a + ['connect', port], check=True, capture_output=True, text=True, timeout=15)

            def cmd(*args):
                return subprocess.check_output(a + list(args), text=True, stderr=subprocess.DEVNULL, timeout=15)

            def click(label):
                output = cmd('snapshot', '-i')
                line = next(l for l in output.splitlines() if '"' + label + '"' in l)
                ref = '@' + re.search(r'(?:ref=|@)(e\d+)', line).group(1)
                cmd('click', ref)

            def check_saved():
                for _ in range(40):
                    matches = [f for f in download.iterdir() if f.is_file() and f.suffix == '.txt']
                    if matches and any(f.read_bytes() == PAYLOAD for f in matches):
                        return True
                    time.sleep(.2)
                return False

            print('Chrome app display mode:', cmd('eval', 'JSON.stringify({standalone:matchMedia("(display-mode: standalone)").matches,minimal:matchMedia("(display-mode: minimal-ui)").matches})').strip(), flush=True)
            click('打开文件分发')
            time.sleep(.3)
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
            subprocess.run(a + ['close'], capture_output=True, timeout=15)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            server.shutdown()


class PwaStandaloneDownloadTest(unittest.TestCase):
    def test_pwa_standalone_download(self):
        chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
        if not os.path.isfile(chrome) or not shutil.which('agent-browser'):
            self.skipTest('macOS Chrome + agent-browser required for standalone PWA E2E')
        run_pwa_e2e()


if __name__ == '__main__':
    unittest.main()
