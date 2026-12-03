/**
 * 普通话考试在线缴费 —— 接口封装
 *
 * 认证模型（与后端 /pth 一致）：
 *   1. wx.getPhoneNumber 快捷登录 → POST /pth/auth/quick
 *   2. 短信验证码           → POST /pth/auth/sms/send + POST /pth/auth/sms/verify
 *   两者成功后都会拿到 session_token，之后所有请求带 X-Pth-Session 头。
 *
 * 注意：这里的请求**不走** utils/request.js 的 token 机制（那套是学生/教师登录态），
 * 因为普通话缴费是独立的手机号认证体系。仍然复用 request.js 的信封解析与错误处理。
 */
const http = require('./request');

// session token 本地缓存（30 分钟有效）
const SESSION_KEY = 'pth_session_token';

const getSession = () => wx.getStorageSync(SESSION_KEY) || '';
const setSession = (token) => wx.setStorageSync(SESSION_KEY, token || '');
const clearSession = () => wx.removeStorageSync(SESSION_KEY);

// pth 独立认证：401 只 reject，不触发全局 refresh / 跳 user-center
const PTH_OPTS = { skipAuthRedirect: true };

// 需要 session 的请求统一加头
function withSession(options = {}) {
  const token = getSession();
  return {
    ...PTH_OPTS,
    ...options,
    header: {
      'Content-Type': 'application/json',
      ...(options.header || {}),
      ...(token ? { 'X-Pth-Session': token } : {})
    }
  };
}

/** 退出普通话缴费登录（只清 pth session，不动其它端的登录态） */
function logout() {
  clearSession();
}

// ------------------------------------------------------------------
// 认证
// ------------------------------------------------------------------

/**
 * 微信手机号快捷登录
 * @param {string} phoneCode  getPhoneNumber 回调里的 e.detail.code
 * @param {string} loginCode  wx.login() 的 code
 */
function authQuick(phoneCode, loginCode) {
  return http.post('/pth/auth/quick', {
    phone_code: phoneCode,
    login_code: loginCode || ''
  }, { ...PTH_OPTS, showLoading: true, loadingTitle: '正在核验身份...' }).then((data) => {
    if (data && data.session_token) setSession(data.session_token);
    return data;
  });
}

/**
 * 发送短信验证码
 * @param {string} phone 手机号
 */
function sendSmsCode(phone) {
  return http.post('/pth/auth/sms/send', { phone }, {
    ...PTH_OPTS, showLoading: true,
    loadingTitle: '发送中...'
  });
}

/**
 * 校验短信验证码并建立 session
 * @param {string} phone 手机号
 * @param {string} code  验证码
 * @param {string} loginCode wx.login() 的 code
 */
function authSms(phone, code, loginCode) {
  return http.post('/pth/auth/sms/verify', {
    phone,
    code,
    login_code: loginCode || ''
  }, { ...PTH_OPTS, showLoading: true, loadingTitle: '验证中...' }).then((data) => {
    if (data && data.session_token) setSession(data.session_token);
    return data;
  });
}

// ------------------------------------------------------------------
// 身份与收费标准
// ------------------------------------------------------------------

function getIdentityOptions() {
  return http.get('/pth/identity_options', {}, { ...PTH_OPTS, showLoading: false });
}

/**
 * 取「联系老师」信息（姓名 + 电话）——免认证。
 *
 * 数据来自 pth_teacher 表（管理端维护），认证页在未登录时也要能显示并拨打。
 */
function getServiceTeacher() {
  return http.get('/pth/service_teacher', {}, { ...PTH_OPTS, showLoading: false });
}

// ------------------------------------------------------------------
// 材料上传
// ------------------------------------------------------------------

/**
 * 上传认证材料（多张）
 * @param {Array<string>} filePaths 本地临时文件路径
 * @returns {Promise<Array>} materials 数组，每项含 key/file_name/file_size
 */
