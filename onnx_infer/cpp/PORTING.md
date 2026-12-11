# FFSCN 13 阶 Windows x64 移植与测试说明

本包包含独立 C++17 推理、Python 推理与可视化工具，以及一份可直接运行的联通测试。C++ 在 VS 2019 16.11、v142 HostX64/x64、Release 下构建验证。可直接使用预编译程序，也可在目标项目中编译单头文件。Python 工具使用 Python 3.13 x64。本文命令在 PowerShell 7.2 或更新版本中执行。

## 1. 解压与依赖

| 包内路径 | 用途 |
|---|---|
| include/ | 生成的 ffscn_infer.hpp 及 ORT、PocketFFT、JSON 头文件 |
| src/ | 可单独构建的 C++ 源码、对照工具和重新打包脚本 |
| examples/ | 单头文件调用示例和 CMake 工程 |
| bin/ | ffscn_example.exe、ffscn_onnx.exe 及应用本地 MSVC CRT |
| models/ | 固定的 ffscn_d13_t10_f131072.onnx |
| runtime/ort/ | ONNX Runtime 1.27.0、共享 provider 与 CUDA provider DLL |
| runtime/cuda/ | 配套的 CUDA 13、cuDNN 9 运行库 |
| runtime/crt/ | 供重新编译的程序加载的 MSVC CRT |
| toolchain/ | C++ 依赖版的 CMake x64、Windows C++ SDK（通用和 x64）、VC++ x64 运行库安装包、VS 2019 引导器与组件配置 |
| python/ | 推理、对照、XLSX/PNG 导出、依赖清单和离线 wheel |
| tests/ | 联通测试脚本、验收预期与同源 1 秒 DAT |
| verification/ | 本机对照报告、JSON/CSV 结果、标签和时频图 |
| notices/、manifest.json | 第三方许可、文件大小清单与模型指纹 |

解压时保留目录结构。运行预编译 C++ 只需要 Windows x64 和包内运行库。CUDA 执行需要目标机的 NVIDIA 显卡和兼容驱动。重新编译需要 VS 2019 16.11 的 C++ 工具和 Windows SDK，以及 CMake 3.21 或更新版本。包中模型与测试 DAT 都会做 SHA-256 核对。

~~~powershell
Set-Location -LiteralPath 'D:/ffscn/FFSCN-ONNX-Windows-x64-CppDeps'
$root = (Get-Location).Path
$iq = Join-Path $root 'tests/data/IQ_Fs60000000_Fc0_Bw60000000_1s.dat'
$model = Join-Path $root 'models/ffscn_d13_t10_f131072.onnx'
$ort = Join-Path $root 'runtime/ort'
$cuda = Join-Path $root 'runtime/cuda'
$example = Join-Path $root 'bin/ffscn_example.exe'
$cli = Join-Path $root 'bin/ffscn_onnx.exe'
~~~

以下示例复用这些变量。测试或导出要写入新目录。自动测试默认将结果写入包内的 runs/，也可以用 -OutputRoot 指向已有权限的目录下的新路径。

## 2. 输入与结果约定

输入为无头、小端的交替 int16 IQ，顺序为 I0、Q0、I1、Q1。采样率固定解释为 60,000,000 Hz，中心频率为 0 Hz。每个复样本占 4 字节，每次读取前 60,000,000 个复样本，共 240,000,000 字节。源 DAT 可以更长，文件名中的采样率字段不参与读取。自行替换输入时，将变量 $iq 指向目标 DAT。

| 配置项 | 生效值 |
|---|---|
| STFT | FFT 131072，谱步长 1 ms，1000 帧 |
| 模型窗口 | 10 帧，滑动 5 帧，共 199 窗 |
| 批量 | 2，最后一批 1 窗 |
| 候选 | 置信阈值 0.2，NMS IoU 0.3，候选上限 200 |
| 样本能量定位 | Auto，允许多段拆分，边缘比例 0.6，平滑、最短持续、最短间断各 1 ms |
| 频率与跟踪 | 噪底裕量 4 dB，最少命中 1，最多漏检 1，合并频差 0 Hz，按重叠频带合并 |

时间边界是相对输入开头的半开区间 [begin, end)，单位为采样点。频率边界是相对 0 Hz 的有符号 Hz。活动段持续毫秒数为 (end - begin) × 1000 / sampleRateHz。

