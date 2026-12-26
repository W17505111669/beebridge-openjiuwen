"""Offline Chromium UI adapter. No server, archive extraction or app storage API.

The launcher pins the installation, browser and disposable profile directory.
The only executable UI instructions are the fixed observation below and
Playwright actions on the actual elements returned by that observation.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import secrets
import stat
import threading
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit

from playwright.sync_api import Error, sync_playwright


_MIME = {
    ".html": "text/html", ".htm": "text/html",
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".gif": "image/gif", ".ico": "image/x-icon", ".svg": "image/svg+xml",
    ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf",
}
_HTML = (".htm", ".html")
_LIMIT = 64 * 1024 * 1024
_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-DNS-Prefetch-Control": "off",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Content-Security-Policy": (
        "sandbox allow-scripts allow-same-origin allow-forms allow-modals; "
        "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self' data:; connect-src 'none'; worker-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    ),
}
# Browser-level restriction only. CSP connect-src alone does not cover peer
# connections. Install before document scripts, including on navigation.
_NO_PEERS = """
for (const api of ['RTCPeerConnection','webkitRTCPeerConnection','RTCIceTransport']) {
  Object.defineProperty(window, api, {value: undefined, writable: false, configurable: false});
}
"""
_THREAD = threading.local()

# The snapshot holds DOM nodes separately. Neither selectors nor code are ever
# accepted from a caller. In particular, a stale id cannot be replayed as CSS.
_OBSERVE = r"""capture => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const safeName = s => s.normalize('NFKC').replace(/[\s\-_./:*\u200b-\u200f]/g,'');
  const secret = /password|passwd|passcode|passphrase|pwd|username|account|secret|token|credential|apikey|privatekey|^pin(code)?$|otp|onetimecode|ssn|socialsecurity|cvv|creditcard|cardnumber|cc(name|givenname|additionalname|familyname|number|exp|csc|type)|密码|口令|密钥|验证码|令牌|银行|账号|账户|身份证|社保号/i;
  const danger = /delete|destroy|discard|reset|remove|erase|clear|wipe|truncate|cancel|purge|dropall|uninstall|signout|logout|login|signin|approve|authoriz|revoke|refund|transfer|checkout|pay|upload|download|export|import|print|删除|抹除|移除|重置|清空|清除|撤销|作废|注销|登录|授权|审批|批准|退出|支付|付款|转账|退款|导入|导出|下载|上传|打印/i;
  const sensitive = s => secret.test(safeName(s));
  const dangerous = s => danger.test(safeName(s));
  const hints = e => [e.getAttribute('aria-label'), e.title, e.id, e.name, e.placeholder, e.autocomplete]
      .filter(s => typeof s === 'string' && s);
  function shownOption(o) {
    return !o.closest('[hidden],[aria-hidden=true]') &&
      [o, o.closest('optgroup')].filter(Boolean).every(el => {
        const style = getComputedStyle(el);
        return style.display !== 'none' && style.visibility === 'visible' && style.opacity !== '0';
      });
  }
  if (capture) {
    // Check the whole viewport, even behind a modal. Never copy the text of
    // excluded controls out of the browser or write screenshots to disk.
    const fields = [...document.querySelectorAll('input,textarea,select,[aria-label],[autocomplete]')];
    if (document.querySelector('input[type=password],input[type=file],iframe,object,embed') ||
        sensitive(document.title) || sensitive(document.body.innerText) ||
        fields.some(e => hints(e).some(sensitive) ||
           (e.matches('input,textarea') && e.type !== 'hidden' && sensitive(e.value)) ||
           (e.matches('select') && [...e.selectedOptions].some(o => !shownOption(o) || sensitive(o.label))) ||
           getComputedStyle(e).webkitTextSecurity !== 'none')) throw Error('Restricted capture');
  }
  function visible(e) {
    if (!e || e.closest('[hidden],[inert],[aria-hidden="true"]') ||
        !e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) return false;
    const r = e.getBoundingClientRect(), style = getComputedStyle(e);
    if (r.width < 2 || r.height < 2 || r.right + scrollX <= 0 || r.bottom + scrollY <= 0 ||
        style.clipPath !== 'none' || style.clip !== 'auto') return false;
    return true;
  }
  function text(e) {
    if (!visible(e)) return '';
    const walker = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
    const words = [];
    while (walker.nextNode()) {
      const node = walker.currentNode, parent = node.parentElement;
      if (parent.closest('script,style,template,select,textarea') || !visible(parent)) continue;
      const style = getComputedStyle(parent);
      if (parseFloat(style.fontSize) < 1 || style.color === 'rgba(0, 0, 0, 0)') continue;
      words.push(node.nodeValue);
    }
    return clean(words.join(''));
  }
  function accessible(e) {
    const ids = clean(e.getAttribute('aria-labelledby')).split(' ').filter(Boolean);
    return clean(ids.map(id => text(document.getElementById(id))).join(' ')) ||
           clean(e.getAttribute('aria-label'));
  }
  function uncovered(e) {
    const r = e.getBoundingClientRect(), x = r.left + r.width/2, y = r.top + r.height/2;
    if (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight) return false;
    return e.contains(document.elementFromPoint(x, y));
  }
  function readable(e) {
    if (!visible(e)) return false;
    const r = e.getBoundingClientRect(), style = getComputedStyle(e);
    if (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight ||
        style.color === 'rgba(0, 0, 0, 0)' || parseFloat(style.fontSize) < 1 ||
        style.webkitTextSecurity !== 'none') return false;
    for (let a = e; a; a = a.parentElement) {
      const s = getComputedStyle(a), box = a.getBoundingClientRect();
      if (s.clip !== 'auto' || s.clipPath !== 'none' || s.opacity !== '1' || s.filter !== 'none') return false;
      if (s.overflowX !== 'visible' && (r.left < box.left || r.right > box.right ||
          (a === e && a.scrollWidth > a.clientWidth))) return false;
      if (s.overflowY !== 'visible' && (r.top < box.top || r.bottom > box.bottom ||
          (a === e && a.scrollHeight > a.clientHeight))) return false;
    }
    // Verify actual hit targets across the element, not just a non-zero box.
    for (const x of [r.left + 1, r.left + r.width/2, r.right - 1]) {
      for (const y of [r.top + 1, r.top + r.height/2, r.bottom - 1]) {
        if (!e.contains(document.elementFromPoint(x, y))) return false;
      }
    }
    return true;
  }
  function readableCell(cell) {
    return readable(cell) && [...cell.querySelectorAll('*:not(br)')].every(readable);
  }
  // Some registers put read-only row actions after their data columns
  // without adding matching headers. Never click them or treat them as data.
  function rowActions(cell) {
    if (!cell.matches('td') || !cell.childElementCount || !readable(cell)) return '';
    const names=[];
    for (const n of cell.childNodes) {
      if (n.nodeType===Node.TEXT_NODE && !n.textContent.trim()) continue;
      if (n.nodeType!==Node.ELEMENT_NODE || n.childElementCount || n.matches(':disabled,[aria-disabled=true]') ||
          !n.matches('button,input[type=button],input[type=submit],a[href]') || !uncovered(n) || !visible(n)) return '';
      const name=clean(n.matches('input')?n.value:n.innerText).toLowerCase();
      if (!/^(?:edit|delete|update|remove|modify|view|x|×|编辑|修改|删除|查看|editar|eliminar|borrar|modifier|supprimer|löschen)$/.test(name)) return '';
      names.push(name);
    }
    return names.join(' ');
  }
  // Structural position, including hidden siblings. A newly exposed field in
  // a different section must not inherit a previous field's authority.
  function position(e) {
    const path = [];
    for (let node = e; node.parentElement; node = node.parentElement) {
      const siblings = [...node.parentElement.children].filter(s => s.localName === node.localName);
      path.push([node.localName, siblings.indexOf(node)]);
    }
    return path;
  }
  const modals = [...document.querySelectorAll('dialog[open],[aria-modal="true"],[role=dialog],[role=alertdialog]')]
      .filter(visible);
  if (modals.length > 1) throw Error('Ambiguous dialog');
  const root = modals[0] || document;
  const controls = [], nodes = [], tables = [];
  const view = {title:document.title, controls, tables};
  const grids = [...root.querySelectorAll('table,[role=table],[role=grid],ul,ol,[role=list]')].filter(visible);
  const widgets = [...root.querySelectorAll('input,textarea,select,button,[role=button],a[href]')].filter(visible);
  if (widgets.length > 500 || grids.length > 80) throw Error('Too many controls');
  function activeFilter(e) {
    if (!e.matches('input,select,textarea') || e.matches('[type=password],[type=submit],[type=button]')) return false;
    const names = [...hints(e), accessible(e), nearby(e), ...[...(e.labels || [])].map(text)];
    if (!e.matches('[type=search],[role=searchbox]') && !e.closest('[role=search]') &&
        !names.some(name => /search|filter|query|find|筛选|过滤|搜索|检索|查询|查找/i.test(name))) return false;
    if (e.matches('[type=radio],[type=checkbox]')) return e.checked;
    return e.matches('select') ? [...e.selectedOptions].some(o => o.label) : !!e.value;
  }
  const paged = root.querySelector('[aria-busy=true]') ||
    [...root.querySelectorAll('nav,[role=navigation]')].some(e => visible(e) && /pagin|分页/i.test(accessible(e))) ||
    widgets.some(e => /^(next( page)?|prev(ious)?( page)?|load more|下一页|上一页|加载更多)[\s›»<>→←]*$/i.test(text(e) || accessible(e))) ||
    widgets.some(activeFilter);
  for (const grid of grids) {
    const list = grid.matches('ul,ol,[role=list]');
    const label = text(grid.caption) || accessible(grid) || (list ? 'List ' : 'Table ') + (tables.length+1);
    const headers = [], rows = [];
    let actionsSignature;
    const items = [...grid.querySelectorAll(list ? 'li,[role=listitem]' : 'tr,[role=row]')];
    let complete = !paged && items.length <= 1000 && !grid.querySelector('table,ul,ol,[role=list],[role=grid]');
    const count = grid.getAttribute('aria-rowcount');
    if (count && Number(count) !== items.length) complete = false;
    if (list) headers.push(label);
    for (const row of items.slice(0,1000)) {
      if (!visible(row)) { complete = false; continue; }
      const cells = list ? [row] : [...row.querySelectorAll(':scope > :is(th,td,[role=columnheader],[role=cell],[role=gridcell])')];
      const rowOps = cells.map(c=>list?'':rowActions(c));
      const shown = cells.filter((c,i)=>rowOps[i] || readableCell(c));
      // A single, static full-width notice below a multi-column header
      // cannot be a regular data row. Never strip an ordinary cell or list item.
      if (!list && items.length === 2 && headers.length > 1 && row.closest('tbody') &&
          cells.length === 1 && shown.length === 1 && cells[0].matches('td') &&
          cells[0].colSpan === headers.length && cells[0].rowSpan === 1 && !cells[0].childElementCount &&
          /^(?:暂?无(?:任何)?(?:数据|记录)|(?:(?:there are|you have) )?no (?:data|records|entries|items)(?: available| yet)?)(?:[.。!](?: (?:why not )?(?:add|create|insert) (?:a few|(?:an? |your |the )?(?:first )?(?:record|item|entry)(?: to begin)?)[?!.]?)?)?$/i.test(text(cells[0]))) continue;
      if (!shown.length || shown.length !== cells.length ||
          cells.some((c,i) => c.colSpan > 1 || c.rowSpan > 1 ||
            (!rowOps[i] && c.querySelector('input,textarea,select,[contenteditable]')))) {
        complete = false;
      }
      // Browser-rendered whitespace is authoritative, including white-space:pre.
      // A label on an action (even "Edit" or an icon link) is never an
      // observation of a business value. Keep the position but blank it.
      const values = shown.map(c => {
        if (!c.querySelector('button,input,a,select,textarea,[role=button],[role=link],[contenteditable],[onclick]') &&
            !c.matches('[onclick],[role=button],[role=link]')) return c.innerText;
        // A mixed data-and-action cell could otherwise hide a change to
        // an existing record. Only standalone action cells can be blanked.
        if (!rowActions(c)) complete=false;
        return '';
      });
      if (!list && (row.closest('thead') || cells.some(c => c.matches('th:not([scope=row]),[role=columnheader]')))) {
        if (headers.length || rows.length) complete = false;
        else headers.push(...values);
      } else {
        if (!list && headers.length && shown.length===cells.length) {
          const tail=rowOps.slice(headers.length);
          if (!tail.every(Boolean)) complete=false;
          else if (tail.length) values.splice(headers.length);
          const signature=JSON.stringify(tail);
          if (actionsSignature!==undefined && signature!==actionsSignature) complete=false;
          actionsSignature=signature;
        }
        if (!values.some(Boolean)) complete = false;
        rows.push(values);
      }
    }
    if (sensitive(label) || headers.some(sensitive) || rows.some(row => sensitive(row[0] || '')) ||
        grid.querySelector('[type=password]')) continue;
    const width = headers.length || rows[0]?.length;
    if (rows.some(row => row.length !== width)) complete = false;
    if (!headers.length && width) headers.push(...rows[0].map((_,i) => 'Column ' + (i+1)));
    // Blank positional headers are common for action / ordinal columns.
    // Only infer an ordinal for a genuinely empty visible cell; masked or
    // duplicated labels must never be normalized away.
    if (headers.some(h => !h) && headers.some(Boolean) && items.length) {
      const cells = [...items[0].children];
      for (let i=0;i<headers.length;i++) {
        const c=cells[i];
        if (headers[i]==='' && c && readable(c) && !c.childElementCount && !c.textContent.trim()
            && !accessible(c) && c.colSpan===1 && c.rowSpan===1) headers[i]='Column '+(i+1);
      }
    }
    if (headers.some(h => !h) || new Set(headers).size !== headers.length) complete = false;
    tables.push({shape:[position(grid),grid.id,grid.getAttribute('name'),grid.getAttribute('role')],
                 label, headers, rows, complete: !!complete});
  }
  function nearby(e) {
    const left = e.closest('td')?.previousElementSibling;
    if (left?.matches('td,th') && !left.querySelector('input,select,textarea,button')) return text(left);
    const sibling = e.previousElementSibling;
    if (sibling?.matches('label,span,strong,b') && !sibling.querySelector('input,select,textarea')) {
      return text(sibling);
    }
    const prev = e.previousSibling;
    if (prev?.nodeType === Node.TEXT_NODE) return clean(prev.textContent);
    return '';
  }
  for (const e of widgets) {
    const type = e.type || '';
    if (!uncovered(e) || (e.matches('input,textarea,select') && e.matches('[role=button]') &&
        !['submit','button'].includes(type))) continue;
    const button = e.matches('button,[role=button],a[href]') || ['submit','button'].includes(type);
    const kind = button ? 'button' : e.matches('select') ? 'select' : type === 'checkbox' ? 'check' : 'text';
    if (type === 'reset' || e.multiple || e.indeterminate || e.matches('[download]') ||
        (e.target && e.target !== '_self') || (e.formTarget && e.formTarget !== '_self')) continue;
    if (e.matches('a') && (!['https:','http:'].includes(e.protocol) || e.origin !== location.origin)) continue;
    if (kind === 'text' && !['text','textarea','number','search','tel','email','url','date','time','datetime-local','month','week'].includes(type)) continue;
    const names = [...(e.labels || [])].map(text).filter(Boolean);
    const cell = e.closest('td');
    // Per-record action cells belong to the ledger, never to the create
    // form. Their multiplicity changes when another row is committed.
    if (button && cell && !cell.closest('table')?.querySelector('input:not([type=button],[type=submit]),select,textarea,[contenteditable]')) continue;
    const header = cell?.closest('table')?.rows[0]?.cells[cell.cellIndex];
    const column = header?.matches('th') ? text(header) : '';
    let label = button ? (e.matches('input') ? clean(e.value) : text(e)) :
        (names.join(' ') || accessible(e) || column || clean(e.placeholder) || nearby(e) || clean(e.title));
    if (!label || label.length > 160) continue;
    const attributes = [label, accessible(e), ...hints(e), ...names, column].filter(Boolean);
    if (attributes.some(sensitive) || getComputedStyle(e).webkitTextSecurity !== 'none') continue;
    if (!button && column) {
      const row = cell.closest('tr');
      label += ' #' + (row.sectionRowIndex + 1);
    } else if (!button && e.closest('li')) {
      const item = e.closest('li');
      label += ' #' + ([...item.parentElement.children].indexOf(item) + 1);
    }
    let enabled = !attributes.some(dangerous) &&
                  !e.matches(':disabled,[readonly]') && !e.closest('[aria-disabled=true],[aria-readonly=true]') &&
                  getComputedStyle(e).pointerEvents !== 'none';
    let value = button ? '' : kind === 'check' ? String(e.checked) : e.value;
    let options = [];
    if (kind === 'select') {
      if ([...e.selectedOptions].some(o => !shownOption(o) || sensitive(o.label) || dangerous(o.label))) continue;
      options = [...e.options].filter(o => !o.matches(':disabled') && shownOption(o) &&
        !sensitive(o.label) && !dangerous(o.label)).map(o => o.label);
      value = e.selectedOptions[0]?.label || '';
      const all = [...e.options].map(o => clean(o.label).normalize('NFKC').toLowerCase());
      if (all.length > 500 || new Set(all).size !== all.length || !options.length) enabled = false;
    }
    nodes.push(e);
    controls.push({shape:[position(e),type,e.id,e.getAttribute('name'),!!modals.length], kind,label,value,options,enabled});
  }
  return {view,nodes};
}"""


def _require(condition, reason="Offline page or control changed. Scan again."):
    if not condition:
        raise ValueError(reason)


def _bundle(source: Path) -> tuple[dict[str, bytes], str, str]:
    """Build a bounded, in-memory GET allowlist. No paths are joined to disk."""
    _require(source.is_file() and source.resolve() == source.absolute()
             and source.suffix.lower() in (*_HTML, ".zip"), "Expected a local HTML or ZIP file")
    with source.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    _require(0 < len(raw) <= _LIMIT, "Invalid offline package size")
    version = hashlib.sha256(raw).hexdigest()
    if source.suffix.lower() in _HTML:
        return {source.name: raw}, source.name, version
    files, seen, total = {}, set(), 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            _require(len(archive.infolist()) <= 4096, "Too many archive entries")
            for item in archive.infolist():
                name = item.orig_filename.removesuffix("/")
                total += item.file_size
                _require(total <= _LIMIT and not item.flag_bits & 1
                         and not stat.S_ISLNK(item.external_attr >> 16)
                         and not re.search(r"[\\:?#\x00-\x1f]", name)
                         and not {"", ".", ".."}.intersection(name.split("/"))
                         and name.casefold() not in seen, "Unsafe or ambiguous archive")
                seen.add(name.casefold())
                if not item.is_dir() and PurePosixPath(name).suffix.lower() in _MIME:
                    files[name] = archive.read(item)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as exc:
        raise ValueError("Cannot read offline package") from exc
    pages = [p for p in files if p.lower().endswith(_HTML)]
    candidates = [p for p in pages if PurePosixPath(p).name.lower() in ("index.html", "index.htm")] or pages
    _require(len(candidates) == 1, "Package needs one unambiguous HTML entry")
    entry = candidates[0]
    # A ZIP often wraps the application in a top-level folder.
    prefix = entry.removesuffix(PurePosixPath(entry).name)
    if prefix and all(p.startswith(prefix) for p in files):
        files = {p.removeprefix(prefix): data for p, data in files.items()}
        entry = entry.removeprefix(prefix)
    return files, entry, version


def _origin(profile: Path, version: str) -> str:
    profile.mkdir(parents=True, exist_ok=True)
    browser = profile / "chromium"
    marker = profile / "offline-origin"
    _require(profile.resolve() == profile.absolute() and browser.resolve() == browser.absolute()
             and marker.resolve() == marker.absolute(), "Profile redirects are not allowed")
    if not any(profile.iterdir()):
        token = secrets.token_hex(20)
        with marker.open("x", encoding="ascii") as stream:
            stream.write(version + "." + token)
        browser.mkdir()
    else:
        _require(marker.is_file() and marker.stat().st_size == 105 and browser.is_dir(),
                 "Not a BeeBridge offline profile")
        signature, _, token = marker.read_text(encoding="ascii").partition(".")
        _require(signature == version and re.fullmatch("[a-f0-9]{40}", token), "Offline package changed")
    return "https://" + token + ".invalid/"


def _identity(*parts):
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    return "w_" + hashlib.sha256(encoded).hexdigest()[:32]


class WebDriver:
    def __init__(self, source: Path, profile: Path, executable: Path):
        self._files, self._entry, version = _bundle(source)
        _require(executable.is_file(), "Missing Chromium headless shell")
        self._origin = _origin(profile, version)
        self._profile, self._executable = profile / "chromium", executable
        self._context = None
        if not getattr(_THREAD, "users", 0):
            _THREAD.engine = sync_playwright().start()
            _THREAD.users = 0
        _THREAD.users += 1
        self._engine = _THREAD.engine
        self.restart()

    def _asset(self, url):
        if not url.startswith(self._origin):
            return None
        path = unquote(urlsplit(url).path[1:])
        return path if path in self._files else None

    def _route(self, route):
        req = route.request
        path = self._asset(req.url)
        navigation = req.is_navigation_request()
        if req.method != "GET" or not path or (navigation and not path.lower().endswith(_HTML)):
            if navigation:
                self._blocked = True
            route.abort("blockedbyclient")
            return
        mime = _MIME[PurePosixPath(path).suffix.lower()]
        data = self._files[path]
        if mime.startswith("text/") and not re.search(br"charset\s*=", data[:1024], re.I):
            try:
                data.decode("utf8")
            except UnicodeDecodeError:
                # Leave legacy encodings to the browser's charset detection.
                route.fulfill(body=data, content_type=mime, headers=_HEADERS)
                return
            mime += "; charset=utf-8"
        route.fulfill(body=data, content_type=mime, headers=_HEADERS)

    def _dialog(self, dialog):
        if dialog.type != "alert":
            self._blocked = True
        else:
            self._note = "已关闭提示，须重开列表核验。Alert dismissed. Verify on the reopened list."
        dialog.dismiss()

    def _popup(self, page):
        self._blocked = True
        page.close()

    def _download(self, download):
        self._blocked = True
        download.cancel()

    def _check(self):
        _require(self._context and not self._blocked and self._context.pages == [self._page]
                 and self._asset(self._page.url) and len(self._page.frames) == 1,
                 "Untrusted page, dialog, download or navigation. Restart required.")

    def restart(self):
        _require(self._engine, "Driver closed")
        try:
            if self._context:
                self._context.close()
            self._blocked, self._note, self._known = False, "", {}
            ctx = self._context = self._engine.chromium.launch_persistent_context(
                self._profile, headless=True, executable_path=self._executable, chromium_sandbox=True,
                service_workers="block", accept_downloads=False, offline=True,
                viewport={"width": 1440, "height": 1000},
                args=["--disable-background-networking", "--disable-component-update", "--disable-sync",
                      "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND",
                      "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
            )
            _require(len(ctx.pages) == 1 and ctx.pages[0].url == "about:blank", "Unexpected initial page")
            self._page = ctx.pages[0]
            ctx.set_default_timeout(3500)
            ctx.route("**/*", self._route)
            ctx.add_init_script(_NO_PEERS)
            ctx.on("dialog", self._dialog)
            ctx.on("page", self._popup)
            self._page.on("download", self._download)
            self._page.goto(self._origin + quote(self._entry))
            self._check()
        except BaseException:
            self.close()
            raise

    def close(self):
        if self._engine is None:
            return
        try:
            if self._context:
                self._context.close()
        finally:
            self._engine = self._context = None
            _THREAD.users -= 1
            if not _THREAD.users:
                _THREAD.engine.stop()
                del _THREAD.engine

    def _snapshot(self, target=None, *, capture=False):
        self._check()
        snapshot = self._page.evaluate_handle(_OBSERVE, capture)
        try:
            view = snapshot.get_property("view")
            try:
                state = view.json_value()
            finally:
                view.dispose()
            self._check()
            controls = state["controls"]
            names = Counter((c["kind"], c["label"].casefold()) for c in controls)
            for c in controls:
                c["id"] = _identity(c.pop("shape"), c["kind"], c["label"])
            state["controls"] = [c for c in controls if names[c["kind"], c["label"].casefold()] == 1]
            for table in state["tables"]:
                table["id"] = _identity("table", table.pop("shape"), table["label"])
            if self._note:
                state["note"] = self._note
            if target is None:
                return state
            matches = [(i, c) for i, c in enumerate(controls) if c["id"] == target]
            _require(len(matches) == 1)
            i, current = matches[0]
            _require(current in state["controls"] and current["enabled"]
                     and self._known.get(target) == _identity(self._page.url, state))
            nodes = snapshot.get_property("nodes")
            try:
                return current, nodes.get_property(str(i)).as_element()
            finally:
                nodes.dispose()
        finally:
            snapshot.dispose()

    def scan(self):
        self._known = {}
        try:
            state = self._snapshot()
            # Bind actions to the full screen, independently of the mutable
            # dictionaries returned to the caller. Even a sibling edit matters.
            baseline = _identity(self._page.url, state)
            self._known = {c["id"]: baseline for c in state["controls"]}
            return state
        except Error:
            raise ValueError("Could not read the offline page") from None

    def capture(self) -> bytes:
        """Return a stable, non-sensitive viewport only. No file or input action."""
        self._check()
        page, url = self._page, self._page.url
        try:
            doc = page.evaluate_handle("() => document")
            try:
                before = self._snapshot(capture=True)
                png = page.screenshot(type="png", full_page=False, caret="initial")
                _require(before == self._snapshot(capture=True))
                _require(png == page.screenshot(type="png", full_page=False, caret="initial"))
                _require(before == self._snapshot(capture=True))
                _require(self._page is page and page.url == url and doc.evaluate("d => d === document"))
                self._check()
                return png
            finally:
                doc.dispose()
        except Error:
            raise ValueError("Restricted or unstable offline viewport") from None

    def perform(self, control_id, value):
        _require(type(control_id) is str and control_id in self._known and type(value) is str)
        try:
            current, element = self._snapshot(control_id)
            self._known = {}
            _require(element)
            try:
                kind = current["kind"]
                if kind == "button":
                    _require(value == "")
                    element.click()
                elif kind == "check":
                    _require(value in ("true", "false"))
                    element.set_checked(value == "true")
                elif kind == "select":
                    _require(value in current["options"])
                    element.select_option(label=value)
                else:
                    element.fill(value)
                    # Commit a change without tabbing into another action or
                    # scrolling the form to a previously off-screen button.
                    if element.evaluate("el => el === document.activeElement"):
                        self._page.locator("input:focus, textarea:focus").blur()
                self._check()
                if kind != "button":
                    after = [c for c in self._snapshot()["controls"] if c["id"] == control_id]
                    _require(len(after) == 1 and after[0]["value"] == value, "Input readback mismatch")
            finally:
                element.dispose()
        except Error:
            raise ValueError("Offline action could not be verified") from None
