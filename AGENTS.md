# Signal Studio 开发约定

面向用户默认使用简体中文；命令、代码及技术标识使用英文。

## 依据与独立性

- UI 与交互基线为 A1.4.3。冻结副本位于 `docs/prototype/a1.4.3/`，来源路径、文件大小与 SHA-256 记录在该目录的 `source_manifest.json`。
- 采用全新 C++20 / Qt 6.11.1 Widgets 工程；不复制或链接旧 Signal Studio 或 ISA 的业务源码。用户指定 `ISA_算法中心重构开发` 后，允许只读参考 `D:/project/SCN_based_PSD_Detection` 的图谱抽取、预览及缓存策略，相关实现仍在本仓库独立编写。构建输入必须来自本仓库与明确安装的开发工具。
- 不将外部原型目录作为构建输入；原型 HTML 和演示 JSON 是产品依据及互操作样例。归档 README 中的原型测试结果属于原型，不属于本仓库 Qt 工程的验证。

## 当前阶段

- 完整对齐 A1.4.3 主窗口、工程树、全局导航、辅助图、主图、右侧参数与底部结果区域及交互；保持物理时间/频率坐标语义。适配性验收使用用户当前指定的外接 4K 显示器，物理尺寸 3840×2160、150% DPI（2560×1440 逻辑工作区），不继续进行 1366×768 等尺寸/DPI 验证。原生验收使用当次实际探针；本轮2026-10-21探针为 Redmi 27 NU、连接序号 2、Windows 原生设备路径 DISPLAY6。U27U2D / DISPLAY2 为此前探针，保留历史记录。不能把设备路径后缀、主屏身份或旧的连接序号当作外接屏身份；已归档的 Redmi 27 NU / DISPLAY6 证据保留。原生验收选择唯一符合实际 4K/150% 的连接屏（多个候选时须明确指定），使用其全屏窗口和实际屏幕 DPI，报告包含连接序号、友好名称、原生设备路径与尺寸；禁止以非 4K 屏上的超大窗口截图替代。
- 建立与 Qt 无关的 domain/application 状态层、Qt JSON 工程持久化层，以及模拟和真实 IQ 图谱交互。工程 JSON 导入须完整校验后替换状态。
- 图谱显示采用 QRhiWidget 的纹理与 QPainter 交互覆盖层，Windows 使用 QRhi Direct3D11。预留 Ubuntu 默认 OpenGL 与后续 Vulkan 后端；同一窗口内使用同一种图形 API。提供明确的 QWidget 软件显示回退。模拟图谱数据生成不等于 GPU DSP 计算。
- 图谱数据使用 QRhi 顶点缓冲及标量热图纹理/LUT 绘制；坐标、文字、网格和游标使用 QPainter 覆盖层。不得把仅上传 CPU 整图描述为 GPU 数据绘制。实现与资源更新边界见 `docs/architecture/rendering.md` 和 `docs/architecture/linked-spectral-analysis.md`。
- 应用启动时显示工程工作流入口；UX-R3 新建工程在任意现有目录立即写入 `.ssproj` 文件（magic=SignalStudioProject、schemaVersion=1、稳定 projectId、内嵌 v6 状态），通过文件身份打开；旧 v6 JSON 只从显式只读预览/复制转换入口导入，不兼容 v1–v5 旧工程。文件菜单提供打开演示工程，三份原型演示文件也可由显式 `--demo-data` 或测试夹具加载。工程就绪后添加/打开信号，再进入宽带图谱操作。交替小端 int16 IQ 支持 I、Q、IQ RMS 与峰值包络波形切换、可设置的中心有效带宽、5–16 阶 STFT、PSD/STFT 与图谱抽取；项目 JSON 保存文件级有效带宽、视图、标记和工程结构，右侧栏显示/辅助图设置由 QSettings 全局持久化并跨文件共用（有效带宽仍按文件保存）。QSettings 也保存窗口/侧栏/分组布局及最近工程。窄带工作区已有真实 CPU DDC/FIR/重采样、波形、PSD/STFT，以及真实连续 IQ 星座、带限插值眼图、Rs 候选和 M-PSK（2–256）、M-QAM（4–4096）、M-APSK（8–256，环配置可编辑）假设下的 CFO/RRC/定时/相位恢复；识别与解调示例仍明确标示为合成。宽窄带 N 均表示可见频段分析点数；缩小频段增加实际帧时长，不足时补零并显示有效观测与补零量；补零不提高真实分辨率。PSD/STFT 参数和缓存独立，窄带默认全通道 Welch 平均谱，短 STFT 至少 10 帧。原生工程版本 6 保存独立参数、物理长度、可用前缀、统一标记、来源修订及 LocatedSegment/UserRange 通道快照，仅接受当前版本 6，不再迁移版本 1–5；保存通过 QSaveFile 原子发布。实际 IQ 顺序扫描 4 MiB 块并生成不超过 2048 点的峰值导航包络；停止后只分析已读前缀。游标按文件/通道隔离、驻留帧 PSD 直接复用实际 STFT 帧。设备输入、窄带模型识别/解调位流、Ubuntu 运行及持续采集吞吐仍未实现；已列单载波同步不代表 FSK/OFDM/GMSK 或现场 RF 精度通过。不得把占位或模拟结果描述为真实分析能力。

