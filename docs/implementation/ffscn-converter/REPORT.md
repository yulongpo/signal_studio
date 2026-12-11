# FFSCN 引擎转换工具：实施与验证记录

日期：2026-12-07。范围：`tools/ffscn_converter/`、`tools/detection/ffscn_convert.py`、
`tools/detection/ffscn_architecture.py`、`tools/detection/model_ffscn.py`（参数化）、
`tests/ffscn_converter_tests.cpp`、`CMakeLists.txt` 中新增目标。

## 结论

- 独立程序 `SignalStudioFfscnConverter.exe`（显示名“FFSCN 引擎转换工具”）已完成，
  不再嵌入主程序，也不依赖工程文件。
- 权重检查按结构识别架构，不再把检查点 SHA 固定为 epoch-1200；HY
  `model_epoch_0155.pth` 与 epoch-1200 均可在不修改图定义的情况下识别。
- 生产包按 schema v2 / adaptationVersion 2 / FP32 / 动态 batch、time、frequency
  生成；只有 5 个形状全部通过 PyTorch 对比才写 `manifest.json`，安装步骤才可用。
- epoch-1200 实际完成一次完整转换与 5 形状自检；HY `down_nums=13` 也完成一次
  完整转换。主程序已接受两个独立方案：`down_nums=11`（`ffscn-gui-iq-v1`，
  65536 FFT，最小 2048）与 `down_nums=13`（`ffscn-hy-131072-v1`，131072 FFT，
  最小 4096，1 ms 帧跳）。安装分别写入 `ffscn-gui-iq-v1-d11/` 与
  `ffscn-hy-131072-v1/`，默认 11 阶目录不被覆盖。

## 构建与测试

```text
cmake --preset local-debug
cmake --build out/vs2026-qt611-debug --config Debug --target SignalStudioFfscnConverter SignalStudioFfscnConverterTests
ctest --test-dir out/vs2026-qt611-debug -C Debug -R signal_studio_ffscn_converter --output-on-failure
```

本机结果：目标构建成功；CTest 1/1 通过（Qt Test 共 11 个用例，offscreen）。
原生启动：`out/vs2026-qt611-debug_bin/SignalStudioFfscnConverter.exe` 正常显示并
持续运行 4 秒（pid 33548，随后人工结束；未做交互点击验收）。

自动加载与默认输出（2026-12-07 追加）：

- `trtRoot` 保存值为空时，启动后自动填入
  `D:\profiles\anaconda\Lib\site-packages`（该目录下存在 `tensorrt/`）。
- 保存的权重为 `D:/project/HY_交付/sig_view_test2/model_epoch_0009.pth` 且
  输出为空时，启动后输出自动填为 `D:\project\HY_交付\sig_view_test2`。
- 原生截图：`out/tasks/ffscn-converter/ui-autodetect.png`。
- 之后手动编辑输出目录会停止联动；再次更换权重不会覆盖手选目录。
- 若输出目录与权重同目录且已有非本工具生成的 `manifest.json`，参数校验会
  拒绝，避免覆盖其它清单；本工具生成的 schema v2 清单允许原地重建。

界面为独立 `QMainWindow`：输入/输出、权重检查、转换、安装分区，默认隐藏
动态形状高级设置，底部状态行与转换日志。窗口截图（PrintWindow 采集）：

![转换器界面](ui.png)

截图路径：`out/tasks/ffscn-converter/ui.png`。窗口默认 1120×880，最小
960×760；勾选“显示高级设置”时自动增高到至少 1000。

## 权重识别

| 权重 | 格式 | SHA-256 | down_nums | 参数量 | 可安装 |
| --- | --- | --- | --- | --- | --- |
| `D:/project/FFSCN_train2/FFSCN_TEST_GUI/config/epoch_1200.pth` | 旧式序列化模块 | `acd997957dd85b7fc560897874b575d4776e80270d7e377d1de7559e513e40e0` | 11 | 2,695,992 | 是 |
| `D:/project/HY_交付/HY_FFSCN_Windows/weights/model_epoch_0155.pth` | 纯 state_dict | `7ec171094decd4557abaaf3e295b0fd7397196c67a9249d5593aef00db885da6` | 13 | 3,123,848 | 是（`ffscn-hy-131072-v1`） |
| `D:/project/HY_交付/sig_view_test2/model_epoch_0009.pth` | 纯 state_dict | `a7defb626aac7ab0031b26ae6b0dc8b12f3233d319d7abf71e549908d896fcc2` | 13 | 3,123,848 | 是（`ffscn-hy-131072-v1`） |

