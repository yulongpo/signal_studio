# FFSCN ONNX 对照验证

本项目独立读取 DAT，使用 ONNX Runtime 运行 FFSCN 13 阶模型。Python 与 C++ 共用模型配置、粗检测定义和两种精修口径。C++ 单头文件接入、Python 离线运行、标签导出和随包 DAT 联通验收见 [移植与测试说明](cpp/PORTING.md)。

## 环境

本机使用 Python 3.13 x64。下面的命令从仓库根目录执行，虚拟环境和运行产物放在 `out/tasks/onnx-infer/`。

```powershell
& D:/profiles/anaconda/python.exe -m venv out/tasks/onnx-infer/.venv
$python = 'out/tasks/onnx-infer/.venv/Scripts/python.exe'
& $python -m pip install -r onnx_infer/requirements.txt
```

`--device auto` 优先 CUDA，失败后从第 0 窗用 CPU 重跑。`--device cuda` 要求 GPU，`--device cpu` 直接使用 CPU。用 `--cuda-dll-dir` 指定已配套的 CUDA 13 和 cuDNN 9 DLL。

## 复现

1. 构建 Release 的 `SignalStudioDetectionBenchmark`。基准使用同目录下的软件检测 worker 和活动引擎包，并在隔离工程内正式提交后重开工程核对。

   ```powershell
   cmake --build --preset vs2026-qt611-release --target SignalStudioDetectionBenchmark
   ```

2. 运行基准、独立 Python 推理和逐条对照。每次复现用一个新的输出目录。

   ```powershell
   $case = 'out/tasks/onnx-infer/recheck'
   & $python -B onnx_infer/native.py --output $case
   & $python -B onnx_infer/run.py --input "$case/IQ_Fs60000000_Fc0_Bw60000000_1s.dat" --device cuda --bandwidth-mode refined --output "$case/python"
   & $python -B onnx_infer/compare.py --python "$case/python" --reference $case --output "$case/parity"
   ```

可直接运行 `run.py --output <目录>` 完成纯 Python 推理。默认从指定的 HY DAT 读取前 240,000,000 字节。也可以通过 `--input` 传入同格式 DAT，通过 `--model` 指定同一权重对应的 ONNX 文件。60 MHz 采样率由代码设置。模型文件 SHA-256 必须与此次验证的活动包一致。

默认保留粗带宽。`--bandwidth-mode all` 在一次成功推理后输出粗检测、原版精修和保留粗带宽的精修三组结果。

## 输出与判定

- `python/result.json` 和 `python/result.csv` 保存 Python 检测记录。JSON 同时保存每条记录的观测范围和活动段。CSV 展开活动段，时间无法定位的记录写为观测行。
- `software/benchmark.ssproj` 和 `software/publication.json` 保存 Signal Studio 的隔离工程与正式发布记录。`parity/software-results.json` 和 `parity/software-results.csv` 提供与 Python 同结构的结果。
- `parity/comparison.json` 记录门槛、逐条匹配、未匹配记录、CUDA 节点证据和 199 个窗口的模型头对照。两个结果集合需完全一一匹配。允许每端时间误差 3000 样本、每端频率误差 1 个 FFT bin、置信度绝对误差 0.001，且时间精修状态一致。对照未通过时返回退出码 1。
- 正式结果中缺少置信度的融合记录需在两边同时为空。对照工具额外检查融合前各轨迹的时频范围、精修状态、平均和最高置信度。
