#include "converter_window.h"

#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLineEdit>
#include <QSettings>
#include <QTemporaryDir>
#include <QtTest>

using signalstudio::ffscn_converter::Options;
using signalstudio::ffscn_converter::Report;

namespace {
QByteArray conversionReport(bool passed, int downNums,
                            const QString& error = {}) {
  QJsonObject engine{{"path", "ffscn_d11_t64_f65536_fp32.engine"},
                     {"sha256", QString(64, QLatin1Char('a'))},
                     {"bytes", 12345}};
  QJsonObject manifest{{"path", "/tmp/output/manifest.json"},
                       {"sha256", QString(64, QLatin1Char('b'))}};
  QJsonObject checkpoint{{"sha256", QString(64, QLatin1Char('c'))}};
  checkpoint.insert("architecture", QJsonObject{{"down_nums", downNums}});
  QJsonObject build{{"engine", engine}};
  QJsonObject object{{"schema", "signalstudio-ffscn-converter-report-v1"},
                      {"passed", passed},
                      {"checkpoint", checkpoint},
                      {"build", build},
                      {"manifest", manifest}};
  if (!error.isEmpty()) object.insert("error", error);
  return QJsonDocument(object).toJson();
}
}  // namespace

class TestFfscnConverter : public QObject {
  Q_OBJECT

 private slots:
  void locatesScriptFromRepositoryAndNestedDirectories() {
    QTemporaryDir directory;
    QVERIFY(directory.isValid());
    const auto toolDir = directory.filePath(QStringLiteral("tools/detection"));
    QVERIFY(QDir().mkpath(toolDir));
    const auto script = toolDir + QStringLiteral("/ffscn_convert.py");
    QFile file(script);
    QVERIFY(file.open(QIODevice::WriteOnly));
    file.write("# placeholder\n");
    file.close();
    QCOMPARE(signalstudio::ffscn_converter::locateScript(directory.path()),
             QFileInfo(script).absoluteFilePath());
    const auto nested = directory.filePath(QStringLiteral("out/bin"));
    QVERIFY(QDir().mkpath(nested));
    QCOMPARE(signalstudio::ffscn_converter::locateScript(nested),
             QFileInfo(script).absoluteFilePath());
    QString other;
    QVERIFY(signalstudio::ffscn_converter::locateScript(
                directory.filePath(QStringLiteral("unrelated")))
                .isEmpty());
  }

  void buildsExplicitInspectAndConversionArguments() {
    Options options;
    options.python = QStringLiteral("python.exe");
    options.checkpoint = QStringLiteral("weights.pth");
    options.trtRoot = QStringLiteral("trt");
    options.output = QStringLiteral("out");
    const auto inspect = signalstudio::ffscn_converter::inspectArguments(
        options, QStringLiteral("convert.py"),
        QStringLiteral("inspect.json"));
    QCOMPARE(inspect,
             QStringList({QStringLiteral("convert.py"),
                          QStringLiteral("--inspect"),
                          QStringLiteral("--checkpoint"),
                          QStringLiteral("weights.pth"),
                          QStringLiteral("--report"),
                          QStringLiteral("inspect.json")}));
    const auto convert = signalstudio::ffscn_converter::conversionArguments(
        options, QStringLiteral("convert.py"),
        QStringLiteral("report.json"));
    QVERIFY(convert.contains(QStringLiteral("--trt-root")));
    QVERIFY(convert.contains(QStringLiteral("FP32")));
    QVERIFY(convert.contains(QStringLiteral("--max-time-frames")));
    QVERIFY(convert.contains(QStringLiteral("262144")));
    QVERIFY(!convert.contains(QStringLiteral("--output-bin")));
    QCOMPARE(convert.first(), QStringLiteral("convert.py"));
  }

