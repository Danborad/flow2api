// background.js - Chrome扩展后台脚本

// 定时器名称
const ALARM_NAME = 'tokenRefresh';
const HEARTBEAT_ALARM_NAME = 'pluginHeartbeat';
const DEFAULT_REFRESH_INTERVAL = 60;
const MIN_REFRESH_INTERVAL = 1;
const MAX_REFRESH_INTERVAL = 1440;
const REQUEST_TIMEOUT_MS = 60000;
const RETRY_DELAYS_MS = [1500, 4000];

const FLOW_URL = 'https://flow.google.com/projects';
const MODERN_FLOW_COOKIE_NAMES = new Set(['OSID', '__Secure-OSID']);
const GOOGLE_ACCOUNT_COOKIE_NAMES = new Set([
    'SID',
    'HSID',
    'SSID',
    'APISID',
    'SAPISID',
    '__Secure-1PSID',
    '__Secure-3PSID'
]);

let activeSyncPromise = null;
let logWriteQueue = Promise.resolve();
let pluginWs = null;
let pluginWsConnecting = false;
let pluginWsPingTimer = null;
let pluginWsEmail = '';
let captchaTabPromise = null;
let autoOpenedCaptchaTabId = null;
let captchaTabIdleTimer = null;

const DEFAULT_RECAPTCHA_SITE_KEY = '6LdsFiUsAAAAAIjVDZcuLhaHiDn5nnHVXVRQGeMV';
const CAPTCHA_TAB_IDLE_TTL_MS = 180000;

// 日志系统
const Logger = {
    log(level, message, details = null) {
        const timestamp = new Date().toISOString();
        const safeDetails = sanitizeLogDetails(details);
        const logEntry = {
            timestamp,
            level,
            message,
            details: safeDetails
        };

        console.log(`[${level}] ${message}`, safeDetails || '');

        logWriteQueue = logWriteQueue.then(async () => {
            const { logs = [] } = await chrome.storage.local.get(['logs']);
            const updatedLogs = [logEntry, ...logs].slice(0, 50);
            await chrome.storage.local.set({ logs: updatedLogs });
        }).catch((error) => {
            console.error('Failed to persist extension log', error);
        });
        return logWriteQueue;
    },

    info(message, details) {
        return this.log('INFO', message, details);
    },

    error(message, details) {
        return this.log('ERROR', message, details);
    },

    success(message, details) {
        return this.log('SUCCESS', message, details);
    },

    async getLogs() {
        await logWriteQueue;
        const { logs = [] } = await chrome.storage.local.get(['logs']);
        return logs;
    },

    async clearLogs() {
        await logWriteQueue;
        await chrome.storage.local.set({ logs: [] });
    }
};

function sanitizeLogDetails(value, key = '') {
    if (value === null || value === undefined) {
        return value;
    }
    if (/^(authorization|connectionToken|google_cookies|session_token|password|secret)$/i.test(key)) {
        return '[REDACTED]';
    }
    if (Array.isArray(value)) {
        return value.map(item => sanitizeLogDetails(item));
    }
    if (typeof value === 'object') {
        return Object.fromEntries(
            Object.entries(value).map(([entryKey, entryValue]) => [
                entryKey,
                sanitizeLogDetails(entryValue, entryKey)
            ])
        );
    }
    if (typeof value === 'string') {
        return value
            .replace(/Bearer\s+[^\s]+/gi, 'Bearer [REDACTED]')
            .replace(
                /("(?:google_cookies|session_token|connectionToken|password|secret)"\s*:\s*")[^"]*/gi,
                '$1[REDACTED]'
            )
            .replace(
                /((?:^|[;\s])(?:__Secure-)?(?:OSID|SID|HSID|SSID|APISID|SAPISID)=)[^;\s]+/gi,
                '$1[REDACTED]'
            );
    }
    return value;
}

async function initializeExtension() {
    await migrateLegacyConfig();
    await setupAlarm();
    await setupHeartbeatAlarm();
    await restoreSyncBadge();
    await ensurePluginWebSocket();
}

chrome.runtime.onInstalled.addListener(() => {
    initializeExtension().then(() => {
        return Logger.info('扩展已初始化');
    }).catch((error) => {
        Logger.error('扩展初始化失败', { error: error.message });
    });
});

chrome.runtime.onStartup.addListener(() => {
    initializeExtension().catch((error) => {
        Logger.error('扩展启动失败', { error: error.message });
    });
});

