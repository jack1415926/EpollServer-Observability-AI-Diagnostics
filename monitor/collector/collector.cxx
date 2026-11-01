#include "collector.h"
#include "../../server/include/ngx_snapshot_directory.h"
#include "../../server/include/ngx_request_timings.h"

#include <cerrno>
#include <chrono>
#include <climits>
#include <fcntl.h>
#include <fstream>
#include <set>
#include <sstream>
#include <stdexcept>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

namespace epoll_monitor {
namespace {
using Json = nlohmann::json;
struct Error : std::runtime_error { using std::runtime_error::runtime_error; };
struct Fd {
    int value;
    explicit Fd(int descriptor) : value(descriptor) {}
    ~Fd() { if (value != -1) close(value); }
    Fd(const Fd &) = delete;
    Fd &operator=(const Fd &) = delete;
};

uint64_t Number(const Json &object, const char *key, uint64_t minimum = 0,
                uint64_t maximum = UINT64_MAX)
{
    if (!object.contains(key) || !object[key].is_number_integer() ||
        (!object[key].is_number_unsigned() && object[key].get<int64_t>() < 0))
        throw Error("invalid_fields");
    const uint64_t value = object[key].get<uint64_t>();
    if (value < minimum || value > maximum)
        throw Error("invalid_fields");
    return value;
}

std::string String(const Json &object, const char *key)
{
    if (!object.contains(key) || !object[key].is_string())
        throw Error("invalid_fields");
    return object[key].get<std::string>();
}

std::string ReadFile(int directory, const std::string &name, size_t maximum)
{
    Fd fd(openat(directory, name.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK));
    if (fd.value == -1)
        throw Error(errno == ENOENT ? "missing" : "unreadable");
    struct stat info;
    if (fstat(fd.value, &info) == -1 || !S_ISREG(info.st_mode) || info.st_uid != geteuid() ||
        (info.st_mode & (S_IWGRP | S_IWOTH)) || info.st_size < 0 ||
        static_cast<uint64_t>(info.st_size) > maximum)
        throw Error("invalid_file");
    std::string data;
    char buffer[4096];
    for (;;) {
        const ssize_t count = read(fd.value, buffer, sizeof(buffer));
        if (count == -1 && errno == EINTR)
            continue;
        if (count < 0)
            throw Error("unreadable");
        if (count == 0)
            return data;
        data.append(buffer, static_cast<size_t>(count));
        if (data.size() > maximum)
            throw Error("invalid_file");
    }
}

Json Parse(const std::string &data)
{
    // Reject ambiguous duplicate keys and bound nesting in addition to file size.
    std::vector<std::set<std::string>> keys;
    auto callback = [&keys](int depth, Json::parse_event_t event, Json &value) {
        if (depth > 32)
            throw Error("invalid_json");
        if (event == Json::parse_event_t::object_start)
            keys.emplace_back();
        else if (event == Json::parse_event_t::key && !keys.back().insert(value.get<std::string>()).second)
            throw Error("invalid_json");
        else if (event == Json::parse_event_t::object_end)
            keys.pop_back();
        return true;
    };
    try {
        auto result = Json::parse(data, callback);
        if (!result.is_object())
            throw Error("invalid_fields");
        if (Number(result, "schema_version") != 1)
            throw Error("unsupported_schema");
        return result;
    } catch (const Json::exception &) {
        throw Error("invalid_json");
    }
}

std::string BootId(const std::filesystem::path &procRoot)
{
    std::ifstream input(procRoot / "sys/kernel/random/boot_id");
    std::string value;
    std::getline(input, value);
    if (value.size() != 36 || value.find_first_not_of("0123456789abcdef-") != std::string::npos)
        throw Error("boot_identity_unavailable");
    return value;
}

struct Process {
    uint64_t ticks, cpu = 0, rss = 0, user = 0, system = 0, threads = 0;
    int parent;
    char state;
    bool cpuValid = false, rssValid = false, userValid = false, systemValid = false, threadsValid = false;
};
bool Counter(const std::string &token, uint64_t &value)
{
    if (token.empty() || token.find_first_not_of("0123456789") != std::string::npos) return false;
    try { value = std::stoull(token); return true; }
    catch (const std::exception &) { return false; }
}
Process ReadProcess(const std::filesystem::path &procRoot, int pid)
{
    const auto file = procRoot / std::to_string(pid) / "stat";
    std::ifstream input(file);
    if (!input) {
        std::error_code error;
        const bool exists = std::filesystem::exists(file, error);
        throw Error(!error && !exists ? "dead" : "process_unavailable");
    }
    std::string line;
    std::getline(input, line);
    const auto end = line.rfind(')');
    if (end == std::string::npos)
        throw Error("process_unavailable");
    std::istringstream fields(line.substr(end + 1));
    Process result{};
    std::string token;
    for (int field = 3; field <= 24; ++field) {
        if (!(fields >> token)) {
            if (field > 22) break; // Optional resources must not invalidate the existing identity contract.
            throw Error("process_unavailable");
        }
        try {
            if (field == 3) {
                if (token.size() != 1)
                    throw Error("process_unavailable");
                result.state = token[0];
            } else if (field == 14) {
                result.userValid = Counter(token, result.user);
            } else if (field == 15) {
                result.systemValid = Counter(token, result.system);
            } else if (field == 20) {
                result.threadsValid = Counter(token, result.threads) && result.threads > 0;
            } else if (field == 24) {
                result.rssValid = Counter(token, result.rss);
            } else if (field == 4 || field == 22) {
                size_t used = 0;
                if (token.empty() || token[0] == '-')
                    throw Error("process_unavailable");
                const uint64_t value = std::stoull(token, &used);
                if (used != token.size() || (field == 4 && value > INT_MAX))
                    throw Error("process_unavailable");
                if (field == 4) result.parent = static_cast<int>(value);
                else result.ticks = value;
            }
        } catch (const std::invalid_argument &) { throw Error("process_unavailable"); }
        catch (const std::out_of_range &) { throw Error("process_unavailable"); }
    }
    result.cpuValid = result.userValid && result.systemValid && result.user <= UINT64_MAX - result.system;
    if (result.cpuValid) result.cpu = result.user + result.system;
    return result;
}

void CheckProcess(const std::filesystem::path &procRoot, int pid, uint64_t ticks, int parent = -1)
{
    const auto process = ReadProcess(procRoot, pid);
    if (process.state == 'Z' || process.state == 'X' || process.state == 'x')
        throw Error("dead");
    if (process.ticks != ticks || (parent != -1 && process.parent != parent))
        throw Error("identity_mismatch");
}

void ValidateMaster(const Json &master)
{
    Number(master, "master_pid", 1, INT_MAX);
    Number(master, "master_start_ticks", 1);
    Number(master, "sequence", 1);
    Number(master, "write_failures_total");
    const auto expected = Number(master, "expected_workers", 0, 4096);
    const auto state = String(master, "state");
    String(master, "boot_id");
    if ((state != "running" && state != "stopping") || !master.contains("workers") ||
        !master["workers"].is_array() || master["workers"].size() > expected)
        throw Error("invalid_fields");
    std::set<uint64_t> indices, pids;
    for (const auto &worker : master["workers"]) {
        if (!worker.is_object() || expected == 0)
            throw Error("invalid_fields");
        const auto index = Number(worker, "worker_index", 0, expected - 1);
        const auto pid = Number(worker, "pid", 1, INT_MAX);
        Number(worker, "process_start_ticks", 1);
        if (!indices.insert(index).second || !pids.insert(pid).second)
            throw Error("duplicate_worker_identity");
    }
}

const char *metrics[] = {"connections_current", "receive_queue_messages", "send_queue_messages"};
uint64_t BootTimeMs()
{
    struct timespec now;
    if (clock_gettime(CLOCK_BOOTTIME, &now) != 0)
        throw Error("clock_unavailable");
    return static_cast<uint64_t>(now.tv_sec) * 1000 + now.tv_nsec / 1000000;
}
Json EmptyMetrics()
{
    Json result = Json::object();
    for (const auto *key : metrics)
        result[key] = nullptr;
    return result;
}
}

void ResourceSampler::Enrich(Json &sample, const std::filesystem::path &procRoot)
{
    if (!sample["master"].is_object()) { Reset(); return; }
    const auto &master = sample["master"];
    const std::string instance = procRoot.string() + ":" + master["boot_id"].get<std::string>() + ":" +
        master["master_pid"].dump() + ":" + master["master_start_ticks"].dump();
    if (instance != instance_) { previous_.clear(); instance_ = instance; }
    std::map<int, Previous> next;
    const long hz = sysconf(_SC_CLK_TCK), page = sysconf(_SC_PAGESIZE);
    for (auto &worker : sample["workers"]) {
        Json value = {{"source", "linux_proc_stat"}, {"status", "unavailable"}, {"reason", "process_unavailable"},
                      {"cpu_percent", nullptr}, {"rss_bytes", nullptr}, {"interval_ms", nullptr},
                      {"sampled_at_unix_ms", nullptr}, {"sampled_at_boottime_ms", nullptr},
                      {"cpu_percent_basis", "one_logical_cpu_100_percent"}};
        Json raw = {{"status", "unavailable"}, {"reason", "process_unavailable"}, {"identity_verified", false},
                    {"leader_state", nullptr}, {"cpu_user_ticks", nullptr}, {"cpu_system_ticks", nullptr},
                    {"clock_ticks_per_second", nullptr}, {"rss_bytes", nullptr}, {"threads", nullptr},
                    {"observed_at_boottime_ms", nullptr}, {"rss_is_approximate", true}};
        try {
            const int pid = worker["pid"].get<int>(), parent = master["master_pid"].get<int>();
            const uint64_t start = worker["process_start_ticks"].get<uint64_t>();
            const Process process = ReadProcess(procRoot, pid);
            if (process.state == 'Z' || process.state == 'X' || process.state == 'x') throw Error("dead");
            if (process.ticks != start || process.parent != parent) throw Error("identity_mismatch");
            const uint64_t now = BootTimeMs();
            std::string reason = "cpu_warming_up";
            if (process.cpuValid && hz > 0) {
                const auto old = previous_.find(pid);
                if (old != previous_.end() && old->second.start == start) {
                    if (process.cpu < old->second.cpu) reason = "cpu_counter_reset";
                    else if (now <= old->second.time) reason = "cpu_interval_unavailable";
                    else {
                        const uint64_t interval = now - old->second.time;
                        value["interval_ms"] = interval;
                        value["cpu_percent"] = static_cast<double>(process.cpu - old->second.cpu) * 100000.0 / hz / interval;
                        reason = "ok";
                    }
                }
                next[pid] = {start, process.cpu, now};
            } else reason = "cpu_unavailable";
            if (process.rssValid && page > 0 && process.rss <= UINT64_MAX / static_cast<uint64_t>(page))
                value["rss_bytes"] = process.rss * static_cast<uint64_t>(page);
            CheckProcess(procRoot, pid, start, parent);
            value["sampled_at_boottime_ms"] = now;
            value["sampled_at_unix_ms"] = std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::system_clock::now().time_since_epoch()).count();
            const bool cpu = !value["cpu_percent"].is_null(), rss = !value["rss_bytes"].is_null();
            value["status"] = cpu && rss ? "available" : cpu || rss ? "partial" : "unavailable";
            value["reason"] = rss ? reason : cpu ? "rss_unavailable" : "resource_fields_unavailable";
            raw["identity_verified"] = true;
            raw["leader_state"] = std::string(1, process.state);
            raw["observed_at_boottime_ms"] = now;
            raw["rss_bytes"] = value["rss_bytes"];
            if (hz > 0) raw["clock_ticks_per_second"] = hz;
            if (process.userValid) raw["cpu_user_ticks"] = process.user;
            if (process.systemValid) raw["cpu_system_ticks"] = process.system;
            if (process.threadsValid) raw["threads"] = process.threads;
            const bool complete = process.userValid && process.systemValid && process.threadsValid && rss && hz > 0;
            raw["status"] = complete ? "complete" : "partial";
            raw["reason"] = complete ? "ok" : "process_fields_unavailable";
        } catch (const Error &error) {
            next.erase(worker["pid"].get<int>());
            value["cpu_percent"] = nullptr;
            value["rss_bytes"] = nullptr;
            value["interval_ms"] = nullptr;
            value["reason"] = error.what();
            raw["reason"] = error.what();
        }
        worker["resources"] = std::move(value);
        worker["process_resources"] = std::move(raw);
    }
    previous_ = std::move(next); // Removed/unreadable Workers cannot retain a CPU baseline.
}