HY 权重为 11 个 latlayer、neck 64、squeeze 16、三个 head 各 7 个张量；用同一图
按 `down_nums=13` 严格加载，missing/unexpected/shape 差异均为 0。

## epoch-1200 完整转换

命令（TensorRT 10.11 根目录取自任务资产）：

```powershell
python tools/detection/ffscn_convert.py `
  --checkpoint D:/project/FFSCN_train2/FFSCN_TEST_GUI/config/epoch_1200.pth `
  --trt-root out/tasks/wideband-detection/M3/assets/runtime/tensorrt-10.11 `
  --output out/tasks/ffscn-converter/engine-check `
  --report out/tasks/ffscn-converter/conversion-report.json
```

产物：

| 文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| `ffscn_d11_t64_f262144_fp32.engine` | 22,455,100 | `63adcd4e050f183843c27b7a7dd7ed8fb161f6f00f9a19c3e0207fe8c691a927` |
| `ffscn_d11_t64_f262144.onnx` | 10,819,407 | `694ca095574d80e182c2095e9ef38853c08e107e688afe1dec2db5718baf68d8` |
| `manifest.json` | 2,613 | `c42ddda5283b817476def4cf1af03f1cc6544c4cf13c7484f5d42c16600be55c` |
| `conversion-report.json` | — | `a4d00e9b788d43d65d3f1f1f49939f1313ef7af53c5b7a2d81f0b6c414b2e000` |

报告 `passed=true`，总耗时 476.7 s，其中引擎构建 465.8 s。运行环境：
PyTorch 2.12.0+cu132、TensorRT 10.11.0.33、RTX 5060 Laptop GPU、SM [12,0]、
CUDA runtime 12090。ONNX opset 18，动态维度 `["batch",1,"time","frequency"]`。
引擎为 FP32、TF32/FP16 关闭、workspace 1024 MiB，两条 profile：
`[1,1,1,2048] -> [2,1,10,65536] -> [2,1,64,65536]` 与
`[1,1,1,2048] -> [1,1,10,65536] -> [2,1,16,262144]`。

## 精度自检（5 个动态形状）

容差 `atol=1e-4`、`rtol=1e-3`；下表的 maxAbs 为三个 head 中最大绝对误差，
outside 为三 head 超容差元素总数。

| 形状 | 引擎耗时 | hm | bw | off | outside |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1×1×1×2048 | 3.7 ms | 1.5e-10 | 1.5e-3 | 4.0e-6 | 0 |
| 1×1×3×8192 | 3.8 ms | 2.7e-7 | 3.9e-3 | 4.5e-6 | 0 |
| 2×1×10×65536 | 86.0 ms | 7.3e-8 | 4.3e-3 | 3.5e-6 | 0 |
| 1×1×32×2048 | 4.6 ms | 2.6e-8 | 7.0e-4 | 4.5e-6 | 0 |
| 1×1×1×131072 | 9.2 ms | 5.5e-10 | 1.7e-3 | 4.1e-6 | 0 |

说明：`hm` 与 `off` 误差极小，`bw` 的绝对误差受回归值量级影响；所有元素均在
容差内。该自检只证明结构一致与原始 head 输出对齐，不证明检测精度。

## down_nums=13 最小频率修正

用户以 `model_epoch_0009.pth`（`down_nums=13`、11 级）运行转换时，ONNX 导出失败：

```text
RuntimeError: The size of tensor a (2) must match the size of tensor b (4) at
non-singleton dimension 3
```

根因：原实现固定用生产最小形状 `[1,1,1,2048]` 作为导出样例与最小 profile。
11 级金字塔在 2048 点频率下，最深两级都只剩 1 个频率点；FPN 要求每级恰好是
更深层的 2 倍，两个相邻的 1 点无法相加。`down_nums=11`（9 级）在 2048 下最深
为 4 点，不触发该问题。

修正（`tools/detection/ffscn_convert.py`）：

- 新增 `_minimum_frequency(architecture) = max(2048, 2^(levels+1))`：
  `down_nums=11` 仍为 2048，`down_nums=13` 为 4096。