// 监听来自popup的消息
chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.action === 'getConfig') {
        Promise.all([
            getConfig(),
            chrome.storage.local.get(['lastSync'])
        ]).then(([config, state]) => {
            sendResponse({ success: true, config, lastSync: state.lastSync || null });
        }).catch((error) => {
            sendResponse({ success: false, error: error.message });
        });
        return true;
    } else if (request.action === 'saveConfig') {
        saveConfig(request.config).then(async (config) => {
            await setupAlarm();
            await setupHeartbeatAlarm();
            await ensurePluginWebSocket(true);
            await Logger.info('配置已保存，定时任务与联动通道已更新', {
                apiUrl: config.apiUrl,
                loginAccount: config.loginAccount,
                refreshInterval: config.refreshInterval
            });
            sendResponse({ success: true, config });
        }).catch((error) => {
            sendResponse({ success: false, error: error.message });
        });
        return true;
    } else if (request.action === 'testNow') {
        runTokenSync().then((result) => {
            sendResponse(result);
        }).catch((error) => {
            sendResponse({ success: false, error: error.message });
        });
        return true; // 保持消息通道开启
    } else if (request.action === 'getLogs') {
        Logger.getLogs().then((logs) => {
            sendResponse({ success: true, logs });
        }).catch((error) => {
            sendResponse({ success: false, error: error.message });
        });
        return true;
    } else if (request.action === 'clearLogs') {
        Logger.clearLogs().then(() => {
            sendResponse({ success: true });
        }).catch((error) => {
            sendResponse({ success: false, error: error.message });
        });
        return true;
    }
});

// 监听定时器触发
chrome.alarms.onAlarm.addListener(async (alarm) => {
    if (alarm.name === HEARTBEAT_ALARM_NAME) {
        await ensurePluginWebSocket();
        await checkPendingSyncCommand();
        return;
    }
    if (alarm.name === ALARM_NAME) {
        await Logger.info('定时同步任务已触发');
        const result = await runTokenSync();

        // 发送通知
        if (result.success) {
            const title = result.action === 'updated' ? '✅ Token已更新' : '✅ Token已添加';
            const message = result.displayMessage || result.message || 'Token已成功同步到Flow2API';

            chrome.notifications.create({
                type: 'basic',
                iconUrl: 'icon48.png',
                title: title,
                message: String(message).slice(0, 240)
            });
        } else {
            chrome.notifications.create({
                type: 'basic',
                iconUrl: 'icon48.png',
                title: '❌ Token同步失败',
                message: String(result.error || '未知错误').slice(0, 240)
            });
        }
    }
});

async function setupHeartbeatAlarm() {
    await chrome.alarms.clear(HEARTBEAT_ALARM_NAME);
    chrome.alarms.create(HEARTBEAT_ALARM_NAME, {
        delayInMinutes: 1,
        periodInMinutes: 1
    });
}

async function resolveBoundEmail(config) {
    const configured = String(config && config.loginAccount || '').trim().toLowerCase();
    if (configured) {
        return configured;
    }
    try {
        const local = await chrome.storage.local.get(['detectedEmail']);
        if (local.detectedEmail) {
            return String(local.detectedEmail).trim().toLowerCase();
        }
    } catch (_) {}
    return '';
}

function buildBackendEndpoint(apiUrl, targetPath) {
    const url = new URL(apiUrl);
    url.pathname = targetPath;
    url.search = '';
    url.hash = '';
    return url;
}

async function handleSyncInstruction(reason) {
    await Logger.info(`收到后台下发的立即同步指令 (原因: ${reason || 'cookie_expired'})`);
    const result = await runTokenSync();
    if (result && result.success) {
        chrome.notifications.create({
            type: 'basic',
            iconUrl: 'icon48.png',
            title: '✅ 自动联动同步成功',
            message: String(result.message || '已按后台指令完成账号 Cookie 同步').slice(0, 240)
        });
    } else {
        await Logger.error('联动同步执行失败', { error: result && result.error || 'unknown' });
    }
}

async function checkPendingSyncCommand() {
    try {
        const config = await getConfig();
        if (!config.apiUrl || !config.connectionToken) {
            return;
        }
        const email = await resolveBoundEmail(config);
        if (!email) {
            return;
        }
        const endpoint = buildBackendEndpoint(config.apiUrl, '/api/plugin/pending-sync');
        endpoint.searchParams.set('email', email);
        const resp = await fetchWithTimeout(endpoint.toString(), {
            method: 'GET',
            headers: {
                'Authorization': `Bearer ${config.connectionToken}`
            }
        }, 10000);
        if (!resp.ok) {
            return;
        }
        const data = await resp.json();
        if (data && data.should_sync) {
            await handleSyncInstruction(data.reason);
        }
    } catch (_) {}
}

