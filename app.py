import os
import json
import random
import threading
from datetime import datetime, timedelta
from flask import Flask, request, abort, jsonify
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError
from linebot.models import MessageEvent, TextMessage, TextSendMessage, ImageSendMessage
from google.oauth2 import id_token
from google.auth.transport import requests as google_requests

app = Flask(__name__)

LINE_CHANNEL_ACCESS_TOKEN = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN', '')
LINE_CHANNEL_SECRET = os.environ.get('LINE_CHANNEL_SECRET', '')
GOOGLE_CLIENT_ID = "922818754185-ecna1u5sv7fe7ulfi51gp1ocpomja4v9.apps.googleusercontent.com"

line_bot_api = LineBotApi(LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)

DATA_FILE = "lianxinan_v1_data.json"
DATA_LOCK = threading.Lock()
MAX_HISTORY_DAYS = 90

def get_tw_now():
    return datetime.utcnow() + timedelta(hours=8)

def default_settings(mode="elder"):
    return {
        "mode": mode,
        "low_battery_threshold": 20,
        "inactivity_hours": 48,
        "child_screen_limit_min": 240,
        "quiet_start_hour": 23,
        "quiet_end_hour": 7,
        "alert_cooldown_hours": 2,
    }

def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                data.setdefault("members", {})
                data.setdefault("bindings", {})
                data.setdefault("user_pause", {})
                data.setdefault("points", {})
                data.setdefault("bind_codes", {})
                data.setdefault("google_bindings", {})
                return data
        except Exception:
            pass
    return {
        "members": {},
        "bindings": {},
        "user_pause": {},
        "points": {},
        "bind_codes": {},
        "google_bindings": {}
    }

def save_data(data):
    tmp_file = f"{DATA_FILE}.tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, DATA_FILE)

def get_user_points(data, user_id):
    current_month = get_tw_now().strftime("%Y-%m")
    p = data["points"].setdefault(user_id, {
        "total": 100,
        "redeemed_this_month": 0,
        "last_month": current_month,
        "last_share_week": "",
        "last_checkin_date": ""
    })
    if p.get("last_month") != current_month:
        p["last_month"] = current_month
        p["redeemed_this_month"] = 0
    return p

