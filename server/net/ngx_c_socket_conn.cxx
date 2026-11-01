

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>    //uintptr_t
#include <stdarg.h>    //va_start....
#include <unistd.h>    //STDERR_FILENO等
#include <sys/time.h>  //gettimeofday
#include <time.h>      //localtime_r
#include <fcntl.h>     //open
#include <errno.h>     //errno
//#include <sys/socket.h>
#include <sys/ioctl.h> //ioctl
#include <arpa/inet.h>

#include "ngx_c_conf.h"
#include "ngx_macro.h"
#include "ngx_global.h"
#include "ngx_func.h"
#include "ngx_c_socket.h"
#include "ngx_c_memory.h"
#include "ngx_c_lockmutex.h"

//---------------------------------------------------------------
//连接池成员函数
ngx_connection_s::ngx_connection_s()//构造函数
{		
    iCurrsequence = 0;    
    pthread_mutex_init(&logicPorcMutex, NULL); //互斥量初始化
}
ngx_connection_s::~ngx_connection_s()//析构函数
{
    pthread_mutex_destroy(&logicPorcMutex);    //互斥量释放
}
//分配出去一个连接的时候初始化一些内容,原来内容放在 ngx_get_connection()里，现在放在这里
void ngx_connection_s::GetOneToUse()
{
    std::lock_guard<std::recursive_mutex> lock(ioMutex);
    ++iCurrsequence;

    epollToken = 0;
    fd  = -1;                                         //开始先给-1
    curStat = _PKG_HD_INIT;                           //收包状态处于 初始状态，准备接收数据包头【状态机】
    precvbuf = dataHeadInfo;                          //收包我要先收到这里来，因为我要先收包头，所以收数据的buff直接就是dataHeadInfo
    irecvlen = sizeof(COMM_PKG_HEADER);               //这里指定收数据的长度，这里先要求收包头这么长字节的数据
    
    precvMemPointer   = NULL;                         //既然没new内存，那自然指向的内存地址先给NULL
    iThrowsendCount   = 0;                            //原子的
    psendMemPointer   = NULL;                         //发送数据头指针记录
    events            = 0;                            //epoll事件先给0 
    lastPingTime      = time(NULL);                   //上次ping的时间

    FloodkickLastTime = 0;                            //Flood攻击上次收到包的时间
	FloodAttackCount  = 0;	                          //Flood攻击在该时间内收到包的次数统计
    iSendCount        = 0;                            //发送队列中有的数据条目数，若client只发不收，则可能造成此数过大，依据此数做出踢出处理 
}

//回收回来一个连接的时候做一些事
void ngx_connection_s::PutOneToFree()
{
    std::lock_guard<std::recursive_mutex> lock(ioMutex);
    ++iCurrsequence;   
    if(precvMemPointer != NULL)//我们曾经给这个连接分配过接收数据的内存，则要释放内存
    {        
        CMemory::GetInstance()->FreeMemory(precvMemPointer);
        precvMemPointer = NULL;        
    }
    if(psendMemPointer != NULL) //如果发送数据的缓冲区里有内容，则要释放内存
    {
        CMemory::GetInstance()->FreeMemory(psendMemPointer);
        psendMemPointer = NULL;
    }

    iThrowsendCount = 0;                              //设置不设置感觉都行         
}

//---------------------------------------------------------------
//初始化连接池
void CSocekt::initconnection()
{
    lpngx_connection_t p_Conn;
    CMemory *p_memory = CMemory::GetInstance();   

    int ilenconnpool = sizeof(ngx_connection_t);    
    for(int i = 0; i < m_worker_connections; ++i) //先创建这么多个连接，后续不够再增加
    {
        p_Conn = (lpngx_connection_t)p_memory->AllocMemory(ilenconnpool,true); //清理内存 , 因为这里分配内存new char，无法执行构造函数，所以如下：
        //手工调用构造函数，因为AllocMemory里无法调用构造函数
        p_Conn = new(p_Conn) ngx_connection_t();  //定位new【不懂请百度】，释放则显式调用p_Conn->~ngx_connection_t();		
        p_Conn->GetOneToUse();
        m_connectionList.push_back(p_Conn);     //所有链接【不管是否空闲】都放在这个list
        m_freeconnectionList.push_back(p_Conn); //空闲连接会放在这个list
    } //end for
    m_free_connection_n = m_total_connection_n = m_connectionList.size(); //开始这两个列表一样大
    return;
}

//最终回收连接池，释放内存
void CSocekt::clearconnection()
{
    lpngx_connection_t p_Conn;
	CMemory *p_memory = CMemory::GetInstance();
	
	while(!m_connectionList.empty())
	{
		p_Conn = m_connectionList.front();
		m_connectionList.pop_front(); 
        p_Conn->~ngx_connection_t();     //手工调用析构函数
		p_memory->FreeMemory(p_Conn);
	}
}