void RequestSampler::Enrich(Json &sample)
{
    if (!sample["master"].is_object()) { Reset(); return; }
    const auto &master = sample["master"];
    const std::string instance = master["boot_id"].get<std::string>() + ":" +
        master["master_pid"].dump() + ":" + master["master_start_ticks"].dump();
    if (instance != instance_) { previous_.clear(); instance_ = instance; }
    std::map<int, Previous> next;
    for (auto &worker : sample["workers"]) {
        auto &value = worker["requests"];
        if (worker["status"] != "fresh" || value["status"] != "available") continue;
        const int pid = worker["pid"].get<int>();
        const uint64_t start = worker["process_start_ticks"].get<uint64_t>();
        const uint64_t sampled = worker["sampled_at_boottime_ms"].get<uint64_t>();
        const uint64_t sequence = worker["sequence"].get<uint64_t>();
        const auto received = value["received_total"].get<uint64_t>();
        const auto completed = value["completed_total"].get<uint64_t>();
        const auto errors = value["protocol_errors_total"].get<uint64_t>();
        value["reason"] = "warming_up";
        const auto old = previous_.find(pid);
        if (old != previous_.end() && old->second.start == start) {
            const auto &before = old->second;
            if (sampled > before.sampled && sequence > before.sequence && received >= before.received &&
                completed >= before.completed && errors >= before.errors) {
                value["interval_ms"] = sampled - before.sampled;
                value["completed_delta"] = completed - before.completed;
                value["completed_per_second"] = double(completed - before.completed) * 1000.0 / (sampled - before.sampled);
                value["reason"] = "ok";
            } else if (sampled == before.sampled && sequence == before.sequence && received == before.received &&
                       completed == before.completed && errors == before.errors) {
                value["completed_per_second"] = before.rate;
                value["interval_ms"] = before.interval;
                value["completed_delta"] = before.delta;
                value["reason"] = before.reason;
            } else value["reason"] = "baseline_reset";
        }
        next[pid] = {start, sampled, sequence, received, completed, errors,
                    value["completed_per_second"], value["interval_ms"], value["completed_delta"], value["reason"].get<std::string>()};
    }
    previous_ = std::move(next);
}