async function ensurePluginWebSocket(forceReconnect = false) {
    try {
        const config = await getConfig();
        if (!config.apiUrl || !config.connectionToken) {
            return;
        }
        const email = await resolveBoundEmail(config);
        if (!email) {
            return;
        }
        if (!forceReconnect && pluginWs && pluginWs.readyState === WebSocket.OPEN && pluginWsEmail === email) {
            return;
        }
        if (pluginWsConnecting && !forceReconnect) {
            return;
        }
        if (pluginWs) {
            try { pluginWs.close(); } catch (_) {}
            pluginWs = null;
        }
        if (pluginWsPingTimer) {
            clearInterval(pluginWsPingTimer);
            pluginWsPingTimer = null;
        }

        pluginWsConnecting = true;
        pluginWsEmail = email;
        const wsUrl = buildBackendEndpoint(config.apiUrl, '/api/plugin/ws');
        wsUrl.protocol = wsUrl.protocol === 'https:' ? 'wss:' : 'ws:';
        wsUrl.searchParams.set('token', config.connectionToken);
        wsUrl.searchParams.set('email', email);

        const ws = new WebSocket(wsUrl.toString());
        pluginWs = ws;

        ws.onopen = () => {
            pluginWsConnecting = false;
            try {
                ws.send(JSON.stringify({ type: 'register', email }));
            } catch (_) {}
            pluginWsPingTimer = setInterval(() => {
                if (ws.readyState === WebSocket.OPEN) {
                    try {
                        ws.send(JSON.stringify({ type: 'ping', email }));
                    } catch (_) {}
                }
            }, 25000);
        };

        ws.onmessage = (event) => {
            try {
                const msg = JSON.parse(event.data || '{}');
                if (!msg || typeof msg !== 'object') {
                    return;
                }
                if (msg.action === 'sync_now') {
                    handleSyncInstruction(msg.reason || 'ws_push');
                } else if (msg.type === 'get_token') {
                    handleCaptchaTokenRequest(ws, msg);
                }
            } catch (_) {}
        };

        ws.onerror = () => {
            pluginWsConnecting = false;
        };

        ws.onclose = () => {
            pluginWsConnecting = false;
            if (pluginWs === ws) {
                pluginWs = null;
            }
            if (pluginWsPingTimer) {
                clearInterval(pluginWsPingTimer);
                pluginWsPingTimer = null;
            }
        };
    } catch (_) {
        pluginWsConnecting = false;
    }
}

// 设置定时器
async function setupAlarm() {
    await chrome.alarms.clear(ALARM_NAME);
    const config = await getConfig();
    if (!config.apiUrl || !config.connectionToken || !config.loginAccount) {
        await Logger.info('配置尚未完成，暂未启动定时同步');
        return;
    }
    let validatedConfig;
    try {
        validatedConfig = validateConfig(config);
    } catch (error) {
        await Logger.error('配置需要重新确认，暂未启动定时同步', {
            error: error.message
        });
        return;
    }
    const intervalMinutes = validatedConfig.refreshInterval;
    chrome.alarms.create(ALARM_NAME, {
        delayInMinutes: intervalMinutes,
        periodInMinutes: intervalMinutes
    });
    await Logger.info(`定时同步间隔已设置为 ${intervalMinutes} 分钟`);
}

function normalizeRefreshInterval(value) {
    const interval = Number.parseInt(value, 10);
    if (!Number.isInteger(interval) || interval < MIN_REFRESH_INTERVAL || interval > MAX_REFRESH_INTERVAL) {
        return DEFAULT_REFRESH_INTERVAL;
    }
    return interval;
}

function normalizeApiUrl(value) {
    let url;
    try {
        url = new URL(String(value || '').trim());
    } catch (error) {
        throw new Error('连接接口格式无效');
    }
    if (!['http:', 'https:'].includes(url.protocol)) {
        throw new Error('连接接口仅支持 HTTP 或 HTTPS');
    }
    if (url.username || url.password) {
        throw new Error('连接接口中不能包含用户名或密码');
    }
    url.hash = '';
    url.search = '';
    if (!url.pathname || url.pathname === '/') {
        url.pathname = '/api/plugin/update-token';
    }
    return url.toString();
}

function insecureRemoteOrigin(value) {
    const url = new URL(value);
    const hostname = url.hostname.toLowerCase();
    const loopback = hostname === 'localhost'
        || hostname === '127.0.0.1'
        || hostname === '[::1]';
    return url.protocol === 'http:' && !loopback ? url.origin : '';
}

function normalizeEmail(value) {
    const email = String(value || '').trim().toLowerCase();
    if (!email) {
        return '';
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) || email.length > 254) {
        throw new Error('请输入有效的Google账号邮箱');
    }
    return email;
}

function validateConfig(config) {
    const connectionToken = String(config && config.connectionToken || '').trim();
    if (!connectionToken || connectionToken.length > 4096) {
        throw new Error('连接Token无效');
    }
    const refreshInterval = Number.parseInt(config && config.refreshInterval, 10);
    if (
        !Number.isInteger(refreshInterval)
        || refreshInterval < MIN_REFRESH_INTERVAL
        || refreshInterval > MAX_REFRESH_INTERVAL
    ) {
        throw new Error(`刷新间隔必须在 ${MIN_REFRESH_INTERVAL}-${MAX_REFRESH_INTERVAL} 分钟之间`);
    }
    const apiUrl = normalizeApiUrl(config && config.apiUrl);
    const requiredApprovalOrigin = insecureRemoteOrigin(apiUrl);
    const insecureHttpOrigin = String(config && config.insecureHttpOrigin || '').trim();
    if (requiredApprovalOrigin && insecureHttpOrigin !== requiredApprovalOrigin) {
        throw new Error('非本机HTTP地址需要在扩展设置中重新确认');
    }
    return {
        apiUrl,
        connectionToken,
        loginAccount: normalizeEmail(config && config.loginAccount),
        refreshInterval,
        insecureHttpOrigin: requiredApprovalOrigin,
        closeFlowTabs: config && config.closeFlowTabs !== false
    };
}

