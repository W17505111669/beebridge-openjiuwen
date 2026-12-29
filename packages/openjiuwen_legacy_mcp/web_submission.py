"""One approved Web action, compared with the browser's serialized POST before forwarding."""
from __future__ import annotations

from dataclasses import dataclass, replace
from email import policy
from email.errors import UndecodableBytesDefect
from email.parser import BytesParser
from hashlib import sha256
from pathlib import Path
import re
import unicodedata
from urllib.parse import parse_qsl, urljoin, urlsplit

from .intent import web_target
from .schemas import TargetSystemProfile

RESERVED_WRITES = frozenset({"/expense/void", "/expense/submit", "/expense/api/submit"})
_BUSINESS_FIELD = re.compile(
    r"amount|price|total|payment|payee|vendor|supplier|account|taxid|idempotency|ticketno|orderno"
    r"|金额|单价|合计|收款|付款|账户|账号|供应商|税号|单号"
)


def write_paths_for(profile: TargetSystemProfile) -> frozenset[str]:
    return RESERVED_WRITES.union(urlsplit(urljoin(profile.base_url + "/", path)).path
                                 for path in profile.write_endpoint_paths)


def _protected_default(name: str, profile: TargetSystemProfile) -> bool:
    normalized = re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", name).casefold())
    if _BUSINESS_FIELD.search(normalized):
        return True
    return any(f.key == profile.amount_field_key and name in {f.key, *f.aliases}
               for f in profile.custom_fields)


async def native_defaults(page, *, registration: bool) -> dict[str, str]:
    """Fingerprint successful controls of a single self-posting HTML form before editing.

    Do not dispatch a formdata event, sample autofilled credentials, or return live
    token values. The transient verification digest exists only on the action tab.
    """
    return await page.evaluate(
        """async registering => {
          if (document.forms.length !== 1 || !globalThis.crypto?.subtle) return {};
          const form = document.forms[0];
          if (form.method !== 'post' || form.action !== location.href) return {};
          const entries = new Map();
          for (const el of form.elements) {
            if (!el.name || el.matches(':disabled') ||
                !['INPUT','TEXTAREA','SELECT'].includes(el.tagName) ||
                ['submit','reset','image','button'].includes(el.type)) continue;
            if (['checkbox','radio'].includes(el.type) && !el.checked) continue;
            if (el.type === 'select-multiple' && !el.selectedOptions.length) continue;
            if (entries.has(el.name) || el.type === 'select-multiple') return {};
            const value = el.value;
            if (el.type === 'file') {
              if (!el.files.length) entries.set(el.name, 'empty-file');
              continue;
            }
            if (el.name === '__RequestVerificationToken') {
              if (el.type !== 'hidden' || !value) return {};
              if (registering) {
                entries.set(el.name, 'per-page');
                continue;
              }
            }
            if (value && (el.type === 'password' || !(el.readOnly ||
                ['hidden','color','radio','select-one','range'].includes(el.type)))) continue;
            const bytes = new TextEncoder().encode(value);
            const digest = await crypto.subtle.digest('SHA-256', bytes);
            const hex = Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2,'0')).join('');
            entries.set(el.name, (el.readOnly ? 'readonly' : el.type) + ':' + hex);
          }
          return Object.fromEntries(entries);
        }""", registration)


@dataclass(frozen=True)
class Upload:
    name: str
    content: bytes

    @property
    def digest(self):
        return sha256(self.content).hexdigest()

    @classmethod
    def read(cls, path: str):
        source = Path(path).expanduser()
        return cls(source.name, source.read_bytes())


def _browser_disposition(part) -> bool:
    """Chromium uses literal UTF-8 inside quoted multipart file names (RFC 7578)."""
    defects = part["Content-Disposition"].defects
    if not defects:
        return True
    if any(not isinstance(issue, UndecodableBytesDefect) for issue in defects):
        return False
    raw = next(value for key, value in part.raw_items() if key.lower() == "content-disposition")
    # Accept only the unambiguous browser form, with valid UTF-8 and no folded
    # headers, duplicate parameters, controls, or alternative encodings.
    decoded = raw.encode("ascii", "surrogateescape").decode("utf-8")
    match = re.fullmatch(r'form-data; name="([^"\\\x00-\x1f\x7f]+)"; filename="([^"\\\x00-\x1f\x7f]+)"', decoded)
    return bool(match and not match[2].isascii() and
                match.groups() == (part.get_param("name", header="content-disposition"), part.get_filename()))


