# -*- coding: utf-8 -*-
"""夸克网盘扫码登录，获取完整 Cookie（含 __puus）。"""
from __future__ import annotations

import base64
import io
import logging
import re
import time
from typing import Dict, Optional, Tuple
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

SCAN_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
SCAN_LOGIN_PAGE = "https://su.quark.cn/4_eMHBJ"
CLIENT_ID = "532"

# token -> {jar, req_id, created}
_SESSIONS: Dict[str, dict] = {}
_SESSION_TTL = 180  # 秒
_HTTP_TIMEOUT = (5, 20)  # connect, read


def _new_req_id() -> str:
    n = time.time_ns()
    return (
        f"{(n >> 32) & 0xFFFFFFFF:08x}-{(n >> 16) & 0xFFFF:04x}-"
        f"{n & 0xFFFF:04x}-{(n >> 8) & 0xFFFF:04x}-{n & 0xFFFFFFFFFFFF:012x}"
    )


def _jar_to_map(jar: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for pair in (jar or "").split(";"):
        pair = pair.strip()
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k, v = k.strip(), v.strip()
        if k and v:
            out[k] = v
    return out


def _map_to_jar(cookie_map: Dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookie_map.items() if k and v)


def _qr_png_base64(content: str) -> str:
    """服务端生成二维码 PNG（base64），避免浏览器依赖外网 CDN。"""
    try:
        import qrcode

        img = qrcode.make(content)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        logger.warning("生成二维码图片失败: %s", e)
        return ""


def _scan_get(session: dict, url: str) -> requests.Response:
    headers = {
        "User-Agent": SCAN_UA,
        "Referer": "https://pan.quark.cn/",
        "Accept": "application/json, text/plain, */*",
    }
    if session.get("jar"):
        headers["Cookie"] = session["jar"]
    try:
        resp = requests.get(
            url,
            headers=headers,
            timeout=_HTTP_TIMEOUT,
            allow_redirects=True,
        )
    except requests.exceptions.RequestException as e:
        raise RuntimeError(
            f"容器无法访问夸克接口（{url.split('?')[0]}）: {e}。"
            "请检查容器出网/DNS，或改用「粘贴 Cookie」。"
        ) from e
    jar_map = _jar_to_map(session.get("jar") or "")
    get_all = getattr(getattr(resp.raw, "headers", None), "getlist", None) or getattr(
        getattr(resp.raw, "headers", None), "get_all", None
    )
    if callable(get_all):
        for line in get_all("Set-Cookie") or []:
            first = line.split(";", 1)[0]
            if "=" in first:
                k, v = first.split("=", 1)
                jar_map[k.strip()] = v.strip()
    elif resp.cookies:
        jar_map.update(requests.utils.dict_from_cookiejar(resp.cookies))
    session["jar"] = _map_to_jar(jar_map)
    return resp


def _cleanup_sessions():
    now = time.time()
    expired = [
        t
        for t, s in _SESSIONS.items()
        if now - s.get("created", 0) > _SESSION_TTL
    ]
    for t in expired:
        _SESSIONS.pop(t, None)


def start_qrlogin() -> dict:
    """开始扫码：返回 token / req_id / qr_content / qr_image_base64。"""
    _cleanup_sessions()
    req_id = _new_req_id()
    session = {"jar": "", "req_id": req_id, "created": time.time()}
    url = (
        "https://uop.quark.cn/cas/ajax/getTokenForQrcodeLogin"
        f"?client_id={CLIENT_ID}&v=1.2&request_id={req_id}"
    )
    resp = _scan_get(session, url)
    try:
        data = resp.json()
    except Exception as e:
        raise RuntimeError(
            f"夸克接口返回非 JSON（HTTP {resp.status_code}）: {resp.text[:200]}"
        ) from e
    token = (
        ((data.get("data") or {}).get("members") or {}).get("token")
        if isinstance(data, dict)
        else ""
    )
    if not token:
        raise RuntimeError(f"获取扫码 token 失败: {resp.text[:300]}")

    biz = quote("S:custom|OPT:SAREA@0|OPT:IMMERSIVE@1|OPT:BACK_BTN_STYLE@0", safe="")
    qr_content = (
        f"{SCAN_LOGIN_PAGE}?token={token}&client_id={CLIENT_ID}"
        f"&ssb=weblogin&uc_param_str=&uc_biz_str={biz}"
    )
    session["token"] = token
    _SESSIONS[token] = session
    return {
        "token": token,
        "req_id": req_id,
        "qr_content": qr_content,
        "qr_image_base64": _qr_png_base64(qr_content),
        "expires_in": _SESSION_TTL,
    }


def poll_qrlogin(token: str, req_id: str = "") -> dict:
    """
    轮询扫码结果。
    返回: {status: waiting|ok|expired|error, cookie?, message?}
    """
    _cleanup_sessions()
    session = _SESSIONS.get(token)
    if not session:
        return {"status": "expired", "message": "二维码已过期，请刷新重试"}
    if time.time() - session.get("created", 0) > _SESSION_TTL:
        _SESSIONS.pop(token, None)
        return {"status": "expired", "message": "二维码已过期，请刷新重试"}

    rid = req_id or session.get("req_id") or _new_req_id()
    url = (
        "https://uop.quark.cn/cas/ajax/getServiceTicketByQrcodeToken"
        f"?client_id={CLIENT_ID}&v=1.2&request_id={rid}&token={token}"
    )
    try:
        resp = _scan_get(session, url)
        data = resp.json()
    except Exception as e:
        return {"status": "waiting", "message": str(e)}

    status_code = data.get("status") if isinstance(data, dict) else None
    ticket = ((data.get("data") or {}).get("members") or {}).get("service_ticket")
    if status_code == 2000000 and ticket:
        try:
            cookie = _exchange_ticket(session, ticket)
        except Exception as e:
            return {"status": "error", "message": str(e)}
        finally:
            _SESSIONS.pop(token, None)
        return {"status": "ok", "cookie": cookie}
    return {"status": "waiting"}


def _exchange_ticket(session: dict, service_ticket: str) -> str:
    """用 service_ticket 换完整 Cookie。"""
    steps = [
        "https://pan.quark.cn/",
        f"https://pan.quark.cn/account/info?st={service_ticket}&lw=scan",
        "https://pan.quark.cn/account/user_login_method_info?fr=pc&platform=pc",
        "https://drive-pc.quark.cn/1/clouddrive/auth/pc/flush?pr=ucpro&fr=pc&uc_param_str=",
    ]
    for step_url in steps:
        _scan_get(session, step_url)
    cookie = session.get("jar") or ""
    if "__puus" not in cookie and "__pus" not in cookie:
        raise RuntimeError("扫码成功但未拿到有效 Cookie（缺 __puus/__pus）")
    return cookie


def validate_cookie(cookie: str) -> Tuple[bool, dict]:
    """校验 Cookie 是否可用，返回 (ok, info)。"""
    cookie = (cookie or "").strip()
    if not cookie:
        return False, {"message": "Cookie 为空"}
    try:
        resp = requests.get(
            "https://pan.quark.cn/account/info",
            params={"fr": "pc", "platform": "pc"},
            headers={
                "cookie": cookie,
                "user-agent": SCAN_UA,
            },
            timeout=_HTTP_TIMEOUT,
        )
        data = resp.json()
    except Exception as e:
        return False, {"message": f"请求失败: {e}"}
    info = data.get("data") if isinstance(data, dict) else None
    if info:
        return True, {
            "nickname": info.get("nickname") or "",
            "mobile_mask": info.get("mobile_mask") or info.get("phone") or "",
            "message": "Cookie 有效",
        }
    return False, {
        "message": data.get("message") if isinstance(data, dict) else "Cookie 无效"
    }


def extract_cookie_from_text(text: str) -> Optional[str]:
    """从剪贴板/粘贴文本中尽量提取 Cookie 串。"""
    if not text:
        return None
    text = text.strip().strip('"').strip("'")
    if "__puus=" in text or "__pus=" in text or "kuus=" in text:
        text = re.sub(r"(?i)^cookie\s*:\s*", "", text).strip()
        return text
    m = re.search(r"((?:__puus|__pus)=[^;\s]+(?:;[^;\n]+)*)", text)
    if m:
        return m.group(1).strip()
    return text if "=" in text and len(text) > 20 else None
