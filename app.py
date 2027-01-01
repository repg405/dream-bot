import json
import os
import threading
from datetime import datetime
from flask import Flask, request, jsonify
import requests
from google.oauth2 import id_token
from google.auth.transport import requests as google_requests

app = Flask(__name__)

# === 環境變數設定（從 Render Environment Variables 讀取）===
GOOGLE_WEB_CLIENT_ID = os.environ.get("GOOGLE_WEB_CLIENT_ID", "").strip()
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "").strip()
ADMIN_LINE_USER_ID = os.environ.get("ADMIN_LINE_USER_ID", "").strip()

DATA_FILE = os.environ.get("DATA_FILE", "data.json")
DATA_LOCK = threading.Lock()


def load_data():
    """讀取本地 JSON 資料檔"""
    if not os.path.exists(DATA_FILE):
        return {"google_accounts": {}, "users": {}}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"google_accounts": {}, "users": {}}


def save_data(data):
    """寫入本地 JSON 資料檔"""
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def push_line_message(to_user_id: str, text: str):
    """透過 LINE Messaging API 主動推播訊息"""
    if not LINE_CHANNEL_ACCESS_TOKEN or not to_user_id:
        return False
    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
    }
    payload = {
        "to": to_user_id,
        "messages": [{"type": "text", "text": text}],
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=10)
        return resp.status_code == 200
    except Exception as e:
        print(f"[LINE Push Error] {e}")
        return False


# === 1. 健康檢查首頁 ===
@app.route("/", methods=["GET"])
def health_check():
    return jsonify({
        "service": "LianXinAn Backend",
        "status": "ok",
        "google_client_id_configured": bool(GOOGLE_WEB_CLIENT_ID),
        "line_configured": bool(LINE_CHANNEL_ACCESS_TOKEN),
        "time": datetime.now().isoformat(),
    }), 200


# === 2. Google 帳號綁定接口 ===
@app.route("/bind_google", methods=["POST"])
def bind_google():
    p = request.get_json(silent=True) or {}
    token = str(p.get("id_token", "")).strip()
    line_uid = str(p.get("line_user_id", "")).strip()

    if not token or not line_uid:
        return jsonify({"status": "error", "message": "缺少 token 或 LINE 帳號"}), 400

    if not GOOGLE_WEB_CLIENT_ID:
        return jsonify({"status": "error", "message": "後端尚未設定 GOOGLE_WEB_CLIENT_ID"}), 500

    try:
        idinfo = id_token.verify_oauth2_token(
            token, google_requests.Request(), GOOGLE_WEB_CLIENT_ID
        )
        google_sub = idinfo["sub"]
        email = idinfo.get("email", "")
        name = idinfo.get("name", "")
    except Exception as e:
        print(f"[Google Verify Error] {e}")
        return jsonify({"status": "error", "message": "Google 驗證失敗"}), 401

    with DATA_LOCK:
        data = load_data()
        g_map = data.setdefault("google_accounts", {})
        g_map[google_sub] = {
            "email": email,
            "name": name,
            "line_user_id": line_uid,
            "bound_at": datetime.now().isoformat(),
        }
        save_data(data)

    # 綁定成功後可順便發送 LINE 通知確認
    push_line_message(
        line_uid,
        f"【聯馨安】\n✅ 已成功綁定 Google 帳號：{email}",
    )

    return jsonify({
        "status": "ok",
        "email": email,
        "name": name,
        "message": f"✅ 已綁定 Google 帳號：{email}",
    }), 200


# === 3. 查詢 Google 帳號綁定狀態 ===
@app.route("/get_google_binding", methods=["GET"])
def get_google_binding():
    line_uid = str(request.args.get("line_user_id", "")).strip()
    if not line_uid:
        return jsonify({"status": "error", "message": "缺少 line_user_id"}), 400

    with DATA_LOCK:
        data = load_data()
        g_map = data.get("google_accounts", {})
        for sub, info in g_map.items():
            if info.get("line_user_id") == line_uid:
                return jsonify({
                    "status": "ok",
                    "bound": True,
                    "email": info.get("email", ""),
                    "name": info.get("name", ""),
                }), 200

    return jsonify({"status": "ok", "bound": False}), 200


# === 4. LINE Webhook 接收入口 ===
@app.route("/webhook", methods=["POST"])
def line_webhook():
    body = request.get_json(silent=True) or {}
    events = body.get("events", [])
    for event in events:
        if event.get("type") == "message" and event.get("message", {}).get("type") == "text":
            user_id = event.get("source", {}).get("userId", "")
            text = event.get("message", {}).get("text", "").strip()
            reply_token = event.get("replyToken", "")

            if text in ("我的ID", "ID", "id") and reply_token:
                _reply_line(reply_token, f"您的 LINE User ID 為：\n{user_id}")
    return "OK", 200


def _reply_line(reply_token: str, text: str):
    if not LINE_CHANNEL_ACCESS_TOKEN or not reply_token:
        return
    url = "https://api.line.me/v2/bot/message/reply"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
    }
    payload = {
        "replyToken": reply_token,
        "messages": [{"type": "text", "text": text}],
    }
    try:
        requests.post(url, headers=headers, json=payload, timeout=10)
    except Exception as e:
        print(f"[LINE Reply Error] {e}")


# === 5. 刪除帳號與所有綁定紀錄（符合 Google Play 資料安全規範）===
@app.route("/delete_account", methods=["POST"])
def delete_account():
    p = request.get_json(silent=True) or {}
    line_uid = str(p.get("line_user_id", "")).strip()
    if not line_uid:
        return jsonify({"status": "error", "message": "缺少 line_user_id"}), 400

    with DATA_LOCK:
        data = load_data()
        g_map = data.get("google_accounts", {})
        keys_to_del = [k for k, v in g_map.items() if v.get("line_user_id") == line_uid]
        for k in keys_to_del:
            del g_map[k]
        data.get("users", {}).pop(line_uid, None)
        save_data(data)

    return jsonify({"status": "ok", "message": "已刪除帳號與所有綁定紀錄"}), 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
