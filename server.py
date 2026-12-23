# -*- coding: utf-8 -*-
"""沙包 AI 助手 - 后端服务
持有 OhBase service_key，代理用户认证，按 user_id 隔离数据。
"""
import os
import json
import hmac
import hashlib
import base64
import time
import urllib.request
import urllib.error
from flask import Flask, request, jsonify, send_from_directory, Response

app = Flask(__name__, static_folder=None)

# ---------- OhBase 配置 ----------
OHBASE = "https://afdb0df1d7ec04634.app.workbuddy.host"
SHARECODE = "KANHHTEB6T"
PROJECT_REF = "btcrgs2zv4"
ANON_KEY = "anon_1sN3URpJSB13E4DFkdIiYpaA6-4"
SERVICE_KEY = "srv_2WmtP_7J6T79sHKJgC8sl-t4dRE"
JWT_SECRET = "3383bc81628b72cfd6c24e750d037589b806bc93a04134b97f1239244a79b18e"
# 图形工作室统一登录令牌签名密钥（与 studio-login.html 保持一致）
STUDIO_SECRET = "studio-auth-hmac-2026-图形工作室-统一登录密钥"
TABLE = "chat_conversations"


def ohbase_url(path):
    sep = "&" if "?" in path else "?"
    return f"{OHBASE}{path}{sep}sharecode={SHARECODE}"