- 参数编辑共用 `ui/parameter_input.h`：回车、Tab/Shift+Tab 或点击其它位置后提交；输入途中、窗口失焦和后台刷新不应用草稿。所有输入框、下拉框和弹出列表禁止滚轮改值，图谱滚轮及侧栏滚动保留。切换文件/通道/工程撤销未提交草稿；自定义首项及 QSettings 只记录已提交有效值。

## 构建与验证

- 公共 Windows CMake presets：`vs2026-qt611-debug`、`vs2026-qt611-release`；跨平台预设 `portable-ninja` 面向后续 Ubuntu 验证。Qt 根路径由 `SS_QT_ROOT` 指定。本机路径仅放在被忽略的 `CMakeUserPresets.json` 中。
- Windows 工具链为 Visual Studio 18 2026、x64、C++20。QRhi 的 GuiPrivate 兼容范围有限，CMake 锁定 Qt 6.11.1 EXACT，并使用同版本 ShaderTools 生成内置 `.qsb`。升级 Qt 必须重新编译并重跑图形验证。
- `scripts/build.ps1` 默认完成 Windows 配置、构建、CTest；每步检查退出码。`SS_BUILD_TESTS=OFF` 可关闭测试。Ninja 预设不包含 Linux 部署实现或已通过的 Linux 验收声明。
- Debug / Release 可执行目录分别为 `out/vs2026-qt611-debug_bin` 与 `out/vs2026-qt611-release_bin`，Windows 构建自动运行 `windeployqt`。
- Windows 部署从生成器实际选择的 Visual Studio 安装中探测最新完整 x64 CRT 并逐个复制 DLL；Debug 额外从 Windows SDK 复制 `ucrtbased.dll`。缺少完整运行库时部署失败，不用本机预装 VC 运行库代替输出目录的交付内容。
- 测试使用本仓库 `tests/`；不运行外部原型测试来证明 Qt 工程通过。构建、测试、独立启动及截图分别记录真实结果与未验证边界。
- 独立启动验收必须从对应输出目录运行，并确认无需外部源码目录及 Qt 安装目录参与运行。
- `scripts/screenshot.ps1`、`scripts/verify-package.ps1` 和 `scripts/gpu_smoke.ps1` 默认通过 Windows 平台与 `--require-gpu` 验证；成功条件必须包含非 CPU QRhi 驱动及至少一次纹理上传。`-SoftwareRenderer` 明确切换软件回退验证并标明软件结果。
- CTest 的基础 UI 测试使用 offscreen 与 QWidget 回退验证交互，不证明 GPU 加速。GPU smoke 独立执行并记录本机驱动及实际 renderer 证据。

## 任务产物目录

- 按 `docs/architecture/output-layout.md` 执行。公共 presets 的 `out/vs2026-qt611-*/` 构建树和对应 `_bin/` 部署目录保留规定路径。
- 节点中间产物直接写入 `out/tasks/wideband-detection/<node>/` 下的 `logs/`、`diagnostics/`、`assets/`、`local-builds/`、`deferred/`；可复用工具环境位于 `out/toolchains/`。不把任务日志、模型或临时工具写到 `out/` 根目录。
- 本机 Python 工作优先使用用户指定的 `D:/profiles/anaconda/python.exe`；任务所需冻结依赖可由项目工具目录显式提供。
- 每个节点实现、自检通过并本地提交后再进入下一节点。最终证据归档到对应 `docs/implementation/`；本次全部节点完成后才统一推送。

## 变更纪律