  void parsesSuccessfulAndFailedReports() {
    Report report;
    QString error;
    QVERIFY(signalstudio::ffscn_converter::parseReport(
        conversionReport(true, 11), report, error));
    QVERIFY(report.passed);
    QCOMPARE(report.downNums, 11);
    QCOMPARE(report.enginePath, QStringLiteral("ffscn_d11_t64_f65536_fp32.engine"));
    QCOMPARE(report.manifestSha256, QString(64, QLatin1Char('b')));
    QVERIFY(error.isEmpty());

    QVERIFY(!signalstudio::ffscn_converter::parseReport(
        conversionReport(false, 13, QStringLiteral("parity failed")), report,
        error));
    QVERIFY(!report.passed);
    QCOMPARE(report.error, QStringLiteral("parity failed"));

    QVERIFY(!signalstudio::ffscn_converter::parseReport(
        QByteArrayLiteral("{\"schema\":\"other\",\"passed\":true}"), report,
        error));
    QVERIFY(!error.isEmpty());

    QVERIFY(!signalstudio::ffscn_converter::parseReport(
        QByteArrayLiteral("not json"), report, error));
    QVERIFY(!error.isEmpty());
  }

  void rejectsPassedReportWithoutIdentity() {
    QJsonObject object{{"schema", "signalstudio-ffscn-converter-report-v1"},
                      {"passed", true},
                      {"checkpoint",
                       QJsonObject{{"sha256", QString(64, QLatin1Char('a'))}}}};
    Report report;
    QString error;
    QVERIFY(!signalstudio::ffscn_converter::parseReport(
        QJsonDocument(object).toJson(), report, error));
    QVERIFY(!error.isEmpty());
  }

  void gatesInstallationOnProductionDownNums() {
    Report report;
    report.passed = true;
    report.downNums = 11;
    report.manifestPath = QStringLiteral("manifest.json");
    report.manifestSha256 = QString(64, QLatin1Char('b'));
    QString reason;
    QVERIFY(signalstudio::ffscn_converter::installable(report, reason));
    QVERIFY(reason.isEmpty());

    report.downNums = 13;
    QVERIFY(signalstudio::ffscn_converter::installable(report, reason));
    QVERIFY(reason.isEmpty());

    report.downNums = 15;
    QVERIFY(!signalstudio::ffscn_converter::installable(report, reason));
    QVERIFY(reason.contains(QStringLiteral("down_nums=11 或 13")));

    report.downNums = 11;
    report.passed = false;
    QVERIFY(!signalstudio::ffscn_converter::installable(report, reason));
    QVERIFY(!reason.isEmpty());
  }