def b64url_decode(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def verify_token(token):
    """验证 OhBase JWT，返回 user_id；失败返回 None。"""
    if not token or not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    h, p, s = parts
    try:
        expected = hmac.new(JWT_SECRET.encode(), (h + "." + p).encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, b64url_decode(s)):
            return None
        payload = json.loads(b64url_decode(p))
        if payload.get("exp", 0) < time.time():
            return None
        if payload.get("ref") != PROJECT_REF:
            return None
        return payload.get("sub")
    except Exception:
        return None


def verify_studio_token(token):
    """验证图形工作室统一登录页签发的 HMAC-SHA256 令牌，返回 user_id；失败返回 None。"""
    if not token or not isinstance(token, str) or "." not in token:
        return None
    try:
        payload, sig = token.split(".", 1)
        expected = hmac.new(STUDIO_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
        got = b64url_decode(sig.replace("-", "+").replace("_", "/"))
        if not hmac.compare_digest(expected, got):
            return None
        data = json.loads(b64url_decode(payload.replace("-", "+").replace("_", "/")))
        if data.get("exp", 0) < time.time() * 1000:
            return None
        return data.get("uid")
    except Exception:
        return None


def get_uid():
    """从请求中提取并验证用户 ID。
    公网网关会重写 Authorization header 为它自己的令牌，导致用户 token 无法通过
    header 传递。因此依次尝试多个来源，取第一个能通过验签的：
      1) Authorization header
      2) URL 参数 ?token= / ?access_token=
    同时兼容旧 OhBase JWT 与图形工作室统一登录令牌。"""
    candidates = []
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        candidates.append(auth[7:])
    for k in ("token", "access_token", "manxin_token"):
        v = request.args.get(k)
        if v:
            candidates.append(v)
    for tok in candidates:
        uid = verify_token(tok) or verify_studio_token(tok)
        if uid:
            return uid
    return None


@app.route("/api/auth/me")
def auth_me():
    """校验当前统一登录会话是否有效。"""
    uid = get_uid()
    if not uid:
        return jsonify({"error": "未登录或登录已过期"}), 401
    return jsonify({"uid": uid, "nickname": request.args.get("nickname") or ""})


# ---------- 静态文件 ----------
@app.route("/")
def index():
    return send_from_directory("/workspace", "index.html")


@app.route("/<path:filename>")
def static_files(filename):
    if filename.startswith("api/"):
        return jsonify({"error": "not found"}), 404
    return send_from_directory("/workspace", filename)


# ---------- 认证 ----------
def nickname_to_email(nickname):
    """把昵称编码成 OhBase 内部唯一邮箱，支持中文/英文/数字。"""
    raw = (nickname or "").strip().encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return "u_" + b64 + "@shabao.local"


def account_email(value):
    """兼容老账号：含 @ 的输入按原邮箱处理，否则按昵称编码。"""
    v = (value or "").strip()
    return v if "@" in v else nickname_to_email(v)

@app.route("/api/auth/signup", methods=["POST"])
def signup():
    body = request.get_json(silent=True) or {}
    nickname = (body.get("nickname") or body.get("email") or "").strip()
    password = body.get("password") or ""
    if not nickname or len(password) < 6:
        return jsonify({"error": "请填写昵称，密码至少 6 位"}), 400
    email = account_email(nickname)
    status, data = ohbase_request(
        "/auth/v1/signup", "POST",
        {"email": email, "password": password},
        key=ANON_KEY,
    )
    if status in (200, 201):
        return jsonify({"access_token": data.get("access_token"), "user": data.get("user"), "nickname": nickname})
    msg = (data or {}).get("msg") or (data or {}).get("error_description") or (data or {}).get("error") or "注册失败"
    low = str(msg).lower()
    if "already" in low or "registered" in low or "exist" in low or "duplicate" in low:
        msg = "这个昵称已被占用，换一个试试"
    return jsonify({"error": msg}), status


@app.route("/api/auth/login", methods=["POST"])
def login():
    body = request.get_json(silent=True) or {}
    nickname = (body.get("nickname") or body.get("email") or "").strip()
    password = body.get("password") or ""
    email = account_email(nickname)
    status, data = ohbase_request(
        "/auth/v1/token?grant_type=password", "POST",
        {"email": email, "password": password},
        key=ANON_KEY,
    )
    if status == 200:
        return jsonify({"access_token": data.get("access_token"), "user": data.get("user"), "nickname": nickname})
    msg = (data or {}).get("msg") or (data or {}).get("error_description") or "昵称或密码不正确"
    return jsonify({"error": msg}), 401


# ---------- 数据（按 user_id 强制隔离）----------
@app.route("/api/conversations", methods=["GET"])
def list_conversations():
    uid = get_uid()
    if not uid:
        return jsonify({"error": "未登录或登录已过期"}), 401
    status, data = ohbase_request(
        f"/rest/v1/{TABLE}?select=*&user_id=eq.{uid}&order=updated_at.desc",
        "GET",
    )
    return jsonify(data if isinstance(data, list) else []), status


@app.route("/api/conversations", methods=["POST"])
def create_conversation():
    uid = get_uid()
    if not uid:
        return jsonify({"error": "未登录或登录已过期"}), 401
    body = request.get_json(silent=True) or {}
    row = {
        "user_id": uid,  # 强制使用登录用户 ID，忽略客户端传入
        "title": str(body.get("title") or "新对话")[:200],
        "messages": body.get("messages") or [],
    }
    status, data = ohbase_request(
        f"/rest/v1/{TABLE}",
        "POST", row,
        extra_headers={"Prefer": "return=representation"},
    )
    return jsonify(data[0] if isinstance(data, list) and data else data), status


@app.route("/api/conversations/<conv_id>", methods=["PATCH"])
def update_conversation(conv_id):
    uid = get_uid()
    if not uid:
        return jsonify({"error": "未登录或登录已过期"}), 401
    body = request.get_json(silent=True) or {}
    row = {}
    if "title" in body:
        row["title"] = str(body["title"])[:200]
    if "messages" in body:
        row["messages"] = body["messages"]
    row["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    status, data = ohbase_request(
        f"/rest/v1/{TABLE}?id=eq.{conv_id}&user_id=eq.{uid}",  # 双重条件：只能改自己的
        "PATCH", row,
        extra_headers={"Prefer": "return=representation"},
    )
    return jsonify(data[0] if isinstance(data, list) and data else data), status


@app.route("/api/conversations/<conv_id>", methods=["DELETE"])
def delete_conversation(conv_id):
    uid = get_uid()
    if not uid:
        return jsonify({"error": "未登录或登录已过期"}), 401
    status, data = ohbase_request(
        f"/rest/v1/{TABLE}?id=eq.{conv_id}&user_id=eq.{uid}",
        "DELETE",
        extra_headers={"Prefer": "return=minimal"},
    )
    return jsonify({"ok": True}), status


def ohbase_request(path, method="GET", body=None, key=None, token=None, extra_headers=None):
    """调用 OhBase，key 默认为 service_key。"""
    headers = {
        "Content-Type": "application/json",
        "apikey": key or SERVICE_KEY,
        "Authorization": "Bearer " + (token or key or SERVICE_KEY),
        "x-project-ref": PROJECT_REF,
    }
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(ohbase_url(path), data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"message": raw[:300]}


@app.route("/api/health")
def health():
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 3000))
    app.run(host="0.0.0.0", port=port, debug=False)
