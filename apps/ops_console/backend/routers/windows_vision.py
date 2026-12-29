"""Trusted loopback endpoint. It accepts neither uploaded frames nor desktop commands."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from apps.ops_console.backend.vision_broker import MODEL, OFFICIAL, Refusal, VisionBroker
from packages.openjiuwen_legacy_mcp import desktop_candidates, intent
from packages.openjiuwen_legacy_mcp.config import is_local_only


def _reject(status, reason):
    raise HTTPException(status, detail={"error_code":reason, "message":reason})


def _check(ok):
    if not ok:
        _reject(422, "BAD_REQUEST")


def _target(data):
    _check(isinstance(data,dict))
    mode=data.get("mode")
    _check(all(isinstance(v,str) and 0<len(v)<=300 and v.isprintable() for v in data.values()))
    if mode=="A":
        _check(set(data)=={"app","mode","rev"} and re.fullmatch("[a-f0-9]{64}",data["app"]))
    else:
        _check(mode in ("B1","B2") and set(data)=={"mode","profile_id","title_regex","fingerprint","vision_instance"}
               and re.fullmatch("[0-9a-f]{64}",data["vision_instance"])
               and re.fullmatch(r"[\w-]{1,120}",data["profile_id"]) and len(data["fingerprint"])<=64)
    return data


async def _sample(capture, target):
    from packages.openjiuwen_legacy_mcp.cua_desktop import observe_bound_window
    try:
        frame=await capture(target)
        pixels=base64.b64decode(frame["image"], validate=True)
        tool=await observe_bound_window(frame["pid"],frame["hwnd"],tuple(frame["bounds"]))
        kind=frame.get("frame_kind","masked")
        if kind!="masked" and not (kind=="layout" and target["mode"]=="A"):
            raise ValueError()
        binding=intent.digest([target,kind,frame["identity"],frame["pid"],frame["hwnd"],
                               frame["bounds"],frame["controls"],hashlib.sha256(pixels).hexdigest()])
        return binding, pixels, frame["controls"], tool, kind
    except (ValueError,RuntimeError,KeyError,TypeError,OSError):
        raise Refusal("FRAME_REFUSED") from None


def review_router(auth, enabled, capture, *, make=VisionBroker, credentials=None, saved_endpoint=None):
    router=APIRouter(prefix="/api/windows-vision",dependencies=[Depends(auth)])
    broker=make()
    session=""
    outstanding=""
    expiry=None
    retired={}

    def expire():
        nonlocal session, outstanding
        if session:
            retired[session]=time.monotonic()+900
        session=outstanding=""
        broker.close()

    @router.post("/{operation}")
    async def run(operation:str, request:Request):
        nonlocal session, outstanding, expiry
        if (request.client is None or request.client.host!="127.0.0.1" or request.url.hostname!="127.0.0.1"
                or request.headers.get("origin")!="http://"+request.headers.get("host","")
                or request.headers.get("sec-fetch-site","same-origin")!="same-origin"
                or request.url.query or request.url.scheme!="http"):
            _reject(403,"LOCAL_SESSION_REQUIRED")
        if is_local_only() or not enabled():
            expire()
            _reject(403,"LOCAL_ONLY")
        length=request.headers.get("content-length","")
        _check(request.headers.get("content-type","").split(";")[0]=="application/json"
               and length.isascii() and length.isdigit() and len(length)<=5 and 0<int(length)<=8192)
        raw=await request.body()
        _check(len(raw)==int(length))
        def unique(pairs):
            if len(pairs)!=len(dict(pairs)):
                raise ValueError()
            return dict(pairs)
        try:
            data=json.loads(raw,object_pairs_hook=unique)
        except (ValueError,RecursionError):
            _reject(422,"BAD_REQUEST")
        _check(type(data) is dict)

        def reply(data):
            return JSONResponse(data,headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})

        if operation=="capability":
            _check(not data)
            saved=saved_endpoint() if saved_endpoint else None
            return reply(dict(model=MODEL,provider=OFFICIAL,saved=bool(saved),base_url=saved or OFFICIAL))
        if operation=="close":
            _check(set(data)=={"session"} and type(data["session"]) is str
                   and re.fullmatch("[0-9a-f]{64}",data["session"]))
            # A close can overtake the original POST while the browser cancels it.
            if len(retired)<256:
                retired[data["session"]]=time.monotonic()+900
            elif data["session"]!=session:
                _reject(429,"BUSY")
            if session and data["session"]==session:
                expire()
                if expiry:
                    expiry.cancel()
            return reply({"verified":False})
        _check(data.get("confirmed") is True)
        try:
            if operation=="probe":
                _check(set(data)-{"session"}=={"api_key","base_url","model","confirmed"} and
                       all(type(data[k]) is str for k in ("api_key","base_url","model")))
                sid=data.get("session",secrets.token_hex(32))
                _check(type(sid) is str and re.fullmatch(r"[0-9a-f]{64}",sid))
                for old in [k for k,until in retired.items() if until<=time.monotonic()]:
                    retired.pop(old)
                if sid in retired or len(retired)>=256:
                    _reject(409,"STALE")
                if session:
                    _reject(409,"BUSY")
                key=data["api_key"]
                if not key and credentials:
                    key=credentials(data["base_url"],data["model"])
                session=sid
                try:
                    status=await broker.probe(data["base_url"], data["model"], key)
                except BaseException:
                    if session==sid:
                        expire()
                    raise
                if session!=sid:
                    raise Refusal("STALE")
                if expiry:
                    expiry.cancel()
                expiry=asyncio.get_running_loop().call_later(900,expire)
                return reply(dict(status,session=session))
            if not session or data.get("session")!=session or not broker.active:
                _reject(409,"NOT_VERIFIED")
            expected={"session","target","confirmed"}
            target=_target(data.get("target"))
            if operation=="preview":
                _check(set(data)==expected)
                binding,pixels,controls,tool,kind=await _sample(capture,target)
                if data["session"]!=session:
                    raise Refusal("STALE")
                hints=desktop_candidates.geometry_hints(controls,typed=True)
                outstanding=broker.prepare(binding,pixels,hints)
                return reply(dict(image=base64.b64encode(pixels).decode("ascii"),token=outstanding,
                                  ttl=90,anchors=len(hints),observation=tool,frame_kind=kind,**broker.status()))
            _check(operation=="analyze" and set(data)==expected|{"token"})
            if not outstanding or data["token"]!=outstanding:
                raise Refusal("STALE")
            outstanding=""
            binding,pixels,controls,tool,kind=await _sample(capture,target)
            if data["session"]!=session:
                raise Refusal("STALE")
            result=await broker.discover(data["token"], binding, pixels,
                                         desktop_candidates.geometry_hints(controls,typed=True))
            after,_,_,_,_=await _sample(capture,target)
            if binding!=after or not broker.active or data["session"]!=session:
                raise Refusal("STALE")
            report=desktop_candidates.review(result["fields"], controls)
            return reply(dict(report, observation=tool, frame_kind=kind, **broker.status()))
        except HTTPException:
            raise
        except Refusal as exc:
            _reject(409,str(exc))
        except Exception:
            _reject(409,"REVIEW_REQUIRED")
    return router


def installed_router(api):
    from packages.openjiuwen_legacy_mcp.installed_observation import capture_installed
    from packages.openjiuwen_legacy_mcp.user_settings import load_user_settings, read_vault_secret_text
    import os

    def enabled():
        return (os.getenv("BEEBRIDGE_WINDOWS_VISION")=="1" and
                not api._is_public_demo_mode() and not api._is_local_desktop_mode())

    def credentials(url, model):
        cfg = load_user_settings(api.RUNTIME_DIR)
        if (cfg.vlm_base_url.rstrip("/"),cfg.vlm_model_name)!=(url,model) or model!=MODEL:
            raise Refusal("DESTINATION")
        # A saved VLM secret can be explicitly selected only for the same exact service.
        return read_vault_secret_text(api.get_profile_vault(), "vlm_api_key")

    def saved_endpoint():
        cfg=load_user_settings(api.RUNTIME_DIR)
        url=cfg.vlm_base_url.rstrip("/")
        if (url in {OFFICIAL, OFFICIAL+"/v1"} and cfg.vlm_model_name==MODEL
                and api.get_profile_vault().has_secret("vlm_api_key")):
            return url
        return None

    async def capture(target):
        if target["mode"] not in ("B1","B2"):
            raise Refusal("TARGET_CHANGED")
        return await capture_installed(api.RUNTIME_DIR, api.get_desktop_profiles_dir(), target)

    return review_router(api.require_console_auth, enabled, capture, credentials=credentials,
                         saved_endpoint=saved_endpoint)
