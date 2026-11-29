-- ============================================================
-- 普通话在线缴费模块 建表脚本
-- 创建日期: 2026-11-28
-- 库: MSSQL (DA)
--
-- 表清单:
--   pth_batch       批次表（每次 Excel 导入生成一个批次）
--   pth_person      参加普通话人员名单（Excel 导入）
--   pth_payinfo     缴费单（业务 + 微信支付流水合并，参照 wxxs_payinfo 设计）
--   pth_material    认证材料（MinIO 纯 key）
--   pth_fee_config  身份与收费标准
--   pth_report      「不是本人」申诉记录
--
-- 重要约定:
--   1. o_money 一律存「分」（与 wx_xwyy_payinfo 一致；注意 wxxs_payinfo 存的是元）
--   2. o_order_no 为本地系统单号：固定前缀 + yyyymmddHHMMSS + 4 位随机数
--   3. pth_payinfo 上有过滤唯一索引 UX_pth_payinfo_pc_person：
--      同一批次同一人员「未关闭 + 未退款 + 未删除」时只能有一条单子。
--      已退款 / 已关闭 / 已删除的旧单不占用名额。
--   4. pth_material.object_key 只存 MinIO 纯 key（如 pth/material/<uuid>.jpg），不含桶名
-- ============================================================

-- ------------------------------------------------------------
-- pth_batch 批次表
-- ------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.objects WHERE object_id = OBJECT_ID(N'[dbo].[pth_batch]') AND type in (N'U'))
BEGIN
    CREATE TABLE [dbo].[pth_batch] (
        [id]            int IDENTITY(1,1) NOT NULL,
        [batch_no]      varchar(50)   COLLATE Chinese_PRC_CI_AS NOT NULL,  -- 批次号，如 PTY20261128001
        [batch_name]    varchar(100)  COLLATE Chinese_PRC_CI_AS NULL,      -- 批次名称
        [status]        int            NOT NULL DEFAULT 0,                  -- 0=未启用 1=当前启用 2=已关闭
        [person_count]  int            NOT NULL DEFAULT 0,                  -- 导入人数
        [file_name]     varchar(255)  COLLATE Chinese_PRC_CI_AS NULL,      -- 原始 Excel 文件名
        [remark]        varchar(500)  COLLATE Chinese_PRC_CI_AS NULL,
        [created_by]    varchar(50)   COLLATE Chinese_PRC_CI_AS NULL,
        [created_at]    datetime       NOT NULL DEFAULT GETDATE(),
        [updated_at]    datetime       NOT NULL DEFAULT GETDATE(),
        CONSTRAINT [PK_pth_batch] PRIMARY KEY CLUSTERED ([id]),
        CONSTRAINT [UQ_pth_batch_no] UNIQUE ([batch_no])
    )
    ON [PRIMARY]

    EXEC sp_addextendedproperty 'MS_Description', '普通话考试批次表', 'SCHEMA', 'dbo', 'TABLE', 'pth_batch';
    EXEC sp_addextendedproperty 'MS_Description', '批次号（固定前缀+日期+随机数）', 'SCHEMA', 'dbo', 'TABLE', 'pth_batch', 'COLUMN', 'batch_no';
    EXEC sp_addextendedproperty 'MS_Description', '批次状态：0=未启用 1=当前启用 2=已关闭', 'SCHEMA', 'dbo', 'TABLE', 'pth_batch', 'COLUMN', 'status';
    EXEC sp_addextendedproperty 'MS_Description', '导入人数', 'SCHEMA', 'dbo', 'TABLE', 'pth_batch', 'COLUMN', 'person_count';

    PRINT '表 pth_batch 创建成功';
END
ELSE
BEGIN
    PRINT '表 pth_batch 已存在，跳过创建';
END
GO

