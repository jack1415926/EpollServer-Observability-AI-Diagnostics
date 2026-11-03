#include "ngx_redis_stream.h"
#include <sw/redis++/errors.h>
#include <atomic>
#include <cassert>
#include <chrono>
#include <iostream>
#include <memory>
#include <thread>
#include <vector>

static void asynchronous(int port,const std::string &mode) {
    const bool overload=mode=="async_overload", deadline=mode=="async_deadline";
    CRedisRateLimitStream stream("return 1",std::string(40,'a'),"60",port,
        overload ? 2 : 128,std::chrono::milliseconds(deadline ? 80 : 2000));
    const auto submitter=std::this_thread::get_id();
    std::atomic<int> released{0};
    struct Lease {
        std::atomic<int> &released;
        ~Lease() {++released;}
    };
    std::mutex mutex;std::condition_variable changed;
    int done=0,ok=0,errors=0,full=0;
    std::vector<int> seen(48,0);
    std::vector<std::weak_ptr<Lease>> leases;
    auto completion=[&](int i) {
        auto lease=std::shared_ptr<Lease>(new Lease{released});leases.push_back(lease);
        return [&,i,lease](long long value,std::exception_ptr error) {
            assert(std::this_thread::get_id()!=submitter);
            assert(lease);
            {
                std::lock_guard<std::mutex> lock(mutex);
                assert(++seen[i]==1);
                if(error) {
                    try {std::rethrow_exception(error);}
                    catch(const sw::redis::Error &) {++errors;}
                } else {assert(value==i+100);++ok;}
                ++done;changed.notify_one();
            }
            if(mode=="async_chain" && i==0) {
                // Completion must be outside the submission lock and free its capacity slot.
                stream.Submit("key:1",[&](long long next,std::exception_ptr failure) {
                    assert(!failure && next==101);
                    std::lock_guard<std::mutex> lock(mutex);
                    assert(++seen[1]==1);++ok;++done;changed.notify_one();
                });
            }
            if(mode=="async_throw" && i==0)throw std::runtime_error("delivery failed");
        };
    };
    const int count=mode=="async_chain" ? 1 : 48;
    const auto before=std::chrono::steady_clock::now();
    std::thread synchronous;
    if(mode=="async_coexist")synchronous=std::thread([&]{assert(stream.Count("key:48")==148);});
    std::atomic<bool> submitted{false};
    std::thread stopper;
    if(mode=="async_race")stopper=std::thread([&]{
        while(!submitted.load())std::this_thread::yield();
        stream.Stop();
    });
    for(int i=0;i<count;++i) {
        std::string key="key:"+std::to_string(i);
        try {stream.Submit(key,completion(i));}
        catch(const CRedisRateLimitStream::Overloaded &) {++full;}
        key.assign(4096,'x'); // the submitting stack/string no longer holds the command key
        submitted=true;
    }
    if(synchronous.joinable())synchronous.join();
    if(stopper.joinable())stopper.join();
    if(mode=="async_lifetime" || overload || mode=="async_stop") {
        std::lock_guard<std::mutex> lock(mutex);
        assert(done==0 && released==full);
        for(const auto &lease:leases)if(!lease.expired())assert(lease.use_count()==1);
    }
    if(mode=="async_lifetime" || overload || mode=="async_stop") {
        std::cout<<"submitted"<<std::endl;
        std::string go;std::getline(std::cin,go); // peer releases replies only after Submit returned
    }
    if(mode=="async_stop")stream.Stop();
    {
        std::unique_lock<std::mutex> lock(mutex);
        assert(changed.wait_for(lock,std::chrono::seconds(4),[&]{return done+full==(mode=="async_chain" ? 2 : count);}));
    }
    const auto stats=stream.Stop();
    assert(released==count);
    for(const auto &lease:leases)assert(lease.expired());
    assert(stats.callbacks==static_cast<uint64_t>(done));
    assert(stats.notifications==(mode=="async_coexist" ? 1U : 0U));
    assert(stats.completions==stats.callbacks+stats.notifications);
    assert(stats.callback_errors==(mode=="async_throw" ? 1U : 0U));
    if(mode=="async_stop" || deadline)assert(ok==0 && errors==count);
    else if(overload)assert(ok==2 && full==46 && errors==0);
    else if(mode=="async_partial")assert(ok>0 && errors>0 && ok+errors==count);
    else if(mode=="async_mixed_error")assert(ok==36 && errors==12);
    else if(mode=="async_race")assert(ok+errors+full==count);
    else assert(ok==(mode=="async_chain" ? 2 : count) && errors==0 && full==0);
    // Stop is idempotent; rejection invokes no callback and releases the captured lease.
    bool rejected=false;
    try {stream.Submit("key:0",completion(0));}
    catch(const CRedisRateLimitStream::Overloaded &) {rejected=true;}
    assert(rejected && released==count+1 && stream.Stop().callbacks==stats.callbacks);
    bool invalid=false;
    try {stream.Submit("key:0",{});}
    catch(const std::invalid_argument &) {invalid=true;}
    assert(invalid);
    const auto ms=std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now()-before).count();
    std::cout<<"{\"ok\":"<<ok<<",\"errors\":"<<errors<<",\"overloaded\":"<<full
             <<",\"callbacks\":"<<stats.callbacks<<",\"released\":"<<released<<",\"elapsed_ms\":"<<ms<<"}\n";
}

