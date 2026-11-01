#ifndef NGX_REQUEST_COUNTERS_H
#define NGX_REQUEST_COUNTERS_H
#include <atomic>
#include <cstdint>

struct SRequestCounts {
    uint64_t received = 0, completed = 0, protocolErrors = 0;
};

class CRequestCounters {
    bool enabled_ = false;
    std::atomic<uint64_t> received_{0}, completed_{0}, errors_{0};
public:
    // Configure before fork/threads; each Worker inherits its own zeroed counters.
    void Enable(bool enabled) { enabled_ = enabled; }
    void Received() { if (enabled_) received_.fetch_add(1, std::memory_order_relaxed); }
    void Completed() { if (enabled_) completed_.fetch_add(1, std::memory_order_relaxed); }
    void ProtocolError() { if (enabled_) errors_.fetch_add(1, std::memory_order_relaxed); }
    SRequestCounts Read() const {
        return {received_.load(std::memory_order_relaxed), completed_.load(std::memory_order_relaxed),
                errors_.load(std::memory_order_relaxed)};
    }
};
#endif