def is_user_paused(data, user_id, now):
    pause_str = data.get("user_pause", {}).get(user_id)
    if not pause_str:
        return False
    try:
        return now < datetime.strptime(pause_str, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return False

def is_quiet_hour(settings, hour):
    s, e = settings.get("quiet_start_hour", 23), settings.get("quiet_end_hour", 7)
    return (hour >= s or hour < e) if s > e else (s <= hour < e)

def can_send_alert(member, alert_type, now):
    last_alerts = member.setdefault("last_alerts", {})
    last_str = last_alerts.get(alert_type)
    cooldown = member.get("settings", {}).get("alert_cooldown_hours", 2)
    if last_str:
        last_dt = datetime.strptime(last_str, "%Y-%m-%d %H:%M:%S")
        if (now - last_dt).total_seconds() < cooldown * 3600:
            return False
    last_alerts[alert_type] = now.strftime("%Y-%m-%d %H:%M:%S")
    return True

def get_device_watchers(data, device_id):
    watchers = [uid for uid, devs in data.get("bindings", {}).items() if device_id in devs]
    owner = data["members"].get(device_id, {}).get("owner_user_id", "").strip()
    if owner:
        watchers.append(owner)
    return list(set(watchers))

def push_alert_to_watchers(data, device_id, msg, now):
    if not LINE_CHANNEL_ACCESS_TOKEN:
        return
    for uid in get_device_watchers(data, device_id):
        if is_user_paused(data, uid, now):
            continue
        try:
            line_bot_api.push_message(uid, TextSendMessage(text=msg))
        except Exception as e:
            print(f"推播失敗 ({uid}): {e}")

def cleanup_expired_codes(data, now):
    codes = data.get("bind_codes", {})
    expired = []
    for c, info in codes.items():
        try:
            if now > datetime.strptime(info["expires_at"], "%Y-%m-%d %H:%M:%S"):
                expired.append(c)
        except Exception:
            expired.append(c)
    for c in expired:
        codes.pop(c, None)

@app.route("/", methods=["GET"])
def home():
    return "聯馨安（完整 4 分頁＋Google 綁定＋解綁刪除＋獎勵＋90天圖表＋嚴格隱私隔離版）運作中！", 200

# ==========================================
# 新增：Google 帳號驗證與綁定路由
# ==========================================
@app.route("/bind_google", methods=["POST"])
def bind_google():
    p = request.get_json() or {}
    token = str(p.get("id_token", "")).strip()
    line_user_id = str(p.get("line_user_id", "")).strip()

    if not token or not line_user_id:
        return jsonify({"status": "error", "message": "缺少 id_token 或 line_user_id"}), 400

    try:
        idinfo = id_token.verify_oauth2_token(
            token,
            google_requests.Request(),
            GOOGLE_CLIENT_ID
        )
        email = idinfo.get("email", "")
        if not email:
            return jsonify({"status": "error", "message": "無法取得 Google Email"}), 400

        with DATA_LOCK:
            data = load_data()
            data["google_bindings"][line_user_id] = {
                "email": email,
                "updated_at": get_tw_now().strftime("%Y-%m-%d %H:%M:%S")
            }
            save_data(data)

        if LINE_CHANNEL_ACCESS_TOKEN:
            try:
                line_bot_api.push_message(
                    line_user_id,
                    TextSendMessage(text=f"✅ 已成功綁定備份 Google 帳號：\n{email}")
                )
            except Exception as e:
                print(f"Google 綁定通知推播失敗 ({line_user_id}): {e}")

        return jsonify({
            "status": "ok",
            "email": email,
            "message": f"✅ 已綁定 Google 帳號：{email}"
        }), 200

    except ValueError as e:
        return jsonify({"status": "error", "message": f"Google 驗證失敗：{str(e)}"}), 401
    except Exception as e:
        return jsonify({"status": "error", "message": f"伺服器錯誤：{str(e)}"}), 500

@app.route("/bind_code/create", methods=["POST"])
def create_bind_code():
    now = get_tw_now()
    expires = now + timedelta(minutes=10)
    with DATA_LOCK:
        data = load_data()
        cleanup_expired_codes(data, now)
        code = f"{random.randint(100000, 999999)}"
        while code in data["bind_codes"]:
            code = f"{random.randint(100000, 999999)}"
        data["bind_codes"][code] = {
            "line_user_id": "",
            "expires_at": expires.strftime("%Y-%m-%d %H:%M:%S")
        }
        save_data(data)
    return jsonify({"status": "ok", "code": code, "expires_in_minutes": 10}), 200

@app.route("/bind_code/check", methods=["GET"])
def check_bind_code():
    code = str(request.args.get("code", "")).strip()
    if len(code) != 6 or not code.isdigit():
        return jsonify({"status": "error", "bound": False, "message": "無效的綁定碼"}), 400

    now = get_tw_now()
    with DATA_LOCK:
        data = load_data()
        cleanup_expired_codes(data, now)
        info = data["bind_codes"].get(code)
        if not info:
            save_data(data)
            return jsonify({"status": "expired", "bound": False, "message": "綁定碼已過期，請重新產生"}), 200
        uid = info.get("line_user_id", "").strip()
        if uid:
            data["bind_codes"].pop(code, None)
            save_data(data)
            return jsonify({"status": "ok", "bound": True, "line_user_id": uid, "message": "✅ LINE 帳號綁定成功！"}), 200

    return jsonify({"status": "pending", "bound": False, "message": "尚未收到 LINE 驗證訊息，請先到官方帳號傳送這 6 碼數字"}), 200

@app.route("/settings/update", methods=["POST"])
def update_settings():
    p = request.get_json() or {}
    uid = str(p.get("line_user_id", "")).strip()
    if not uid:
        return jsonify({"status": "error", "message": "請先綁定 LINE 帳號"}), 400

    low_bat = p.get("low_battery_threshold")
    inact = p.get("inactivity_hours")
    screen = p.get("child_screen_limit_min")
    pause_days = p.get("pause_days")

    now = get_tw_now()
    with DATA_LOCK:
        data = load_data()
        if pause_days is not None:
            if int(pause_days) <= 0:
                data["user_pause"].pop(uid, None)
            else:
                data["user_pause"][uid] = (now + timedelta(days=int(pause_days))).strftime("%Y-%m-%d %H:%M:%S")

        devs = data["bindings"].get(uid, [])
        for d in devs:
            m = data["members"].get(d)
            if not m:
                continue
            if low_bat is not None:
                m["settings"]["low_battery_threshold"] = max(5, min(80, int(low_bat)))
            if inact is not None:
                m["settings"]["inactivity_hours"] = max(6, min(168, int(inact)))
            if screen is not None:
                m["settings"]["child_screen_limit_min"] = max(30, min(720, int(screen)))
        save_data(data)

    return jsonify({"status": "ok", "message": "✅ 通知設定已儲存（僅套用在你綁定的家人）"}), 200

@app.route("/unbind_device", methods=["POST"])
def unbind_device():
    p = request.get_json() or {}
    uid = str(p.get("line_user_id", "")).strip()
    dev_id = str(p.get("device_id", "")).strip()
    if not uid or not dev_id:
        return jsonify({"status": "error", "message": "缺少帳號或裝置資訊"}), 400

    with DATA_LOCK:
        data = load_data()
        devs = data["bindings"].get(uid, [])
        if dev_id in devs:
            devs.remove(dev_id)
        m = data["members"].get(dev_id)
        if m and m.get("owner_user_id") == uid:
            m["owner_user_id"] = ""
        save_data(data)

    return jsonify({"status": "ok", "message": "✅ 已解除該裝置綁定"}), 200

@app.route("/account/delete", methods=["POST"])
def delete_account():
    p = request.get_json() or {}
    uid = str(p.get("line_user_id", "")).strip()
    if not uid:
        return jsonify({"status": "error", "message": "缺少 line_user_id"}), 400

    with DATA_LOCK:
        data = load_data()
        data["bindings"].pop(uid, None)
        data["points"].pop(uid, None)
        data["user_pause"].pop(uid, None)
        data["google_bindings"].pop(uid, None)
        for m in data["members"].values():
            if m.get("owner_user_id") == uid:
                m["owner_user_id"] = ""
        save_data(data)

    return jsonify({"status": "ok", "message": "✅ 已清除你的帳號與綁定紀錄"}), 200

@app.route("/report", methods=["POST"])
def receive_report():
    p = request.get_json() or {}
    dev_id = str(p.get("device_id", "")).strip()
    if not dev_id:
        return jsonify({"status": "error", "message": "缺少 device_id"}), 400

    name = str(p.get("name", "家人")).strip()[:20] or "家人"
    mode = p.get("mode", "elder") if p.get("mode") in ["elder", "child"] else "elder"
    owner_id = str(p.get("owner_user_id", "")).strip()
    unlocks = int(p.get("unlocks", 0))
    screen_min = int(p.get("screen_minutes", 0))
    steps = int(p.get("steps", 0))
    battery = int(p.get("battery", 100))
    is_charging = bool(p.get("is_charging", False))

    now = get_tw_now()
    today_str = now.strftime("%Y-%m-%d")
    alerts = []

    with DATA_LOCK:
        data = load_data()
        if dev_id not in data["members"]:
            data["members"][dev_id] = {
                "device_id": dev_id,
                "name": name,
                "owner_user_id": owner_id,
                "settings": default_settings(mode),
                "last_report_time": None,
                "last_alerts": {},
                "battery": battery,
                "is_charging": is_charging,
                "daily_history": []
            }

        m = data["members"][dev_id]
        m["device_id"] = dev_id
        m["name"] = name
        if owner_id:
            m["owner_user_id"] = owner_id
            devs = data["bindings"].setdefault(owner_id, [])
            if dev_id not in devs:
                devs.append(dev_id)

        m["last_report_time"] = now.strftime("%Y-%m-%d %H:%M:%S")
        m["battery"] = battery
        m["is_charging"] = is_charging
        m["settings"]["mode"] = mode

        hist = m["daily_history"]
        entry = next((h for h in hist if h["date"] == today_str), None)
        if entry:
            entry.update({"unlocks": unlocks, "screen_minutes": screen_min, "steps": steps})
        else:
            hist.append({"date": today_str, "unlocks": unlocks, "screen_minutes": screen_min, "steps": steps})
            m["daily_history"] = hist[-MAX_HISTORY_DAYS:]

        if not is_quiet_hour(m["settings"], now.hour):
            s = m["settings"]
            if battery <= s["low_battery_threshold"] and not is_charging:
                if can_send_alert(m, "low_battery", now):
                    alerts.append(f"🟡【聯馨安・電量提醒】{name} 手機電量剩 {battery}%（未充電），記得提醒充電喔！")
            if mode == "child" and screen_min >= s["child_screen_limit_min"]:
                if can_send_alert(m, "child_screen", now):
                    alerts.append(f"🟠【聯馨安・螢幕提醒】{name} 今日已使用手機 {screen_min} 分鐘，記得休息！")

        save_data(data)

    for msg in alerts:
        push_alert_to_watchers(data, dev_id, msg, now)

    return jsonify({"status": "ok", "alerts_sent": len(alerts)}), 200

@app.route("/bind_device", methods=["POST"])
def bind_device():
    p = request.get_json() or {}
    line_user_id = str(p.get("line_user_id", "")).strip()
    device_id = str(p.get("device_id", "")).strip()
    if not line_user_id or not device_id:
        return jsonify({"status": "error", "message": "缺少 LINE User ID 或裝置 ID"}), 400

    with DATA_LOCK:
        data = load_data()
        devs = data["bindings"].setdefault(line_user_id, [])
        if device_id not in devs:
            devs.append(device_id)
        save_data(data)
        name = data["members"].get(device_id, {}).get("name", "家人裝置")

    return jsonify({"status": "ok", "message": f"已成功綁定「{name}」"}), 200

@app.route("/my_members", methods=["GET"])
def my_members():
    line_user_id = str(request.args.get("line_user_id", "")).strip()
    if not line_user_id:
        return jsonify({"status": "error", "message": "缺少 line_user_id", "members": []}), 400

    with DATA_LOCK:
        data = load_data()
        devs = data["bindings"].get(line_user_id, [])
        result = []
        for dev_id in devs:
            m = data["members"].get(dev_id)
            if m:
                result.append({
                    "device_id": dev_id,
                    "name": m.get("name", "家人"),
                    "mode": m.get("settings", {}).get("mode", "elder"),
                    "battery": m.get("battery", 0),
                    "is_charging": m.get("is_charging", False),
                    "last_report_time": m.get("last_report_time", "尚未回報"),
                    "child_screen_limit_min": m.get("settings", {}).get("child_screen_limit_min", 240),
                    "daily_history": m.get("daily_history", [])
                })
        pts = get_user_points(data, line_user_id)

    return jsonify({"status": "ok", "members": result, "points": pts}), 200

@app.route("/rewards/action", methods=["POST"])
def rewards_action():
    p = request.get_json() or {}
    uid = str(p.get("line_user_id", "")).strip()
    action = str(p.get("action", "")).strip()
    if not uid:
        return jsonify({"status": "error", "message": "請先到「設定」頁綁定 LINE 帳號"}), 400

    now = get_tw_now()
    today_str = now.strftime("%Y-%m-%d")
    with DATA_LOCK:
        data = load_data()
        pts = get_user_points(data, uid)

        if action == "checkin":
            if pts.get("last_checkin_date") == today_str:
                msg = "今天已經領過每日互動 +5 點囉，明天再來！"
            else:
                pts["total"] += 5
                pts["last_checkin_date"] = today_str
                save_data(data)
                msg = "🎉 簽到成功！獲得每日互動 +5 點聯馨值"
        elif action == "redeem":
            if pts["redeemed_this_month"] >= 5:
                msg = "本月已達 5 天折抵上限囉！"
            elif pts["total"] >= 700:
                pts["total"] -= 700
                pts["redeemed_this_month"] += 5
                save_data(data)
                msg = "🎉 兌換成功！已用 700 點折抵 5 天。"
            else:
                msg = f"目前 {pts['total']} 點，還差 {700 - pts['total']} 點才能兌換 5 天。"
        elif action == "share":
            wk = now.strftime("%Y-W%W")
            if pts.get("last_share_week") == wk:
                msg = "本週分享獎勵已領取過囉！"
            else:
                pts["total"] += 15
                pts["last_share_week"] = wk
                save_data(data)
                msg = "感謝分享！獲得 +15 點聯馨值 💖"
        else:
            msg = "未知操作"

    return jsonify({"status": "ok", "message": msg, "points": pts}), 200

@app.route("/check_inactivity", methods=["GET"])
def check_inactivity():
    now = get_tw_now()
    pending_alerts = []

    with DATA_LOCK:
        data = load_data()
        for dev_id, m in data["members"].items():
            if not m.get("last_report_time"):
                continue
            hours = (now - datetime.strptime(m["last_report_time"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
            if hours >= m["settings"].get("inactivity_hours", 48) and can_send_alert(m, "inactivity", now):
                pending_alerts.append((dev_id, f"🔴【聯馨安・緊急預警】{m['name']} 手機已連續 {int(hours)} 小時無回報，請立刻確認狀況！"))
        save_data(data)

    for dev_id, msg in pending_alerts:
        push_alert_to_watchers(data, dev_id, msg, now)

    return jsonify({"status": "checked", "alerts_sent": len(pending_alerts)}), 200

@app.route("/callback", methods=["POST"])
def callback():
    sig = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, sig)
    except InvalidSignatureError:
        abort(400)
    return "OK"

@handler.add(MessageEvent, message=TextMessage)
def handle_message(event):
    txt = event.message.text.strip()
    uid = event.source.user_id
    now = get_tw_now()
    today_str = now.strftime("%Y-%m-%d")

    with DATA_LOCK:
        data = load_data()
        cleanup_expired_codes(data, now)

        if len(txt) == 6 and txt.isdigit():
            if txt in data["bind_codes"]:
                data["bind_codes"][txt]["line_user_id"] = uid
                save_data(data)
                reply = "✅ 驗證成功！\n請切回「聯馨安」App，點擊「檢查綁定狀態」即可完成綁定。"
            else:
                reply = "⚠️ 這個 6 碼綁定碼不存在或已過期，請在 App 重新產生喔！"

        elif txt.upper() == "QR":
            qr_url = f"https://api.qrserver.com/v1/create-qr-code/?size=300x300&data=LIANXINAN:{uid}"
            line_bot_api.reply_message(event.reply_token, [
                TextSendMessage(text="請在「聯馨安」App 的「設定」頁面綁定 LINE 通知！"),
                ImageSendMessage(original_content_url=qr_url, preview_image_url=qr_url)
            ])
            return

        elif txt.upper() == "ID":
            reply = f"你的專屬 LINE User ID：\n{uid}"

        elif txt == "狀態":
            devs = data["bindings"].get(uid, [])
            if not devs:
                reply = "你目前尚未綁定任何家人手機喔！\n請在 App 的「設定」頁掃描家人手機 QR 碼。"
            else:
                lines = ["【聯馨安・我的家人最新狀態】"]
                found = False
                for d in devs:
                    m = data["members"].get(d)
                    if not m:
                        continue
                    found = True
                    chg = "充電中⚡" if m["is_charging"] else "未充電"
                    h = next((x for x in m["daily_history"] if x["date"] == today_str), {"unlocks": 0, "steps": 0, "screen_minutes": 0})
                    lines.append(f"• {m['name']}：{m['battery']}% ({chg})｜{h['steps']}步｜螢幕{h['screen_minutes']}分")
                reply = "\n".join(lines) if found else "已綁定家人裝置，等待首次回報中。"

        elif txt.startswith("暫停"):
            parts = txt.split()
            days = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 3
            data["user_pause"][uid] = (now + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
            save_data(data)
            reply = f"已暫停「你個人」的通知 {days} 天（不影響其他家庭）。"

        elif txt in ["恢復", "取消暫停"]:
            data["user_pause"].pop(uid, None)
            save_data(data)
            reply = "✅ 已恢復你的正常通知。"

        elif txt.startswith("設定"):
            parts = txt.split()
            devs = data["bindings"].get(uid, [])
            if not devs:
                reply = "你尚未綁定任何家人手機，無法調整設定喔！"
            elif len(parts) == 3 and parts[2].isdigit():
                val = int(parts[2])
                updated = 0
                for d in devs:
                    m = data["members"].get(d)
                    if not m:
                        continue
                    if parts[1] == "電量":
                        m["settings"]["low_battery_threshold"] = val; updated += 1
                    elif parts[1] == "失聯":
                        m["settings"]["inactivity_hours"] = val; updated += 1
                    elif parts[1] == "螢幕":
                        m["settings"]["child_screen_limit_min"] = val; updated += 1
                if updated > 0:
                    save_data(data)
                    reply = f"✅ 已更新你所綁定的家人「{parts[1]}」門檻為 {val}"
                else:
                    reply = "目前只支援設定：電量、失聯、螢幕"
            else:
                reply = "指令格式：\n• 設定 電量 20\n• 設定 失聯 48\n• 設定 螢幕 240"

        else:
            reply = "常用指令：狀態、ID、暫停 3、恢復、設定\n（若要綁定 App，請直接傳送 App 顯示的 6 碼數字）"

    line_bot_api.reply_message(event.reply_token, TextSendMessage(text=reply))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
