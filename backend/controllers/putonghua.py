# -*- coding: utf-8 -*-
"""
普通话考试在线缴费 —— 小程序用户侧接口

路由前缀：/pth

认证方式
--------
两种方式二选一，最终都归一到同一个 Redis session（30 分钟）：
    A. 微信手机号快捷登录：<button open-type="getPhoneNumber"> → phone_code
    B. 手机短信验证码：手机号 + 短信码

认证通过后，用认证到的手机号去「当前启用批次」的名单里匹配：
    1. pth_person.phone == 手机号          → 本人
    2. pth_person.phone_backup == 手机号   → 家长/联系人代缴
    3. 都不匹配 → **拒绝**，不允许名单外缴费

返回信封统一为 { success, msg, data }（见 utils/request.js）。
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from init.dependencies import DatabaseDep, RedisDep
from models.putonghua_models import PthBatch, PthPayinfo, PthPerson
from services import putonghua_service as pth
from services.minio_service import (
    PTH_MATERIAL_EXTS,
    PTH_MATERIAL_MAX_BYTES,
    put_pthy_material,
)
from utils.wx_pay import WxPayUtil
from utils.wx_utils import WxUtils

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/pth", tags=["普通话考试缴费"])


# ============================================================
# 响应助手
# ============================================================

def _ok(data: Any = None, msg: str = "操作成功") -> Dict[str, Any]:
    return {"success": True, "msg": msg, "data": data}


def _err(msg: str, data: Any = None) -> Dict[str, Any]:
    return {"success": False, "msg": msg, "data": data}


# ============================================================
# 请求模型
# ============================================================

class QuickAuthRequest(BaseModel):
    """微信手机号快捷登录。

    phone_code: <button open-type="getPhoneNumber"> 返回的 e.detail.code
    login_code: wx.login() 返回的 code（用来换 openid，用于发起支付）
    """
    phone_code: str = Field(..., description="getPhoneNumber 返回的 code")
    login_code: str = Field(default="", description="wx.login() 返回的 code")


class SendSmsRequest(BaseModel):
    phone: str = Field(..., description="手机号")


class VerifySmsRequest(BaseModel):
    phone: str = Field(..., description="手机号")
    code: str = Field(..., description="短信验证码")
    login_code: str = Field(default="", description="wx.login() 返回的 code")


class CreateOrderRequest(BaseModel):
    """创建缴费单。

    2026.12.03 起身份与金额由后端按名单判定，前端无需提交 id_type / material_keys。
    保留这两个字段只为兼容旧版小程序客户端。
    """
    id_type: str = Field(default="", description="（已废弃）身份编码，后端按名单判定")
    material_keys: List[str] = Field(default_factory=list, description="（已废弃）材料 key 列表")


class PrepayRequest(BaseModel):
    order_no: str = Field(..., description="本地订单号")
    login_code: str = Field(default="", description="wx.login() 返回的 code")


class ResubmitRequest(BaseModel):
    id_type: str = Field(default="", description="（已废弃）身份编码")
    material_keys: List[str] = Field(default_factory=list, description="（已废弃）材料 key 列表")


class NotSelfRequest(BaseModel):
    reason: str = Field(default="", description="申诉原因")


# ============================================================
# 内部工具
# ============================================================

def _session_token_from(
    header_token: Optional[str],
    body_token: Optional[str] = None,
) -> str:
    """优先取请求头 X-Pth-Session，其次取 body 里的 session_token。"""
    return (header_token or body_token or "").strip()


def _require_session(redis_client, token: str) -> Dict[str, Any]:
    """校验 session，失败抛 401。"""
    if not token:
        raise HTTPException(status_code=401, detail="请先完成身份认证")
    sess = pth.read_session(redis_client, token)
    if not sess:
        raise HTTPException(status_code=401, detail="登录已过期，请重新认证")
    return sess


def _resolve_openid(login_code: str) -> str:
    """用 wx.login code 换 openid。失败抛 400。"""
    login_code = (login_code or "").strip()
    if not login_code:
        return ""
    try:
        info = WxUtils.get_openid_and_session_key(login_code)
    except Exception as e:
        logger.warning("[pth] 换 openid 异常: %s", e)
        return ""
    if not info:
        return ""
    return info.get("openid") or ""


def _decode_wx_phone(phone_code: str) -> str:
    """用 getPhoneNumber code 换手机号（归一化）。失败抛 400。"""
    phone_code = (phone_code or "").strip()
    if not phone_code:
        raise HTTPException(status_code=400, detail="请完成微信手机号验证")

    try:
        wx_result = WxUtils.get_phone_number(phone_code)
    except Exception as e:
        logger.warning("[pth] 解手机号异常: %s", e)
        raise HTTPException(status_code=400, detail="微信手机号获取失败，请重试")

    if not wx_result or not wx_result.get("phone_info"):
        raise HTTPException(status_code=400, detail="微信手机号获取失败，请重试")

    info = wx_result["phone_info"]
    raw = info.get("phoneNumber") or info.get("purePhoneNumber") or ""
    phone = pth.normalize_phone(raw)
    if not phone:
        raise HTTPException(status_code=400, detail="微信未返回有效手机号")
    return phone


def _build_auth_payload(
    db: Session,
    redis_client,
    phone: str,
    openid: str,
) -> Dict[str, Any]:
    """按手机号匹配名单并建立 session。

    匹配不到 → 返回 ``{"matched": False, ...}``（不建 session）。
    """
    batch = pth.get_active_batch(db)
    if not batch:
        return {
            "matched": False,
            "msg": "当前没有开放的普通话考试批次，请联系学校咨询",
        }

    person = pth.match_person(db, batch, phone)
    if not person:
        teacher = pth.get_service_teacher(db)
        return {
            "matched": False,
            "msg": f"未查询到您的普通话考试报名记录，请联系学校确认（电话 {teacher['phone']}）",
        }

    payload = {
        "phone": phone,
        "openid": openid or "",
        "person_id": person.id,
        "o_pc": batch.id,
        "name": person.name or "",
        "id_card": person.id_card or "",
        "org_name": person.org_name or "",
        "matched_at": pth.datetime.now().isoformat(),
    }
    token = pth.create_session(redis_client, payload)

    fee = pth.resolve_person_fee(db, person)
    teacher = pth.get_service_teacher(db)

    return {
        "matched": True,
        "session_token": token,
        "expires_in": pth.SESSION_TTL_SECONDS,
        "person": _serialize_person(person, batch),
        "fee": fee,
        "arrive_time": person.arrive_time or "",
        "service_phone": teacher["phone"],
        "service_phone_name": teacher["name"],
    }


def _serialize_person(person: PthPerson, batch: Optional[PthBatch]) -> Dict[str, Any]:
    """人员基本信息 → 前端友好结构（供页面展示，不用再让用户自选身份）。"""
    return {
        "id": person.id,
        "name": person.name or "",
        "phone_masked": pth.mask_phone(person.phone),
        "id_card_masked": pth.mask_id_card(person.id_card),
        "gender": person.gender or "",
        "exam_no": person.exam_no or "",
        "arrive_time": person.arrive_time or "",
        "occupation": person.occupation or "",
        "work_unit": person.work_unit or "",
        "nation": person.nation or "",
        "student_no": person.student_no or "",
        "department": person.department or "",
        "class_name": person.class_name or "",
        "org_name": person.org_name or "",
        "id_type": person.id_type or "",
        "batch_id": batch.id if batch else 0,
        "batch_no": batch.batch_no if batch else "",
        "batch_name": (batch.batch_name if batch else "") or "",
    }


# ============================================================
# 1) 微信手机号快捷登录
# ============================================================

@router.post("/auth/quick")
async def auth_quick(
    payload: QuickAuthRequest,
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """微信手机号快捷认证。

    认证通过后返回 session_token 与匹配到的人员信息。
    未匹配到名单时 matched=false，且**不下发 session**。
    """
    phone = _decode_wx_phone(payload.phone_code)
    openid = _resolve_openid(payload.login_code)

    result = _build_auth_payload(db, redis_client, phone, openid)
    if not result.get("matched"):
        return _err(result.get("msg", "认证失败"), {"matched": False})

    return _ok(result, "认证成功")


# ============================================================
# 2) 短信验证码
# ============================================================

@router.post("/auth/sms/send")
async def auth_sms_send(
    payload: SendSmsRequest,
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """发送短信验证码。

    **手机号不在当前启用批次名单内 → 直接拒绝发送**
    （既防短信轰炸，也避免被用来探测名单）。
    """
    phone = pth.normalize_phone(payload.phone)
    if not phone:
        return _err("请输入正确的手机号")

    batch = pth.get_active_batch(db)
    if not batch:
        return _err("当前没有开放的普通话考试批次，请联系学校咨询")

    person = pth.match_person(db, batch, phone)
    if not person:
        logger.info("[pth] 短信验证码请求：手机号不在名单内 phone=%s", pth.mask_phone(phone))
        teacher = pth.get_service_teacher(db)
        return _err(f"未查询到您的普通话考试报名记录，请联系学校确认（电话 {teacher['phone']}）")

    ok, msg = pth.send_sms_code(redis_client, phone)
    if not ok:
        return _err(msg)

    return _ok({
        "masked_phone": pth.mask_phone(phone),
        "expire_seconds": pth.SMS_CODE_TTL_SECONDS,
    }, msg)


@router.post("/auth/sms/verify")
async def auth_sms_verify(
    payload: VerifySmsRequest,
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """校验短信验证码并建立 session。"""
    phone = pth.normalize_phone(payload.phone)
    ok, msg = pth.verify_sms_code(redis_client, phone, payload.code)
    if not ok:
        return _err(msg)

    openid = _resolve_openid(payload.login_code)
    result = _build_auth_payload(db, redis_client, phone, openid)
    if not result.get("matched"):
        return _err(result.get("msg", "认证失败"), {"matched": False})

    return _ok(result, "认证成功")


# ============================================================
# 3) 身份与收费标准
# ============================================================

@router.get("/service_teacher")
async def get_service_teacher_info(db: Session = DatabaseDep):
    """取「联系老师」信息（姓名 + 电话）—— **免认证**。

    认证页（还没登录时）就要能显示并拨打老师电话，所以这个接口不带 session。
    数据来自 pth_teacher 表（管理端维护），小程序端只读启用中的记录。
    """
    teacher = pth.get_service_teacher(db)
    return _ok({
        "name": teacher["name"],
        "phone": teacher["phone"],
    })


@router.get("/identity_options")
async def get_identity_options(
    x_pth_session: Optional[str] = Header(None, alias="X-Pth-Session"),
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """取身份与收费标准列表（前端不写死金额）。

    2026.12.03 起用户不再自选身份，这里主要用于展示收费标准；
    带 X-Pth-Session 时额外返回该人员**已判定**的身份与金额（my_fee）。
    """
    options = pth.get_fee_options(db)
    result = {
        "options": options,
        "default_code": next(
            (o["code"] for o in options if o["is_default"]),
            pth.ID_TYPE_OTHER,
        ),
        "max_material_count": pth.MAX_MATERIAL_COUNT,
    }

    # 已认证 → 附带本人应缴费用
    if x_pth_session:
        try:
            session = pth.read_session(redis_client, x_pth_session)
        except Exception:
            session = None
        if session:
            person = db.query(PthPerson).filter_by(id=session.get("person_id")).first()
            result["my_fee"] = pth.resolve_person_fee(db, person)

    return _ok(result)


# ============================================================
# 4) 认证材料上传
# ============================================================

@router.post("/material/upload")
async def upload_material(
    x_pth_session: Optional[str] = Header(None, alias="X-Pth-Session"),
    files: List[UploadFile] = File(...),
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """上传认证材料（可多张）。

    返回的 ``key`` 是 **MinIO 纯 key**（如 ``pth/material/xxx.jpg``，不含桶名），
    前端把它带到 ``order/create`` 或 ``order/resubmit``。
    """
    _require_session(redis_client, x_pth_session)

    if not files:
        return _err("请选择要上传的材料")
    if len(files) > pth.MAX_MATERIAL_COUNT:
        return _err(f"认证材料最多上传 {pth.MAX_MATERIAL_COUNT} 张")

    results: List[Dict[str, Any]] = []
    uploaded: List[str] = []

    try:
        for f in files:
            if not f or not getattr(f, "filename", None):
                continue

            content = await f.read()
            if not content:
                continue
            if len(content) > PTH_MATERIAL_MAX_BYTES:
                return _err(f"「{f.filename}」超过 {PTH_MATERIAL_MAX_BYTES // (1024 * 1024)}MB")

            ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else "jpg"
            if ext not in PTH_MATERIAL_EXTS:
                return _err(f"不支持的材料格式：.{ext}")

            key = put_pthy_material(content, f.filename, f.content_type)
            uploaded.append(key)
            results.append({
                "key": key,
                "file_name": f.filename,
                "file_size": len(content),
            })
    except ValueError as e:
        return _err(str(e))
    except Exception as e:
        logger.error("[pth] 材料上传失败: %s", e)
        return _err("材料上传失败，请稍后重试")

    if not results:
        return _err("没有可上传的材料")

    return _ok({"materials": results}, f"上传成功，共 {len(results)} 张")


# ============================================================
# 5) 创建 / 更新缴费单
# ============================================================

def _apply_order_payload(
    db: Session,
    order: PthPayinfo,
    session: Dict[str, Any],
    batch: PthBatch,
    person: PthPerson,
) -> Dict[str, Any]:
    """把「名单身份 + 应缴费用」应用到缴费单上（新建或更新都走这里）。

    2026.12.03 起身份**不再由用户选择**：以名单里管理端判定的
    ``pth_person.id_type`` 为准，金额取 ``pth_fee_config``。

    返回 ``{"order":..., "fee":...}``。
    """
    fee_opt = pth.resolve_person_fee(db, person)
    if not fee_opt:
        raise ValueError("收费标准未配置，请联系学校")

    order.o_id_type = fee_opt["code"]
    order.o_id_type_label = fee_opt["label"]
    order.o_money = fee_opt["amount_fen"]
    order.o_body = pth.build_order_body(person, fee_opt["label"], batch)
    order.o_material_count = 0
    order.o_name = person.name or ""
    order.o_id_card = person.id_card or ""
    order.o_phone = session.get("phone") or ""
    if session.get("openid"):
        order.o_openid = session.get("openid")

    db.flush()
    return {"order": order, "fee": fee_opt}


@router.post("/order/create")
async def create_order(
    payload: CreateOrderRequest,
    x_pth_session: Optional[str] = Header(None, alias="X-Pth-Session"),
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """创建（或更新）缴费单。

    身份与金额由**后端按名单判定**（见 `_apply_order_payload`），
    前端不再提交 id_type / material_keys。

    - 同批次同人员已有「有效单」→ 原地更新（换新 o_order_no，规避微信 OUT_TRADE_NO_USED）
    - 没有有效单 → 新建
    """
    session = _require_session(redis_client, x_pth_session)

    batch = pth.get_batch_by_id(db, session.get("o_pc"))
    if not batch:
        return _err("批次信息已失效，请重新认证")

    person = db.query(PthPerson).filter_by(id=session.get("person_id")).first()
    if not person:
        return _err("人员信息已失效，请重新认证")

    order = pth.get_active_order(db, batch.id, person.id)

    try:
        if order:
            # 已有有效单：改单号（旧的未支付单作废），金额按最新收费标准重算
            old_order_no = order.o_order_no
            order.o_order_no = pth.generate_unique_order_no(db)
            order.o_close = 0
            order.o_status = 0
            order.o_trade_no = None
            order.o_paytime = None
            order.o_audit_status = 0
            order.o_audit_remark = None
            order.o_audit_by = None
            order.o_audit_at = None
            db.flush()
            logger.info("[pth] 更新缴费单 %s → %s", old_order_no, order.o_order_no)

            applied = _apply_order_payload(db, order, session, batch, person)
        else:
            order = PthPayinfo(
                o_order_no=pth.generate_unique_order_no(db),
                o_pc=batch.id,
                o_person_id=person.id,
                o_status=0,
                o_tk_status=0,
                o_close=0,
                o_delete=0,
                o_paytype="weixin",
                o_type=5,
                o_money=0,
                o_submit_count=1,
                o_audit_status=0,
                o_material_count=0,
                o_addtime=pth.datetime.now(),
            )
            db.add(order)
            db.flush()

            applied = _apply_order_payload(db, order, session, batch, person)
    except ValueError as e:
        db.rollback()
        return _err(str(e))
    except Exception as e:
        db.rollback()
        logger.error("[pth] 创建缴费单失败: %s", e)
        return _err(f"创建缴费单失败：{e}")

    order = applied["order"]
    fee = applied["fee"]

    return _ok({
        "order_no": order.o_order_no,
        "amount_fen": order.o_money,
        "amount_yuan": round(order.o_money / 100, 2),
        "id_type": fee["code"],
        "id_type_label": fee["label"],
        "submit_count": order.o_submit_count,
        "order": pth.serialize_order(order),
    }, "缴费单已生成")


# ============================================================
# 6) 发起微信支付
# ============================================================

@router.post("/order/prepay")
async def prepay_order(
    payload: PrepayRequest,
    x_pth_session: Optional[str] = Header(None, alias="X-Pth-Session"),
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """生成微信支付参数（pay_params），前端用它调起 wx.requestPayment。"""
    session = _require_session(redis_client, x_pth_session)

    order = pth.get_order_by_no(db, payload.order_no)
    if not order:
        return _err("缴费单不存在，请重新提交")

    # 只能操作本人的单
    if order.o_person_id != session.get("person_id") or order.o_pc != session.get("o_pc"):
        return _err("无权操作该缴费单")

    if order.o_status == 1:
        return _err("您已缴费完成，无需重复缴费")

    if order.o_money <= 0:
        return _err("缴费金额异常，请重新提交")

    openid = _resolve_openid(payload.login_code) or (order.o_openid or "")
    if not openid:
        return _err("获取 openid 失败，请重新进入页面")
    order.o_openid = openid

    wx_pay = WxPayUtil()
    pay_result = wx_pay.create_pay_info(
        openid=openid,
        out_trade_no=order.o_order_no,
        total_fee=order.o_money,
        description=order.o_body or "普通话考试费",
        business_type="pth_payinfo",
    )

    if not pay_result.get("success"):
        msg = " ".join(filter(None, [
            pay_result.get("req_des", ""),
            pay_result.get("error_code", ""),
            pay_result.get("error_desc", ""),
        ])).strip()
        return _err(f"创建支付订单失败：{msg or '请稍后重试'}")

    db.flush()

    return _ok({
        "pay_params": pay_result["pay_params"],
        "order_no": order.o_order_no,
        "amount_fen": order.o_money,
        "amount_yuan": round(order.o_money / 100, 2),
    })


# ============================================================
# 7) 查询支付状态
# ============================================================

@router.get("/order/status")
async def query_order_status(
    order_no: str,
    x_pth_session: Optional[str] = Header(None, alias="X-Pth-Session"),
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """主动查询微信支付状态（处理回调延迟的情况）。

    支付成功后小程序会立刻调本接口：查微信 → 写回 o_status / o_trade_no /
    o_paytime，不必等微信回调。已支付但缺 o_trade_no 的历史单也会补齐，
    否则管理端退款会因「缺少微信支付订单号」失败。
    """
    _require_session(redis_client, x_pth_session)

    order = pth.get_order_by_no(db, order_no)
    if not order:
        return _err("缴费单不存在")

    # 无交易号时可安全按最新收费标准同步金额（有交易号说明已付款，不能改价）
    if (order.o_status or 0) == 0 and not order.o_trade_no:
        pth.sync_unpaid_order_amount(db, order)

    # 未支付，或已支付但缺微信订单号（回调丢失/历史数据）→ 都查一次微信
    need_query = (order.o_status or 0) == 0 or not order.o_trade_no
    if need_query:
        try:
            wx_pay = WxPayUtil()
            result = wx_pay.query_order(order.o_order_no)
            if result.get("success"):
                pth.mark_order_paid(
                    db, order,
                    result.get("transaction_id") or "",
                    result.get("success_time"),
                )
            elif (order.o_status or 0) == 1 and not order.o_trade_no:
                logger.warning(
                    "[pth] 已支付单缺交易号，微信查询未成功 order_no=%s state=%s",
                    order.o_order_no, result.get("trade_state"),
                )
        except Exception as e:
            logger.warning("[pth] 查询支付状态失败: %s", e)

    return _ok(pth.serialize_order(order))


# ============================================================
# 8) 我的报名信息
# ============================================================

@router.get("/my/order")
async def get_my_order(
    x_pth_session: Optional[str] = Header(None, alias="X-Pth-Session"),
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """查询当前认证用户的报名/缴费信息 + 历史记录。

    - 有效单（未关闭未退款未删除）优先取最新一条
    - history 只返回「缴费成功且未退款」的记录（用户侧不展示退款历史）
    """
    session = _require_session(redis_client, x_pth_session)

    batch_id = session.get("o_pc")
    person_id = session.get("person_id")

    active = pth.get_active_order(db, batch_id, person_id)

    # 未支付单按最新收费标准同步金额（已支付单保持历史金额不变）
    pth.sync_unpaid_order_amount(db, active)

    # 历史单：**只展示「缴费成功且未退款」**的记录
    # （已退款/未支付/已关闭的单都不算，用户侧无需感知退款历史）
    history = (
        db.query(PthPayinfo)
        .filter(
            PthPayinfo.o_pc == batch_id,
            PthPayinfo.o_person_id == person_id,
            PthPayinfo.o_status == 1,       # 缴费成功
            PthPayinfo.o_tk_status == 0,    # 未退款
            PthPayinfo.o_delete == 0,
        )
        .order_by(PthPayinfo.o_id.desc())
        .limit(10)
        .all()
    )

    order_info = pth.serialize_order(active)
    materials = pth.serialize_materials(db, active.o_id) if active else []

    person = db.query(PthPerson).filter_by(id=person_id).first()
    batch = db.query(PthBatch).filter_by(id=batch_id).first()
    fee = pth.resolve_person_fee(db, person)
    teacher = pth.get_service_teacher(db)

    return _ok({
        "order": order_info,
        "materials": materials,
        "has_order": active is not None,
        "history": [pth.serialize_order(o) for o in history],
        "person": _serialize_person(person, batch) if person else {},
        "fee": fee,
        "arrive_time": (person.arrive_time if person else "") or "",
        "service_phone": teacher["phone"],
        "service_phone_name": teacher["name"],
    })


# ============================================================
# 9) 被驳回后重新提交
# ============================================================

@router.post("/order/resubmit")
async def resubmit_order(
    payload: ResubmitRequest,
    x_pth_session: Optional[str] = Header(None, alias="X-Pth-Session"),
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """重新生成缴费单（退款后重新缴费场景）。

    2026.12.03 起取消「材料审核 / 驳回重提」流程，本接口仅用于
    **已退款的单子需要重新缴费**时再生成一张新单。

    规则：
    - 必须存在已退款的单（o_tk_status>0）
    - 新建一条**新的**缴费单（新 o_order_no，因为旧单已被微信占用）
    - 身份与金额仍由后端按名单判定
    """
    session = _require_session(redis_client, x_pth_session)

    batch = pth.get_batch_by_id(db, session.get("o_pc"))
    if not batch:
        return _err("批次信息已失效，请重新认证")

    person = db.query(PthPerson).filter_by(id=session.get("person_id")).first()
    if not person:
        return _err("人员信息已失效，请重新认证")

    refunded = (
        db.query(PthPayinfo)
        .filter(
            PthPayinfo.o_pc == batch.id,
            PthPayinfo.o_person_id == person.id,
            PthPayinfo.o_tk_status > 0,
        )
        .order_by(PthPayinfo.o_id.desc())
        .first()
    )
    if not refunded:
        return _err("当前没有需要重新缴费的记录")

    # 已有有效单（未退款）→ 直接更新它，不新建
    active = pth.get_active_order(db, batch.id, person.id)
    try:
        if active:
            old_no = active.o_order_no
            active.o_order_no = pth.generate_unique_order_no(db)
            active.o_status = 0
            active.o_trade_no = None
            active.o_paytime = None
            active.o_audit_status = 0
            active.o_audit_remark = None
            active.o_submit_count = (active.o_submit_count or 1) + 1
            db.flush()
            logger.info("[pth] 重新缴费（更新有效单）%s → %s", old_no, active.o_order_no)
            applied = _apply_order_payload(db, active, session, batch, person)
            order = applied["order"]
        else:
            # 旧单已退款 → 新建一条
            order = PthPayinfo(
                o_order_no=pth.generate_unique_order_no(db),
                o_pc=batch.id,
                o_person_id=person.id,
                o_status=0,
                o_tk_status=0,
                o_close=0,
                o_delete=0,
                o_paytype="weixin",
                o_type=5,
                o_money=0,
                o_submit_count=(refunded.o_submit_count or 1) + 1,
                o_audit_status=0,
                o_material_count=0,
                o_addtime=pth.datetime.now(),
            )
            db.add(order)
            db.flush()

            applied = _apply_order_payload(db, order, session, batch, person)
            order = applied["order"]
            logger.info("[pth] 重新缴费（新建单）order_no=%s", order.o_order_no)
    except ValueError as e:
        db.rollback()
        return _err(str(e))
    except Exception as e:
        db.rollback()
        logger.error("[pth] 重新缴费失败: %s", e)
        return _err(f"重新缴费失败：{e}")

    fee = applied["fee"]
    return _ok({
        "order_no": order.o_order_no,
        "amount_fen": order.o_money,
        "amount_yuan": round(order.o_money / 100, 2),
        "id_type": fee["code"],
        "id_type_label": fee["label"],
        "submit_count": order.o_submit_count,
        "order": pth.serialize_order(order),
    }, "已重新生成缴费单，请完成缴费")


# ============================================================
# 10) 「不是本人」→ 返回联系老师
# ============================================================

@router.post("/report/not_self")
async def report_not_self(
    payload: NotSelfRequest,
    x_pth_session: Optional[str] = Header(None, alias="X-Pth-Session"),
    db: Session = DatabaseDep,
    redis_client=RedisDep,
):
    """「不是本人」：返回联系老师的电话，让用户直接拨打核实。

    前端拿到返回后调 wx.makePhoneCall 拨打该号码。

    注：2026.12.03 起不再落 pth_report 申诉记录
    （管理端「申诉管理」页面已下线，改为「业务教师管理」统一维护联系人）。
    """
    _require_session(redis_client, x_pth_session)

    teacher = pth.get_service_teacher(db)
    logger.info("[pth] 用户反馈「不是本人」，返回联系老师 %s", teacher["name"])

    return _ok({
        "service_phone": teacher["phone"],
        "service_name": teacher["name"],
    }, "请联系老师核实")


__all__ = ["router"]
