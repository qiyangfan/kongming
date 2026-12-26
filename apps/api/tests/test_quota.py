"""配额判定纯函数回归:阈值边界、超限维度与 0=不限。"""

from kongming.quota import check_quota


def test_check_quota_matrix() -> None:
    assert check_quota(used=50, limit=100, warn_pct=80, dimension="TOKENS").allowed is True
    assert check_quota(used=80, limit=100, warn_pct=80, dimension="TOKENS").warn is True
    verdict = check_quota(used=100, limit=100, warn_pct=80, dimension="CALLS")
    assert verdict.allowed is False and verdict.dimension == "CALLS"
    unlimited = check_quota(used=999999, limit=0, warn_pct=80, dimension="COST")
    assert unlimited.allowed is True and unlimited.warn is False