async function migrateLegacyConfig() {
    const [synced, local] = await Promise.all([
        chrome.storage.sync.get(['connectionToken']),
        chrome.storage.local.get(['connectionToken'])
    ]);
    if (!local.connectionToken && synced.connectionToken) {
        await chrome.storage.local.set({ connectionToken: synced.connectionToken });
    }
    if (synced.connectionToken) {
        await chrome.storage.sync.remove(['connectionToken']);
    }
}

async function getConfig() {
    await migrateLegacyConfig();
    const [synced, local] = await Promise.all([
        chrome.storage.sync.get(['apiUrl', 'loginAccount', 'refreshInterval', 'closeFlowTabs']),
        chrome.storage.local.get(['connectionToken', 'insecureHttpOrigin'])
    ]);
    return {
        apiUrl: synced.apiUrl || '',
        connectionToken: local.connectionToken || '',
        loginAccount: synced.loginAccount || '',
        refreshInterval: normalizeRefreshInterval(synced.refreshInterval),
        insecureHttpOrigin: local.insecureHttpOrigin || '',
        closeFlowTabs: synced.closeFlowTabs !== false
    };
}

async function saveConfig(input) {
    const config = validateConfig(input || {});
    await Promise.all([
        chrome.storage.sync.set({
            apiUrl: config.apiUrl,
            loginAccount: config.loginAccount,
            refreshInterval: config.refreshInterval,
            closeFlowTabs: config.closeFlowTabs !== false
        }),
        chrome.storage.local.set({
            connectionToken: config.connectionToken,
            insecureHttpOrigin: config.insecureHttpOrigin
        })
    ]);
    await chrome.storage.sync.remove(['connectionToken']);
    return config;
}

function sleep(milliseconds) {
    return new Promise(resolve => setTimeout(resolve, milliseconds));
}

function waitForTabReady(tabId, timeoutMs = 15000) {
    return new Promise((resolve) => {
        let settled = false;

        const finish = () => {
            if (settled) {
                return;
            }
            settled = true;
            clearTimeout(timer);
            chrome.tabs.onUpdated.removeListener(onUpdated);
            resolve();
        };

        const onUpdated = (updatedTabId, changeInfo) => {
            if (updatedTabId === tabId && changeInfo.status === 'complete') {
                finish();
            }
        };

        const timer = setTimeout(finish, timeoutMs);
        chrome.tabs.onUpdated.addListener(onUpdated);
        chrome.tabs.get(tabId).then((currentTab) => {
            if (currentTab && currentTab.status === 'complete') {
                finish();
            }
        }).catch(finish);
    });
}

function normalizeCookieDomain(domain) {
    return String(domain || '').replace(/^\./, '').toLowerCase();
}

function cookieKey(cookie) {
    const partitionSite = cookie.partitionKey && cookie.partitionKey.topLevelSite
        ? cookie.partitionKey.topLevelSite
        : '';
    return [cookie.name, cookie.domain, cookie.path, cookie.storeId, partitionSite].join('\u0000');
}

function deduplicateCookies(cookies) {
    return Array.from(new Map(cookies.map(cookie => [cookieKey(cookie), cookie])).values());
}

function isGoogleAccountCookieDomain(domain) {
    const normalizedDomain = normalizeCookieDomain(domain);
    return normalizedDomain === 'google.com';
}

function serializeCookieStorage(cookies) {
    const payload = cookies
        .filter(cookie => cookie && cookie.name && cookie.value)
        .map(cookie => {
            const item = {
                name: cookie.name,
                value: cookie.value,
                domain: cookie.domain || '',
                path: cookie.path || '/',
                secure: Boolean(cookie.secure),
                httpOnly: Boolean(cookie.httpOnly),
                hostOnly: Boolean(cookie.hostOnly),
                session: Boolean(cookie.session)
            };
            if (Number.isFinite(cookie.expirationDate)) {
                item.expirationDate = cookie.expirationDate;
            }
            if (cookie.sameSite) {
                item.sameSite = cookie.sameSite;
            }
            if (cookie.partitionKey && typeof cookie.partitionKey === 'object') {
                item.partitionKey = cookie.partitionKey;
            }
            return item;
        });
    return JSON.stringify(payload);
}

async function collectRelevantCookies() {
    const cookies = await chrome.cookies.getAll({ url: FLOW_URL });
    await Logger.info(`从Flow页面请求范围找到 ${cookies.length} 个Cookie`);
    return deduplicateCookies(cookies);
}

async function closeTemporaryTab(tab) {
    if (!tab || typeof tab.id !== 'number') {
        return;
    }

    try {
        await chrome.tabs.remove(tab.id);
        await Logger.info('临时标签页已关闭');
    } catch (error) {
        await Logger.info('临时标签页已不存在');
    }
}

