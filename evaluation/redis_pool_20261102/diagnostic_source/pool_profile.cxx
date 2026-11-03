#include <sw/redis++/connection_pool.h>
#include <atomic>
#include <cstdlib>
#include <cstdio>
#include <dlfcn.h>
#include <time.h>
#include <unistd.h>

namespace {
constexpr unsigned long long bounds[] = {1,5,10,25,50,100,250,500,1000,2500,5000,10000,25000,50000,100000};
struct Metric {
    std::atomic<unsigned long long> count{0}, ns{0}, buckets[16]{};
    void add(unsigned long long elapsed) {
        count.fetch_add(1,std::memory_order_relaxed); ns.fetch_add(elapsed,std::memory_order_relaxed);
        unsigned i=0; while(i<15 && elapsed>bounds[i]*1000)++i;
        buckets[i].fetch_add(1,std::memory_order_relaxed);
    }
} fetch_metric, wait_metric, held_metric, release_metric;
std::atomic<unsigned long long> waited_samples{0}, errors{0};
struct Local { unsigned counter=0; bool sample=false, fetching=false; unsigned long long wait=0, held=0; };
thread_local Local local;
unsigned long long now() { timespec t; clock_gettime(CLOCK_MONOTONIC,&t); return t.tv_sec*1000000000ULL+t.tv_nsec; }
void dump() {
    const char *prefix=getenv("EPOLL_POOL_PROFILE_PREFIX"); if(!prefix || !fetch_metric.count.load())return;
    char path[4096];snprintf(path,sizeof(path),"%s-%d.json",prefix,getpid());
    FILE *f=fopen(path,"w");if(!f)return;
    fprintf(f,"{\"pid\":%d,\"sample_every\":64,\"waited_samples\":%llu,\"fetch_errors\":%llu",getpid(),waited_samples.load(),errors.load());
    Metric *metrics[]={&fetch_metric,&wait_metric,&held_metric,&release_metric};
    const char *names[]={"fetch","condition_wait","held","release"};
    for(int j=0;j<4;++j) {
        auto &m=*metrics[j];fprintf(f,",\"%s\":{\"samples\":%llu,\"sum_ns\":%llu,\"buckets\":[",names[j],m.count.load(),m.ns.load());
        for(int i=0;i<16;++i)fprintf(f,"%s%llu",i?",":"",m.buckets[i].load());
        fprintf(f,"]}");
    }
    fprintf(f,"}\n");fclose(f);
}
__attribute__((destructor)) void finish() { dump(); }
}

namespace sw { namespace redis {
Connection ConnectionPool::fetch() {
    using Fn=Connection(*)(ConnectionPool*);
    static auto real=reinterpret_cast<Fn>(dlsym(RTLD_NEXT,"_ZN2sw5redis14ConnectionPool5fetchEv"));
    local.sample=(++local.counter%64)==0;local.wait=0;local.fetching=local.sample;
    const auto start=local.sample?now():0;
    try {
        auto result=real(this);
        local.fetching=false;
        if(local.sample) {
            local.held=now();fetch_metric.add(local.held-start);wait_metric.add(local.wait);
            if(local.wait)waited_samples.fetch_add(1,std::memory_order_relaxed);
        }
        return result;
    } catch(...) {local.fetching=false;local.sample=false;errors.fetch_add(1,std::memory_order_relaxed);throw;}
}
void ConnectionPool::_wait_for_connection(std::unique_lock<std::mutex> &lock) {
    using Fn=void(*)(ConnectionPool*,std::unique_lock<std::mutex>&);
    static auto real=reinterpret_cast<Fn>(dlsym(RTLD_NEXT,"_ZN2sw5redis14ConnectionPool20_wait_for_connectionERSt11unique_lockISt5mutexE"));
    if(!local.fetching){real(this,lock);return;}
    const auto start=now();
    try { real(this,lock);local.wait+=now()-start; }
    catch(...) {local.wait+=now()-start;throw;}
}
void ConnectionPool::release(Connection connection) {
    using Fn=void(*)(ConnectionPool*,Connection);
    static auto real=reinterpret_cast<Fn>(dlsym(RTLD_NEXT,"_ZN2sw5redis14ConnectionPool7releaseENS0_10ConnectionE"));
    const bool sample=local.sample;const auto start=sample?now():0;
    if(sample)held_metric.add(start-local.held);
    real(this,std::move(connection));
    if(sample)release_metric.add(now()-start);
    local.sample=false;
}
}}