namespace {
const char *timingStages[] = {"queue_wait", "processing", "redis_rate_limit"};
Json EmptyTimings(const std::string &reason)
{
    Json bounds = RequestTimingUpperUs;
    bounds.push_back(nullptr);
    Json value = {{"status", "unavailable"}, {"reason", reason}, {"bucket_upper_bounds_us", bounds}};
    for (const auto stage : timingStages)
        value[stage] = {{"buckets", nullptr}, {"sample_count_total", nullptr}, {"invalid_total", nullptr},
            {"window_buckets", nullptr}, {"window_samples", nullptr}, {"window_invalid", nullptr}, {"interval_ms", nullptr},
            {"p50_upper_bound_us", nullptr}, {"p95_upper_bound_us", nullptr}, {"p95_overflow", nullptr},
            {"overflow_samples", nullptr}, {"reason", reason}};
    return value;
}
Json ReadTimings(const Json &snapshot)
{
    Json value = EmptyTimings("unsupported");
    if (!snapshot.contains("request_timings")) return value;
    try {
        const auto &raw = snapshot["request_timings"];
        const auto &bounds = raw.at("bucket_upper_bounds_us");
        if (!bounds.is_array() || bounds.size() != RequestTimingBuckets || !bounds.back().is_null()) throw Error("invalid_timings");
        for (size_t i = 0; i < RequestTimingUpperUs.size(); ++i)
            if (!bounds[i].is_number_unsigned() || bounds[i].get<uint64_t>() != RequestTimingUpperUs[i]) throw Error("invalid_timings");
        const auto readHistogram = [&](const char *stage) {
            const auto &hist = raw.at(stage), &buckets = hist.at("buckets");
            if (!buckets.is_array() || buckets.size() != RequestTimingBuckets) throw Error("invalid_timings");
            uint64_t count = 0;
            for (const auto &bucket : buckets) {
                if (!bucket.is_number_unsigned() || bucket.get<uint64_t>() > UINT64_MAX - count) throw Error("invalid_timings");
                count += bucket.get<uint64_t>();
            }
            value[stage]["buckets"] = buckets;
            value[stage]["sample_count_total"] = count;
            value[stage]["invalid_total"] = Number(hist, "invalid_total");
            value[stage]["reason"] = "warming_up";
        };
        readHistogram("queue_wait"); readHistogram("processing");
        if (raw.contains("redis_rate_limit")) {
            try {
                const auto &enabled = raw.at("redis_rate_limit").at("enabled");
                if (!enabled.is_boolean()) throw Error("invalid_timings");
                if (enabled.get<bool>()) readHistogram("redis_rate_limit");
                else value["redis_rate_limit"]["reason"] = "disabled";
            } catch (const std::exception &) {
                value["redis_rate_limit"] = EmptyTimings("invalid_timings")["redis_rate_limit"];
            }
        }
        value["status"] = "available"; value["reason"] = "warming_up";
    } catch (const std::exception &) { return EmptyTimings("invalid_timings"); }
    return value;
}
Json Quantile(const Json &buckets, uint64_t count, unsigned percentile)
{
    const uint64_t rank = (count / 100) * percentile + ((count % 100) * percentile + 99) / 100;
    uint64_t cumulative = 0;
    for (size_t i = 0; i < buckets.size(); ++i) {
        cumulative += buckets[i].get<uint64_t>();
        if (cumulative >= rank) return i < RequestTimingUpperUs.size() ? Json(RequestTimingUpperUs[i]) : Json(nullptr);
    }
    return nullptr;
}
}

