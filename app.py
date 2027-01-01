import os
import json
import uuid
from datetime import datetime, timedelta
from flask import Flask, request, abort, jsonify
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError
from linebot.models import MessageEvent, TextMessage, TextSendMessage, ImageSendMessage

app = Flask(__name__)

# ==========================================
# 環境變數設定（沿用你在 Render 設好的名稱）
# ==========================================
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN', '')
LINE_CHANNEL_SECRET = os.environ.get('LINE_CHANNEL_SECRET', '')
ADMIN_USER_ID = os.environ.get('ADMIN_LINE_USER_ID', '')

line_bot_api = LineBotApi(LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)

# ==========================================
# 暫存資料庫（MVP 測試用；正式上架再換 Supabase/Postgres）
# ==========================================
DATA_FILE = "lianxinan_v1_data.json"

def get_tw_now():
    """取得台灣時間 (UTC+8)，避免 Render 預設 UTC 造成免打擾時段誤判"""
    return datetime.utcnow() + timedelta(hours=8)

def default_settings(mode="elder"):
    return {
        "mode": mode,                     # "elder" 長輩模式 或 "child" 小孩模式
        "low_battery_threshold": 20,      # 低電量提醒門檻 (%)
        "inactivity_hours": 48,           # 失聯預警小時數 (24 / 48 / 72)
        "child_screen_limit_min": 240,    # 小孩模式：單日螢幕使用上限 (分鐘，預設 4 小時)
        "activity_drop_ratio": 0.5,       # 活動量下滑比例 (低於 7 天平均 50% 預警)
        "quiet_start_hour": 23,           # 免打擾開始時間 (23:00)
        "quiet_end_hour": 7,              # 免打擾結束時間 (07:00)
        "alert_cooldown_hours": 2,        # 同一種警報的防洗版冷卻時間 (小時)
    }

def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "members": {},  # 綁定的家人資料（上限 5 位，防陌生人團購）
        "used_trial_devices": [],  # 已領過首綁免費序號的 Android ID（防重裝洗免費）
        "used_trial_users": [],    # 已領過首綁免費序號的 LINE User ID
        "referral_codes": {},      # 推薦序號紀錄 {"LXA-XXXX": {"owner": user_id, "used_by": None, "paid": False}}
        "points": {
            "total": 0,
            "redeemed_this_month": 0,
            "last_month": get_tw_now().strftime("%Y-%m"),
            "promo_free_days": 0,
            "last_share_week": "",
            "last_step_bonus_date": "",
            "last_greet_date": "",
            "greet_count_today": 0
        },
        "pause_until": None
    }

def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def reset_monthly_if_needed(data):
    current_month = get_tw_now().strftime("%Y-%m")
    if data["points"].get("last_month") != current_month:
        data["points"]["last_month"] = current_month
        data["points"]["redeemed_this_month"] = 0

def is_quiet_hour(settings, hour):
    start = settings.get("quiet_start_hour", 23)
    end = settings.get("quiet_end_hour", 7)
    if start > end:
        return hour >= start or hour < end
    return start <= hour < end

def can_send_alert(member, alert_type, now):
    """檢查警報冷卻時間，避免每 15 分鐘重複洗版"""
    last_alerts = member.setdefault("last_alerts", {})
    last_time_str = last_alerts.get(alert_type)
    cooldown = member.get("settings", {}).get("alert_cooldown_hours", 2)

    if last_time_str:
        last_dt = datetime.strptime(last_time_str, "%Y-%m-%d %H:%M:%S")
        if (now - last_dt).total_seconds() < cooldown * 3600:
            return False

    last_alerts[alert_type] = now.strftime("%Y-%m-%d %H:%M:%S")
    return True

def push_alert(message_text, target_user_id=None):
    """優先推播給 QR 碼綁定的 LINE 帳號，未綁定則回退給管理員"""
    recipient = target_user_id or ADMIN_USER_ID
    if recipient and LINE_CHANNEL_ACCESS_TOKEN:
        try:
            line_bot_api.push_message(recipient, TextSendMessage(text=message_text))
        except Exception as e:
            print(f"推播失敗: {e}")

# ==========================================
# 首頁健康檢查
# ==========================================
@app.route("/", methods=["GET"])
def home():
    return "聯馨安 V1.0 後端伺服器運作中！（台灣時間・支援 QR 碼多家庭綁定）", 200

