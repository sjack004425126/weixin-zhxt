# -*- coding: utf-8 -*-
"""
普通话考试在线缴费 —— 业务服务层

职责
----
- 批次读取（当前启用批次）
- 名单匹配（本人手机号 / 家长代缴手机号）
- 认证 session 管理（Redis，30 分钟）
- 缴费单状态机（创建 / 更新 / 重新提交 / 查询）
- 材料归档（is_current 切换）

金额单位统一为「分」。
"""
from __future__ import annotations

import json
import logging
import random
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session

from models.putonghua_models import (
    PthBatch,
    PthFeeConfig,
    PthMaterial,
    PthPayinfo,
    PthPerson,
    PthTeacher,
)

logger = logging.getLogger(__name__)

# ============================================================
# 常量
# ============================================================

# 订单号前缀（本地系统单号：固定前缀 + 日期 + 随机数）
ORDER_NO_PREFIX = "PTH"

# 随机数位数。
# 用 6 位（100 万组合）而不是 4 位（1 万组合）：
# 同一秒内并发下单时 4 位很容易撞车（生日悖论，2000 单只有约 1800 个不同值），
# 撞车会导致唯一索引 UQ_pth_payinfo_order_no 插入失败。6 位可彻底规避。
ORDER_NO_RANDOM_LEN = 6

# 批次号前缀
BATCH_NO_PREFIX = "PTY"

# session 有效期（秒）
SESSION_TTL_SECONDS = 30 * 60

# session redis key 前缀
SESSION_KEY_PREFIX = "pth:session:"

# 短信验证码 redis key 前缀
SMS_CODE_KEY_PREFIX = "pth:sms:code:"
SMS_COOLDOWN_KEY_PREFIX = "pth:sms:cooldown:"

# 验证码有效期（秒）
SMS_CODE_TTL_SECONDS = 300
# 同一手机号发送冷却（秒）
SMS_COOLDOWN_SECONDS = 60

# 认证材料最大张数
MAX_MATERIAL_COUNT = 6

# ---- 联系老师（业务教师）----
# 联系人现在由管理端维护在 pth_teacher 表里（小程序端只读启用中的）。
# 下面的常量仅作为「数据库里没配 / 查询失败」时的兜底，避免小程序页面空白。
FALLBACK_SERVICE_PHONE = "17608557500"
FALLBACK_SERVICE_PHONE_NAME = "王老师"
# 业务类型编码：普通话考试报名
BIZ_TYPE_EXAM = "teacher_exam"

# 身份编码（与 pth_fee_config.code 一致）
ID_TYPE_MIDDLE_SCHOOL = "middle_school"
ID_TYPE_COLLEGE = "college"
ID_TYPE_TEACHER = "teacher"
ID_TYPE_OTHER = "other"


# ============================================================
# 工具
# ============================================================

def get_service_teacher(db: Session, biz_type: str = BIZ_TYPE_EXAM) -> Dict[str, str]:
    """取「联系老师」信息（姓名 + 电话）。

    从 pth_teacher 读取启用中的记录（管理端维护）。
    查不到或查询出错时返回兜底常量，保证小程序端有号码可显示。

    返回 {"name": 姓名, "phone": 电话}
    """
    try:
        row = db.query(PthTeacher).filter(
            PthTeacher.biz_type == biz_type,
            PthTeacher.is_active == 1,
        ).order_by(
            PthTeacher.sort_order.asc(),
            PthTeacher.id.asc(),
        ).first()
        if row and row.phone:
            return {"name": row.name or FALLBACK_SERVICE_PHONE_NAME,
                    "phone": row.phone}
    except Exception as e:
        logger.error("读取联系老师失败，使用兜底号码: %s", e)
    return {"name": FALLBACK_SERVICE_PHONE_NAME, "phone": FALLBACK_SERVICE_PHONE}