| 返回项 | 用于 |
|---|---|
| coarse | 跟踪后的名义观测窗和粗频段，可用于检查模型窗口与跟踪。名义观测窗起止来自模型窗 |
| refined | 原版精修后的观测与活动段，包含带宽精修 |
| coarseBandwidthRefined | 时间与中心频率精修，保留跟踪得到的粗带宽。融合记录使用所含粗频段的包络宽度 |

同一次 C++ API 调用中的三组结果复用同一轮成功的 ONNX 前向计算。精修记录中的 activity 为空时，只保留观测范围。meanConfidence 和 maximumConfidence 是可选值。RefinedDetection.fallbackReason 表示该检测记录的精修回退。RuntimeInfo.fallbackReason 表示模型执行设备的回退。

## 3. 运行预编译 C++ 程序

~~~powershell
& $example $iq $model $ort cuda $cuda
& $example $iq $model $ort cpu
~~~

示例程序打印实际执行设备、窗口数及三组结果数量。若需要保存 JSON、CSV 和逐窗诊断，使用同包中的命令行程序：

~~~powershell
$cppRefined = Join-Path $root 'manual-cpp-refined'
$cppPreserved = Join-Path $root 'manual-cpp-coarse-bandwidth'
$common = @('--input', $iq, '--model', $model, '--ort-dir', $ort, '--cuda-dll-dir', $cuda, '--device', 'cuda')
& $cli @common --bandwidth-mode refined --output $cppRefined
if ($LASTEXITCODE) { throw 'C++ original refinement failed' }
& $cli @common --bandwidth-mode coarse --output $cppPreserved
if ($LASTEXITCODE) { throw 'C++ coarse-bandwidth refinement failed' }
~~~

| 设备参数 | 行为 |
|---|---|
| auto / Device::Auto | 优先 CUDA。初始化、执行或执行证据校验失败后，从第 0 窗重新走 CPU |
| cuda / Device::Cuda | 严格 CUDA，FP32 且关闭 TF32。失败返回非零退出码，API 抛出异常 |
| cpu / Device::Cpu | 直接用 CPUExecutionProvider |

C++ 命令行的 coarse 表示保留粗带宽的精修。粗检测名义窗可从 pre-fusion.json 的 observation 前两列与 coarseObservationBandHz 还原，也可运行 src/compare_bandwidth.py 一次导出。

## 4. 移植到已有 C++ 工程

1. 将完整的 include/ 加入目标的头文件搜索路径。保留所有依赖头文件。
2. 在目标中新增一个独立翻译单元实现库。其余源文件按普通接口使用，避免重复定义实现。
3. 将模型、ORT 和 CUDA 目录随应用部署。将 runtime/crt 中的 DLL 复制到可执行文件目录。运行时将绝对路径传入接口，可以从任意工作目录启动应用。
4. 在 C++17、Windows x64 目标中调用 detect。应用应捕获标准异常，记录实际设备及回退原因，再决定如何使用结果。使用 MSVC 时头文件请求链接 Windows SDK 自带的 bcrypt.lib。

~~~cpp
// ffscn_implementation.cpp
#define FFSCN_INFER_IMPLEMENTATION
#include "ffscn_infer.hpp"
~~~

~~~cpp
// detection.cpp
#include "ffscn_infer.hpp"

void runDetection(const std::filesystem::path& packageRoot,
                  const std::filesystem::path& datFile) {
    ffscn::api::Request request;
    request.datFile = datFile;
    request.onnxFile = packageRoot / L"models/ffscn_d13_t10_f131072.onnx";
    request.ortDirectory = packageRoot / L"runtime/ort";
    request.cudaDirectory = packageRoot / L"runtime/cuda";
    request.device = ffscn::api::Device::Auto;

    const auto results = ffscn::api::detect(request);
    const auto& coarse = results.coarse;
    const auto& refined = results.refined;
    const auto& preserved = results.coarseBandwidthRefined;
    // Consume these result vectors while results is alive.
}
~~~

如果项目使用 CMake，可将实现文件加入已有目标：

~~~cmake
target_sources(my_app PRIVATE ffscn_implementation.cpp detection.cpp)
target_include_directories(my_app PRIVATE "D:/ffscn/FFSCN-ONNX-Windows-x64-CppDeps/include")
target_compile_features(my_app PRIVATE cxx_std_17)
target_compile_options(my_app PRIVATE /utf-8 /permissive- /fp:precise)
~~~

