"""聊天轮崩溃收尾:启动扫描悬空 RUNNING 轮并落 FAILED 应答(design D4)。"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from kongming.chat.replay import ReplayStore
from kongming.chat.repository import SqlTurnStateStore
from kongming.chat.turn_settle import settle_claimed_turn

log = logging.getLogger(__name__)


async def settle_dangling_turns(
    session: AsyncSession, *, replay: ReplayStore | None = None, limit: int = 100
) -> int:
    """分批认领扫描起点前已存在的悬空轮并收尾(全部处理完才返回)。

    认领先于收尾提交:多实例并发启动恰一实例认领成功;崩溃在收尾中途时该轮
    已非 RUNNING,下次扫描不再碰(「轮 FAILED 而应答行缺失」为登记边界,
    展示层按问句无应答渲染)。返回认领条数(无悬空轮=0,重复执行幂等)。
    """
    turns = SqlTurnStateStore(session)
    total_claimed = 0
    # 只认领扫描开始前已存在的行:分批续扫不得误伤扫描期间新发起的活跃轮。
    # 用数据库时钟取起点,避免应用与 DB 时钟偏差把刚写入的行排除在认领之外
    cutoff = (await session.execute(text("SELECT now()"))).scalar_one()
    while True:
        claimed = await turns.claim_dangling_turns(limit=limit, created_before=cutoff)
        if not claimed:
            break
        await session.commit()  # 认领先落地:其他实例此后看不到 RUNNING 行
        total_claimed += len(claimed)
        for row in claimed:
            await settle_claimed_turn(session, row=row, replay=replay)
    if total_claimed:
        log.warning("聊天悬空轮启动收尾:认领 %d 条", total_claimed)
    return total_claimed
