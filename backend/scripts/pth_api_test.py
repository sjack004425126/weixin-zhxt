# -*- coding: utf-8 -*-
"""
普通话缴费 —— 接口端到端自测脚本

打的是本地测试实例（默认 http://127.0.0.1:3150），不依赖微信真实环境：
- 短信验证码路径通过直接写 Redis 绕过真实短信发送
- 微信支付下单 / 回调通过打桩验证（只验证单据字段与状态机，不真的调微信）

用法：
    python scripts/pth_api_test.py
    TEST_BASE=http://127.0.0.1:3050 python scripts/pth_api_test.py
"""
import json
import os
import sys
import uuid
from datetime import datetime

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BASE = os.getenv("TEST_BASE", "http://127.0.0.1:3150")

PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} :: {detail}")
        print(f"  ❌ {name}  {detail}")


def api(method, path, **kw):
    url = f"{BASE}{path}"
    kw.setdefault("timeout", 15)
    r = requests.request(method, url, **kw)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {"_raw": r.text[:300]}


def section(title):
    print(f"\n{'=' * 60}\n{title}\n{'=' * 60}")


# ============================================================
# 短信验证码打桩：直接写 Redis
# ============================================================
def seed_sms_code(phone, code="123456"):
    """直接写 Redis 塞验证码（绕过真实短信发送）。

    注意：应用里用的是 redis_manager.get_client()（裸 redis.Redis），
    而 redis_manager 本身只有 set/get/delete，没有 setex。
    """
    from init.redis_manager import redis_manager
    redis_manager.init_redis("development")
    client = redis_manager.get_client()
    client.setex(f"pth:sms:code:{phone}", 300, code)
    return code


def cleanup_orders(phone):
    """清掉某人的测试单，方便重复跑。"""
    from init.database_optimized import db_manager
    from models.putonghua_models import PthPayinfo
    from sqlalchemy import text
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        db.execute(text("DELETE FROM pth_material WHERE pay_id IN "
                        "(SELECT o_id FROM pth_payinfo WHERE o_phone = :p)"),
                   {"p": phone})
        db.execute(text("DELETE FROM pth_payinfo WHERE o_phone = :p"), {"p": phone})
        db.flush()