async function safelyCloseAllFlowTabs() {
    try {
        const tabs = await chrome.tabs.query({ url: '*://flow.google.com/*' });
        if (!tabs || tabs.length === 0) {
            return;
        }

        await Logger.info(`检测到 ${tabs.length} 个Flow页面，正在执行硬件资源释放...`);

        for (const t of tabs) {
            try {
                // 检查该标签所在窗口的标签页总数
                const windowTabs = await chrome.tabs.query({ windowId: t.windowId });
                if (windowTabs && windowTabs.length === 1) {
                    // 若是窗口里的唯一标签页，导航到 about:blank 停止视频播放，避免窗口被关闭导致插件进程退出
                    await chrome.tabs.update(t.id, { url: 'about:blank' });
                    await Logger.info(`窗口仅存此标签页，已导航至空白页彻底释放GPU/CPU (Tab ${t.id})`);
                } else {
                    // 若有其他标签页，直接移除 Flow 标签页
                    await chrome.tabs.remove(t.id);
                    await Logger.info(`已关闭 Flow 页面 (Tab ${t.id})`);
                }
            } catch (tabErr) {
                try {
                    await chrome.tabs.update(t.id, { url: 'about:blank' });
                } catch (_) {}
            }
        }
    } catch (error) {
        console.error('Failed to safely close Flow tabs', error);
    }
}

function parseServerErrorMessage(responseText) {
    const raw = String(responseText || '').trim();
    if (!raw) {
        return '';
    }

    try {
        const payload = JSON.parse(raw);
        const message = payload.detail || payload.message || payload.error;
        if (typeof message === 'string') {
            return message.slice(0, 300);
        }
    } catch (error) {
        // 非JSON响应直接使用截断后的文本
    }

    return raw.slice(0, 300);
}

function isRetryableStatus(status) {
    return [408, 425, 429, 500, 502, 503, 504].includes(status);
}

function requestError(message, retryable = false) {
    const error = new Error(message);
    error.retryable = retryable;
    return error;
}

async function fetchWithTimeout(url, options, timeoutMs = REQUEST_TIMEOUT_MS) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
        return await fetch(url, { ...options, signal: controller.signal });
    } finally {
        clearTimeout(timer);
    }
}

async function sendTokenPayload(config, payload) {
    let lastError = null;

    for (let attempt = 0; attempt <= RETRY_DELAYS_MS.length; attempt += 1) {
        try {
            const response = await fetchWithTimeout(config.apiUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Authorization': `Bearer ${config.connectionToken}`
                },
                body: JSON.stringify(payload)
            });
            const responseText = await response.text();

            if (response.ok) {
                let result;
                try {
                    result = JSON.parse(responseText);
                } catch (error) {
                    throw requestError('服务器返回了无效的JSON响应');
                }
                if (!result || typeof result !== 'object') {
                    throw requestError('服务器返回格式无效');
                }
                if (result.success === false) {
                    throw requestError(
                        String(result.error || result.message || '服务器拒绝了同步请求')
                    );
                }
                return result;
            }

            const serverError = parseServerErrorMessage(responseText);
            if (!isRetryableStatus(response.status) || attempt >= RETRY_DELAYS_MS.length) {
                throw requestError(
                    serverError
                        ? `服务器错误 ${response.status}: ${serverError}`
                        : `服务器错误: ${response.status}`
                );
            }
            lastError = new Error(serverError || `HTTP ${response.status}`);
        } catch (error) {
            lastError = error && error.name === 'AbortError'
                ? new Error('连接Flow2API服务超时')
                : error;
            const retryableNetworkError = error && error.retryable !== false && (
                error.name === 'AbortError'
                || error instanceof TypeError
                || /fetch|network|timeout/i.test(String(error.message || ''))
            );
            if (!retryableNetworkError || attempt >= RETRY_DELAYS_MS.length) {
                throw lastError;
            }
        }

        const delay = RETRY_DELAYS_MS[attempt];
        await Logger.info(`推送失败，将在 ${delay} 毫秒后重试`, {
            attempt: attempt + 1,
            error: lastError ? lastError.message : 'unknown'
        });
        await sleep(delay);
    }

    throw lastError || new Error('Token推送失败');
}

function runTokenSync() {
    if (activeSyncPromise) {
        return activeSyncPromise;
    }
    activeSyncPromise = extractAndSendToken()
        .then(async (result) => {
            try {
                await recordSyncResult(result);
            } catch (error) {
                await Logger.error('同步状态保存失败', { error: error.message });
            }
            return result;
        })
        .finally(() => {
            activeSyncPromise = null;
        });
    return activeSyncPromise;
}

async function recordSyncResult(result) {
    const success = Boolean(result && result.success);
    const lastSync = {
        timestamp: new Date().toISOString(),
        success,
        action: String(result && result.action || ''),
        message: sanitizeLogDetails(String(
            success
                ? result && result.message || '同步成功'
                : result && result.error || '同步失败'
        )).slice(0, 300)
    };
    await chrome.storage.local.set({ lastSync });
    await updateSyncBadge(lastSync);
}

