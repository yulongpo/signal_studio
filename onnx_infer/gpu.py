"""ONNX Runtime forward pass with whole-run CPU fallback in auto mode."""

from collections import Counter
from contextlib import ExitStack
import os
from pathlib import Path
from time import perf_counter

import numpy as np
import onnxruntime as ort

from config import FFT, FRAMES, read_json
from spectrum import WINDOW_STARTS, model_input

CUDA = "CUDAExecutionProvider"
CPU = "CPUExecutionProvider"
HEADS = ["hm", "bw", "off"]


def _forward(spectra, model, output, provider):
    options = ort.SessionOptions()
    options.enable_profiling = True
    options.profile_file_prefix = str(output / ("ort-cuda" if provider == CUDA else "ort-cpu"))
    options.intra_op_num_threads = 2 if provider == CUDA else 6
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    if provider not in ort.get_available_providers():
        raise RuntimeError(f"{provider} is absent from this ONNX Runtime build")
    if provider == CUDA:
        options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    session = ort.InferenceSession(
        str(model), options,
        providers=[(CUDA, {"device_id": "0", "use_tf32": "0"})] if provider == CUDA else [CPU],
    )
    try:
        if session.get_providers()[0] != provider:
            raise RuntimeError(f"ONNX Runtime did not initialize {provider}")
        session.disable_fallback()
        inputs = session.get_inputs()
        if len(inputs) != 1 or inputs[0].name != "spectrum" or inputs[0].type != "tensor(float)":
            raise ValueError("Unexpected ONNX input")
        output_heads = np.empty((len(WINDOW_STARTS), 3, FFT // 4), dtype=np.float32)
        elapsed = 0.0
        for index in range(0, len(WINDOW_STARTS), 2):
            starts = WINDOW_STARTS[index:index + 2]
            batch = model_input(spectra, starts)
            started = perf_counter()
            heads = session.run(HEADS, {"spectrum": batch})
            elapsed += perf_counter() - started
            for head, destination in zip(heads, output_heads[index:index + len(starts)].transpose(1, 0, 2), strict=True):
                if head.shape != (len(starts), 1, 1, FFT // 4) or head.dtype != np.float32:
                    raise ValueError("Unexpected ONNX output shape or dtype")
                destination[:] = head[:, 0, 0]
            if index % 40 == 0:
                print(f"{provider} windows {index + len(starts)}/{len(WINDOW_STARTS)}", flush=True)
        if not np.isfinite(output_heads).all():
            raise ValueError("Nonfinite ONNX output")
        provider_options = session.get_provider_options()[provider]
    finally:
        profile = Path(session.end_profiling())
        del session
    nodes = Counter(
        (event["args"]["provider"], event["args"]["op_name"])
        for event in read_json(profile)
        if event.get("cat") == "Node" and "provider" in event.get("args", {})
    )
    wrong = [(actual, op) for actual, op in nodes if actual != provider]
    if not any(actual == provider and "Conv" in op for actual, op in nodes) or wrong:
        raise RuntimeError(f"Profiling did not confirm {provider} model compute: {wrong}")
    return output_heads, {
        "version": ort.__version__, "provider": provider, "options": provider_options,
        "profile": profile.name, "inferenceSeconds": elapsed,
        "nodeExecutions": {f"{provider}/{op}": n for (provider, op), n in sorted(nodes.items())},
    }


def infer(spectra, model, dll_dir, output, device="auto"):
    reason = None
    if device != "cpu":
        try:
            with ExitStack() as context:
                if dll_dir:
                    context.enter_context(os.add_dll_directory(str(dll_dir)))
                    ort.preload_dlls(directory=str(dll_dir), msvc=False)
                else:
                    ort.preload_dlls()
                heads, evidence = _forward(spectra, model, output, CUDA)
            return heads, {**evidence, "requestedDevice": device, "fallbackReason": None}
        except Exception as error:
            if device == "cuda":
                raise
            reason = str(error)
            print(f"CUDA attempt failed. Restarting on CPU: {reason}", flush=True)
    heads, evidence = _forward(spectra, model, output, CPU)
    return heads, {**evidence, "requestedDevice": device, "fallbackReason": reason}
