/**
 * 自测：request.js 的 skipAuthRedirect 开关。
 *
 * 在 Node 里模拟 wx / app 全局，直接 require request.js，
 * 验证 401 时：
 *   1. skipAuthRedirect=true  → 不调 refreshAccessToken / handleAuthExpired
 *   2. 默认（false）          → 保持原有跳登录页行为
 */
const path = require('path');

const MODULE = path.join(__dirname, '..', 'frontend', 'utils', 'request.js');

function loadWithMocks() {
  const calls = [];
  const app = { globalData: { userInfo: null } };
  const wx = {
    request(opts) {
      calls.push({ kind: 'request', url: opts.url });
      // 模拟 401
      opts.success({ statusCode: 401, data: { success: false, msg: '登录已过期' } });
    },
    showLoading() {}, hideLoading() {},
    showToast() {}, redirectTo() {}, reLaunch() {},
    uploadFile() {}, getStorageSync() { return ''; },
    setStorageSync() {}, removeStorageSync() {},
    login() {}, getPhoneNumber() {}
  };

  global.getApp = () => app;
  global.wx = wx;

  // 用 require.cache 注入假的 auth-guard
  const authPath = path.join(__dirname, '..', 'frontend', 'utils', 'auth-guard.js');
  require.cache[authPath] = {
    id: authPath, filename: authPath, loaded: true,
    exports: {
      setRequestBaseUrl() {},
      refreshAccessToken() {
        calls.push({ kind: 'refresh' });
        return Promise.reject(new Error('no token'));
      },
      handleAuthExpired() { calls.push({ kind: 'handleAuthExpired' }); },
      createAuthError(msg) { return new Error(msg); }
    }
  };

  delete require.cache[MODULE];
  const http = require(MODULE);
  return { http, calls };
}

function check(name, cond, detail = '') {
  if (cond) console.log(`  [OK] ${name}`);
  else { console.log(`  [FAIL] ${name} ${detail}`); process.exitCode = 1; }
}

async function main() {
  console.log('== skipAuthRedirect=true（普通话缴费）==');
  {
    const { http, calls } = loadWithMocks();
    let err = null;
    try {
      await http.get('/pth/my/order', {}, { skipAuthRedirect: true, showLoading: false });
    } catch (e) { err = e; }
    // 401 → reject AUTH
    check('请求被 reject', !!err, String(err));
    check('不刷全局 token', !calls.some(c => c.kind === 'refresh'), JSON.stringify(calls));
    check('不跳 user-center', !calls.some(c => c.kind === 'handleAuthExpired'), JSON.stringify(calls));
  }

  console.log('\n== 默认行为（其它业务不变）==');
  {
    const { http, calls } = loadWithMocks();
    let err = null;
    try {
      await http.get('/some/other/api', {}, { showLoading: false });
    } catch (e) { err = e; }
    await new Promise(r => setTimeout(r, 50));
    check('请求被 reject', !!err);
    check('尝试刷新 token', calls.some(c => c.kind === 'refresh'), JSON.stringify(calls));
    check('刷新失败后跳登录页', calls.some(c => c.kind === 'handleAuthExpired'), JSON.stringify(calls));
  }
}

main();
