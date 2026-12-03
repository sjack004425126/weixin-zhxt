# -*- coding: utf-8 -*-
"""
校验：ORM 模型列 vs 数据库实际列 vs 建表脚本列 是否一致。

普通话模块的建表脚本会被另一个后端项目使用来建库，
必须与 ORM 模型完全一致，否则那边建出来的表会让本项目 ORM 报错。

用法：
    python scripts/pth_check_schema.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from init.database_optimized import db_manager  # noqa: E402
from models import putonghua_models as m  # noqa: E402

TABLES = [
    m.PthBatch, m.PthPerson, m.PthPayinfo,
    m.PthMaterial, m.PthFeeConfig, m.PthTeacher,
]


def parse_sql_columns(sql_text: str, table: str) -> list:
    """从建表脚本里抽出某张表的列名。

    CREATE TABLE 块以 `)\n    ON [PRIMARY]` 结束（没有紧跟分号），
    所以这里用 ON \[PRIMARY\] 作为块结束标志。
    """
    m2 = re.search(
        r"CREATE\s+TABLE\s+\[dbo\]\.\[" + table + r"\]\s*\((.*?)\n\s*\)\s*\n\s*ON\s+\[PRIMARY\]",
        sql_text, re.S | re.I,
    )
    if not m2:
        return []
    cols = []
    for line in m2.group(1).splitlines():
        line = line.strip()
        cm = re.match(r"\[(\w+)\]\s+\w", line)
        if cm:
            cols.append(cm.group(1))
    return cols


def main():
    db_manager.init_db("development")
    sql_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "migrations", "20261128_create_pth_tables.sql",
    )
    sql_text = open(sql_path, encoding="utf-8").read()

    problems = 0
    with db_manager.get_db_session() as db:
        for model in TABLES:
            table = model.__tablename__
            model_cols = [c.name for c in model.__table__.columns]
            db_cols = [
                r[0] for r in db.execute(text(
                    "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                    f"WHERE TABLE_NAME='{table}' ORDER BY ORDINAL_POSITION"
                )).fetchall()
            ]
            sql_cols = parse_sql_columns(sql_text, table)

            miss_db = [c for c in model_cols if c not in db_cols]
            extra_db = [c for c in db_cols if c not in model_cols]
            miss_sql = [c for c in model_cols if c not in sql_cols]
            extra_sql = [c for c in sql_cols if c not in model_cols]

            print(f"=== {table} ===")
            print(f"  模型列({len(model_cols)}): {model_cols}")
            print(f"  库中列({len(db_cols)}): {db_cols}")
            print(f"  脚本列({len(sql_cols)}): {sql_cols}")
            if miss_db:
                print(f"  ❌ 库中缺列: {miss_db}")
                problems += 1
            if extra_db:
                print(f"  ⚠️  库中多列: {extra_db}")
            if miss_sql:
                print(f"  ❌ 脚本缺列: {miss_sql}")
                problems += 1
            if extra_sql:
                print(f"  ⚠️  脚本多列: {extra_sql}")
            if not miss_db and not miss_sql and not extra_db and not extra_sql:
                print("  ✅ 一致")
            print()

    print("=" * 50)
    print("问题数:", problems)
    return problems


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
