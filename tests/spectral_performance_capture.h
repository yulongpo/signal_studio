// Included by ui_capture.cpp after its native-window helpers.
class SpectralPaintProbe : public QObject {
 public:
  quint64 count = 0;

 protected:
  bool eventFilter(QObject*, QEvent* event) override {
    if (event->type() == QEvent::Paint) ++count;
    return false;
  }
};

QJsonObject spectralLatencies(std::vector<double> elapsed) {
  std::sort(elapsed.begin(), elapsed.end());
  if (elapsed.empty()) return {{"samples", 0}};
  const auto p = [&](double fraction) {
    return elapsed[static_cast<std::size_t>(std::ceil(elapsed.size() * fraction)) - 1];
  };
  return {{"samples", static_cast<int>(elapsed.size())}, {"p50Ms", p(.50)},
          {"p95Ms", p(.95)}, {"maxMs", elapsed.back()}};
}

void spectralPressureFixture(MainWindow& window, const ViewRange& view,
                             int objects, int segments, bool spread) {
  auto& session = window.session();
  auto* file = session.activeFile();
  require(file != nullptr, "Missing active IQ source");
  session.annotations().clear();
  file->marks.clear();
  file->sourceSets.clear();
  file->selectedMarkIds.clear();
  file->activeMarkId.clear();
  file->activeSegmentId.clear();
  if (objects) {
    AnnotationSourceSet source;
    source.id = "spectral-performance-source";
    source.fileId = file->metadata.id;
    source.sourceKind = AnnotationSource::Manual;
    source.formatId = "manual-v1";
    source.parserId = "spectral-performance";
    source.parserVersion = "1";
    source.originalText = "SYNTHETIC spectral display pressure";
    source.sourceIdentity = annotationSourceIdentity(file->metadata, session.projectGeneration());
    std::vector<Annotation> records;
    records.reserve(objects);
    const auto wideView = spread ? availableSamples(file->metadata) / 2 : view.time.end;
    const auto timeStep = std::max<SampleIndex>(2, (wideView - view.time.begin) / (objects * segments));
    const double bandwidth = view.frequency.upperHz - view.frequency.lowerHz;
    for (int row = 0; row < objects; ++row) {
      Annotation mark;
      mark.id = "spectral-mark-" + std::to_string(row);
      mark.name = "Spectral fixture " + std::to_string(row);
      mark.fileId = source.fileId;
      mark.sourceSetId = source.id;
      mark.originRecordId = std::to_string(row);
      mark.sourceKind = source.sourceKind;
      for (int segment = 0; segment < segments; ++segment) {
        const int index = row * segments + segment;
        const auto begin = view.time.begin + static_cast<SampleIndex>(index) * timeStep;
        const double lower = view.frequency.lowerHz + (.1 + .016 * (index % 48)) * bandwidth;
        mark.segments.push_back({"segment-" + std::to_string(segment),
                                 {{begin, begin + timeStep / 2}, {lower, lower + .025 * bandwidth}}});
      }
      auto origin = std::make_shared<OriginEvidence>();
      origin->formatId = source.formatId;
      origin->originRef = mark.originRecordId;
      origin->originalSegments = mark.segments;
      mark.originEvidence = std::move(origin);
      records.push_back(std::move(mark));
    }
    const auto published = session.annotations().publishSourceSet(*file, source, std::move(records));
    require(published.ok, QString::fromStdString(published.error));
  }
  session.setView(view, false);
  window.refresh();
}

void spectralCapturePower(const QDir& output, const SpectrogramData& data) {
  QFile file(output.filePath("linear-power.f32"));
  require(file.open(QIODevice::WriteOnly), "Cannot create cache experiment input");
  for (const auto& frame : data.frames) {
    const auto bytes = static_cast<qint64>(frame->linearPower.size() * sizeof(float));
    require(file.write(reinterpret_cast<const char*>(frame->linearPower.data()), bytes) == bytes,
            "Cannot write cache experiment input");
  }
  require(file.flush(), "Cannot flush cache experiment input");
}

