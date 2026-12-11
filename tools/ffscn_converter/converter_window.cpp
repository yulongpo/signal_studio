#include "converter_window.h"

#include "infrastructure/ffscn_engine_package.h"

#include <QApplication>
#include <QCheckBox>
#include <QCloseEvent>
#include <QComboBox>
#include <QCoreApplication>
#include <QDesktopServices>
#include <QDir>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QFormLayout>
#include <QGridLayout>
#include <QGroupBox>
#include <QHBoxLayout>
#include <QIntValidator>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonParseError>
#include <QLabel>
#include <QLineEdit>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QProcess>
#include <QProcessEnvironment>
#include <QProgressBar>
#include <QPushButton>
#include <QSettings>
#include <QStandardPaths>
#include <QUrl>
#include <QVBoxLayout>

namespace signalstudio::ffscn_converter {
namespace {

constexpr auto kScriptRelative = "tools/detection/ffscn_convert.py";
constexpr auto kReportSchemaPrefix = "signalstudio-ffscn-converter-report-";
constexpr int kMaximumEngineMiB = 128;

int supportedDownNums(int value) {
  return value == 11 || value == 13 ? value : 0;
}

QString profileIdForDownNums(int downNums) {
  return downNums == 13 ? QStringLiteral("ffscn-hy-131072-v1")
                        : QStringLiteral("ffscn-gui-iq-v1");
}

// The 11-stage production directory stays untouched when the tool installs a
// converted package; each architecture owns a distinct, explicit directory.
QString stagingDirectoryForDownNums(int downNums) {
  return downNums == 13 ? QStringLiteral("ffscn-hy-131072-v1")
                        : QStringLiteral("ffscn-gui-iq-v1-d11");
}

QString powerOfTwoError(const QLineEdit* edit, const QString& label) {
  bool ok = false;
  const int value = edit->text().trimmed().toInt(&ok);
  if (!ok || value < 2048 || (value & (value - 1)) != 0 || value % 2048 != 0)
    return QStringLiteral("%1 必须是不小于 2048 且为 2048 倍数的 2 的幂。")
        .arg(label);
  return {};
}

void addPathRow(QFormLayout* form, const QString& label, QLineEdit* edit,
                QPushButton* browse) {
  auto* row = new QWidget;
  auto* layout = new QHBoxLayout(row);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->addWidget(edit, 1);
  layout->addWidget(browse);
  form->addRow(label, row);
}

QLineEdit* numericEdit(const QString& placeholder) {
  auto* edit = new QLineEdit;
  edit->setValidator(new QIntValidator(1, 1 << 22, edit));
  edit->setPlaceholderText(placeholder);
  return edit;
}

bool isTensorRtRoot(const QString& path) {
  const QFileInfo info(path);
  if (!info.exists() || !info.isDir()) return false;
  const QDir root(info.absoluteFilePath());
  return QFileInfo(root.filePath(QStringLiteral("tensorrt"))).isDir() ||
         QFileInfo(root.filePath(QStringLiteral("tensorrt.py"))).isFile();
}

QStringList sitePackageCandidates(const QString& root) {
  QStringList result;
  if (root.trimmed().isEmpty()) return result;
  const QDir base(root);
  result << base.filePath(QStringLiteral("Lib/site-packages"))
         << base.filePath(QStringLiteral("lib/site-packages"))
         << base.filePath(QStringLiteral("site-packages"));
  const QDir lib(base.filePath(QStringLiteral("lib")));
  if (lib.exists()) {
    for (const auto& entry : lib.entryList({QStringLiteral("python*")},
                                           QDir::Dirs | QDir::NoDotAndDotDot))
      result << QDir(lib.filePath(entry)).filePath(QStringLiteral("site-packages"));
  }
  return result;
}

bool sameDirectory(const QString& first, const QString& second) {
  const auto left = QDir::cleanPath(QFileInfo(first).absoluteFilePath());
  const auto right = QDir::cleanPath(QFileInfo(second).absoluteFilePath());
#ifdef Q_OS_WIN
  return left.compare(right, Qt::CaseInsensitive) == 0;
#else
  return left == right;
#endif
}

bool compatibleConverterManifest(const QString& path) {
  QFile file(path);
  if (!file.open(QIODevice::ReadOnly) || file.size() <= 0 ||
      file.size() > 1024 * 1024)
    return false;
  const auto document = QJsonDocument::fromJson(file.readAll());
  if (!document.isObject()) return false;
  const auto object = document.object();
  return object.value(QStringLiteral("schema")).toString() ==
             QLatin1String("signalstudio-detection-model-package-v2") &&
         object.value(QStringLiteral("profileId")).toString() ==
             QLatin1String("ffscn-gui-iq-v1");
}
}  // namespace

QString locateScript(const QString& startDirectory) {
  QDir directory(startDirectory);
  if (!directory.exists()) return {};
  for (int depth = 0; depth < 10; ++depth) {
    const auto candidate = directory.filePath(QString::fromLatin1(
        kScriptRelative));
    if (QFileInfo::exists(candidate)) return QFileInfo(candidate).absoluteFilePath();
    if (!directory.cdUp()) break;
  }
  return {};
}

QString discoverTensorRtRoot(const QString& python,
                             const QString& startDirectory) {
  QStringList candidates;
  const auto environment = QProcessEnvironment::systemEnvironment();
  for (const auto* name :
       {"TENSORRT_ROOT", "TENSORRT_DIR", "TRT_ROOT", "TensorRT_ROOT"})
    candidates << environment.value(QString::fromLatin1(name));
  if (!python.trimmed().isEmpty())
    candidates << sitePackageCandidates(QFileInfo(python).absolutePath());
  for (const auto* name : {"CONDA_PREFIX", "VIRTUAL_ENV"})
    candidates << sitePackageCandidates(
        environment.value(QString::fromLatin1(name)));
  QDir directory(startDirectory);
  if (directory.exists()) {
    for (int depth = 0; depth < 10; ++depth) {
      candidates << directory.filePath(QStringLiteral(
          "out/tasks/wideband-detection/M3/assets/runtime/tensorrt-10.11"));
      if (!directory.cdUp()) break;
    }
  }
  candidates << QStringLiteral("C:/TensorRT")
             << QStringLiteral("C:/TensorRT/python")
             << QStringLiteral("C:/Program Files/TensorRT/python");
  for (const auto& candidate : candidates) {
    if (!candidate.trimmed().isEmpty() && isTensorRtRoot(candidate))
      return QFileInfo(candidate).absoluteFilePath();
  }
  return {};
}

QString defaultOutputForCheckpoint(const QString& checkpoint) {
  const auto value = checkpoint.trimmed();
  if (value.isEmpty()) return {};
  const auto directory = QFileInfo(value).absolutePath();
  return directory == QStringLiteral(".") ? QString() : directory;
}

QStringList inspectArguments(const Options& options, const QString& script,
                            const QString& reportPath) {
  return {script, QStringLiteral("--inspect"),
          QStringLiteral("--checkpoint"), options.checkpoint,
          QStringLiteral("--report"), reportPath};
}

QStringList conversionArguments(const Options& options, const QString& script,
                                const QString& reportPath) {
  return {
      script,
      QStringLiteral("--checkpoint"), options.checkpoint,
      QStringLiteral("--trt-root"), options.trtRoot,
      QStringLiteral("--output"), options.output,
      QStringLiteral("--report"), reportPath,
      QStringLiteral("--precision"), QStringLiteral("FP32"),
      QStringLiteral("--max-time-frames"), QString::number(options.maxTimeFrames),
      QStringLiteral("--max-frequency-bins"),
      QString::number(options.maxFrequencyBins),
      QStringLiteral("--wide-time-frames"),
      QString::number(options.wideTimeFrames),
      QStringLiteral("--long-frequency-bins"),
      QString::number(options.longFrequencyBins),
      QStringLiteral("--workspace-mib"), QString::number(options.workspaceMiB),
  };
}

bool parseReport(const QByteArray& json, Report& report, QString& error) {
  report = {};
  error.clear();
  QJsonParseError parseError;
  const auto document = QJsonDocument::fromJson(json, &parseError);
  if (!document.isObject()) {
    error = QStringLiteral("转换报告不是有效 JSON：%1")
                .arg(parseError.errorString());
    return false;
  }
  const auto object = document.object();
  const auto schema = object.value(QStringLiteral("schema")).toString();
  if (!schema.startsWith(QLatin1String(kReportSchemaPrefix))) {
    error = QStringLiteral("转换报告 schema 无效：%1").arg(schema);
    return false;
  }
  report.passed = object.value(QStringLiteral("passed")).toBool();
  report.error = object.value(QStringLiteral("error")).toString();
  const auto checkpoint = object.value(QStringLiteral("checkpoint")).toObject();
  report.checkpointSha256 =
      checkpoint.value(QStringLiteral("sha256")).toString();
  const auto architecture =
      checkpoint.value(QStringLiteral("architecture")).toObject();
  report.downNums = architecture.value(QStringLiteral("down_nums")).toInt(
      object.value(QStringLiteral("downNums")).toInt());
  const auto engine =
      object.value(QStringLiteral("build")).toObject()
          .value(QStringLiteral("engine")).toObject();
  report.enginePath = engine.value(QStringLiteral("path")).toString();
  report.engineSha256 = engine.value(QStringLiteral("sha256")).toString();
  const auto manifest = object.value(QStringLiteral("manifest")).toObject();
  report.manifestPath = manifest.value(QStringLiteral("path")).toString();
  report.manifestSha256 =
      manifest.value(QStringLiteral("sha256")).toString();
  if (report.manifestSha256.isEmpty())
    report.manifestSha256 =
        object.value(QStringLiteral("manifestSha256")).toString();
  const auto staging = object.value(QStringLiteral("staging")).toObject();
  report.outputBin = staging.value(QStringLiteral("outputBin")).toString();
  if (!report.passed) {
    if (report.error.isEmpty())
      report.error = QStringLiteral("转换未通过，请查看日志。");
    return false;
  }
  if (report.downNums < 6 || report.enginePath.isEmpty() ||
      report.engineSha256.isEmpty() || report.manifestPath.isEmpty() ||
      report.manifestSha256.isEmpty()) {
    error = QStringLiteral("转换报告缺少引擎或清单身份字段。");
    report.passed = false;
    return false;
  }
  return true;
}

bool installable(const Report& report, QString& reason) {
  reason.clear();
  if (!report.passed) {
    reason = QStringLiteral("转换尚未通过，不能安装。");
    return false;
  }
  if (supportedDownNums(report.downNums) == 0) {
    reason = QStringLiteral(
                 "当前应用加载器只接受 down_nums=11 或 13 的生产包；"
                 "此模型为 down_nums=%1，请保留输出目录中的引擎与清单。")
                 .arg(report.downNums);
    return false;
  }
  if (report.manifestPath.isEmpty() || report.manifestSha256.isEmpty()) {
    reason = QStringLiteral("缺少已验证的 manifest.json。");
    return false;
  }
  return true;
}

QString architectureSummary(const QByteArray& inspectJson) {
  QJsonParseError error;
  const auto document = QJsonDocument::fromJson(inspectJson, &error);
  if (!document.isObject()) return {};
  const auto object = document.object();
  const auto checkpoint = object.value(QStringLiteral("checkpoint")).toObject();
  const auto architecture =
      checkpoint.value(QStringLiteral("architecture")).toObject();
  const int downNums = architecture.value(QStringLiteral("down_nums"))
                           .toInt();
  if (downNums <= 0) return {};
  const auto source =
      checkpoint.value(QStringLiteral("stateFormat")).toString();
  return QStringLiteral(
             "来源：%1\nSHA-256：%2\n架构：down_nums=%3，neck_channels=%4，"
             "squeeze=%5，FPN 层级=%6，图层条目=%7\n应用生产加载：%8")
      .arg(source.isEmpty() ? QStringLiteral("unknown") : source)
      .arg(checkpoint.value(QStringLiteral("sha256")).toString())
      .arg(downNums)
      .arg(architecture.value(QStringLiteral("neck_channels")).toInt())
      .arg(architecture.value(QStringLiteral("squeeze_channels")).toInt())
      .arg(architecture.value(QStringLiteral("levels")).toInt())
      .arg(checkpoint.value(QStringLiteral("parameterCount")).toVariant()
               .toLongLong())
      .arg(object.value(QStringLiteral("productionCompatible")).toBool()
               ? QStringLiteral("兼容（可用生产方案）")
               : QStringLiteral("不兼容：应用只接受 down_nums=11 或 13"));
}

ConverterWindow::ConverterWindow(QWidget* parent) : QMainWindow(parent) {
  setWindowTitle(QStringLiteral("FFSCN 引擎转换工具"));
  buildUi();
  loadSettings();
  outputFollowsCheckpoint_ = output_->text().trimmed().isEmpty();
  if (outputFollowsCheckpoint_) deriveOutputFromCheckpoint();
  if (!isTensorRtRoot(trtRoot_->text().trimmed())) {
    const auto detected = discoverTensorRtRoot(
        python_->text().trimmed(), QCoreApplication::applicationDirPath());
    if (!detected.isEmpty())
      trtRoot_->setText(QDir::toNativeSeparators(detected));
  }
  const auto discovered = locateScript(QCoreApplication::applicationDirPath());
  if (!discovered.isEmpty()) scriptPath_ = discovered;
  architecture_->setText(QStringLiteral("尚未检查权重。"));
  refreshActions();
}

ConverterWindow::~ConverterWindow() {
  if (process_) {
    process_->kill();
    process_->waitForFinished(2000);
  }
}

void ConverterWindow::buildUi() {
  auto* central = new QWidget(this);
  central->setObjectName(QStringLiteral("central"));
  auto* layout = new QVBoxLayout(central);
  layout->setContentsMargins(14, 12, 14, 12);
  layout->setSpacing(8);

  auto* title = new QLabel(QStringLiteral(
      "<b>FFSCN PyTorch → TensorRT 转换</b>"), central);
  auto* subtitle = new QLabel(
      QStringLiteral("独立工具：自动识别 FFSCN 权重结构，严格校验后导出动态 "
                     "ONNX，并用本机 TensorRT 10.11 构建 FP32 引擎。"
                     "支持 PyTorch 权重（.pth/.pt）或现成 ONNX 模型（.onnx）。"),
      central);
  subtitle->setWordWrap(true);
  layout->addWidget(title);
  layout->addWidget(subtitle);

  auto* inputs = new QGroupBox(QStringLiteral("输入与输出"), central);
  auto* form = new QFormLayout(inputs);
  form->setLabelAlignment(Qt::AlignRight);
  python_ = new QLineEdit(inputs);
  python_->setObjectName(QStringLiteral("pythonEdit"));
  python_->setPlaceholderText(
      QStringLiteral("D:/profiles/anaconda/python.exe"));
  auto* pythonBrowse = new QPushButton(QStringLiteral("浏览…"), inputs);
  addPathRow(form, QStringLiteral("Python 解释器"), python_, pythonBrowse);
  connect(pythonBrowse, &QPushButton::clicked, this,
          [this] { browseFile(python_); });

  checkpoint_ = new QLineEdit(inputs);
  checkpoint_->setObjectName(QStringLiteral("checkpointEdit"));
  checkpoint_->setPlaceholderText(
      QStringLiteral("FFSCN .pth/.pt 权重、历史模块存档或 .onnx 模型"));
  auto* checkpointBrowse = new QPushButton(QStringLiteral("浏览…"), inputs);
  addPathRow(form, QStringLiteral("模型文件"), checkpoint_, checkpointBrowse);
  connect(checkpointBrowse, &QPushButton::clicked, this,
          [this] { browseFile(checkpoint_); });
  trtRoot_ = new QLineEdit(inputs);
  trtRoot_->setObjectName(QStringLiteral("trtRootEdit"));
  trtRoot_->setPlaceholderText(
      QStringLiteral("含 tensorrt 10.11 Python 绑定的目录"));
  auto* trtBrowse = new QPushButton(QStringLiteral("浏览…"), inputs);
  addPathRow(form, QStringLiteral("TensorRT 根目录"), trtRoot_, trtBrowse);
  connect(trtBrowse, &QPushButton::clicked, this,
          [this] { browseDirectory(trtRoot_); });

  output_ = new QLineEdit(inputs);
  output_->setObjectName(QStringLiteral("outputEdit"));
  output_->setPlaceholderText(
      QStringLiteral("默认与权重文件同目录；写入引擎、ONNX、manifest 与报告"));
  auto* outputBrowse = new QPushButton(QStringLiteral("浏览…"), inputs);
  addPathRow(form, QStringLiteral("输出目录"), output_, outputBrowse);
  connect(outputBrowse, &QPushButton::clicked, this,
          [this] { browseDirectory(output_); });
  connect(checkpoint_, &QLineEdit::textChanged, this, [this] {
    if (outputFollowsCheckpoint_) deriveOutputFromCheckpoint();
  });
  connect(output_, &QLineEdit::textEdited, this,
          [this] { outputFollowsCheckpoint_ = false; });

  precision_ = new QComboBox(inputs);
  precision_->addItem(QStringLiteral("FP32（生产契约）"),
                      QStringLiteral("FP32"));
  precision_->setFocusPolicy(Qt::StrongFocus);
  form->addRow(QStringLiteral("精度"), precision_);
  layout->addWidget(inputs);

  advancedToggle_ = new QCheckBox(
      QStringLiteral("显示高级设置（动态形状与工作区）"), central);
  layout->addWidget(advancedToggle_);

  auto* shapes = new QGroupBox(
      QStringLiteral("动态形状与工作区（应用生产契约）"), central);
  advancedBox_ = shapes;
  auto* grid = new QGridLayout(shapes);
  maxTime_ = numericEdit(QStringLiteral("64"));
  maxFrequency_ = numericEdit(QStringLiteral("262144"));
  wideTime_ = numericEdit(QStringLiteral("16"));
  longFrequency_ = numericEdit(QStringLiteral("65536"));
  workspace_ = numericEdit(QStringLiteral("1024"));
  grid->addWidget(new QLabel(QStringLiteral("最大时间帧"), shapes), 0, 0);
  grid->addWidget(maxTime_, 0, 1);
  grid->addWidget(new QLabel(QStringLiteral("最大频率点"), shapes), 0, 2);
  grid->addWidget(maxFrequency_, 0, 3);
  grid->addWidget(new QLabel(QStringLiteral("宽频时间帧"), shapes), 1, 0);
  grid->addWidget(wideTime_, 1, 1);
  grid->addWidget(new QLabel(QStringLiteral("长频频率点"), shapes), 1, 2);
  grid->addWidget(longFrequency_, 1, 3);
  grid->addWidget(new QLabel(QStringLiteral("工作区 MiB"), shapes), 2, 0);
  grid->addWidget(workspace_, 2, 1);
  layout->addWidget(shapes);
  advancedBox_->setVisible(false);
  connect(advancedToggle_, &QCheckBox::toggled, this, [this](bool checked) {
    advancedBox_->setVisible(checked);
    if (checked && height() < 1000) resize(width(), 1000);
  });

  installDirectory_ = new QLineEdit(central);
  installDirectory_->setPlaceholderText(
      QStringLiteral("可选：应用部署目录（其下 detection-models）"));
  auto* installBrowse = new QPushButton(QStringLiteral("浏览…"), central);
  auto* installRow = new QWidget(central);
  auto* installLayout = new QHBoxLayout(installRow);
  installLayout->setContentsMargins(0, 0, 0, 0);
  installLayout->addWidget(new QLabel(QStringLiteral("安装目录"), installRow));
  installLayout->addWidget(installDirectory_, 1);
  installLayout->addWidget(installBrowse);
  layout->addWidget(installRow);
  connect(installBrowse, &QPushButton::clicked, this,
          [this] { browseDirectory(installDirectory_); });

  auto* buttons = new QHBoxLayout;
  inspectButton_ = new QPushButton(QStringLiteral("检查权重"), central);
  convertButton_ = new QPushButton(QStringLiteral("开始转换"), central);
  convertButton_->setObjectName(QStringLiteral("convertButton"));
  installButton_ = new QPushButton(QStringLiteral("安装到程序目录"), central);
  cancelButton_ = new QPushButton(QStringLiteral("取消"), central);
  auto* openButton = new QPushButton(QStringLiteral("打开输出目录"), central);
  buttons->addWidget(inspectButton_);
  buttons->addWidget(convertButton_);
  buttons->addWidget(installButton_);
  buttons->addWidget(cancelButton_);
  buttons->addStretch(1);
  buttons->addWidget(openButton);
  layout->addLayout(buttons);
  connect(inspectButton_, &QPushButton::clicked, this,
          [this] { startInspect(); });
  connect(convertButton_, &QPushButton::clicked, this,
          [this] { startConversion(); });
  connect(installButton_, &QPushButton::clicked, this,
          [this] { startInstall(); });
  connect(cancelButton_, &QPushButton::clicked, this, [this] {
    if (process_) {
      appendLog(QStringLiteral("正在取消当前任务…"));
      process_->kill();
    }
  });
  connect(openButton, &QPushButton::clicked, this, [this] {
    const auto directory = output_->text().trimmed();
    if (!directory.isEmpty())
      QDesktopServices::openUrl(QUrl::fromLocalFile(directory));
  });

  architecture_ = new QLabel(central);
  architecture_->setWordWrap(true);
  architecture_->setTextInteractionFlags(Qt::TextSelectableByMouse);
  layout->addWidget(architecture_);

  progress_ = new QProgressBar(central);
  progress_->setRange(0, 0);
  progress_->setVisible(false);
  progress_->setFixedWidth(220);
  status_ = new QLabel(QStringLiteral("就绪"), central);
  status_->setTextInteractionFlags(Qt::TextSelectableByMouse);
  auto* statusRow = new QHBoxLayout;
  statusRow->addWidget(status_, 1);
  statusRow->addWidget(progress_);
  layout->addLayout(statusRow);

  log_ = new QPlainTextEdit(central);
  log_->setReadOnly(true);
  log_->setMaximumBlockCount(4000);
  log_->setPlaceholderText(QStringLiteral("转换日志"));
  log_->setMinimumHeight(140);
  layout->addWidget(log_, 1);

  setCentralWidget(central);
  setStyleSheet(QStringLiteral(R"(
QWidget#central { background: #f6f7f9; }
QGroupBox { border: 1px solid #d8dbe0; border-radius: 6px;
            margin-top: 10px; padding: 12px 10px 8px 10px;
            background: #ffffff; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px;
                   color: #374151; }
QLineEdit, QComboBox { background: #ffffff; border: 1px solid #c9ced6;
                       border-radius: 4px; padding: 5px 8px; }
QLineEdit:focus, QComboBox:focus { border-color: #2563eb; }
QPushButton { background: #ffffff; border: 1px solid #c9ced6;
              border-radius: 4px; padding: 6px 14px; }
QPushButton:hover { border-color: #2563eb; color: #1d4ed8; }
QPushButton:disabled { color: #9aa3af; border-color: #e1e4e8; }
QPushButton#convertButton { background: #2563eb; color: white; border: none;
                            font-weight: 600; }
QPushButton#convertButton:hover { background: #1d4ed8; }
QPushButton#convertButton:disabled { background: #a9bdf0; color: #f3f6fd; }
QPlainTextEdit { background: #ffffff; border: 1px solid #d8dbe0;
                 border-radius: 4px; }
QProgressBar { border: 1px solid #d8dbe0; border-radius: 4px;
               text-align: center; }
)"));
  resize(1120, 880);
  setMinimumSize(960, 760);
}

void ConverterWindow::loadSettings() {
  QSettings settings;
  settings.beginGroup(QStringLiteral("ffscnConverterTool"));
  auto configuredPython =
      settings.value(QStringLiteral("python"),
                     QStringLiteral("D:/profiles/anaconda/python.exe"))
          .toString();
  if (!QFileInfo::exists(configuredPython)) {
    const QStringList candidates = {
        QDir(QCoreApplication::applicationDirPath())
            .filePath(QStringLiteral("python/python.exe")),
        QStandardPaths::findExecutable(QStringLiteral("python"))};
    for (const auto& candidate : candidates) {
      if (!candidate.isEmpty() && QFileInfo::exists(candidate)) {
        configuredPython = candidate;
        break;
      }
    }
  }
  python_->setText(configuredPython);
  checkpoint_->setText(settings.value(QStringLiteral("checkpoint")).toString());
  trtRoot_->setText(settings.value(QStringLiteral("trtRoot")).toString());
  output_->setText(settings.value(QStringLiteral("output")).toString());
  installDirectory_->setText(
      settings.value(QStringLiteral("installDirectory")).toString());
  maxTime_->setText(settings.value(QStringLiteral("maxTimeFrames"), 64)
                        .toString());
  maxFrequency_->setText(
      settings.value(QStringLiteral("maxFrequencyBins"), 262144).toString());
  wideTime_->setText(settings.value(QStringLiteral("wideTimeFrames"), 16)
                         .toString());
  longFrequency_->setText(
      settings.value(QStringLiteral("longFrequencyBins"), 65536).toString());
  workspace_->setText(settings.value(QStringLiteral("workspaceMiB"), 1024)
                          .toString());
  advancedToggle_->setChecked(
      settings.value(QStringLiteral("showAdvanced"), false).toBool());
  advancedBox_->setVisible(advancedToggle_->isChecked());
  restoreGeometry(settings.value(QStringLiteral("geometry")).toByteArray());
  settings.endGroup();
}

void ConverterWindow::saveSettings() {
  QSettings settings;
  settings.beginGroup(QStringLiteral("ffscnConverterTool"));
  settings.setValue(QStringLiteral("python"), python_->text().trimmed());
  settings.setValue(QStringLiteral("checkpoint"), checkpoint_->text().trimmed());
  settings.setValue(QStringLiteral("trtRoot"), trtRoot_->text().trimmed());
  settings.setValue(QStringLiteral("output"), output_->text().trimmed());
  settings.setValue(QStringLiteral("installDirectory"),
                    installDirectory_->text().trimmed());
  settings.setValue(QStringLiteral("maxTimeFrames"), maxTime_->text().trimmed());
  settings.setValue(QStringLiteral("maxFrequencyBins"),
                    maxFrequency_->text().trimmed());
  settings.setValue(QStringLiteral("wideTimeFrames"),
                    wideTime_->text().trimmed());
  settings.setValue(QStringLiteral("longFrequencyBins"),
                    longFrequency_->text().trimmed());
  settings.setValue(QStringLiteral("workspaceMiB"),
                    workspace_->text().trimmed());
  settings.setValue(QStringLiteral("showAdvanced"),
                    advancedToggle_->isChecked());
  settings.setValue(QStringLiteral("geometry"), saveGeometry());
  settings.endGroup();
}

void ConverterWindow::setScriptPath(const QString& path) {
  scriptPath_ = path;
  refreshActions();
}

QString ConverterWindow::scriptPath() const { return scriptPath_; }

Options ConverterWindow::options() const {
  Options result;
  result.python = python_->text().trimmed();
  result.checkpoint = checkpoint_->text().trimmed();
  result.trtRoot = trtRoot_->text().trimmed();
  result.output = output_->text().trimmed();
  result.maxTimeFrames = maxTime_->text().trimmed().toInt();
  result.maxFrequencyBins = maxFrequency_->text().trimmed().toInt();
  result.wideTimeFrames = wideTime_->text().trimmed().toInt();
  result.longFrequencyBins = longFrequency_->text().trimmed().toInt();
  result.workspaceMiB = workspace_->text().trimmed().toInt();
  return result;
}

bool ConverterWindow::validate(QString* error) const {
  const auto value = options();
  if (value.python.isEmpty() || !QFileInfo::exists(value.python)) {
    if (error) *error = QStringLiteral("请选择存在的 Python 解释器。");
    return false;
  }
  if (value.checkpoint.isEmpty() || !QFileInfo::exists(value.checkpoint)) {
    if (error)
      *error = QStringLiteral("请选择存在的 FFSCN 权重或 ONNX 模型文件。");
    return false;
  }
  if (scriptPath_.isEmpty() || !QFileInfo::exists(scriptPath_)) {
    if (error)
      *error = QStringLiteral(
          "未找到 tools/detection/ffscn_convert.py；请在仓库内运行本工具。");
    return false;
  }
  return true;
}

bool ConverterWindow::validateConversion(QString* error) const {
  const auto value = options();
  if (value.trtRoot.isEmpty() || !QFileInfo(value.trtRoot).isDir()) {
    if (error) *error = QStringLiteral("请选择 TensorRT 根目录。");
    return false;
  }
  if (value.output.isEmpty()) {
    if (error) *error = QStringLiteral("请选择输出目录。");
    return false;
  }
  const QFileInfo outputInfo(value.output);
  if (outputInfo.exists() && !outputInfo.isDir()) {
    if (error) *error = QStringLiteral("输出目录必须是目录，不能是文件。");
    return false;
  }
  const auto checkpointDirectory = QFileInfo(value.checkpoint).absolutePath();
  if (sameDirectory(value.output, checkpointDirectory)) {
    const auto manifest = QDir(value.output).filePath(
        QStringLiteral("manifest.json"));
    if (QFileInfo::exists(manifest) &&
        !compatibleConverterManifest(manifest)) {
      if (error)
        *error = QStringLiteral(
            "权重文件所在目录已有非本工具生成的 manifest.json。为避免覆盖已有"
            "清单，请先备份，或另选输出目录。");
      return false;
    }
  }
  if (value.maxTimeFrames < 10 || value.workspaceMiB < 1 ||
      value.wideTimeFrames < 10 ||
      value.wideTimeFrames > value.maxTimeFrames) {
    if (error)
      *error = QStringLiteral(
          "动态形状无效：最大时间帧需不小于 10，宽频时间帧需在 10 与最大"
          "时间帧之间，工作区至少 1 MiB。");
    return false;
  }
  const auto frequencyError =
      powerOfTwoError(maxFrequency_, QStringLiteral("最大频率点"));
  if (!frequencyError.isEmpty()) {
    if (error) *error = frequencyError;
    return false;
  }
  const auto longError =
      powerOfTwoError(longFrequency_, QStringLiteral("长频频率点"));
  if (!longError.isEmpty()) {
    if (error) *error = longError;
    return false;
  }
  if (value.longFrequencyBins > value.maxFrequencyBins) {
    if (error)
      *error = QStringLiteral("长频频率点不能大于最大频率点。");
    return false;
  }
  return true;
}

void ConverterWindow::browseFile(QLineEdit* edit) {
  const auto filter =
      edit == checkpoint_
          ? QStringLiteral("FFSCN 模型 (*.pth *.pt *.onnx);;"
                           "PyTorch 权重 (*.pth *.pt);;"
                           "ONNX 模型 (*.onnx);;所有文件 (*)")
          : QStringLiteral("所有文件 (*)");
  const auto path = QFileDialog::getOpenFileName(
      this, QStringLiteral("选择文件"), edit->text(), filter);
  if (!path.isEmpty()) edit->setText(path);
}

void ConverterWindow::browseDirectory(QLineEdit* edit) {
  const auto path = QFileDialog::getExistingDirectory(
      this, QStringLiteral("选择目录"), edit->text());
  if (!path.isEmpty()) edit->setText(QDir::toNativeSeparators(path));
}

QString ConverterWindow::defaultReportPath() const {
  const auto output = output_->text().trimmed();
  if (!output.isEmpty()) return QDir(output).filePath(QStringLiteral(
      "conversion-report.json"));
  return QDir(QStandardPaths::writableLocation(QStandardPaths::TempLocation))
      .filePath(QStringLiteral("ffscn-conversion-report.json"));
}

void ConverterWindow::deriveOutputFromCheckpoint() {
  const auto directory = defaultOutputForCheckpoint(checkpoint_->text());
  output_->setText(directory.isEmpty() ? QString()
                                       : QDir::toNativeSeparators(directory));
}

void ConverterWindow::startInspect() {
  QString error;
  if (!validate(&error)) {
    QMessageBox::warning(this, QStringLiteral("检查权重"), error);
    return;
  }
  reportPath_ = QDir(QStandardPaths::writableLocation(
                         QStandardPaths::TempLocation))
                    .filePath(QStringLiteral("ffscn-inspect-report.json"));
  const auto optionsValue = options();
  startPhase(Phase::Inspect,
             inspectArguments(optionsValue, scriptPath_, reportPath_));
}

void ConverterWindow::startConversion() {
  QString error;
  if (!validate(&error) || !validateConversion(&error)) {
    QMessageBox::warning(this, QStringLiteral("开始转换"), error);
    return;
  }
  QDir().mkpath(options().output);
  reportPath_ = defaultReportPath();
  startPhase(Phase::Convert,
             conversionArguments(options(), scriptPath_, reportPath_));
}

void ConverterWindow::startInstall() {
  QString reason;
  if (!installable(lastReport_, reason)) {
    QMessageBox::information(this, QStringLiteral("安装"), reason);
    return;
  }
  const auto directory = installDirectory_->text().trimmed();
  if (directory.isEmpty()) {
    QMessageBox::information(
        this, QStringLiteral("安装"),
        QStringLiteral("请先填写应用部署目录（可执行文件所在目录）。"));
    return;
  }
  const auto staging = stagingDirectoryForDownNums(lastReport_.downNums);
  if (QMessageBox::question(
          this, QStringLiteral("安装 FFSCN 生产包"),
          QStringLiteral(
              "将把已验证的引擎与 manifest 复制到：\n%1/detection-models/%2\n\n"
              "默认 down_nums=11 的 detection-models/ffscn-gui-iq-v1 "
              "不会被覆盖。是否继续？")
              .arg(directory, staging)) != QMessageBox::Yes)
    return;
  installRoot_ = directory;
  startPhase(Phase::Install,
             {scriptPath_, QStringLiteral("--stage-only"),
              QStringLiteral("--report"), reportPath_,
              QStringLiteral("--output-bin"), directory});
}

void ConverterWindow::startPhase(Phase phase,
                                 const QStringList& arguments) {
  if (process_) return;
  saveSettings();
  phase_ = phase;
  appendLog(QStringLiteral("$ %1 %2").arg(python_->text().trimmed(),
                                          arguments.join(QLatin1Char(' '))));
  process_ = new QProcess(this);
  QProcessEnvironment environment = QProcessEnvironment::systemEnvironment();
  environment.insert(QStringLiteral("PYTHONUTF8"), QStringLiteral("1"));
  environment.insert(QStringLiteral("PYTHONIOENCODING"),
                     QStringLiteral("utf-8"));
  environment.insert(QStringLiteral("PYTHONUNBUFFERED"), QStringLiteral("1"));
  process_->setProcessEnvironment(environment);
  process_->setProcessChannelMode(QProcess::MergedChannels);
  process_->setProgram(python_->text().trimmed());
  process_->setArguments(arguments);
  process_->setWorkingDirectory(QFileInfo(scriptPath_).absolutePath());
  connect(process_, &QProcess::readyReadStandardOutput, this, [this] {
    appendLog(QString::fromUtf8(process_->readAllStandardOutput()));
  });
  connect(process_, &QProcess::readyReadStandardError, this, [this] {
    appendLog(QString::fromUtf8(process_->readAllStandardError()));
  });
  connect(process_, &QProcess::errorOccurred, this, [this](QProcess::ProcessError) {
    appendLog(QStringLiteral("无法启动 Python 进程：") + process_->errorString());
    status_->setText(QStringLiteral("启动失败"));
  });
  connect(process_, &QProcess::finished, this,
          [this](int exitCode, QProcess::ExitStatus status) {
            handleFinished(exitCode, static_cast<int>(status));
          });
  setBusy(true);
  process_->start();
}

void ConverterWindow::handleFinished(int exitCode, int status) {
  if (!process_) return;
  appendLog(QString::fromUtf8(process_->readAllStandardOutput()));
  appendLog(QString::fromUtf8(process_->readAllStandardError()));
  const auto phase = phase_;
  const bool crashed = status != static_cast<int>(QProcess::NormalExit) ||
                       exitCode != 0;
  if (phase != Phase::Install) {
    QFile file(reportPath_);
    if (file.open(QIODevice::ReadOnly)) {
      const auto payload = file.readAll();
      if (phase == Phase::Inspect) {
        const auto summary = architectureSummary(payload);
        if (!summary.isEmpty()) {
          architecture_->setText(summary);
          status_->setText(exitCode == 0 ? QStringLiteral("权重检查通过")
                                         : QStringLiteral("权重检查失败"));
        }
      } else {
        Report report;
        QString parseError;
        const bool parsed = parseReport(payload, report, parseError);
        lastReport_ = report;
        if (parsed) {
          architecture_->setText(
              QStringLiteral("转换通过：down_nums=%1\n引擎：%2\nSHA-256：%3\n"
                             "manifest：%4")
                  .arg(report.downNums)
                  .arg(report.enginePath)
                  .arg(report.engineSha256)
                  .arg(report.manifestPath));
          status_->setText(QStringLiteral("转换完成"));
        } else {
          architecture_->setText(
              QStringLiteral("转换失败：%1").arg(report.error));
          status_->setText(QStringLiteral("转换失败"));
        }
      }
    } else if (crashed) {
      status_->setText(QStringLiteral("任务失败，未生成报告"));
    }
  } else {
    bool installed = exitCode == 0;
    QString installError;
    if (installed && !installRoot_.isEmpty()) {
      const auto modelRoot =
          QDir(installRoot_).filePath(QStringLiteral("detection-models"));
      const auto packageDirectory = QDir(modelRoot).filePath(
          stagingDirectoryForDownNums(lastReport_.downNums));
      signalstudio::FfscnActivePackage inspected;
      signalstudio::FfscnActivePackage activated;
      installed =
          signalstudio::inspectFfscnEnginePackage(packageDirectory, inspected,
                                                  installError) &&
          signalstudio::activateFfscnEnginePackage(packageDirectory, modelRoot,
                                                   activated, installError);
    }
    status_->setText(installed ? QStringLiteral("安装完成")
                               : QStringLiteral("安装失败"));
    if (installed) {
      QMessageBox::information(
          this, QStringLiteral("安装"),
          QStringLiteral("生产包已安装到部署目录，并设为当前 FFSCN 引擎。"));
    } else if (!installError.isEmpty()) {
      QMessageBox::warning(this, QStringLiteral("安装失败"), installError);
    }
  }
  process_->deleteLater();
  process_ = nullptr;
  phase_ = Phase::None;
  setBusy(false);
  refreshActions();
}

void ConverterWindow::appendLog(const QString& text) {
  const auto trimmed = text.trimmed();
  if (trimmed.isEmpty()) return;
  log_->appendPlainText(trimmed);
}

void ConverterWindow::setBusy(bool busy) {
  inspectButton_->setEnabled(!busy);
  convertButton_->setEnabled(!busy);
  cancelButton_->setEnabled(busy);
  installButton_->setEnabled(!busy && lastReport_.passed);
  progress_->setVisible(busy);
  if (busy) status_->setText(QStringLiteral("正在运行…"));
}

void ConverterWindow::refreshActions() {
  const bool busy = process_ != nullptr;
  inspectButton_->setEnabled(!busy && !scriptPath_.isEmpty());
  convertButton_->setEnabled(!busy && !scriptPath_.isEmpty());
  cancelButton_->setEnabled(busy);
  QString reason;
  const bool canInstall = installable(lastReport_, reason);
  installButton_->setEnabled(!busy && canInstall);
  installButton_->setToolTip(reason);
}

void ConverterWindow::closeEvent(QCloseEvent* event) {
  if (process_) {
    const auto answer = QMessageBox::question(
        this, QStringLiteral("关闭"),
        QStringLiteral("转换仍在进行，停止并关闭窗口？"));
    if (answer != QMessageBox::Yes) {
      event->ignore();
      return;
    }
    process_->kill();
    process_->waitForFinished(3000);
  }
  saveSettings();
  QMainWindow::closeEvent(event);
}
}  // namespace signalstudio::ffscn_converter
