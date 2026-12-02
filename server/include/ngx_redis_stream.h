#ifndef NGX_REDIS_STREAM_H
#define NGX_REDIS_STREAM_H
#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <exception>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <utility>

struct redisContext;

class CRedisRateLimitStream {
public:
    struct Overloaded {};
    using Completion=std::function<void(long long, std::exception_ptr)>;
    struct QueueTiming {
        uint64_t enqueued=0, taken=0, appended=0, fullWindowNs=0;
        uint64_t availableCpuNs=0, availablePollNs=0;
    };
    struct LoopProfile {
        uint64_t samples=0, ingress=0, parse=0, pump=0, pollDeadline=0, poll=0, socketRead=0;
        uint64_t parseDeadline=0, pumpDeadline=0, socketWrite=0, replyDelivery=0;
    };
    struct Stats {
        uint64_t commands=0, batches=0, max_in_flight=0, completions=0, notifications=0, wakeups=0;
        uint64_t callbacks=0, callback_errors=0;
        uint64_t owner_cpu_ns=0;
        uint64_t owner_voluntary_switches=0, owner_involuntary_switches=0;
        std::array<uint64_t,32> batch_sizes{};
        LoopProfile loop;
    };
    CRedisRateLimitStream(std::string script, std::string sha, std::string window,
        int port=6379, std::size_t capacity=192,
        std::chrono::milliseconds timeout=std::chrono::milliseconds(5000));
    ~CRedisRateLimitStream();
    long long Count(const std::string &key);
    // Owns key/captures on acceptance; throws Overloaded without a callback on rejection.
    // Completion may run before Submit returns, on the I/O owner outside m_mutex.
    // It must only enqueue/release work: no blocking business, Count, or Stop here.
    // Accepted requests complete exactly once, including errors and Stop cancellation.
    // Optional timing storage must live through completion (for example in its capture).
    void Submit(std::string key, Completion completion, QueueTiming *timing=nullptr);
    void EnableOwnerLoopProfile(unsigned every=128) { m_loopProfileEvery.store(every,std::memory_order_relaxed); }
    // Configure before any Count or Submit. Runs after each available reply drain on the owner.
    void SetReplyBatchEnd(std::function<void()> callback) { m_replyBatchEnd=std::move(callback); }
    Stats Stop(); // joins owner and completes accepted requests; safe to call repeatedly

private:
    using Clock=std::chrono::steady_clock;
    struct Request {
        const std::string key;
        Completion completion; // nonempty only for heap-owned asynchronous requests
        Clock::time_point deadline;
        std::condition_variable changed;
        bool done=false;
        unsigned retries=0;
        long long value=0;
        std::exception_ptr error;
        QueueTiming *timing=nullptr;
        uint64_t fullWindowAtTake=0;
        uint64_t availableCpuAtTake=0, availablePollAtTake=0;
        Request(std::string key, Clock::time_point deadline, Completion completion={})
            :key(std::move(key)),completion(std::move(completion)),deadline(deadline) {}
    };
    struct Wire { Request *request; Clock::time_point deadline; }; // nullptr denotes SCRIPT LOAD
    void Run() noexcept;
    void Signal(); // caller holds m_mutex
    void Finish(Request *request, long long value, std::exception_ptr error);
    void Fail(std::exception_ptr error);
    void Reset() noexcept;
    void Pump();
    void Parse();
    int PollTimeout() const;
    uint64_t FullWindowDuration(uint64_t now) const;
    uint64_t AvailableWindowCpu(uint64_t now) const;
    void LeaveFullWindow();

    const std::string m_script,m_window;
    std::string m_sha;
    const int m_port;
    const std::size_t m_capacity;
    const std::chrono::milliseconds m_timeout;
    const std::exception_ptr m_deadlineError,m_stoppedError;
    int m_wake=-1;
    std::thread m_owner;
    std::once_flag m_stopOnce;
    std::mutex m_mutex;
    std::deque<Request*> m_incoming;
    std::size_t m_pending=0;
    bool m_stopping=false;
    Stats m_stats; // read only after owner joined; producer-written fields are protected by m_mutex
    // The following state is accessed by the I/O owner alone.
    redisContext *m_context=nullptr;
    std::deque<Request*> m_waiting;
    std::deque<Wire> m_flight;
    std::size_t m_outstanding=0;
    static constexpr std::size_t WindowSize=32;
    bool m_trackFullWindow=false;
    uint64_t m_fullWindowStart=0, m_fullWindowTotal=0;
    uint64_t m_fullWindowCpuStart=0, m_fullWindowCpuTotal=0, m_availablePollNs=0;
    bool m_connecting=false,m_writing=false,m_loading=false,m_reload=false;
    std::atomic<unsigned> m_loopProfileEvery{0};
    unsigned m_loopSequence=0;
    bool m_sampleOwnerLoop=false;
    std::function<void()> m_replyBatchEnd;
};
#endif
