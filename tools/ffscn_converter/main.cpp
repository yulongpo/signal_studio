#include "converter_window.h"

#include <QApplication>
#include <QCommandLineOption>
#include <QCommandLineParser>
#include <QIcon>
#include <QSize>
#include <QStyle>

namespace {
QIcon converterIcon() {
  QIcon icon;
  for (int size : {16, 24, 32, 48, 64, 128, 256})
    icon.addFile(QStringLiteral(":/ffscn_converter/icon_%1.png").arg(size), QSize(size, size));
  if (icon.isNull())
    icon = QApplication::style()->standardIcon(QStyle::SP_ComputerIcon);
  return icon;
}
}  // namespace

int main(int argc, char* argv[]) {
  QApplication application(argc, argv);
  application.setApplicationName(QStringLiteral("SignalStudioFfscnConverter"));
  application.setOrganizationName(QStringLiteral("SignalStudio"));
  application.setApplicationDisplayName(QStringLiteral("FFSCN 引擎转换工具"));
  application.setDesktopFileName(QStringLiteral("SignalStudioFfscnConverter"));
  application.setWindowIcon(converterIcon());

  QCommandLineParser parser;
  parser.setApplicationDescription(
      QStringLiteral("FFSCN PyTorch 权重到 TensorRT FP32 引擎的独立转换工具"));
  parser.addHelpOption();
  const QCommandLineOption scriptOption(
      QStringLiteral("script"),
      QStringLiteral("ffscn_convert.py 的显式路径（默认从程序目录向上查找）。"),
      QStringLiteral("path"));
  parser.addOption(scriptOption);
  parser.process(application);

  signalstudio::ffscn_converter::ConverterWindow window;
  if (parser.isSet(scriptOption))
    window.setScriptPath(parser.value(scriptOption));
  window.show();
  return application.exec();
}