def _fields(content_type: str, raw: bytes) -> list[tuple[str, str | Upload]]:
    media, _, params = content_type.partition(";")
    if media.lower() == "application/x-www-form-urlencoded":
        if params.strip().lower() not in ("", "charset=utf-8"):
            raise ValueError("Unknown form encoding")
        return parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True, errors="strict")
    if media.lower() != "multipart/form-data":
        raise ValueError("Unsupported request format")
    message = BytesParser(policy=policy.strict).parsebytes(
        b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + raw)
    if not message.is_multipart() or message.preamble or message.epilogue:
        raise ValueError("Malformed multipart form")
    pairs = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if (part.get_content_disposition() != "form-data" or not name or part.is_multipart()
                or part.get("Content-Transfer-Encoding") or len(part.get_all("Content-Disposition")) != 1
                or not _browser_disposition(part)):
            raise ValueError("Ambiguous multipart form")
        content = part.get_payload(decode=True)
        filename = part.get_filename()
        pairs.append((name, Upload(filename, content) if filename is not None else content.decode("utf-8")))
    return pairs


@dataclass(frozen=True)
class FormSubmission:
    endpoint: str
    operation: str
    target: str
    reference: str
    fields: tuple[tuple[str, str | Upload], ...]
    rowid: str = ""
    document_url: str = ""
    defaults: tuple[tuple[str, str], ...] = ()

    @classmethod
    def create(cls, profile: TargetSystemProfile, origin: str, payload: dict, uploads: dict):
        stock = {"legacy-expense-portal": "/expense/submit", "internal-expense-ticket": "/expense/api/submit"}
        paths = profile.write_endpoint_paths
        path = stock.get(profile.profile_id) or (paths[0] if len(paths) == 1 else "")
        endpoint = urljoin(origin + "/", path)
        if (not path or path not in paths or not endpoint.startswith(origin + "/")
                or urlsplit(endpoint).fragment or urlsplit(endpoint).path == "/expense/void"):
            raise PermissionError("No unique trusted entry endpoint")
        fields = []
        seen = set()
        if profile.custom_fields:
            for field in profile.custom_fields:
                name = field.aliases[0] if field.aliases else field.key
                if not name or name in seen:
                    raise PermissionError("Ambiguous form field mapping")
                seen.add(name)
                value = payload.get(field.key)
                if value in (None, "", []) or value is False:
                    if field.required:
                        raise PermissionError("Required field missing")
                    continue
                if field.field_type == "file":
                    values = uploads.get(field.key)
                    if not values:
                        raise PermissionError("Missing approved file bytes")
                elif field.field_type == "checkbox":
                    values = ("on",)
                else:
                    values = value if field.multiple and isinstance(value, list) else [value]
                    values = tuple(str(v) for v in values)
                fields.extend((name, v) for v in values)
        else:
            for key, aliases in (("idempotency_key", profile.idempotency_field_aliases),
                                 ("vendor", profile.entity_field_aliases), ("amount", profile.amount_field_aliases),
                                 ("tax_id", profile.secondary_field_aliases)):
                if not aliases or not aliases[0] or aliases[0] in seen or not str(payload.get(key) or "").strip():
                    raise PermissionError("Incomplete form mapping")
                seen.add(aliases[0])
                fields.append((aliases[0], str(payload[key])))
        defaults = profile.native_post_defaults
        if defaults and (profile.profile_id in stock or endpoint != origin + profile.entry_path
                         or not profile.custom_fields or not fields):
            raise PermissionError("Browser defaults require a self-posting custom form with declared inputs")
        explicit = {name for name, _ in fields}
        if any(_protected_default(name, profile) for name in defaults if name not in explicit):
            raise PermissionError("A protected field cannot be submitted as a page default")
        return cls(endpoint, "SUBMIT", web_target(profile.profile_id),
                   str(payload.get("idempotency_key", "")).strip(), tuple(fields),
                   document_url=origin + profile.entry_path if profile.profile_id not in stock else "",
                   defaults=tuple(defaults.items()))

    async def bind_defaults(self, page):
        if not self.defaults:
            return self
        if page.url != self.document_url:
            raise PermissionError("Unexpected form location")
        observed = await native_defaults(page, registration=False)
        declared = {name for name, _ in self.fields}
        fixed = []
        for name, expected in self.defaults:
            if name in declared:
                continue  # A user-provided value always takes precedence and must match exactly.
            value = observed.get(name, "")
            if name == "__RequestVerificationToken" and expected == "per-page":
                if not value.startswith("hidden:"):
                    raise PermissionError("Missing page verification field")
            elif not value or value != expected:
                raise PermissionError("The registered form defaults have changed")
            fixed.append((name, value))
        return replace(self, defaults=tuple(fixed))

    @classmethod
    def void(cls, origin: str, key: str, rowid: str):
        return cls(origin + "/expense/void", "VOID_OWNED", "legacy-expense-portal", key, (("id", rowid),), rowid)

    def bound(self, action) -> bool:
        return (action.kind == ("CREATE" if self.operation == "SUBMIT" else "VOID_OWNED")
                and action.key == ("local", self.target, self.operation, self.reference)
                and (not self.rowid or self.rowid == action.original))

    def is_write_url(self, url: str) -> bool:
        path = urlsplit(url).path
        return path == urlsplit(self.endpoint).path or path in RESERVED_WRITES

    def opens_entry(self, request, page) -> bool:
        """The first document GET may share a POST path. No later form GET is a read."""
        return (self.operation == "SUBMIT" and self.document_url == request.url
                and urlsplit(self.document_url).path == urlsplit(self.endpoint).path
                and urlsplit(self.document_url).path not in RESERVED_WRITES
                and request.method == "GET" and request.resource_type == "document"
                and request.is_navigation_request() and request.frame is page.main_frame
                and request.redirected_from is None)

    async def prevent_post_replay(self, page):
        """Chromium can repeat a POST on a redirect without a second page.route call."""
        if getattr(page, "_beebridge_post_guard", None):
            return
        session = await page.context.new_cdp_session(page)

        async def check(event):
            params = {"requestId": event["requestId"]}
            if event["request"]["method"] == "POST" and event.get("responseStatusCode") in (307, 308):
                page._beebridge_post_redirect_blocked = True
                await session.send("Fetch.failRequest", {**params, "errorReason": "BlockedByClient"})
            else:
                await session.send("Fetch.continueRequest", params)

        page._beebridge_post_redirect_blocked = False
        session.on("Fetch.requestPaused", check)
        await session.send("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Response"}]})
        page._beebridge_post_guard = session

    def accepts(self, request) -> bool:
        if request.method != "POST" or request.url != self.endpoint or not self.fields:
            return False
        try:
            content_type = request.headers.get("content-type", "")
            actual = _fields(content_type, request.post_data_buffer or b"")
            if self.defaults:
                if not request.is_navigation_request() or request.frame.parent_frame is not None:
                    return False
                remaining = dict(self.defaults)
                explicit = []
                for name, value in actual:
                    if name not in remaining:
                        explicit.append((name, value))
                        continue
                    fingerprint = remaining.pop(name)
                    if fingerprint == "empty-file":
                        urlencoded = content_type.partition(";")[0].lower() == "application/x-www-form-urlencoded"
                        if value != ("" if urlencoded else Upload("", b"")):
                            return False
                    elif not isinstance(value, str) or sha256(value.encode()).hexdigest() != fingerprint.partition(":")[2]:
                        return False
                if remaining:
                    return False
                actual = explicit
            # Ignore unrelated ordering only. Preserve duplicate counts and multi-value order.
            return sorted(actual, key=lambda p: p[0]) == sorted(self.fields, key=lambda p: p[0])
        except Exception:
            # Parsing errors are intentionally opaque. Never log the request body or raw field values.
            return False