function uploadMaterials(filePaths) {
  const token = getSession();
  if (!token) return Promise.reject(new Error('登录已过期，请重新认证'));

  const uploadOne = (path) => new Promise((resolve, reject) => {
    wx.uploadFile({
      url: http.BASE_URL + '/pth/material/upload',
      filePath: path,
      name: 'files',
      header: { 'X-Pth-Session': token },
      success: (res) => {
        let body = null;
        try {
          body = JSON.parse(res.data);
        } catch (e) {
          return reject(new Error('材料上传响应解析失败'));
        }
        if (res.statusCode === 401) {
          return reject(new Error('登录已过期，请重新认证'));
        }
        if (body && body.success === false) {
          return reject(new Error(body.msg || '材料上传失败'));
        }
        resolve((body && body.data && body.data.materials) || []);
      },
      fail: () => reject(new Error('材料上传失败，请检查网络'))
    });
  });

  return filePaths.reduce(
    (chain, p) => chain.then((acc) => uploadOne(p).then((items) => acc.concat(items))),
    Promise.resolve([])
  );
}

// ------------------------------------------------------------------
// 缴费单
// ------------------------------------------------------------------

/**
 * 创建 / 更新缴费单
 *
 * 2026.12.03 起身份与金额由**后端按名单判定**（pth_person.id_type +
 * pth_fee_config），前端不再提交 id_type / material_keys。
 */
function createOrder() {
  return http.post('/pth/order/create', {}, withSession({ showLoading: true, loadingTitle: '生成中...' }));
}

/**
 * 发起微信支付
 * @param {string} orderNo 订单号
 * @param {string} loginCode wx.login() 的 code
 */
function prepay(orderNo, loginCode) {
  return http.post('/pth/order/prepay', {
    order_no: orderNo,
    login_code: loginCode || ''
  }, withSession({ showLoading: true, loadingTitle: '发起支付...' }));
}

/**
 * 查询支付状态（同步微信侧结果，写回 o_status / o_trade_no / o_paytime）
 * @param {string} orderNo 订单号
 */
function queryOrderStatus(orderNo) {
  return http.get('/pth/order/status', { order_no: orderNo },
    withSession({ showLoading: false }));
}

/**
 * 支付成功后同步订单状态（最多重试 3 次，应对微信侧查询延迟）。
 *
 * 为什么不直接 _loadMyOrder()：那个接口只读本地订单快照，不会去问微信，
 * 回调也可能延迟，导致 o_trade_no 一直为空、管理端无法退款。
 *
 * @param {string} orderNo 订单号
 * @returns {Promise<object|null>} 支付成功后的订单，未成功返回 null
 */
function confirmPayment(orderNo) {
  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const attempt = (i) => queryOrderStatus(orderNo).then((data) => {
    if (data && data.pay_status === 1) return data;
    if (i >= 2) return null;       // 3 次仍未成功，交给微信回调兜底
    return delay(1000).then(() => attempt(i + 1));
  });
  return attempt(0);
}

/**
 * 查询我的报名信息
 */
function getMyOrder() {
  return http.get('/pth/my/order', {}, withSession({ showLoading: false }));
}

/**
 * 重新生成缴费单（退款后需要重新缴费时用）
 */
function resubmit() {
  return http.post('/pth/order/resubmit', {}, withSession({ showLoading: true, loadingTitle: '提交中...' }));
}

/**
 * 「不是本人」申诉
 * @param {string} reason 原因
 */
function reportNotSelf(reason) {
  return http.post('/pth/report/not_self', { reason: reason || '' },
    withSession({ showLoading: false }));
}

module.exports = {
  getSession,
  setSession,
  clearSession,
  logout,
  authQuick,
  sendSmsCode,
  authSms,
  getIdentityOptions,
  getServiceTeacher,
  uploadMaterials,
  createOrder,
  prepay,
  queryOrderStatus,
  confirmPayment,
  getMyOrder,
  resubmit,
  reportNotSelf
};
