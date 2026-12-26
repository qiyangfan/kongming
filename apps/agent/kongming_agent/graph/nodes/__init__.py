"""NL2SQL 图节点子包:按节点拆分,入口经 build.py 装配。

SQL 提示词见 prompts.py；自愈节点会把校验或执行错误传回 generate 供模型修正。
"""

from kongming_agent import deps
from kongming_agent.graph.intent_words import is_knowledge_intent, is_sql_intent
from kongming_agent.graph.nodes.constants import MAX_HISTORY, MAX_RETRY, NO_DATA_ERROR
from kongming_agent.graph.nodes.doc_answer_node import doc_answer
from kongming_agent.graph.nodes.execute_node import execute
from kongming_agent.graph.nodes.generate_prompt import (
    assemble_generate_user_prompt,
    legacy_generate_user_prompt,
)
from kongming_agent.graph.nodes.precheck import validate
from kongming_agent.graph.nodes.retrieve_node import (
    format_schema_hint,
    retrieve,
    schema_hit_payload,
)
from kongming_agent.graph.nodes.routing import route_after_retrieve
from kongming_agent.graph.nodes.selfheal_node import selfheal
from kongming_agent.graph.nodes.sqlgen import (
    clean_sql,
    generate,
    question_of,
)
from kongming_agent.graph.nodes.summarize_node import (
    compute_stats,
    parse_summary_json,
    summarize,
)
from kongming_agent.graph.nodes.understand_node import understand
from kongming_agent.graph.selfheal import selfheal_guidance as _selfheal_guidance
from kongming_agent.graph.state import ValidationResult

__all__ = [
    "MAX_HISTORY",
    "MAX_RETRY",
    "NO_DATA_ERROR",
    "ValidationResult",
    "_selfheal_guidance",
    "assemble_generate_user_prompt",
    "clean_sql",
    "compute_stats",
    "deps",
    "doc_answer",
    "execute",
    "format_schema_hint",
    "generate",
    "is_knowledge_intent",
    "is_sql_intent",
    "legacy_generate_user_prompt",
    "parse_summary_json",
    "question_of",
    "retrieve",
    "route_after_retrieve",
    "schema_hit_payload",
    "selfheal",
    "summarize",
    "understand",
    "validate",
]