Request 的路径类型为 std::filesystem::path，Windows 上构造 Unicode 路径时可使用宽字符串。DetectionResults 随结果返回 sampleRateHz、samplesRead、processedWindows 及输入和权重指纹。接口直接返回内存对象，ORT profiling 使用单次调用的临时目录。批量程序若需保留持久化诊断，可运行命令行版本。

### 使用 VS 2019 x64 重新构建

已安装 VS 2019 16.11 和 v142 C++ x64 工具时，可以直接执行下面的构建命令。C++ 依赖版的 toolchain/ 另提供以下安装介质：

| 文件 | 使用方法 |
|---|---|
| cmake-4.3.1-windows-x86_64.zip | 解压后直接调用 bin/cmake.exe。相邻 SHA-256 清单来自 Kitware |
| microsoft.windows.sdk.cpp.10.0.19041.4.nupkg、microsoft.windows.sdk.cpp.x64.10.0.19041.4.nupkg | 两个 Microsoft 官方 SDK 包分别提供通用头文件和 x64 库。随附脚本可直接解压使用 |
| vc_redist.x64.exe | 需要系统级 VC++ x64 运行库时使用。预编译 C++ 示例优先使用 bin/ 随附的 CRT |
| vs_buildtools.exe、vs2019.vsconfig | Microsoft 官方 VS 2019 Build Tools 联网引导器及 v142 组件配置。纯离线重新编译的目标机需已安装 VS 2019，或使用事先准备好的完整 Microsoft 离线布局 |

只有 v142 编译器时，可直接复用随包的 Windows C++ SDK 10.0.19041。脚本调用本机 VS 2019 的 HostX64/x64 编译器与链接器，从包内提取 SDK 头文件和库，生成两个 Release 可执行文件，并复制程序所需的 CRT。请指定新的构建目录。

~~~powershell
& ./toolchain/build-with-sdk.ps1 -Target Both -OutputRoot ./build-bundled-sdk
& ./build-bundled-sdk/ffscn_example.exe $iq $model $ort cuda $cuda
& ./build-bundled-sdk/ffscn_onnx.exe --help
~~~

使用包内 CMake 时，先执行以下命令。已安装 CMake 的机器可以直接设置 $cmake 为其可执行文件路径。

~~~powershell
Expand-Archive -LiteralPath ./toolchain/cmake-4.3.1-windows-x86_64.zip -DestinationPath ./build-tools
$cmake = (Resolve-Path ./build-tools/cmake-4.3.1-windows-x86_64/bin/cmake.exe).Path
& $cmake --version
~~~

以下命令显式选用 v142 的 HostX64/x64 编译器与链接器。若使用多个 VS 实例，先检查 $toolDir 指向预期的 VS 2019 安装。