int main(int argc, char **argv) {
    assert(argc == 3);
    const int port = std::stoi(argv[1]); const std::string mode = argv[2];
    if(mode.rfind("async_",0)==0) {asynchronous(port,mode);return 0;}
    const bool overload = mode == "overload", deadline = mode == "deadline";
    const int count = (mode == "one" || mode == "missing" || mode == "twice_missing" || mode == "wrongtype") ? 1 : 48;
    CRedisRateLimitStream stream("return 1", std::string(40, 'a'), "60", port,
        overload ? 2 : 128, std::chrono::milliseconds(deadline ? 80 : 2000));
    if(mode=="continuous") {
        std::thread first([&]{assert(stream.Count("key:0")==100);assert(stream.Count("key:2")==102);});
        std::string go;std::getline(std::cin,go);
        std::thread second([&]{assert(stream.Count("key:1")==101);});
        first.join();second.join();const auto stats=stream.Stop();
        assert(stats.completions==3 && stats.notifications==3 && stats.max_in_flight>=2);
        std::cout<<"{\"ok\":3,\"continuous\":true,\"max_in_flight\":"<<stats.max_in_flight<<"}\n";
        return 0;
    }
    std::atomic<int> ready{0}, ok{0}, errors{0}, full{0};std::atomic<bool> start{false};
    const auto before = std::chrono::steady_clock::now();
    std::vector<std::thread> threads;
    for(int i=0;i<count;++i)threads.emplace_back([&,i]{
        ++ready;while(!start.load())std::this_thread::yield();
        try {
            auto value=stream.Count("key:"+std::to_string(i));
            assert(value==i+100);++ok;
        } catch(const CRedisRateLimitStream::Overloaded &) {++full;}
        catch(const sw::redis::Error &) {++errors;}
    });
    while(ready.load()!=count)std::this_thread::yield();
    start=true;
    if(mode=="stop") {std::this_thread::sleep_for(std::chrono::milliseconds(40));stream.Stop();}
    for(auto &thread:threads)thread.join();
    const auto ms=std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now()-before).count();
    if(mode=="stop")assert(ok==0 && errors>0 && ok+errors+full==count && ms<1000);
    else if(deadline)assert(ok==0 && errors==count && full==0 && ms<1000);
    else if(overload)assert(ok>0 && full>0 && ok+full==count && errors==0);
    else if(mode=="twice_missing" || mode=="wrongtype")assert(ok==0 && errors==1 && full==0);
    else if(mode=="partial")assert(ok>0 && errors>0 && full==0 && ok+errors==count);
    else if(mode=="mixed_error")assert(ok==36 && errors==12 && full==0);
    else assert(ok==count && errors==0 && full==0);
    const auto stats=stream.Stop();
    assert(stats.completions==static_cast<uint64_t>(ok+errors) && stats.notifications==stats.completions);
    uint64_t commands=0,batches=0;
    for(std::size_t i=0;i<stats.batch_sizes.size();++i) {commands+=(i+1)*stats.batch_sizes[i];batches+=stats.batch_sizes[i];}
    assert(commands==stats.commands && batches==stats.batches && stats.max_in_flight<=32);
    std::cout<<"{\"ok\":"<<ok<<",\"errors\":"<<errors<<",\"overloaded\":"<<full<<",\"elapsed_ms\":"<<ms<<"}\n";
}