async function restoreSyncBadge() {
    const { lastSync } = await chrome.storage.local.get(['lastSync']);
    if (lastSync) {
        await updateSyncBadge(lastSync);
    }
}

async function updateSyncBadge(lastSync) {
    const success = Boolean(lastSync && lastSync.success);
    await chrome.action.setBadgeBackgroundColor({ color: success ? '#137333' : '#c5221f' });
    await chrome.action.setBadgeText({ text: success ? '✓' : '!' });
    await chrome.action.setTitle({
        title: success ? 'Flow2API：最近同步成功' : 'Flow2API：最近同步失败'
    });
}

// 提取cookie并发送到服务器
async function extractAndSendToken() {
    let tab = null;

    try {
        await Logger.info('开始提取Token...');

        const config = validateConfig(await getConfig());

        await Logger.info('配置已加载', { apiUrl: config.apiUrl });

        // 1. 打开新版Flow页面（在后台），让浏览器刷新当前登录态
        await Logger.info('正在打开Google Flow页面...');
        tab = await chrome.tabs.create({
            url: FLOW_URL,
            active: false
        });

        await Logger.info('页面已创建，等待加载...', { tabId: tab.id });

        await waitForTabReady(tab.id);

        await Logger.info('页面加载完成，等待JavaScript执行...');

        await sleep(5000);

        const loadedTab = await chrome.tabs.get(tab.id);
        const currentUrl = String(loadedTab.url || '').toLowerCase();
        let loadedHost = '';
        try {
            loadedHost = new URL(currentUrl).hostname.toLowerCase();
        } catch (error) {
            loadedHost = '';
        }
        if (loadedHost !== 'flow.google.com' || currentUrl.includes('/about') || currentUrl.includes('signin') || currentUrl.includes('accounts.google.com')) {
            await closeTemporaryTab(tab);
            tab = null;
            return {
                success: false,
                error: 'Google Flow 未处于登录状态（页面被重定向至未登录介绍页或登录页）。请在当前浏览器中手动打开 https://flow.google.com 并登录 Google 账号，确认能进入工作台后再试。'
            };
        }

        await Logger.info('开始提取Cookies...');

        // 2. 提取新版Flow会话与Google账号Cookie
        const uniqueCookies = await collectRelevantCookies();

        await Logger.info(`总共找到 ${uniqueCookies.length} 个唯一Cookie`);

        const modernFlowCookie = uniqueCookies.find(cookie => (
            MODERN_FLOW_COOKIE_NAMES.has(cookie.name)
            && normalizeCookieDomain(cookie.domain) === 'flow.google.com'
            && cookie.value
        ));
        const googleAccountCookie = uniqueCookies.find(cookie => (
            GOOGLE_ACCOUNT_COOKIE_NAMES.has(cookie.name)
            && isGoogleAccountCookieDomain(cookie.domain)
            && cookie.value
        ));
        const googleCookies = googleAccountCookie ? serializeCookieStorage(uniqueCookies) : '';

        if (modernFlowCookie) {
            await Logger.success('找到新版Flow Cookie', {
                name: modernFlowCookie.name,
                domain: modernFlowCookie.domain,
                path: modernFlowCookie.path,
                length: modernFlowCookie.value.length
            });
        }
        // 同步完成后关闭 Flow 页面，停止动态视频消耗硬件
        if (config.closeFlowTabs !== false) {
            await safelyCloseAllFlowTabs();
        } else {
            await closeTemporaryTab(tab);
        }
        tab = null;

        if (!modernFlowCookie) {
            await Logger.error('未找到Flow登录Cookie', {
                foundCookies: uniqueCookies.map(c => ({
                    name: c.name,
                    domain: c.domain
                }))
            });

            return {
                success: false,
                error: '未找到Flow登录Cookie。请先登录Google Flow，并确认首页或项目页可以正常打开。'
            };
        }

        if (!googleAccountCookie) {
            await Logger.error('未找到Google账号Cookie', {
                requiredNames: Array.from(GOOGLE_ACCOUNT_COOKIE_NAMES)
            });
            return {
                success: false,
                error: '已找到新版Flow会话，但未读取到Google账号Cookie。请重新登录Google后再试。'
            };
        }

        if (!googleCookies) {
            await Logger.error('Cookie序列化失败');
            return { success: false, error: '未生成可同步的Cookie数据。' };
        }

        await Logger.info('Flow Cookie提取成功', {
            mode: 'structured-cookie',
            cookieCount: uniqueCookies.length
        });

        // 3. 发送到服务器
        await Logger.info('正在发送到服务器...');

        let emailToSend = String(config.loginAccount || '').trim();
        if (!emailToSend) {
            try {
                const resp = await fetch('https://flow.google.com/projects', { credentials: 'include' });
                if (resp.ok) {
                    const text = await resp.text();
                    const m = text.match(/"oPEP7c"\s*:\s*"([^"\\]+)"/);
                    if (m && m[1] && m[1].includes('@')) {
                        emailToSend = m[1].trim().toLowerCase();
                    }
                }
            } catch (_) {}
        }

        const payload = {
            google_cookies: googleCookies,
            protocol_mode: 'protocol'
        };
        if (emailToSend) {
            payload.login_account = emailToSend;
            try {
                await chrome.storage.local.set({ detectedEmail: emailToSend });
            } catch (_) {}
        }

        const result = await sendTokenPayload(config, payload);
        await ensurePluginWebSocket();

        // 根据action显示不同的日志信息
        if (result.action === 'updated') {
            await Logger.success('✅ Token已更新到上游', {
                action: '更新现有Token',
                message: result.message
            });
        } else if (result.action === 'added') {
            await Logger.success('✅ Token已添加到上游', {
                action: '添加新Token',
                message: result.message
            });
        } else {
            await Logger.success('✅ Token已同步到上游', result);
        }

        return {
            success: true,
            message: result.message || 'Token更新成功',
            action: result.action,
            displayMessage: result.action === 'updated'
                ? `✅ 成功更新到上游\n${result.message || 'Token更新成功'}`
                : `✅ 成功添加到上游\n${result.message || 'Token同步成功'}`
        };

    } catch (error) {
        await Logger.error('同步过程失败', { error: error.message });

        try {
            const config = await getConfig();
            if (config.closeFlowTabs !== false) {
                await safelyCloseAllFlowTabs();
            } else {
                await closeTemporaryTab(tab);
            }
        } catch (_) {
            await closeTemporaryTab(tab);
        }

        return { success: false, error: error.message };
    }
}

