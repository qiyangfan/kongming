"""文档引用契约与实体图参数(检索/摄取/子查询三方共享的中立单源)。

引用键(source_ref 反解、citation_key 派生)是检索面的对外契约,实体图
上限是三路共享的召回参数;原驻 documents_ingest(上传模块),按变更轴
归位到本模块,避免改引用契约要动「上传」文件。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class EntityGraphLimits:
    """实体图邻居路的上限(随代码固化,不做运行时配置)。"""

    seed_limit: int = 5
    entity_seed_max: int = 8
    # 邻居候选上限:200 与 40 在 NTSB/K8s/默认/multihop 四套题集(1,410 题)上逐字
    # 相同,取 40 降低主路被挤占与邻居查询成本;若某语料出现召回回落,回退到 200
    neighbor_quota: int = 40
    min_coverage: float = 0.3


ENTITY_GRAPH_LIMITS = EntityGraphLimits()
ENTITY_LEXICAL_LIMIT = 20  # 词法兜底实体名上限(防高频词刷爆 join 键集)
ENTITY_MIN_SHARED = 1  # 单个稀有锚点实体(运营商/注册号)即可构成跨文档桥接


def doc_name_from_ref(ref: str) -> str:
    """source_ref → 文档名:按「 §」章节分隔符取首段。

    「 §」是 source_ref 的隐式拼接契约(doc_upload.py 拒绝文档名自带,
    保反解恒可取回原名);取文档名的入口收此处单源。"""
    return ref.split(" §")[0]


def derive_citation_key(*, parent_id: str, doc_name: str) -> str:
    """稳定引用键(确定性派生;纯函数)。

    形态=可读前缀(文档名去扩展名)+ `-` + 定长哈希后缀(父块主键 SHA-256
    前 8 位十六进制)。同一父块任何一次召回派生结果恒定(与命中名次/路数/
    请求次序无关);由主键派生故改名/重切块不改变键(历史引用不腐坏)。
    后缀取 8 位(32bit):4 位(16bit)在 200 父块的文档上碰撞概率约 25%,
    碰撞会让下游按引用键建字典时静默丢证据。
    """
    hasher = hashlib.sha256(parent_id.encode("utf-8")).hexdigest()[:8].upper()
    prefix = re.sub(r"\.[^.]+$", "", doc_name).strip() or "文档"
    return f"{prefix}-{hasher}"
