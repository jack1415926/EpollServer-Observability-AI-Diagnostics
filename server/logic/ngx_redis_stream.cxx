#include "ngx_redis_stream.h"
#include "ngx_request_timings.h"
#include <sw/redis++/errors.h>
#include <hiredis/hiredis.h>
#include <algorithm>
#include <cerrno>
#include <cstring>
#include <memory>
#include <poll.h>
#include <pthread.h>
#include <stdexcept>
#include <sys/eventfd.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <unistd.h>

static uint64_t OwnerCpuNow() {
    timespec now{};
    if(clock_gettime(CLOCK_THREAD_CPUTIME_ID,&now))return 0;
    return static_cast<uint64_t>(now.tv_sec)*1000000000ULL+now.tv_nsec;
}

class OwnerCpuScope {
    uint64_t *total_;
    uint64_t start_;
public:
    OwnerCpuScope(bool sample,uint64_t &total)
        :total_(sample ? &total : nullptr),start_(sample ? OwnerCpuNow() : 0) {}
    ~OwnerCpuScope() {
        if(!start_)return;
        const auto end=OwnerCpuNow();
        if(end>=start_)*total_+=end-start_;
    }
};

CRedisRateLimitStream::CRedisRateLimitStream(std::string script,std::string sha,std::string window,
        int port,std::size_t capacity,std::chrono::milliseconds timeout)
    :m_script(std::move(script)),m_window(std::move(window)),m_sha(std::move(sha)),m_port(port),
     m_capacity(capacity),m_timeout(timeout),
     m_deadlineError(std::make_exception_ptr(sw::redis::Error("Redis stream deadline exceeded"))),
     m_stoppedError(std::make_exception_ptr(sw::redis::Error("Redis stream stopped"))) {
    if(!capacity || timeout.count()<=0 || port<=0 || port>65535)throw std::invalid_argument("invalid Redis stream limits");
    m_wake=eventfd(0,EFD_NONBLOCK|EFD_CLOEXEC);
    if(m_wake<0)throw std::runtime_error("Redis stream eventfd failed");
    try {m_owner=std::thread(&CRedisRateLimitStream::Run,this);}
    catch(...) {close(m_wake);throw;}
}

CRedisRateLimitStream::~CRedisRateLimitStream() {Stop();}

void CRedisRateLimitStream::Signal() {
    uint64_t one=1;ssize_t result;
    do {result=write(m_wake,&one,sizeof(one));}while(result<0 && errno==EINTR);
    ++m_stats.wakeups;
}

long long CRedisRateLimitStream::Count(const std::string &key) {
    Request request(key,Clock::now()+m_timeout);
    std::unique_lock<std::mutex> lock(m_mutex);
    if(m_stopping || m_pending>=m_capacity)throw Overloaded{};
    const bool wake=m_incoming.empty();
    m_incoming.push_back(&request);++m_pending;
    if(wake)Signal();
    request.changed.wait(lock,[&]{return request.done;});
    if(request.error)std::rethrow_exception(request.error);
    return request.value;
}

void CRedisRateLimitStream::Submit(std::string key,Completion completion,QueueTiming *timing) {
    if(!completion)throw std::invalid_argument("Redis stream completion is required");
    auto request=std::make_unique<Request>(std::move(key),Clock::now()+m_timeout,std::move(completion));
    request->timing=timing;
    std::lock_guard<std::mutex> lock(m_mutex);
    if(m_stopping || m_pending>=m_capacity)throw Overloaded{};
    const bool wake=m_incoming.empty();
    m_incoming.push_back(request.get());request.release();++m_pending;
    if(timing)timing->enqueued=RequestTimingNow();
    if(wake)Signal();
}

CRedisRateLimitStream::Stats CRedisRateLimitStream::Stop() {
    std::call_once(m_stopOnce,[this]{
        {std::lock_guard<std::mutex> lock(m_mutex);m_stopping=true;Signal();}
        m_owner.join();close(m_wake);
    });
    return m_stats;
}