def parse_wechat_paytime(value: Any) -> Optional[datetime]:
    """解析微信返回的 success_time 为 datetime。

    微信 V3 返回形如 ``2026-11-30T18:00:00+08:00``；直接把字符串塞给
    SQLAlchemy 的 DateTime 列不可靠（不同驱动行为不同）。这里统一解析，
    解析不出来就返回 None，由调用方决定是否保留原值。
    """
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    s = str(value).strip().replace("T", " ")
    # 去掉时区后缀：+08:00 / Z
    s = re.sub(r'\+[\d:]+$', '', s).replace('Z', '').strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def mark_order_paid(
    db: Session,
    order: PthPayinfo,
    transaction_id: str,
    success_time: Any = None,
) -> bool:
    """把订单标记为已支付，并写回微信支付订单号 o_trade_no。

    幂等：已支付且已有 o_trade_no 时不重复写。已支付但缺 o_trade_no 时
    仍补齐（修复历史数据 / 回调丢失的场景）。

    **已退款的单（o_tk_status>0）不再改状态**：退款后用户会重新下单，
    迟到的支付回调不应把旧单「复活」成已支付。

    返回是否发生了变更。
    """
    if not order:
        return False
    if (order.o_tk_status or 0) > 0:
        logger.warning("[pth] 订单已退款，忽略迟到的支付回调 order_no=%s",
                       order.o_order_no)
        return False
    changed = False
    if (order.o_status or 0) != 1:
        order.o_status = 1
        changed = True
    if transaction_id and (order.o_trade_no or "") != transaction_id:
        order.o_trade_no = transaction_id
        changed = True
    t = parse_wechat_paytime(success_time)
    if t and order.o_paytime != t:
        order.o_paytime = t
        changed = True
    if changed:
        db.flush()
        logger.info("[pth] 标记订单已支付 order_no=%s trade_no=%s",
                    order.o_order_no, order.o_trade_no)
    return changed


def normalize_phone(phone: Any) -> str:
    """手机号归一化 → 纯 11 位数字。

    兼容：空格、横线、+86 前缀、全角数字、Excel 数字格式（含浮点残留）。

    >>> normalize_phone("+86 138-0000-1234")
    '13800001234'
    """
    if phone is None:
        return ""
    s = str(phone).strip()
    if not s:
        return ""

    # 全角数字/符号转半角
    s = s.translate(str.maketrans("０１２３４５６７８９＋－　", "0123456789+- "))

    # Excel 可能把手机号存成浮点数（13800001111.0），去掉尾部 .0
    if re.fullmatch(r"\d{11}\.0+", s):
        s = s.split(".")[0]

    # 去掉所有非数字字符
    s = re.sub(r"\D", "", s)

    # 剥离 86 前缀（11 位开头 + 86 共 13 位）
    if len(s) == 13 and s.startswith("86"):
        s = s[2:]

    return s if len(s) == 11 else ""


def mask_phone(phone: Any) -> str:
    """13800001234 → 138****1234"""
    p = normalize_phone(phone) or (str(phone or "").strip())
    if len(p) < 7:
        return p
    return p[:3] + "****" + p[-4:]


def mask_id_card(id_card: Any) -> str:
    """身份证脱敏：保留前 4 后 2"""
    s = str(id_card or "").strip()
    if len(s) < 8:
        return s
    return s[:4] + "*" * (len(s) - 6) + s[-2:]


def generate_order_no(prefix: str = ORDER_NO_PREFIX) -> str:
    """生成本地系统单号：固定前缀 + yyyymmddHHMMSS + 6 位随机数。

    例：``PTH202611282210458173921``（PTH + 14 位时间 + 6 位随机，共 23 位）
    """
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    rand = "".join(random.choice("0123456789") for _ in range(ORDER_NO_RANDOM_LEN))
    return f"{prefix}{ts}{rand}"


def generate_unique_order_no(db: Session, prefix: str = ORDER_NO_PREFIX,
                            max_try: int = 10) -> str:
    """生成保证库里不存在的订单号。

    同一秒内并发下单时 4 位随机数可能撞车（每秒 10000 个组合），
    这里做「生成 → 查库 → 冲突则重试」，最多重试 max_try 次。
    """
    for _ in range(max_try):
        no = generate_order_no(prefix)
        exists = db.query(PthPayinfo.o_id).filter(PthPayinfo.o_order_no == no).first()
        if not exists:
            return no
    # 极端情况下兜底：追加更长随机串
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    tail = "".join(random.choice("0123456789") for _ in range(8))
    return f"{prefix}{ts}{tail}"


def generate_batch_no() -> str:
    """生成批次号：``PTY`` + yyyymmdd（唯一索引兜底同日重复）。"""
    return f"{BATCH_NO_PREFIX}{datetime.now().strftime('%Y%m%d')}"


# ============================================================
# 批次
# ============================================================

def get_active_batch(db: Session) -> Optional[PthBatch]:
    """取当前启用批次（status=1）。没有则返回 None。"""
    return (
        db.query(PthBatch)
        .filter(PthBatch.status == 1)
        .order_by(PthBatch.id.desc())
        .first()
    )


