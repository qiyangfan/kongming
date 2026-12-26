"""chat 域值对象:消息元数据、会话摘要状态、建议问题缓存行与图表值对象。

图表候选推荐、统计键中文化、对话产物派生、输出列标签等呈现层纯函数在
presentation.py。"""

from dataclasses import dataclass
from typing import TypedDict


@dataclass(frozen=True)
class MessageMeta:
    """消息质量观测附属字段(可选;流式/同步/报表路径按需携带)。"""

    trace_id: str | None = None  # 轮次质量信号(三表关联键)
    retry_count: int = 0
    resolved_question: str | None = None  # 仅多轮改写实际发生时非空
    prompt_version: str | None = None  # agent prompt 资产指纹
    fallback_type: str | None = None  # 兜底轮分类(闲聊/澄清;仅兜底轮非空)
    stage_trace: list[dict[str, object]] | None = None  # 节点轨迹(流式轮;同步轮 None)


@dataclass(frozen=True)
class SessionSummaryState:
    """会话前情摘要状态:正文、已摘要水位(最后一条消息 id)与 CAS 版本。"""

    summary: str
    watermark: str | None
    revision: int


@dataclass(frozen=True)
class Suggestion:
    """对话冷启动建议问题缓存行:租户+数据源唯一,questions 为
    3-5 条中文自然语言问句。"""

    tenant_id: str
    datasource_key: str
    questions: list[str]


@dataclass(frozen=True)
class ChartSuggestion:
    """存量「默认单图」值对象(由首候选展平而来):type ∈ line/bar/pie/scatter/none;
    x/y 为列名(none 时为空)。落库 chart 键与契约 chart 字段形态不变。"""

    type: str
    x: str | None = None
    y: str | None = None


@dataclass(frozen=True)
class ChartCandidate:
    """图表候选:type ∈ line/bar/pie/scatter;y 为值列(多度量多系列),
    series 为系列维(分组柱/时序多系列),无则 None。"""

    type: str
    x: str | None = None
    y: tuple[str, ...] = ()
    series: str | None = None

    def as_default(self) -> ChartSuggestion:
        """展平为存量「默认单图」值对象(y 取首列;落库/契约 chart 形态不变)。"""
        return ChartSuggestion(self.type, x=self.x, y=self.y[0] if self.y else None)


class Artifact(TypedDict):
    """对话产物:type ∈ sql/chart/document/report;content 主内容;metadata 辅助。"""

    type: str
    content: str
    metadata: dict[str, object]
