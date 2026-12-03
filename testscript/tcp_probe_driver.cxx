#include "tcp_probe.h"
#include <atomic>
#include <chrono>
#include <iostream>
#include <thread>

int main(int argc, char **argv)
{
    try {
        const auto config = epoll_monitor::ReadTcpProbeConfig();
        nlohmann::json master;
        std::cin >> master;
        if (argc > 1) {
            const std::string mode = argv[1];
            const bool stale = mode == "stale";
            const bool inFlight = mode == "in-flight";
            std::atomic<int> calls{0};
            std::atomic<bool> release{false};
            epoll_monitor::TcpProbe probe(config, [&, master] {
                const int call = ++calls;
                if (inFlight && call == 1) {
                    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
                    while (!release && std::chrono::steady_clock::now() < deadline)
                        std::this_thread::sleep_for(std::chrono::milliseconds(1));
                }
                if (call > 1 && (stale || inFlight)) std::this_thread::sleep_for(std::chrono::milliseconds(1000));
                return nlohmann::json{{"master", master}};
            });
            if (inFlight) {
                while (!calls.load()) std::this_thread::sleep_for(std::chrono::milliseconds(1));
                probe.Read({{"master", master}, {"status", "instance_changed"}});
                release = true;
                const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
                while (calls.load() < 2) {
                    if (std::chrono::steady_clock::now() >= deadline) return 1;
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
                }
                std::cout << probe.Read({{"master", master}, {"status", "complete"}}) << '\n';
                return 0;
            }
            if (stale) {
                while (!calls.load()) std::this_thread::sleep_for(std::chrono::milliseconds(1));
                std::this_thread::sleep_for(std::chrono::milliseconds(500));
            } else {
                const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
                while (probe.Read({{"master", master}})["status"] != "reachable") {
                    if (std::chrono::steady_clock::now() >= deadline) return 1;
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
                }
            }
            if (mode == "changed") master["master_start_ticks"] = master["master_start_ticks"].get<uint64_t>() + 1;
            if (mode == "stopping") master["state"] = "stopping";
            const auto result = probe.Read({{"master", master},
                                           {"status", mode == "rejected" || mode == "recovering"
                                                          ? "instance_changed" : "complete"}});
            if (mode == "recovering") {
                if (result["status"] != "unknown") return 1;
                std::cout << probe.Read({{"master", master}, {"status", "complete"}}) << '\n';
            } else std::cout << result << '\n';
        } else std::cout << epoll_monitor::ProbeTcpOnce(config, master) << '\n';
    } catch (const std::exception &) { return 64; }
}