def get_batch_by_id(db: Session, batch_id: int) -> Optional[PthBatch]:
    return db.query(PthBatch).filter(PthBatch.id == batch_id).first()


# ============================================================
# 名单匹配
# ============================================================

def match_person(db: Session, batch: PthBatch, phone: str) -> Optional[PthPerson]:
    """按手机号在批次名单里匹配人员。

    匹配顺序：
        1. ``phone`` == 认证手机号        → 本人
        2. ``phone_backup`` == 认证手机号 → 家长/联系人代缴

    未命中返回 None（调用方必须拒绝继续缴费）。
    """
    p = normalize_phone(phone)
    if not p:
        return None

    candidates = (
        db.query(PthPerson)
        .filter(PthPerson.o_pc == batch.id)
        .filter(or_(PthPerson.phone == p, PthPerson.phone_backup == p))
        .all()
    )

    exact = [c for c in candidates if (c.phone or "") == p]
    if exact:
        return exact[0]

    backup = [c for c in candidates if normalize_phone(c.phone_backup) == p]
    if backup:
        return backup[0]

    return None


# ============================================================
# session
# ============================================================

def _session_key(token: str) -> str:
    return f"{SESSION_KEY_PREFIX}{token}"


def create_session(redis_client, payload: Dict[str, Any]) -> str:
    """写入认证 session，返回 session_token。

    注意：这里的 redis_client 是 **裸 redis.Redis**（来自 get_redis 依赖），
    不是 redis_manager 包装器 —— 裸客户端不会自动 JSON 序列化，必须自己 dumps。
    """
    token = uuid.uuid4().hex
    ok = redis_client.set(_session_key(token), json.dumps(payload, ensure_ascii=False),
                          ex=SESSION_TTL_SECONDS)
    if not ok:
        raise RuntimeError("会话写入失败，请稍后重试")
    logger.info(
        "普通话认证 session 建立 phone=%s pc=%s",
        mask_phone(payload.get("phone")), payload.get("o_pc"),
    )
    return token


def read_session(redis_client, token: str) -> Optional[Dict[str, Any]]:
    """读取认证 session。无效/过期返回 None。"""
    if not token:
        return None
    try:
        raw = redis_client.get(_session_key(token))
    except Exception as e:
        logger.warning("[pth] 读取 session 失败: %s", e)
        return None

    if not raw:
        return None

    # 裸客户端 decode_responses=True 时返回 str；False 时返回 bytes
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")

    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning("[pth] session 内容不是合法 JSON")
        return None

    if not isinstance(data, dict):
        return None
    return data


def destroy_session(redis_client, token: str) -> bool:
    if not token:
        return False
    try:
        return bool(redis_client.delete(_session_key(token)))
    except Exception:
        return False


# ============================================================
# 短信验证码
# ============================================================

def sms_code_key(phone: str) -> str:
    return f"{SMS_CODE_KEY_PREFIX}{phone}"


def sms_cooldown_key(phone: str) -> str:
    return f"{SMS_COOLDOWN_KEY_PREFIX}{phone}"


def send_sms_code(redis_client, phone: str) -> Tuple[bool, str]:
    """生成并发送验证码。

    返回 ``(是否成功, 提示文案)``。
    """
    p = normalize_phone(phone)
    if not p:
        return False, "请输入正确的手机号"

    # 冷却检查
    try:
        if redis_client.get(sms_cooldown_key(p)):
            return False, "验证码发送过于频繁，请 1 分钟后再试"
    except Exception as e:
        logger.warning("[pth] 短信冷却检查异常: %s", e)

    code = "".join(random.choice("0123456789") for _ in range(6))
    try:
        # 裸 redis.Redis 客户端，setex 需要 str/bytes
        redis_client.setex(sms_code_key(p), SMS_CODE_TTL_SECONDS, code)
        redis_client.setex(sms_cooldown_key(p), SMS_COOLDOWN_SECONDS, "1")
    except Exception as e:
        logger.error("[pth] 验证码写入 Redis 失败: %s", e)
        return False, "验证码发送失败，请稍后重试"

    try:
        # 验证码走腾讯云专用模板 2726397（SMSTencentTool 内部固定），
        # 创蓝 verify 模板当前网关参数校验不通过，暂不使用。
        from utils.sms_tencent import SMSTencentTool
        result = SMSTencentTool().send_verify_sms(p, code)
        if not result or not result.get("success"):
            logger.warning(
                "[pth] 验证码短信发送失败 phone=%s msg=%s",
                mask_phone(p), (result or {}).get("msg"),
            )
            return False, "验证码发送失败，请稍后重试"
    except Exception as e:
        logger.error("[pth] 验证码短信异常: %s", e, exc_info=True)
        return False, "验证码发送失败，请稍后重试"

    return True, "验证码已发送"


