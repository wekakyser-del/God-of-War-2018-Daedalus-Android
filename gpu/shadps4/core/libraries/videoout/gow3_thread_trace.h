// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#if defined(__linux__)

#include <algorithm>
#include <array>
#include <atomic>
#include <charconv>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <cstdint>
#include <dirent.h>
#include <fstream>
#include <limits>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>
#include <unordered_map>
#include <vector>

#ifdef __ANDROID__
#include "../../../video_core/renderer_vulkan/gow3_affinity.h"
#endif
#include <sys/resource.h>
#ifdef __ANDROID__
#include <malloc.h>
#endif
#include <time.h>
#include <unistd.h>

namespace Libraries::VideoOut::Gow3ThreadTrace {

struct ParsedTaskStat {
    std::string name;
    std::uint64_t cpu_ticks{};
    std::uint64_t major_faults{};
    int processor{-1};
    char state{'?'};
};

inline bool ParseTaskStat(std::string_view line, ParsedTaskStat& out) {
    const size_t open = line.find('(');
    const size_t close = line.rfind(')');
    if (open == std::string_view::npos || close == std::string_view::npos || close <= open ||
        close + 2 >= line.size()) {
        return false;
    }
    out.name.assign(line.substr(open + 1, close - open - 1));
    line.remove_prefix(close + 2);
    std::uint64_t user_ticks = 0;
    std::uint64_t system_ticks = 0;
    bool have_user = false;
    bool have_system = false;
    bool have_processor = false;
    size_t field = 0; // The first token after comm is proc stat field 3 (state).
    while (!line.empty()) {
        const size_t end = line.find(' ');
        const auto token = line.substr(0, end == std::string_view::npos ? line.size() : end);
        if (field == 0 && !token.empty()) {
            out.state = token[0];
        }
        if (field == 9 || field == 11 || field == 12 || field == 36) {
            std::uint64_t value = 0;
            const auto [ptr, ec] = std::from_chars(token.data(), token.data() + token.size(), value);
            if (ec != std::errc{} || ptr != token.data() + token.size()) {
                return false;
            }
            if (field == 9) {
                out.major_faults = value;
            } else if (field == 11) {
                user_ticks = value;
                have_user = true;
            } else if (field == 12) {
                system_ticks = value;
                have_system = true;
            } else if (value <= static_cast<std::uint64_t>(std::numeric_limits<int>::max())) {
                out.processor = static_cast<int>(value);
                have_processor = true;
            }
        }
        if (end == std::string_view::npos) {
            break;
        }
        line.remove_prefix(end + 1);
        ++field;
    }
    if (!have_user || !have_system || !have_processor) {
        return false;
    }
    out.cpu_ticks = user_ticks + system_ticks;
    return true;
}

class Sampler {
public:
    static Sampler& Instance() {
        static Sampler sampler;
        return sampler;
    }