- 导出样例、两条 profile 的 `minShape`、`manifest.json` 的 `input.minShape` 与
  精度自检形状都使用该值；频率上限低于它时直接报错。
- 生产契约不变：`down_nums=11` 的产物仍从 `[1,1,1,2048]` 开始。

验证：以 4096 最小频率重跑 `model_epoch_0009.pth`（`--max-time-frames 64
--max-frequency-bins 131072 --wide-time-frames 10 --long-frequency-bins 65536
--workspace-mib 1024`），报告 `passed=true`，耗时 489.0 s，5 个形状全部通过：
`[1,1,1,4096]`、`[1,1,32,4096]`、`[1,1,3,8192]`、`[2,1,10,65536]`、
`[1,1,1,131072]`。产物：`ffscn_d13_t64_f131072_fp32.engine` 25,673,196 B，
SHA-256 `3340f88e4c72e0aa19dc158e9d3b181abeeaea545f4460dbeab0a8706e88a6ab`；
`manifest.json` SHA-256 `3ff67931ede1a78b025948132f7536b3c332e3a8b68f8b53554867fcb6fb6801`。
该轮产物使用旧 `profileId`，已被 2026-12-07 双方案改造取代；旧包不再由主程序
加载。

## 主程序双方案（2026-12-07）

- `profileId` 按架构写入：11 阶 `ffscn-gui-iq-v1`，13 阶
  `ffscn-hy-131072-v1`。主程序加载器要求 `profileId`、`input.downNums`
  和最小形状三者一致；记录文件增加 `downNums`，切换对话框显示实际架构。
- 主程序新增独立方案“FFSCN 13阶 · 131072”（131072 FFT、10 帧、1 ms 帧跳、
  hop 5），默认 11 阶方案保持不变；13 阶包的预检、worker 输入与解码均按
  131072 频率点执行。
- 17 阶实验下拉项已删除；`Experimental17` 仅作为旧存储/旧请求的拒绝分支保留。
- 安装不再写入 `detection-models/ffscn-gui-iq-v1/`：11 阶写
  `ffscn-gui-iq-v1-d11/`，13 阶写 `ffscn-hy-131072-v1/`。
- `--stage-only` 修复为不要求 `--checkpoint`，与界面安装命令一致。

重新转换 `model_epoch_0009.pth`（131072 上限、4096 最小频率）：
`passed=true`，耗时 546.9 s，5 形状全部通过；manifest `profileId`
`ffscn-hy-131072-v1`、`downNums=13`、minShape `[1,1,1,4096]`、
maxShape `[2,1,64,131072]`；engine 25,224,044 B，SHA-256
`984bf511c14dc17fd53fcaeb061c48e0cfccad00b5ab67ed0623ace6789b3af2`；
manifest SHA-256
`16892767edb6c6c9ab8b919239dee1dacaac5837f1454cce81d32c0665bd778b`。
产物已替换到 `D:\project\HY_交付\sig_view_test2`（engine、manifest、
conversion-report、build-metadata、onnx），旧清单不再保留。

验证：
- `signal_studio_ffscn_engine_switch` 新增 13 阶用例并用
  `SS_FFSCN_REAL_PACKAGE=D:\project\HY_交付\sig_view_test2` 跑真实包校验，
  通过；11 阶解析仍回退默认目录。
- `signal_studio_ffscn_converter`、`signal_studio_detection_pipeline`、
  `signal_studio_detection_model_backend`、`signal_studio_ffscn_engine_dialog`、
  `signal_studio_detection_task`、`signal_studio_ux_detection`、
  `signal_studio_ux_r5_detection` 全部通过（Debug）。
- 未在本轮启动主程序完成真实项目内的检测推理；引擎数值正确性由转换器
  5 形状 PyTorch 对照覆盖，主程序集成由真实包加载校验覆盖。

## 生产包安装

`manifest.json` 满足主程序动态契约：schema v2、adaptationVersion 2、
`input.downNums` 与 `profileId` 同时匹配方案、输入 `spectrum`/float32/
contiguous-NCHW、最小形状 `[1,1,1,2^downNums]`、频率 2 的幂且 2048 对齐、
三个 head、运行环境固定值、引擎 SHA/字节匹配且 <128 MiB。界面的
“安装到程序目录”在转换通过且 `downNums` 为 11 或 13 时可用，点击后：

