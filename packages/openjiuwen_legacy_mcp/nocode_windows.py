"""Windows sandbox for an explicitly selected local portable executable.
An isolated desktop is provisioned before running the console worker.
No network capabilities, child processes, global clipboard or operator profile.
"""
import ctypes as c
from ctypes import wintypes as w
import subprocess
import os
import json
import uuid
import shutil
import time
from hashlib import sha256
import win32security as sec
import win32job as job
import win32con as wc
import win32api as wa
import win32process as wp
import win32event as we
import win32file as wf
from contextlib import contextmanager
import pywintypes
from .nocode_grid import NATIVE_POLICY, accessibility_config
from . import desktop_diagnostics as diagnostics


def require(value):
    if not value:
        raise RuntimeError("Invalid local application boundary")


kernel=c.WinDLL("kernel32",use_last_error=True)
envlib=c.WinDLL("userenv",use_last_error=True)
adv=c.WinDLL("advapi32",use_last_error=True)
P=c.c_void_p
D=w.DWORD
W=w.LPWSTR
SIZE=c.c_size_t
class Caps(c.Structure):
    _fields_=[("sid",P),("caps",P),("num",D),("reserved",D)]
class Startup(c.Structure):
    _fields_=[("cb",D),("reserved0",W),("desktop",W),("title",W),
      ("x",D),("y",D),("xsize",D),("ysize",D),("xchars",D),("ychars",D),("fill",D),
      ("flags",D),("show",w.WORD),("reserved1",w.WORD),("reserved2",P),
      ("stdin",P),("stdout",P),("stderr",P),("attrs",P)]
class Proc(c.Structure):
    _fields_=[("proc",P),("thread",P),("pid",D),("tid",D)]

def ok(success):
    if not success:
        raise c.WinError(c.get_last_error())
def check_token(proc):
    h=P()
    ok(adv.OpenProcessToken(P(proc),8,c.byref(h)))
    try:
        proof={}
        for kind,key in [(29,"container"),(30,"capabilities")]:
            buf=c.create_string_buffer(16384)
            ok(adv.GetTokenInformation(h,kind,buf,len(buf),c.byref(D())))
            proof[key]=D.from_buffer(buf).value
        verified = proof == {"container":1,"capabilities":0}
        diagnostics.record(permission_verified=verified)
        if not verified:
            diagnostics.stopped("ADMISSION_FAILED")
        require(verified)
        return proof
    finally:
        kernel.CloseHandle(h)

def profilename(desktop,tag):
    return "BeeStudio."+uuid.uuid5(uuid.NAMESPACE_OID,desktop+tag).hex

def new_desktop_security(desktop,tags):
    me=sec.GetTokenInformation(sec.OpenProcessToken(wa.GetCurrentProcess(),wc.TOKEN_QUERY),sec.TokenUser)[0]
    acl="D:P(A;;GA;;;"+sec.ConvertSidToStringSid(me)+")"
    for tag in tags:
        sid=P()
        require(envlib.DeriveAppContainerSidFromAppContainerName(W(profilename(desktop,tag)),c.byref(sid))==0)
        string=W()
        ok(adv.ConvertSidToStringSidW(sid,c.byref(string)))
        acl+="(A;;0xc7;;;"+string.value+")"
        kernel.LocalFree(string)
        adv.FreeSid(sid)
    sa=pywintypes.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR=sec.ConvertStringSecurityDescriptorToSecurityDescriptor(acl+"S:(ML;;NW;;;LW)",1)
    return sa

def grant_temp(path,sid):
    require(path.resolve()==path and path.name=="bin" and not list(path.iterdir()))
    sd=sec.GetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,sec.DACL_SECURITY_INFORMATION)
    acl=sd.GetSecurityDescriptorDacl()
    acl.AddAccessAllowedAceEx(sec.ACL_REVISION,3,0x1301bf,sec.ConvertStringSidToSid(sid))
    sec.SetNamedSecurityInfo(str(path),sec.SE_FILE_OBJECT,sec.DACL_SECURITY_INFORMATION,None,None,acl,None)