~~~powershell
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$vs = & $vswhere -latest -products '*' -version '[16.0,17.0)' `
    -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio 2019 C++ x64 tools were not found' }
$msvc = Get-ChildItem -Directory (Join-Path $vs 'VC/Tools/MSVC') -Filter '14.29.*' |
    Sort-Object { [version] $_.Name } -Descending | Select-Object -First 1
if (-not $msvc) { throw 'The v142 14.29 toolset was not found' }
$toolDir = Join-Path $msvc.FullName 'bin/HostX64/x64'
if (-not (Test-Path -LiteralPath (Join-Path $toolDir 'cl.exe'))) { throw 'HostX64/x64 cl.exe was not found' }
$buildTools = @('/p:PreferredToolArchitecture=x64', "/p:CLToolPath=$toolDir", "/p:LinkToolPath=$toolDir")

& $cmake -S ./examples -B ./build-example -G 'Visual Studio 16 2019' -A x64 -T 'v142,host=x64'
if ($LASTEXITCODE) { throw 'Example configuration failed' }
& $cmake --build ./build-example --config Release -- @buildTools
if ($LASTEXITCODE) { throw 'Example build failed' }
& ./build-example/Release/ffscn_example.exe $iq $model $ort cuda $cuda

& $cmake -S ./src -B ./build-cpp -G 'Visual Studio 16 2019' -A x64 -T 'v142,host=x64' "-DFFSCN_DEPS=$root"
if ($LASTEXITCODE) { throw 'CLI configuration failed' }
& $cmake --build ./build-cpp --config Release -- @buildTools
if ($LASTEXITCODE) { throw 'CLI build failed' }
Copy-Item ./runtime/crt/*.dll ./build-cpp/Release/
& ./build-cpp/Release/ffscn_onnx.exe --help
~~~

如需修改底层实现，在 src/ 中改源码，再执行 py -3.13 src/package_header.py --header include/ffscn_infer.hpp。重新构建后，用第 6 节的测试执行新产物。

## 5. 安装和运行 Python

在已安装 Python 3.13 x64 的机器上，从包内 wheel 离线安装。Python 和 C++ 两条推理链可以独立运行。系统没有 py 启动器时，使用 Python 3.13 x64 的 python.exe 完整路径创建虚拟环境。

~~~powershell
py -3.13 -m venv .venv
if ($LASTEXITCODE) { throw 'Python virtual environment creation failed' }
$py = Join-Path $root '.venv/Scripts/python.exe'
& $py -m pip install --no-index --find-links ./python/wheels -r ./python/requirements-portable.txt
if ($LASTEXITCODE) { throw 'Offline Python dependency installation failed' }
& $py -m pip check
if ($LASTEXITCODE) { throw 'Python dependency check failed' }

$pyRun = Join-Path $root 'manual-python-all'
& $py -B ./python/run.py --input $iq --model $model --cuda-dll-dir $cuda --device cuda --bandwidth-mode all --output $pyRun
if ($LASTEXITCODE) { throw 'Python inference failed' }
~~~

all 运行一次模型，输出下列结果。单独使用 refined 或 coarse 时，精修结果直接位于指定输出目录的 result.json 和 result.csv。

| all 模式输出 | 含义 |
|---|---|
| coarse-only.json、coarse-only.csv | 粗跟踪名义窗 |
| refined/result.json、refined/result.csv | 原版精修 |
| coarse-bandwidth/result.json、coarse-bandwidth/result.csv | 保留粗带宽精修 |
| heads.npy、windows.json | 两组精修共享的模型头和逐窗候选 |
| ort-cuda_*.json 或 ort-cpu_*.json | 执行 provider 与模型算子证据 |

为任意一种结果生成 XLSX 和 PNG：

~~~powershell
& $py -B ./python/export_detections.py --result (Join-Path $pyRun 'coarse-bandwidth/result.json') --iq $iq --output ./manual-export
~~~

也可以传入 coarse-only.json 或 C++ CLI 生成的 result.json。程序会复核用于绘图的 IQ 前缀指纹。标签包含序号、中心频率 MHz、带宽 kHz、起始/截至/持续时间 ms 和空白的信号规格类型。对精修结果按活动段生成标签，对粗检测结果按名义窗生成标签。PNG 展示全带宽时频图及局部放大。

## 6. 用随包 DAT 执行验收

目标机可直接用随包的同源 1 秒 DAT 运行测试。fixture.json 固定数据的 SHA-256、长度、帧窗数和参考计数。[测试脚本](tests/acceptance.ps1) · [样本清单](tests/fixture.json)

| 模式 | 检查项 | 通过证据 |
|---|---|---|
| Package | 模型和 DAT 指纹、清单文件大小、预编译程序能启动 | 控制台 PASS Package |
| Cuda | C++ API 严格 CUDA 模式跑完 199 窗，核对三组数量 | cuda-example.log 显示 CUDA，控制台 PASS Cuda |
| CpuFallback | 在隔离 ORT 目录中只复制核心和共享 DLL。严格 CUDA 因缺少 provider 失败，Auto 改走 CPU 跑完 199 窗 | strict-cuda-rejected.log、cpu-fallback.log，控制台 PASS CpuFallback |
| Parity | Python 和 C++ 严格 CUDA。重新生成两种精修及粗检测对照，导出默认精修标签与图谱 | 两份 parity JSON、exports/labels.xlsx、exports/detections.png，控制台 PASS Parity |

~~~powershell
& ./tests/acceptance.ps1 -Mode Package
& ./tests/acceptance.ps1 -Mode Cuda
& ./tests/acceptance.ps1 -Mode CpuFallback
& ./tests/acceptance.ps1 -Mode Parity -PythonExe $py
~~~

默认检测 bin/ 中的预编译程序。用新构建的 CLI 做 Parity 时，加 -CppExe (Resolve-Path ./build-cpp/Release/ffscn_onnx.exe).Path。每轮测试单独创建目录。CPU 降级和全量对照各会运行多次计算步骤，耗时随机器变化。strict-cuda-rejected.log 是缺少 CUDA provider 的预期失败记录。

本机样本的预期数量如下。活动段数量按每条精修记录中的所有活动段累计。

| 类别 | 记录数 | 活动段数 |
|---|---:|---:|
| 粗检测 | 258 | 名义窗 |
| 原版精修 | 115 | 276 |
| 保留粗带宽精修 | 96 | 258 |

同一 DAT 与模型下，对照要求模型头和逐窗候选通过校验，粗检测、融合前轨迹、最终活动段与仅观测项数量一致并全部一一匹配。活动段两端各允许最多 3000 个采样点，即 0.05 ms。频带上下界各允许最多 1 个 FFT bin，约 457.76 Hz。置信度绝对差最多 0.001，精修状态保持一致。本机参考报告中的最大时间边界差为 3 个采样点，频率边界差为 3.58 Hz，置信度差小于 4.77 × 10⁻⁷。

### 单独复跑对照和定位差异

已完成第 3 节和第 5 节的手工运行时，可直接比较两端的输出。保留原始运行目录中的 heads、windows.json、pre-fusion.json 和 result.json。包内 verification/results/ 保存参考输出，跑比较器所需的模型头由推理命令重新生成。

~~~powershell
& $py -B ./python/compare_reference.py --cpp $cppRefined --python (Join-Path $pyRun 'refined') --output ./manual-parity-refined.json
& $py -B ./python/compare_reference.py --cpp $cppPreserved --python (Join-Path $pyRun 'coarse-bandwidth') --output ./manual-parity-coarse-bandwidth.json
~~~

先看输入指纹、模型指纹和生效参数，再依次看 heads、candidateDifferences、coarse、preFusion、activity 和 observation。报告中的 cppOnly、pythonOnly 列出未匹配对象，maxErrors 记录已匹配对象的最大误差。result.json 的 runtime.provider 与 runtime.nodeExecutions 用于核对实际执行设备，runtime.inferenceSeconds 是模型调用耗时，seconds 记录分阶段及总耗时。

要单独检查保留粗带宽是否生效，可对同一份 DAT 的两次 C++ 结果运行带宽对照工具。它逐条校验融合前与最终频段的宽度，并导出三组结果的对比图。报告中的 preservedWidthMaxAbsoluteErrorHz 应在 10⁻⁷ Hz 以内。

~~~powershell
& $py -B ./src/compare_bandwidth.py --refined $cppRefined --preserved $cppPreserved --output ./manual-bandwidth-check --figure
~~~

## 7. 排查

| 情况 | 检查位置 |
|---|---|
| 预编译 C++ 无法启动 | 确认可执行文件与 bin/ 四个 CRT DLL 同目录。重新编译后按第 4 节部署 CRT |
| 严格 CUDA 初始化失败 | 确认 ort/cuda 路径指向包内对应目录，检查 NVIDIA 驱动和错误日志。用 CpuFallback 验证 CPU 路径 |
| 输入过短或指纹不同 | 检查文件大小及路径。联通测试使用包内固定 DAT，业务运行可传同格式自有数据 |
| 误选编译工具链 | 检查 CMake 生成器、v142 14.29、HostX64/x64 路径和 x64 目标。切换工具链时另建构建目录 |
| Python 离线安装失败 | 核对 Python 3.13 x64、python/wheels 和 requirements-portable.txt |
| 输出目录已存在 | 为测试、推理或导出指定新的目标目录 |
| XLSX 或图谱导出指纹校验失败 | 用 --iq 指向运行时相同内容的 DAT，图谱需读取该 DAT 的同一前缀 |

ONNX Runtime 和 NVIDIA 运行库的版本及许可见 notices/。依赖来源见 [ONNX Runtime 1.27.0](https://github.com/microsoft/onnxruntime/releases/tag/v1.27.0)、[CUDA 许可](https://docs.nvidia.com/cuda/eula/index.html)和 [cuDNN 许可](https://docs.nvidia.com/cudnn/reference/eula/)。

C++ 构建工具来源见 [Kitware CMake 4.3.1](https://github.com/Kitware/CMake/releases/tag/v4.3.1)、[Windows C++ SDK 通用包](https://www.nuget.org/packages/Microsoft.Windows.SDK.CPP/10.0.19041.4)、[Windows C++ SDK x64 包](https://www.nuget.org/packages/Microsoft.Windows.SDK.CPP.x64/10.0.19041.4)、[Microsoft Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/)和 [Visual Studio 2019 版本记录](https://learn.microsoft.com/en-us/visualstudio/releases/2019/history)。完整 VS 离线布局的准备和部署见 [Microsoft 离线安装说明](https://learn.microsoft.com/en-us/visualstudio/install/create-an-offline-installation-of-visual-studio)。
