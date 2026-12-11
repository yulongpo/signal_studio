#include "ffscn.hpp"

#include <numeric>
#include <tuple>

namespace ffscn {
double iou(Frequency a, Frequency b) {
    return std::max(0.0, overlap(a, b)) /
           std::max(1e-9, std::max(a.second, b.second) - std::min(a.first, b.first));
}

std::optional<std::pair<double, double>> carrierMatch(Frequency a, Frequency b) {
    const double common = overlap(a, b);
    if (common <= 0) return std::nullopt;
    const double narrow = std::min(a.second - a.first, b.second - b.first);
    const double containment = common / std::max(narrow, 1e-9);
    const double distance = std::abs((a.first + a.second - b.first - b.second) * 0.5);
    const double similarity = iou(a, b);
    if (similarity >= 0.3 || (containment >= 0.3 && distance <= narrow / 2 + 2 * binHz)) {
        return std::pair{std::max(similarity, containment), distance};
    }
    return std::nullopt;
}

std::vector<Band> decode(const float* heads) {
    const auto* widths = heads + headWidth;
    const auto* offsets = widths + headWidth;
    std::vector<int> peaks;
    for (int i = 0; i < headWidth; ++i) {
        if (!std::isfinite(heads[i]) || heads[i] < 0 || heads[i] > 1 ||
            !std::isfinite(offsets[i]) || offsets[i] < 0 || offsets[i] > 1 ||
            !std::isfinite(widths[i]) || widths[i] < 0) {
            throw std::runtime_error("Invalid activated FFSCN output");
        }
        if (heads[i] > scoreThreshold &&
            heads[i] == *std::max_element(heads + std::max(0, i - 3),
                                         heads + std::min(headWidth, i + 4))) {
            peaks.push_back(i);
        }
    }
    std::stable_sort(peaks.begin(), peaks.end(), [heads](int a, int b) { return heads[a] > heads[b]; });
    if (peaks.size() > topK) peaks.resize(topK);
    std::vector<Band> kept;
    for (const int i : peaks) {
        const float center = (float(i) + offsets[i]) * 4.0f;
        const float radius = (widths[i] * 4.0f) * 0.5f;
        const Frequency band{std::clamp(center - radius, 0.0f, float(fftSize - 1)),
                             std::clamp(center + radius, 0.0f, float(fftSize - 1))};
        if (band.first < band.second &&
            std::none_of(kept.begin(), kept.end(), [&](const Band& p) { return iou(band, p.span) > nmsIou; })) {
            kept.push_back({band, heads[i], i});
        }
    }
    return kept;
}

namespace {
void hit(Track& track, int index, const Band& band, Time nominal) {
    track.windows[index] = {band};
    track.nominal = envelope(track.nominal, nominal);
    Frequency sum{0, 0};
    for (const auto& entry : track.windows) {
        if (entry.second.size() > 1) {
            track.frequency = envelope(track.frequency, band.span);
            return;
        }
        sum.first += entry.second.front().span.first;
        sum.second += entry.second.front().span.second;
    }
    const auto count = double(track.windows.size());
    track.frequency = {sum.first / count, sum.second / count};
}

void fuseOpen(std::vector<Track>& tracks) {
    using Key = std::tuple<std::int64_t, double, double, std::int64_t, std::size_t, std::size_t>;
    while (tracks.size() > 1) {
        std::vector<std::size_t> order(tracks.size());
        std::iota(order.begin(), order.end(), 0);
        std::sort(order.begin(), order.end(), [&](std::size_t a, std::size_t b) {
            return std::tie(tracks[a].frequency.first, a) < std::tie(tracks[b].frequency.first, b);
        });
        std::optional<Key> best;
        for (std::size_t p = 0; p < order.size(); ++p) {
            const auto& a = tracks[order[p]];
            for (std::size_t q = p + 1; q < order.size(); ++q) {
                const auto& b = tracks[order[q]];
                if (b.frequency.first >= a.frequency.second) break;
                const auto gap = -overlap(a.nominal, b.nominal);
                if (gap > minOff) continue;
                if (const auto match = carrierMatch(a.frequency, b.frequency)) {
                    const auto [i, j] = std::minmax(order[p], order[q]);
                    const Key key{std::max<std::int64_t>(0, gap), -match->first, match->second,
                                  std::min(a.nominal.first, b.nominal.first), i, j};
                    if (!best || key < *best) best = key;
                }
            }
        }
        if (!best) return;
        const auto i = std::get<4>(*best);
        const auto j = std::get<5>(*best);
        auto& a = tracks[i];
        const auto& b = tracks[j];
        a.frequency = envelope(a.frequency, b.frequency);
        a.nominal = envelope(a.nominal, b.nominal);
        for (const auto& entry : b.windows) {
            auto& bands = a.windows[entry.first];
            bands.insert(bands.end(), entry.second.begin(), entry.second.end());
        }
        tracks.erase(tracks.begin() + static_cast<std::ptrdiff_t>(j));
    }
}
}  // namespace

std::vector<Track> trackCandidates(const std::vector<std::vector<Band>>& windows) {
    std::vector<Track> active, closed;
    for (int index = 0; index < windowCount; ++index) {
        const Time nominal{index * step * hop, (index * step + framesPerWindow) * hop};
        for (std::size_t i = active.size(); i-- > 0;) {
            // A nonzero fragment gap seals by physical time before association.
            if (nominal.first - active[i].nominal.second <= minOff) continue;
            active[i].sealed = true;
            closed.push_back(std::move(active[i]));
            active.erase(active.begin() + static_cast<std::ptrdiff_t>(i));
        }
        auto bands = windows[index];
        for (auto& band : bands) {
            band.span = {lowestHz + band.span.first * binHz, lowestHz + band.span.second * binHz};
        }
        std::vector<std::tuple<double, float, std::size_t, std::size_t>> pairs;
        for (std::size_t i = 0; i < active.size(); ++i) {
            for (std::size_t j = 0; j < bands.size(); ++j) {
                const double score = iou(active[i].frequency, bands[j].span);
                if (score >= 0.3) pairs.emplace_back(-score, -bands[j].score, i, j);
            }
        }
        std::sort(pairs.begin(), pairs.end());
        std::vector<bool> usedTracks(active.size()), usedBands(bands.size());
        for (const auto& [iouScore, bandScore, i, j] : pairs) {
            if (usedTracks[i] || usedBands[j]) continue;
            hit(active[i], index, bands[j], nominal);
            usedTracks[i] = usedBands[j] = true;
        }
        for (std::size_t j = 0; j < bands.size(); ++j) {
            if (!usedBands[j]) active.push_back({bands[j].span, nominal, {{index, {bands[j]}}}});
        }
        fuseOpen(active);
    }
    closed.insert(closed.end(), std::make_move_iterator(active.begin()), std::make_move_iterator(active.end()));
    closed.erase(std::remove_if(closed.begin(), closed.end(), [](const Track& t) {
        return t.windows.size() < minHits;
    }), closed.end());
    std::stable_sort(closed.begin(), closed.end(), [](const Track& a, const Track& b) {
        return std::tie(a.frequency.first, a.nominal, a.frequency.second) <
               std::tie(b.frequency.first, b.nominal, b.frequency.second);
    });
    return closed;
}

Frequency withCoarseBandwidth(Frequency coarse, Frequency localized) {
    const double width = coarse.second - coarse.first;
    if (width >= highestHz - lowestHz) return {lowestHz, highestHz};
    const double center = (localized.first + localized.second) / 2;
    const double low = std::clamp(center - width / 2, lowestHz, highestHz - width);
    return {low, low + width};
}

double frequencyRefine(const std::vector<float>& spectra, std::vector<Track>& tracks) {
    if (tracks.empty()) return 0;
    const double floor = [&] {
        auto values = spectra;
        return quantile(values, 0.10);
    }();
    const double threshold = floor + noiseMarginDb;
    const auto index = [](double hz) {
        return std::clamp(static_cast<int>(std::ceil((hz - lowestHz) / binHz)), 0, fftSize - 1);
    };
    for (auto& track : tracks) {
        const auto first = (track.nominal.first + hop - 1) / hop;
        const auto after = (track.nominal.second + hop - 1) / hop;
        if (after - first < 3) continue;
        int a = index(track.frequency.first);
        int b = index(track.frequency.second);
        const int width = b - a + 1;
        std::vector<double> mean(width);
        for (auto row = first; row < after; ++row) {
            for (int col = 0; col < width; ++col) mean[col] += spectra[std::size_t(row) * fftSize + a + col];
        }
        const double totalThreshold = threshold * double(after - first);
        const auto peak = static_cast<int>(std::max_element(mean.begin(), mean.end()) - mean.begin());
        if (mean[peak] > totalThreshold) {
            int left = peak, right = peak;
            while (left > 0 && mean[left - 1] > totalThreshold) --left;
            while (right + 1 < width && mean[right + 1] > totalThreshold) ++right;
            const int measured = right - left + 1;
            if (measured < 0.5 * width) {
                const int keep = std::max(measured, static_cast<int>(std::ceil(width * 0.1)));
                const int start = std::max(0, static_cast<int>(std::floor((left + right - keep + 1) / 2.0)));
                const int end = std::min(width - 1, start + keep - 1);
                b = a + end;
                a += std::max(0, end - keep + 1);
            }
        }
        track.frequency = {lowestHz + (a - 0.5) * binHz, lowestHz + (b + 0.5) * binHz};
    }
    return floor;
}
}  // namespace ffscn
