# -*- coding: utf-8 -*-
"""自测：微信支付结果写回（o_status / o_trade_no / o_paytime）。

用事务回滚，不污染真实数据。
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from init.database_optimized import db_manager
from models.putonghua_models import PthPayinfo
from services import putonghua_service as pth

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def main():
    print("== 微信时间解析 ==")
    t = pth.parse_wechat_paytime("2026-11-30T18:01:02+08:00")
    check("ISO+时区 解析为 datetime", isinstance(t, datetime) and t.year == 2026
          and t.hour == 18, repr(t))
    check("无时区也可解析",
          isinstance(pth.parse_wechat_paytime("2026-11-30 18:01:02"), datetime))
    check("空值返回 None", pth.parse_wechat_paytime("") is None)
    check("非法值返回 None", pth.parse_wechat_paytime("not-a-time") is None)

    print("\n== mark_order_paid 写回 ==")
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        order = (db.query(PthPayinfo)
                 .filter(PthPayinfo.o_delete == 0)
                 .order_by(PthPayinfo.o_id.desc()).first())
        if not order:
            print("没有订单，跳过")
            return 0
        old_status = order.o_status
        old_trade = order.o_trade_no
        old_paytime = order.o_paytime
        print(f"订单 {order.o_order_no}: status={old_status} trade_no={old_trade!r}")

        changed = pth.mark_order_paid(db, order, "TESTTRADENO123",
                                      "2026-11-30T18:01:02+08:00")
        check("发生变更", changed is True)
        check("o_status=1", order.o_status == 1)
        check("o_trade_no 写回", order.o_trade_no == "TESTTRADENO123")
        check("o_paytime 是 datetime", isinstance(order.o_paytime, datetime),
              repr(order.o_paytime))

        changed2 = pth.mark_order_paid(db, order, "TESTTRADENO123",
                                       "2026-11-30T18:01:02+08:00")
        check("重复调用幂等（不变更）", changed2 is False)

        db.rollback()
        print("（已回滚，未修改数据库）")

    print(f"\n结果: {PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