def verify_sms_code(redis_client, phone: str, code: str) -> Tuple[bool, str]:
    """校验验证码。成功则消费掉（一次性）。"""
    p = normalize_phone(phone)
    c = (code or "").strip()
    if not p or not c:
        return False, "请输入手机号和验证码"

    try:
        stored = redis_client.get(sms_code_key(p))
    except Exception as e:
        logger.warning("[pth] 读取验证码失败: %s", e)
        return False, "验证码已过期，请重新发送"

    if isinstance(stored, bytes):
        stored = stored.decode("utf-8")

    if not stored:
        return False, "验证码已过期，请重新发送"
    if str(stored).strip() != c:
        return False, "验证码不正确"

    try:
        redis_client.delete(sms_code_key(p))
    except Exception:
        pass
    return True, "验证通过"


# ============================================================
# 收费标准
# ============================================================

def get_fee_options(db: Session) -> List[Dict[str, Any]]:
    """取启用的身份与收费标准，按 sort_order 排序。"""
    rows = (
        db.query(PthFeeConfig)
        .filter(PthFeeConfig.is_active == 1)
        .order_by(PthFeeConfig.sort_order.asc(), PthFeeConfig.id.asc())
        .all()
    )
    return [
        {
            "code": r.code,
            "label": r.label,
            "amount_fen": r.amount_fen,
            "amount_yuan": round(r.amount_fen / 100, 2),
            "need_material": r.need_material,
            "is_default": r.is_default,
            "sort_order": r.sort_order,
            "remark": r.remark or "",
        }
        for r in rows
    ]


def get_fee_option(db: Session, code: str) -> Optional[PthFeeConfig]:
    return (
        db.query(PthFeeConfig)
        .filter(PthFeeConfig.code == code, PthFeeConfig.is_active == 1)
        .first()
    )


def resolve_default_id_type(db: Session, person: Optional[PthPerson]) -> str:
    """决定页面默认选中的身份。

    优先级：
        1. 名单里 Excel 预填的 id_type（且合法、启用）→ 用它
        2. 收费标准里 is_default=1 的项（通常是「其他人员」50 元）
        3. 兜底 ID_TYPE_OTHER
    """
    if person and person.id_type:
        opt = get_fee_option(db, person.id_type)
        if opt:
            return opt.code

    defaults = [o for o in get_fee_options(db) if o["is_default"]]
    if defaults:
        return defaults[0]["code"]

    return ID_TYPE_OTHER


def resolve_person_fee(
    db: Session, person: Optional[PthPerson]
) -> Optional[Dict[str, Any]]:
    """按名单里已判定的身份，返回该人员应缴的收费标准。

    2026.12.03 起：身份由**管理端导入名单时**按「从事职业」列 +
    ``pth_fee_config.match_keywords`` 判定并落库到 ``pth_person.id_type``，
    小程序端不再让用户自选身份，也不再上传认证材料。

    优先级：
        1. ``pth_person.id_type``（且在 pth_fee_config 中启用）→ 用它
        2. 收费标准里 ``is_default=1`` 的项（通常是「其他人员」50 元）
        3. 兜底「其他人员」

    Returns:
        dict: ``{"code","label","amount_fen","amount_yuan","remark"}``；
        找不到任何可用配置时返回 None。
    """
    options = get_fee_options(db)
    if not options:
        return None

    by_code = {o["code"]: o for o in options}

    # 1) 名单已判定的身份
    if person and person.id_type:
        opt = by_code.get(person.id_type)
        if opt:
            return _fee_dict(opt)

    # 2) 默认身份
    for o in options:
        if o.get("is_default"):
            return _fee_dict(o)

    # 3) 兜底
    opt = by_code.get(ID_TYPE_OTHER) or options[0]
    return _fee_dict(opt)


def _fee_dict(opt: Dict[str, Any]) -> Dict[str, Any]:
    """get_fee_options 的单条 → 缴费单用的精简结构。"""
    return {
        "code": opt["code"],
        "label": opt["label"],
        "amount_fen": opt["amount_fen"],
        "amount_yuan": opt["amount_yuan"],
        "remark": opt.get("remark") or "",
    }


