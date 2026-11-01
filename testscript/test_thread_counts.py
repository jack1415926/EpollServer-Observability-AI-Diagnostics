"""Thread configuration must affect the private server, preserve load and label stages correctly."""
import unittest
from collections import Counter

import benchmark_monitor_overhead as benchmark


class ThreadCountTests(unittest.TestCase):
    def test_private_configuration_changes_only_business_threads(self):
        source='ProcMsgRecvWorkThreadCount = 999\nMysqlPassword = retained-secret\n'
        baseline=benchmark.configure(source,18080,'full',True)
        for n in (8,16,32):
            candidate=benchmark.configure(source,18080,'full',True,n)
            self.assertEqual(candidate,baseline.replace('ProcMsgRecvWorkThreadCount = 120',f'ProcMsgRecvWorkThreadCount = {n}'))
            self.assertEqual(candidate.count('ProcMsgRecvWorkThreadCount = '),1)
        with self.assertRaises(ValueError):benchmark.configure(source,18080,'full',True,0)

    def test_screen_has_every_condition_once_and_formal_three_times(self):
        screen=benchmark.thread_comparison_order([120,8,16,32],True)
        self.assertEqual(screen,[(120,False),(8,False),(16,False),(32,False),
                                 (32,True),(16,True),(8,True),(120,True)])
        formal=benchmark.thread_comparison_order([120,8])
        self.assertEqual(Counter(formal),Counter({(n,flag):3 for n in (120,8) for flag in (False,True)}))
        common=benchmark.thread_comparison_order([120,8,64])
        self.assertEqual(len(common),18)
        self.assertEqual(Counter(common),Counter({(n,flag):3 for n in (120,8,64) for flag in (False,True)}))
        for counts in ([120],[120,120],[120,0],[120,-8],[120,8,16,32]):
            with self.subTest(counts=counts),self.assertRaises(ValueError):benchmark.thread_comparison_order(counts)

    def test_screen_cannot_pass_default_formal_summary(self):
        labels=('threads_120','threads_8','threads_16','threads_32')
        runs=[{'optimization':label,'redis_rate_limit_enabled':flag,'successful':1000000,
               'failed':0,'not_attempted':0,'qps':100 if label==labels[0] else 120,'latency_ms':{'p95':5}}
              for label in labels for flag in (False,True)]
        screen=benchmark.summarize_optimization(runs,labels,1,1000000)
        for label in labels[1:]:self.assertAlmostEqual(screen[label+'_vs_threads_120']['redis_on']['qps_change_percent'],20)
        with self.assertRaises(ValueError):benchmark.summarize_optimization(runs,labels)
        runs[0]['failed']=1
        with self.assertRaises(ValueError):benchmark.summarize_optimization(runs,labels,1,1000000)