void CRedisRateLimitStream::Finish(Request *request,long long value,std::exception_ptr error) {
    std::unique_lock<std::mutex> lock(m_mutex);
    --m_pending;++m_stats.completions;
    if(request->completion) {
        std::unique_ptr<Request> owned(request);
        ++m_stats.callbacks;
        lock.unlock();
        try {owned->completion(value,error);}
        catch(...) {++m_stats.callback_errors;} // failed delivery is not a Redis failure or a retry
        return;
    }
    request->value=value;request->error=error;request->done=true;
    ++m_stats.notifications;
    request->changed.notify_one(); // notify before releasing the lock: caller owns this stack object
}

uint64_t CRedisRateLimitStream::FullWindowDuration(uint64_t now) const {
    return m_fullWindowTotal+(m_fullWindowStart && now>=m_fullWindowStart ? now-m_fullWindowStart : 0);
}

uint64_t CRedisRateLimitStream::AvailableWindowCpu(uint64_t now) const {
    const auto activeFull=m_fullWindowStart && now>=m_fullWindowCpuStart ? now-m_fullWindowCpuStart : 0;
    const auto full=m_fullWindowCpuTotal+activeFull;
    return now>=full ? now-full : 0;
}

void CRedisRateLimitStream::LeaveFullWindow() {
    if(!m_fullWindowStart)return;
    const auto cpu=OwnerCpuNow();
    if(cpu>=m_fullWindowCpuStart)m_fullWindowCpuTotal+=cpu-m_fullWindowCpuStart;
    m_fullWindowTotal=FullWindowDuration(RequestTimingNow());
    m_fullWindowStart=0;
}

void CRedisRateLimitStream::Reset() noexcept {
    LeaveFullWindow();
    if(m_context)redisFree(m_context);
    m_context=nullptr;m_connecting=m_writing=m_loading=m_reload=false;m_outstanding=0;
}

void CRedisRateLimitStream::Fail(std::exception_ptr error) {
    Reset();
    while(!m_flight.empty()) {
        auto wire=m_flight.front();m_flight.pop_front();
        if(wire.request)Finish(wire.request,0,error);
    }
    while(!m_waiting.empty()) {
        auto request=m_waiting.front();m_waiting.pop_front();Finish(request,0,error);
    }
}

int CRedisRateLimitStream::PollTimeout() const {
    auto deadline=Clock::time_point::max();
    for(auto request:m_waiting)deadline=std::min(deadline,request->deadline);
    for(const auto &wire:m_flight)deadline=std::min(deadline,wire.deadline);
    if(deadline==Clock::time_point::max())return -1;
    auto ms=std::chrono::duration_cast<std::chrono::milliseconds>(deadline-Clock::now()).count();
    return static_cast<int>(std::max<long long>(0,ms));
}

void CRedisRateLimitStream::Parse() {
    OwnerCpuScope profile(m_sampleOwnerLoop,m_stats.loop.parse);
    if(!m_context || m_connecting)return;
    {
        OwnerCpuScope deadlines(m_sampleOwnerLoop,m_stats.loop.parseDeadline);
        const auto now=Clock::now();
        for(const auto &wire:m_flight)if(wire.deadline<=now)std::rethrow_exception(m_deadlineError);
    }
    while(true) {
        void *raw=nullptr;
        if(redisGetReplyFromReader(m_context,&raw)!=REDIS_OK)throw sw::redis::Error(m_context->errstr);
        if(!raw) {
            if(m_replyBatchEnd) {
                OwnerCpuScope delivery(m_sampleOwnerLoop,m_stats.loop.replyDelivery);
                m_replyBatchEnd();
            }
            return;
        }
        std::unique_ptr<redisReply,decltype(&freeReplyObject)> reply(static_cast<redisReply*>(raw),freeReplyObject);
        if(m_flight.empty())throw sw::redis::Error("Redis stream unexpected reply");
        auto wire=m_flight.front();m_flight.pop_front();
        if(!wire.request) {
            if(reply->type!=REDIS_REPLY_STRING || reply->len!=40)throw sw::redis::Error("Redis stream SCRIPT LOAD failed");
            std::string sha(reply->str,reply->len);
            if(!m_sha.empty() && sha!=m_sha)throw sw::redis::Error("Redis stream script SHA mismatch");
            m_sha=std::move(sha);m_loading=false;
            continue;
        }
        if(m_outstanding==WindowSize)LeaveFullWindow();
        --m_outstanding;
        auto request=wire.request;
        if(reply->type==REDIS_REPLY_INTEGER) {
            OwnerCpuScope delivery(m_sampleOwnerLoop,m_stats.loop.replyDelivery);
            Finish(request,reply->integer,nullptr);
        } else if(reply->type==REDIS_REPLY_ERROR && reply->len>=9 &&
                std::strncmp(reply->str,"NOSCRIPT ",9)==0 && request->retries==0) {
            ++request->retries;m_waiting.push_front(request);
            if(!m_loading)m_reload=true;
        } else Finish(request,0,std::make_exception_ptr(sw::redis::Error(reply->type==REDIS_REPLY_ERROR
                ?std::string(reply->str,reply->len):"Redis stream integer reply expected")));
    }
}

