#ifndef NGX_REDIS_STREAM_H
#define NGX_REDIS_STREAM_H
#include <array>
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
    struct Stats {
        uint64_t commands=0, batches=0, max_in_flight=0, completions=0, notifications=0, wakeups=0;
        uint64_t callbacks=0, callback_errors=0;
        uint64_t owner_cpu_ns=0;
        std::array<uint64_t,32> batch_sizes{};
    };
    CRedisRateLimitStream(std::string script, std::string sha, std::string window,
        int port=6379, std::size_t capacity=128,
        std::chrono::milliseconds timeout=std::chrono::milliseconds(5000));
    ~CRedisRateLimitStream();
    long long Count(const std::string &key);
    // Owns key/captures on acceptance; throws Overloaded without a callback on rejection.
    // Completion may run before Submit returns, on the I/O owner outside m_mutex.
    // It must only enqueue/release work: no blocking business, Count, or Stop here.
    // Accepted requests complete exactly once, including errors and Stop cancellation.
    void Submit(std::string key, Completion completion);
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
    bool m_connecting=false,m_writing=false,m_loading=false,m_reload=false;
};
#endif