# ==========================================
# 1. 接收 Android App 狀態回報 API（支援長輩/小孩雙模式與 QR 綁定）
# ==========================================
@app.route("/report", methods=["POST"])
def receive_report():
    payload = request.get_json() or {}
    device_id = str(payload.get("device_id", "default_device"))
    name = str(payload.get("name", "家人"))
    mode = payload.get("mode", "elder")  # "elder" 或 "child"
    owner_user_id = str(payload.get("owner_user_id", "")).strip()
    unlocks = int(payload.get("unlocks", 0))
    screen_minutes = int(payload.get("screen_minutes", 0))
    steps = int(payload.get("steps", 0))
    battery = int(payload.get("battery", 100))
    is_charging = bool(payload.get("is_charging", False))

    data = load_data()
    reset_monthly_if_needed(data)
    now = get_tw_now()
    today_str = now.strftime("%Y-%m-%d")

    # 防呆：單一主帳號最多綁定 5 位家人（防陌生人團購）
    if device_id not in data["members"]:
        if len(data["members"]) >= 5:
            return jsonify({"status": "error", "message": "已達單一家庭帳號最多 5 位成員上限"}), 403
        data["members"][device_id] = {
            "name": name,
            "owner_user_id": owner_user_id or ADMIN_USER_ID,
            "settings": default_settings(mode),
            "last_report_time": None,
            "last_alerts": {},
            "battery": battery,
            "is_charging": is_charging,
            "daily_history": []
        }

    member = data["members"][device_id]
    member["name"] = name
    if owner_user_id:
        member["owner_user_id"] = owner_user_id
    member["last_report_time"] = now.strftime("%Y-%m-%d %H:%M:%S")
    member["battery"] = battery
    member["is_charging"] = is_charging
    settings = member["settings"]
    settings["mode"] = mode  # 同步更新 App 端切換的模式

    # 更新今日歷史數據（保留最近 30 天供 7/15/30 天圖表使用）
    history = member["daily_history"]
    today_entry = next((item for item in history if item["date"] == today_str), None)
    if today_entry:
        today_entry.update({"unlocks": unlocks, "screen_minutes": screen_minutes, "steps": steps})
    else:
        history.append({"date": today_str, "unlocks": unlocks, "screen_minutes": screen_minutes, "steps": steps})
        member["daily_history"] = history[-30:]

    # 首綁防呆：首次綁定的裝置發放 1 組「1個月免費試用推薦序號」
    trial_code = None
    if device_id not in data["used_trial_devices"]:
        data["used_trial_devices"].append(device_id)
        trial_code = f"LXA-{uuid.uuid4().hex[:6].upper()}"
        data["referral_codes"][trial_code] = {
            "owner": member.get("owner_user_id") or ADMIN_USER_ID or "owner",
            "used_by": None,
            "paid": False
        }

    # 檢查免打擾模式或半夜免打擾時段
    alerts = []
    is_paused = False
    if data.get("pause_until"):
        if now < datetime.strptime(data["pause_until"], "%Y-%m-%d %H:%M:%S"):
            is_paused = True

    if not is_paused and not is_quiet_hour(settings, now.hour):
        # (A) 低電量提醒（兩種模式共用，含防洗版冷卻）
        if battery <= settings["low_battery_threshold"] and not is_charging:
            if can_send_alert(member, "low_battery", now):
                alerts.append(f"🟡【聯馨安・電量提醒】{name} 手機電量剩 {battery}% 且未充電，晚點可以提醒充電喔！")

        # 計算過去 7 天個人基準線
        past_7 = [h for h in history if h["date"] != today_str][-7:]
        avg_unlocks = sum(h["unlocks"] for h in past_7) / len(past_7) if past_7 else 0
        avg_steps = sum(h["steps"] for h in past_7) / len(past_7) if past_7 else 0

        # 步數/活力達標獎勵（每日限 1 次，防搖步器洗分）
        if len(past_7) >= 3 and (steps >= avg_steps or steps >= 3000):
            if data["points"]["last_step_bonus_date"] != today_str:
                data["points"]["total"] += 5
                data["points"]["last_step_bonus_date"] = today_str

        # (B) 長輩模式：活動量下滑預警
        if settings["mode"] == "elder" and len(past_7) >= 3 and now.hour >= 18:
            ratio = settings["activity_drop_ratio"]
            if avg_unlocks > 0 and avg_steps > 0:
                if unlocks < avg_unlocks * ratio and steps < avg_steps * ratio:
                    if can_send_alert(member, "elder_activity", now):
                        alerts.append(
                            f"🟡【聯馨安・長輩活動預警】{name}\n"
                            f"今日解鎖：{unlocks} 次（平時均 {int(avg_unlocks)}）\n"
                            f"今日步數：{steps} 步（平時均 {int(avg_steps)}）\n"
                            f"活動力明顯下降，建議晚上抽空關心一下！"
                        )

        # (C) 小孩模式：手機使用過長 或 活力下降預警
        if settings["mode"] == "child":
            if screen_minutes >= settings["child_screen_limit_min"]:
                if can_send_alert(member, "child_screen", now):
                    alerts.append(
                        f"🟠【聯馨安・螢幕提醒】{name}\n"
                        f"今日螢幕使用已達 {screen_minutes} 分鐘（超過設定 {settings['child_screen_limit_min']} 分鐘），記得提醒孩子休息喔！"
                    )
            if len(past_7) >= 3 and now.hour >= 18 and avg_steps > 0:
                if steps < avg_steps * settings["activity_drop_ratio"]:
                    if can_send_alert(member, "child_activity", now):
                        alerts.append(
                            f"🟡【聯馨安・活力提醒】{name}\n"
                            f"今日步數僅 {steps} 步（平時均 {int(avg_steps)}），今天活動量偏低，有空可以帶出門走走！"
                        )

    save_data(data)

    for msg in alerts:
        push_alert(msg, member.get("owner_user_id"))

    return jsonify({"status": "ok", "alerts_sent": len(alerts), "new_trial_code": trial_code}), 200