  void summarizesDetectedArchitecture() {
    const auto payload = QByteArrayLiteral(R"({
      "schema": "signalstudio-ffscn-checkpoint-v1",
      "checkpoint": {"sha256": "abc", "parameterCount": 3123848,
        "architecture": {"down_nums": 13, "neck_channels": 64,
                         "squeeze_channels": 16, "levels": 11}},
      "productionCompatible": false
    })");
    const auto summary =
        signalstudio::ffscn_converter::architectureSummary(payload);
    QVERIFY(summary.contains(QStringLiteral("down_nums=13")));
    QVERIFY(summary.contains(QStringLiteral("不兼容")));
    QVERIFY(summary.contains(QStringLiteral("3123848")));
  }

  void discoversTensorRtRootFromPythonSitePackages() {
    for (const auto* name :
         {"TENSORRT_ROOT", "TENSORRT_DIR", "TRT_ROOT", "TensorRT_ROOT"})
      qunsetenv(name);
    QTemporaryDir directory;
    QVERIFY(directory.isValid());
    const auto pythonRoot = QDir(directory.path()).filePath("anaconda");
    const auto site = QDir(pythonRoot).filePath("Lib/site-packages");
    QVERIFY(QDir().mkpath(QDir(site).filePath("tensorrt")));
    QFile init(QDir(site).filePath("tensorrt/__init__.py"));
    QVERIFY(init.open(QIODevice::WriteOnly));
    init.close();
    const auto python = QDir(pythonRoot).filePath("python.exe");
    QFile pythonFile(python);
    QVERIFY(pythonFile.open(QIODevice::WriteOnly));
    pythonFile.close();
    const auto found = signalstudio::ffscn_converter::discoverTensorRtRoot(
        python, QDir(directory.path()).filePath("start"));
    QCOMPARE(QDir::cleanPath(found), QDir::cleanPath(site));
  }

  void discoversTensorRtRootFromStagedRuntime() {
    for (const auto* name : {"TENSORRT_ROOT", "TENSORRT_DIR", "TRT_ROOT",
                             "TensorRT_ROOT", "CONDA_PREFIX", "VIRTUAL_ENV"})
      qunsetenv(name);
    QTemporaryDir directory;
    QVERIFY(directory.isValid());
    const auto root = QDir(directory.path()).filePath("repo");
    const auto staged = QDir(root).filePath(
        "out/tasks/wideband-detection/M3/assets/runtime/tensorrt-10.11");
    QVERIFY(QDir().mkpath(QDir(staged).filePath("tensorrt")));
    const auto start = QDir(root).filePath("out/vs2026-qt611-debug_bin");
    QVERIFY(QDir().mkpath(start));
    const auto found =
        signalstudio::ffscn_converter::discoverTensorRtRoot({}, start);
    QCOMPARE(QDir::cleanPath(found), QDir::cleanPath(staged));
  }

  void derivesDefaultOutputFromCheckpointDirectory() {
    QTemporaryDir directory;
    QVERIFY(directory.isValid());
    const auto checkpoint = QDir(directory.path()).filePath(
        "model_epoch_0155.pth");
    QFile file(checkpoint);
    QVERIFY(file.open(QIODevice::WriteOnly));
    file.close();
    QCOMPARE(QDir::cleanPath(
                 signalstudio::ffscn_converter::defaultOutputForCheckpoint(
                     checkpoint)),
             QDir::cleanPath(directory.path()));
    QVERIFY(signalstudio::ffscn_converter::defaultOutputForCheckpoint(QString())
                .isEmpty());
  }

  void windowDerivesOutputWhenCheckpointChanges() {
    QTemporaryDir settingsDirectory;
    QVERIFY(settingsDirectory.isValid());
    QSettings::setDefaultFormat(QSettings::IniFormat);
    QSettings::setPath(QSettings::IniFormat, QSettings::UserScope,
                       settingsDirectory.path());
    {
      signalstudio::ffscn_converter::ConverterWindow window;
      auto* checkpoint = window.findChild<QLineEdit*>(
          QStringLiteral("checkpointEdit"));
      auto* output = window.findChild<QLineEdit*>(
          QStringLiteral("outputEdit"));
      QVERIFY(checkpoint != nullptr);
      QVERIFY(output != nullptr);
      output->clear();
      const auto path = QDir(QDir::tempPath()).filePath(
          QStringLiteral("weights.pth"));
      checkpoint->setText(path);
      QCOMPARE(QDir::cleanPath(output->text()),
               QDir::cleanPath(QDir::tempPath()));
      output->setText(QStringLiteral("custom"));
      QMetaObject::invokeMethod(output, "textEdited", Q_ARG(QString,
                                                           QStringLiteral("custom")));
      checkpoint->setText(QStringLiteral("other.pth"));
      QCOMPARE(output->text(), QStringLiteral("custom"));
    }
    QSettings::setDefaultFormat(QSettings::NativeFormat);
  }

  void windowExposesDefaultsAndRequiresAWeightFile() {
    signalstudio::ffscn_converter::ConverterWindow window;
    const auto options = window.options();
    QCOMPARE(options.maxTimeFrames, 64);
    QCOMPARE(options.maxFrequencyBins, 262144);
    QCOMPARE(options.wideTimeFrames, 16);
    QCOMPARE(options.longFrequencyBins, 65536);
    QCOMPARE(options.workspaceMiB, 1024);
    QString error;
    QVERIFY(!window.validate(&error));
    QVERIFY(!error.isEmpty());
  }
};

QTEST_MAIN(TestFfscnConverter)
#include "ffscn_converter_tests.moc"
