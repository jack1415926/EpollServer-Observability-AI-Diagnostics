#include <atomic>
#include <cassert>
#include <chrono>
#include <cstring>
#include <list>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>
#include <arpa/inet.h>
#include <fcntl.h>
#include <signal.h>
#include <unistd.h>
#define private public
#define protected public
#include "ngx_c_socket.h"
#undef protected
#undef private
#include "ngx_c_memory.h"
#include "ngx_c_slogic.h"

extern std::atomic<int> g_stopEvent;
static std::atomic<pthread_mutex_t*> trackedMutex{nullptr};
static std::atomic<sem_t*> trackedSemaphore{nullptr};
static std::atomic<uint64_t> injectedToken{0};
static std::atomic<int> ioLocks{0}, notifications{0};
extern "C" int __real_pthread_mutex_lock(pthread_mutex_t*);
extern "C" int __wrap_pthread_mutex_lock(pthread_mutex_t *mutex) {
    if (mutex==trackedMutex.load()) ++ioLocks;
    return __real_pthread_mutex_lock(mutex);
}
extern "C" int __real_sem_wait(sem_t*);
extern "C" int __wrap_sem_wait(sem_t *semaphore) {
    const int result=__real_sem_wait(semaphore);
    if (!result && semaphore==trackedSemaphore.load()) ++notifications;
    return result;
}
extern "C" int __real_epoll_wait(int,epoll_event*,int,int);
extern "C" int __wrap_epoll_wait(int fd,epoll_event *events,int count,int timeout) {
    if(auto token=injectedToken.exchange(0)) {
        events[0].events=EPOLLERR;events[0].data.u64=token;return 1;
    }
    return __real_epoll_wait(fd,events,count,timeout);
}
template<class F> void until(F predicate) {
    const auto end=std::chrono::steady_clock::now()+std::chrono::seconds(5);
    while (!predicate()) { assert(std::chrono::steady_clock::now()<end); std::this_thread::yield(); }
}