# ==========================================
# 2. 失聯檢查 API（可設排程每小時呼叫）
# ==========================================
@app.route("/check_inactivity", methods=["GET"])
def check_inactivity():
    data = load_data()
    now = get_tw_now()
    if data.get("pause_until") and now < datetime.strptime(data["pause_until"], "%Y-%m-%d %H:%M:%S"):
        return jsonify({"status": "paused"}), 200

    sent = 0
    for dev_id, member in data["members"].items():
        if not member.get("last_report_time"):
            continue
        last_dt = datetime.strptime(member["last_report_time"], "%Y-%m-%d %H:%M:%S")
        hours_diff = (now - last_dt).total_seconds() / 3600
        limit = member["settings"].get("inactivity_hours", 48)
        if hours_diff >= limit and can_send_alert(member, "inactivity", now):
            push_alert(
                f"🔴【聯馨安・緊急預警】{member['name']} 手機已連續 {int(hours_diff)} 小時無回報，請立刻確認狀況！",
                member.get("owner_user_id")
            )
            sent += 1

    save_data(data)
    return jsonify({"status": "checked", "alerts_sent": sent}), 200

# ==========================================
# 3. 推薦序號核銷（真實付費後才發送推廣免費天數，防假帳號洗點）
# ==========================================
@app.route("/confirm_payment", methods=["POST"])
def confirm_payment():
    payload = request.get_json() or {}
    code = str(payload.get("referral_code", "")).strip().upper()
    data = load_data()

    if code in data["referral_codes"] and not data["referral_codes"][code]["paid"]:
        data["referral_codes"][code]["paid"] = True
        data["points"]["promo_free_days"] += 10
        save_data(data)
        owner_id = data["referral_codes"][code].get("owner")
        push_alert(f"🎉【聯馨安・推廣成功】親友已成為正式付費戶（序號 {code}），已發放 10 天免費天數給你！", owner_id)
        return jsonify({"status": "reward_granted"}), 200

    return jsonify({"status": "ignored"}), 200

# ==========================================
# 4. LINE Bot Webhook 與 6 格圖文按鈕指令
# ==========================================
@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return "OK"

