/**
 * 普通话考试在线缴费
 *
 * 流程（单页内切换视图）：
 *   1. auth      认证：微信手机号快捷登录 / 短信验证码
 *   2. confirm   信息确认：基本信息 + 应缴费用（身份由学校名单判定，用户不可改）
 *   3. order     缴费单状态展示（待缴费 / 已缴费）
 *
 * 2026.12.03 起：不再让用户自选身份、不再上传认证材料、不再有审核/驳回流程。
 * 身份与金额由后端按名单（pth_person.id_type + pth_fee_config）判定，
 * 信息有误直接电话联系学校（联系人取自 pth_teacher 表，管理端维护）。
 *
 * 状态机由后端 pth_payinfo 驱动，页面只负责渲染后端返回的 order 快照。
 */
const { createPage } = require('../../utils/page-mixin');
const pth = require('../../utils/putonghua');

// 视图
const V_AUTH = 'auth';
const V_CONFIRM = 'confirm';
const V_ORDER = 'order';

// 单据状态（与后端 o_status / o_tk_status 对应）
const ST = {
  UNPAID: 'unpaid',       // 未支付
  PAID: 'paid'            // 已支付
};

createPage({
  data: {
    view: V_AUTH,

    // ---- 认证 ----
    authMode: 'quick',        // quick | sms
    phone: '',
    smsCode: '',
    smsCountdown: 0,
    authLoading: false,

    // ---- 人员 / 费用 ----
    person: null,
    personInitial: '',       // 姓名首字（头像占位）
    fee: null,                // {code,label,amount_fen,amount_yuan,remark}
    arriveTime: '',           // 到校测试时间（到场时间）
    identityLabel: '',        // 身份中文名（从 fee.label 取）
    servicePhone: '',
    servicePhoneName: '',

    // ---- 缴费单 ----
    order: null,
    orderStatus: '',
    history: [],             // 只含「缴费成功且未退款」的记录

    submitting: false,
    paying: false
  },

  _timer: null,

  onLoad() {
    // 拉取「联系老师」信息（pth_teacher 表，免认证）——认证页就要能显示并拨打
    this._loadServiceTeacher();
    // 有本地 session 就直接查我的报名信息
    if (pth.getSession()) {
      this._loadMyOrder(true);
    }
  },

  onUnload() {
    if (this._timer) {
      clearInterval(this._timer);
      this._timer = null;
    }
  },

  onShareAppMessage() {
    return {
      title: '普通话考试在线缴费',
      path: '/pages/putonghua-pay/putonghua-pay'
    };
  },

  // ============================================================
  // 退出登录
  // ============================================================

  onLogout() {
    wx.showModal({
      title: '退出登录',
      content: '退出后需要重新验证手机号，确定退出吗？',
      confirmText: '退出',
      confirmColor: '#2563EB',
      success: (res) => {
        if (!res.confirm) return;
        pth.logout();
        if (this._timer) { clearInterval(this._timer); this._timer = null; }
        this.setData({
          view: V_AUTH,
          order: null,
          orderStatus: '',
          history: [],
          person: null,
          personInitial: '',
          fee: null,
          arriveTime: '',
          identityLabel: '',
          phone: '',
          smsCode: '',
          smsCountdown: 0
        });
        wx.showToast({ title: '已退出', icon: 'success' });
      }
    });
  },

  // ============================================================
  // 联系老师
  // ============================================================

  /**
   * 拉取「联系老师」信息（姓名 + 电话）。
   *
   * 数据来自 pth_teacher 表（biz_type=teacher_exam 且启用中的记录），
   * 由管理端维护，小程序端不写死。
   */
  async _loadServiceTeacher() {
    try {
      const data = await pth.getServiceTeacher();
      if (data && data.phone) {
        this.setData({
          servicePhone: data.phone,
          servicePhoneName: data.name || ''
        });
      }
    } catch (err) {
      // 静默失败：认证后 _loadMyOrder / _afterAuth 还会再带一次
      console.log('加载联系老师失败', err);
    }
  },

  // ============================================================
  // 认证
  // ============================================================

  onSwitchAuthMode(e) {
    const mode = e.currentTarget.dataset.mode;
    if (mode === this.data.authMode) return;
    this.setData({ authMode: mode, smsCode: '' });
  },

  onPhoneInput(e) {
    this.setData({ phone: (e.detail.value || '').replace(/[^\d]/g, '').slice(0, 11) });
  },

  onSmsCodeInput(e) {
    this.setData({ smsCode: (e.detail.value || '').replace(/[^\d]/g, '').slice(0, 6) });
  },

  /** 微信手机号快捷登录 */
  async onQuickAuth(e) {
    const phoneCode = e.detail && e.detail.code;
    if (!phoneCode) {
      // 用户点了「拒绝授权」
      if (e.detail && e.detail.errMsg && e.detail.errMsg.includes('deny')) {
        this.showInfo('已取消授权，可改用短信验证码登录');
      } else {
        this.showError('未获取到手机号，请重试或改用短信验证码');
      }
      return;
    }

    this.setData({ authLoading: true });
    try {
      const loginRes = await new Promise((resolve) => {
        wx.login({ success: resolve, fail: () => resolve({}) });
      });
      const data = await pth.authQuick(phoneCode, loginRes.code);
      this._afterAuth(data);
    } catch (err) {
      console.log(err)
      this.showError(err || '认证失败');
    } finally {
      this.setData({ authLoading: false });
    }
  },

  /** 发送短信验证码 */
  async onSendSms() {
    const phone = this.data.phone;
    if (!/^1\d{10}$/.test(phone)) {
      this.showError('请输入正确的 11 位手机号');
      return;
    }
    if (this.data.smsCountdown > 0) return;

    try {
      await pth.sendSmsCode(phone);
      this.showSuccess('验证码已发送');
      this._startCountdown();
    } catch (err) {
      this.showError(err.message || '验证码发送失败');
    }
  },

  /** 校验短信验证码 */
  async onSmsAuth() {
    const { phone, smsCode } = this.data;
    if (!/^1\d{10}$/.test(phone)) {
      this.showError('请输入正确的 11 位手机号');
      return;
    }
    if (!/^\d{6}$/.test(smsCode)) {
      this.showError('请输入 6 位验证码');
      return;
    }

    this.setData({ authLoading: true });
    try {
      const loginRes = await new Promise((resolve) => {
        wx.login({ success: resolve, fail: () => resolve({}) });
      });
      const data = await pth.authSms(phone, smsCode, loginRes.code);
      this._afterAuth(data);
    } catch (err) {
      this.showError(err.message || '验证失败');
    } finally {
      this.setData({ authLoading: false });
    }
  },

  _startCountdown() {
    let left = 60;
    this.setData({ smsCountdown: left });
    if (this._timer) clearInterval(this._timer);
    this._timer = setInterval(() => {
      left -= 1;
      if (left <= 0) {
        clearInterval(this._timer);
        this._timer = null;
        this.setData({ smsCountdown: 0 });
      } else {
        this.setData({ smsCountdown: left });
      }
    }, 1000);
  },

  _afterAuth(data) {
    if (!data || !data.matched) {
      this.showError((data && data.msg) || '未查询到您的报名记录');
      return;
    }
    this.setData({
      person: data.person || null,
      personInitial: this._initialOf(data.person),
      fee: data.fee || null,
      identityLabel: (data.fee && data.fee.label) || '',
      arriveTime: data.arrive_time || (data.person && data.person.arrive_time) || '',
      servicePhone: data.service_phone || this.data.servicePhone,
      servicePhoneName: data.service_phone_name || this.data.servicePhoneName,
      view: V_CONFIRM
    });
    this.showSuccess('认证成功');
    this._loadMyOrder();
  },

  // ============================================================
  // 我的报名信息
  // ============================================================

  async _loadMyOrder(silent) {
    try {
      const data = await pth.getMyOrder();
      const order = (data && data.order) || null;
      // 只展示「缴费成功且未退款」的有效记录（后端已过滤，前端再兜一层，
      // 避免用户看到多笔缴费、误以为交了多次）
      const history = ((data && data.history) || [])
        .filter((h) => h && h.is_valid !== false && h.pay_status === 1
                        && !(h.refund_status > 0));
      const person = (data && data.person) || this.data.person;
      const fee = (data && data.fee) || this.data.fee;

      // 退款单不计入有效单。用户侧无需感知退款历史：
      // 「当前这次算下来还没缴费」就直接引导去缴费。
      this.setData({
        order,
        history,
        person: person || null,
        personInitial: this._initialOf(person),
        fee: fee || null,
        identityLabel: (fee && fee.label) || this.data.identityLabel,
        arriveTime: (data && data.arrive_time) || this.data.arriveTime,
        servicePhone: (data && data.service_phone) || this.data.servicePhone,
        servicePhoneName: (data && data.service_phone_name) || this.data.servicePhoneName,
        orderStatus: this._deriveStatus(order)
      });

      if (order) {
        this.setData({ view: V_ORDER });

        // 历史遗留：已支付但缺微信订单号（管理端会无法退款）→ 主动修复
        if (order.pay_status === 1 && !order.trade_no) {
          pth.queryOrderStatus(order.order_no).then((fixed) => {
            if (fixed && fixed.trade_no) {
              this.setData({ order: fixed, orderStatus: this._deriveStatus(fixed) });
            }
          }).catch(() => {});
        }
      } else if (silent) {
        // 有 session 但没有有效单 → 回到信息确认页（引导缴费）
        this.setData({ view: V_CONFIRM });
      }
    } catch (err) {
      const msg = err.message || '';
      if (msg.includes('认证') || msg.includes('登录')) {
        // session 失效 → 回到认证页
        pth.clearSession();
        this.setData({ view: V_AUTH, order: null, person: null });
        if (!silent) this.showError(msg);
      } else if (!silent) {
        this.showError(msg);
      }
    }
  },

  _deriveStatus(order) {
    if (!order) return '';
    // 有效订单 = 缴费成功且未退款（后端已把 pay_status 归一化，这里再兜一层）
    if (order.refund_status > 0) return ST.UNPAID;
    if (order.pay_status === 1) return ST.PAID;
    return ST.UNPAID;
  },

  /** 姓名首字，用作头像占位（WXML 表达式不支持 slice 调用） */
  _initialOf(person) {
    const name = person && person.name;
    if (!name) return '学';
    return String(name).charAt(0) || '学';
  },

  // ============================================================
  // 缴费
  // ============================================================

  /** 生成缴费单（身份与金额由后端按名单判定） */
  async onSubmitOrder() {
    this.setData({ submitting: true });
    try {
      const data = await pth.createOrder();
      this.setData({
        order: (data && data.order) || null,
        orderStatus: ST.UNPAID,
        view: V_ORDER
      });
      this.showSuccess('缴费单已生成，请完成缴费');
    } catch (err) {
      this.showError(err.message || '生成缴费单失败');
    } finally {
      this.setData({ submitting: false });
    }
  },

  /** 发起微信支付 */
  async onPay() {
    const order = this.data.order;
    if (!order || !order.order_no) return;

    this.setData({ paying: true });
    try {
      const loginRes = await new Promise((resolve) => {
        wx.login({ success: resolve, fail: () => resolve({}) });
      });
      const data = await pth.prepay(order.order_no, loginRes.code);
      const params = (data && data.pay_params) || {};

      await new Promise((resolve, reject) => {
        wx.requestPayment({
          timeStamp: params.timeStamp,
          nonceStr: params.nonceStr,
          package: params.package,
          signType: params.signType || 'RSA',
          paySign: params.paySign,
          success: resolve,
          fail: (err) => {
            if (err && err.errMsg && err.errMsg.includes('cancel')) {
              reject(new Error('已取消支付'));
            } else {
              reject(new Error('支付失败，请重试'));
            }
          }
        });
      });

      // 支付成功 → 立刻查微信并写回 o_status / o_trade_no / o_paytime，
      // 不等回调（回调可能延迟或丢失，缺 o_trade_no 会导致管理端无法退款）
      const confirmed = await pth.confirmPayment(order.order_no);
      if (confirmed && confirmed.pay_status === 1) {
        this.setData({
          order: confirmed,
          orderStatus: ST.PAID
        });
        this.showSuccess('缴费成功');
      } else {
        // 3 次仍查不到：先刷新本地状态，提示用户稍后再查
        this.showInfo('支付已提交，正在同步结果，请稍后刷新');
        this._loadMyOrder();
      }
    } catch (err) {
      const msg = err.message || '';
      if (msg.includes('取消')) {
        this.showInfo('已取消支付');
      } else {
        this.showError(msg);
      }
      // 取消后也同步一次状态
      this._loadMyOrder();
    } finally {
      this.setData({ paying: false });
    }
  },

  /** 主动查询支付状态 */
  async onRefreshStatus() {
    const order = this.data.order;
    if (!order || !order.order_no) return;
    try {
      const data = await pth.queryOrderStatus(order.order_no);
      if (!data) return;
      this.setData({
        order: data,
        orderStatus: this._deriveStatus(data)
      });
      if (data.pay_status === 1) {
        this.showSuccess(data.trade_no ? '缴费成功' : '支付已确认，正在同步交易号');
      }
    } catch (err) {
      this.showError(err.message || '状态查询失败');
    }
  },

  /** 退款后重新缴费 */
  async onResubmit() {
    this.setData({ submitting: true });
    try {
      const data = await pth.resubmit();
      this.setData({
        order: (data && data.order) || null,
        orderStatus: ST.UNPAID,
        view: V_ORDER
      });
      this.showSuccess('已重新生成缴费单，请完成缴费');
    } catch (err) {
      this.showError(err.message || '重新生成缴费单失败');
    } finally {
      this.setData({ submitting: false });
    }
  },

  /** 「信息有误」→ 记录并联系学校 */
  onReportNotSelf() {
    wx.showModal({
      title: '信息有误？',
      content: '如名单信息与您本人不符，我们将记录您的反馈并由学校核实处理。',
      confirmText: '提交反馈',
      cancelText: '取消',
      success: async (res) => {
        if (!res.confirm) return;
        try {
          const data = await pth.reportNotSelf('用户主动反馈名单信息不符');
          const phone = (data && data.service_phone) || this.data.servicePhone;
          this.setData({ servicePhone: phone });
          this.showSuccess('已记录，请联系学校核实');
          if (phone) {
            setTimeout(() => {
              wx.makePhoneCall({
                phoneNumber: phone,
                fail: () => {}
              });
            }, 800);
          }
        } catch (err) {
          this.showError(err.message || '提交失败');
        }
      }
    });
  },

  /** 拨打学校电话 */
  onCallService() {
    const phone = this.data.servicePhone;
    if (!phone) {
      this.showInfo('暂无联系电话');
      return;
    }
    wx.makePhoneCall({
      phoneNumber: phone,
      fail: () => {}
    });
  },

  /** 复制订单号 */
  onCopyOrderNo() {
    const no = this.data.order && this.data.order.order_no;
    if (!no) return;
    wx.setClipboardData({
      data: no,
      success: () => this.showSuccess('订单号已复制')
    });
  }
});
