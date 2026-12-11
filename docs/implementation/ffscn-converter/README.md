# FFSCN 引擎转换工具

独立程序 `SignalStudioFfscnConverter.exe`：把 FFSCN PyTorch 权重转换为
TensorRT FP32 动态引擎，并生成可被 Signal Studio 检测链路加载的
`manifest.json`（schema v2, adaptationVersion 2）。

该工具不依赖 Signal Studio 主程序，也不读取或改写工程文件；默认只写入
用户选择的输出目录。只有用户在界面中显式点击“安装到程序目录”并确认后，
才会把引擎和清单复制到部署目录的 `detection-models/` 下：`down_nums=11`
写入 `ffscn-gui-iq-v1-d11/`，`down_nums=13` 写入
`ffscn-hy-131072-v1/`，默认的 `ffscn-gui-iq-v1/` 不会被覆盖。随后调用
主程序的包校验 API 复核，并以原子写入把该包记录为当前 FFSCN 引擎。

启动时会自动发现本机 TensorRT 目录：已保存的目录有效则沿用；否则依次检查
`TENSORRT_ROOT` 等环境变量、Python 解释器对应的 `site-packages`（含
`tensorrt/`）、conda/venv 前缀，以及仓库内已释放的
`out/tasks/wideband-detection/M3/assets/runtime/tensorrt-10.11`。输出目录
默认与权重文件所在目录一致；用户手动编辑输出目录后，该目录固定，不再随
权重变化。

## 构成

| 文件 | 作用 |
| --- | --- |
| `tools/ffscn_converter/main.cpp` | Qt Widgets 入口、`--script` 覆盖 |
| `tools/ffscn_converter/converter_window.{h,cpp}` | 界面、参数校验、Python 子进程、报告解析、安装门禁 |
| `tools/detection/ffscn_convert.py` | 权重检查、架构识别、ONNX 导出、TRT 构建、精度自检、清单与报告 |
| `tools/detection/ffscn_architecture.py` | 仅凭权重键/形状识别 FFSCN 架构并构建模型 |
| `tools/detection/model_ffscn.py` | 参数化的 FFSCN 图，默认值保持 epoch-1200 兼容 |
| `tests/ffscn_converter_tests.cpp` | 报告/参数/安装门禁与窗体默认值测试 |
| `tools/ffscn_converter/resources/` | 专属图标 SVG、多尺寸 PNG、ICO、qrc 与 Windows rc |
| `scripts/render-ffscn-converter-icon.py` | 可重复生成图标资源的脚本（Pillow） |

运行后任务栏、Alt-Tab 与标题栏使用专属图标（频谱柱 → 箭头 → 芯片），
与主程序品牌图标区分；资源随 exe 内嵌，不需要 windeployqt 额外复制。

## 架构识别

不把检查点 SHA 固定为 `acd997...`（epoch-1200）。工具从 `state_dict` 的
`neck.FPN_0.latlayers.<n>.weight`、backbone 特征下标、SE 压缩通道和 head
通道形状推断：

- `down_nums` = latlayer 数量 + 2，范围 6–16；
- 每级特征通道必须与 MobileNetV3/FFSCN 的标准通道序列一致；
- 输出通道只接受 64（当前 FPN/head 实现）；
- 名称必须覆盖 backbone/neck/三个 head，缺少或多出键都拒绝，不做静默忽略。

支持的输入：

- PyTorch 检查点：纯 `state_dict`、带 `state_dict` / `model` /
  `model_state_dict` 包装的字典，或旧式整模块序列化（如 epoch-1200）。
- 导出后的动态 ONNX 模型：唯一输入 `spectrum`（float32、秩 4、
  `[batch,1,time,frequency]`，三轴为符号维），输出 `hm`/`bw`/`off`
  （float32、`[batch,1,1,width]`、宽轴动态），opset 17–20，且必须把权重
  内嵌在单个 `.onnx` 文件里。ONNX 路径使用 onnxruntime CPU 参考实现，
  运行时校验输出宽度 `width * 4 == 65536`，与生产 stride 4 一致。

支持的检查点：

- 纯 `state_dict`（`torch.load(weights_only=True)` 可直接读取）；
- 带 `state_dict` / `model` / `model_state_dict` 包装的字典；
- 旧式整模块序列化（如 epoch-1200），使用 `weights_only=True` 的显式
  allowlist 映射为惰性容器，仅用于校验卷积/归一化算子字段。

识别结果记录权重 SHA-256、字节数、格式、参数量和架构。HY 交付的
`model_epoch_0155.pth` 识别为 `down_nums=13`、neck 64、squeeze 16、
11 级、参数量 3,123,848、SHA-256
`7ec171094decd4557abaaf3e295b0fd7397196c67a9249d5593aef00db885da6`。

最小频率随层数自动提高：`minFrequency = max(2048, 2^(levels+1))`。
`down_nums=11`（9 级）仍为 2048；`down_nums=13`（11 级）为 4096。
原因是 FPN 逐级把更深层上采样 2 倍后相加，频率降到 1 点时不再减半，
会触发尺寸不匹配。输出上限低于该值时直接拒绝，`manifest.json` 的
`minShape` 与精度自检形状都使用这个实际最小值。

## 输出与生产契约

输出目录包含：

- `ffscn_d<down>_t<maxT>_f<maxF>_fp32.engine`
- 同名 `.onnx`（PyTorch 输入由本工具导出；ONNX 输入复制规范名）
- `manifest.json`
- `conversion-report.json`

转换成功且未指定 `--keep-intermediates` 时，工具会自动删除时序缓存
（`*.timing-cache`）、构建元数据（`build-metadata.json`）、参考张量
（`*.f32`）、构建暂存目录等中间产物，只保留上述四类文件；报告中的精度
证据会标记为 `removed-after-success`。需要排查时加 `--keep-intermediates`
保留全部文件。

