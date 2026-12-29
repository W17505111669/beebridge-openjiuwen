"""Only immutable, locally installed copies are eligible. No launch paths from HTTP."""
from hashlib import sha256
from pathlib import Path
import os


def sources(inbox:Path):
    if not inbox.is_dir() or inbox.resolve()!=inbox:
        raise ValueError("INBOX")
    items={}
    for file in sorted(inbox.iterdir()):
        if (file.suffix.lower() not in {".exe",".zip",".html",".htm"} or not file.is_file()
                or file.resolve()!=file or file.stat().st_nlink!=1 or file.name.startswith(".")
                or not file.name.isprintable() or not 0<file.stat().st_size<=64*1024*1024):
            continue
        version=sha256(file.read_bytes()).hexdigest()
        if version not in items:
            kind="desktop" if file.suffix.lower()==".exe" else "web"
            items[version]=dict(id=version,version=version,kind=kind,name=file.name)
            if kind=="desktop":
                from .nocode_grid import NATIVE_POLICY, accessibility_config
                payload=file.read_bytes()
                if sha256(payload).hexdigest()!=version:
                    raise ValueError("TARGET_CHANGED")
                profile=accessibility_config(payload)
                items[version]["policy"]=NATIVE_POLICY+":"+(sha256(profile).hexdigest() if profile else "native")
    return items


class LocalProvider:
    def __init__(self,inbox,executable,desktop="",data=None):
        self.inbox=Path(inbox).absolute()
        self.offline=executable
        self.desktop=desktop
        self.private_input = bool(desktop and os.name=="nt" and os.getenv("BB_PRIVATE_CUA")=="1")
        self.data=data
        self.installed=sources(self.inbox)

    def catalog(self):
        live=sources(self.inbox)
        return [dict(a) for k,a in self.installed.items() if live.get(k)==a]

    def create(self,app,directory):
        if app not in self.catalog() or directory.resolve()!=directory:
            raise ValueError("TARGET_CHANGED")
        path=self.inbox/app["name"]
        business=directory.name=="workspace"
        if self.data is not None:
            # Chromium and legacy Win32 both create long filenames under the
            # profile. Keep program state out of the console package tree.
            ident=sha256((app["id"]+"/"+directory.name).encode()).hexdigest()[:32]
            directory=self.data/ident
            if directory.resolve()!=directory:
                raise ValueError("TARGET_CHANGED")
        if app["kind"]=="web":
            from .nocode_web import WebDriver
            if not self.offline:
                raise ValueError("MISSING_BROWSER")
            return WebDriver(path,directory,self.offline)
        if os.name!="nt" or not self.desktop:
            raise ValueError("NO_DESKTOP")
        from .nocode_native import NativeDriver
        from .nocode_windows import launch
        tag=app["id"]+("-business" if business else "-learn")
        return NativeDriver(lambda:launch(directory,tag,self.desktop,path,app["version"]),
                            isolated_views=self.private_input)
