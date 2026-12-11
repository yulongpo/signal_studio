#pragma once

#include <QByteArray>
#include <QMainWindow>
#include <QString>
#include <QStringList>

class QLabel;
class QLineEdit;
class QPlainTextEdit;
class QProcess;
class QProgressBar;
class QPushButton;
class QComboBox;
class QCheckBox;
class QCloseEvent;

namespace signalstudio::ffscn_converter {

struct Options {
  QString python;
  QString checkpoint;
  QString trtRoot;
  QString output;
  int maxTimeFrames = 64;
  int maxFrequencyBins = 262144;
  int wideTimeFrames = 16;
  int longFrequencyBins = 65536;
  int workspaceMiB = 1024;
};

struct Report {
  bool passed = false;
  QString error;
  int downNums = 0;
  QString enginePath;
  QString engineSha256;
  QString manifestPath;
  QString manifestSha256;
  QString checkpointSha256;
  QString outputBin;
};

// Locate tools/detection/ffscn_convert.py from an application or repository
// directory without relying on the current working directory.
QString locateScript(const QString& startDirectory);

// Locate an importable TensorRT Python binding root on this machine. The root
// is the directory that contains the `tensorrt` package, for example a
// site-packages directory. Returns an empty string when nothing is found.
QString discoverTensorRtRoot(const QString& python, const QString& startDirectory);

// Default conversion output for a checkpoint: the directory that contains the
// PyTorch weights. Empty input yields an empty result.
QString defaultOutputForCheckpoint(const QString& checkpoint);

QStringList inspectArguments(const Options& options, const QString& script,
                            const QString& reportPath);
QStringList conversionArguments(const Options& options, const QString& script,
                                const QString& reportPath);

// A report is accepted only when its schema, parity flag and identity fields
// are self-consistent. Missing fields are errors, not silent defaults.
bool parseReport(const QByteArray& json, Report& report, QString& error);

// The application loader accepts only down_nums=11 FFSCN packages.
bool installable(const Report& report, QString& reason);

QString architectureSummary(const QByteArray& inspectJson);

class ConverterWindow final : public QMainWindow {
  Q_OBJECT

 public:
  explicit ConverterWindow(QWidget* parent = nullptr);
  ~ConverterWindow() override;

  void setScriptPath(const QString& path);
  QString scriptPath() const;
  Options options() const;
  bool validate(QString* error) const;

 protected:
  void closeEvent(QCloseEvent* event) override;

 private:
  enum class Phase { None, Inspect, Convert, Install };

  void buildUi();
  void loadSettings();
  void saveSettings();
  void browseFile(QLineEdit* edit);
  void browseDirectory(QLineEdit* edit);
  void startInspect();
  void startConversion();
  void startInstall();
  void startPhase(Phase phase, const QStringList& arguments);
  void deriveOutputFromCheckpoint();
  void handleFinished(int exitCode, int status);
  void appendLog(const QString& text);
  void setBusy(bool busy);
  void refreshActions();
  bool validateConversion(QString* error) const;
  QString defaultReportPath() const;

  QLineEdit* python_ = nullptr;
  QLineEdit* checkpoint_ = nullptr;
  QLineEdit* trtRoot_ = nullptr;
  QLineEdit* output_ = nullptr;
  QLineEdit* installDirectory_ = nullptr;
  QLineEdit* maxTime_ = nullptr;
  QLineEdit* maxFrequency_ = nullptr;
  QLineEdit* wideTime_ = nullptr;
  QLineEdit* longFrequency_ = nullptr;
  QLineEdit* workspace_ = nullptr;
  QComboBox* precision_ = nullptr;
  QCheckBox* advancedToggle_ = nullptr;
  QWidget* advancedBox_ = nullptr;
  QPlainTextEdit* log_ = nullptr;
  QLabel* status_ = nullptr;
  QLabel* architecture_ = nullptr;
  QProgressBar* progress_ = nullptr;
  QPushButton* inspectButton_ = nullptr;
  QPushButton* convertButton_ = nullptr;
  QPushButton* installButton_ = nullptr;
  QPushButton* cancelButton_ = nullptr;
  QProcess* process_ = nullptr;
  QString scriptPath_;
  QString reportPath_;
  QString installRoot_;
  bool outputFollowsCheckpoint_ = true;
  Phase phase_ = Phase::None;
  Report lastReport_;
};
}  // namespace signalstudio::ffscn_converter