void CRedisRateLimitStream::Pump() {
    OwnerCpuScope profile(m_sampleOwnerLoop,m_stats.loop.pump);
    {
        OwnerCpuScope deadlines(m_sampleOwnerLoop,m_stats.loop.pumpDeadline);
        const auto now=Clock::now();
        for(const auto &wire:m_flight)if(wire.deadline<=now) {Fail(m_deadlineError);return;}
        for(auto pos=m_waiting.begin();pos!=m_waiting.end();) {
            auto request=*pos;
            if(request->deadline<=now) {pos=m_waiting.erase(pos);Finish(request,0,m_deadlineError);}
            else ++pos;
        }
    }
    if(m_context && m_connecting && m_waiting.empty())Reset();
    if(!m_context && !m_waiting.empty()) {
        m_context=redisConnectNonBlock("127.0.0.1",m_port);
        if(!m_context)throw sw::redis::Error("Redis stream connection allocation failed");
        if(m_context->err)throw sw::redis::Error(m_context->errstr);
        m_connecting=true;
    }
    if(!m_context || m_connecting)return;
    if(!m_loading && (m_reload || m_sha.empty()) && !m_waiting.empty()) {
        if(redisAppendCommand(m_context,"SCRIPT LOAD %b",m_script.data(),m_script.size())!=REDIS_OK)
            throw sw::redis::Error(m_context->errstr);
        auto deadline=m_waiting.front()->deadline;
        for(auto request:m_waiting)deadline=std::min(deadline,request->deadline);
        m_flight.push_back({nullptr,deadline});m_loading=true;m_reload=false;m_writing=true;
    }
    std::size_t appended=0;
    while(!m_loading && m_outstanding<WindowSize && !m_waiting.empty()) {
        auto request=m_waiting.front();
        if(redisAppendCommand(m_context,"EVALSHA %b 1 %b %b",m_sha.data(),m_sha.size(),
                request->key.data(),request->key.size(),m_window.data(),m_window.size())!=REDIS_OK)
            throw sw::redis::Error(m_context->errstr);
        if(request->timing && request->retries==0) {
            const auto appended=RequestTimingNow();
            request->timing->appended=appended;
            request->timing->fullWindowNs=FullWindowDuration(appended)-request->fullWindowAtTake;
            const auto availableCpu=AvailableWindowCpu(OwnerCpuNow());
            if(availableCpu>=request->availableCpuAtTake)
                request->timing->availableCpuNs=availableCpu-request->availableCpuAtTake;
            request->timing->availablePollNs=m_availablePollNs-request->availablePollAtTake;
        }
        m_flight.push_back({request,request->deadline});m_waiting.pop_front();
        ++m_outstanding;++appended;m_writing=true;
        if(m_trackFullWindow && m_outstanding==WindowSize) {
            m_fullWindowStart=RequestTimingNow();
            m_fullWindowCpuStart=OwnerCpuNow();
        }
    }
    if(appended) {
        m_stats.commands+=appended;++m_stats.batches;++m_stats.batch_sizes[appended-1];
        m_stats.max_in_flight=std::max<uint64_t>(m_stats.max_in_flight,m_outstanding);
    }
    if(m_writing) {
        OwnerCpuScope write(m_sampleOwnerLoop,m_stats.loop.socketWrite);
        int done=0;
        if(redisBufferWrite(m_context,&done)!=REDIS_OK)throw sw::redis::Error(m_context->errstr);
        m_writing=!done;
    }
}

