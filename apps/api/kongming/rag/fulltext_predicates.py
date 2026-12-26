"""全文检索两轮匹配谓词单源:「AND 全词先行、内容词兜底」习语唯一定义。

table_descriptions 与 document_chunks 两路检索的谓词 SQL 逐字同构
(仅目标表不同,由调用方 SELECT 主体自带);配置名为白名单校验后的
ts_config(标识符无法绑定参数),其余查询值全部绑定参数。"""

AND_PREDICATE = "AND tsv @@ plainto_tsquery('{ts}', :q)"

OR_PREDICATE = (
    "AND EXISTS (SELECT 1 FROM"
    " unnest(tsvector_to_array(to_tsvector('{ts}', :q))) AS tok"
    " WHERE length(tok) >= 2"
    "   AND tsv @@ plainto_tsquery('{ts}', tok))"
)


def and_predicate(ts_config: str) -> str:
    """AND 轮谓词:全部词条命中。"""
    return AND_PREDICATE.format(ts=ts_config)


def or_predicate(ts_config: str) -> str:
    """内容词兜底轮谓词:任一词条(length >= 2,滤单字虚词)命中;
    外部文本不进 to_tsquery 语法位。"""
    return OR_PREDICATE.format(ts=ts_config)
