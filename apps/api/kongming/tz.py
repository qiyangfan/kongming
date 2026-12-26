"""全仓唯一时区常量:Asia/Shanghai(固定 +08:00,无 DST)。

billing 日的窗口起点、trigger cron/邮件轮询取「现在」都用这一个钟,
禁止各模块自建 `dt.timezone(dt.timedelta(hours=8))`。
"""

import datetime as dt

ASIA_SHANGHAI = dt.timezone(dt.timedelta(hours=8))