# ============================================================
# 缴费单
# ============================================================

def _active_order_q(db: Session, batch_id: int, person_id: int):
    """「有效单」查询：未关闭 + 未退款 + 未删除。"""
    return (
        db.query(PthPayinfo)
        .filter(
            PthPayinfo.o_pc == batch_id,
            PthPayinfo.o_person_id == person_id,
            PthPayinfo.o_close == 0,
            PthPayinfo.o_tk_status == 0,
            PthPayinfo.o_delete == 0,
        )
        .order_by(PthPayinfo.o_id.desc())
    )


def get_active_order(db: Session, batch_id: int, person_id: int) -> Optional[PthPayinfo]:
    """取该批次该人员的有效缴费单（最新一条）。"""
    return _active_order_q(db, batch_id, person_id).first()


def get_order_by_no(db: Session, order_no: str) -> Optional[PthPayinfo]:
    if not order_no:
        return None
    return db.query(PthPayinfo).filter(PthPayinfo.o_order_no == order_no).first()


def build_order_body(person: PthPerson, id_type_label: str, batch: Optional[PthBatch]) -> str:
    """生成微信支付商品描述。

    例：``黔东南开放大学-2026年秋季普通话测试-张三-中学生``
    """
    parts = ["黔东南开放大学"]
    if batch and batch.batch_name:
        parts.append(batch.batch_name)
    parts.append(person.name or "")
    parts.append(id_type_label or "")
    return "-".join([p for p in parts if p])[:100]


def archive_materials(
    db: Session,
    pay_id: int,
    batch_id: int,
    person_id: int,
    material_keys: List[str],
    submit_round: int,
) -> int:
    """归档一批材料：旧材料置 is_current=0，新材料 is_current=1。

    返回当前生效材料张数。
    """
    # 旧材料下线
    db.query(PthMaterial).filter(
        PthMaterial.pay_id == pay_id,
        PthMaterial.is_current == 1,
    ).update({PthMaterial.is_current: 0}, synchronize_session=False)

    keys = [k for k in (material_keys or []) if k]
    for idx, key in enumerate(keys):
        db.add(PthMaterial(
            pay_id=pay_id,
            o_pc=batch_id,
            person_id=person_id,
            object_key=key,
            sort_order=idx,
            is_current=1,
            submit_round=submit_round,
        ))
    db.flush()
    return len(keys)


def get_current_materials(db: Session, pay_id: int) -> List[PthMaterial]:
    return (
        db.query(PthMaterial)
        .filter(PthMaterial.pay_id == pay_id, PthMaterial.is_current == 1)
        .order_by(PthMaterial.sort_order.asc(), PthMaterial.id.asc())
        .all()
    )


def serialize_materials(db: Session, pay_id: int) -> List[Dict[str, Any]]:
    """材料列表 + SigV4 预签名 URL（前端直接可用于预览）。"""
    from services.minio_service import resolve_url

    out: List[Dict[str, Any]] = []
    for m in get_current_materials(db, pay_id):
        out.append({
            "id": m.id,
            "object_key": m.object_key,
            "file_name": m.file_name or "",
            "file_size": m.file_size or 0,
            "url": resolve_url(m.object_key),
            "submit_round": m.submit_round,
        })
    return out


def serialize_order(order: Optional[PthPayinfo]) -> Optional[Dict[str, Any]]:
    """缴费单 → 前端友好的 dict。

    「有效订单」= 缴费成功（o_status=1）且未退款（o_tk_status=0）。
    已退款的单（无论之前是否付过钱）都不算有效订单 —— 用户侧不展示，
    避免用户误以为「交了多次」。因此这里把 pay_status 归一化：
      已退款 → 0（视为未缴费，需要重新缴）
      未退款且已支付 → 1
    """
    if not order:
        return None
    refunded = (order.o_tk_status or 0) > 0
    paid = (order.o_status or 0) == 1 and not refunded
    return {
        "order_no": order.o_order_no,
        "trade_no": order.o_trade_no or "",
        "batch_id": order.o_pc,
        "name": order.o_name or "",
        "phone_masked": mask_phone(order.o_phone),
        "id_card_masked": mask_id_card(order.o_id_card),
        "id_type": order.o_id_type or "",
        "id_type_label": order.o_id_type_label or "",
        "amount_fen": order.o_money or 0,
        "amount_yuan": round((order.o_money or 0) / 100, 2),
        # 归一化后的缴费状态：已退款的单按「未缴费」处理
        "pay_status": 1 if paid else 0,
        # 原始退款状态（管理端/排查用，用户侧不据此展示）
        "refund_status": order.o_tk_status,
        # 是否有效订单（缴费成功且未退款）
        "is_valid": paid,
        "audit_status": order.o_audit_status,
        "audit_remark": order.o_audit_remark or "",
        "submit_count": order.o_submit_count or 1,
        "material_count": order.o_material_count or 0,
        "created_at": order.o_addtime.strftime("%Y-%m-%d %H:%M:%S") if order.o_addtime else "",
        "paid_at": order.o_paytime.strftime("%Y-%m-%d %H:%M:%S") if order.o_paytime else "",
        "refunded": refunded,
        "can_resubmit": can_resubmit(order),
    }


