# -*- coding: utf-8 -*-
"""自测：未支付缴费单按最新 pth_fee_config 同步金额。

不依赖 HTTP 服务重启，直接调用 service 层函数，用事务回滚保证不污染数据。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from init.database_optimized import db_manager
from models.putonghua_models import PthBatch, PthFeeConfig, PthPayinfo, PthPerson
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
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        pass  # 让上下文管理器完成初始化
    db = db_manager.get_session()
    try:
        options = pth.get_fee_options(db)
        other = next((o for o in options if o["code"] == "other"), None)
        print("当前费用配置:", [(o["label"], o["amount_yuan"]) for o in options])
        check("费用配置读到 other 项", other is not None)
        check("其他人员金额为最新配置", other and other["amount_fen"] == 100,
              f"amount_fen={other and other['amount_fen']}")

        # 找一条未支付的测试单
        orders = (db.query(PthPayinfo)
                  .filter(PthPayinfo.o_status == 0,
                          PthPayinfo.o_delete == 0,
                          PthPayinfo.o_tk_status == 0,
                          PthPayinfo.o_id_type == "other")
                  .order_by(PthPayinfo.o_id.desc())
                  .limit(10).all())
        print(f"未支付的 other 订单数: {len(orders)}")

        # 人为制造一条过期金额的未支付单（事务会回滚，不污染数据）
        unpaid = (db.query(PthPayinfo)
                  .filter(PthPayinfo.o_status == 0,
                          PthPayinfo.o_delete == 0,
                          PthPayinfo.o_tk_status == 0,
                          PthPayinfo.o_id_type == "other")
                  .order_by(PthPayinfo.o_id.desc()).first())
        if unpaid:
            before = unpaid.o_money
            unpaid.o_money = 9999  # 模拟旧价
            db.flush()
            changed = pth.sync_unpaid_order_amount(db, unpaid)
            after = unpaid.o_money
            check("未支付单金额被同步", changed and after == other["amount_fen"],
                  f"9999 -> {after}")
        else:
            print("  [SKIP] 没有未支付的 other 单")

        # 构造一个假的已支付单对象，验证不会被改动
        class FakePaid:
            o_status = 1
            o_tk_status = 0
            o_close = 0
            o_delete = 0
            o_id_type = "other"
            o_money = 9999
            o_id_type_label = "其他人员"
            o_order_no = "FAKE"
        fake = FakePaid()
        changed = pth.sync_unpaid_order_amount(db, fake)  # type: ignore
        check("已支付单不被同步", changed is False and fake.o_money == 9999)

        # 事务回滚，不污染真实数据
        db.rollback()
        print(f"\n结果: {PASS} passed, {FAIL} failed（已回滚，未修改数据库）")
        return 0 if FAIL == 0 else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