1. 要求用户确认；
2. 选择部署根目录（其下必须已有 `detection-models/`）；
3. 调用主程序 `inspectFfscnEnginePackage` 复核；
4. 通过 `activateFfscnEnginePackage` 以 `QSaveFile` 原子写入
   `detection-models/ffscn-active-package.json`。

安装目录由架构决定：11 阶写 `ffscn-gui-iq-v1-d11/`，13 阶写
`ffscn-hy-131072-v1/`；`ffscn-gui-iq-v1/` 始终保留为默认 11 阶部署包。
`--stage-only` 不再要求 `--checkpoint`，与界面安装调用一致。

## 应用图标（2026-12-07 追加）

- 设计：品牌深蓝圆角底 + 青→蓝渐变外框；左侧频谱柱、中央转换箭头、右侧
  TensorRT 芯片轮廓，表达“频谱模型 → 引擎”。不复用主程序图标。
- 资源：`tools/ffscn_converter/resources/`，含 SVG 源、16/24/32/48/64/128/256/512
  PNG、7 图层 ICO、qrc 与 Windows rc；由
  `scripts/render-ffscn-converter-icon.py` 逐尺寸 4× 超采样生成，16–24 px
  使用无网格、无引脚的简化构图。
- 构建：qrc 以 `AUTORCC` 编入 exe；Windows rc 把 ICO 写入 exe；`main.cpp`
  从 `:/ffscn_converter/icon_*.png` 组装 `QIcon` 并设置应用图标，资源缺失时
  回退系统图标。
- 资源 SHA-256：256 PNG `5c322c54418f938194ea8ac2b4dafe9768703e7ad097259478c9da9be9e1585a`；
  ICO `4c4ea50ff7e5ff50fa325743b9260e23b0b98fc39f294b966dd170febc3fc4e3`。
- 验证：`Icon.ExtractAssociatedIcon` 从 exe 提取到 32×32 图标
  （`icon-exe-32.png`）；原生窗口 `PrintWindow` 截图标题栏显示新图标
  （`ui-icon.png`）；转换器 CTest 1/1 通过。

![转换工具图标](icon.png)

![exe 内嵌图标 32px](icon-exe-32.png)

## Release 部署同步（2026-12-08）

`out/vs2026-qt611-release_bin` 此前仍是 2026-10-29 的旧构建，不含双 FFSCN 方案。
本次用 `local-release` 预设重新配置并构建：

```text
cmake --preset local-release
cmake --build out/vs2026-qt611-release --config Release \
  --target SignalStudio SignalStudioDetectionWorker
```

结果：

- `SignalStudio.exe` 2026-12-08 01:24、6,275,072 B；`SignalStudioDetectionWorker.exe`
  266,752 B；`windeployqt` 与 MSVC 运行库部署随构建执行。
- 二进制包含“FFSCN 13阶”方案字符串，不再包含“FFSCN-17”实验项。
- `QT_QPA_PLATFORM=offscreen` 启动 6 秒未退出，Release 部署可加载。
- Release 定向测试 3/3 通过（`signal_studio_ffscn_engine_dialog`、
  `signal_studio_ffscn_engine_switch`、
  `signal_studio_detection_model_backend`）。
- `detection-models/` 保持原样：默认 11 阶 `ffscn-gui-iq-v1/` 与
  `scn-max-psd-v1/` 未被覆盖；13 阶包需通过转换器“安装到程序目录”或
  “切换 FFSCN 引擎”显式写入后才使用。

转换工具随主程序构建（2026-12-08 追加）：此前 `SignalStudioFfscnConverter`
虽属于默认 ALL 目标，但显式 `--target SignalStudio` 不会构建它。现已在
`CMakeLists.txt` 增加 `add_dependencies(SignalStudio SignalStudioFfscnConverter)`，
构建主程序目标时同步产出并部署转换工具：

- `out/vs2026-qt611-release_bin/SignalStudioFfscnConverter.exe`：2026-12-08 11:11、
  363,008 B，exe 内嵌 32×32 图标可提取。
- Release 下 `QT_QPA_PLATFORM=offscreen` 启动 5 秒未退出。
- Release `signal_studio_ffscn_converter` 测试 1/1 通过。
- Debug 构建同理：`--target SignalStudio` 也会产出转换工具。