-- ------------------------------------------------------------
-- pth_person 参加普通话人员名单
-- ------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.objects WHERE object_id = OBJECT_ID(N'[dbo].[pth_person]') AND type in (N'U'))
BEGIN
    CREATE TABLE [dbo].[pth_person] (
        [id]            int IDENTITY(1,1) NOT NULL,
        [o_pc]          int            NOT NULL,                          -- 批次 id → pth_batch.id
        [name]          varchar(50)   COLLATE Chinese_PRC_CI_AS NOT NULL,  -- 姓名
        [phone]         varchar(20)   COLLATE Chinese_PRC_CI_AS NOT NULL,  -- 本人手机号（归一化纯11位）
        [phone_backup]  varchar(20)   COLLATE Chinese_PRC_CI_AS NULL,      -- 联系人/家长手机号（家长代缴匹配用）
        [id_card]       varchar(18)   COLLATE Chinese_PRC_CI_AS NULL,      -- 身份证号
        [gender]        varchar(4)    COLLATE Chinese_PRC_CI_AS NULL,      -- 性别
        [org_name]      varchar(100)  COLLATE Chinese_PRC_CI_AS NULL,      -- 单位/班级/院系
        [id_type]       varchar(20)   COLLATE Chinese_PRC_CI_AS NULL,      -- Excel 预填身份（仅默认预填，用户可改）
        [row_no]        int            NULL,                              -- Excel 行号（回溯用）
        [remark]        varchar(500)  COLLATE Chinese_PRC_CI_AS NULL,
        [created_at]    datetime       NOT NULL DEFAULT GETDATE(),
        CONSTRAINT [PK_pth_person] PRIMARY KEY CLUSTERED ([id])
    )
    ON [PRIMARY]

    EXEC sp_addextendedproperty 'MS_Description', '普通话考试人员名单表（Excel 导入）', 'SCHEMA', 'dbo', 'TABLE', 'pth_person';
    EXEC sp_addextendedproperty 'MS_Description', '批次id', 'SCHEMA', 'dbo', 'TABLE', 'pth_person', 'COLUMN', 'o_pc';
    EXEC sp_addextendedproperty 'MS_Description', '本人手机号（归一化纯11位，认证匹配依据）', 'SCHEMA', 'dbo', 'TABLE', 'pth_person', 'COLUMN', 'phone';
    EXEC sp_addextendedproperty 'MS_Description', '联系人/家长手机号（家长代缴匹配用）', 'SCHEMA', 'dbo', 'TABLE', 'pth_person', 'COLUMN', 'phone_backup';
    EXEC sp_addextendedproperty 'MS_Description', 'Excel 预填身份，仅作默认预填，用户可自行更改', 'SCHEMA', 'dbo', 'TABLE', 'pth_person', 'COLUMN', 'id_type';

    PRINT '表 pth_person 创建成功';
END
ELSE
BEGIN
    PRINT '表 pth_person 已存在，跳过创建';
END
GO

