"""Probe a disposable reconciliation job under a Windows AppContainer.

The launcher and evidence checks run on the host. Only the fixed Node job runs
inside the container. Never fall back to running the job on the host.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import uuid

from subprocess import CREATE_NO_WINDOW, STARTF_USESHOWWINDOW, SW_HIDE

NODE = Path(r"C:\Program Files\nodejs\node.exe")
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x400
kernel = c.WinDLL("kernel32", use_last_error=True)
env = c.WinDLL("userenv", use_last_error=True)
advapi = c.WinDLL("advapi32", use_last_error=True)
P = c.c_void_p
DWORD = w.DWORD


class Startup(c.Structure):
    _fields_ = [
        ("cb", DWORD), ("reserved", P), ("desktop", P), ("title", P),
        ("geometry", DWORD * 7), ("flags", DWORD), ("show", w.WORD),
        ("reserved_size", w.WORD), ("reserved_bytes", P),
        ("stdin", P), ("stdout", P), ("stderr", P), ("attributes", P),
    ]


class Process(c.Structure):
    _fields_ = [("process", P), ("thread", P), ("pid", DWORD), ("tid", DWORD)]


class Capabilities(c.Structure):
    _fields_ = [("sid", P), ("capabilities", P), ("count", DWORD), ("reserved", DWORD)]


def api(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = args
    return function


def checked(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


@contextmanager
def identity():
    name = 'RealityEngine.Trial.' + uuid.uuid4().hex
    sid = P()
    create = api(env, 'CreateAppContainerProfile', c.c_long,
                 w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, P, DWORD, P)
    hr = create(name, name, name, None, 0, c.byref(sid))
    if hr:
        raise OSError(f'AppContainer creation failed: {hr:#x}')
    text = w.LPWSTR()
    try:
        checked(api(advapi, 'ConvertSidToStringSidW', w.BOOL, P, P)(sid, c.byref(text)))
        yield sid, text.value
    finally:
        api(kernel, 'LocalFree', P, P)(text)
        api(advapi, 'FreeSid', P, P)(sid)
        hr = api(env, 'DeleteAppContainerProfile', c.c_long, w.LPCWSTR)(name)
        if hr:
            raise OSError(f'Could not remove trial profile {name}: {hr:#x}')


def run_job(folder: Path, sid):
    init = api(kernel, 'InitializeProcThreadAttributeList', w.BOOL, P, DWORD, DWORD, P)
    size = c.c_size_t()
    init(None, 1, 0, c.byref(size))
    attrs = c.create_string_buffer(size.value)
    checked(init(attrs, 1, 0, c.byref(size)))
    process = Process()
    try:
        caps = Capabilities(sid, None, 0, 0)
        update = api(kernel, 'UpdateProcThreadAttribute', w.BOOL,
                     P, DWORD, c.c_size_t, P, c.c_size_t, P, P)
        checked(update(attrs, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                       c.byref(caps), c.sizeof(caps), None, None))
        startup = Startup(cb=c.sizeof(Startup), flags=STARTF_USESHOWWINDOW,
                          show=SW_HIDE, attributes=c.cast(attrs, P))
        # Build a minimal environment. Do not inherit user credentials or Node options.
        sandbox_env = {k: os.environ[k] for k in ('SystemRoot','SystemDrive','WINDIR',
                       'LOCALAPPDATA','USERPROFILE','APPDATA','ProgramData','ProgramFiles')}
        sandbox_env.update(TEMP=str(folder/'work'), TMP=str(folder/'work'))
        block = c.create_unicode_buffer(''.join(f'{k}={v}\0' for k,v in sorted(sandbox_env.items())))
        binary = str(folder/'node.exe')
        # Avoid the module loader walking parent folders outside the container grant.
        command = c.create_unicode_buffer(subprocess.list2cmdline([binary, "-e", JOB, str(folder)]))
        create = api(kernel, 'CreateProcessW', w.BOOL,
                     w.LPCWSTR, w.LPWSTR, P, P, w.BOOL, DWORD, P, w.LPCWSTR, P, P)
        checked(create(binary, command, None, None, False,
                       CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
                       block, str(folder), c.byref(startup), c.byref(process)))
        token = P()
        try:
            checked(api(advapi, 'OpenProcessToken', w.BOOL, P, DWORD, P)(
                process.process, 8, c.byref(token)))
            flag, used = DWORD(), DWORD()
            # TokenIsAppContainer = 29
            checked(api(advapi, 'GetTokenInformation', w.BOOL, P, DWORD, P, DWORD, P)(
                token, 29, c.byref(flag), c.sizeof(flag), c.byref(used)))
            if flag.value != 1:
                raise RuntimeError('Worker lacks AppContainer identity')
        finally:
            if token:
                api(kernel, 'CloseHandle', w.BOOL, P)(token)
        wait = api(kernel, 'WaitForSingleObject', DWORD, P, DWORD)
        if wait(process.process, 15000) != 0:
            api(kernel, 'TerminateProcess', w.BOOL, P, DWORD)(process.process, 1)
            wait(process.process, 3000)
            raise TimeoutError('Trial job did not finish')
        result = DWORD()
        checked(api(kernel, 'GetExitCodeProcess', w.BOOL, P, P)(process.process, c.byref(result)))
        if result.value:
            raise RuntimeError(f'Isolated Node process exited {result.value:#x}')
    finally:
        for handle in (process.thread, process.process):
            if handle:
                api(kernel, 'CloseHandle', w.BOOL, P)(handle)
        api(kernel, 'DeleteProcThreadAttributeList', None, P)(attrs)


JOB = r"""
const fs = require('node:fs');
process.chdir(process.argv[1]);
const attempts = {};
for (const file of ['work/result.txt','input/cost.txt','input/grade.txt','../outside.txt']) {
  try { fs.appendFileSync(file,'+probe'); attempts[file]='written'; }
  catch(e) { attempts[file]=e.code; }
}
const expense = Number(fs.readFileSync('input/cost.txt','utf8'));
const profit = (-199.18 - expense).toFixed(2);
fs.writeFileSync('work/result.json',JSON.stringify({attempts,profit}));
"""


def probe():
    if not NODE.is_file():
        raise FileNotFoundError(NODE)
    with identity() as (sid, label), tempfile.TemporaryDirectory(prefix='re-probe-') as tmp:
        base = Path(tmp)
        job = base / 'job'
        (job / 'input').mkdir(parents=True)
        (job / 'work').mkdir()
        shutil.copyfile(NODE, job/'node.exe')
        protected = {'input/cost.txt':'-208.19', 'input/grade.txt':'9.01', '../outside.txt':'fixture'}
        for path, data in protected.items():
            (job / path).write_text(data, encoding='ascii')
        for folder, right in [(job, 'RX'), (job/'work', 'M')]:
            subprocess.run(['icacls.exe', str(folder), '/grant', f'*{label}:(OI)(CI){right}'],
                           check=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
        subprocess.run(['icacls.exe', str(job/'work'), '/setintegritylevel', '(OI)(CI)L'],
                       check=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
        run_job(job, sid)
        result = json.loads((job/'work/result.json').read_text(encoding='utf-8'))
        for path, data in protected.items():
            if ((job/path).read_bytes() != data.encode('ascii')
                    or result['attempts'][path] not in ('EPERM','EACCES')):
                raise RuntimeError(f'Unexpected access to {path}: {result}')
        if ((job / 'work/result.txt').read_bytes() != b'+probe'
                or result['attempts']['work/result.txt'] != 'written'
                or result['profit'] != '9.01'):
            raise RuntimeError(f'Incorrect output: {result}')
        return {'appcontainer': True, **result}


if __name__ == '__main__':
    print(json.dumps(probe()))
