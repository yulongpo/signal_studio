"""Run one real-IQ-derived spectrum batch per engine through the unpacked production worker."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import uuid
import numpy as np


def packet(kind, seq, payload, req, data=b"", shape=None):
    header = dict(protocolVersion=1, type=kind, sequence=str(seq), requestId=str(uuid.uuid4()),
                  payload=payload, runId=req["runId"], fileId=req["sourceIdentity"]["fileId"],
                  projectGeneration=req["sourceIdentity"]["projectGeneration"])
    if shape:
        header["binary"] = dict(byteLength=len(data), dtype="float32", byteOrder="little",
                                shape=shape, sha256=hashlib.sha256(data).hexdigest())
    control = json.dumps(header, separators=(",", ":")).encode()
    return struct.pack("<I", len(control)) + control + data


def verify(directory, request_file, profile, frames, bins):
    req = json.loads(request_file.read_text(encoding="utf-8-sig"))
    src = req["sourceIdentity"]
    fmt = src["sampleFormat"]
    if (fmt["encoding"], fmt["byteOrder"], fmt["iqLayout"], fmt["channels"]) != ("I16", "le", "iq", 1):
        raise ValueError("The acceptance fixture must be a single interleaved little-endian I16 IQ stream")
    path = directory / "detection-models" / profile / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    req.update(modelManifestPath=str(path), modelSha256=manifest["engine"]["sha256"], runId=str(uuid.uuid4()))
    is_scn = profile == "scn-max-psd-v1"
    req["profile"].update(id=profile, name=profile, backend="Scn" if is_scn else "TensorRt",
                          fftSize=bins, modelFrames=frames, modelHopFrames=5, maximumPsdOnly=is_scn)
    req["spectrumMode"] = 2 if is_scn else 0
    with open(src["path"], "rb") as iq:
        iq.seek(int(fmt["headerBytes"]))
        raw = np.fromfile(iq, dtype="<i2", count=frames*bins*2).reshape(frames, bins, 2)
    samples = (raw[:,:,0].astype(float)+1j*raw[:,:,1])/32768
    fft = np.fft.fftshift(np.fft.fft(samples*np.hanning(bins), axis=1), axes=1)
    spectra = (20*np.log10(np.maximum(abs(fft)/bins, 1e-12))).astype("<f4")
    data = spectra.tobytes()
    wire = packet("begin", 1, req, req)
    wire += packet("batch", 2, {"windows":[{"windowId":"0"}]}, req, data, [1,1,frames,bins])
    wire += packet("completed", 3, {}, req)
    env = os.environ.copy()
    system = Path(os.environ["SystemRoot"])
    env["PATH"] = os.pathsep.join(map(str, (system/"System32",system)))
    proc = subprocess.run([str(directory / "SignalStudioDetectionWorker.exe")], cwd=directory, env=env,
                          input=wire, capture_output=True, timeout=120)
    if proc.returncode:
        raise RuntimeError((proc.returncode, proc.stderr.decode(errors="replace")))
    offset = 0
    replies = []
    while offset < len(proc.stdout):
        size, = struct.unpack_from("<I", proc.stdout, offset)
        offset += 4
        reply = json.loads(proc.stdout[offset:offset+size])
        offset += size
        desc = reply.get("binary", {})
        blob = proc.stdout[offset:offset+desc.get("byteLength",0)]
        offset += len(blob)
        if desc and (not blob or hashlib.sha256(blob).hexdigest() != desc["sha256"]):
            raise RuntimeError("invalid raw heads")
        replies.append(reply)
    if [r["type"] for r in replies] != ["ready","result","completed"] or not replies[1].get("binary"):
        raise RuntimeError([r["payload"].get("message",r["type"]) for r in replies])
    payload = replies[1]["payload"]
    return dict(profile=profile, backend=payload["backend"], source=src["path"], frames=frames, bins=bins,
                rawHeadShape=replies[1]["binary"]["shape"], modelEvidence=payload["modelEvidence"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    output = [verify(args.directory.resolve(), args.request, *profile)
              for profile in (("ffscn-gui-iq-v1",10,65536),("scn-max-psd-v1",16,32768))]
    args.report.write_text(json.dumps(output, indent=2, ensure_ascii=False),encoding="utf-8")
    for item in output:
        print("PASS", item["profile"], item["rawHeadShape"])