-- ------------------------------------------------------------
-- pth_payinfo 缴费单（业务 + 微信支付流水合并）
-- ------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.objects WHERE object_id = OBJECT_ID(N'[dbo].[pth_payinfo]') AND type in (N'U'))
BEGIN
    CREATE TABLE [dbo].[pth_payinfo] (
        [o_id]            int IDENTITY(1,1) NOT NULL,
        [o_order_no]      varchar(50)   COLLATE Chinese_PRC_CI_AS NOT NULL,  -- 商户订单号（本地系统单号）
        [o_trade_no]      varchar(50)   COLLATE Chinese_PRC_CI_AS NULL,      -- 微信支付订单号
        [o_body]          varchar(100)  COLLATE Chinese_PRC_CI_AS NULL,      -- 订单描述
        [o_money]         int            NOT NULL DEFAULT 0,                  -- 支付金额（单位：分）
        [o_paytype]       varchar(18)   COLLATE Chinese_PRC_CI_AS NOT NULL DEFAULT 'weixin',
        [o_type]          int            NOT NULL DEFAULT 5,                  -- 订单类型：5=小程序
        [o_status]        int            NOT NULL DEFAULT 0,                  -- 支付状态：0=未支付 1=已支付
        [o_tk_status]     int            NOT NULL DEFAULT 0,                  -- 退款状态：0=未退款 1=退款中 2=已退款
        [o_close]         int            NOT NULL DEFAULT 0,                  -- 关闭状态：0=未关闭 1=已关闭
        [o_delete]        int            NOT NULL DEFAULT 0,                  -- 删除标记：0=未删除 1=已删除
        [o_addtime]       datetime       NOT NULL DEFAULT GETDATE(),
        [o_paytime]       datetime       NULL,                                -- 支付时间
        -- ---- 本业务扩展字段 ----
        [o_pc]            int            NOT NULL,                            -- 批次id → pth_batch.id
        [o_person_id]     int            NOT NULL,                            -- 人员id → pth_person.id
        [o_name]          varchar(50)   COLLATE Chinese_PRC_CI_AS NULL,       -- 姓名快照
        [o_phone]         varchar(20)   COLLATE Chinese_PRC_CI_AS NULL,       -- 缴费人手机号
        [o_id_card]       varchar(18)   COLLATE Chinese_PRC_CI_AS NULL,       -- 身份证号快照
        [o_openid]        varchar(100)  COLLATE Chinese_PRC_CI_AS NULL,       -- 缴费人openid
        [o_id_type]       varchar(20)   COLLATE Chinese_PRC_CI_AS NULL,       -- 身份：middle_school/college/teacher/other
        [o_id_type_label] varchar(50)   COLLATE Chinese_PRC_CI_AS NULL,       -- 身份中文快照
        [o_material_count] int           NOT NULL DEFAULT 0,                  -- 当前生效材料张数
        [o_submit_count]  int           NOT NULL DEFAULT 1,                  -- 提交次数（驳回后重提累加）
        [o_audit_status]  int           NOT NULL DEFAULT 0,                  -- 审核状态：0=待审核 1=审核通过 2=已驳回（管理端写）
        [o_audit_remark]  varchar(500) COLLATE Chinese_PRC_CI_AS NULL,       -- 驳回原因（管理端写）
        [o_audit_by]      varchar(50)   COLLATE Chinese_PRC_CI_AS NULL,       -- 审核人（管理端写）
        [o_audit_at]      datetime      NULL,                                -- 审核时间（管理端写）
        [o_refund_no]     varchar(50)   COLLATE Chinese_PRC_CI_AS NULL,       -- 微信退款单号 out_refund_no
        [o_refund_fee]    int           NULL,                                -- 退款金额（分）
        [o_refund_time]   datetime      NULL,                                -- 退款完成时间
        [o_refund_reason] varchar(500)  COLLATE Chinese_PRC_CI_AS NULL,       -- 退款原因
        CONSTRAINT [PK_pth_payinfo] PRIMARY KEY CLUSTERED ([o_id]),
        CONSTRAINT [UQ_pth_payinfo_order_no] UNIQUE ([o_order_no])
    )
    ON [PRIMARY]

    EXEC sp_addextendedproperty 'MS_Description', '普通话缴费单表（业务+微信支付流水合并）', 'SCHEMA', 'dbo', 'TABLE', 'pth_payinfo';
    EXEC sp_addextendedproperty 'MS_Description', '商户订单号（本地系统单号：固定前缀+日期+随机数）', 'SCHEMA', 'dbo', 'TABLE', 'pth_payinfo', 'COLUMN', 'o_order_no';
    EXEC sp_addextendedproperty 'MS_Description', '支付金额（单位：分）', 'SCHEMA', 'dbo', 'TABLE', 'pth_payinfo', 'COLUMN', 'o_money';
    EXEC sp_addextendedproperty 'MS_Description', '支付状态：0=未支付 1=已支付', 'SCHEMA', 'dbo', 'TABLE', 'pth_payinfo', 'COLUMN', 'o_status';
    EXEC sp_addextendedproperty 'MS_Description', '退款状态：0=未退款 1=退款中 2=已退款', 'SCHEMA', 'dbo', 'TABLE', 'pth_payinfo', 'COLUMN', 'o_tk_status';
    EXEC sp_addextendedproperty 'MS_Description', '关闭状态：0=未关闭 1=已关闭', 'SCHEMA', 'dbo', 'TABLE', 'pth_payinfo', 'COLUMN', 'o_close';
    EXEC sp_addextendedproperty 'MS_Description', '审核状态：0=待审核 1=审核通过 2=已驳回', 'SCHEMA', 'dbo', 'TABLE', 'pth_payinfo', 'COLUMN', 'o_audit_status';
    EXEC sp_addextendedproperty 'MS_Description', '身份：middle_school/college/teacher/other', 'SCHEMA', 'dbo', 'TABLE', 'pth_payinfo', 'COLUMN', 'o_id_type';

    PRINT '表 pth_payinfo 创建成功';
