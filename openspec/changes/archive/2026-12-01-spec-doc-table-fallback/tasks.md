# Tasks

## 1. 规格

- [x] 1.1 nl2sql-agent 规格新增「生成器判无表后的文档回退」要求与场景

## 2. 核对

- [x] 2.1 实现与单测现状核对:`graph/build._after_generate` 的三条路由
  (哨兵无表+文档命中+线索 → doc_answer;无线索 → 失败终态;正常 → validate)在
  `tests/test_graph_topology.py` 已有断言
- [x] 2.2 真实问答复核:三道含「表里/表中」的数据问题(订单表里有多少条记录、
  库存表里一共有多少部影片、支付表中的记录总数)均正常出 SQL,未误转文档回答
