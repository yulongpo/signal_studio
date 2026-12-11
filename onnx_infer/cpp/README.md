# C++ FFSCN ONNX 推理

本目录是独立 CMake 工程。可执行文件从 DAT 读取 IQ，经 CPU 分帧、ONNX Runtime 推理、解码、跟踪、精修和融合，直接写出 JSON 与 CSV。运行需要 ONNX 模型、ONNX Runtime DLL 和 MSVC 运行库。CUDA 模式还需要与 ORT 匹配的 CUDA 和 cuDNN DLL。

单头文件 API 的一次调用返回粗检测、原版精修和保留粗带宽的精修。移植包包含该接口、源码、模型、运行库、Python 离线工具及 1 秒联通测试 DAT。接入步骤、测试命令、验收阈值与排查见 [移植与测试说明](PORTING.md)。

本实现固定复现 FFSCN 13 阶、131072 点的 1 秒验证配置。输入为无头小端交替 int16 IQ，按 60 MHz 和中心频率 0 Hz 读取前 240,000,000 字节。模型按活动版本的 ONNX SHA-256 核对，共推理 199 个窗口，批量 2，最后一批 1 窗。

## 构建

使用独立安装的 Visual Studio 2019 Build Tools，v142 工具集和 x64 主机／目标。以下命令从仓库根目录运行。

```powershell
& ./onnx_infer/cpp/get-headers.ps1
cmake -S onnx_infer/cpp -B out/tasks/onnx-infer/cpp-build -G 'Visual Studio 16 2019' -A x64 -T 'v142,host=x64'
$tools = 'C:/Program Files (x86)/Microsoft Visual Studio/2019/BuildTools/VC/Tools/MSVC/14.29.30133/bin/HostX64/x64'
cmake --build out/tasks/onnx-infer/cpp-build --config Release -- /p:PreferredToolArchitecture=x64 "/p:CLToolPath=$tools" "/p:LinkToolPath=$tools"
```

头文件来自 [ONNX Runtime 1.27.0](https://github.com/microsoft/onnxruntime/releases/tag/v1.27.0)、固定版本的 [PocketFFT](https://github.com/mreineck/pocketfft/tree/2b80f5e8f323e5c5f5aa8f4f579265d9c364728d) 与 [nlohmann/json 3.12.0](https://github.com/nlohmann/json/releases/tag/v3.12.0)。可用 `-DFFSCN_DEPS=<目录>` 指向其他准备好的头文件目录。

## 推理

```powershell
$exe = './out/tasks/onnx-infer/cpp-build/Release/ffscn_onnx.exe'
$iq = 'D:/project/HY_交付/HYSignalGen_Windows/data/IQ_Fs59999999_Bw5999999920260707201237.dat'
$model = 'D:/project/HY/01RadioAI/ffscn_model/ffscn_d13_t10_f131072.onnx'
$out = 'out/tasks/onnx-infer/cpp-example'
& $exe --input $iq --model $model --output $out --ort-dir 'out/toolchains/onnx-infer-cpp/gpu-runtime' --cuda-dll-dir '<CUDA 和 cuDNN DLL 目录>' --device auto
```

`--ort-dir` 指向 ONNX Runtime 原生 DLL 目录。CUDA 版需包含 `onnxruntime.dll`、`onnxruntime_providers_shared.dll` 和 `onnxruntime_providers_cuda.dll`。如果系统已能加载匹配的 CUDA DLL，可省略 `--cuda-dll-dir`。

- `auto` 优先 CUDA。发生 CUDA 初始化、模型执行或执行凭证验证错误时，从第 0 窗改走 CPU。报告记录实际 provider 和回退原因。
- `cuda` 要求模型运行在 CUDA，FP32 且关闭 TF32。失败时以非零退出码结束。
- `cpu` 直接使用 CPU Execution Provider。

默认 `--bandwidth-mode coarse` 保留跟踪后、精修前的带宽，沿用频率精修所得的中心频率。样本能量定位使用该频段。融合后的活动段采用所包含粗检测频段的包络宽度。频带边缘以平移保持带宽。使用 `--bandwidth-mode refined` 可以复现原版带宽精修。

每次运行指定新目录。正式输出为 `result.json` 和 `result.csv`，并保留模型头、逐窗候选、融合前轨迹以及各记录的粗频段。与早期 Python 参照逐条验收时，C++ 应选择 `--bandwidth-mode refined`。

两种模式完成后用以下命令对照。工具也导出粗检测框，其时间范围来自跟踪后的名义模型窗。若传入同源 CSV 标注，另按一对一时频 IoU ≥ 0.5 统计三组的匹配结果。

```powershell
python -B onnx_infer/cpp/compare_bandwidth.py --refined '<原版精修输出目录>' --preserved '<保留粗带宽输出目录>' --output '<对照输出目录>' --figure
```

## Python 标签与可视化

工具独立读取结果所对应的 DAT，并校验 1 秒前缀的 SHA-256。生成 `labels.xlsx` 和 `detections.png`。标签沿用七列格式，中心频率保留相对 0 MHz 的有符号坐标，类型列留空。图中叠加活动段检测框，右侧为局部放大。Python 工具与 C++ 推理程序分别运行。

```powershell
python -m pip install -r onnx_infer/cpp/requirements-tools.txt
python -B onnx_infer/cpp/export_detections.py --result "$out/result.json" --output "$out/exports"
python -B onnx_infer/cpp/compare_reference.py --cpp $out --python out/tasks/onnx-infer/run-01/python-verified --output "$out/python-comparison.json"
```

如 DAT 移动，可为导出命令加 `--iq <DAT路径>`。对照工具同时检查输入和参数身份、逐窗模型头与候选、融合前以及最终活动段。带宽头以 4 个 FFT bin 为一个单位，按 1 个实际 bin 检查宽度误差，并单独统计更严格的数值偏差。最终时界每端允许 3000 样本，频界每端允许 1 个 FFT bin，置信度绝对差最多 0.001，精修状态和空值规则须一致。