void TimingSampler::Enrich(Json &sample)
{
    if (!sample["master"].is_object()) { Reset(); return; }
    const auto &master = sample["master"];
    const std::string instance = master["boot_id"].get<std::string>() + ":" + master["master_pid"].dump() + ":" + master["master_start_ticks"].dump();
    if (instance != instance_) { previous_.clear(); instance_ = instance; }
    std::map<int, Previous> next;
    for (auto &worker : sample["workers"]) {
        auto &value = worker["timings"];
        if (worker["status"] != "fresh" || value["status"] != "available") continue;
        const int pid = worker["pid"].get<int>();
        const uint64_t start = worker["process_start_ticks"].get<uint64_t>();
        const uint64_t sampled = worker["sampled_at_boottime_ms"].get<uint64_t>(), sequence = worker["sequence"].get<uint64_t>();
        Json raw;
        for (const auto stage : timingStages) {
            raw[stage] = {{"buckets", value[stage]["buckets"]}, {"invalid_total", value[stage]["invalid_total"]}};
            if (value[stage]["buckets"].is_null()) raw[stage]["reason"] = value[stage]["reason"];
        }
        const auto found = previous_.find(pid);
        if (found != previous_.end() && found->second.start == start) {
            const auto &old = found->second;
            if (sampled == old.sampled && sequence == old.sequence && raw == old.raw) value = old.value;
            else {
                const bool advanced = sampled > old.sampled && sequence > old.sequence;
                value["reason"] = advanced ? "ok" : "baseline_reset";
                for (const auto stage : timingStages) {
                    auto &hist = value[stage];
                    if (!raw[stage]["buckets"].is_array()) continue;
                    // An optional stage has its own baseline; absence cannot reset the existing stages.
                    if (!old.raw[stage]["buckets"].is_array()) continue;
                    bool monotonic = advanced && raw[stage]["invalid_total"].get<uint64_t>() >= old.raw[stage]["invalid_total"].get<uint64_t>();
                    for (size_t i = 0; i < RequestTimingBuckets; ++i)
                        if (raw[stage]["buckets"][i].get<uint64_t>() < old.raw[stage]["buckets"][i].get<uint64_t>()) monotonic = false;
                    hist["reason"] = monotonic ? "ok" : "baseline_reset";
                    if (!monotonic) {
                        if (std::string(stage) != "redis_rate_limit") value["reason"] = "baseline_reset";
                        continue;
                    }
                    Json delta = Json::array(); uint64_t count = 0;
                    for (size_t i = 0; i < RequestTimingBuckets; ++i) {
                        const auto n = raw[stage]["buckets"][i].get<uint64_t>() - old.raw[stage]["buckets"][i].get<uint64_t>();
                        delta.push_back(n); count += n;
                    }
                    hist["window_buckets"] = delta; hist["window_samples"] = count; hist["interval_ms"] = sampled - old.sampled;
                    hist["window_invalid"] = raw[stage]["invalid_total"].get<uint64_t>() - old.raw[stage]["invalid_total"].get<uint64_t>();
                    hist["overflow_samples"] = delta.back();
                    const bool invalid = hist["window_invalid"].get<uint64_t>() != 0;
                    hist["reason"] = count ? (invalid ? "partial_samples" : "ok") : (invalid ? "clock_unavailable" : "no_samples");
                    if (count) {
                        hist["p50_upper_bound_us"] = Quantile(delta, count, 50);
                        hist["p95_upper_bound_us"] = Quantile(delta, count, 95);
                        hist["p95_overflow"] = hist["p95_upper_bound_us"].is_null();
                        if (hist["p95_overflow"].get<bool>()) hist["reason"] = "above_range";
                    }
                }
            }
        }
        next[pid] = {start, sampled, sequence, raw, value};
    }
    previous_ = std::move(next);
}