int runSpectralPerformanceCapture(const QString& folder, const QString& iq,
                                  bool software, bool diagnostic, int samples,
                                  bool captureMarkPixels) {
  const QDir output(folder);
  if (!QDir().mkpath(output.absolutePath()) || !QFileInfo(iq).isFile() || samples < 2)
    return 2;
  QScreen* screen = nativeAcceptanceScreen();
  const bool native4k = screen != nullptr;
  if (!screen && diagnostic) screen = QGuiApplication::primaryScreen();
  QJsonObject report{{"screens", screensJson()}, {"screen", screenJson(screen)},
                     {"requiredNativeMode", native4k}, {"software", software},
                     {"sourceBytes", QFileInfo(iq).size()}, {"source", iq},
                     {"deliveryClock", "Qt input delivery to chart frameSubmitted or completed QPaintEvent dispatch"}};
  QJsonArray scenarios;
  try {
    require(screen != nullptr, "No actual 4K / 150% target screen");
    QTemporaryDir settings;
    require(settings.isValid(), "Cannot isolate capture settings");
    QSettings::setDefaultFormat(QSettings::IniFormat);
    QSettings::setPath(QSettings::IniFormat, QSettings::UserScope, settings.path());
    qApp->setProperty("softwareRenderer", software);
    MainWindow window;
    QString issue;
    require(window.createProject(output.absolutePath(), "spectral-profile", &issue), issue);
    if (native4k) {
      showFullScreenOnScreen(window, screen);
      require(waitUntil([&] {
        return window.windowHandle() && window.windowHandle()->screen() == screen &&
               window.isFullScreen() && window.size() == QSize(2560, 1440);
      }, 10000), "Window did not reach actual 4K / 150% fullscreen");
    } else {
      window.resize(screen->availableGeometry().size() - QSize(30, 30));
      window.show();
    }
    auto* plot = child<PlotWidget>(window, "mainPlot");
    auto* auxiliary = child<PlotWidget>(window, "auxPlot");
    SpectralPaintProbe paint;
    plot->installEventFilter(&paint);
    QElapsedTimer elapsed;
    elapsed.start();
    qint64 previousTick = 0;
    std::vector<double> loadTimerGaps;
    QTimer loadTimer;
    loadTimer.setTimerType(Qt::PreciseTimer);
    QObject::connect(&loadTimer, &QTimer::timeout, [&] {
      const auto now = elapsed.nsecsElapsed();
      loadTimerGaps.push_back((now - previousTick) / 1e6);
      previousTick = now;
    });
    loadTimer.start(10);
    require(window.addIqFile(iq, &issue), issue);
    require(waitUntil([&] {
      const auto* file = window.session().activeFile();
      return file && file->metadata.availability.status == LoadStatus::Ready;
    }, 120000), "Large IQ did not complete scanning");
    loadTimer.stop();
    report["scanMs"] = elapsed.nsecsElapsed() / 1e6;
    report["scanGuiTimerGap"] = spectralLatencies(loadTimerGaps);
    auto& session = window.session();
    child<QPushButton>(window, "manualAnnotationsTab")->click();
    session.setAuxiliaryMode(AuxiliaryMode::Psd);
    window.refresh();
    const auto settled = [&] { return plot->isDisplaySettled() && auxiliary->isDisplaySettled(); };
    require(waitUntil(settled, 60000), "First actual PSD and STFT did not settle");
    report["firstCompleteGraphMs"] = elapsed.nsecsElapsed() / 1e6;
    report["backend"] = plot->renderingBackend();
    require(software || plot->gpuReady(), "Native GPU renderer did not initialize");
    const auto center = session.activeFile()->metadata.centerFrequencyHz;
    const ViewRange view{{600000, 840000}, {center - 15000000, center + 15000000}};
    const auto frame = [&] { return software ? paint.count : plot->completedFrameCount(); };
    const auto measure = [&](auto sendInput) {
      const auto before = frame();
      QElapsedTimer operation;
      operation.start();
      sendInput();
      while (frame() == before && operation.elapsed() < 10000) {
        QCoreApplication::processEvents(QEventLoop::AllEvents, 3);
        if (frame() == before) QThread::msleep(1);
      }
      require(frame() > before, "Chart did not deliver an updated frame");
      return operation.nsecsElapsed() / 1e6;
    };
    const auto sendMouse = [&](QEvent::Type type, QPointF point,
                               Qt::MouseButton button, Qt::MouseButtons buttons) {
      QMouseEvent event(type, point, plot->mapToGlobal(point), button, buttons, Qt::NoModifier);
      QCoreApplication::sendEvent(plot, &event);
    };
    struct Scenario { const char* name; int objects; int segments; bool spread; };
    for (const auto& scenario : {Scenario{"none", 0, 0, false},
                                Scenario{"ordinary", 1000, 1, false},
                                Scenario{"mostly-outside", 1000, 100, true},
                                Scenario{"all-visible", 1000, 100, false}}) {
      spectralPressureFixture(window, view, scenario.objects, scenario.segments, scenario.spread);
      require(waitUntil(settled, 60000), "Fixture display did not settle");
      const auto plotArea = plot->plotRect();
      const auto visible = plot->visibleAnnotationRectCount();
      const auto mainBefore = plot->renderStatistics();
      const auto auxBefore = auxiliary->renderStatistics();
      if (captureMarkPixels && (scenario.objects == 0 || visible == 100000)) {
        const auto* surface = plot->findChild<AcceleratedSurface*>();
        const auto image = software ? plot->grab().toImage() : surface->grabFramebuffer();
        require(!image.isNull() && image.save(output.filePath(QString(scenario.name) + ".png")),
                "Could not capture the rendered mark layer");
        if (visible == 100000) {
          const auto& mark = session.activeFile()->marks.at(500);
          const auto& segment = mark.segments.at(50);
          const auto first = plot->toPixel(segment.range.time.begin, segment.range.frequency.lowerHz);
          const auto last = plot->toPixel(segment.range.time.end, segment.range.frequency.upperHz);
          const auto hit = plot->hitMark(QRectF(first, last).center());
          require(hit.id == mark.id && hit.segmentId == segment.id,
                  "Dense marks did not resolve the original record and segment");
          report["denseHitVerified"] = true;
        }
      }
      int tableResets = 0;
      auto* table = child<QTableView>(window, "manualAnnotationTable");
      const auto reset = QObject::connect(table->model(), &QAbstractItemModel::modelReset,
                                          [&] { ++tableResets; });
      std::vector<double> hover, drag, wheel, refine;
      for (int i = 0; i < samples; ++i) {
        const QPointF point(plotArea.left() + plotArea.width() * (.2 + .06 * (i % 10)),
                            plotArea.top() + plotArea.height() * (.32 + .045 * (i % 8)));
        hover.push_back(measure([&] { sendMouse(QEvent::MouseMove, point, Qt::NoButton, Qt::NoButton); }));
      }
      const auto mainAfterHover = plot->renderStatistics();
      const auto auxAfterHover = auxiliary->renderStatistics();
      const QPointF axis(plotArea.center().x(), plotArea.bottom() + 6);
      sendMouse(QEvent::MouseButtonPress, axis, Qt::LeftButton, Qt::LeftButton);
      for (int i = 0; i < samples; ++i) {
        const auto next = axis + QPointF(i % 2 ? -16 : 16, 0);
        drag.push_back(measure([&] { sendMouse(QEvent::MouseMove, next, Qt::NoButton, Qt::LeftButton); }));
      }
      const int resetsDuringPreview = tableResets;
      sendMouse(QEvent::MouseButtonRelease, axis, Qt::LeftButton, Qt::NoButton);
      require(waitUntil(settled, 60000), "Drag final display did not settle");
      for (int i = 0; i < samples; ++i) {
        elapsed.restart();
        wheel.push_back(measure([&] {
          const auto point = plotArea.center();
          QWheelEvent event(point, plot->mapToGlobal(point), {}, {0, i % 2 ? -120 : 120},
                            Qt::NoButton, Qt::NoModifier, Qt::NoScrollPhase, false);
          QCoreApplication::sendEvent(plot, &event);
        }));
        require(waitUntil(settled, 60000), "Wheel final display did not settle");
        refine.push_back(elapsed.nsecsElapsed() / 1e6);
      }
      QObject::disconnect(reset);
      scenarios.append(QJsonObject{{"name", scenario.name},
          {"segments", scenario.objects * scenario.segments}, {"visibleBeforeInput", visible},
          {"hover", spectralLatencies(hover)}, {"drag", spectralLatencies(drag)},
          {"wheel", spectralLatencies(wheel)}, {"wheelRefine", spectralLatencies(refine)},
          {"tableResetsDuringPreview", resetsDuringPreview}, {"mainBefore", mainBefore},
          {"mainAfterHover", mainAfterHover}, {"auxBefore", auxBefore}, {"auxAfterHover", auxAfterHover},
          {"mainAfter", plot->renderStatistics()}, {"auxAfter", auxiliary->renderStatistics()}});
    }
    if (const auto data = plot->currentSpectrogram(); data && !data->frames.empty()) {
      spectralCapturePower(output, *data);
      report["cacheExperiment"] = QJsonObject{{"frames", static_cast<int>(data->frames.size())},
                                             {"bins", static_cast<int>(data->frames.front()->linearPower.size())}};
    }
    report["pass"] = true;
  } catch (const std::exception& error) {
    report["pass"] = false;
    report["error"] = QString::fromUtf8(error.what());
  }
  report["scenarios"] = scenarios;
  if (!writeReport(output, report)) return 2;
  return report["pass"].toBool() ? 0 : 1;
}
