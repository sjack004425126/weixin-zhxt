# -*- coding: utf-8 -*-
"""
普通话考试在线缴费 —— 数据模型

表前缀统一用 pth（Pu-Tong-Hua Testing 普通话测试），
与项目内已有前缀风格一致：zs_(招生) / kw_(考务) / zz_(中职) / hp_(反馈)。

表清单
------
pth_batch       批次表（每次 Excel 导入生成一个批次，同时只能有一个 status=1）
pth_person      参加普通话人员名单（Excel 导入）
pth_payinfo     缴费单（业务 + 微信支付流水合并，参照 wxxs_payinfo 的 o_ 字段风格）
pth_material    认证材料（只存 MinIO 纯 key，不含桶名）
pth_fee_config  身份与收费标准
pth_teacher     业务教师（联系老师：姓名/电话/业务类型，小程序端展示）

设计要点
--------
1. pth_payinfo 合并了业务字段与微信支付字段，因此可以直接进
   controllers/wx_pay_callback.py 的 TABLE_MODEL_MAP，走通用回调分支，
   不需要写任何特判（通用分支只认 o_order_no / o_status / o_trade_no / o_paytime）。
2. 「一个批次只有一个单子」由数据库过滤唯一索引 UX_pth_payinfo_pc_person 保证：
       UNIQUE (o_pc, o_person_id) WHERE o_close=0 AND o_tk_status=0 AND o_delete=0
   已退款 / 已关闭 / 已删除的历史单不占用名额。
3. o_money 一律存「分」（注意 wxxs_payinfo 存的是元，别照抄）。
"""
from datetime import datetime

from sqlalchemy import (
    Column, Integer, String, DateTime, Text,
    Boolean, Index, UniqueConstraint,
)

from init.database_optimized import Base


class PthBatch(Base):
    """普通话考试批次表

    每次 Excel 导入生成一个批次；同一时刻只允许一个 status=1（当前启用批次）。
    小程序侧认证只匹配「当前启用批次」的名单。
    """
    __tablename__ = 'pth_batch'
    __table_args__ = {'implicit_returning': False}

    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    batch_no = Column(String(50), nullable=False, unique=True, index=True,
                       comment='批次号，如 PTY20261128001')
    batch_name = Column(String(100), nullable=True, comment='批次名称，如 2026年秋季普通话测试')
    status = Column(Integer, nullable=False, default=0, index=True,
                    comment='批次状态：0=未启用 1=当前启用 2=已关闭')
    person_count = Column(Integer, nullable=False, default=0, comment='导入人数')
    file_name = Column(String(255), nullable=True, comment='原始 Excel 文件名')
    remark = Column(String(500), nullable=True, comment='备注')
    created_by = Column(String(50), nullable=True, comment='导入人')
    created_at = Column(DateTime, nullable=False, default=datetime.now, comment='创建时间')
    updated_at = Column(DateTime, nullable=False, default=datetime.now, onupdate=datetime.now,
                        comment='更新时间')

    def __repr__(self):
        return f'<PthBatch {self.batch_no} status={self.status}>'