    void Report() {
        if (!enabled) {
            return;
        }
        struct Row {
            int tid{};
            std::string name;
            double cpu_ms{};
            double total_cpu_ms{};
            std::array<std::uint64_t, 64> core_hits{};
            std::uint64_t active_samples{};
            std::uint64_t major_faults{};
            int processor{-1};
            char state{'?'};
            double age_s{};
            double idle_s{};
        };
        std::vector<Row> rows;
        {
            std::scoped_lock lock{mutex};
            rows.reserve(tasks.size());
            const auto now = std::chrono::steady_clock::now();
            for (auto& [tid, task] : tasks) {
                const auto ticks = task.window_ticks;
#ifdef __ANDROID__
                // v12: the Lua GC scheduler often consumes less than one
                // proc tick per report window; dropping zero-tick rows hid
                // it entirely (no LuaGC[policy=...] line in v11 logs).
                const bool always = Gow3Affinity::LuaScheduler(task.name);
#else
                const bool always = false;
#endif
                if (ticks || always) {
                    Row row;
                    row.tid = tid;
                    row.name = task.name;
                    row.cpu_ms = double(ticks) * 1000.0 / double(ticks_per_second);
                    row.total_cpu_ms =
                        double(task.total_ticks) * 1000.0 / double(ticks_per_second);
                    row.core_hits = task.window_core_hits;
                    row.active_samples = task.window_active_samples;
                    row.major_faults = task.major_faults;
                    row.processor = task.processor;
                    row.state = task.state;
                    row.age_s = std::chrono::duration<double>(now - task.first_seen).count();
                    row.idle_s = std::chrono::duration<double>(now - task.last_active).count();
                    rows.push_back(std::move(row));
                }
                task.window_ticks = 0;
                task.window_core_hits.fill(0);
                task.window_active_samples = 0;
            }
        }
        const double sampler_ms = sampler_cpu_ns.exchange(0, std::memory_order_relaxed) / 1e6;
        const auto emit_core = [&](int core) {
            std::vector<const Row*> active;
            for (const auto& row : rows) {
                if (core < static_cast<int>(row.core_hits.size()) && row.core_hits[core]) {
                    active.push_back(&row);
                }
            }
            std::sort(active.begin(), active.end(), [core](const Row* a, const Row* b) {
                if (a->core_hits[core] != b->core_hits[core]) {
                    return a->core_hits[core] > b->core_hits[core];
                }
                return a->cpu_ms > b->cpu_ms;
            });
            std::printf(" core%d[", core);
            const size_t count = std::min<size_t>(6, active.size());
            for (size_t i = 0; i < count; ++i) {
                const auto& row = *active[i];
                std::printf("%s%d:%s cpu=%.1fms", i ? ";" : "", row.tid,
                            row.name.c_str(), row.cpu_ms);
                std::printf(" core%d_hits=%llu", core,
                            static_cast<unsigned long long>(row.core_hits[core]));
            }
            std::printf("]");
        };
        std::printf("GOW CPU thread trace: interval=250ms; per-thread CPU from proc ticks "
                    "(tick resolution); core attribution is last-processor sample counts, "
                    "not exact residency; sampler_cpu_ms=%.2f;",
                    sampler_ms);
        emit_core(6);
        emit_core(7);
#ifdef __ANDROID__
        // Reuse the existing samples. No new polling or per-frame syscalls.
        for (const auto& row : rows) {
            if (Gow3Affinity::LuaScheduler(row.name)) {
                char affinity[128] = "{}";
                cpu_set_t mask{};
                if (sched_getaffinity(row.tid, sizeof(mask), &mask) == 0) {
                    Gow3Affinity::FormatCpus(mask, affinity, sizeof(affinity));
                }
                char wchan[64] = "-";
                {
                    char path[64];
                    std::snprintf(path, sizeof(path), "/proc/self/task/%d/wchan", row.tid);
                    if (auto* file = std::fopen(path, "r")) {
                        if (std::fgets(wchan, sizeof(wchan), file)) {
                            wchan[std::strcspn(wchan, "\n")] = '\0';
                            if (!wchan[0]) std::snprintf(wchan, sizeof(wchan), "-");
                        }
                        std::fclose(file);
                    }
                }
                std::printf(" LuaGC[policy=%s tid=%d state=%c wchan=%s cpu_ms=%.1f total_cpu_ms=%.1f "
                            "active_samples=%llu last_cpu=%d affinity=%s core6_hits=%llu "
                            "core7_hits=%llu majflt=%llu age_s=%.1f idle_s=%.1f]",
                            Gow3Affinity::KeepLuaMask() ? "android" : "default", row.tid,
                            row.state, wchan, row.cpu_ms, row.total_cpu_ms,
                            static_cast<unsigned long long>(row.active_samples), row.processor,
                            affinity, static_cast<unsigned long long>(row.core_hits[6]),
                            static_cast<unsigned long long>(row.core_hits[7]),
                            static_cast<unsigned long long>(row.major_faults), row.age_s,
                            row.idle_s);
            }
        }
#endif
        std::printf("\n");
    }

private:
    struct Task {
#ifdef __ANDROID__
        Gow3Affinity::AuditRetry retry{};
#endif
        std::string name;
        std::uint64_t previous_ticks{};
        bool primed{};
        std::uint64_t window_ticks{};
        std::uint64_t total_ticks{};
        std::uint64_t major_faults{};
        int processor{-1};
        char state{'?'};
        std::chrono::steady_clock::time_point first_seen{std::chrono::steady_clock::now()};
        std::chrono::steady_clock::time_point last_active{first_seen};
        std::array<std::uint64_t, 64> window_core_hits{};
        std::uint64_t window_active_samples{};
    };

    Sampler() {
        const char* trace = std::getenv("GOW3_THREAD_TRACE");
        enabled = trace && trace[0] == '1';
#ifdef __ANDROID__
        enabled = enabled || Gow3Affinity::SelectedProfile() != 0;
#endif
        ticks_per_second = static_cast<std::uint64_t>(std::max<long>(1, sysconf(_SC_CLK_TCK)));
        if (enabled) {
            std::printf("GOW CPU thread trace enabled: interval=250ms, /proc/self/task stat\n");
            worker = std::jthread([this](std::stop_token stop) { Loop(stop); });
        }
    }

