import os
import json
from datetime import datetime, timedelta
from flask import Flask, request, abort, jsonify
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError
from linebot.models import MessageEvent, TextMessage, TextSendMessage, ImageSendMessage

app = Flask(__name__)

LINE_CHANNEL_ACCESS_TOKEN = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN', '')
LINE_CHANNEL_SECRET = os.environ.get('LINE_CHANNEL_SECRET', '')
ADMIN_USER_ID = os.environ.get('ADMIN_LINE_USER_ID', '')

line_bot_api = LineBotApi(LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)

DATA_FILE = "lianxinan_v1_data.json"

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
                data.setdefault("bindings", {})   # {line_user_id: [device_id, ...]}
                data.setdefault("points", {})     # {line_user_id: {...}}
                data.setdefault("pause_until", None)
                return data
        except Exception:
            pass
    return {"members": {}, "bindings": {}, "points": {}, "pause_until": None}

def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def get_user_points(data, user_id):
    uid = user_id or ADMIN_USER_ID or "default_user"
    current_month = get_tw_now().strftime("%Y-%m")
    p = data["points"].setdefault(uid, {
        "total": 100,
        "redeemed_this_month": 0,
        "last_month": current_month,
        "last_share_week": "",
        "last_step_bonus_date": ""
    })
    if p.get("last_month") != current_month:
        p["last_month"] = current_month
        p["redeemed_this_month"] = 0
    return p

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
    if not watchers:
        owner = data["members"].get(device_id, {}).get("owner_user_id")
        if owner:
            watchers.append(owner)
        elif ADMIN_USER_ID:
            watchers.append(ADMIN_USER_ID)
    return list(set(watchers))

def push_alert_to_watchers(data, device_id, msg):
    if not LINE_CHANNEL_ACCESS_TOKEN:
        return
    for uid in get_device_watchers(data, device_id):
        try:
            line_bot_api.push_message(uid, TextSendMessage(text=msg))
        except Exception as e:
            print(f"推播失敗 ({uid}): {e}")

@app.route("/", methods=["GET"])
def home():
    return "聯馨安雙角色後端運作中！", 200

# ==========================================
# 1. 記錄端回報狀態 API
# ==========================================
@app.route("/report", methods=["POST"])
def receive_report():
    p = request.get_json() or {}
    dev_id = str(p.get("device_id", "default"))
    name = str(p.get("name", "家人"))
    mode = p.get("mode", "elder")
    owner_id = str(p.get("owner_user_id", "")).strip()
    unlocks = int(p.get("unlocks", 0))
    screen_min = int(p.get("screen_minutes", 0))
    steps = int(p.get("steps", 0))
    battery = int(p.get("battery", 100))
    is_charging = bool(p.get("is_charging", False))

    data = load_data()
    now = get_tw_now()
    today_str = now.strftime("%Y-%m-%d")

    if dev_id not in data["members"]:
        data["members"][dev_id] = {
            "device_id": dev_id,
            "name": name,
            "owner_user_id": owner_id or ADMIN_USER_ID,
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
        m["daily_history"] = hist[-7:]

    is_paused = data.get("pause_until") and now < datetime.strptime(data["pause_until"], "%Y-%m-%d %H:%M:%S")
    alerts = []

    if not is_paused and not is_quiet_hour(m["settings"], now.hour):
        s = m["settings"]
        if battery <= s["low_battery_threshold"] and not is_charging:
            if can_send_alert(m, "low_battery", now):
                alerts.append(f"🟡【聯馨安・電量提醒】{name} 手機電量剩 {battery}%（未充電），記得提醒充電喔！")
        if mode == "child" and screen_min >= s["child_screen_limit_min"]:
            if can_send_alert(m, "child_screen", now):
                alerts.append(f"🟠【聯馨安・螢幕提醒】{name} 今日已使用手機 {screen_min} 分鐘，記得休息！")

    save_data(data)
    for msg in alerts:
        push_alert_to_watchers(data, dev_id, msg)

    return jsonify({"status": "ok", "alerts_sent": len(alerts)}), 200

# ==========================================
# 2. 被通知端掃碼綁定記錄端 API
# ==========================================
@app.route("/bind_device", methods=["POST"])
def bind_device():
    p = request.get_json() or {}
    line_user_id = str(p.get("line_user_id", "")).strip()
    device_id = str(p.get("device_id", "")).strip()
    if not line_user_id or not device_id:
        return jsonify({"status": "error", "message": "缺少 LINE User ID 或裝置 ID"}), 400

    data = load_data()
    devs = data["bindings"].setdefault(line_user_id, [])
    if device_id not in devs:
        devs.append(device_id)
    if device_id in data["members"]:
        data["members"][device_id]["owner_user_id"] = line_user_id
    save_data(data)
    name = data["members"].get(device_id, {}).get("name", "家人裝置")
    return jsonify({"status": "ok", "message": f"已成功綁定「{name}」"}), 200

# ==========================================
# 3. 查詢被通知端已綁定的家人紀錄與圖表數據 API
# ==========================================
@app.route("/my_members", methods=["GET"])
def my_members():
    line_user_id = str(request.args.get("line_user_id", "")).strip()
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
                "daily_history": m.get("daily_history", [])
            })
    pts = get_user_points(data, line_user_id)
    return jsonify({"status": "ok", "members": result, "points": pts}), 200

