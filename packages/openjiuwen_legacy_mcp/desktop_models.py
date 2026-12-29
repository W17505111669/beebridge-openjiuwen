"""Desktop model routing, bounded completion and independent capability checks."""
from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .config import is_local_only
from .user_settings import validate_endpoint_url


# In-memory proof for one endpoint, model, and credential. Never persist the digest.
_probes = {}


def probe_state(target, config, result=None):
    import hashlib
    import time
    if not config:
        return "unconfigured"
    url, model, key = config
    identity = (url, model, hashlib.sha256(key.encode()).digest())
    if result is not None:
        _probes[target] = (identity, result, time.monotonic())
    row = _probes.get(target)
    if not row or row[0]!=identity or time.monotonic()-row[2]>3600:
        return "untested"
    return "verified" if row[1] else "failed"


def flash_mode():
    return os.getenv("BEEBRIDGE_DESKTOP_FLASH")=="1" and not is_local_only()


def flash_key(root, new=None):
    """Windows user-scoped model credential, separate from demo and inherited secrets."""
    import win32crypt
    path = root / "desktop-model.dpapi"
    if new is not None:
        if not new.strip():
            raise ValueError("empty credential")
        encrypted = win32crypt.CryptProtectData(new.strip().encode(), "BeeBridge desktop model", None, None, None, 1)
        root.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix("."+secrets.token_hex(8)+".tmp")
        tmp.write_bytes(encrypted)
        os.replace(tmp, path)
    if not path.is_file():
        return ""
    return win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1].decode()


def inference_options(url, model, *, deliberate=False):
    if url.startswith("https://api.deepseek.com/") and model=="deepseek-flash":
        return {"thinking":{"type":"enabled" if deliberate else "disabled"}}
    return {}


def endpoint(settings, secret, allow_remote, target="llm", *, fallback=True):
    """Use the configured loopback model without ever forwarding a remote credential."""
    base = validate_endpoint_url(getattr(settings, target+"_base_url", "") or os.getenv(target.upper()+"_BASE_URL", ""))
    name = getattr(settings, target+"_model_name", "") or os.getenv(target.upper()+"_MODEL_NAME", "")
    if flash_mode() and (base.rstrip("/") != "https://api.deepseek.com" or name!="deepseek-flash"):
        return None
    parsed = urlsplit(base)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if not local and (is_local_only() or not allow_remote or not base):
        model = os.getenv("BEEBRIDGE_LOCAL_VISION_MODEL", "")
        if not fallback or not re.fullmatch(r"[\w./:-]{1,100}", model):
            return None
        return "http://127.0.0.1:11434/v1/chat/completions", model, ""
    if (not base or not name or parsed.username or parsed.password or parsed.query or parsed.fragment
            or "\\" in base or (not local and (parsed.scheme != "https" or not secret or secret.startswith("your_")))):
        return None
    return base.rstrip("/") + "/chat/completions", name, "" if local else secret


def image_url(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(stream.getvalue()).decode("ascii")
    return {"type":"image_url", "image_url":{"url":url}}


def challenge(target):
    if target == "vlm":
        from PIL import Image, ImageDraw, ImageFont
        digits = "".join(secrets.choice("23456789") for _ in range(5))
        image = Image.new("RGB", (392, 168), "white")
        try:
            font = ImageFont.truetype("consolab.ttf", 88)
        except OSError:
            font = ImageFont.load_default(size=72)
        ImageDraw.Draw(image).text((196, 84), digits, fill="black", anchor="mm", font=font)
        return [image_url(image), {"type":"text","text":"只输出图片中的五位数字，不要解释。"}], lambda s: s.strip() == digits
    a, b = secrets.randbelow(80)+10, secrets.randbelow(8)+1

    def check(text):
        try:
            result = json.loads(text)
            return result == {"answer":a+b} and type(result["answer"]) is int
        except (TypeError, ValueError, RecursionError):
            return False

    return f'计算 {a} + {b}。仅返回一个 JSON 对象，唯一键为 answer，值为整数。', check


@dataclass(frozen=True)
class ToolCall:
    name: str
    call_id: str = ""


class InvalidToolRequest(ValueError):
    """Carry only metering information when an untrusted tool response fails validation."""
    def __init__(self,tokens):
        super().__init__("unapproved tool request")
        self.tokens=tokens


def _parse_tools(message, schemas) -> tuple[ToolCall,...]:
    calls=message["tool_calls"]
    if not schemas or not isinstance(calls,list) or not 1<=len(calls)<=len(schemas):
        raise ValueError("unexpected tool count")
    allowed={s["function"]["name"] for s in schemas}
    seen=set()
    batch=[]
    for item in calls:
        function=item["function"]
        name=function["name"]
        call_id=item["id"]
        if (item.get("type")!="function" or not isinstance(call_id,str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",call_id) or call_id in seen
                or name not in allowed or not isinstance(function["arguments"],str)
                or json.loads(function["arguments"])!={}):
            raise ValueError("unapproved tool request")
        seen.add(call_id)
        allowed.remove(name)
        batch.append(ToolCall(name,call_id))
    return tuple(batch)


async def completion(config, messages, *, limit=96, timeout=18, transport=None, tools=None, json_mode=False,
                     deliberate=False, temperature=0.0, capture=None):
    url, model, key = config
    headers = {"Authorization":"Bearer "+key} if key else {}
    body = dict(model=model, messages=messages, max_tokens=limit, stream=False)
    body.update(inference_options(url, model, deliberate=deliberate))
    if body.get("thinking",{}).get("type")!="enabled":
        body["temperature"]=temperature
    if tools:
        body.update(tools=tools,tool_choice="auto")
    elif json_mode:
        body["response_format"]={"type":"json_object"}
    async with httpx.AsyncClient(timeout=timeout, transport=transport, trust_env=False, follow_redirects=False) as client:
        async with client.stream("POST", url, headers=headers, json=body) as response:
            response.raise_for_status()
            raw = bytearray()
            async for block in response.aiter_bytes(chunk_size=16384):
                raw.extend(block)
                if len(raw) > 131072:
                    raise ValueError("response too long")
    data = json.loads(raw)
    top = data["choices"][0]
    message=top["message"]
    usage = data.get("usage") or {}
    tokens = usage.get("total_tokens") if isinstance(usage,dict) else None
    tokens = tokens if type(tokens) is int and 0 <= tokens < 1_000_000 else None
    if capture is not None:
        capture(message.get("content"),status="received",tokens=tokens,finish=top.get("finish_reason"))
    if top.get("finish_reason") in {"length","content_filter"}:
        raise ValueError("truncated response")
    if message.get("tool_calls"):
        try:
            return _parse_tools(message,tools),tokens
        except (ValueError,KeyError,TypeError,AttributeError,RecursionError):
            raise InvalidToolRequest(tokens) from None
    text = message["content"].strip()
    if not text:
        raise ValueError("missing completion")
    return text,tokens