if (chrome.tabs && chrome.tabs.onRemoved) {
    chrome.tabs.onRemoved.addListener((removedTabId) => {
        if (removedTabId === autoOpenedCaptchaTabId) {
            autoOpenedCaptchaTabId = null;
            if (captchaTabIdleTimer) {
                clearTimeout(captchaTabIdleTimer);
                captchaTabIdleTimer = null;
            }
        }
    });
}

function isValidCaptchaFlowTab(tab) {
    if (!tab || typeof tab.id !== 'number' || !tab.url) {
        return false;
    }
    try {
        const parsed = new URL(tab.url);
        const hostname = parsed.hostname.toLowerCase();
        const lowerUrl = tab.url.toLowerCase();
        if (hostname !== 'flow.google.com') {
            return false;
        }
        if (
            lowerUrl.includes('/about')
            || lowerUrl.includes('signin')
            || lowerUrl.includes('accounts.google.com')
        ) {
            return false;
        }
        return true;
    } catch (_) {
        return false;
    }
}

function scheduleCaptchaTabCleanup() {
    if (captchaTabIdleTimer) {
        clearTimeout(captchaTabIdleTimer);
        captchaTabIdleTimer = null;
    }
    if (typeof autoOpenedCaptchaTabId !== 'number') {
        return;
    }
    const targetTabId = autoOpenedCaptchaTabId;
    captchaTabIdleTimer = setTimeout(async () => {
        captchaTabIdleTimer = null;
        if (autoOpenedCaptchaTabId !== targetTabId) {
            return;
        }
        autoOpenedCaptchaTabId = null;
        try {
            const windowTabs = await chrome.tabs.query({ windowId: (await chrome.tabs.get(targetTabId)).windowId });
            if (windowTabs && windowTabs.length === 1) {
                await chrome.tabs.update(targetTabId, { url: 'about:blank' });
            } else {
                await chrome.tabs.remove(targetTabId);
            }
            await Logger.info('打码空闲超时，已自动释放后台 Flow 页签', { tabId: targetTabId });
        } catch (_) {}
    }, CAPTCHA_TAB_IDLE_TTL_MS);
}

async function ensureCaptchaFlowTab() {
    if (captchaTabPromise) {
        return captchaTabPromise;
    }
    captchaTabPromise = (async () => {
        const tabs = await chrome.tabs.query({ url: '*://flow.google.com/*' });
        const existing = (tabs || []).find((t) => isValidCaptchaFlowTab(t));
        if (existing) {
            return existing.id;
        }

        const created = await chrome.tabs.create({
            url: FLOW_URL,
            active: false
        });
        autoOpenedCaptchaTabId = created.id;
        await waitForTabReady(created.id, 15000);
        await sleep(1500);

        const refreshed = await chrome.tabs.get(created.id);
        if (!isValidCaptchaFlowTab(refreshed)) {
            autoOpenedCaptchaTabId = null;
            await closeTemporaryTab(refreshed);
            throw new Error('Google Flow 未登录或被重定向至登录页，请先在当前浏览器登录 flow.google.com');
        }
        return created.id;
    })().finally(() => {
        captchaTabPromise = null;
    });
    return captchaTabPromise;
}

