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

extern std::atomic<int> g_stopEvent;
static std::atomic<pthread_mutex_t*> trackedMutex{nullptr};
static std::atomic<sem_t*> trackedSemaphore{nullptr};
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
template<class F> void until(F predicate) {
    const auto end=std::chrono::steady_clock::now()+std::chrono::seconds(5);
    while (!predicate()) { assert(std::chrono::steady_clock::now()<end); std::this_thread::yield(); }
}

int main(int argc,char **argv) {
    alarm(20);g_stopEvent=0;
    CSocekt socket;
    assert(pthread_mutex_init(&socket.m_sendMessageQueueMutex,nullptr)==0);
    assert(sem_init(&socket.m_semEventSendQueue,0,0)==0);
    trackedMutex=socket.m_ioMutex.native_handle();trackedSemaphore=&socket.m_semEventSendQueue;
    CSocekt::ThreadItem item(&socket);
    std::thread sender([&]{CSocekt::ServerSendQueueThread(&item);});
    const std::string mode=argc>1?argv[1]:"empty";
    if (mode=="empty") {
        for (int i=0;i<1000;++i) assert(sem_post(&socket.m_semEventSendQueue)==0);
        until([]{return notifications.load()==1000;});
        // The real sender must not acquire the Worker I/O mutex for stale notifications.
        assert(ioLocks.load()==0);
    } else {
        int pair[2];assert(socketpair(AF_UNIX,SOCK_STREAM,0,pair)==0);
        for (int fd:pair) assert(fcntl(fd,F_SETFL,fcntl(fd,F_GETFL)|O_NONBLOCK)==0);
        int bytes=1024;assert(setsockopt(pair[0],SOL_SOCKET,SO_SNDBUF,&bytes,sizeof(bytes))==0);
        ngx_connection_s conn;conn.GetOneToUse();conn.fd=pair[0];
        conn.whandler=&CSocekt::ngx_write_request_handler;
        socket.m_epollhandle=epoll_create1(0);assert(socket.m_epollhandle>=0);
        assert(socket.ngx_epoll_oper_event(pair[0],EPOLL_CTL_ADD,EPOLLRDHUP,0,&conn)==1);
        auto enqueue=[&](size_t length) {
            auto *buffer=static_cast<char*>(CMemory::GetInstance()->AllocMemory(sizeof(STRUC_MSG_HEADER)+length,false));
            auto *message=reinterpret_cast<STRUC_MSG_HEADER*>(buffer);message->pConn=&conn;message->iCurrsequence=conn.iCurrsequence;
            auto *packet=reinterpret_cast<LPCOMM_PKG_HEADER>(buffer+sizeof(STRUC_MSG_HEADER));
            packet->pkgLen=htons(length);packet->msgCode=0;packet->crc32=0;
            std::memset(reinterpret_cast<char*>(packet)+sizeof(COMM_PKG_HEADER),'x',length-sizeof(COMM_PKG_HEADER));
            socket.msgSend(buffer);
        };
        if (mode=="stale") {
            { std::lock_guard<std::recursive_mutex> lock(socket.m_ioMutex);enqueue(8);++conn.iCurrsequence; }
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
                { std::lock_guard<std::recursive_mutex> lock(socket.m_ioMutex);for(int i=0;i<count;++i)enqueue(length); }
                if(mode=="partial")until([&]{return conn.iThrowsendCount.load()>0;});
                read(count*length);
            }
            assert(conn.iSendCount==0);
            for(int i=0;i<count;++i) {
                auto *packet=reinterpret_cast<const COMM_PKG_HEADER*>(received.data()+i*length);
                assert(ntohs(packet->pkgLen)==length && packet->msgCode==0 && packet->crc32==0);
                for(size_t k=8;k<length;++k)assert(received[i*length+k]=='x');
            }
        }
        close(pair[0]);close(pair[1]);close(socket.m_epollhandle);socket.m_epollhandle=-1;
    }
    g_stopEvent=1;assert(sem_post(&socket.m_semEventSendQueue)==0);sender.join();
    assert(socket.GetSendQueueCount()==0);
    assert(sem_destroy(&socket.m_semEventSendQueue)==0);
    assert(pthread_mutex_destroy(&socket.m_sendMessageQueueMutex)==0);
}
