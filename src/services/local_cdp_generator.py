"""Clean reCAPTCHA Enterprise token minting & live cookie sync via local Chrome CDP.

Bypasses Google Flow frontend's kUa extension_hijack_detected poison pill by patching
Object.assign before invoking grecaptcha.enterprise.execute.
Does NOT click DOM or scrape DOM images — all generation goes through pure HTTP RPC.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional
import urllib.request
import websockets

from ..core.logger import debug_logger


def _get_active_token_cookies() -> Optional[list]:
    """从数据库读取任意一个活跃账号的有效 Google Cookies，用于宿主机 Chrome 掉登录时的自愈修复。"""
    try:
        import sqlite3
        conn = sqlite3.connect("/app/data/flow.db", timeout=2)
        rows = conn.execute(
            "SELECT google_cookies FROM tokens WHERE is_active=1 AND google_cookies IS NOT NULL AND google_cookies != '' ORDER BY id ASC"
        ).fetchall()
        for r in rows:
            try:
                cookies = json.loads(r[0])
                if isinstance(cookies, list) and len(cookies) >= 5:
                    return cookies
            except Exception:
                pass
    except Exception:
        pass
    return None


async def mint_clean_recaptcha_via_local_cdp(
    action: str = "IMAGE_GENERATION",
    ports: tuple[int, ...] = (9222, 9223, 9224),
    hosts: tuple[str, ...] = ("127.0.0.1", "172.17.0.1", "host.docker.internal"),
) -> Optional[Dict[str, Any]]:
    """通过本地/宿主机 Chrome CDP 端口注入毒丸净化补丁并获取 100% 纯净的 reCAPTCHA Enterprise Token。"""
    site_key = "6LdsFiUsAAAAAIjVDZcuLhaHiDn5nnHVXVRQGeMV"
    endpoints = [(h, p) for h in hosts for p in ports]
    for host, port in endpoints:
        try:
            req = urllib.request.urlopen(f"http://{host}:{port}/json/list", timeout=1.5)
            tabs = json.loads(req.read().decode("utf-8"))
        except Exception:
            continue

        target = None
        # 1. 优先寻找已加载工作室/项目路由的 Flow 页面（Google Flow 2026-11 更新后，仅项目路由加载 grecaptcha）
        for t in tabs:
            if t.get("type") != "page":
                continue
            url = t.get("url", "")
            if url.startswith("https://flow.google.com/project") or "reason=project" in url:
                target = t
                break
        if not target:
            for t in tabs:
                if t.get("type") != "page":
                    continue
                url = t.get("url", "")
                if url.startswith("https://flow.google.com"):
                    target = t
                    break

        if not target:
            try:
                new_req = urllib.request.Request(
                    f"http://{host}:{port}/json/new?https://flow.google.com/project/studio",
                    method="PUT",
                )
                with urllib.request.urlopen(new_req, timeout=3.0) as resp:
                    target = json.loads(resp.read().decode("utf-8"))
                    await asyncio.sleep(2.5)
            except Exception:
                pass

        if not target or not target.get("webSocketDebuggerUrl"):
            continue

        ws_url = target["webSocketDebuggerUrl"]
        if "127.0.0.1" in ws_url and host != "127.0.0.1":
            ws_url = ws_url.replace("127.0.0.1", host)
        try:
            async with websockets.connect(ws_url, max_size=10 * 1024 * 1024, open_timeout=5.0) as ws:
                # 检查页面状态：是否已在项目路由，或者是否处于未登录状态
                js_check_state = """
                (() => {
                    const url = window.location.href || '';
                    const hasG = Boolean(window.grecaptcha && window.grecaptcha.enterprise);
                    const isLoggedOut = url.includes('/about') || url.includes('signin') || url.includes('accountchooser');
                    return { url, hasG, isLoggedOut };
                })()
                """
                await ws.send(json.dumps({
                    "id": 10,
                    "method": "Runtime.evaluate",
                    "params": {"expression": js_check_state, "returnByValue": True},
                }))
                state_res = json.loads(await ws.recv())
                state_val = state_res.get("result", {}).get("result", {}).get("value") or {}

                # 若宿主机 Chrome 处于掉登录状态或停在介绍页，自动注入数据库中的有效 Google Cookie 进行自愈
                if state_val.get("isLoggedOut"):
                    active_cookies = _get_active_token_cookies()
                    if active_cookies:
                        try:
                            formatted_cookies = []
                            for c in active_cookies:
                                c_dict = {
                                    "name": c.get("name"),
                                    "value": c.get("value"),
                                    "domain": c.get("domain", "").lstrip("."),
                                    "path": c.get("path", "/"),
                                    "secure": c.get("secure", True),
                                    "httpOnly": c.get("httpOnly", False),
                                }
                                if c.get("sameSite") and str(c.get("sameSite")).lower() in ["strict", "lax", "none"]:
                                    c_dict["sameSite"] = str(c.get("sameSite")).capitalize()
                                formatted_cookies.append(c_dict)
                            await ws.send(json.dumps({"id": 11, "method": "Network.clearBrowserCookies"}))
                            await ws.recv()
                            await ws.send(json.dumps({"id": 12, "method": "Network.setCookies", "params": {"cookies": formatted_cookies}}))
                            await ws.recv()
                            await ws.send(json.dumps({"id": 13, "method": "Page.navigate", "params": {"url": "https://flow.google.com/project/studio"}}))
                            await ws.recv()
                            await asyncio.sleep(2.5)
                        except Exception as inject_err:
                            debug_logger.log_warning(f"[Clean CDP Captcha] 自动注入凭据自愈跳过: {inject_err}")
                elif not state_val.get("hasG"):
                    # 若在首页未加载 grecaptcha，导航至项目路由触发 Google 官方 Trusted Types 机制加载验证码
                    cur_url = state_val.get("url", "")
                    if not ("/project" in cur_url or "reason=project" in cur_url):
                        await ws.send(json.dumps({
                            "id": 14,
                            "method": "Page.navigate",
                            "params": {"url": "https://flow.google.com/project/studio"},
                        }))
                        await ws.recv()
                        await asyncio.sleep(2.5)

                js_code = f"""
                (async () => {{
                    // 轮询等待 grecaptcha.enterprise 加载就绪（最多等待 8 秒）
                    const start = Date.now();
                    while (!(window.grecaptcha && window.grecaptcha.enterprise && typeof window.grecaptcha.enterprise.execute === "function")) {{
                        if (Date.now() - start > 8000) {{
                            return null;
                        }}
                        await new Promise(r => setTimeout(r, 200));
                    }}
                    if (!window.__origObjectAssign) {{
                        window.__origObjectAssign = Object.assign;
                        Object.assign = function(target, ...sources) {{
                            const cleanSources = sources.map(s => (s && typeof s === "object" && s.action === "extension_hijack_detected") ? {{}} : s);
                            return window.__origObjectAssign.call(this, target, ...cleanSources);
                        }};
                    }}
                    const token = await window.grecaptcha.enterprise.execute("{site_key}", {{ action: "{action}" }});
                    const wiz = window.WIZ_global_data || {{}};
                    return {{
                        token: token || "",
                        user_agent: navigator.userAgent || "",
                        wiz_at: wiz.SNlM0e || "",
                        wiz_sid: wiz.FdrFJe || "",
                        wiz_bl: wiz.cfb2h || "",
                        email: wiz.oPEP7c || "",
                    }};
                }})()
                """
                await ws.send(json.dumps({
                    "id": 1,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": js_code,
                        "awaitPromise": True,
                        "returnByValue": True,
                    },
                }))
                res = json.loads(await ws.recv())
                val = res.get("result", {}).get("result", {}).get("value")
                if isinstance(val, dict) and val.get("token"):
                    # 顺便获取该浏览器最新的 cookies
                    try:
                        await ws.send(json.dumps({
                            "id": 2,
                            "method": "Network.getCookies",
                            "params": {"urls": ["https://flow.google.com/", "https://google.com/"]},
                        }))
                        c_res = json.loads(await ws.recv())
                        cookies = c_res.get("result", {}).get("cookies")
                        if cookies:
                            val["google_cookies"] = json.dumps(cookies, ensure_ascii=False, separators=(",", ":"))
                    except Exception:
                        pass
                    return val
        except Exception as e:
            debug_logger.log_info(f"[Clean CDP Captcha] Port {port} 跳过: {e}")
            continue

    return None
