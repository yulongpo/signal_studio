"""Test the extracted release on Windows. Python and NumPy are verification-host tools."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import zipfile

import win32con
import win32gui
import win32process

def window_for(pid, predicate, timeout=30):
    until = time.monotonic() + timeout
    seen = []
    while time.monotonic() < until:
        seen = []
        def collect(handle, _):
            if win32gui.IsWindowVisible(handle) and win32process.GetWindowThreadProcessId(handle)[1] == pid:
                seen.append((handle,win32gui.GetWindowText(handle)))
        win32gui.EnumWindows(collect, None)
        for hwnd, title in seen:
            if predicate(title):
                return hwnd
        time.sleep(0.12)
    raise RuntimeError(("window not found", seen))


def save_and_exit(exe, project, raw, env):
    proc = subprocess.Popen([str(exe), "--software-renderer", "--project", str(project),
                             "--iq-file", str(raw)], cwd=exe.parent, env=env)
    try:
        hwnd = window_for(proc.pid, lambda t: "Signal Studio" in t and "授权" not in t)
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        question = window_for(proc.pid, lambda t: "未保存的工程修改" in t)
        # Activate the normal Save default in this process's own close dialog.
        win32gui.PostMessage(question, win32con.WM_KEYDOWN, win32con.VK_RETURN, 1)
        win32gui.PostMessage(question, win32con.WM_KEYUP, win32con.VK_RETURN, 0xC0000001)
        if proc.wait(timeout=40) != 0:
            raise RuntimeError("project save/close failed")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def verify(args):
    archive, out = args.archive.resolve(), args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    with zipfile.ZipFile(archive) as z:
        paths = [Path(info.filename) for info in z.infolist()]
        if any(p.is_absolute() or ".." in p.parts or p.drive for p in paths):
            raise ValueError("invalid archive entry")
        programs = sorted(p.name for p in paths if p.suffix.lower()==".exe")
        if programs != ["SignalStudio.exe","SignalStudioDetectionWorker.exe"]:
            raise ValueError(programs)
        if any(p.name.casefold() == "signalstudio.lic" for p in paths):
            raise ValueError("The green package must not include an activation file")
        z.extractall(out/"unpacked")
    directory, = (out/"unpacked").iterdir()
    exe = directory / "SignalStudio.exe"
    env = {k:v for k,v in os.environ.items() if not k.startswith(("QT_","QML"))}
    system = Path(os.environ["SystemRoot"])
    env["PATH"] = os.pathsep.join(map(str,(system/"System32",system)))
    env["QT_QPA_PLATFORM"] = "windows"
    passed = []
    def record(label):
        passed.append(label)
        (out/"checks.json").write_text(json.dumps(passed,ensure_ascii=False,indent=2),encoding="utf-8")
        print("PASS",label,flush=True)
    def gui(label, flags):
        path = out/(label+".json")
        run = subprocess.run([str(exe),*flags,"--render-report",str(path)],env=env,cwd=directory,
                             capture_output=True,timeout=95)
        if run.returncode:
            raise RuntimeError((label,run.returncode,run.stderr.decode(errors="replace")[-600:]))
        return json.loads(path.read_text(encoding="utf-8-sig"))
    record("zip contains exactly the GUI and worker executables; complete CRC-checked extraction")
    screens = gui("screens",["--list-screens"])
    native = [s for s in screens if s["pixelSize"]==[3840,2160] and s["devicePixelRatio"]==1.5]
    display = ["--screen","4k","--full-screen","--verify-4k-150"] if len(native)==1 else []
    request = json.loads(args.request.read_text(encoding="utf-8-sig"))
    src = request["sourceIdentity"]
    if src["sampleRateHz"] != 20e6 or src["centerFrequencyHz"] != 0:
        raise ValueError("expected 20 MS/s, 0 Hz baseband acceptance fixture")
    raw = out/"Portable_FS20Msps_FC0MHz_BW20MHz.iq"
    with open(src["path"],"rb") as wav:
        wav.seek(int(src["sampleFormat"]["headerBytes"]))
        raw.write_bytes(wav.read(4*1024*1024))
    assert raw.stat().st_size==4*1024*1024
    options = ["--smoke-test",*display]
    report = gui("wideband-real-software",["--iq-file",str(raw),"--psd-view","--software-renderer",*options])
    assert report["pass"] and report["activeFile"]["realIq"] and report["captureHasVisibleContent"]
    record("real IQ wideband PSD and software rendering")
    report = gui("narrowband-software",["--narrowband-demo","--verify-narrowband-pages","--acceptance-symbol-rate","1000000","--software-renderer",*options])
    assert report["pass"] and report["narrowbandPagesVerified"]
    assert {page["pageIndex"] for page in report["narrowbandPages"]} == set(range(5))
    record("narrowband CPU DDC and five software-rendered pages on embedded IQ")
    if display:
        report = gui("wideband-gpu",["--iq-file",str(raw),"--require-gpu",*options])
        assert report["pass"] and report["hardwareRenderer"] and report["fourK150Verified"]
        record("native 4K / 150% QRhi GPU rendering")
    fixture = args.project.resolve()
    target = out/"project"
    target.mkdir()
    project = target/fixture.name
    shutil.copy2(fixture,project)
    assets = fixture.with_name(fixture.name+".assets")
    if assets.exists(): shutil.copytree(assets,target/assets.name)
    before = json.loads(project.read_text(encoding="utf-8-sig"))
    save_and_exit(exe,project,raw,env)
    after = json.loads(project.read_text(encoding="utf-8-sig"))
    assert before["projectId"]==after["projectId"] and len(after["state"]["files"])==len(before["state"]["files"])+1
    record("project edit saved by the native close dialog")
    report = gui("project-reopened",["--project",str(project),"--software-renderer",*options])
    assert report["pass"] and report["activeFile"]["name"]==raw.name and report["activeFile"]["realIq"]
    record("saved project reopened with the added IQ source")
    subprocess.run([os.sys.executable,"-B",str(Path(__file__).with_name("verify-portable-models.py")),
                    str(directory),str(args.request),str(out/"models.json")],check=True,timeout=180)
    record("FFSCN and SCN GPU forwards returned verified raw heads")
    print(out,flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("archive","request","project","output"):
        p.add_argument(name,type=Path)
    verify(p.parse_args())
