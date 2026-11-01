#include "ngx_request_counters.h"
#include <cassert>
#include <thread>
#include <vector>

int main()
{
    CRequestCounters counters;
    counters.Received(); counters.Completed(); counters.ProtocolError();
    assert(counters.Read().received == 0 && counters.Read().completed == 0 && counters.Read().protocolErrors == 0);
    counters.Enable(true);
    std::vector<std::thread> writers;
    for (int i = 0; i < 8; ++i) writers.emplace_back([&] {
        for (int j = 0; j < 10000; ++j) {
            counters.Received(); counters.Completed(); counters.ProtocolError();
        }
    });
    for (auto &writer : writers) writer.join();
    const auto counts = counters.Read();
    assert(counts.received == 80000 && counts.completed == 80000 && counts.protocolErrors == 80000);
}