# ==========================================
# 4. App 獎勵兌換與分享 API
# ==========================================
@app.route("/rewards/action", methods=["POST"])
def rewards_action():
    p = request.get_json() or {}
    uid = str(p.get("line_user_id", "")).strip()
    action = str(p.get("action", "")).strip()
    data = load_data()
    pts = get_user_points(data, uid)
    now = get_tw_now()

    if action == "redeem":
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

# ==========================================
# 5. 失聯檢查 API
# ==========================================
@app.route("/check_inactivity", methods=["GET"])
def check_inactivity():
    data = load_data()
    now = get_tw_now()
    if data.get("pause_until") and now < datetime.strptime(data["pause_until"], "%Y-%m-%d %H:%M:%S"):
        return jsonify({"status": "paused"}), 200

    sent = 0
    for dev_id, m in data["members"].items():
        if not m.get("last_report_time"):
            continue
        hours = (now - datetime.strptime(m["last_report_time"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
        if hours >= m["settings"].get("inactivity_hours", 48) and can_send_alert(m, "inactivity", now):
            push_alert_to_watchers(data, dev_id, f"🔴【聯馨安・緊急預警】{m['name']} 手機已連續 {int(hours)} 小時無回報，請立刻確認狀況！")
            sent += 1
    save_data(data)
    return jsonify({"status": "checked", "alerts_sent": sent}), 200

# ==========================================
# 6. LINE Bot Webhook
# ==========================================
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
    data = load_data()
    now = get_tw_now()
    today_str = now.strftime("%Y-%m-%d")

    if txt.upper() == "QR":
        qr_url = f"https://api.qrserver.com/v1/create-qr-code/?size=300x300&data=LIANXINAN:{uid}"
        line_bot_api.reply_message(event.reply_token, [
            TextSendMessage(text="請在「聯馨安」App 的「綁定」頁面掃描下方 QR 碼即可綁定 LINE 通知！"),
            ImageSendMessage(original_content_url=qr_url, preview_image_url=qr_url)
        ])
        return

    elif txt.upper() == "ID":
        reply = f"你的 LINE User ID：\n{uid}"

    elif txt == "狀態":
        devs = data["bindings"].get(uid, list(data["members"].keys()))
        if not devs:
            reply = "尚未綁定任何家人手機喔！"
        else:
            lines = ["【聯馨安・家人最新狀態】"]
            for d in devs:
                m = data["members"].get(d)
                if not m: continue
                chg = "充電中⚡" if m["is_charging"] else "未充電"
                h = next((x for x in m["daily_history"] if x["date"] == today_str), {"unlocks": 0, "steps": 0, "screen_minutes": 0})
                lines.append(f"• {m['name']}：{m['battery']}% ({chg})｜{h['steps']}步｜螢幕{h['screen_minutes']}分")
            reply = "\n".join(lines)

    elif txt.startswith("暫停"):
        parts = txt.split()
        days = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 3
        data["pause_until"] = (now + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        save_data(data)
        reply = f"已暫停通知 {days} 天。"

    elif txt in ["恢復", "取消暫停"]:
        data["pause_until"] = None
        save_data(data)
        reply = "✅ 已恢復正常通知。"

    elif txt.startswith("設定"):
        parts = txt.split()
        if len(parts) == 3 and parts[2].isdigit():
            val = int(parts[2])
            for m in data["members"].values():
                if parts[1] == "電量": m["settings"]["low_battery_threshold"] = val
                elif parts[1] == "失聯": m["settings"]["inactivity_hours"] = val
                elif parts[1] == "螢幕": m["settings"]["child_screen_limit_min"] = val
            save_data(data)
            reply = f"✅ 已更新「{parts[1]}」門檻為 {val}"
        else:
            reply = "指令格式：\n• 設定 電量 20\n• 設定 失聯 48\n• 設定 螢幕 240"

    else:
        reply = "常用指令：狀態、QR、ID、暫停 3、恢復、設定"

    line_bot_api.reply_message(event.reply_token, TextSendMessage(text=reply))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