搜索优先使用 `rg`；独立查询可并行，共享状态和连续决策由同一 Agent 处理。测试应覆盖行为和数据边界，避免复述实现的低价值测试。除用户明确授权外不提交、不推送。

## 宽带离线检测状态

- 当前以获批 M0-P 为界面与交互基线，三来源标记共用记录、图层、修订及复核。FFSCN GUI IQ 和 SCN 由独立 TensorRT worker 执行，显示 QRhi 与推理 GPU 分开记录。当前/平均/最大/最小谱均可用于检测；默认FFSCN保留逐帧输入、SCN最大保持，不能把默认预处理当算法限制。主FFSCN默认down_nums=11（65536 FFT、2048最小频率点）；用户已授权另一独立方案“FFSCN 13阶 · 131072”（down_nums=13、131072 FFT、4096最小频率点、1 ms 帧跳），两者各自持有引擎包且默认11阶包不被覆盖。模型频率长度须为2次幂；不规则分析网格内部重新匹配FFT或插值并映射回Hz，SCN当前固定32768仅为部署规格。R2/R3适配及真实短文件/ROI/Partial流程已完成，任务保存实际观测支持，不重复真实谱帧补足默认值。Sample/ROI/Coarse 的实际时间依据、回退和未知观察保留保存证据；UX-R5 中仅人工标记直接编辑并修订，原始标签/算法先显式转换；质量为可选的待判断/已采纳/已忽略，不作为编辑或通道门槛。统一入口绑定当前活动段或显式人工提取范围，后者不写回算法活动段；真实 CPU DDC 只读取可用前缀。通道保留创建快照，名称、备注和质量不使关系失效，绑定几何/物理来源变化或删除分别提示差异/缺失，不静默重算。
- 参数方案 A、SCN 无效裕量控件禁用例外和 UI CTest 480 秒终止保护均获用户明确批准；其余布局、手势与参数提交规则保持。
- 用户当前要求少量代表性样本验证功能/流程，批量 G/T 矩阵在 M5 完成后交用户手动运行。本轮旧 R3 的失败、超时和中断保留；L3/L4 未完整通过，不声称全部效果门槛或真实 RF 精度已通过。节点事实以 docs/implementation/wideband-detection/EXECUTION_STATUS.md 及对应最终报告为准。
- R5 Debug/Release各23/23及UI94/94，规定第二屏Release原生46/46、Debug43/43；GPU显示、软件回退、TensorRT和CPU DDC分别有证据。Release反馈及十万合成活动段达到200ms建议目标；Debug一次启动921.536ms未达，Debug未测最终取消/压力，不宣称全配置性能通过。当前部署为TensorRT10.11/RTX5060 SM12.0验证包，不承诺其它GPU直接复用；源码clone不含out中的模型/DLL。交付与手动入口见docs/implementation/wideband-detection/R6/。

## 窄带 v2 当前任务约束

- 事实和验收见 docs/implementation/narrowband-constellation-eye-v2/；所有构建、测试、数据生成及原生验收通过 scripts 下脚本。
- W8 已在子代理审核通过后本地提交。2026-10-23 用户随后明确授权同步本轮修复，顺序为窄带功能分支 → rebuild/a143-native → main；使用正常合并和推送保留各分支历史，用户原有未跟踪文件保留。
- 默认目标 2B，提供 1.5/2/4/8 倍率及独立手工 Fs；v6 旧通道实际 Fs 与未确认旧 Rs 保留。指定 Redmi 实屏不可访问时该项阻塞，辅助虚拟显示证据不替代实屏。
- 本轮实际探针为 2026-10-23 Redmi 27 NU、连接 2、DISPLAY6，首选/实际 3840×2160、Qt 2560×1440、150%。主 UI 原106业务data行分三组，各 TIMEOUT=480，Qt自动枚举行清单及归档并集验证防止漏项；W8 完整CTest为35项；反馈修复新增参数原生点击与调制族数值测试，当前共37项。失败首轮与修复后定向补测分开记录，不混称一次全过。

## UX-R3 发布门禁

本轮以 `reference/Signal_Studio_UX_R3_Codex_Master_Prompt.md` 为依据，事实和证据见 `docs/implementation/ux-r3/`。全部开发与验证后必须由独立 Review 子代理审查最终精确 HEAD；只有其明确 APPROVED、待推送 HEAD 完全一致且最新远端可正常快进时，才允许同步到 `rebuild/a143-native`。禁止强推或主代理自审替代。审核报告在最终提交后生成并随本地交付保留，避免把含自身 SHA 的报告再次提交导致批准身份漂移。发布校验脚本为 `scripts/publish-ux-r3.ps1`。

