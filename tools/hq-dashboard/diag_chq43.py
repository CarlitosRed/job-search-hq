# CHQ-43 diagnostics (throwaway, diag branch only): repeat flaky browser tests in one process
# and print a timeline of page fetches, toasts and server write errors for every failure.
# Usage (from tools/hq-dashboard): python -I diag_chq43.py RUNS Class.test [Class.test ...]
import json
import os
import sys
import time
import traceback
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.chdir(HERE)
runs, names = int(sys.argv[1]), sys.argv[2:]
sys.argv = sys.argv[:1]
sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.stderr.reconfigure(encoding='utf-8', errors='replace')
import test_pc_server as T  # noqa: E402

LOG = []
T0 = [time.monotonic()]


def log(kind, text):
    LOG.append(f'{time.monotonic() - T0[0]:7.3f} {kind} {text}')


INIT = r"""
(() => {
  const t0 = performance.now(), ms = () => (performance.now() - t0).toFixed(0);
  const f = window.fetch.bind(window);
  window.fetch = async (url, opts = {}) => {
    const m = (opts.method || 'GET'), u = String(url), start = performance.now();
    const body = typeof opts.body === 'string' ? opts.body.slice(0, 160) : '';
    console.log(`[diag ${ms()}] -> ${m} ${u} ${m === 'POST' ? body : ''}`);
    try {
      const r = await f(url, opts);
      let txt = '';
      if (/api\/(writes|update|star|rounds|version|add)/.test(u)) { try { txt = (await r.clone().text()).slice(0, 300) } catch {} }
      console.log(`[diag ${ms()}] <- ${r.status} ${m} ${u} ${(performance.now() - start).toFixed(0)}ms ${txt}`);
      return r;
    } catch (e) { console.log(`[diag ${ms()}] !! ${m} ${u} ${e}`); throw e }
  };
  const desc = el => el ? (el.tagName + (el.dataset?.act ? '[act=' + el.dataset.act + ']' : '') + (el.dataset?.moveto ? '[to=' + el.dataset.moveto + ']' : '') + (el.className && typeof el.className === 'string' ? '.' + el.className.split(' ')[0] : '') + (el.isConnected ? '' : '(detached)')) : 'none';
  for (const t of ['pointerdown', 'pointerup', 'click']) document.addEventListener(t, e => console.log(`[diag ${ms()}] ${t} ${desc(e.target)} @${e.clientX},${e.clientY}`), true);
  let last = '';
  setInterval(() => {
    try {
      const s = JSON.stringify({w: typeof PC_WAITING !== 'undefined' ? PC_WAITING : null,
        busy: typeof busy !== 'undefined' ? busy : null,
        pend: typeof PENDING !== 'undefined' ? [...PENDING] : null,
        toast: document.querySelector('#tmsg')?.textContent || '',
        saves: document.getElementById('pc-saves') ? !document.getElementById('pc-saves').hidden : null,
        menu: document.querySelector('.bcard-move-menu:not([hidden])')?.closest('[data-k]')?.dataset.k || '',
        on: document.querySelector('#toast')?.classList.contains('on') || false});
      if (s !== last) { last = s; console.log(`[diag ${ms()}] state ${s}`) }
    } catch {}
  }, 50);
})();
"""


def hook_page(page):
    page.add_init_script(INIT)
    page.on('console', lambda m: log('page', m.text) if m.text.startswith('[diag') else None)
    page.on('pageerror', lambda e: log('pageerror', str(e)))


from playwright.sync_api._generated import Browser, BrowserContext  # noqa: E402
_new_context, _new_page, _ctx_new_page = Browser.new_context, Browser.new_page, BrowserContext.new_page


def new_context(self, *a, **k):
    ctx = _new_context(self, *a, **k)
    ctx.add_init_script(INIT)
    ctx.on('console', lambda m: log('page', m.text) if m.text.startswith('[diag') else None)
    ctx.on('weberror', lambda e: log('pageerror', str(e.error)))
    return ctx


def new_page(self, *a, **k):
    page = _new_page(self, *a, **k)
    hook_page(page)
    return page


Browser.new_context, Browser.new_page = new_context, new_page

_write = T.hq.App.write


def write(self, path, payload):
    start = time.monotonic()
    try:
        out = _write(self, path, payload)
        log('server', f'write {path} ok {time.monotonic() - start:.3f}s')
        return out
    except BaseException as e:
        log('server', f'write {path} RAISED {type(e).__name__}: {e} after {time.monotonic() - start:.3f}s\n'
            + ''.join(traceback.format_exception(e)[-4:]))
        raise


T.hq.App.write = write


class Result(unittest.TextTestResult):
    def startTest(self, test):
        LOG.clear()
        T0[0] = time.monotonic()
        super().startTest(test)

    def _dump(self, test, err, kind):
        print(f'\n######## {kind} {test.id()}\n' + self._exc_info_to_string(err, test)[-2500:], flush=True)
        print('---- timeline ----\n' + '\n'.join(LOG[-400:]), flush=True)

    def addSuccess(self, test):
        super().addSuccess(test)
        if os.environ.get('DIAG_DUMP_ALL'):
            print('---- timeline (pass) ----', *LOG[-60:], sep='\n', flush=True)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._dump(test, err, 'FAIL')

    def addError(self, test, err):
        super().addError(test, err)
        self._dump(test, err, 'ERROR')


summary = {}
for name in names:
    cls_name, meth = name.split('.')
    cls = getattr(T, cls_name)
    suite = unittest.TestSuite([cls(meth) for _ in range(runs)])
    r = unittest.TextTestRunner(resultclass=Result, verbosity=1, stream=sys.stderr).run(suite)
    summary[name] = {'runs': runs, 'failed': len(r.failures) + len(r.errors), 'skipped': len(r.skipped)}
    print(f'SUMMARY {name} {json.dumps(summary[name])}', flush=True)
print('ALL ' + json.dumps(summary), flush=True)
