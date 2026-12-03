# -*- coding: utf-8 -*-
"""
普通话缴费 —— 接口端到端自测脚本

打的是本地实例（默认 http://127.0.0.1:3150），不依赖微信真实环境：
- 短信验证码路径通过直接写 Redis 绕过真实短信发送
- 微信支付下单 / 回调通过打桩验证（只验证单据字段与状态机，不真的调微信）

2026.12.03 流程变更：
- 身份与金额由**后端按名单判定**（pth_person.id_type + pth_fee_config），
  前端不再提交 id_type，也不再上传认证材料
- 取消「材料审核 / 驳回重提」流程，改为「信息有误 → 电话联系学校」
- 到校测试时间取 pth_person.arrive_time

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


def find_person_by_phone(phone):
    """查名单里的人，返回 (id, name, id_type, arrive_time, occupation)。"""
    from init.database_optimized import db_manager
    from models.putonghua_models import PthPerson
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        p = db.query(PthPerson).filter(PthPerson.phone == phone).first()
        if not p:
            return None
        return {
            "id": p.id,
            "name": p.name,
            "id_type": p.id_type,
            "arrive_time": p.arrive_time,
            "occupation": p.occupation,
        }


def fee_of(code):
    """按身份编码取收费标准（amount_fen）。"""
    from init.database_optimized import db_manager
    from models.putonghua_models import PthFeeConfig
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        f = db.query(PthFeeConfig).filter(PthFeeConfig.code == code).first()
        return f.amount_fen if f else 0


def service_teacher():
    """取 pth_teacher 里启用的普通话考试联系人（期望值）。"""
    from init.database_optimized import db_manager
    from models.putonghua_models import PthTeacher
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        t = (db.query(PthTeacher)
             .filter(PthTeacher.biz_type == "teacher_exam",
                     PthTeacher.is_active == 1)
             .order_by(PthTeacher.sort_order.asc(), PthTeacher.id.asc())
             .first())
        if not t:
            return None
        return {"name": t.name, "phone": t.phone}


def main():
    print(f"目标后端: {BASE}")

    # ---------- 0. 找测试对象（按名单里真实存在的人） ----------
    section("0. 准备测试数据（从当前批次名单里取一个已判身份的人）")
    from init.database_optimized import db_manager
    from models.putonghua_models import PthBatch, PthPerson
    db_manager.init_db("development")
    with db_manager.get_db_session() as db:
        batch = db.query(PthBatch).filter(PthBatch.status == 1).first()
        if not batch:
            print("  ⚠️ 没有启用批次，测试无法进行")
            return 1
        person = (db.query(PthPerson)
                  .filter(PthPerson.id_type.isnot(None))
                  .filter(PthPerson.phone.isnot(None))
                  .first())
        if not person:
            print("  ⚠️ 名单里没有带身份的��，测试无法进行")
            return 1
        phone = person.phone
        expect_code = person.id_type
        expect_name = person.name
        expect_arrive = person.arrive_time or ""
    print(f"  测试对象: {expect_name} / {phone} / 名单身份={expect_code} / 到校时间={expect_arrive}")
    cleanup_orders(phone)
    expect_fen = fee_of(expect_code)

    # ---------- 1. 身份与收费标准（免认证） ----------
    section("1. GET /pth/identity_options")
    sc, body = api("GET", "/pth/identity_options")
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:200])
    opts = (body.get("data") or {}).get("options") or []
    check("返回 4 个身份", len(opts) == 4, f"got {len(opts)}")
    check("金额单位是分", all(o["amount_fen"] > 0 for o in opts), str(opts)[:200])
    check("default_code 存在", (body.get("data") or {}).get("default_code") == "other",
          str((body.get("data") or {}).get("default_code")))

    # ---------- 1.5 联系老师（免认证，取自 pth_teacher） ----------
    section("1.5 GET /pth/service_teacher —— 联系老师信息（免认证）")
    want_teacher = service_teacher()
    sc, body = api("GET", "/pth/service_teacher")
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:200])
    td = body.get("data") or {}
    check("返回姓名", bool(td.get("name")), str(td))
    check("返回电话", bool(td.get("phone")), str(td))
    if want_teacher:
        check(f"姓名 = pth_teacher 里的 {want_teacher['name']}",
              td.get("name") == want_teacher["name"],
              f"{td.get('name')} != {want_teacher['name']}")
        check(f"电话 = pth_teacher 里的 {want_teacher['phone']}",
              td.get("phone") == want_teacher["phone"],
              f"{td.get('phone')} != {want_teacher['phone']}")
    else:
        print("  [SKIP] pth_teacher 里没有启用的 teacher_exam 记录")

    # ---------- 2. 名单外手机号拒绝发短信 ----------
    section("2. POST /pth/auth/sms/send —— 名单外手机号应被拒")
    sc, body = api("POST", "/pth/auth/sms/send", json={"phone": "13899999999"})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=False（名单外拒绝）", body.get("success") is False, str(body)[:200])
    check("提示含未查询到", "未查询到" in (body.get("msg") or ""), body.get("msg"))
    if want_teacher:
        check("提示里的电话 = pth_teacher 里的电话（不是硬编码）",
              want_teacher["phone"] in (body.get("msg") or ""), body.get("msg"))

    # ---------- 3. 名单内手机号 + 验证码 → 建 session ----------
    section("3. POST /pth/auth/sms/verify —— 建立 session")
    code = seed_sms_code(phone)
    sc, body = api("POST", "/pth/auth/sms/verify",
                   json={"phone": phone, "code": code, "login_code": "fake"})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:300])
    data = body.get("data") or {}
    session = data.get("session_token")
    check("返回 session_token", bool(session), str(data)[:200])
    check("matched=True", data.get("matched") is True, str(data)[:200])
    person_data = data.get("person") or {}
    check(f"识别到姓名 {expect_name}", person_data.get("name") == expect_name, str(person_data))
    check("手机号脱敏", "****" in (person_data.get("phone_masked") or ""),
          str(person_data.get("phone_masked")))
    check("返回到校时间", person_data.get("arrive_time") == expect_arrive,
          f"{person_data.get('arrive_time')} != {expect_arrive}")

    # ---- 2026.12.03：身份与费用由后端按名单判定 ----
    fee = data.get("fee") or {}
    check("返回 fee（后端判定）", bool(fee), str(data)[:200])
    check(f"fee.code = 名单身份 {expect_code}", fee.get("code") == expect_code, str(fee))
    check("fee.amount_fen = 收费标准", fee.get("amount_fen") == expect_fen,
          f"{fee.get('amount_fen')} != {expect_fen}")
    if want_teacher:
        check("返回联系电话 = pth_teacher 里的电话",
              data.get("service_phone") == want_teacher["phone"],
              str(data.get("service_phone")))
        check("返回联系人 = pth_teacher 里的姓名",
              data.get("service_phone_name") == want_teacher["name"],
              str(data.get("service_phone_name")))
    check("不再返回 default_id_type（用户不可选）", "default_id_type" not in data, str(data)[:200])

    headers = {"X-Pth-Session": session or ""}

    # ---------- 4. 家长代缴匹配（phone_backup） ----------
    section("4. 家长代缴：phone_backup 匹配")
    with db_manager.get_db_session() as db:
        p = db.query(PthPerson).filter(PthPerson.phone == phone).first()
        backup = p.phone_backup if p else None
    if backup:
        cleanup_orders(backup)
        seed_sms_code(backup, "654321")
        sc, body = api("POST", "/pth/auth/sms/verify",
                       json={"phone": backup, "code": "654321", "login_code": "fake"})
        check("家长手机号可认证", body.get("success") is True, str(body)[:300])
        check(f"仍匹配到 {expect_name}",
              (body.get("data") or {}).get("person", {}).get("name") == expect_name,
              str(body.get("data"))[:200])
    else:
        print("  [SKIP] 该考生没有备用手机号")

    # ---------- 5. 未认证访问受保护接口 ----------
    section("5. 未带 session 访问受保护接口 → 401")
    sc, body = api("GET", "/pth/my/order")
    check("HTTP 401", sc == 401, f"got {sc} body={str(body)[:150]}")

    sc, body = api("GET", "/pth/my/order", headers={"X-Pth-Session": "bogus-token"})
    check("无效 session → 401", sc == 401, f"got {sc}")

    # ---------- 6. 创建缴费单：身份/金额由后端判定 ----------
    section("6. POST /pth/order/create —— 身份与金额由后端按名单判定")
    sc, body = api("POST", "/pth/order/create", headers=headers, json={})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:300])
    d = body.get("data") or {}
    order_no = d.get("order_no")
    check("返回订单号", bool(order_no), str(d)[:200])
    check("订单号格式 PTH+日期(14位)+随机(6位)",
          bool(order_no) and order_no.startswith("PTH") and len(order_no) == 3 + 14 + 6,
          str(order_no))
    check(f"金额 = {expect_fen} 分（按名单身份）", d.get("amount_fen") == expect_fen,
          f"{d.get('amount_fen')} != {expect_fen}")
    check("身份编码 = 名单身份", d.get("id_type") == expect_code, str(d.get("id_type")))
    check("不需要材料（material_count=0）", d.get("order", {}).get("material_count") == 0,
          str(d.get("order"))[:200])

    # 前端传了 id_type 也应被忽略（后端以名单为准）
    sc, body = api("POST", "/pth/order/create", headers=headers,
                   json={"id_type": "other", "material_keys": []})
    d2 = body.get("data") or {}
    check("前端传 id_type 被忽略（仍按名单身份）",
          d2.get("id_type") == expect_code, str(d2.get("id_type")))
    check("前端传 id_type 不改金额",
          d2.get("amount_fen") == expect_fen, str(d2.get("amount_fen")))

    # 库内应只有 1 条有效单
    from sqlalchemy import text
    with db_manager.get_db_session() as db:
        cnt = db.execute(text(
            "SELECT COUNT(*) FROM pth_payinfo WHERE o_phone=:p AND o_close=0 "
            "AND o_tk_status=0 AND o_delete=0"),
            {"p": phone}).scalar()
    check("库内有效单只有 1 条", cnt == 1, f"got {cnt}")

    # ---------- 7. 我的报名 ----------
    section("7. GET /pth/my/order")
    sc, body = api("GET", "/pth/my/order", headers=headers)
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:200])
    d = body.get("data") or {}
    check("has_order=True", d.get("has_order") is True, str(d)[:200])
    o = d.get("order") or {}
    check("订单状态为未支付", o.get("pay_status") == 0, str(o)[:200])
    check("手机号脱敏展示", "****" in (o.get("phone_masked") or ""), str(o)[:200])
    check("含历史记录列表", isinstance(d.get("history"), list), str(type(d.get("history"))))
    check("返回 fee", bool(d.get("fee")), str(d)[:200])
    check("返回到校测试时间", d.get("arrive_time") == expect_arrive,
          f"{d.get('arrive_time')} != {expect_arrive}")
    if want_teacher:
        check("返回联系电话 = pth_teacher 里的电话",
              d.get("service_phone") == want_teacher["phone"],
              str(d.get("service_phone")))
    check("person 含到校时间", (d.get("person") or {}).get("arrive_time") == expect_arrive,
          str(d.get("person"))[:200])

    # ---------- 8. 唯一索引：直接插入第二条有效单应被 DB 拒绝 ----------
    section("8. 过滤唯一索引：第二条有效单应被数据库拒绝")
    dup_rejected = False
    try:
        from models.putonghua_models import PthPayinfo
        from services.putonghua_service import generate_order_no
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

    # ---------- 9. 退款后可再占用名额 ----------
    section("9. 旧单退款后 → 唯一索引豁免，可新建")
    try:
        with db_manager.get_db_session() as db:
            db.execute(text(
                "UPDATE pth_payinfo SET o_tk_status=2, o_close=0 "
                "WHERE o_phone=:p AND o_status=0 AND o_tk_status=0"), {"p": phone})
            db.flush()
        sc, body = api("POST", "/pth/order/create", headers=headers, json={})
        check("退款后可再创建新单", body.get("success") is True, str(body)[:300])
    except Exception as e:
        check("退款后可再创建新单", False, str(e)[:200])

    # ---------- 10. 重新缴费（resubmit）：仅退款场景可用 ----------
    section("10. POST /pth/order/resubmit —— 退款后重新生成缴费单")
    sc, body = api("POST", "/pth/order/resubmit", headers=headers, json={})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:300])
    d = body.get("data") or {}
    check("submit_count 累加", d.get("submit_count", 0) >= 2, str(d.get("submit_count")))
    check("金额仍按名单身份", d.get("amount_fen") == expect_fen, str(d.get("amount_fen")))

    # ---------- 11. 不是本人 → 返回联系老师 ----------
    section("11. POST /pth/report/not_self")
    sc, body = api("POST", "/pth/report/not_self", headers=headers,
                   json={"reason": "名单信息与本人不符"})
    check("HTTP 200", sc == 200, f"got {sc}")
    check("success=True", body.get("success") is True, str(body)[:200])
    if want_teacher:
        check("返回联系电话 = pth_teacher 里的电话",
              (body.get("data") or {}).get("service_phone") == want_teacher["phone"],
              str(body.get("data")))
        check("返回联系人 = pth_teacher 里的姓名",
              (body.get("data") or {}).get("service_name") == want_teacher["name"],
              str(body.get("data")))

    # ---------- 11.5 退款历史对用户不可见 ----------
    section("11.5 退款单不进 history（只展示缴费成功且未退款的记录）")
    # 造一张「已缴 + 已退款」的单（唯一索引 UX_pth_payinfo_pc_person 对退款单豁免）
    try:
        with db_manager.get_db_session() as db:
            # 先把已有单改成「已缴 + 已退款」腾出索引位
            db.execute(text(
                "UPDATE pth_payinfo SET o_status=1, o_tk_status=2, o_close=0, o_delete=0 "
                "WHERE o_phone=:p"), {"p": phone})
            # 再插一张「已缴 + 未退款」的新单（占索引位）
            db.execute(text(
                "INSERT INTO pth_payinfo (o_order_no,o_money,o_paytype,o_type,o_status,"
                "o_tk_status,o_close,o_delete,o_addtime,o_pc,o_person_id,o_name,o_phone,"
                "o_id_type,o_id_type_label,o_submit_count,o_material_count,o_audit_status) "
                "SELECT 'PTHPAID_B',1000,'weixin',1,1,0,0,0,GETDATE(),o_pc,o_person_id,"
                "o_name,o_phone,o_id_type,o_id_type_label,1,0,1 "
                "FROM pth_payinfo WHERE o_phone=:p AND o_id=(SELECT MIN(o_id) FROM pth_payinfo WHERE o_phone=:p)"),
                {"p": phone})
            db.flush()
        sc, body = api("GET", "/pth/my/order", headers=headers)
        d = body.get("data") or {}
        hist = d.get("history") or []
        check("success=True", body.get("success") is True, str(body)[:200])
        check("history 不含已退款的单",
              not any((h.get("refund_status") or 0) > 0 for h in hist),
              str([(h.get("order_no"), h.get("refund_status")) for h in hist]))
        check("history 里都是缴费成功且未退款的单",
              all(h.get("pay_status") == 1 and (h.get("refund_status") or 0) == 0
                  for h in hist),
              str([(h.get("order_no"), h.get("pay_status"), h.get("refund_status"))
                   for h in hist]))
        check("已缴未退的单在 history 里",
              any(h.get("order_no") == "PTHPAID_B" for h in hist),
              str([h.get("order_no") for h in hist]))
        check("history 各项 is_valid=True",
              all(h.get("is_valid") is True for h in hist),
              str([(h.get("order_no"), h.get("is_valid")) for h in hist]))
        # 已退款的单：序列化时 pay_status 应归一化为 0（视为未缴费）
        sc, body = api("GET", "/pth/order/status",
                       headers=headers, params={"order_no": "PTHPAID_B"})
        d2 = body.get("data") or {}
        check("已缴未退单的 pay_status=1", d2.get("pay_status") == 1,
              str(d2.get("pay_status")))
        check("已缴未退单的 is_valid=True", d2.get("is_valid") is True,
              str(d2.get("is_valid")))
    except Exception as e:
        check("退款历史校验", False, str(e)[:200])

    # ---------- 11.6 已退款的单 pay_status 归一化为 0 ----------
    section("11.6 已退款单视为「未缴费」（pay_status 归一化）")
    try:
        with db_manager.get_db_session() as db:
            db.execute(text(
                "UPDATE pth_payinfo SET o_status=1, o_tk_status=2, o_close=0, o_delete=0 "
                "WHERE o_phone=:p"), {"p": phone})
            db.flush()
        # 找一个已退款的单号来查状态
        with db_manager.get_db_session() as db:
            row = db.execute(text(
                "SELECT TOP 1 o_order_no FROM pth_payinfo WHERE o_phone=:p "
                "AND o_tk_status=2 ORDER BY o_id DESC"), {"p": phone}).fetchone()
        if row:
            sc, body = api("GET", "/pth/order/status",
                           headers=headers, params={"order_no": row[0]})
            d2 = body.get("data") or {}
            check("已退款单的 pay_status=0（不当作已缴费）",
                  d2.get("pay_status") == 0, str(d2.get("pay_status")))
            check("已退款单的 is_valid=False",
                  d2.get("is_valid") is False, str(d2.get("is_valid")))
        else:
            print("  [SKIP] 没有已退款的单可查")
    except Exception as e:
        check("已退款单归一化", False, str(e)[:200])

    # ---------- 12. 预支付：无 openid 时应报错而不是崩 ----------
    section("12. POST /pth/order/prepay —— 无有效 openid 时的表现")
    # 先确保有且只有一张「未支付」的有效单
    # （11.5 / 11.6 造过多张单，唯一索引 UX_pth_payinfo_pc_person 会拦）
    try:
        with db_manager.get_db_session() as db:
            db.execute(text(
                "DELETE FROM pth_payinfo WHERE o_phone=:p AND o_order_no<>'PTHPAID_B'"),
                {"p": phone})
            db.execute(text(
                "UPDATE pth_payinfo SET o_status=0, o_tk_status=0, o_close=0, o_delete=0 "
                "WHERE o_phone=:p"), {"p": phone})
            db.flush()
        sc, body = api("GET", "/pth/my/order", headers=headers)
        cur_order_no = ((body.get("data") or {}).get("order") or {}).get("order_no")
        check("能取到待缴费单", bool(cur_order_no), str(cur_order_no))
    except Exception as e:
        check("准备待缴费单", False, str(e)[:200])
        cur_order_no = None
    sc, body = api("POST", "/pth/order/prepay", headers=headers,
                   json={"order_no": cur_order_no, "login_code": "fake-code"})
    check("HTTP 200（不 500）", sc == 200, f"got {sc} body={str(body)[:150]}")
    check("返回结构化失败", body.get("success") is False, str(body)[:250])

    # ---------- 13. 订单号唯一性 ----------
    section("13. 订单号唯一性抽查")
    from services.putonghua_service import generate_order_no, generate_unique_order_no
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

    # ---------- 14. 手机号归一化 ----------
    section("14. 手机号归一化")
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

    # ---------- 15. 费用解析：resolve_person_fee ----------
    section("15. resolve_person_fee —— 按名单身份解析应缴费用")
    from services.putonghua_service import resolve_person_fee
    with db_manager.get_db_session() as db:
        p = db.query(PthPerson).filter(PthPerson.phone == phone).first()
        fee2 = resolve_person_fee(db, p)
    check("返回费用配置", bool(fee2), str(fee2))
    check(f"金额 = {expect_fen} 分", (fee2 or {}).get("amount_fen") == expect_fen, str(fee2))
    check("身份编码正确", (fee2 or {}).get("code") == expect_code, str(fee2))
    # 没有 id_type 的人 → 兜底默认身份
    with db_manager.get_db_session() as db:
        p2 = db.query(PthPerson).filter(PthPerson.id_type.is_(None)).first()
        fee3 = resolve_person_fee(db, p2)
    check("无身份时兜底到默认项", bool(fee3), str(fee3))

    # ---------- 汇总 ----------
    section(f"汇总：PASS={PASS}  FAIL={FAIL}")
    if FAILURES:
        for f in FAILURES:
            print(f"  - {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
