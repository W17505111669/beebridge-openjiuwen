"""Local, append-only discovery bundles. No secrets, headers, provider reasoning or request bodies."""
from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import logging
import os
from pathlib import Path
import re
import threading
from time import monotonic
from uuid import uuid4

from filelock import FileLock

log=logging.getLogger(__name__)
_SCAN=re.compile(r"\d{8}-\d{6}-\d{6}-[0-9a-f]{12}")


def _atomic(path, data):
    part=path.with_name("."+uuid4().hex+".tmp")
    try:
        with part.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(part,path)
    finally:
        part.unlink(missing_ok=True)


def _safe_reply(text):
    # Preserve the public answer, including malformed JSON and repeated detections.
    if not isinstance(text,str):
        return ""
    text=re.sub(r"(?is)<think(?:ing)?>.*?(?:</think(?:ing)?>|\Z)","",text)
    return re.sub(r"(?i)\bbearer\s+[a-z0-9._~-]+|\bsk-[a-z0-9_-]{16,}","[redacted]",text)


def png_data(image):
    stream=io.BytesIO()
    image.save(stream,format="PNG")
    return stream.getvalue()


class ScanArchive:
    def __init__(self, runtime, profile="", mode="layout"):
        now=datetime.now(timezone.utc).astimezone()
        self.id=now.strftime("%Y%m%d-%H%M%S-%f-")+uuid4().hex[:12]
        self.base=Path(runtime)/"recognition"
        self.path=self.base/self.id
        self.lock=threading.RLock()
        self.failed=False
        self.ready=False
        self.info=dict(scan_id=self.id,created=now.isoformat(timespec="milliseconds"),
                       profile=re.sub(r"[^\w.-]","_",str(profile))[:100],mode=mode,
                       status="scanning",calls=[],files=[])
        try:
            self.base.mkdir(parents=True,exist_ok=True)
            if self.base.resolve().parent!=Path(runtime).resolve():
                raise OSError("unexpected archive location")
            self.path.mkdir(exist_ok=False)
            self.ready=True
            self.update()
        except OSError:
            self.error()

    def error(self):
        self.failed=True
        log.warning("Recognition bundle incomplete (%s)",self.id)

    def _write(self, filename, payload):
        if not self.ready:
            return
        try:
            _atomic(self.path/filename,payload)
        except OSError:
            self.error()
            return
        if filename!="scan.json" and filename not in self.info["files"]:
            self.info["files"].append(filename)

    def file(self,name,data):
        if not re.fullmatch(r"[a-z0-9_-]+\.(?:png|json|html)",name):
            raise ValueError("invalid artifact name")
        with self.lock:
            self._write(name,data)

    def update(self,**fields):
        with self.lock:
            self.info.update(fields)
            self.info["archive_incomplete"]=self.failed
            try:
                payload=json.dumps(self.info,ensure_ascii=False,indent=2,allow_nan=False)
            except (ValueError,TypeError,RecursionError):
                self.error()
                return
            self._write("scan.json",payload.encode("utf8","backslashreplace"))

    def call(self,stage,model):
        """Commit the public provider message before parsing, filtering, or correlating it."""
        with self.lock:
            key=f"{len(self.info['calls'])+1:02d}-{stage}"
            row=dict(stage=stage,model=re.sub(r"[^\w/.:-]","",str(model))[:80],
                     status="requested",file=key+".json")
            self.info["calls"].append(row)
            self.update()
        started=monotonic()

        def record(content=None,*,status=None,tokens=None,finish=None):
            with self.lock:
                if content is not None:
                    self.info.setdefault("responses",{})[key]=_safe_reply(content)
                if status:
                    row["status"]=status
                if type(tokens) is int:
                    row["tokens"]=tokens
                if finish in ("stop","length","content_filter","tool_calls"):
                    row["finish"]=finish
                row["ms"]=round((monotonic()-started)*1000)
                message=dict(row,content=self.info.get("responses",{}).get(key))
                self.file(row["file"],json.dumps(message,ensure_ascii=False,indent=2).encode("utf8","backslashreplace"))
                self.update()
        return record

    def publish(self,**fields):
        """A broken report must not destroy the model result or the native controls."""
        self.update(**fields)
        if not self.ready:
            return
        try:
            from .desktop_region_report import report_html, index_html
            self.file("report.html",report_html(self.info).encode("utf8"))
            self.update()
            with FileLock(str(self.base/".index.lock"),timeout=3):
                items=[]
                for folder in sorted(self.base.iterdir(),reverse=True):
                    if (not _SCAN.fullmatch(folder.name) or folder.resolve().parent!=self.base.resolve()
                            or not (folder/"report.html").is_file()):
                        continue
                    try:
                        summary=json.loads((folder/"scan.json").read_text("utf8"))
                        if isinstance(summary,dict) and summary.get("scan_id")==folder.name:
                            items.append({k:summary.get(k) for k in
                                          ("scan_id","created","profile","mode","status","summary")})
                    except (OSError,ValueError):
                        continue
                _atomic(self.base/"index.html",index_html(items).encode("utf8"))
        except Exception:
            self.error()
            self.update()