END
ELSE
BEGIN
    PRINT '表 pth_payinfo 已存在，跳过创建';
END
GO

-- ------------------------------------------------------------
-- pth_material 认证材料
-- ------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.objects WHERE object_id = OBJECT_ID(N'[dbo].[pth_material]') AND type in (N'U'))
BEGIN
    CREATE TABLE [dbo].[pth_material] (
        [id]            int IDENTITY(1,1) NOT NULL,
        [pay_id]        int            NOT NULL,                            -- → pth_payinfo.o_id
        [o_pc]          int            NOT NULL,                            -- 批次id（冗余）
        [person_id]     int            NOT NULL,                            -- 人员id（冗余）
        [object_key]    varchar(300)  COLLATE Chinese_PRC_CI_AS NOT NULL,  -- MinIO 纯 key，如 pth/material/<uuid>.jpg（不含桶名）
        [file_name]     varchar(255)  COLLATE Chinese_PRC_CI_AS NULL,       -- 原始文件名
        [file_size]     int            NULL,                                -- 文件字节数
        [content_type]  varchar(100)  COLLATE Chinese_PRC_CI_AS NULL,       -- MIME
        [sort_order]    int            NOT NULL DEFAULT 0,                  -- 展示顺序
        [is_current]    int            NOT NULL DEFAULT 1,                  -- 1=当前生效 0=历史版本
        [submit_round]  int            NOT NULL DEFAULT 1,                  -- 第几次提交
        [created_at]    datetime       NOT NULL DEFAULT GETDATE(),
        CONSTRAINT [PK_pth_material] PRIMARY KEY CLUSTERED ([id])
    )
    ON [PRIMARY]

    EXEC sp_addextendedproperty 'MS_Description', '普通话缴费认证材料表', 'SCHEMA', 'dbo', 'TABLE', 'pth_material';
    EXEC sp_addextendedproperty 'MS_Description', 'MinIO 纯 key（不含桶名），如 pth/material/xxx.jpg', 'SCHEMA', 'dbo', 'TABLE', 'pth_material', 'COLUMN', 'object_key';

    PRINT '表 pth_material 创建成功';
END
ELSE
BEGIN
    PRINT '表 pth_material 已存在，跳过创建';
END
GO

-- ------------------------------------------------------------
-- pth_fee_config 身份与收费标准
-- ------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.objects WHERE object_id = OBJECT_ID(N'[dbo].[pth_fee_config]') AND type in (N'U'))
BEGIN
    CREATE TABLE [dbo].[pth_fee_config] (
        [id]            int IDENTITY(1,1) NOT NULL,
        [code]          varchar(20)   COLLATE Chinese_PRC_CI_AS NOT NULL,  -- middle_school/college/teacher/other
        [label]         varchar(50)   COLLATE Chinese_PRC_CI_AS NOT NULL,  -- 身份中文
        [amount_fen]    int            NOT NULL DEFAULT 0,                  -- 金额（分）
        [need_material] int            NOT NULL DEFAULT 0,                  -- 是否必须上传认证材料：0=否 1=是
        [is_default]    int            NOT NULL DEFAULT 0,                  -- 是否默认选中：0=否 1=是
        [sort_order]    int            NOT NULL DEFAULT 0,                  -- 排序
        [is_active]     int            NOT NULL DEFAULT 1,                  -- 是否启用
        [remark]        varchar(500)  COLLATE Chinese_PRC_CI_AS NULL,
        [created_at]    datetime       NOT NULL DEFAULT GETDATE(),
        [updated_at]    datetime       NOT NULL DEFAULT GETDATE(),
        CONSTRAINT [PK_pth_fee_config] PRIMARY KEY CLUSTERED ([id]),
        CONSTRAINT [UQ_pth_fee_config_code] UNIQUE ([code])
    )
    ON [PRIMARY]

    EXEC sp_addextendedproperty 'MS_Description', '普通话考试身份与收费标准表', 'SCHEMA', 'dbo', 'TABLE', 'pth_fee_config';
    EXEC sp_addextendedproperty 'MS_Description', '金额（单位：分）', 'SCHEMA', 'dbo', 'TABLE', 'pth_fee_config', 'COLUMN', 'amount_fen';
    EXEC sp_addextendedproperty 'MS_Description', '是否必须上传认证材料：0=否 1=是', 'SCHEMA', 'dbo', 'TABLE', 'pth_fee_config', 'COLUMN', 'need_material';
    EXEC sp_addextendedproperty 'MS_Description', '是否默认选中：0=否 1=是', 'SCHEMA', 'dbo', 'TABLE', 'pth_fee_config', 'COLUMN', 'is_default';

    PRINT '表 pth_fee_config 创建成功';