`manifest.json` 固定：

- `schemaVersion` 2、`profileId` 按架构写入：`down_nums=11` 为
  `ffscn-gui-iq-v1`，`down_nums=13` 为 `ffscn-hy-131072-v1`，`precision` FP32；
- `input.downNums` 为实际识别值，`frequencyPowerOfTwo` true、
  `frequencyMultiple` 2048；
- 三个 head `hm`/`bw`/`off`，shape `[0,1,1,0]`、stride 4；
- 运行环境 TensorRT `10.11.0.33`、CUDA runtime `12090`、
  SM `[12,0]`、GPU `NVIDIA GeForce RTX 5060 Laptop GPU`；
- `hardwareCompatibility` `none`、`versionCompatible` false；
- `source.kind` 为 `checkpoint` 或 `onnx`，便于追溯输入类型。

引擎构建完成后在 5 个动态形状上与参考实现对比：PyTorch 输入用 PyTorch
前向，ONNX 输入用 onnxruntime CPU。sigmoid 头 `hm`/`off` 使用
`atol=1e-3`，带宽回归头 `bw` 使用 `atol=1e-4`，三者 `rtol=1e-3`；自检失败
则不写 `manifest.json`、不进入安装步骤。

Signal Studio 的生产加载器接受两种 FFSCN 架构，并要求清单 `profileId` 与
`input.downNums` 同时匹配：

- `down_nums=11` → `ffscn-gui-iq-v1`（65536 FFT，最小 2048 频率点），安装到
  `detection-models/ffscn-gui-iq-v1-d11/`；
- `down_nums=13` → `ffscn-hy-131072-v1`（131072 FFT，最小 4096 频率点），
  安装到 `detection-models/ffscn-hy-131072-v1/`；
- 其它 `down_nums` 可以转换并生成报告，但“安装到程序目录”按钮禁用；
  转换报告本身不写 `productionCompatible`，安装门禁以架构值判断。

## 使用

1. 选择 Python（需 PyTorch 与 TensorRT 10.11 Python 绑定；输入 ONNX 时还需
   onnxruntime）和模型文件；TensorRT 根目录与输出目录会自动填好，必要时再修改。
2. 点击“检查权重”，确认架构与 SHA。
3. 点击“开始转换”，等待日志与精度自检完成。
4. 如为 `down_nums=11` 或 `13`，可选择应用部署目录（其下有
   `detection-models/`），点击“安装到程序目录”并确认；复制后工具会调用
   主程序校验 API，通过则写入 `ffscn-active-package.json`，下次启动即使用
   该架构的引擎。默认 11 阶包始终保留。

命令行后端也可独立使用：

```powershell
python tools/detection/ffscn_convert.py --inspect ^
    --checkpoint D:/project/HY_交付/HY_FFSCN_Windows/weights/model_epoch_0155.pth ^
    --report out/tasks/ffscn-converter/inspect.json
```

```powershell
python tools/detection/ffscn_convert.py ^
    --checkpoint D:/project/FFSCN_train2/FFSCN_TEST_GUI/config/epoch_1200.pth ^
    --trt-root out/tasks/wideband-detection/M3/assets/runtime/tensorrt-10.11 ^
    --output out/tasks/ffscn-converter/engine ^
    --report out/tasks/ffscn-converter/conversion-report.json
```

`--trt-root` 无默认值（界面会自行发现）；`--output` 不存在时自动创建，
已存在时覆盖本工具同名的引擎、ONNX、清单与报告文件。`--precision` 仅接受
`FP32`。

## 绿色免安装包

`scripts/package-ffscn-converter.ps1` 生成 `out/tasks/ffscn-converter/portable/`：

- `FFSCN-Converter/`：转换器 exe、windeployqt 的 Qt 运行库、MSVC 运行库、
  六个 Python 转换脚本和 `README-绿色版.txt`；
- `FFSCN-Converter-portable.zip`：上述目录的压缩包，可整体复制到其它
  机器的任意目录运行。

绿色包不包含 Python、PyTorch、TensorRT 或 CUDA；这些仍由目标机器的
Python 环境提供。转换器启动时会依次尝试配置的 Python、
`<exe目录>/python/python.exe` 和 PATH 中的 `python`。打包命令：

```powershell
pwsh -File scripts/package-ffscn-converter.ps1
```

## 构建与测试

```powershell
cmake --preset local-debug
cmake --build out/vs2026-qt611-debug --config Debug --target SignalStudioFfscnConverter SignalStudioFfscnConverterTests
ctest --test-dir out/vs2026-qt611-debug -C Debug -R signal_studio_ffscn_converter --output-on-failure
```

Windows 构建会为转换器单独执行 `windeployqt` 和 CRT 部署；转换器输出到
`out/vs2026-qt611-<config>_bin/SignalStudioFfscnConverter.exe`。

## 已知边界

- 只支持 MobileNetV3 + FPN 结构的 FFSCN 家族；其它骨干或输出布局直接拒绝。
- 只支持 FP32；FP16 会改变数值而当前生产契约仅接受 FP32。
- 运行环境校验与主程序一致：仅 RTX 5060 Laptop（SM 12.0）、
  TensorRT 10.11.0.33、CUDA runtime 12090。其它机器需要单独适配。
- 要求权重频率长度与 2048 对齐；动态范围上限 262144。
- ONNX 输入要求单文件、动态且 opset 17–20，并使用 onnxruntime 生成 CPU
  参考；绿色包不包含 Python/PyTorch/TensorRT/CUDA。
- 工具不修改 `contracts/`、`infrastructure/` 或主程序行为。
