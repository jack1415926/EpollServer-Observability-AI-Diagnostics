#include <cassert>
#include <chrono>
#include <condition_variable>
#include <iostream>
#include <mutex>
#include <numeric>
#include <thread>
#include <unistd.h>
#include "ngx_c_threadpool.h"
#include "ngx_c_memory.h"

#define __NGX_GBLDEF_H__
#define __NGX_FUNC_H__
void ngx_log_stderr(int, const char *, ...) {}
struct TestSocket {
    bool TryAsyncPing(char *) { return false; }
    bool slowProcessing = false, entered = false, release = false;
    std::mutex mutex;
    std::condition_variable ready;
    std::atomic<int> processed{0};
    void threadRecvProcFunc(char *) {
        if (slowProcessing) std::this_thread::sleep_for(std::chrono::milliseconds(2));
        else if (processed == 0) {
            std::unique_lock<std::mutex> lock(mutex);
            entered = true; ready.notify_all();
            ready.wait(lock, [this] { return release; });
        }
        ++processed;
    }
} g_socket;
#include "../server/misc/ngx_c_threadpool.cxx"

uint64_t count(const STimingHistogram &value) { return std::accumulate(value.buckets.begin(), value.buckets.end(), uint64_t(0)); }
int main(int argc, char **)
{
    alarm(15);
    CRequestTimings disabled;
    assert(disabled.Now() == 0);
    disabled.QueueWait(1, 2); disabled.Processing(0, 0);
    assert(count(disabled.Read().queueWait) == 0 && disabled.Read().processing.invalid == 0);
    CTimingHistogram bounds;
    bounds.Observe(1, 1001); bounds.Observe(1, 1002); bounds.Observe(1, 5001); bounds.Observe(1, 5002);
    bounds.Observe(1, 1000000002); bounds.Observe(0, 1); bounds.Observe(2, 1);
    const auto b = bounds.Read();
    assert(b.buckets[0] == 1 && b.buckets[1] == 2 && b.buckets[2] == 1 && b.buckets.back() == 1 && b.invalid == 2);
    CTimingHistogram calls;
    { CScopedTiming timing(calls, false); }
    assert(count(calls.Read()) == 0 && calls.Read().invalid == 0);
    { CScopedTiming timing(calls, true); }
    try {
        CScopedTiming timing(calls, true);
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
        throw 1;
    } catch (int) {}
    assert(count(calls.Read()) == 2 && calls.Read().invalid == 0);
    const auto callSamples = calls.Read();
    assert(std::accumulate(callSamples.buckets.begin() + 9, callSamples.buckets.end(), uint64_t(0)) > 0);
    CMemory::GetInstance();
    CThreadPool pool; pool.EnableTimings(true);
    assert(pool.Create(1));
    auto enqueue = [&] {
        auto buffer = static_cast<char *>(CMemory::GetInstance()->AllocMemory(1, false));
        assert(pool.inMsgRecvQueueAndSignal(buffer, 1));
    };
    g_socket.slowProcessing = argc > 1;
    if (g_socket.slowProcessing) {
        for (int i = 0; i < 50; ++i) {
            enqueue();
            while (g_socket.processed != i + 1) std::this_thread::yield();
        }
    } else {
        enqueue();
        {
            std::unique_lock<std::mutex> lock(g_socket.mutex);
            g_socket.ready.wait(lock, [] { return g_socket.entered; });
        }
        for (int i = 0; i < 100; ++i) enqueue();
        std::this_thread::sleep_for(std::chrono::milliseconds(120));
        { std::lock_guard<std::mutex> lock(g_socket.mutex); g_socket.release = true; }
        g_socket.ready.notify_all();
    }
    pool.StopAll();
    const auto value = pool.GetTimings();
    assert(count(value.queueWait) == (g_socket.slowProcessing ? 50 : 101));
    assert(count(value.queueWait) == count(value.processing));
    assert(value.queueWait.invalid == 0 && value.processing.invalid == 0);
    const auto slow = [](const STimingHistogram &h) { return h.buckets[13] + h.buckets[14] + h.buckets[15]; };
    if (!g_socket.slowProcessing) { assert(slow(value.queueWait) >= 100); assert(slow(value.processing) < 5); }
    else { assert(slow(value.queueWait) < 3); assert(value.processing.buckets[0] == 0); }
    const auto print = [](const char *name, const STimingHistogram &hist) {
        std::cout << '"' << name << "\":[";
        for (size_t i = 0; i < hist.buckets.size(); ++i) { if (i) std::cout << ','; std::cout << hist.buckets[i]; }
        std::cout << ']';
    };
    std::cout << '{'; print("queue_wait", value.queueWait); std::cout << ','; print("processing", value.processing); std::cout << "}\n";
}
