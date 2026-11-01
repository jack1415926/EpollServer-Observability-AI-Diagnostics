#ifndef NGX_REQUEST_TIMINGS_H
#define NGX_REQUEST_TIMINGS_H
#include <array>
#include <atomic>
#include <cstdint>
#include <time.h>

inline constexpr std::array<uint64_t, 15> RequestTimingUpperUs{
    1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 50000, 100000, 1000000};
inline constexpr size_t RequestTimingBuckets = RequestTimingUpperUs.size() + 1;

struct STimingHistogram {
    std::array<uint64_t, RequestTimingBuckets> buckets{};
    uint64_t invalid = 0;
};
struct SRequestTimings { STimingHistogram queueWait, processing; };
struct SRedisRateLimitTiming { bool enabled = false; STimingHistogram histogram; };

inline uint64_t RequestTimingNow()
{
    timespec now{};
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return 0;
    return uint64_t(now.tv_sec) * 1000000000 + now.tv_nsec;
}

class CTimingHistogram {
    std::array<std::atomic<uint64_t>, RequestTimingBuckets> buckets_;
    std::atomic<uint64_t> invalid_{0};
public:
    CTimingHistogram() { for (auto &bucket : buckets_) bucket.store(0, std::memory_order_relaxed); }
    void Observe(uint64_t begin, uint64_t end) {
        if (!begin || !end || end < begin) { invalid_.fetch_add(1, std::memory_order_relaxed); return; }
        size_t bucket = 0;
        while (bucket < RequestTimingUpperUs.size() && end - begin > RequestTimingUpperUs[bucket] * 1000) ++bucket;
        buckets_[bucket].fetch_add(1, std::memory_order_relaxed);
    }
    STimingHistogram Read() const {
        STimingHistogram value;
        for (size_t i = 0; i < buckets_.size(); ++i) value.buckets[i] = buckets_[i].load(std::memory_order_relaxed);
        value.invalid = invalid_.load(std::memory_order_relaxed);
        return value;
    }
};

// Observe on normal return and exception unwinding; disabled scopes do not read the clock.
class CScopedTiming {
    CTimingHistogram *histogram_;
    uint64_t started_;
public:
    CScopedTiming(CTimingHistogram &histogram, bool enabled)
        : histogram_(enabled ? &histogram : nullptr), started_(enabled ? RequestTimingNow() : 0) {}
    ~CScopedTiming() { if (histogram_) histogram_->Observe(started_, RequestTimingNow()); }
    CScopedTiming(const CScopedTiming &) = delete;
    CScopedTiming &operator=(const CScopedTiming &) = delete;
};

class CRequestTimings {
    bool enabled_ = false;
    CTimingHistogram queue_, processing_;
public:
    void Enable(bool enabled) { enabled_ = enabled; } // before starting pool threads
    uint64_t Now() const {
        if (!enabled_) return 0;
        return RequestTimingNow();
    }
    void QueueWait(uint64_t begin, uint64_t end) { if (enabled_) queue_.Observe(begin, end); }
    void Processing(uint64_t begin, uint64_t end) { if (enabled_) processing_.Observe(begin, end); }
    SRequestTimings Read() const { return {queue_.Read(), processing_.Read()}; }
};
#endif