@contextmanager
def launch(folder,tag,desktop,path,expected):
    require(desktop.startswith("BeeStudio_") and len(desktop)==42)
    require(folder.resolve()==folder and path.resolve(strict=True)==path and path.suffix.lower()==".exe")
    name=profilename(desktop,tag)
    version = sha256(path.read_bytes()).hexdigest()
    if version != expected:
        diagnostics.stopped("ADMISSION_FAILED")
    require(version == expected)
    diagnostics.record(program_version_sha256=version)
    sid=P()
    hr=envlib.CreateAppContainerProfile(W(name),W(name),W("BeeBridge offline workspace"),None,0,c.byref(sid))
    if hr:
        diagnostics.stopped("ADMISSION_FAILED")
        raise OSError("Cannot create isolated profile")
    try:
        string=W()
        ok(adv.ConvertSidToStringSidW(sid,c.byref(string)))
        label=string.value
        kernel.LocalFree(string)
        yield from run_program(folder,desktop,label,sid,path,expected)
    finally:
        adv.FreeSid(sid)
        require(envlib.DeleteAppContainerProfile(W(name))==0)


@contextmanager
def _locked_config(exe, image, *, new):
    """Pin the one permitted config for the entire process lifetime."""
    contents = accessibility_config(image)
    if contents is None:
        yield None
        return
    file = exe.with_suffix(exe.suffix + ".config")
    require(file.resolve() == file)
    if new:
        with file.open("xb") as stream:
            stream.write(contents)
    require(file.is_file())
    handle = wf.CreateFile(str(file), wc.GENERIC_READ, wc.FILE_SHARE_READ, None,
                           wc.OPEN_EXISTING, wf.FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        info = wf.GetFileInformationByHandle(handle)
        require(not info[0] & wc.FILE_ATTRIBUTE_REPARSE_POINT and info[7] == 1)
        require(wf.GetFileSize(handle) == len(contents)
                and wf.ReadFile(handle, len(contents)) == (0, contents))
        yield file
    finally:
        handle.Close()


def run_program(folder,desktop,label,sid,path,expected):
    dest=folder/"bin"
    work=dest/"data"/"client"
    exe=work/path.name
    new = not dest.exists()
    if new:
        dest.mkdir(parents=True)
        grant_temp(dest,label)
        work.mkdir(parents=True)
        shutil.copyfile(path,exe)
    else:
        # The worker gets a fresh SID on a later operator session. Grant it
        # only this product-created isolated program folder.
        require(dest.resolve()==dest and work.resolve()==work and exe.resolve()==exe)
        require(all(f.resolve()==f and f.stat().st_nlink==1 for f in dest.rglob("*") if f.is_file()))
        sd=sec.GetNamedSecurityInfo(str(dest),sec.SE_FILE_OBJECT,sec.DACL_SECURITY_INFORMATION)
        acl=sd.GetSecurityDescriptorDacl()
        account=sec.ConvertStringSidToSid(label)
        if not any(acl.GetAce(i)[2]==account for i in range(acl.GetAceCount())):
            acl.AddAccessAllowedAceEx(sec.ACL_REVISION,3,0x1301bf,account)
            sec.SetNamedSecurityInfo(str(dest),sec.SE_FILE_OBJECT,sec.DACL_SECURITY_INFORMATION,None,None,acl,None)
    require(exe.resolve()==exe and exe.stat().st_nlink == 1)
    image = exe.read_bytes()
    require(sha256(image).hexdigest()==expected)
    with _locked_config(exe, image, new=new) as config:
        del image
        require(not any(f.suffix.lower() in (".dll",".config",".exe") and f not in (exe,config)
                        for f in dest.rglob("*")))
        yield from _start(folder,desktop,label,sid,dest,work,exe,expected,config)


def _start(folder,desktop,label,sid,dest,work,exe,expected,config):
    profile=dest/"scratch"
    require(profile.resolve()==profile)
    profile.mkdir(exist_ok=True)
    env={k:v for k,v in os.environ.items() if k.upper() in "SYSTEMROOT WINDIR SYSTEMDRIVE PROGRAMFILES PROGRAMFILES(X86) PROGRAMW6432 PROCESSOR_ARCHITECTURE NUMBER_OF_PROCESSORS OS".split()}
    env.update({k:str(profile) for k in "TEMP TMP LOCALAPPDATA APPDATA HOME USERPROFILE".split()})
    env.update(PATH=env["SYSTEMROOT"]+r"\System32;"+env["SYSTEMROOT"])
    block=c.create_unicode_buffer("\0".join(k+"="+v for k,v in sorted(env.items()))+"\0\0")
    args=[str(exe)]
    cmd=c.create_unicode_buffer(subprocess.list2cmdline(args))
    pi=Proc()
    si=Startup()
    si.cb=c.sizeof(si)
    si.desktop=desktop
    size=SIZE()
    kernel.InitializeProcThreadAttributeList(None,1,0,c.byref(size))
    attrs=c.create_string_buffer(size.value)
    ok(kernel.InitializeProcThreadAttributeList(attrs,1,0,c.byref(size)))
    si.attrs=c.addressof(attrs)
    caps=Caps(sid,None,0,0)
    group=job.CreateJobObject(None,"StudioBee"+uuid.uuid4().hex)
    limits=job.QueryInformationJobObject(group,job.JobObjectExtendedLimitInformation)
    limits["BasicLimitInformation"].update(LimitFlags=job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE|job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS,ActiveProcessLimit=1)
    job.SetInformationJobObject(group,job.JobObjectExtendedLimitInformation,limits)
    job.SetInformationJobObject(group,job.JobObjectBasicUIRestrictions,dict(UIRestrictionsClass=0xFE))
    try:
        ok(kernel.UpdateProcThreadAttribute(attrs,0,SIZE(0x20009),c.byref(caps),SIZE(c.sizeof(caps)),None,None))
        flags=0x80000|0x400|0x4 # extended startup, Unicode environment, suspended until confinement verified
        started = time.monotonic()
        created = kernel.CreateProcessW(W(str(exe)),cmd,None,None,0,flags,block,W(str(work)),c.byref(si),c.byref(pi))
        if not created:
            failure = c.WinError(c.get_last_error())
            diagnostics.record(process_created=False, process_create_ms=round((time.monotonic()-started)*1000))
            diagnostics.stopped("PROCESS_CREATE_FAILED")
            raise failure
        diagnostics.record(process_created=True, process_create_ms=round((time.monotonic()-started)*1000))
        hp=pywintypes.HANDLE(pi.proc)
        ht=pywintypes.HANDLE(pi.thread)
        try:
            job.AssignProcessToJobObject(group,hp)
            proof=check_token(pi.proc)
            proof.update(pid=pi.pid,label=label,desktop=desktop,exe=str(exe),hash=expected,job_limit=1)
            proof.update(policy=NATIVE_POLICY, accessibility_sha256=sha256(config.read_bytes()).hexdigest() if config else None)
            (folder/("profile-%s.json"%pi.pid)).write_text(json.dumps(proof,indent=2),"utf8")
            wp.ResumeThread(ht)
            yield pi.pid,hp
        finally:
            try:
                if we.WaitForSingleObject(hp,0)==wc.WAIT_TIMEOUT:
                    try:
                        wa.TerminateProcess(hp,0)
                    except pywintypes.error:
                        if we.WaitForSingleObject(hp,5000)==wc.WAIT_TIMEOUT:
                            raise
                    require(we.WaitForSingleObject(hp,5000)!=wc.WAIT_TIMEOUT)
            finally:
                ht.Close()
                hp.Close()
    finally:
        group.Close()
        kernel.DeleteProcThreadAttributeList(attrs)
