# -*- coding: utf-8 -*-
"""自测：微信回调 update_order_status('pth_payinfo') 写回 o_trade_no。

用 detached 的假对象，避免 update_order_status 内部 db.commit() 污染真实数据。
"""
import asyncio
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from controllers.wx_pay_callback import update_order_status
from models.putonghua_models import PthPayinfo
from services.putonghua_service import parse_wechat_paytime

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


class FakeQuery:
    def __init__(self, obj):
        self.obj = obj
    def filter_by(self, **kw):
        return self
    def first(self):
        return self.obj


class FakeDB:
    """update_order_status 只用到 query / commit / rollback。"""
    def __init__(self, obj):
        self.obj = obj
        self.commits = 0
    def query(self, model):
        return FakeQuery(self.obj)
    def commit(self):
        self.commits += 1
    def flush(self):
        pass
    def rollback(self):
        pass


def main():
    # 构造一个未关联 session 的 PthPayinfo 实例（不会被 commit 写库）
    order = PthPayinfo(
        o_order_no="FAKE_TEST_ORDER_NO",
        o_status=0,
        o_trade_no=None,
        o_paytime=None,
    )
    db = FakeDB(order)

    ok = asyncio.run(update_order_status(
        db, 'pth_payinfo', 'FAKE_TEST_ORDER_NO',
        'TRADENO_FROM_CALLBACK_001', '2026-11-30T18:05:00+08:00'))
    check("update_order_status 返回成功", ok is True)
    check("o_status=1", order.o_status == 1)
    check("o_trade_no 写回", order.o_trade_no == 'TRADENO_FROM_CALLBACK_001',
          repr(order.o_trade_no))
    t = parse_wechat_paytime(order.o_paytime)
    check("o_paytime 是 datetime", isinstance(order.o_paytime, datetime),
          repr(order.o_paytime))

    ok2 = asyncio.run(update_order_status(
        db, 'pth_payinfo', 'FAKE_TEST_ORDER_NO',
        'TRADENO_FROM_CALLBACK_002', '2026-11-30T18:06:00+08:00'))
    check("重复回调返回成功（跳过）", ok2 is True)
    check("重复回调不改交易号", order.o_trade_no == 'TRADENO_FROM_CALLBACK_001')

    # 已支付但缺交易号 → 仍应补齐
    order2 = PthPayinfo(o_order_no="FAKE_LEGACY_ORDER", o_status=1, o_trade_no=None)
    db2 = FakeDB(order2)
    ok3 = asyncio.run(update_order_status(
        db2, 'pth_payinfo', 'FAKE_LEGACY_ORDER',
        'TRADENO_BACKFILL', '2026-11-30T18:07:00+08:00'))
    check("已支付缺交易号也能补齐", ok3 is True and order2.o_trade_no == 'TRADENO_BACKFILL')

    # 不支持的表名
    ok4 = asyncio.run(update_order_status(
        db, 'unknown_table', 'FAKE_TEST_ORDER_NO', 'X', ''))
    check("未知表名返回失败", ok4 is False)

    print(f"\n结果: {PASS} passed, {FAIL} failed（未连接真实数据库）")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