Json Collect(const std::filesystem::path &manifest, uint64_t maxAgeMs,
             const std::filesystem::path &procRoot, ResourceSampler *resources, RequestSampler *requests, TimingSampler *timings)
{
    ResourceSampler single;
    auto &sampler = resources ? *resources : single;
    Json result = {{"schema_version", 1}, {"status", "unavailable"}, {"reason", "initializing"},
                   {"master", nullptr}, {"workers", Json::array()}, {"expected_workers", nullptr},
                   {"valid_workers", 0}, {"totals", EmptyMetrics()}, {"partial_sums", EmptyMetrics()},
                   {"max_age_ms", maxAgeMs}, {"tcp_health", "not_probed"},
                   {"collected_at_unix_ms", std::chrono::duration_cast<std::chrono::milliseconds>(
                       std::chrono::system_clock::now().time_since_epoch()).count()},
                   {"unsupported_metrics", {"cumulative_network", "business_outcomes", "mysql", "redis"}}};
    try {
        if (maxAgeMs == 0 || maxAgeMs > 60000)
            throw Error("invalid_max_age");
        const auto directory = SnapshotDirectoryPath(manifest.has_parent_path() ? manifest.parent_path() : std::filesystem::path("."));
        Fd fd(open(directory.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC));
        struct stat info;
        if (fd.value == -1 || fstat(fd.value, &info) == -1 || info.st_uid != geteuid() ||
            (info.st_mode & (S_IWGRP | S_IWOTH)))
            throw Error("directory_unavailable");
        const std::string original = ReadFile(fd.value, manifest.filename().string(), 1024 * 1024);
        const Json master = Parse(original);
        ValidateMaster(master);
        const std::string boot = BootId(procRoot);
        const int masterPid = master["master_pid"].get<int>();
        const uint64_t masterTicks = master["master_start_ticks"].get<uint64_t>();
        const std::string name = "master-" + boot + "-" + std::to_string(masterPid) +
                                 "-" + std::to_string(masterTicks) + ".json";
        if (String(master, "boot_id") != boot || manifest.filename() != name)
            throw Error("master_identity_mismatch");
        CheckProcess(procRoot, masterPid, masterTicks);
        result["master"] = master;
        result["expected_workers"] = master["expected_workers"];
        uint64_t valid = 0;
        Json sums = {{metrics[0], 0}, {metrics[1], 0}, {metrics[2], 0}};
        for (const auto &worker : master["workers"]) {
            Json row = worker;
            row["status"] = "unavailable";
            row["metrics"] = EmptyMetrics();
            row["age_ms"] = nullptr;
            row["timings"] = EmptyTimings("snapshot_unavailable");
            row["requests"] = {{"status", "unavailable"}, {"reason", "snapshot_unavailable"},
                {"received_total", nullptr}, {"completed_total", nullptr}, {"protocol_errors_total", nullptr},
                {"completed_per_second", nullptr}, {"interval_ms", nullptr}, {"completed_delta", nullptr}};
            try {
                const int pid = worker["pid"].get<int>();
                const auto ticks = worker["process_start_ticks"].get<uint64_t>();
                CheckProcess(procRoot, pid, ticks, masterPid);
                const std::string workerName = "worker-" + boot + "-" + std::to_string(pid) +
                                               "-" + std::to_string(ticks) + ".json";
                const Json snapshot = Parse(ReadFile(fd.value, workerName, 16384));
                if (String(snapshot, "boot_id") != boot || Number(snapshot, "master_pid", 1, INT_MAX) != static_cast<uint64_t>(masterPid) ||
                    Number(snapshot, "master_start_ticks", 1) != masterTicks ||
                    Number(snapshot, "pid", 1, INT_MAX) != static_cast<uint64_t>(pid) ||
                    Number(snapshot, "process_start_ticks", 1) != ticks ||
                    Number(snapshot, "worker_index", 0, 4095) != worker["worker_index"].get<uint64_t>())
                    throw Error("snapshot_identity_mismatch");
                Number(snapshot, "sequence", 1);
                Number(snapshot, "write_failures_total");
                Number(snapshot, "sampled_at_unix_ms");
                const auto sampled = Number(snapshot, "sampled_at_boottime_ms");
                Json values = Json::object();
                for (const auto *key : metrics)
                    values[key] = Number(snapshot, key, 0, INT_MAX);
                if (!snapshot.contains("collection_ok") || !snapshot["collection_ok"].is_boolean())
                    throw Error("invalid_fields");
                const uint64_t nowMs = BootTimeMs();
                if (sampled > nowMs)
                    throw Error("future_sample");
                row["age_ms"] = nowMs - sampled;
                if (nowMs - sampled > maxAgeMs)
                    throw Error("stale");
                if (!snapshot["collection_ok"].get<bool>())
                    throw Error("collection_failed");
                CheckProcess(procRoot, pid, ticks, masterPid);
                row["status"] = "fresh";
                row["metrics"] = values;
                row["sampled_at_boottime_ms"] = sampled;
                row["sequence"] = snapshot["sequence"];
                row["write_failures_total"] = snapshot["write_failures_total"];
                row["timings"] = ReadTimings(snapshot);
                auto &request = row["requests"];
                request["reason"] = "unsupported";
                if (snapshot.contains("request_counters")) {
                    try {
                        const auto &counters = snapshot["request_counters"];
                        const auto received = Number(counters, "received_total");
                        const auto completed = Number(counters, "completed_total");
                        const auto errors = Number(counters, "protocol_errors_total");
                        request["received_total"] = received;
                        request["completed_total"] = completed;
                        request["protocol_errors_total"] = errors;
                        request["status"] = "available";
                        request["reason"] = "warming_up";
                    } catch (const Error &) { request["reason"] = "invalid_counters"; }
                }
                for (const auto *key : metrics)
                    sums[key] = sums[key].get<uint64_t>() + values[key].get<uint64_t>();
                ++valid;
            } catch (const Error &error) {
                row["status"] = error.what();
                row["requests"]["reason"] = error.what();
                row["timings"] = EmptyTimings(error.what());
            }
            result["workers"].push_back(row);
        }
        sampler.Enrich(result, procRoot);
        // Never report a mixture of memberships across a lifecycle transition.
        try {
            CheckProcess(procRoot, masterPid, masterTicks);
            if (ReadFile(fd.value, manifest.filename().string(), 1024 * 1024) != original)
                throw Error("changed");
            for (const auto &row : result["workers"])
                if (row["status"] == "fresh" || row["resources"]["status"] != "unavailable")
                    CheckProcess(procRoot, row["pid"].get<int>(), row["process_start_ticks"].get<uint64_t>(), masterPid);
            const uint64_t finished = BootTimeMs();
            result["collected_at_boottime_ms"] = finished;
            for (auto &row : result["workers"])
                if (row["status"] == "fresh") {
                    const auto sampled = row["sampled_at_boottime_ms"].get<uint64_t>();
                    if (sampled > finished || finished - sampled > maxAgeMs)
                        throw Error("changed");
                    row["age_ms"] = finished - sampled;
                }
        } catch (const Error &) {
            sampler.Reset();
            if (requests) requests->Reset();
            if (timings) timings->Reset();
            result["workers"] = Json::array();
            result["status"] = "instance_changed";
            result["reason"] = "identity_membership_or_freshness_changed_during_read";
            return result;
        }
        RequestSampler singleRequests;
        (requests ? *requests : singleRequests).Enrich(result);
        TimingSampler singleTimings;
        (timings ? *timings : singleTimings).Enrich(result);
        result["valid_workers"] = valid;
        if (valid > 0)
            result["partial_sums"] = sums;
        if (master["state"] == "stopping") {
            result["status"] = "stopping";
            result["reason"] = "master_stopping";
        } else if (valid == 0) {
            result["reason"] = "no_fresh_workers";
        } else if (valid != master["expected_workers"].get<uint64_t>()) {
            result["status"] = "partial";
            result["reason"] = "incomplete_worker_data";
        } else {
            result["status"] = "complete";
            result["reason"] = "all_expected_workers_fresh";
            result["totals"] = sums;
        }
    } catch (const Error &error) {
        sampler.Reset();
        if (requests) requests->Reset();
        if (timings) timings->Reset();
        result["reason"] = error.what();
    } catch (const Json::exception &) {
        sampler.Reset();
        if (requests) requests->Reset();
        if (timings) timings->Reset();
        result["reason"] = "invalid_fields";
    } catch (const std::exception &) {
        sampler.Reset();
        if (requests) requests->Reset();
        if (timings) timings->Reset();
        result["reason"] = "collection_error";
    }
    return result;
}
}