void CRedisRateLimitStream::Run() noexcept {
    pthread_setname_np(pthread_self(),"epoll-redis");
    while(true) {
        const unsigned every=m_loopProfileEvery.load(std::memory_order_relaxed);
        m_sampleOwnerLoop=every && ++m_loopSequence%every==0;
        if(m_sampleOwnerLoop)++m_stats.loop.samples;
        bool stopping;
        {
            OwnerCpuScope ingress(m_sampleOwnerLoop,m_stats.loop.ingress);
            uint64_t value;
            while(read(m_wake,&value,sizeof(value))>0) {}
            std::lock_guard<std::mutex> lock(m_mutex);
            while(!m_incoming.empty()) {
                auto request=m_incoming.front();
                if(request->timing) {
                    const auto taken=RequestTimingNow();
                    const auto cpu=OwnerCpuNow();
                    if(!m_trackFullWindow) {
                        m_trackFullWindow=true;
                        if(m_outstanding==WindowSize) {
                            m_fullWindowStart=taken;
                            m_fullWindowCpuStart=cpu;
                        }
                    }
                    request->timing->taken=taken;
                    request->fullWindowAtTake=FullWindowDuration(taken);
                    request->availableCpuAtTake=AvailableWindowCpu(cpu);
                    request->availablePollAtTake=m_availablePollNs;
                }
                m_waiting.push_back(request);m_incoming.pop_front();
            }
            stopping=m_stopping;
        }
        if(stopping) {Fail(m_stoppedError);break;}
        try {
            Parse();Pump();
            pollfd fds[2]={{m_wake,POLLIN,0},{m_context?m_context->fd:-1,
                static_cast<short>(POLLIN|((m_connecting||m_writing)?POLLOUT:0)),0}};
            int timeout;
            {
                OwnerCpuScope deadlines(m_sampleOwnerLoop,m_stats.loop.pollDeadline);
                timeout=PollTimeout();
            }
            const bool measurePoll=m_trackFullWindow && m_outstanding<WindowSize;
            const auto wallBefore=measurePoll ? RequestTimingNow() : 0;
            const auto cpuBefore=measurePoll ? OwnerCpuNow() : 0;
            int result,pollError;
            {
                OwnerCpuScope pollTime(m_sampleOwnerLoop,m_stats.loop.poll);
                result=poll(fds,2,timeout);
                pollError=result<0 ? errno : 0;
            }
            if(measurePoll) {
                const auto cpuAfter=OwnerCpuNow();
                const auto wallAfter=RequestTimingNow();
                if(wallBefore && wallAfter>=wallBefore && cpuBefore && cpuAfter>=cpuBefore) {
                    const auto wall=wallAfter-wallBefore, cpu=cpuAfter-cpuBefore;
                    if(wall>cpu)m_availablePollNs+=wall-cpu;
                }
            }
            if(result<0 && pollError==EINTR)continue;
            if(result<0)throw sw::redis::Error("Redis stream poll failed");
            if(!m_context || !fds[1].revents)continue;
            if(m_connecting) {
                int error=0;socklen_t length=sizeof(error);
                if(getsockopt(m_context->fd,SOL_SOCKET,SO_ERROR,&error,&length)!=0 || error)
                    throw sw::redis::Error("Redis stream connect failed");
                m_connecting=false;
            } else {
                if(fds[1].revents&POLLIN) {
                    OwnerCpuScope readTime(m_sampleOwnerLoop,m_stats.loop.socketRead);
                    if(redisBufferRead(m_context)!=REDIS_OK)throw sw::redis::Error(m_context->errstr);
                } else if(fds[1].revents&(POLLERR|POLLHUP|POLLNVAL))throw sw::redis::Error("Redis stream disconnected");
            }
        } catch(...) {
            if(m_context && m_replyBatchEnd)m_replyBatchEnd();
            Fail(std::current_exception());
        }
    }
    m_stats.owner_cpu_ns=OwnerCpuNow();
    rusage usage{};
    if(getrusage(RUSAGE_THREAD,&usage)==0) {
        m_stats.owner_voluntary_switches=usage.ru_nvcsw;
        m_stats.owner_involuntary_switches=usage.ru_nivcsw;
    }
}
