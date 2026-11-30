# -*- coding: utf-8 -*-
"""端到端验证：认证后 /pth/my/order 返回同步后的最新金额。

用 Redis 直接写 session（绕过微信登录），不改数据库。
"""
import json
import os
import sys
import uuid

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from init.database_optimized import db_manager
from init.redis_manager import redis_manager
from models.putonghua_models import PthPayinfo
from services.putonghua_service import SESSION_KEY_PREFIX, SESSION_TTL_SECONDS

BASE = os.getenv("TEST_BASE", "http://127.0.0.1:3050")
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
    redis_manager.init_redis("development")
    client = redis_manager.get_client()

    # 找一条未支付的 other 单
    with db_manager.get_db_session() as db:
        o = (db.query(PthPayinfo)
             .filter(PthPayinfo.o_status == 0,
                     PthPayinfo.o_delete == 0,
                     PthPayinfo.o_tk_status == 0,
                     PthPayinfo.o_id_type == "other")
             .order_by(PthPayinfo.o_id.desc()).first())
        if not o:
            print("没有未支付的 other 单，跳过")
            return 0
        info = {
            "order_no": o.o_order_no,
            "batch_id": o.o_pc,
            "person_id": o.o_person_id,
            "o_money_before": o.o_money,
            "phone": o.o_phone or "",
        }
    print("测试单:", json.dumps(info, ensure_ascii=False))

    token = uuid.uuid4().hex
    session = {
        "o_pc": info["batch_id"],
        "person_id": info["person_id"],
        "phone": info["phone"],
        "openid": "",
    }
    client.setex(SESSION_KEY_PREFIX + token, SESSION_TTL_SECONDS, json.dumps(session))

    try:
        r = requests.get(f"{BASE}/pth/my/order",
                         headers={"X-Pth-Session": token}, timeout=15)
        print("HTTP", r.status_code)
        d = r.json()
        check("接口成功", d.get("success") is True, d.get("msg"))
        order = (d.get("data") or {}).get("order")
        check("返回订单", order is not None)
        if order:
            print("  订单金额:", order.get("amount_yuan"), "元 /", order.get("amount_fen"), "分")
            check("金额为最新配置 1 元", order.get("amount_fen") == 100,
                  str(order.get("amount_fen")))
            check("身份标签一致", order.get("id_type_label") == "其他人员")

        # 数据库已被同步（调用真实接口会 commit）
        with db_manager.get_db_session() as db:
            db.expire_all()
            after = db.query(PthPayinfo).filter(
                PthPayinfo.o_order_no == info["order_no"]).first()
            print("  数据库金额:", after.o_money if after else None, "分")
            check("DB 中金额已更新为 100 分", after and after.o_money == 100)
        print(f"\n结果: {PASS} passed, {FAIL} failed")
        return 0 if FAIL == 0 else 1
    finally:
        client.delete(SESSION_KEY_PREFIX + token)


if __name__ == "__main__":
    sys.exit(main())
