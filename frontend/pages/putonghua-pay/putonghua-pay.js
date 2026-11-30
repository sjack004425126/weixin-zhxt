/**
 * 普通话考试在线缴费
 *
 * 流程（单页内切换视图）：
 *   1. auth      认证：微信手机号快捷登录 / 短信验证码
 *   2. form      选择身份 + 上传认证材料（按需）
 *   3. order     缴费单状态展示（待缴费 / 审核中 / 已完成 / 被驳回）
 *
 * 状态机由后端 pth_payinfo 驱动，页面只负责渲染后端返回的 order 快照。
 */
const { createPage } = require('../../utils/page-mixin');
const pth = require('../../utils/putonghua');

// 视图
const V_AUTH = 'auth';
const V_FORM = 'form';
const V_ORDER = 'order';

// 单据状态（与后端 o_status / o_tk_status / o_audit_status 对应）
const ST = {
  UNPAID: 'unpaid',       // 未支付
  AUDITING: 'auditing',   // 已支付待审核
  DONE: 'done',           // 审核通过
  REJECTED: 'rejected'    // 已驳回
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

    // ---- 身份 ----
    identityOptions: [],
    selectedIdType: '',
    needMaterial: false,
    maxMaterialCount: 6,

    // ---- 材料 ----
    materials: [],            // [{key, file_name, file_size, localPath}]
    uploading: false,

    // ---- 人员 / 缴费单 ----
    person: null,
    personInitial: '',       // 姓名首字（头像占位）
    order: null,
    orderStatus: '',
    refunded: false,         // 有退款历史单 → 表单顶部提示
    history: [],
    servicePhone: '',

    submitting: false,
    paying: false
  },

  _timer: null,

  onLoad() {
    // 有本地 session 就直接进表单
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
          refunded: false,
          history: [],
          person: null,
          personInitial: '',
          materials: [],
          selectedIdType: '',
          identityOptions: [],
          phone: '',
          smsCode: '',
          smsCountdown: 0
        });
        wx.showToast({ title: '已退出', icon: 'success' });
      }
    });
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
      this.showError(err.message || '认证失败');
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
      selectedIdType: data.default_id_type || '',
      refunded: false,
      view: V_FORM
    });
    this.showSuccess('认证成功');
    this._loadIdentityOptions();
    this._loadMyOrder();
  },

  // ============================================================
  // 身份选项
  // ============================================================

  async _loadIdentityOptions() {
    try {
      const data = await pth.getIdentityOptions();
      const options = (data && data.options) || [];
      let selected = this.data.selectedIdType;
      if (!selected || !options.some(o => o.code === selected)) {
        selected = (data && data.default_code) || (options[0] && options[0].code) || '';
      }
      const sel = options.find(o => o.code === selected);
      this.setData({
        identityOptions: options,
        selectedIdType: selected,
        needMaterial: sel ? !!sel.need_material : false,
        maxMaterialCount: (data && data.max_material_count) || 6
      });
    } catch (err) {
      this.showError(err.message || '收费标准加载失败');
    }
  },

  onSelectIdType(e) {
    const code = e.currentTarget.dataset.code;
    const opt = this.data.identityOptions.find(o => o.code === code);
    if (!opt) return;
    this.setData({
      selectedIdType: code,
      needMaterial: !!opt.need_material
    });
  },

  // ============================================================
  // 材料上传
  // ============================================================

  async onChooseMaterial() {
    const remaining = this.data.maxMaterialCount - this.data.materials.length;
    if (remaining <= 0) {
      this.showError(`最多上传 ${this.data.maxMaterialCount} 张材料`);
      return;
    }

    wx.chooseMedia({
      count: remaining,
      mediaType: ['image'],
      sizeType: ['compressed'],
      sourceType: ['album', 'camera'],
      success: async (res) => {
        const files = res.tempFiles || [];
        if (!files.length) return;

        this.setData({ uploading: true });
        try {
          const paths = files.map(f => f.tempFilePath);
          const uploaded = await pth.uploadMaterials(paths);
          const merged = this.data.materials.concat(uploaded.map(u => ({
            key: u.key,
            file_name: u.file_name,
            file_size: u.file_size,
            localPath: (files.find(f => (u.file_name || '').indexOf(f.tempFilePath.split('/').pop()) > -1) || {}).tempFilePath || ''
          })));
          this.setData({ materials: merged.slice(0, this.data.maxMaterialCount) });
          this.showSuccess(`已上传 ${uploaded.length} 张`);
        } catch (err) {
          this.showError(err.message || '材料上传失败');
        } finally {
          this.setData({ uploading: false });
        }
      },
      fail: () => {}
    });
  },

  onRemoveMaterial(e) {
    const idx = e.currentTarget.dataset.index;
    const list = this.data.materials.slice();
    list.splice(idx, 1);
    this.setData({ materials: list });
  },

  onPreviewMaterial(e) {
    const idx = e.currentTarget.dataset.index;
    const item = this.data.materials[idx];
    if (!item) return;
    const urls = this.data.materials.map(m => m.localPath).filter(Boolean);
    if (!urls.length) {
      this.showInfo('原图已过期，请重新上传');
      return;
    }
    wx.previewImage({ urls, current: urls[idx] });
  },

  // ============================================================
  // 缴费单
  // ============================================================

  async _loadMyOrder(silent) {
    try {
      const data = await pth.getMyOrder();
      const order = (data && data.order) || null;
      const history = (data && data.history) || [];
      // 退款单不计入有效单，但要给用户明确反馈「已退款，可重新缴费」
      const refunded = !order && history.some(h => h.refunded || h.refund_status > 0);
      this.setData({
        order,
        history,
        refunded,
        person: (data && data.person) || this.data.person,
        personInitial: this._initialOf((data && data.person) || this.data.person),
        servicePhone: (data && data.service_phone) || this.data.servicePhone,
        orderStatus: this._deriveStatus(order)
      });

      // 身份选项与是否有单据无关：退款后回到表单也必须能选身份、能提交
      this._loadIdentityOptions();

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
        // 有 session 但没有效单 → 回到表单（可能是退款后重交）
        this.setData({ view: V_FORM });
        if (refunded) this.showInfo('原缴费已退款，可重新选择身份缴费');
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
    if (order.audit_status === 1) return ST.DONE;
    if (order.audit_status === 2) return ST.REJECTED;
    if (order.pay_status === 1) return ST.AUDITING;
    return ST.UNPAID;
  },

  /** 姓名首字，用作头像占位（WXML 表达式不支持 slice 调用） */
  _initialOf(person) {
    const name = person && person.name;
    if (!name) return '学';
    return String(name).charAt(0) || '学';
  },

  /** 生成缴费单（未支付 / 改身份改材料） */
  async onSubmitOrder() {
    if (!this.data.selectedIdType) {
      this.showError('请选择身份');
      return;
    }
    if (this.data.needMaterial && this.data.materials.length === 0) {
      this.showError('请上传认证材料');
      return;
    }

    this.setData({ submitting: true });
    try {
      const keys = this.data.materials.map(m => m.key).filter(Boolean);
      const data = await pth.createOrder(this.data.selectedIdType, keys);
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
          orderStatus: ST.AUDITING
        });
        this.showSuccess('缴费成功，已进入审核');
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

  /** 被驳回后重新提交 */
  async onResubmit() {
    if (!this.data.selectedIdType) {
      this.showError('请选择身份');
      return;
    }
    if (this.data.needMaterial && this.data.materials.length === 0) {
      this.showError('请上传认证材料');
      return;
    }

    this.setData({ submitting: true });
    try {
      const keys = this.data.materials.map(m => m.key).filter(Boolean);
      const data = await pth.resubmit(this.data.selectedIdType, keys);
      this.setData({
        order: (data && data.order) || null,
        orderStatus: ST.UNPAID,
        view: V_ORDER
      });
      this.showSuccess('已重新提交，请完成缴费');
    } catch (err) {
      this.showError(err.message || '重新提交失败');
    } finally {
      this.setData({ submitting: false });
    }
  },

  /** 回到表单修改 */
  onEditOrder() {
    this.setData({ view: V_FORM });
  },

  /** 「不是本人」申诉 */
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
