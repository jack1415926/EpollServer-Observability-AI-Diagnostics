
#ifndef __NGX_THREADPOOL_H__
#define __NGX_THREADPOOL_H__

#include <vector>
#include <list>
#include <ctime>
#include <pthread.h>
#include <atomic>   //c++11里的原子操作
#include <functional>
#include "ngx_request_timings.h"

//线程池相关类
class CThreadPool
{
public:
    //构造函数
    CThreadPool();               
    
    //析构函数
    ~CThreadPool();                           

public:
    bool Create(int threadNum);                     //创建该线程池中的所有线程
    void StopAll();                                 //使线程池中的所有线程退出
    void EnableTimings(bool enabled) { m_timings.Enable(enabled); }
    SRequestTimings GetTimings() const { return m_timings.Read(); }

    // Ownership transfers only on success; the caller releases rejected messages.
    bool inMsgRecvQueueAndSignal(char *buf, size_t bytes);
    bool inContinuationQueueAndSignal(std::function<void()> work);
    // Moves the accepted prefix; the caller still owns the unaccepted suffix.
    std::size_t EnqueueContinuations(std::function<void()> *work, std::size_t count);
    static constexpr size_t MaxReceiveQueueBytes = 64 * 1024 * 1024;
    static constexpr int MaxReceiveQueueMessages = 4096;
    void Call(std::size_t count=1);
    int  getRecvMsgQueueCount(){return m_iRecvMsgQueueCount;} //获取接收消息队列大小

private:
    static void* ThreadFunc(void *threadData);      //新线程的线程回调函数    
	//char *outMsgRecvQueue();                        //将一个消息出消息队列	，不需要，直接在ThreadFunc()中处理
    void clearMsgRecvQueue();                       //清理接收消息队列

private:
    //定义一个 线程池中的 线程 的结构，以后可能做一些统计之类的 功能扩展，所以引入这么个结构来 代表线程 感觉更方便一些；    
    struct ThreadItem   
    {
        pthread_t   _Handle;                        //线程句柄
        CThreadPool *_pThis;                        //记录线程池的指针	
        std::atomic<bool> ifrunning;

        //构造函数
        ThreadItem(CThreadPool *pthis):_pThis(pthis),ifrunning(false){}                             
        //析构函数
        ~ThreadItem(){}        
    };

private:
    static pthread_mutex_t     m_pthreadMutex;      //线程同步互斥量/也叫线程同步锁
    static pthread_cond_t      m_pthreadCond;       //线程同步条件变量
    static bool                m_shutdown;          //线程退出标志，false不退出，true退出

    int                        m_iThreadNum;        //要创建的线程数量

    //int                        m_iRunningThreadNum; //线程数, 运行中的线程数	
    std::atomic<int>           m_iRunningThreadNum; //线程数, 运行中的线程数，原子操作
    std::atomic<time_t>         m_iLastEmgTime;      // Shared by TCP and Redis continuation producers.
    //time_t                     m_iPrintInfoTime;    //打印信息的一个间隔时间，我准备10秒打印出一些信息供参考和调试
    //time_t                     m_iCurrTime;         //当前时间

    std::vector<ThreadItem *>  m_threadVector;      //线程 容器，容器里就是各个线程了 

    //接收消息队列相关
    struct ReceiveMessage { char *buffer; size_t bytes; uint64_t queuedNs; std::function<void()> continuation; };
    bool Enqueue(ReceiveMessage message);
    CRequestTimings m_timings;
    std::list<ReceiveMessage>  m_MsgRecvQueue;
    size_t m_receiveQueueBytes = 0; // guarded by m_pthreadMutex
	std::atomic<int>           m_iRecvMsgQueueCount;
};

#endif