//从连接池中获取一个空闲连接【当一个客户端连接TCP进入，我希望把这个连接和我的 连接池中的 一个连接【对象】绑到一起，后续 我可以通过这个连接，把这个对象拿到，因为对象里边可以记录各种信息】
lpngx_connection_t CSocekt::ngx_get_connection(int isock)
{
    lpngx_connection_t conn;
    {
        CLock poolLock(&m_connectionMutex);
        if (!m_freeconnectionList.empty())
        {
            conn = m_freeconnectionList.front();
            m_freeconnectionList.pop_front();
            --m_free_connection_n;
        }
        else
        {
            CMemory *memory = CMemory::GetInstance();
            conn = new(memory->AllocMemory(sizeof(ngx_connection_t), true)) ngx_connection_t();
            m_connectionList.push_back(conn);
            ++m_total_connection_n;
        }
    }
    // Remove from the pool before locking it: recycle publishes under connection -> pool.
    std::lock_guard<std::recursive_mutex> ioLock(conn->ioMutex);
    conn->GetOneToUse();
    conn->fd = isock;
    return conn;
}

//归还参数pConn所代表的连接到到连接池中，注意参数类型是lpngx_connection_t
void CSocekt::ngx_free_connection(lpngx_connection_t pConn) 
{
    std::lock_guard<std::recursive_mutex> ioLock(pConn->ioMutex);
    //因为有线程可能要动连接池中连接，所以在合理互斥也是必要的
    CLock lock(&m_connectionMutex);  

    //首先明确一点，连接，所有连接全部都在m_connectionList里；
    pConn->PutOneToFree();

    //扔到空闲连接列表里
    m_freeconnectionList.push_back(pConn);

    //空闲连接数+1
    ++m_free_connection_n;

    return;
}


//将要回收的连接放到一个队列中来，后续有专门的线程会处理这个队列中的连接的回收
//有些连接，我们不希望马上释放，要隔一段时间后再释放以确保服务器的稳定，所以，我们把这种隔一段时间才释放的连接先放到一个队列中来
void CSocekt::inRecyConnectQueue(lpngx_connection_t pConn)
{
    //ngx_log_stderr(0,"哎呀我去");

    //ngx_log_stderr(0,"CSocekt::inRecyConnectQueue()执行，连接入到回收队列中.");

    std::list<lpngx_connection_t>::iterator pos;
    bool iffind = false;
        
    CLock lock(&m_recyconnqueueMutex); //针对连接回收列表的互斥量，因为线程ServerRecyConnectionThread()也有要用到这个回收列表；

    //如下判断防止连接被多次扔到回收站中来
    for(pos = m_recyconnectionList.begin(); pos != m_recyconnectionList.end(); ++pos)
	{
		if((*pos) == pConn)		
		{	
			iffind = true;
			break;			
		}
	}
    if(iffind == true) //找到了，不必再入了
	{
		//我有义务保证这个只入一次嘛
        return;
    }

    pConn->inRecyTime = time(NULL);        //记录回收时间
    ++pConn->iCurrsequence;
    m_recyconnectionList.push_back(pConn); //等待ServerRecyConnectionThread线程自会处理 
    ++m_totol_recyconnection_n;            //待释放连接队列大小+1
    --m_onlineUserCount;                   //连入用户数量-1
    return;
}

//处理连接回收的线程
void* CSocekt::ServerRecyConnectionThread(void* threadData)
{
    auto socket = static_cast<ThreadItem*>(threadData)->_pThis;
    time_t lastBlacklistCleanup = 0;
    while (g_stopEvent == 0)
    {
        usleep(200 * 1000);
        const time_t now = time(nullptr);
        if (now != lastBlacklistCleanup) {
            socket->PruneIpBlacklist(now);
            lastBlacklistCleanup = now;
        }
        std::list<lpngx_connection_t> pending;
        {
            CLock queueLock(&socket->m_recyconnqueueMutex);
            pending.splice(pending.end(), socket->m_recyconnectionList);
        }
        auto pos = pending.begin();
        while (pos != pending.end())
        {
            auto conn = *pos;
            std::lock_guard<std::recursive_mutex> ioLock(conn->ioMutex);
            if (conn->activeJobs != 0 ||
                conn->inRecyTime + socket->m_RecyConnectionWaitTime > now)
            {
                ++pos;
                continue;
            }
            pos = pending.erase(pos);
            --socket->m_totol_recyconnection_n;
            socket->ngx_free_connection(conn);
        }
        {
            CLock queueLock(&socket->m_recyconnqueueMutex);
            socket->m_recyconnectionList.splice(socket->m_recyconnectionList.begin(), pending);
        }
    }
    return nullptr;
}

void CSocekt::ngx_close_connection(lpngx_connection_t pConn)
{
    std::lock_guard<std::recursive_mutex> ioLock(pConn->ioMutex);
    ForgetEpollConnection(pConn);
    if (pConn->fd != -1) close(pConn->fd);
    pConn->fd = -1;
    ngx_free_connection(pConn);
    return;
}
