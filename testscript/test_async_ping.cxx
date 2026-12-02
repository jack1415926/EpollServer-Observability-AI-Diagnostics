#include <sw/redis++/redis++.h>
#include <atomic>
#include <cassert>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <functional>
#include <future>
#include <iostream>
#include <list>
#include <map>
#include <memory>
#include <mutex>
#include <numeric>
#include <thread>
#include <unordered_map>
#include <vector>
#include <arpa/inet.h>
#include <unistd.h>
#define private public
#define protected public
#include "ngx_c_slogic.h"
#include "ngx_c_threadpool.h"
#undef protected
#undef private
#include "ngx_global.h"
#include "ngx_c_memory.h"
#include "ngx_redis_stream.h"

static std::mutex allocationsMutex;
static std::unordered_map<void*,bool> liveBuffers;
static unsigned messagesCreated=0,messagesFreed=0;
extern "C" void *__real__ZN7CMemory11AllocMemoryEib(void*,int,bool);
extern "C" void *__wrap__ZN7CMemory11AllocMemoryEib(void *self,int bytes,bool clear) {
    auto buffer=__real__ZN7CMemory11AllocMemoryEib(self,bytes,clear);
    std::lock_guard<std::mutex> lock(allocationsMutex);
    assert(liveBuffers.emplace(buffer,false).second);return buffer;
}
extern "C" void __real__ZN7CMemory10FreeMemoryEPv(void*,void*);
extern "C" void __wrap__ZN7CMemory10FreeMemoryEPv(void *self,void *buffer) {
    {
        std::lock_guard<std::mutex> lock(allocationsMutex);
        if(buffer) {
            auto pos=liveBuffers.find(buffer);assert(pos!=liveBuffers.end());
            if(pos->second)++messagesFreed;
            liveBuffers.erase(pos);
        }
    }
    __real__ZN7CMemory10FreeMemoryEPv(self,buffer);
}
template<class F> static void until(F test) {
    auto end=std::chrono::steady_clock::now()+std::chrono::seconds(4);
    while(!test()) {assert(std::chrono::steady_clock::now()<end);std::this_thread::yield();}
}
static char *message(ngx_connection_s &conn) {
    auto buffer=static_cast<char*>(CMemory::GetInstance()->AllocMemory(sizeof(STRUC_MSG_HEADER)+8,true));
    auto header=reinterpret_cast<LPSTRUC_MSG_HEADER>(buffer);
    header->pConn=&conn;header->iCurrsequence=conn.iCurrsequence;
    auto packet=reinterpret_cast<LPCOMM_PKG_HEADER>(buffer+sizeof(STRUC_MSG_HEADER));
    packet->pkgLen=htons(8);
    {std::lock_guard<std::mutex> lock(allocationsMutex);liveBuffers.at(buffer)=true;++messagesCreated;}
    return buffer;
}
static uint64_t samples(const STimingHistogram &histogram) {
    return std::accumulate(histogram.buckets.begin(),histogram.buckets.end(),uint64_t(0));
}
int main(int argc,char **argv) {
    assert(argc==4);alarm(15);g_stopEvent=0;
    const std::string mode=argv[2];
    const int n=mode=="budget" ? 192 : (mode=="race" ? 128 : 8);
    auto &socket=g_socket;
    socket.m_asyncPingEnabled=true;socket.m_redisRateLimitTimingEnabled=true;
    socket.m_asyncPingProfileEnabled=true;socket.m_asyncPingProfileSequence=63;
    const std::string implementation=argv[3];
    socket.m_pingEventSubmitEnabled=implementation!="callback";
    socket.m_asyncPingBatchEnabled=implementation=="event_batch";
    socket.m_redisRateLimitMaxRequests=mode=="limited" ? 0 : 100000;
    socket.m_requestCounters.Enable(true);
    socket.m_RecyConnectionWaitTime=0;socket.m_ifkickTimeCount=0;
    socket.m_free_connection_n=0;socket.m_total_connection_n=0;
    assert(pthread_mutex_init(&socket.m_sendMessageQueueMutex,nullptr)==0);
    assert(pthread_mutex_init(&socket.m_connectionMutex,nullptr)==0);
    assert(pthread_mutex_init(&socket.m_recyconnqueueMutex,nullptr)==0);
    assert(sem_init(&socket.m_semEventSendQueue,0,0)==0);
    // Let the controlled peer hold every budget-test request before releasing the replies.
    const int redisPendingLimit=(mode=="budget" || mode=="stream_full") ? n : 128;
    socket.m_redisStream=std::make_unique<CRedisRateLimitStream>("return 1",std::string(40,'a'),"60",
        std::stoi(argv[1]),redisPendingLimit,std::chrono::milliseconds(mode=="deadline" ? 300 : 5000));
    socket.m_redisStream->EnableOwnerLoopProfile(1);
    if (socket.m_asyncPingBatchEnabled)
        socket.m_redisStream->SetReplyBatchEnd([&socket]() noexcept { socket.FlushAsyncPingBatch(); });
    ngx_connection_s conn;conn.GetOneToUse();int pair[2];assert(socketpair(AF_UNIX,SOCK_STREAM,0,pair)==0);
    conn.fd=pair[0];
    auto address=reinterpret_cast<sockaddr_in*>(&conn.s_sockaddr);address->sin_family=AF_INET;
    assert(inet_pton(AF_INET,"127.0.0.1",&address->sin_addr)==1);
    g_threadpool.EnableTimings(true);assert(g_threadpool.Create(1));
    auto submit=[&] {
        if (socket.m_pingEventSubmitEnabled) {
            std::lock_guard<std::recursive_mutex> lock(conn.ioMutex);
            conn.precvMemPointer=message(conn);
            bool flood=false;
            socket.ngx_wait_request_handler_proc_plast(&conn,flood);
            assert(!flood && conn.precvMemPointer==nullptr);
        } else {
            assert(g_threadpool.inMsgRecvQueueAndSignal(message(conn),sizeof(STRUC_MSG_HEADER)+8));
        }
    };
    std::thread stopper;
    if(mode=="race")stopper=std::thread([&]{until([&]{return socket.m_asyncPingPending>0;});socket.StopAsyncPing();});
    for(int i=0;i<n;++i)submit();
    if(mode=="stream_full")submit();
    std::promise<void> sentinel;
    assert(g_threadpool.inContinuationQueueAndSignal([&]{sentinel.set_value();}));
    assert(sentinel.get_future().wait_for(std::chrono::seconds(2))==std::future_status::ready);
    if(stopper.joinable())stopper.join();
    if(mode=="race")assert(socket.m_asyncPingPending==0 && conn.activeJobs==0);
    else assert(socket.m_asyncPingPending==static_cast<unsigned>(n) && conn.activeJobs==n);
    assert(socket.GetRequestCounts().completed==0);

    CSocekt::ThreadItem recycleItem(&socket);std::thread recycler;
    if(mode=="reuse") {
        socket.m_onlineUserCount=1;socket.zdClosesocketProc(&conn);
        recycler=std::thread([&]{CSocekt::ServerRecyConnectionThread(&recycleItem);});
        std::this_thread::sleep_for(std::chrono::milliseconds(250));
        assert(socket.m_free_connection_n==0 && socket.m_totol_recyconnection_n==1);
    }
    std::cout<<"submitted"<<std::endl;
    std::string go;std::getline(std::cin,go);
    std::mutex blockerMutex;std::condition_variable blockerChanged;bool release=false;
    if(mode=="budget" || mode=="delivery_full" || mode=="partial_delivery" || mode=="queued_cancel") {
        std::promise<void> entered;
        assert(g_threadpool.inContinuationQueueAndSignal([&]{
            std::unique_lock<std::mutex> lock(blockerMutex);entered.set_value();
            blockerChanged.wait(lock,[&]{return release;});
        }));
        assert(entered.get_future().wait_for(std::chrono::seconds(2))==std::future_status::ready);
        if(mode=="delivery_full" || mode=="partial_delivery")
            for(int i=0;i<CThreadPool::MaxReceiveQueueMessages-(mode=="partial_delivery" ? 3 : 0);++i)
                assert(g_threadpool.inContinuationQueueAndSignal([]{}));
        std::cout<<"blocked"<<std::endl;
        if(mode=="budget" || mode=="queued_cancel") {
            until([&]{return g_threadpool.getRecvMsgQueueCount()==n;});
            assert(socket.m_asyncPingPending==static_cast<unsigned>(n) && conn.activeJobs==n);
            if(mode=="queued_cancel")socket.StopAsyncPing();
            else {
            if (socket.m_pingEventSubmitEnabled) submit();
            else assert(socket.TryAsyncPing(message(conn))); // Continuations still hold the permits.
            assert(socket.m_asyncPingPending==static_cast<unsigned>(n));
            }
        } else until([&]{return socket.m_asyncPingPending==(mode=="partial_delivery" ? 3 : 0);});
        {std::lock_guard<std::mutex> lock(blockerMutex);release=true;}
        blockerChanged.notify_one();
    }
    if(mode=="cancel")socket.StopAsyncPing();
    until([&]{return socket.m_asyncPingPending==0;});
    int expected=(mode=="cancel" || mode=="delivery_full" || mode=="reuse" || mode=="limited" || mode=="queued_cancel" || mode=="race") ? 0 : n;
    if(mode=="partial_delivery")expected=3;
    assert(socket.GetRequestCounts().completed==static_cast<uint64_t>(expected));
    if(mode=="reuse") {
        until([&]{return socket.m_free_connection_n==1;});
        g_stopEvent=1;recycler.join();
        close(pair[1]);assert(socketpair(AF_UNIX,SOCK_STREAM,0,pair)==0);
        assert(socket.ngx_get_connection(pair[0])==&conn);
        submit();
        until([&]{return socket.GetRequestCounts().completed==1 && socket.m_asyncPingPending==0;});
        expected=1;
    }
    socket.StopAsyncPing();g_threadpool.StopAll();
    auto stats=socket.m_redisStream->Stop();
    assert(stats.loop.samples>0 && stats.loop.ingress>0);
    assert(stats.loop.parse>=stats.loop.parseDeadline+stats.loop.replyDelivery);
    assert(stats.loop.pump>=stats.loop.pumpDeadline+stats.loop.socketWrite);
    const auto accepted=static_cast<uint64_t>(n+(mode=="reuse" ? 1 : 0));
    if(mode=="race")assert(stats.commands<=stats.callbacks && stats.callbacks<=accepted);
    else if(mode=="cancel")assert(stats.commands<=accepted);
    else assert(stats.commands==accepted);
    if(mode!="race")assert(stats.callbacks==accepted);
    assert(stats.callback_errors==0 && stats.notifications==0);
    assert(socket.m_asyncPingBudgetRejected==static_cast<unsigned>(mode=="budget"));
    assert(socket.m_asyncPingStreamRejected==static_cast<unsigned>(mode=="stream_full"));
    assert(socket.m_asyncPingContinuationCount==0);
    assert(socket.m_asyncPingContinuationRejected==static_cast<unsigned>(
        mode=="delivery_full" ? n : mode=="partial_delivery" ? n-3 : 0));
    if (mode=="partial_delivery" && socket.m_asyncPingBatchEnabled)
        assert(socket.m_asyncPingBatchedJobs==3);
    assert(conn.activeJobs==0 && socket.m_asyncPingPending==0);
    assert(socket.GetSendQueueCount()==expected);
    auto redisTiming=socket.GetRedisRateLimitTiming();
    assert(samples(redisTiming.histogram)==stats.callbacks && redisTiming.histogram.invalid==0);
    const unsigned profiled=mode=="budget" ? (n+63)/64 : (mode=="normal" || mode=="stream_full" || mode=="partial_delivery") ? 1 : 0;
    for (const auto &stage : socket.m_asyncPingProfile) {
        const auto histogram=stage.histogram.Read();
        assert(samples(histogram)==profiled && histogram.invalid==0);
    }
    uint64_t queueTotal=0;
    for (const auto &stage : socket.m_asyncPingQueueProfile) {
        const auto histogram=stage.histogram.Read();
        assert(samples(histogram)==profiled && histogram.invalid==0);
        queueTotal+=stage.totalNs.load();
    }
    assert(queueTotal==socket.m_asyncPingProfile[0].totalNs.load());
    assert((socket.m_asyncPingQueueProfile[2].totalNs.load()>0)==(mode=="budget"));
    assert((socket.m_asyncPingOwnerCpuNs.load()>0)==(profiled>0));
    assert(socket.m_asyncPingOwnerCpuNs.load()+socket.m_asyncPingOwnerPollNs.load()
           <=socket.m_asyncPingQueueProfile[3].totalNs.load());
    {
        std::lock_guard<std::mutex> lock(allocationsMutex);
        assert(messagesCreated==messagesFreed);
    }
    socket.clearMsgSendQueue();socket.m_redisStream.reset();
    {std::lock_guard<std::mutex> lock(allocationsMutex);assert(liveBuffers.empty());}
    {std::lock_guard<std::recursive_mutex> lock(conn.ioMutex);close(pair[0]);conn.fd=-1;}
    close(pair[1]);
    assert(sem_destroy(&socket.m_semEventSendQueue)==0);
    assert(pthread_mutex_destroy(&socket.m_sendMessageQueueMutex)==0);
    assert(pthread_mutex_destroy(&socket.m_connectionMutex)==0);
    assert(pthread_mutex_destroy(&socket.m_recyconnqueueMutex)==0);
    std::cout<<"{\"completed\":"<<expected<<",\"redis_commands\":"<<stats.commands
             <<",\"pending\":0,\"buffers_released_once\":true}"<<std::endl;
}