function solveRecaptchaInFlowPage(action, fallbackSiteKey) {
    return (async () => {
        try {
            const extractSiteKey = () => {
                const scripts = Array.from(document.querySelectorAll('script[src*="/recaptcha/"]'));
                for (const s of scripts) {
                    try {
                        const u = new URL(s.src, window.location.href);
                        const renderKey = u.searchParams.get('render');
                        if (renderKey && /^6L[a-zA-Z0-9_-]{30,}$/.test(renderKey)) {
                            return renderKey;
                        }
                    } catch (_) {}
                }
                const inlineScripts = Array.from(document.querySelectorAll('script:not([src])'));
                for (const s of inlineScripts) {
                    const txt = s.textContent || '';
                    const ctxMatch = txt.match(/(?:recaptchaSiteKey|siteKey|sitekey)["'\s:=]+["'](6L[a-zA-Z0-9_-]{30,})["']/i);
                    if (ctxMatch && ctxMatch[1]) {
                        return ctxMatch[1];
                    }
                }
                return fallbackSiteKey || '6LdsFiUsAAAAAIjVDZcuLhaHiDn5nnHVXVRQGeMV';
            };

            const siteKey = extractSiteKey();
            const hasExecute = () => Boolean(
                window.grecaptcha
                && window.grecaptcha.enterprise
                && typeof window.grecaptcha.enterprise.execute === 'function'
            );

            if (!hasExecute()) {
                const existingUrl = `https://www.google.com/recaptcha/enterprise.js?trustedtypes=true&render=${encodeURIComponent(siteKey)}`;
                if (!document.querySelector('script[src*="/recaptcha/enterprise.js"]')) {
                    const script = document.createElement('script');
                    const nonceEl = document.querySelector('script[nonce]');
                    const pageNonce = nonceEl ? (nonceEl.nonce || nonceEl.getAttribute('nonce') || '') : '';
                    if (pageNonce) {
                        script.setAttribute('nonce', pageNonce);
                    }
                    script.async = true;

                    let assignedSrc = existingUrl;
                    try {
                        if (window.trustedTypes && typeof window.trustedTypes.createPolicy === 'function') {
                            const policy = window.trustedTypes.createPolicy(
                                `flow2api-ext-${Math.random().toString(36).slice(2, 8)}`,
                                { createScriptURL: (url) => url }
                            );
                            assignedSrc = policy.createScriptURL(existingUrl);
                        }
                    } catch (_) {}
                    script.src = assignedSrc;
                    (document.head || document.documentElement).appendChild(script);
                }

                const deadline = Date.now() + 8000;
                while (!hasExecute() && Date.now() < deadline) {
                    await new Promise((r) => setTimeout(r, 150));
                }
            }

            if (!hasExecute()) {
                return { ok: false, error: 'grecaptcha.enterprise.execute 未就绪' };
            }

            if (typeof window.grecaptcha.enterprise.ready === 'function') {
                await Promise.race([
                    new Promise((resolve) => {
                        try {
                            window.grecaptcha.enterprise.ready(resolve);
                        } catch (_) {
                            resolve();
                        }
                    }),
                    new Promise((resolve) => setTimeout(resolve, 3000))
                ]);
            }

            const token = await window.grecaptcha.enterprise.execute(siteKey, {
                action: action || 'IMAGE_GENERATION'
            });
            if (!token || typeof token !== 'string') {
                return { ok: false, error: 'grecaptcha.enterprise.execute 返回空 token' };
            }
            return { ok: true, token };
        } catch (err) {
            return {
                ok: false,
                error: String(err && err.message ? err.message : err || 'unknown error')
            };
        }
    })();
}

async function handleCaptchaTokenRequest(ws, msg) {
    const reqId = msg && msg.req_id ? String(msg.req_id) : '';
    const action = msg && msg.action ? String(msg.action) : 'IMAGE_GENERATION';
    if (!reqId) {
        return;
    }

    const sendResult = (payload) => {
        const activeWs = (ws && ws.readyState === WebSocket.OPEN) ? ws : pluginWs;
        if (activeWs && activeWs.readyState === WebSocket.OPEN) {
            try {
                activeWs.send(JSON.stringify(payload));
            } catch (_) {}
        }
    };

    try {
        const tabId = await ensureCaptchaFlowTab();
        scheduleCaptchaTabCleanup();

        const execResults = await chrome.scripting.executeScript({
            target: { tabId },
            world: 'MAIN',
            func: solveRecaptchaInFlowPage,
            args: [action, DEFAULT_RECAPTCHA_SITE_KEY]
        });

        scheduleCaptchaTabCleanup();
        const result = execResults && execResults[0] ? execResults[0].result : null;
        if (result && result.ok && result.token) {
            await Logger.success('扩展打码成功', {
                action,
                tokenLength: result.token.length
            });
            sendResult({
                type: 'captcha_result',
                req_id: reqId,
                status: 'success',
                token: result.token
            });
            return;
        }

        const errMsg = (result && result.error) || '扩展脚本未返回有效 token';
        await Logger.error('扩展打码失败', { action, error: errMsg });
        sendResult({
            type: 'captcha_result',
            req_id: reqId,
            status: 'error',
            error: errMsg
        });
    } catch (err) {
        const errMsg = String(err && err.message ? err.message : err || 'extension error');
        await Logger.error('扩展打码异常', { action, error: errMsg });
        sendResult({
            type: 'captcha_result',
            req_id: reqId,
            status: 'error',
            error: errMsg
        });
    }
}
