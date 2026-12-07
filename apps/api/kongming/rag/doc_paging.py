"""文档列表端点的单页上限与截断告警(与仓储层不限量读取分开)。"""

import logging
from collections.abc import Sequence

log = logging.getLogger(__name__)

# 响应体积随文档数/块数线性膨胀,端点须有界;内部召回与回填脚本走仓储层不限量读取
DOC_LIST_MAX_LIMIT = 1000
DOC_CHUNK_LIST_MAX_LIMIT = 2000


def trim_page[T](rows: Sequence[T], limit: int, *, what: str) -> list[T]:
    """多取的一行判是否有下一页:超限截断并告警(不静默少给)。"""
    if len(rows) > limit:
        log.warning("%s超出单页上限(limit=%d),已截断", what, limit)
        return list(rows[:limit])
    return list(rows)
