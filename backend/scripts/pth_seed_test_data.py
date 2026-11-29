# -*- coding: utf-8 -*-
"""
普通话缴费模块 —— 本地测试数据播种 / 清理脚本

用途：本地联调时造一批名单与缴费单，验证业务流。
不会碰生产数据之外的东西（只操作 pth_* 表）。

用法：
    python scripts/pth_seed_test_data.py --batch
    python scripts/pth_seed_test_data.py --orders
    python scripts/pth_seed_test_data.py --clean
"""
import argparse
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from init.database_optimized import db_manager  # noqa: E402
from models.putonghua_models import (  # noqa: E402
    PthBatch, PthFeeConfig, PthMaterial, PthPayinfo, PthPerson, PthReport,
)
from services.putonghua_service import generate_order_no  # noqa: E402

# 测试名单：(姓名, 本人手机号, 家长手机号, 身份证, 单位, Excel预填身份)
TEST_PEOPLE = [
    ("张三", "13800001111", "13900002222", "520101199001011234", "计算机学院", "middle_school"),
    ("李四", "13800003333", "13900004444", "520101199203054321", "机电工程学院", "college"),
    ("王五", "13800005555", "", "520101198807129876", "开放教育学院", "teacher"),
    ("赵六", "13800007777", "13900008888", "520101199511203456", "社会考生", "other"),
]


def seed_batch():
    with db_manager.get_db_session() as db:
        batch = db.query(PthBatch).filter(PthBatch.status == 1).first()
        if not batch:
            batch = PthBatch(
                batch_no=f"PTY{datetime.now().strftime('%Y%m%d')}",
                batch_name="2026年秋季普通话测试（本地测试批次）",
                status=1,
                person_count=0,
                file_name="test_people.xlsx",
                remark="本地联调测试批次",
                created_by="seed_script",
            )
            db.add(batch)
            db.flush()
            print(f"[seed] 创建批次 id={batch.id} batch_no={batch.batch_no}")
        else:
            print(f"[seed] 复用当前批次 id={batch.id} batch_no={batch.batch_no}")

        for name, phone, backup, id_card, org, id_type in TEST_PEOPLE:
            exists = db.query(PthPerson).filter_by(o_pc=batch.id, phone=phone).first()
            if exists:
                print(f"[seed] 人员已存在，跳过: {name} {phone}")
                continue
            db.add(PthPerson(
                o_pc=batch.id, name=name, phone=phone, phone_backup=backup or None,
                id_card=id_card, gender="男", org_name=org, id_type=id_type, row_no=1,
            ))
        db.flush()
        batch.person_count = db.query(PthPerson).filter_by(o_pc=batch.id).count()
        db.flush()
        print(f"[seed] 批次人员数 = {batch.person_count}")
        return batch.id


def seed_orders():
    """造几种状态的单子，供前端各分支展示验证。"""
    with db_manager.get_db_session() as db:
        batch = db.query(PthBatch).filter(PthBatch.status == 1).first()
        if not batch:
            print("[seed] 没有启用批次，先跑 --batch")
            return

        people = db.query(PthPerson).filter_by(o_pc=batch.id).order_by(PthPerson.id).all()
        if len(people) < 3:
            print("[seed] 人员不足，先跑 --batch")
            return

        plans = [
            # (person, id_type, pay_status, audit_status, tk_status, note)
            (people[0], "middle_school", 1, 0, 0, "已缴费待审核"),
            (people[1], "other", 1, 2, 2, "已驳回已退款（可重新提交）"),
            (people[2], "teacher", 1, 1, 0, "审核通过已完成"),
        ]

        for person, id_type, pay_status, audit, tk, note in plans:
            fee = db.query(PthFeeConfig).filter_by(code=id_type).first()
            if not fee:
                continue
            existing = db.query(PthPayinfo).filter_by(
                o_pc=batch.id, o_person_id=person.id).first()
            if existing:
                print(f"[seed] 单子已存在，跳过: {person.name}")
                continue

            order = PthPayinfo(
                o_order_no=generate_order_no(),
                o_body=f"黔东南开放大学-{batch.batch_name}-{person.name}-{fee.label}",
                o_money=fee.amount_fen,
                o_paytype="weixin",
                o_type=5,
                o_status=pay_status,
                o_tk_status=tk,
                o_close=0,
                o_delete=0,
                o_addtime=datetime.now(),
                o_paytime=datetime.now() - timedelta(hours=2) if pay_status == 1 else None,
                o_pc=batch.id,
                o_person_id=person.id,
                o_name=person.name,
                o_phone=person.phone,
                o_id_card=person.id_card,
                o_openid="o_test_openid_seed",
                o_id_type=fee.code,
                o_id_type_label=fee.label,
                o_material_count=0,
                o_submit_count=1,
                o_audit_status=audit,
                o_audit_remark="材料不清晰，请重新上传" if audit == 2 else None,
                o_audit_by="潘老师" if audit else None,
                o_audit_at=datetime.now() if audit else None,
            )
            db.add(order)
            db.flush()
            print(f"[seed] {note}: {person.name} order_no={order.o_order_no} amount={fee.amount_fen}")


def clean():
    with db_manager.get_db_session() as db:
        n = db.execute(text("DELETE FROM pth_material")).rowcount
        n2 = db.execute(text("DELETE FROM pth_payinfo")).rowcount
        n3 = db.execute(text("DELETE FROM pth_person")).rowcount
        n4 = db.execute(text("DELETE FROM pth_report")).rowcount
        n5 = db.execute(text("DELETE FROM pth_batch")).rowcount
        db.flush()
        print(f"[clean] material={n} payinfo={n2} person={n3} report={n4} batch={n5}")


def show():
    with db_manager.get_db_session() as db:
        rows = db.execute(text("""
            SELECT p.name, p.phone, b.batch_no, pay.o_order_no, pay.o_id_type_label,
                   pay.o_money, pay.o_status, pay.o_tk_status, pay.o_audit_status
            FROM pth_person p
            LEFT JOIN pth_batch b ON b.id = p.o_pc
            LEFT JOIN pth_payinfo pay ON pay.o_person_id = p.id AND pay.o_pc = p.o_pc
            ORDER BY p.id, pay.o_id
        """)).fetchall()
        print(f"{'姓名':<8}{'手机号':<14}{'身份':<10}{'金额':<8}{'支付':<6}{'退款':<6}{'审核':<6}单号")
        for r in rows:
            print(f"{r[0]:<8}{r[1]:<14}{str(r[4] or '-'):<10}{str(r[5] or '-'):<8}"
                  f"{str(r[6]):<6}{str(r[7]):<6}{str(r[8]):<6}{r[3] or '-'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", action="store_true", help="造测试批次与名单")
    ap.add_argument("--orders", action="store_true", help="造各状态的测试单")
    ap.add_argument("--clean", action="store_true", help="清空 pth_* 表")
    ap.add_argument("--show", action="store_true", help="打印当前数据")
    args = ap.parse_args()

    db_manager.init_db("development")

    if args.clean:
        clean()
    if args.batch:
        seed_batch()
    if args.orders:
        seed_orders()
    if args.show or not (args.batch or args.orders or args.clean):
        show()