int main(int argc,char **argv) {
    alarm(20);g_stopEvent=0;
    CLogicSocket socket;
    socket.m_ifkickTimeCount=0;socket.m_RecyConnectionWaitTime=0;
    socket.m_free_connection_n=0;socket.m_total_connection_n=0;
    assert(pthread_mutex_init(&socket.m_sendMessageQueueMutex,nullptr)==0);
    assert(sem_init(&socket.m_semEventSendQueue,0,0)==0);
    assert(pthread_mutex_init(&socket.m_recyconnqueueMutex,nullptr)==0);
    assert(pthread_mutex_init(&socket.m_connectionMutex,nullptr)==0);
    trackedMutex=&socket.m_sendMessageQueueMutex;trackedSemaphore=&socket.m_semEventSendQueue;
    CSocekt::ThreadItem item(&socket);
    std::thread sender([&]{CSocekt::ServerSendQueueThread(&item);});
    const std::string mode=argc>1?argv[1]:"empty";
    if (mode=="empty") {
        for (int i=0;i<1000;++i) assert(sem_post(&socket.m_semEventSendQueue)==0);
        until([]{return notifications.load()==1000;});
        // The real sender must not acquire the shared queue mutex for stale notifications.
        assert(ioLocks.load()==0);
    } else {
        int pair[2];assert(socketpair(AF_UNIX,SOCK_STREAM,0,pair)==0);
        for (int fd:pair) assert(fcntl(fd,F_SETFL,fcntl(fd,F_GETFL)|O_NONBLOCK)==0);
        int bytes=1024;assert(setsockopt(pair[0],SOL_SOCKET,SO_SNDBUF,&bytes,sizeof(bytes))==0);
        ngx_connection_s conn;conn.GetOneToUse();conn.fd=pair[0];
        conn.whandler=&CSocekt::ngx_write_request_handler;
        socket.m_epollhandle=epoll_create1(0);assert(socket.m_epollhandle>=0);
        assert(socket.ngx_epoll_oper_event(pair[0],EPOLL_CTL_ADD,EPOLLRDHUP,0,&conn)==1);
        unsigned short nextMessage=0;
        auto enqueue=[&](size_t length) {
            auto *buffer=static_cast<char*>(CMemory::GetInstance()->AllocMemory(sizeof(STRUC_MSG_HEADER)+length,false));
            auto *message=reinterpret_cast<STRUC_MSG_HEADER*>(buffer);message->pConn=&conn;message->iCurrsequence=conn.iCurrsequence;
            auto *packet=reinterpret_cast<LPCOMM_PKG_HEADER>(buffer+sizeof(STRUC_MSG_HEADER));
            packet->pkgLen=htons(length);packet->msgCode=htons(nextMessage++);packet->crc32=0;
            std::memset(reinterpret_cast<char*>(packet)+sizeof(COMM_PKG_HEADER),'x',length-sizeof(COMM_PKG_HEADER));
            socket.msgSend(buffer);
        };
        if (mode=="independent") {
            int other[2];assert(socketpair(AF_UNIX,SOCK_STREAM,0,other)==0);
            for(int fd:other)assert(fcntl(fd,F_SETFL,fcntl(fd,F_GETFL)|O_NONBLOCK)==0);
            ngx_connection_s second;second.GetOneToUse();second.fd=other[0];
            struct {STRUC_MSG_HEADER message;COMM_PKG_HEADER packet;} request;
            request.message.pConn=&second;request.message.iCurrsequence=second.iCurrsequence;
            request.packet.pkgLen=htons(8);request.packet.msgCode=0;request.packet.crc32=0;
            {
                std::lock_guard<std::recursive_mutex> locked(conn.ioMutex);
                enqueue(8);enqueue(8);
                std::thread business([&]{socket.threadRecvProcFunc(reinterpret_cast<char*>(&request));});
                COMM_PKG_HEADER reply;
                until([&]{return recv(other[1],&reply,8,0)==8;});
                business.join();assert(second.activeJobs==0 && reply.msgCode==0);
                assert(socket.GetSendQueueCount()==2); // A remains blocked while B completed.
            }
            char data[16];size_t size=0;
            until([&]{auto n=recv(pair[1],data+size,sizeof(data)-size,0);if(n>0)size+=n;return size==16 && socket.GetSendQueueCount()==0;});
            assert(ntohs(reinterpret_cast<COMM_PKG_HEADER*>(data)->msgCode)==0);
            assert(ntohs(reinterpret_cast<COMM_PKG_HEADER*>(data+8)->msgCode)==1);
            {std::lock_guard<std::recursive_mutex> lock(second.ioMutex);close(other[0]);second.fd=-1;}
            close(other[1]);
        } else if (mode=="reuse") {
            const uint64_t oldToken=conn.epollToken;
            enqueue(16000);until([&]{return conn.iThrowsendCount>0;});
            {
                std::lock_guard<std::recursive_mutex> lock(conn.ioMutex);
                conn.activeJobs=1;socket.m_onlineUserCount=1;socket.zdClosesocketProc(&conn);
            }
            CSocekt::ThreadItem recycleItem(&socket);
            std::thread recycler([&]{CSocekt::ServerRecyConnectionThread(&recycleItem);});
            std::this_thread::sleep_for(std::chrono::milliseconds(300));
            assert(socket.m_free_connection_n==0 && socket.m_totol_recyconnection_n==1);
            conn.activeJobs=0;until([&]{return socket.m_free_connection_n==1;});
            close(pair[1]);assert(socketpair(AF_UNIX,SOCK_STREAM,0,pair)==0);
            for(int fd:pair)assert(fcntl(fd,F_SETFL,fcntl(fd,F_GETFL)|O_NONBLOCK)==0);
            assert(socket.ngx_get_connection(pair[0])==&conn);
            conn.whandler=&CSocekt::ngx_write_request_handler;
            assert(socket.ngx_epoll_oper_event(pair[0],EPOLL_CTL_ADD,EPOLLRDHUP,0,&conn)==1);
            assert(conn.epollToken!=oldToken);
            injectedToken=oldToken;socket.ngx_epoll_process_events(0);
            assert(conn.fd==pair[0]); // A late EPOLLERR from the prior lifetime cannot close it.
            enqueue(8);COMM_PKG_HEADER reply;
            until([&]{return recv(pair[1],&reply,8,0)==8;});
            assert(ntohs(reply.msgCode)==1);
            until([&]{return socket.GetSendQueueCount()==0;});
            g_stopEvent=1;recycler.join();
        } else if (mode=="stale") {
            { std::lock_guard<std::recursive_mutex> lock(conn.ioMutex);enqueue(8);++conn.iCurrsequence; }
            until([&]{return socket.GetSendQueueCount()==0;});
            char value;assert(recv(pair[1],&value,1,0)==-1 && (errno==EAGAIN || errno==EWOULDBLOCK));
        } else {
            const int count=mode=="partial"?32:100;
            const size_t length=mode=="partial"?16000:8;
            std::vector<char> received;char buffer[4096];
            auto read=[&](size_t expected) {
                until([&]{
                    for (;;) { const auto n=recv(pair[1],buffer,sizeof(buffer),0);if(n<=0)break;received.insert(received.end(),buffer,buffer+n); }
                    socket.ngx_epoll_process_events(0);
                    return received.size()==expected && socket.GetSendQueueCount()==0 && conn.iThrowsendCount==0;
                });
            };
            if(mode=="late") {
                for(int i=0;i<count;++i) {
                    const int seen=notifications.load();assert(sem_post(&socket.m_semEventSendQueue)==0);
                    until([&]{return notifications.load()>seen;});
                    enqueue(length);read((i+1)*length);
                }
            } else {
                { std::lock_guard<std::recursive_mutex> lock(conn.ioMutex);for(int i=0;i<count;++i)enqueue(length); }
                if(mode=="partial")until([&]{return conn.iThrowsendCount.load()>0;});
                read(count*length);
            }
            assert(conn.iSendCount==0);
            for(int i=0;i<count;++i) {
                auto *packet=reinterpret_cast<const COMM_PKG_HEADER*>(received.data()+i*length);
                assert(ntohs(packet->pkgLen)==length && ntohs(packet->msgCode)==i && packet->crc32==0);
                for(size_t k=8;k<length;++k)assert(received[i*length+k]=='x');
            }
        }
        {std::lock_guard<std::recursive_mutex> lock(conn.ioMutex);close(pair[0]);conn.fd=-1;}close(pair[1]);close(socket.m_epollhandle);socket.m_epollhandle=-1;
    }
    g_stopEvent=1;assert(sem_post(&socket.m_semEventSendQueue)==0);sender.join();
    assert(socket.GetSendQueueCount()==0);
    assert(sem_destroy(&socket.m_semEventSendQueue)==0);
    assert(pthread_mutex_destroy(&socket.m_sendMessageQueueMutex)==0);
    assert(pthread_mutex_destroy(&socket.m_recyconnqueueMutex)==0);
    assert(pthread_mutex_destroy(&socket.m_connectionMutex)==0);
}