END
ELSE
BEGIN
    PRINT '表 pth_fee_config 已存在，跳过创建';
END
GO

-- ------------------------------------------------------------
-- pth_report 「不是本人」申诉记录
-- ------------------------------------------------------------
IF NOT EXISTS (SELECT * FROM sys.objects WHERE object_id = OBJECT_ID(N'[dbo].[pth_report]') AND type in (N'U'))
BEGIN
    CREATE TABLE [dbo].[pth_report] (
        [id]            int IDENTITY(1,1) NOT NULL,
        [o_pc]          int            NULL,                                -- 批次id
        [phone]         varchar(20)   COLLATE Chinese_PRC_CI_AS NULL,       -- 认证手机号
        [name]          varchar(50)   COLLATE Chinese_PRC_CI_AS NULL,       -- 匹配到的姓名
        [reason]        varchar(500)  COLLATE Chinese_PRC_CI_AS NULL,       -- 申诉原因
        [note]          varchar(500)  COLLATE Chinese_PRC_CI_AS NULL,       -- 备注
        [handled]       int            NOT NULL DEFAULT 0,                  -- 0=未处理 1=已处理
        [handled_by]    varchar(50)   COLLATE Chinese_PRC_CI_AS NULL,
        [handled_at]    datetime       NULL,
        [created_at]    datetime       NOT NULL DEFAULT GETDATE(),
        CONSTRAINT [PK_pth_report] PRIMARY KEY CLUSTERED ([id])
    )
    ON [PRIMARY]

    EXEC sp_addextendedproperty 'MS_Description', '普通话缴费「不是本人」申诉记录表', 'SCHEMA', 'dbo', 'TABLE', 'pth_report';

    PRINT '表 pth_report 创建成功';
END
ELSE
BEGIN
    PRINT '表 pth_report 已存在，跳过创建';
END
GO

-- ============================================================
-- 索引
-- ============================================================

-- pth_person：批次 + 手机号（认证匹配主路径）
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'IX_pth_person_pc_phone' AND object_id = OBJECT_ID(N'[dbo].[pth_person]'))
BEGIN
    CREATE INDEX [IX_pth_person_pc_phone] ON [dbo].[pth_person] ([o_pc], [phone]);
    PRINT '索引 IX_pth_person_pc_phone 创建成功';
END
GO

-- pth_person：批次 + 备用手机号（家长代缴匹配）
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'IX_pth_person_pc_backup' AND object_id = OBJECT_ID(N'[dbo].[pth_person]'))
BEGIN
    CREATE INDEX [IX_pth_person_pc_backup] ON [dbo].[pth_person] ([o_pc], [phone_backup]);
    PRINT '索引 IX_pth_person_pc_backup 创建成功';
END
GO

-- pth_person：同批次手机号唯一（重复导入做 upsert）
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'UX_pth_person_pc_phone' AND object_id = OBJECT_ID(N'[dbo].[pth_person]'))
BEGIN
    CREATE UNIQUE INDEX [UX_pth_person_pc_phone] ON [dbo].[pth_person] ([o_pc], [phone]);
    PRINT '索引 UX_pth_person_pc_phone 创建成功';