@handler.add(MessageEvent, message=TextMessage)
def handle_message(event):
    user_text = event.message.text.strip()
    user_id = event.source.user_id
    data = load_data()
    reset_monthly_if_needed(data)
    now = get_tw_now()
    today_str = now.strftime("%Y-%m-%d")

    # (1) 產生專屬綁定 QR 碼圖片
    if user_text.upper() == "QR":
        qr_data = f"LIANXINAN:{user_id}"
        qr_url = f"https://api.qrserver.com/v1/create-qr-code/?size=300x300&data={qr_data}"
        line_bot_api.reply_message(
            event.reply_token,
            [
                TextSendMessage(text="請打開「聯馨安」Android App 掃描下方 QR 碼，即可自動綁定接收通知喔！"),
                ImageSendMessage(original_content_url=qr_url, preview_image_url=qr_url)
            ]
        )
        return

    elif user_text.upper() == "ID":
        reply = f"你的 LINE User ID 是：\n{user_id}\n\n（也可以直接點選「我的 QR 碼」掃碼綁定喔！）"

    # (2) 查看所有綁定家人的最新狀態
    elif user_text == "狀態":
        if not data["members"]:
            reply = "目前還沒綁定任何家人手機喔！等 Android App 掃碼綁定後就會顯示。"
        else:
            lines = ["【聯馨安・家人最新狀態】"]
            for m in data["members"].values():
                mode_str = "👴長輩" if m["settings"]["mode"] == "elder" else "🧒小孩"
                chg = "充電中⚡" if m["is_charging"] else "未充電"
                today_entry = next((h for h in m["daily_history"] if h["date"] == today_str), {"unlocks": 0, "steps": 0, "screen_minutes": 0})
                lines.append(
                    f"\n• {m['name']}（{mode_str}）\n"
                    f"  電量：{m['battery']}% ({chg})\n"
                    f"  解鎖：{today_entry['unlocks']} 次 | 步數：{today_entry['steps']} 步\n"
                    f"  螢幕時間：{today_entry.get('screen_minutes', 0)} 分鐘"
                )
            reply = "\n".join(lines)

    # (3) 查詢聯馨值與推廣序號
    elif user_text == "聯馨值":
        p = data["points"]
        codes = [c for c, info in data["referral_codes"].items() if not info["used_by"]]
        code_txt = f"\n可用免費試用序號：{codes[0]}" if codes else ""
        reply = (
            f"【我的聯馨值】\n"
            f"目前累積：{p['total']} 點\n"
            f"本月已折抵：{p['redeemed_this_month']} / 5 天（上限 5 天）\n"
            f"推廣免費天數：{p['promo_free_days']} 天（無上限）{code_txt}\n\n"
            f"💡 集滿 700 點點選「兌換」可折抵 5 天！"
        )

    # (4) 兌換免費天數（鎖定每月上限 5 天，守住 NT$49 底線）
    elif user_text == "兌換":
        p = data["points"]
        if p["redeemed_this_month"] >= 5:
            reply = "本月已達 5 天折抵上限囉！剩下的點數將繼續累積榮譽勳章，下個月再來兌換～"
        elif p["total"] >= 700:
            p["total"] -= 700
            p["redeemed_this_month"] += 5
            save_data(data)
            reply = "🎉 兌換成功！已用 700 聯馨值折抵本月 5 天使用天數！"
        else:
            reply = f"目前 {p['total']} 點，距離 700 點還差 {700 - p['total']} 點，多陪家人聊聊或走走就能集滿囉！"

    # (5) 每週社群分享獎勵（防洗分：每週限 1 次）
    elif user_text == "分享":
        current_week = now.strftime("%Y-W%W")
        if data["points"]["last_share_week"] == current_week:
            reply = "本週的社群分享獎勵已經領取過囉！下週再來分享「安心小報」吧。"
        else:
            data["points"]["total"] += 15
            data["points"]["last_share_week"] = current_week
            save_data(data)
            reply = "感謝把溫暖分享給親友！獲得 +15 點聯馨值 💖"

    # (6) 暫停偵測免打擾 / 恢復正常守護
    elif user_text.startswith("暫停"):
        parts = user_text.split()
        days = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 3
        until_dt = now + timedelta(days=days)
        data["pause_until"] = until_dt.strftime("%Y-%m-%d %H:%M:%S")
        save_data(data)
        reply = f"已開啟免打擾模式 {days} 天，直到 {data['pause_until']} 前不會發送異常預警。"

    elif user_text in ["恢復", "取消暫停"]:
        data["pause_until"] = None
        save_data(data)
        reply = "✅ 已解除免打擾模式，聯馨安恢復正常守護與預警通知！"

    # (7) 自訂設定指令
    elif user_text.startswith("設定"):
        parts = user_text.split()
        if len(parts) == 3 and parts[2].isdigit():
            val = int(parts[2])
            for m in data["members"].values():
                if parts[1] == "電量":
                    m["settings"]["low_battery_threshold"] = val
                elif parts[1] == "失聯":
                    m["settings"]["inactivity_hours"] = val
                elif parts[1] == "螢幕":
                    m["settings"]["child_screen_limit_min"] = val
            save_data(data)
            reply = f"✅ 已更新所有成員的「{parts[1]}」通知門檻為：{val}"
        else:
            reply = (
                "【自訂通知設定說明】\n"
                "請輸入：\n"
                "• 設定 電量 15（低於15%提醒）\n"
                "• 設定 失聯 24（24小時沒動靜警報）\n"
                "• 設定 螢幕 180（小孩單日超過180分鐘提醒）\n"
                "• 恢復（解除暫停免打擾）"
            )

    else:
        bonus_msg = ""
        if data["points"]["last_greet_date"] != today_str:
            data["points"]["last_greet_date"] = today_str
            data["points"]["greet_count_today"] = 0
        if data["points"]["greet_count_today"] < 2:
            data["points"]["total"] += 5
            data["points"]["greet_count_today"] += 1
            save_data(data)
            bonus_msg = "\n（今日關懷互動 +5 聯馨值！）"
        reply = f"收到！可點擊下方圖示按鈕，或輸入「設定」調整通知門檻。{bonus_msg}"

    line_bot_api.reply_message(event.reply_token, TextSendMessage(text=reply))

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