class PthPerson(Base):
    """普通话考试人员名单（Excel 导入）

    手机号归一化后（纯 11 位、剥离 +86）存储，认证时按以下顺序匹配：
        1. phone == 认证手机号            → 本人缴费
        2. phone_backup == 认证手机号     → 家长/联系人代缴
        3. 都不匹配 → 拒绝（不允许名单外缴费）
    """
    __tablename__ = 'pth_person'
    __table_args__ = (
        Index('ix_pth_person_pc_phone', 'o_pc', 'phone'),
        Index('ix_pth_person_pc_backup', 'o_pc', 'phone_backup'),
        UniqueConstraint('o_pc', 'phone', name='UX_pth_person_pc_phone'),
        {'implicit_returning': False},
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    o_pc = Column(Integer, nullable=False, comment='批次id → pth_batch.id')
    name = Column(String(50), nullable=False, comment='考生姓名')
    phone = Column(String(20), nullable=False, comment='联系电话（归一化纯11位，认证匹配依据）')
    phone_backup = Column(String(20), nullable=True, comment='备用手机（旧模板列，新报名表无对应字段）')
    id_card = Column(String(18), nullable=True, comment='证件编号（身份证号）')
    gender = Column(String(4), nullable=True, comment='考生性别')

    # ---- 新报名基本信息表字段（2026.10.30 版，17 列全覆盖）----
    exam_no = Column(String(50), nullable=True, index=True, comment='准考证号')
    arrive_time = Column(String(20), nullable=True, comment='到场时间（如 09:00）')
    occupation = Column(String(100), nullable=True, comment='从事职业')
    work_unit = Column(String(200), nullable=True, comment='所在单位')
    nation = Column(String(20), nullable=True, comment='考生民族')
    student_no = Column(String(50), nullable=True, comment='考生学号')
    department = Column(String(100), nullable=True, comment='考生院系')
    class_name = Column(String(100), nullable=True, comment='班级')
    birth_place = Column(String(200), nullable=True, comment='出生地')
    province = Column(String(50), nullable=True, comment='常住省份')
    city = Column(String(100), nullable=True, comment='常住城市')
    district = Column(String(100), nullable=True, comment='常住区县')
    mailing_address = Column(String(300), nullable=True, comment='邮寄地址')

    org_name = Column(String(100), nullable=True, comment='单位/班级/院系（旧字段，保留兼容）')
    id_type = Column(String(20), nullable=True,
                     comment='Excel 预填身份，仅作默认预填，用户可自行更改（旧字段）')
    row_no = Column(Integer, nullable=True, comment='Excel 行号（回溯用）')
    remark = Column(String(500), nullable=True, comment='备注')
    created_at = Column(DateTime, nullable=False, default=datetime.now, comment='创建时间')

    def __repr__(self):
        return f'<PthPerson {self.name}-{self.phone}>'


class PthPayinfo(Base):
    """普通话缴费单（业务字段 + 微信支付字段合并）

    状态语义
    --------
    o_status       支付状态：0=未支付 1=已支付
    o_tk_status    退款状态：0=未退款 1=退款中 2=已退款
    o_close        关闭状态：0=未关闭 1=已关闭
    o_delete       删除标记：0=未删除 1=已删除
    o_audit_status 审核状态：0=待审核 1=审核通过 2=已驳回（管理端项目写）

    「有效单」判定 = o_close=0 AND o_tk_status=0 AND o_delete=0
    只有有效单占用「同一批次同一人员唯一」的名额（UX_pth_payinfo_pc_person）。

    单据流转
    --------
    创建(未支付) → 微信付款 → 已支付 → 管理端审核 → 通过 / 驳回
    驳回 → 管理员退款（o_tk_status=1→2）→ 用户重新提交（新建一条新单，新 o_order_no）
    """
    __tablename__ = 'pth_payinfo'
    __table_args__ = (
        Index('ix_pth_payinfo_pc_status', 'o_pc', 'o_status', 'o_audit_status'),
        Index('ix_pth_payinfo_phone', 'o_phone'),
        {'implicit_returning': False},
    )

    # ---------- 主键与订单 ----------
    o_id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    o_order_no = Column(String(50), nullable=False, unique=True, index=True,
                        comment='商户订单号（本地系统单号：固定前缀+日期+随机数）')
    o_trade_no = Column(String(50), nullable=True, comment='微信支付订单号')
    o_body = Column(String(100), nullable=True, comment='订单描述')
    o_money = Column(Integer, nullable=False, default=0, comment='支付金额（单位：分）')
    o_paytype = Column(String(18), nullable=False, default='weixin', comment='支付类型')
    o_type = Column(Integer, nullable=False, default=5, comment='订单类型：5=小程序')
    o_status = Column(Integer, nullable=False, default=0, comment='支付状态：0=未支付 1=已支付')
    o_tk_status = Column(Integer, nullable=False, default=0, comment='退款状态：0=未退款 1=退款中 2=已退款')
    o_close = Column(Integer, nullable=False, default=0, comment='关闭状态：0=未关闭 1=已关闭')
    o_delete = Column(Integer, nullable=False, default=0, comment='删除标记：0=未删除 1=已删除')
    o_addtime = Column(DateTime, nullable=False, default=datetime.now, comment='创建时间')
    o_paytime = Column(DateTime, nullable=True, comment='支付时间')

    # ---------- 本业务扩展字段 ----------
    o_pc = Column(Integer, nullable=False, comment='批次id → pth_batch.id')
    o_person_id = Column(Integer, nullable=False, comment='人员id → pth_person.id')
    o_name = Column(String(50), nullable=True, comment='姓名快照')
    o_phone = Column(String(20), nullable=True, comment='缴费人手机号')
    o_id_card = Column(String(18), nullable=True, comment='身份证号快照')
    o_openid = Column(String(100), nullable=True, comment='缴费人openid')
    o_id_type = Column(String(20), nullable=True,
                       comment='身份：middle_school/college/teacher/other')
    o_id_type_label = Column(String(50), nullable=True, comment='身份中文快照')
    o_material_count = Column(Integer, nullable=False, default=0, comment='当前生效材料张数')
    o_submit_count = Column(Integer, nullable=False, default=1, comment='提交次数（驳回后重提累加）')
    o_audit_status = Column(Integer, nullable=False, default=0,
                            comment='审核状态：0=待审核 1=审核通过 2=已驳回（管理端写）')
    o_audit_remark = Column(String(500), nullable=True, comment='驳回原因（管理端写）')
    o_audit_by = Column(String(50), nullable=True, comment='审核人（管理端写）')
    o_audit_at = Column(DateTime, nullable=True, comment='审核时间（管理端写）')
    o_refund_no = Column(String(50), nullable=True, comment='微信退款单号 out_refund_no')
    o_refund_fee = Column(Integer, nullable=True, comment='退款金额（分）')
    o_refund_time = Column(DateTime, nullable=True, comment='退款完成时间')
    o_refund_reason = Column(String(500), nullable=True, comment='退款原因')

    def __repr__(self):
        return f'<PthPayinfo {self.o_order_no} status={self.o_status} audit={self.o_audit_status}>'


class PthMaterial(Base):
    """普通话缴费认证材料

    object_key 只存 MinIO 纯 key（形如 pth/material/<uuid>.jpg），**不含桶名**。
    展示时用 minio_service.resolve_url(object_key) 生成 SigV4 预签名 URL。

    每次提交都留档：旧材料 is_current=0，新材料 is_current=1；
    pth_payinfo.o_material_count 只计当前生效的。
    """
    __tablename__ = 'pth_material'
    __table_args__ = (
        Index('ix_pth_material_pay_id', 'pay_id', 'is_current', 'sort_order'),
        {'implicit_returning': False},
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    pay_id = Column(Integer, nullable=False, comment='缴费单id → pth_payinfo.o_id')
    o_pc = Column(Integer, nullable=False, comment='批次id（冗余，便于按批次查）')
    person_id = Column(Integer, nullable=False, comment='人员id（冗余）')
    object_key = Column(String(300), nullable=False, comment='MinIO纯key，如 pth/material/xxx.jpg（不含桶名）')
    file_name = Column(String(255), nullable=True, comment='原始文件名')
    file_size = Column(Integer, nullable=True, comment='文件字节数')
    content_type = Column(String(100), nullable=True, comment='MIME类型')
    sort_order = Column(Integer, nullable=False, default=0, comment='展示顺序')
    is_current = Column(Integer, nullable=False, default=1, comment='1=当前生效 0=历史版本')
    submit_round = Column(Integer, nullable=False, default=1, comment='第几次提交')
    created_at = Column(DateTime, nullable=False, default=datetime.now, comment='创建时间')

    def __repr__(self):
        return f'<PthMaterial pay_id={self.pay_id} key={self.object_key}>'


class PthFeeConfig(Base):
    """普通话考试身份与收费标准

    金额存表里，前端不写死；管理员可随时调整。

    2026.12.03 起小程序端**不再上传认证材料、不再审核**：
    身份由管理端导入名单时按「从事职业」列判定并落库到 ``pth_person.id_type``，
    本表只提供 code/label/amount_fen 供小程序展示应缴费用。
    ``need_material`` 字段保留（管理端仍可维护），但小程序不再据此阻断缴费。

    match_keywords —— 管理端新增（2026.12.03）
    ---------------------------------------------------
    「从事职业」列 → 身份的匹配关键词（逗号分隔多个）。
    由**管理端**导入名单时使用（按关键词长度降序匹配，先命中者胜出）。
    小程序端只读取 code/label/amount_fen/is_default，不依赖此列。
    """
    __tablename__ = 'pth_fee_config'
    __table_args__ = {'implicit_returning': False}

    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    code = Column(String(20), nullable=False, unique=True, index=True,
                  comment='身份编码：middle_school/college/teacher/other')
    label = Column(String(50), nullable=False, comment='身份中文名')
    amount_fen = Column(Integer, nullable=False, default=0, comment='金额（单位：分）')
    need_material = Column(Integer, nullable=False, default=0, comment='是否必须上传认证材料：0=否 1=是')
    match_keywords = Column(String(500), nullable=True,
                             comment='从事职业匹配关键词（逗号分隔多个，管理端导入用）')
    is_default = Column(Integer, nullable=False, default=0, comment='是否默认选中：0=否 1=是')
    sort_order = Column(Integer, nullable=False, default=0, comment='排序号')
    is_active = Column(Integer, nullable=False, default=1, index=True, comment='是否启用：1=启用 0=停用')
    remark = Column(String(500), nullable=True, comment='备注')
    created_at = Column(DateTime, nullable=False, default=datetime.now, comment='创建时间')
    updated_at = Column(DateTime, nullable=False, default=datetime.now, onupdate=datetime.now,
                        comment='更新时间')

    def __repr__(self):
        return f'<PthFeeConfig {self.code}={self.amount_fen}>'


class PthTeacher(Base):
    """普通话考试业务教师（联系老师）

    与管理端 zhxt 的 putonghua_models.py 保持一致（两个项目共用同一个 OA 库）。

    管理员在管理端维护，小程序端拉启用中的展示给用户：
    用户报名信息有误时可直接拨打对应老师的电话。
    """
    __tablename__ = 'pth_teacher'
    __table_args__ = (
        Index('ix_pth_teacher_active_sort', 'is_active', 'sort_order'),
        {'implicit_returning': False},
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment='主键ID')
    name = Column(String(50), nullable=False, comment='教师姓名，如 王老师')
    phone = Column(String(20), nullable=False, index=True, comment='联系电话（手机号）')
    biz_type = Column(String(50), nullable=False, default='teacher_exam', index=True,
                      comment='业务类型编码：teacher_exam/teacher_score/teacher_other')
    biz_label = Column(String(50), nullable=True, comment='业务类型中文名（展示用）')
    remark = Column(String(500), nullable=True, comment='备注')
    sort_order = Column(Integer, nullable=False, default=0, comment='排序号（小的靠前）')
    is_active = Column(Integer, nullable=False, default=1, index=True, comment='是否启用：1=启用 0=停用')
    created_at = Column(DateTime, nullable=False, default=datetime.now, comment='创建时间')
    updated_at = Column(DateTime, nullable=False, default=datetime.now, onupdate=datetime.now,
                        comment='更新时间')

    def __repr__(self):
        return f'<PthTeacher {self.name}-{self.phone}-{self.biz_type}>'


__all__ = [
    'PthBatch',
    'PthPerson',
    'PthPayinfo',
    'PthMaterial',
    'PthFeeConfig',
    'PthTeacher',
]