END
GO

-- pth_payinfo：过滤唯一索引 —— 同一批次同一人员只能有一条「有效」单子
--   有效 = 未关闭(o_close=0) 且 未退款(o_tk_status=0) 且 未删除(o_delete=0)
--   已退款 / 已关闭 / 已删除 的历史单不占用名额
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'UX_pth_payinfo_pc_person' AND object_id = OBJECT_ID(N'[dbo].[pth_payinfo]'))
BEGIN
    CREATE UNIQUE INDEX [UX_pth_payinfo_pc_person]
    ON [dbo].[pth_payinfo] ([o_pc], [o_person_id])
    WHERE [o_close] = 0 AND [o_tk_status] = 0 AND [o_delete] = 0;
    PRINT '索引 UX_pth_payinfo_pc_person 创建成功';
END
GO

-- pth_payinfo：按批次查有效单
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'IX_pth_payinfo_pc_status' AND object_id = OBJECT_ID(N'[dbo].[pth_payinfo]'))
BEGIN
    CREATE INDEX [IX_pth_payinfo_pc_status] ON [dbo].[pth_payinfo] ([o_pc], [o_status], [o_audit_status]);
    PRINT '索引 IX_pth_payinfo_pc_status 创建成功';
END
GO

-- pth_payinfo：按手机号查（我的报名）
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'IX_pth_payinfo_phone' AND object_id = OBJECT_ID(N'[dbo].[pth_payinfo]'))
BEGIN
    CREATE INDEX [IX_pth_payinfo_phone] ON [dbo].[pth_payinfo] ([o_phone]);
    PRINT '索引 IX_pth_payinfo_phone 创建成功';
END
GO

-- pth_material：按缴费单查材料
IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = 'IX_pth_material_pay_id' AND object_id = OBJECT_ID(N'[dbo].[pth_material]'))
BEGIN
    CREATE INDEX [IX_pth_material_pay_id] ON [dbo].[pth_material] ([pay_id], [is_current], [sort_order]);
    PRINT '索引 IX_pth_material_pay_id 创建成功';
END
GO

-- ============================================================
-- 种子数据：收费标准
-- ============================================================
IF NOT EXISTS (SELECT 1 FROM [dbo].[pth_fee_config] WHERE [code] = 'middle_school')
BEGIN
    INSERT INTO [dbo].[pth_fee_config] ([code], [label], [amount_fen], [need_material], [is_default], [sort_order], [is_active], [remark])
    VALUES
        ('middle_school', '中学生',     1500, 0, 0, 1, 1, '中学生 15 元/人次'),
        ('college',      '大中专学生', 2000, 0, 0, 2, 1, '大中专学生 20 元/人次'),
        ('teacher',      '教师',       3500, 0, 0, 3, 1, '教师 35 元/人次'),
        ('other',        '其他人员',   5000, 1, 1, 4, 1, '其他人员 50 元/人次（默认，需上传认证材料）');
    PRINT 'pth_fee_config 种子数据插入成功';
END
ELSE
BEGIN
    PRINT 'pth_fee_config 已有种子数据，跳过';
END
GO

-- ============================================================
-- 首页功能开关
-- ============================================================
IF NOT EXISTS (SELECT 1 FROM [dbo].[lw_feature_switch] WHERE [code] = 'pth')
BEGIN
    INSERT INTO [dbo].[lw_feature_switch] ([code], [name], [is_enabled], [sort_order], [remark], [tip_message], [created_at], [updated_at])
    VALUES ('pth', '普通话缴费', 1, 20, '普通话考试在线缴费入口', N'普通话缴费功能暂未开放，请联系学校咨询。', GETDATE(), GETDATE());
    PRINT 'lw_feature_switch 开关 pth 插入成功';
END
ELSE
BEGIN
    PRINT 'lw_feature_switch 开关 pth 已存在，跳过';
END
GO

PRINT '=== 普通话缴费模块建表脚本执行完毕 ==='
GO