def can_resubmit(order: Optional[PthPayinfo]) -> bool:
    """是否允许「重新提交」：已被驳回（o_audit_status=2）即可。"""
    return bool(order) and (order.o_audit_status or 0) == 2


def sync_unpaid_order_amount(db: Session, order: Optional[PthPayinfo]) -> bool:
    """未支付订单按最新收费标准同步金额。

    背景：o_money 是下单时的金额快照。管理员改了 pth_fee_config 之后，
    之前生成的未支付单仍是旧价，用户会按旧价付款。

    只处理「未支付」单（o_status=0 且未退款未关闭未删除），因为已支付单
    的金额必须与微信支付流水一致，不能随配置变动。

    同步范围：o_money（金额）+ o_id_type_label（身份名）+ o_body（商品描述），
    保证发起支付时描述里的金额口径也一致。

    返回是否发生了变更。
    """
    if not order:
        return False
    if (order.o_status or 0) != 0:          # 已支付
        return False
    if (order.o_tk_status or 0) != 0:       # 已退款
        return False
    if (order.o_close or 0) != 0 or (order.o_delete or 0) != 0:
        return False

    fee = get_fee_option(db, order.o_id_type or "")
    if not fee:
        # 身份已停用/配置被删：保留原金额，不擅自改成 0
        return False

    old_money = order.o_money or 0
    money_changed = old_money != fee.amount_fen
    label_changed = (order.o_id_type_label or "") != fee.label
    if money_changed:
        order.o_money = fee.amount_fen
    if label_changed:
        order.o_id_type_label = fee.label

    # 商品描述带身份名，费用/身份名改了要重算（build_order_body 需要 person，
    # 这里没传就用 person_id 查一次；查不到就跳过，避免把描述清空）
    if money_changed or label_changed:
        person = db.query(PthPerson).filter(PthPerson.id == order.o_person_id).first()
        batch = None
        if person:
            batch = db.query(PthBatch).filter(PthBatch.id == order.o_pc).first()
            order.o_body = build_order_body(person, fee.label, batch)
        db.flush()
        if money_changed:
            logger.info(
                "[pth] 未支付单按最新收费标准同步金额 order_no=%s %s分 -> %s分",
                order.o_order_no, old_money, fee.amount_fen,
            )
    return money_changed or label_changed


__all__ = [
    "ORDER_NO_PREFIX",
    "SESSION_TTL_SECONDS",
    "MAX_MATERIAL_COUNT",
    "FALLBACK_SERVICE_PHONE",
    "FALLBACK_SERVICE_PHONE_NAME",
    "BIZ_TYPE_EXAM",
    "ID_TYPE_MIDDLE_SCHOOL",
    "ID_TYPE_COLLEGE",
    "ID_TYPE_TEACHER",
    "ID_TYPE_OTHER",
    "normalize_phone",
    "mask_phone",
    "mask_id_card",
    "generate_order_no",
    "generate_unique_order_no",
    "generate_batch_no",
    "get_active_batch",
    "get_batch_by_id",
    "get_service_teacher",
    "match_person",
    "create_session",
    "read_session",
    "destroy_session",
    "send_sms_code",
    "verify_sms_code",
    "get_fee_options",
    "get_fee_option",
    "resolve_default_id_type",
    "get_active_order",
    "get_order_by_no",
    "build_order_body",
    "archive_materials",
    "get_current_materials",
    "serialize_materials",
    "serialize_order",
    "can_resubmit",
    "sync_unpaid_order_amount",
    "parse_wechat_paytime",
    "mark_order_paid",
]