## ONNX 输入、自动清理与绿色包（2026-12-08）

转换器新增三种能力，均以 `out/tasks/ffscn-converter/` 下的实测产物为证。

ONNX 输入：

- 新增 `tools/detection/ffscn_onnx.py`，不加载 torch；校验唯一输入
  `spectrum` 的形状/类型、三个输出的动态宽度、opset 17–20 和单文件存储。
- 架构推断优先读 `neck.FPN_0.latlayers.<n>.weight`；导出器重命名参数时退回
  Resize 节点计数。随后用 onnxruntime CPU 以 65536 频率点实跑一次，确认
  输出宽度满足 `width * 4 == 65536`（生产 stride 4）后才接受。
- 端到端输入 `ffscn_d13_t64_f131072.onnx`（12,534,378 B，SHA-256
  `5eb7a6e2dfa9204ea37b0ffb9f0dd32da020b24966bdb94460b46255d2cfbf83`）：
  538.5 s 完成，生成引擎 25,585,092 B（SHA-256
  `1bf1320d5ed68bd1de8b00c6498711571c4b0df99b444a987cbbcab0ffb827cd`）、
  清单 SHA-256 `fdeb652fc641c16f084539e962e3634c8c3ad531059d32fdaba1801f11b5a476`。
- 5 个自检形状全部通过：`[1,1,1,4096]`、`[1,1,32,4096]`、`[1,1,3,8192]`、
  `[2,1,10,65536]`、`[1,1,1,131072]`。sigmoid 头（hm/off）使用
  `atol=1e-3`，带宽回归头保持 `atol=1e-4`；参考实现为 onnxruntime-cpu，
  报告标注 `reference: onnxruntime-cpu`。
- 主程序加载器验收：以该真实包设置 `SS_FFSCN_REAL_PACKAGE` 运行
  `signal_studio_ffscn_engine_switch`，1/1 通过，证明含 `source` 键的清单
  可被 13 阶方案识别、激活与解析。

自动清理：

- 成功且未指定 `--keep-intermediates` 时，只保留引擎、ONNX、`manifest.json`
  和转换报告；实测删除 `build-metadata.json`、`*.timing-cache`，释放
  621,417 B。
- 清理失败时保留全部中间产物；清单在自检通过后才写入，失败不会留下
  可被错误安装的 `manifest.json`。

绿色免安装包：

- `scripts/package-ffscn-converter.ps1` 产出
  `out/tasks/ffscn-converter/portable/FFSCN-Converter/`（60,267,932 B，
  57.5 MiB）和 `FFSCN-Converter-portable.zip`（25,055,999 B，23.9 MiB）。
- 目录包含转换器 exe、Qt6 Core/Gui/Widgets/Network/Svg、平台插件、CRT、
  六个 Python 脚本和中文说明；不含 Python、PyTorch、TensorRT、CUDA。
- 将整个目录复制到 `portable-test/` 后启动，窗口标题为“FFSCN 引擎转换工具”，
  4 s 未退出；转换器 CTest 1/1 通过。

## 边界

- 只支持 MobileNetV3 + FPN 的 FFSCN 家族；其它骨干、通道序列或输出布局拒绝。
- 仅 FP32；仅 TensorRT 10.11.0.33 / CUDA 12090 / RTX 5060 Laptop（SM 12.0）。
- 频率长度需 2 的幂、2048 对齐；最小频率随层数提高到
  `max(2048, 2^(levels+1))`（`down_nums=13` 为 4096），动态上限 262144；超出即报错。
- 主程序接受 `downNums` 11 或 13；两者 `profileId` 与架构必须一致，
  不能互相顶替。其它 `downNums` 仍拒绝。
- 自动发现只做存在性检查（目录含 `tensorrt/`），版本与可用性仍由转换前的
  `--check-toolchain` 校验。
- ONNX 输入额外依赖 onnxruntime；绿色包不包含 Python/PyTorch/TensorRT/CUDA，
  目标机器需自备。ONNX 必须为单文件动态模型，外部权重文件会拒绝。
- 未做真实 UI 点击流程与安装后推理验收；图标仅验证 exe 内嵌与标题栏显示，
  未逐一截图 16/24/32 在任务栏中的系统缩放效果。未提交、未推送。