    static std::uint64_t ThreadCpuNs() {
        timespec time{};
        if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &time) != 0) {
            return 0;
        }
        return std::uint64_t(time.tv_sec) * 1'000'000'000ull + std::uint64_t(time.tv_nsec);
    }

    void Loop(std::stop_token stop) {
        while (!stop.stop_requested()) {
            const auto start = ThreadCpuNs();
            SampleTasks();
            if (sample155++%20==0) Memory155();
            const auto end = ThreadCpuNs();
            if (end >= start) {
                sampler_cpu_ns.fetch_add(end - start, std::memory_order_relaxed);
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(250));
        }
    }

    // Sample on the diagnostics worker, outside its mutex. Negative fields
    // indicate counters the OS did not expose. Faults here are process totals,
    // not the renderer's tracked write faults.
    long minimum198=-1;
    long previous_major198=-1;
    unsigned samples198=0, below198=0;
    // v12 telemetry: hottest CPU/soc thermal zone and battery temperature
    // from sysfs; -1 when the device does not expose them to the app.
    static double ThermalC(bool battery) {
        double best = -1;
        for (int zone = 0; zone < 256; ++zone) {
            char path[96];
            std::snprintf(path, sizeof(path), "/sys/class/thermal/thermal_zone%d/type", zone);
            auto* file = std::fopen(path, "r");
            if (!file) continue;
            char type[64]{};
            const bool got = std::fgets(type, sizeof(type), file) != nullptr;
            std::fclose(file);
            if (!got) continue;
            const std::string_view name{type};
            // v13: Qualcomm battery zones are commonly "bms"/"batt_therm",
            // never containing "battery" (batteryTempC stayed -1); CPU zones
            // also appear as tsens/cpuss/gpuss. Match case-insensitively.
            std::string lower{name};
            for (auto& c : lower) c = char(std::tolower((unsigned char)c));
            const std::string_view lname{lower};
            const bool match = battery ? (lname.find("batt") != std::string_view::npos ||
                                          lname.find("bms") != std::string_view::npos)
                                       : (lname.find("cpu") != std::string_view::npos ||
                                          lname.find("soc") != std::string_view::npos ||
                                          lname.find("cluster") != std::string_view::npos ||
                                          lname.find("tsens") != std::string_view::npos ||
                                          lname.find("cpuss") != std::string_view::npos ||
                                          lname.find("gpuss") != std::string_view::npos);
            if (!match) continue;
            std::snprintf(path, sizeof(path), "/sys/class/thermal/thermal_zone%d/temp", zone);
            file = std::fopen(path, "r");
            if (!file) continue;
            long raw = -1;
            if (std::fscanf(file, "%ld", &raw) == 1 && raw > 0) {
                // Vendor battery zones may report tenths (350 = 35.0 C),
                // which the old scaling rejected as >= 150.
                const double celsius = raw > 1000 ? raw / 1000.0
                                       : raw > 100 ? raw / 10.0 : double(raw);
                if (celsius > best && celsius < 150) best = celsius;
            }
            std::fclose(file);
        }
        if (battery && best < 0) {
            for (const char* supply : {"battery", "bms", "battery0", "main"}) {
                char path[96];
                std::snprintf(path, sizeof(path), "/sys/class/power_supply/%s/temp", supply);
                if (auto* file = std::fopen(path, "r")) {
                    long raw = -1;
                    if (std::fscanf(file, "%ld", &raw) == 1 && raw > 0 && raw < 1500)
                        best = raw / 10.0;
                    std::fclose(file);
                    if (best >= 0) break;
                }
            }
        }
        return best;
    }
    void Memory155() {
        long available=-1, swap_free=-1, rss=-1, swap=-1;
        const auto read = [](const char* path,const char* a,long& x,const char* b,long& y) {
            auto* file=std::fopen(path,"r");
            if (!file) return;
            char line[192];
            while ((x<0 || y<0) && std::fgets(line,sizeof(line),file)) {
                const std::string_view field{line};
                if (field.starts_with(a)) std::sscanf(line,"%*s %ld",&x);
                if (field.starts_with(b)) std::sscanf(line,"%*s %ld",&y);
            }
            std::fclose(file);
        };
        read("/proc/meminfo","MemAvailable:",available,"SwapFree:",swap_free);
        if (available>=0) {
            ++samples198;
            below198+=available<1536L*1024;
            if (minimum198<0 || available<minimum198) minimum198=available;
        }
        read("/proc/self/status","VmRSS:",rss,"VmSwap:",swap);
        struct rusage usage{};
        const bool ok=getrusage(RUSAGE_SELF,&usage)==0;
        const long major = ok ? long(usage.ru_majflt) : -1L;
        const long major_delta =
            major >= 0 && previous_major198 >= 0 ? major - previous_major198 : -1L;
        if (major >= 0) previous_major198 = major;
        // v12 pressure relief (8 GB profile runs at ~0.4-0.6 GiB available
        // with >15k major faults per 5 s): return idle host heap arenas to
        // the OS instead of holding them against the guest working set.
        // Bounded by the 5 s sampler cadence; guest memory is untouched.
        int trimmed = -1;
#if defined(__ANDROID__) && defined(M_PURGE) && __ANDROID_API__ >= 26
        // Bionic has no malloc_trim; mallopt(M_PURGE) is its heap-purge API.
        if (available >= 0 && available < 1024L * 1024) trimmed = mallopt(M_PURGE, 0);
#endif
        const auto now=std::chrono::steady_clock::now().time_since_epoch();
        std::fprintf(stderr,"GOW155 memory monoMs=%lld availableKiB=%ld swapFreeKiB=%ld "
            "rssKiB=%ld swapKiB=%ld minorTotal=%ld majorTotal=%ld majorDelta=%ld "
            "minimumKiB=%ld below1536=%u samples=%u cpuTempC=%.1f batteryTempC=%.1f trimmed=%d\n",
            (long long)std::chrono::duration_cast<std::chrono::milliseconds>(now).count(),
            available,swap_free,rss,swap,ok?long(usage.ru_minflt):-1L,major,major_delta,
            minimum198,below198,samples198,ThermalC(false),ThermalC(true),trimmed);
    }

    void SampleTasks() {
        DIR* directory = opendir("/proc/self/task");
        if (!directory) {
            return;
        }
        std::scoped_lock lock{mutex};
        while (const auto* item = readdir(directory)) {
            if (item->d_name[0] < '0' || item->d_name[0] > '9') {
                continue;
            }
            char* tail = nullptr;
            const long tid_value = std::strtol(item->d_name, &tail, 10);
            if (!tail || *tail || tid_value <= 0 || tid_value > std::numeric_limits<int>::max()) {
                continue;
            }
            const std::string path = std::string("/proc/self/task/") + item->d_name + "/stat";
            std::ifstream stream{path};
            std::string line;
            if (!std::getline(stream, line)) {
                continue;
            }
            ParsedTaskStat parsed;
            if (!ParseTaskStat(line, parsed)) {
                continue;
            }
            auto& task = tasks[static_cast<int>(tid_value)];
#ifdef __ANDROID__
            if (!task.primed || task.name!=parsed.name || parsed.cpu_ticks<task.previous_ticks)
                task.retry={};
            Gow3Affinity::Audit(static_cast<int>(tid_value), parsed.name.c_str(), parsed.processor,
                                task.primed && parsed.cpu_ticks > task.previous_ticks, task.retry);
#endif
            if (!task.primed || task.name != parsed.name) {
                task.first_seen = std::chrono::steady_clock::now();
                task.last_active = task.first_seen;
                task.total_ticks = 0;
            }
            task.name = std::move(parsed.name);
            task.state = parsed.state;
            task.processor = parsed.processor;
            task.major_faults = parsed.major_faults;
            if (task.primed && parsed.cpu_ticks >= task.previous_ticks) {
                const auto delta = parsed.cpu_ticks - task.previous_ticks;
                task.window_ticks += delta;
                task.total_ticks += delta;
                if (delta) {
                    task.last_active = std::chrono::steady_clock::now();
                    ++task.window_active_samples;
                    if (parsed.processor >= 0 &&
                        parsed.processor < static_cast<int>(task.window_core_hits.size())) {
                        ++task.window_core_hits[parsed.processor];
                    }
                }
            }
            task.previous_ticks = parsed.cpu_ticks;
            task.primed = true;
        }
        closedir(directory);
    }

    unsigned sample155{};
    bool enabled{};
    std::uint64_t ticks_per_second{100};
    std::mutex mutex;
    std::unordered_map<int, Task> tasks;
    std::atomic<std::uint64_t> sampler_cpu_ns{0};
    std::jthread worker;
};

} // namespace Libraries::VideoOut::Gow3ThreadTrace

#endif // __linux__
