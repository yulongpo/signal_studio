#include "ffscn.hpp"

#include <limits>
#include <numeric>
#include <set>
#include <tuple>

#include <pocketfft_hdronly.h>

namespace ffscn {
namespace {
using Complex = std::complex<float>;
constexpr std::int64_t blockSize = 131'072;
constexpr std::int64_t margin = 480'000;
constexpr double tailLimit = 8e-5;

Complex sample(const std::vector<std::int16_t>& iq, std::int64_t i) {
    return {iq[2 * i] / 32768.0f, iq[2 * i + 1] / 32768.0f};
}

Complex mix(Complex value, std::int64_t index, double frequency) {
    double phase = std::fmod(-2 * pi * frequency * double(index) / sampleRate, 2 * pi);
    if (phase < 0) phase += 2 * pi;
    const double rounded = static_cast<float>(phase);
    return value * Complex{static_cast<float>(std::cos(rounded)), static_cast<float>(std::sin(rounded))};
}

void transform(std::vector<Complex>& values, bool forward) {
    const pocketfft::shape_t shape{values.size()};
    const pocketfft::stride_t stride{sizeof(Complex)};
    const float scale = forward ? 1.0f : 1.0f / float(values.size());
    pocketfft::c2c(shape, stride, stride, {0}, forward, values.data(), values.data(), scale);
}

std::vector<float> exactEnergy(const std::vector<std::int16_t>& iq, Time range,
                               double center, double width) {
    const auto count = range.second - range.first;
    std::vector<Complex> values(static_cast<std::size_t>(count));
    for (std::int64_t i = 0; i < count; ++i) values[i] = mix(sample(iq, range.first + i), i, center);
    transform(values, true);
    const double cutoff = width / 2, taper = std::max(width / 4, 1.0);
    for (std::int64_t i = 0; i < count; ++i) {
        const double frequency = double(std::min(i, count - i)) * (double(sampleRate) / double(count));
        const double transition = std::clamp((frequency - cutoff) / taper, 0.0, 1.0);
        values[i] *= float(0.5 * (1 + std::cos(pi * transition)));
    }
    transform(values, false);
    std::vector<float> power(values.size());
    std::transform(values.begin(), values.end(), power.begin(), [](Complex v) { return std::norm(v); });
    return power;
}

double sinc(double x) {
    return x == 0 ? 1 : std::sin(x) / x;
}

struct FirResult {
    std::vector<float> power;
    double peakAmplitude = 0;
};

std::optional<FirResult> firEnergy(const std::vector<std::int16_t>& iq, Time range,
                                   double center, double width) {
    const double cutoff = width / 2, taper = std::max(width / 4, 1.0);
    const double radiusValue = cutoff >= sampleRate / 2.0 ? 0 : std::ceil(
        cutoff + taper > sampleRate / 2.0 ? sampleRate / (pi * taper * tailLimit) :
        std::max(sampleRate / taper, sampleRate / taper / std::sqrt(3 * pi * tailLimit)));
    if (radiusValue > 262143) return std::nullopt;
    const auto radius = static_cast<std::int64_t>(radiusValue);
    const auto count = range.second - range.first;
    const auto block = std::min({count, blockSize, (std::int64_t{1} << 20) - 2 * radius});
    std::size_t fftSamples = 1;
    while (fftSamples < static_cast<std::size_t>(block + 2 * radius)) fftSamples *= 2;
    std::vector<Complex> kernel(fftSamples), work(fftSamples);
    if (cutoff >= sampleRate / 2.0) {
        kernel[0] = 1;
    } else {
        const double d = std::min(taper, sampleRate / 2.0 - cutoff);
        const double upper = cutoff + d, a = pi / taper;
        const auto cosinePiece = [&](double beta) {
            return d * sinc(beta * d / 2) * std::cos(beta * (cutoff + d / 2) - a * cutoff);
        };
        for (std::int64_t i = -radius; i <= radius; ++i) {
            const double w = 2 * pi * double(i) / sampleRate;
            kernel[i + radius] = float((cutoff * sinc(w * cutoff) + upper * sinc(w * upper) +
                0.5 * (cosinePiece(a - w) + cosinePiece(a + w))) / sampleRate);
        }
    }
    transform(kernel, true);
    FirResult out;
    out.power.resize(static_cast<std::size_t>(count));
    float peakPower = 0;
    for (std::int64_t first = 0; first < count; first += block) {
        const auto size = std::min(block, count - first);
        for (std::int64_t j = 0; j < size + 2 * radius; ++j) {
            auto index = (first + j - radius) % count;
            if (index < 0) index += count;
            const auto raw = sample(iq, range.first + index);
            peakPower = std::max(peakPower, std::norm(raw));
            work[j] = mix(raw, index, center);
        }
        std::fill(work.begin() + size + 2 * radius, work.end(), Complex{});
        transform(work, true);
        for (std::size_t i = 0; i < fftSamples; ++i) work[i] *= kernel[i];
        transform(work, false);
        for (std::int64_t j = 0; j < size; ++j) out.power[first + j] = std::norm(work[2 * radius + j]);
    }
    out.peakAmplitude = std::sqrt(double(peakPower));
    return out;
}

std::vector<float> causalSmooth(const std::vector<float>& energy) {
    std::vector<double> prefix(energy.size());
    // Maintain a double-precision prefix while the energy and outputs stay f32.
    double total = 0;
    for (std::size_t i = 0; i < energy.size(); ++i) {
        total += energy[i];
        prefix[i] = total;
    }
    std::vector<float> result(energy.size());
    for (std::size_t i = 0; i < energy.size(); ++i) {
        const double delayed = i >= smooth ? prefix[i - smooth] : 0;
        result[i] = static_cast<float>((prefix[i] - delayed) / smooth);
    }
    return result;
}

template <typename Value>
std::vector<Time> runs(const std::vector<Value>& values, double threshold, std::int64_t minimum,
                       std::int64_t gap, bool split, double* fraction = nullptr) {
    std::vector<Time> result;
    std::int64_t onset = -1, onCount = 0;
    const auto count = static_cast<std::int64_t>(values.size());
    for (std::int64_t i = 0; i <= count; ++i) {
        const bool on = i < count && values[i] > threshold;
        if (on) {
            ++onCount;
            if (onset < 0) onset = i;
        } else if (onset >= 0) {
            if (i - onset >= minimum) {
                if (!result.empty() && (!split || onset - result.back().second < gap)) {
                    result.back().second = i;
                } else {
                    result.emplace_back(onset, i);
                }
            }
            onset = -1;
        }
    }
    if (fraction) *fraction = double(onCount) / double(count);
    return result;
}

struct Gate {
    double noise, burst, threshold;
    std::vector<Time> activity;
    std::string reason;
};

Gate sampleGate(const std::vector<float>& smoothed, bool continuous) {
    auto workspace = smoothed;
    const double noise = quantile(workspace, 0.005);
    const double burst = quantile(workspace, 0.5);
    const double threshold = noise + (continuous ? 0.5 : 0.6) * (burst - noise);
    Gate gate{noise, burst, threshold, {}, {}};
    if (burst <= noise * 1.3) {
        gate.reason = "sample-burst-noise-ratio-too-low";
    } else {
        double onFraction = 0;
        gate.activity = runs(smoothed, float(threshold), minOn, minOff, !continuous, &onFraction);
        if (onFraction < 0.03) {
            gate.reason = "sample-on-fraction-too-low";
        } else if (gate.activity.empty()) {
            gate.reason = "sample-no-sustained-on-run";
        }
        if (!gate.reason.empty()) gate.activity.clear();
    }
    return gate;
}

bool precisionGuard(const std::vector<float>& smoothed, const Gate& gate, bool continuous,
                    double maxPower, double peakInput) {
    if (peakInput == 0) return true;
    constexpr double u32 = 0x1p-24, u64 = 0x1p-53, g3 = 3 * u32 / (1 - 3 * u32);
    const double delta = 2e-4 * peakInput;
    const double y = std::sqrt(maxPower / (1 - g3));
    const double powerError = 2 * y * delta + delta * delta +
        g3 * (y * y + (y + delta) * (y + delta));
    const double roundings = 2 * double(smoothed.size()) * u64;
    const double gamma = roundings / (1 - roundings);
    const double rolling = gamma * (smooth + 2.0) / smooth *
        (maxPower + (y + delta) * (y + delta) * (1 + g3));
    const double peak = *std::max_element(smoothed.begin(), smoothed.end());
    const double allowance = powerError + rolling + 8 * u32 * (peak + powerError + rolling);
    const double qerr = allowance + 8 * u32 * (peak + allowance);
    if (gate.burst + qerr <= 1.3 * (gate.noise - qerr)) return true;
    if (gate.burst - qerr <= 1.3 * (gate.noise + qerr) ||
        std::abs(gate.threshold) <= 2 * qerr) return false;
    double mayFraction = 0, mustFraction = 0;
    const float inf = std::numeric_limits<float>::infinity();
    const auto upper = runs(smoothed, std::nextafter(float(gate.threshold - qerr), -inf) - allowance,
                            minOn, minOff, !continuous, &mayFraction);
    if (mayFraction < 0.03) return true;
    const auto lower = runs(smoothed, std::nextafter(float(gate.threshold + qerr), inf) + allowance,
                            minOn, minOff, !continuous, &mustFraction);
    if (mustFraction < 0.03 || lower.size() != upper.size()) return false;
    constexpr int tolerance = 3000;
    for (std::size_t i = 0; i < lower.size(); ++i) {
        const auto a = lower[i].first - upper[i].first;
        const auto b = upper[i].second - lower[i].second;
        if (a < 0 || b < 0 || a > tolerance || b > tolerance) return false;
    }
    return true;
}

std::vector<Time> coarse(const std::vector<float>& spectra, const Track& track) {
    const auto start = (track.nominal.first + hop - 1) / hop;
    const auto end = (track.nominal.second + hop - 1) / hop;
    const auto index = [](double value) {
        return std::clamp(int(std::ceil((value - lowestHz) / binHz)), 0, fftSize - 1);
    };
    const auto lo = index(track.frequency.first), hi = index(track.frequency.second);
    const auto bins = hi - lo + 1;
    const int strongest = std::max(1, (bins + 19) / 20);
    std::vector<double> profile(static_cast<std::size_t>(end - start));
    std::vector<float> workspace(static_cast<std::size_t>(bins));
    for (auto frame = start; frame < end; ++frame) {
        std::copy_n(spectra.data() + frame * fftSize + lo, bins, workspace.data());
        const auto split = workspace.end() - strongest;
        std::nth_element(workspace.begin(), split, workspace.end());
        profile[frame - start] = std::accumulate(split, workspace.end(), 0.0) / strongest;
    }
    auto scratch = profile;
    const double threshold = quantile(scratch, 0.20) + 6;
    auto detected = runs(profile, threshold, 1, 20, true);
    detected.erase(std::remove_if(detected.begin(), detected.end(), [](Time r) {
        return r.second - r.first < 10;
    }), detected.end());
    for (auto& r : detected) r = {(start + r.first) * hop, (start + r.second) * hop};
    return detected;
}

Region united(Region a, Region b) {
    return {envelope(a.time, b.time), envelope(a.band, b.band),
            envelope(a.coarseBand, b.coarseBand)};
}

void scoreRecord(Record& record, const std::map<int, float>& scores) {
    record.scoreMean.reset();
    record.scoreMax.reset();
    if (scores.empty()) return;
    double total = 0;
    float maximum = 0;
    for (const auto& [id, score] : scores) {
        total += score;
        maximum = std::max(maximum, score);
    }
    record.scoreMean = total / double(scores.size());
    record.scoreMax = maximum;
}
}  // namespace

Record refineTrack(const Track& track, Frequency coarseBand, const std::vector<std::int16_t>& iq,
                   const std::vector<float>& spectra) {
    const Time range{std::max<std::int64_t>(0, track.nominal.first - margin),
                     std::min<std::int64_t>(sampleCount, track.nominal.second + margin)};
    const double center = (track.frequency.first + track.frequency.second) / 2;
    const double width = track.frequency.second - track.frequency.first;
    const bool continuous = double(track.windows.size()) / windowCount >= 0.7;
    std::optional<Gate> gate;
    std::string route = "fir";
    if (range.second - range.first > (1 << 20) && width / sampleRate >= 0.002) {
        if (auto energy = firEnergy(iq, range, center, width)) {
            const auto smoothed = causalSmooth(energy->power);
            auto proposal = sampleGate(smoothed, continuous);
            if (precisionGuard(smoothed, proposal, continuous,
                               *std::max_element(energy->power.begin(), energy->power.end()),
                               energy->peakAmplitude)) {
                gate = std::move(proposal);
            }
        }
    }
    if (!gate) {
        route = "legacy-exact";
        gate = sampleGate(causalSmooth(exactEnergy(iq, range, center, width)), continuous);
    }
    auto activity = std::move(gate->activity);
    auto reason = std::move(gate->reason);
    if (reason.empty()) {
        for (auto& r : activity) {
            r.first += range.first;
            r.second += range.first;
        }
    } else {
        activity = coarse(spectra, track);
        if (!activity.empty()) reason += "; measured-coarse-fallback";
    }
    const Frequency band{std::max(lowestHz, track.frequency.first),
                         std::min(highestHz, track.frequency.second)};
    Record record;
    record.observation = {track.nominal, band, coarseBand};
    record.reason = std::move(reason);
    record.route = std::move(route);
    for (const auto& time : activity) record.segments.push_back({time, band, coarseBand});
    std::map<int, float> scores;
    for (const auto& [id, bands] : track.windows) {
        for (const auto& hit : bands) scores[id] = std::max(scores[id], hit.score);
    }
    scoreRecord(record, scores);
    if (!track.sealed) record.windows = std::move(scores);
    return record;
}

std::vector<Record> fuseEvents(const std::vector<Record>& records, BandwidthMode mode) {
    struct Event {
        Region region;
        std::set<std::size_t> parents;
    };
    std::vector<Event> events;
    for (std::size_t i = 0; i < records.size(); ++i) {
        for (const auto& segment : records[i].segments) events.push_back({segment, {i}});
    }
    using Key = std::tuple<double, double, std::int64_t, std::size_t, std::size_t>;
    while (true) {
        std::vector<std::size_t> order(events.size());
        std::iota(order.begin(), order.end(), 0);
        std::sort(order.begin(), order.end(), [&](std::size_t a, std::size_t b) {
            return std::tie(events[a].region.band.first, a) < std::tie(events[b].region.band.first, b);
        });
        std::optional<Key> best;
        for (std::size_t p = 0; p < order.size(); ++p) {
            const auto& a = events[order[p]].region;
            for (std::size_t q = p + 1; q < order.size(); ++q) {
                const auto& b = events[order[q]].region;
                if (b.band.first >= a.band.second) break;
                if (overlap(a.time, b.time) < 0) continue;
                if (const auto match = carrierMatch(a.band, b.band)) {
                    const auto [i, j] = std::minmax(order[p], order[q]);
                    const Key key{-match->first, match->second, std::min(a.time.first, b.time.first), i, j};
                    if (!best || key < *best) best = key;
                }
            }
        }
        if (!best) break;
        const auto i = std::get<3>(*best), j = std::get<4>(*best);
        events[i].region = united(events[i].region, events[j].region);
        events[i].parents.insert(events[j].parents.begin(), events[j].parents.end());
        events.erase(events.begin() + static_cast<std::ptrdiff_t>(j));
    }
    std::vector<std::size_t> roots(records.size());
    std::iota(roots.begin(), roots.end(), 0);
    const auto root = [&](std::size_t i) {
        while (roots[i] != i) i = roots[i];
        return i;
    };
    for (const auto& event : events) {
        const auto first = root(*event.parents.begin());
        for (auto parent : event.parents) roots[root(parent)] = first;
    }
    std::map<std::size_t, std::vector<std::size_t>> groups;
    for (std::size_t i = 0; i < records.size(); ++i) groups[root(i)].push_back(i);
    std::vector<Record> output;
    for (const auto& [id, members] : groups) {
        auto record = records[members.front()];
        if (members.size() > 1) {
            record.windows.clear();
            record.route = "fused";
            for (auto i : members) {
                const auto& original = records[i];
                record.observation = united(record.observation, original.observation);
                for (const auto& [window, score] : original.windows) {
                    record.windows[window] = std::max(record.windows[window], score);
                }
                if (!original.reason.empty()) record.reason = "fused activity includes fallback";
            }
            scoreRecord(record, record.windows);
        }
        record.segments.clear();
        for (const auto& event : events) {
            if (root(*event.parents.begin()) == id) record.segments.push_back(event.region);
        }
        if (mode == BandwidthMode::Coarse) {
            // Fused activity keeps the envelope width of its contributing coarse bands.
            auto& observation = record.observation;
            observation.band = withCoarseBandwidth(observation.coarseBand, observation.band);
            for (auto& segment : record.segments) {
                segment.band = withCoarseBandwidth(segment.coarseBand, segment.band);
            }
        }
        std::sort(record.segments.begin(), record.segments.end(), [](Region a, Region b) {
            return std::tie(a.time.first, a.time.second, a.band.first, a.band.second) <
                   std::tie(b.time.first, b.time.second, b.band.first, b.band.second);
        });
        output.push_back(std::move(record));
    }
    return output;
}
}  // namespace ffscn
