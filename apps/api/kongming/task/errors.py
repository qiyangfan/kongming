"""task 域用例异常(用例层与协作账本共引,避免循环 import)。

映射器统一把用例异常转为 HTTP:TaskNotFound→404、TaskConflict(含非法迁移)→409、
TopologyBotNotFound→422。非法迁移的审计事件由用例层在抛出前自行提交。
"""


class TaskNotFound(Exception):
    """不存在/越权(404 同形)。"""


class TaskConflict(Exception):
    """状态/版本冲突(409)。"""


class TaskInvalidTransition(TaskConflict):
    """非法状态迁移(白名单拒绝;审计事件由用例层抛出前提交)。"""


class TopologyBotNotFound(Exception):
    """协作拓扑声明的 Bot 不存在/停用/创建者不可用(422 同族,非归属 404)。"""