## UX-R4 标记工作区

- 本轮依据 reference 中 `Signal_Studio_UX_R4_Review_and_Plan.md` 和 `Signal_Studio_UX_R4_Codex_Master_Prompt.md`；事实与证据见 `docs/implementation/ux-r4/`，在 `rebuild/a143-native` 继续开发。
- 标记属性及辅助证据共用短摘要和非模态完整详情；原始证据及修订完整复制。当前对象/多选、普通选择/定位分别保留既有语义，不改变检测算法、DSP 或工程持久化格式。
- 仅必要 Git 版本核验及确有需要的单点完整性检查；禁止批量计算源码、图片、日志、模型和 DLL 指纹。产品已有校验保持启用。
- 原生入口 `scripts/verify-ux-r4.ps1`；实际唯一 4K/150% 屏幕、GPU/软件分别记录。原生 QWidget/QRhi 回读避免 Windows grabWindow 的旧画面；原型不替代 Qt 验收。
- 最终精确 HEAD 必须经未参与实现的独立 Review 子代理明确 APPROVED。审核及发布记录保留在提交外，避免身份漂移；`scripts/publish-ux-r4.ps1 -Push` 校验精确 HEAD、工作区和最新远端祖先关系后才正常推送，禁止强推。

## UX-R5 来源分离与正式结果

- 当前任务以 `reference/ux-r5/` 五文件和 `CODEX_MASTER_PROMPT.md` 为执行依据，覆盖先前三来源可编辑/混合列表的旧行为：原始标签、人工标记、检测结果三 Tab；只有 Manual 可写，权限由 AnnotationService 集中强制。来源管理和系统检测替换不能绕普通写 API。
- 2026-10-26 用户追加：移除三个来源图层复选框及独占工具行；来源 Tab 是时频图唯一叠加来源，后台任务/日志保持最近来源。工程树跨来源选择切换对应 Tab；旧 v6 图层字段保留兼容，运行时按 Tab 派生，不重新运行分析。
- 显式转换采用独立人工副本、自包含来源快照、整批前置校验与一次撤销；未知时间保持观察。新通道从 Manual 创建；旧通道创建快照、真实 CPU DDC 配置必须保全。
- 每 FileId + IQ channel 唯一正式检测 slot；完整成功和零结果均整体替换，取消/失败/暂存不正式发布，参数提交后显示待更新。v6 可选扩展与受控历史迁移，不无损推测歧义旧工程。退役数据不可通过目录扫描复活；GC 仅在工程提交后后台有界处理私有无引用资产，Reference 外部数据不删。
- 产物与审核规则见 `docs/implementation/ux-r5/`；本轮中间产物按任务书放 `out/tasks/ux-r5/`。独立未参与实现的 Review 对最终精确 HEAD 明确 APPROVED 前禁止任何远端写入；报告/发布记录在 `out/tasks/ux-r5/` 提交外。入口 `scripts/publish-ux-r5.ps1`。
- 不重复大型 RFbench 事件验收，不批量计算文件指纹；产品既有来源/检测资产完整性校验保留。真实 Qt 原生、GPU/软件、受控 publication 和模型推理证据分别报告。

## UX-R6 检测流水线

- 本轮依据 `reference/ux-r6/` 四文件，主执行指令为 CODEX_MASTER_PROMPT；节点R6-0至R6-8，产物 `docs/implementation/ux-r6/`，中间产物 `out/tasks/ux-r6/`。
- P0优先：从用户原工程/日志和实际推理确认约180窗口中断根因；不能猜OOM。配置stale仅提示待更新，不能使当前committed结果从表格/图谱/选择中消失；只有完整新结果含0原子提交后替换。物理来源/文件/通道/权威run隔离仍有效，pending/retired不能成为正式集合。
- 实现有界Sample、Engine能力内Batch、有界轨迹事件与独立临时预览；精修前不可伪造活动段，不能静默丢窗/候选制造速度。实测前后性能、原始head/边界及质量，实际模型、合成/原始数据、GPU显示和CPU DSP分开报告。
- 保留来源证据、人工副本、旧通道、工程原子提交/恢复/私有GC及产品完整性检查；不执行大型RFbench，不批量SHA。每节点自检后本地提交，全部完成后真正独立Review精确HEAD APPROVED且最新远端安全才正常推送；任何改动需重审，不能用主代理代签。