def main():
    print(f"目标后端: {BASE}")

    # ---------- 1. 身份与收费标准（免认证） ----------
    section("1. GET /pth/identity_options")
    sc, body = api("GET", "/pth/identity_options")
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:200])
    opts = (body.get("data") or {}).get("options") or []
    check("返回 4 个身份", len(opts) == 4, f"got {len(opts)}")
    check("金额单位是分", all(o["amount_fen"] > 0 for o in opts), str(opts)[:200])
    check("other 需材料", any(o["code"] == "other" and o["need_material"] == 1 for o in opts), str(opts))
    check("default_code 存在", (body.get("data") or {}).get("default_code") == "other",
          str((body.get("data") or {}).get("default_code")))

    # ---------- 2. 名单外手机号拒绝发短信 ----------
    section("2. POST /pth/auth/sms/send —— 名单外手机号应被拒")
    sc, body = api("POST", "/pth/auth/sms/send", json={"phone": "13899999999"})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=False（名单外拒绝）", body.get("success") is False, str(body)[:200])
    check("提示含未查询到", "未查询到" in (body.get("msg") or ""), body.get("msg"))

    # ---------- 3. 名单内手机号 + 验证码 → 建 session ----------
    section("3. POST /pth/auth/sms/verify —— 建立 session")
    phone = "13800001111"  # 张三
    cleanup_orders(phone)
    code = seed_sms_code(phone)
    sc, body = api("POST", "/pth/auth/sms/verify",
                   json={"phone": phone, "code": code, "login_code": "fake"})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:300])
    data = body.get("data") or {}
    session = data.get("session_token")
    check("返回 session_token", bool(session), str(data)[:200])
    check("matched=True", data.get("matched") is True, str(data)[:200])
    person = data.get("person") or {}
    check("识别到姓名 张三", person.get("name") == "张三", str(person))
    check("手机号脱敏", person.get("phone_masked") == "138****1111", str(person))
    check("默认身份取 Excel 预填（middle_school）",
          data.get("default_id_type") == "middle_school", str(data.get("default_id_type")))

    headers = {"X-Pth-Session": session or ""}

    # ---------- 4. 家长代缴匹配（phone_backup） ----------
    section("4. 家长代缴：phone_backup 匹配")
    parent_phone = "13900002222"  # 张三的家长手机号
    cleanup_orders(parent_phone)
    seed_sms_code(parent_phone, "654321")
    sc, body = api("POST", "/pth/auth/sms/verify",
                   json={"phone": parent_phone, "code": "654321", "login_code": "fake"})
    check("家长手机号可认证", body.get("success") is True, str(body)[:300])
    check("仍匹配到张三", (body.get("data") or {}).get("person", {}).get("name") == "张三",
          str(body.get("data"))[:200])

    # ---------- 5. 未认证访问受保护接口 ----------
    section("5. 未带 session 访问受保护接口 → 401")
    sc, body = api("GET", "/pth/my/order")
    check("HTTP 401", sc == 401, f"got {sc} body={str(body)[:150]}")

    sc, body = api("GET", "/pth/my/order", headers={"X-Pth-Session": "bogus-token"})
    check("无效 session → 401", sc == 401, f"got {sc}")

    # ---------- 6. 创建缴费单（中学生，不需材料） ----------
    section("6. POST /pth/order/create —— 创建缴费单")
    sc, body = api("POST", "/pth/order/create",
                   headers=headers,
                   json={"id_type": "middle_school", "material_keys": []})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:300])
    d = body.get("data") or {}
    order_no = d.get("order_no")
    check("返回订单号", bool(order_no), str(d)[:200])
    check("订单号格式 PTH+日期(14位)+随机(6位)",
          bool(order_no) and order_no.startswith("PTH") and len(order_no) == 3 + 14 + 6,
          str(order_no))
    check("金额=1500分（中学生）", d.get("amount_fen") == 1500, str(d.get("amount_fen")))
    check("身份中文=中学生", d.get("id_type_label") == "中学生", str(d.get("id_type_label")))

    # ---------- 7. 需材料身份未传材料 → 拒绝 ----------
    section("7. POST /pth/order/create —— other 身份未传材料应被拒")
    sc, body = api("POST", "/pth/order/create",
                   headers=headers,
                   json={"id_type": "other", "material_keys": []})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=False", body.get("success") is False, str(body)[:200])
    check("提示需要上传材料", "材料" in (body.get("msg") or ""), body.get("msg"))

    # ---------- 8. 重复创建 → 复用同一条单（数量不膨胀） ----------
    section("8. 重复创建 → 应复用同一条有效单")
    sc, body = api("POST", "/pth/order/create",
                   headers=headers,
                   json={"id_type": "college", "material_keys": []})
    check("HTTP 200", sc == 200, f"got {sc}")
    d2 = body.get("data") or {}
    check("仍是同一个 order_id 关联（order_no 换新）",
          d2.get("order_no") != order_no, f"{order_no} vs {d2.get('order_no')}")
    check("金额改为 2000分（大中专）", d2.get("amount_fen") == 2000, str(d2.get("amount_fen")))

    # 库内应只有 1 条有效单
    from init.database_optimized import db_manager
    from sqlalchemy import text
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        cnt = db.execute(text(
            "SELECT COUNT(*) FROM pth_payinfo WHERE o_phone=:p AND o_close=0 "
            "AND o_tk_status=0 AND o_delete=0"),
            {"p": phone}).scalar()
    check("库内有效单只有 1 条", cnt == 1, f"got {cnt}")

    # ---------- 9. 我的报名 ----------
    section("9. GET /pth/my/order")
    sc, body = api("GET", "/pth/my/order", headers=headers)
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:200])
    d = body.get("data") or {}
    check("has_order=True", d.get("has_order") is True, str(d)[:200])
    o = d.get("order") or {}
    check("订单状态为未支付", o.get("pay_status") == 0, str(o)[:200])
    check("手机号脱敏展示", o.get("phone_masked") == "138****1111", str(o)[:200])
    check("含历史记录列表", isinstance(d.get("history"), list), str(type(d.get("history"))))

    # ---------- 10. 唯一索引：直接插入第二条有效单应被 DB 拒绝 ----------
    section("10. 过滤唯一索引：第二条有效单应被数据库拒绝")
    dup_rejected = False
    try:
        from init.database_optimized import db_manager
        from models.putonghua_models import PthPayinfo
        from services.putonghua_service import generate_order_no
        db_manager.init_db("development")
        with db_manager.get_db_session() as db:
            row = db.execute(text(
                "SELECT TOP 1 o_id, o_pc, o_person_id FROM pth_payinfo WHERE o_phone=:p"),
                {"p": phone}).fetchone()
            db.add(PthPayinfo(
                o_order_no=generate_order_no(),
                o_pc=row[1], o_person_id=row[2],
                o_money=1500, o_type=5, o_status=0, o_tk_status=0, o_close=0, o_delete=0,
                o_paytype="weixin",
            ))
            db.flush()
    except Exception as e:
        dup_rejected = True
        check("第二条有效单被唯一索引拒绝", True, "")
        print(f"     → {str(e)[:150]}")
    else:
        check("第二条有效单被唯一索引拒绝", False, "居然插入成功了")

    # ---------- 11. 退款后可以重新占用名额 ----------
    section("11. 旧单退款后 → 唯一索引豁免，可新建")
    try:
        from init.database_optimized import db_manager
        from sqlalchemy import text
        db_manager.init_db("development")
        with db_manager.get_db_session() as db:
            db.execute(text(
                "UPDATE pth_payinfo SET o_tk_status=2, o_close=0 "
                "WHERE o_phone=:p AND o_status=0 AND o_tk_status=0"), {"p": phone})
            db.flush()
        sc, body = api("POST", "/pth/order/create", headers=headers,
                       json={"id_type": "middle_school", "material_keys": []})
        check("退款后可再创建新单", body.get("success") is True, str(body)[:300])
    except Exception as e:
        check("退款后可再创建新单", False, str(e)[:200])

    # ---------- 12. 上传材料 ----------
    section("12. POST /pth/material/upload")
    # 造一个 1x1 png
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d4944415478da63fccfc0500f0004850181a0d0a3"
        "0000000049454e44ae426082"
    )
    sc, body = api("POST", "/pth/material/upload", headers=headers,
                   files={"files": ("test.png", png, "image/png")})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:300])
    mats = (body.get("data") or {}).get("materials") or []
    check("返回 1 个材料", len(mats) == 1, str(mats)[:200])
    if mats:
        key = mats[0].get("key") or ""
        check("key 是纯 MinIO key（含 pth/material/ 前缀，不含桶名）",
              key.startswith("pth/material/") and not key.startswith("zhxt/"), key)

        # ---------- 13. 带材料创建 other 身份单 ----------
        section("13. POST /pth/order/create —— other 身份带材料")
        sc, body = api("POST", "/pth/order/create", headers=headers,
                       json={"id_type": "other", "material_keys": [key]})
        check("HTTP 200", sc == 200, f"got {sc}")
        check("success=True", body.get("success") is True, str(body)[:300])
        d = body.get("data") or {}
        check("金额=5000分（其他人员）", d.get("amount_fen") == 5000, str(d.get("amount_fen")))
        check("材料数=1", d.get("material_count") == 1, str(d.get("material_count")))

        # ---------- 14. 我的报名含材料预览 URL ----------
        section("14. GET /pth/my/order —— 含材料预签名 URL")
        sc, body = api("GET", "/pth/my/order", headers=headers)
        check("HTTP 200", sc == 200, f"got {sc}")
        d = body.get("data") or {}
        mm = d.get("materials") or []
        check("返回 1 个材料", len(mm) == 1, str(mm)[:200])
        if mm:
            check("有预签名 URL", bool(mm[0].get("url")), str(mm[0])[:200])
            check("URL 含 X-Amz 签名", "X-Amz" in (mm[0].get("url") or ""),
                  (mm[0].get("url") or "")[:120])

    # ---------- 15. 驳回 → 可重新提交 ----------
    section("15. 驳回后重新提交")
    from init.database_optimized import db_manager
    from sqlalchemy import text
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        db.execute(text(
            "UPDATE pth_payinfo SET o_audit_status=2, o_audit_remark='材料不清晰' "
            "WHERE o_phone=:p"), {"p": phone})
        db.flush()

    sc, body = api("GET", "/pth/my/order", headers=headers)
    d = body.get("data") or {}
    o = d.get("order") or {}
    check("订单显示被驳回", o.get("audit_status") == 2, str(o)[:200])
    check("带驳回原因", o.get("audit_remark") == "材料不清晰", str(o)[:200])
    check("can_resubmit=True", o.get("can_resubmit") is True, str(o)[:200])

    sc, body = api("POST", "/pth/order/resubmit", headers=headers,
                   json={"id_type": "middle_school", "material_keys": []})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True（可重新提交）", body.get("success") is True, str(body)[:300])
    d = body.get("data") or {}
    check("submit_count 累加", d.get("submit_count", 0) >= 2, str(d.get("submit_count")))
    check("审核状态重置为待审核", (d.get("order") or {}).get("audit_status") == 0,
          str(d.get("order"))[:200])

    # ---------- 16. 不是本人申诉 ----------
    section("16. POST /pth/report/not_self")
    sc, body = api("POST", "/pth/report/not_self", headers=headers,
                   json={"reason": "我不是张三，我是张三同学"})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:200])
    check("返回联系电话", bool((body.get("data") or {}).get("service_phone")),
          str(body.get("data")))

    with db_manager.get_db_session() as db:
        rc = db.execute(text("SELECT COUNT(*) FROM pth_report WHERE phone=:p"),
                        {"p": phone}).scalar()
    check("申诉已落库", rc >= 1, f"got {rc}")

    # ---------- 17. 预支付：无 openid 时应报错而不是崩 ----------
    section("17. POST /pth/order/prepay —— 无有效 openid 时的表现")
    cur_order_no = d.get("order_no")
    sc, body = api("POST", "/pth/order/prepay", headers=headers,
                   json={"order_no": cur_order_no, "login_code": "fake-code"})
    check("HTTP 200（不 500）", sc == 200, f"got {sc} body={str(body)[:150]}")
    check("返回结构化失败", body.get("success") is False, str(body)[:250])

    # ---------- 18. 订单号唯一性 ----------
    section("18. 订单号唯一性抽查")
    from init.database_optimized import db_manager
    from services.putonghua_service import generate_order_no, generate_unique_order_no
    db_manager.init_db("development")
    nos = [generate_order_no() for _ in range(2000)]
    check("2000 个随机订单号格式统一",
          all(len(n) == 23 and n.startswith("PTH") for n in nos), nos[0])
    # 6 位随机 = 100 万组合，2000 次抽样期望碰撞约 2 次，属正常生日悖论现象；
    # 真正的兜底是 generate_unique_order_no()（查库重试）+ UQ 唯一索引
    check("2000 次抽样碰撞数 < 20（生日悖论容差）",
          2000 - len(set(nos)) < 20, f"unique={len(set(nos))}")
    with db_manager.get_db_session() as db:
        uniq = generate_unique_order_no(db)
    check("generate_unique_order_no 格式正确",
          len(uniq) == 23 and uniq.startswith("PTH"), uniq)

    # ---------- 19. 手机号归一化 ----------
    section("19. 手机号归一化")
    from services.putonghua_service import normalize_phone, mask_phone
    cases = [
        ("13800001111", "13800001111"),
        ("138 0000 1111", "13800001111"),
        ("138-0000-1111", "13800001111"),
        ("+8613800001111", "13800001111"),
        ("８６１３８００００１１１１", "13800001111"),
        ("13800001111.0", "13800001111"),
    ]
    for raw, want in cases:
        got = normalize_phone(raw)
        check(f"normalize({raw!r}) = {want}", got == want, f"got {got!r}")
    check("mask_phone", mask_phone("13800001111") == "138****1111", mask_phone("13800001111"))

    # ---------- 汇总 ----------
    section(f"汇总：PASS={PASS}  FAIL={FAIL}")
    if FAILURES:
        for f in FAILURES:
            print(f"  - {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
