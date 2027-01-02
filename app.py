import os
import json
import base64
import asyncio
import io
from datetime import datetime
from flask import Flask, request, jsonify, send_file
from google import genai
from google.genai import types
import edge_tts
import psycopg2

# 1. Flask 初始化（一定要在所有 @app.route 之前）
app = Flask(__name__)

# 初始化 Gemini 客戶端（自動讀取環境變數 GEMINI_API_KEY）
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# 模型選擇
GEMINI_MODEL_SCAN = "gemini-3.5-flash-lite"
GEMINI_MODEL_CHAT = "gemini-3.5-flash-lite"

# 台灣中文自然女聲（其他可選：zh-TW-HsiaoYuNeural、zh-TW-YunJheNeural）
TTS_VOICE = "zh-TW-HsiaoChenNeural"

# 免費版每日用量上限
DAILY_CHAT_LIMIT = 10
DAILY_SCAN_LIMIT = 3

# 資料庫連線網址（讀取 Render 環境變數 DATABASE_URL）
DATABASE_URL = os.environ.get("DATABASE_URL", "")

ai_usage_log = {}

def get_db_connection():
    if not DATABASE_URL:
        return None
    return psycopg2.connect(DATABASE_URL)

def init_db():
    """啟動時自動讀取 schema.sql 建立資料表（若資料表已存在則略過，不會蓋掉資料）"""
    if not DATABASE_URL:
        print("⚠️ 尚未設定 DATABASE_URL，略過自動建表")
        return
    try:
        conn = get_db_connection()
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE table_schema = 'public' AND table_name = 'users'
            );
        """)
        exists = cur.fetchone()[0]
        if not exists:
            schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
            if os.path.exists(schema_path):
                with open(schema_path, "r", encoding="utf-8") as f:
                    sql_script = f.read()
                cur.execute(sql_script)
                print("✅ 已成功執行 schema.sql，11 張資料表建立完成！")
            else:
                print("⚠️ 找不到 schema.sql 檔案")
        else:
            print("ℹ️ 資料表已存在，無需重複建立")
        cur.close()
        conn.close()
    except Exception as e:
        print(f"❌ init_db 失敗：{str(e)}")

# 伺服器啟動時自動執行檢查與建表（一定要放在 def init_db(): 下面）
init_db()

def check_and_add_usage(user_key: str, feature: str, limit: int):
    today = datetime.now().strftime("%Y-%m-%d")
    record = ai_usage_log.get(user_key, {})
    if record.get("date") != today:
        record = {"date": today, "chat": 0, "scan": 0}
    used = record.get(feature, 0)
    if used >= limit:
        return False, used, limit
    record[feature] = used + 1
    ai_usage_log[user_key] = record
    return True, used + 1, limit

@app.route("/", methods=["GET"])
def health_check():
    return jsonify({"status": "ok", "message": "聯馨安後端運作中"}), 200

@app.route("/db/check", methods=["GET"])
def db_check():
    """用瀏覽器打開此網址，即可確認 PostgreSQL 與 11 張表是否建立成功"""
    if not DATABASE_URL:
        return jsonify({"status": "error", "message": "尚未設定環境變數 DATABASE_URL"}), 500
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            SELECT table_name 
            FROM information_schema.tables 
            WHERE table_schema = 'public' 
            ORDER BY table_name;
        """)
        tables = [row[0] for row in cur.fetchall()]
        cur.close()
        conn.close()
        return jsonify({
            "status": "ok",
            "table_count": len(tables),
            "tables": tables
        }), 200
    except Exception as e:
        return jsonify({"status": "error", "message": f"資料庫連線失敗：{str(e)}"}), 500

@app.route("/ai/chat", methods=["POST"])
def ai_chat():
    if not gemini_client:
        return jsonify({"status": "error", "message": "後端尚未設定 GEMINI_API_KEY"}), 500

    data = request.get_json(silent=True) or {}
    user_key = data.get("device_id") or data.get("line_user_id") or "guest"
    message = (data.get("message") or "").strip()
    if not message:
        return jsonify({"status": "error", "message": "訊息不能為空"}), 400

    allowed, used, limit = check_and_add_usage(user_key, "chat", DAILY_CHAT_LIMIT)
    if not allowed:
        return jsonify({
            "status": "limit",
            "reply": f"今天 AI 聊天的免費次數（{limit} 次）已經用完囉，明天再繼續聊吧！",
            "used": used,
            "limit": limit
        }), 429

    try:
        resp = gemini_client.models.generate_content(
            model=GEMINI_MODEL_CHAT,
            contents=message,
            config=types.GenerateContentConfig(
                system_instruction="你是「聯馨安」的貼心生活助理。請用溫暖、親切、口語化的繁體中文回答，句子簡短清楚，方便手機語音朗讀給家人聽。若涉及醫療診斷或急症，請溫和提醒務必諮詢醫師。",
                max_output_tokens=300,
                temperature=0.6
            )
        )
        return jsonify({
            "status": "ok",
            "reply": resp.text.strip(),
            "used": used,
            "limit": limit
        })
    except Exception as e:
        return jsonify({"status": "error", "message": f"AI 暫時無法回應：{str(e)}"}), 500

@app.route("/ai/scan_doc", methods=["POST"])
def ai_scan_doc():
    if not gemini_client:
        return jsonify({"status": "error", "message": "後端尚未設定 GEMINI_API_KEY"}), 500

    data = request.get_json(silent=True) or {}
    user_key = data.get("device_id") or data.get("line_user_id") or "guest"
    image_b64 = (data.get("image_base64") or "").strip()
    if not image_b64:
        return jsonify({"status": "error", "message": "沒有收到圖片資料"}), 400

    allowed, used, limit = check_and_add_usage(user_key, "scan", DAILY_SCAN_LIMIT)
    if not allowed:
        return jsonify({
            "status": "limit",
            "message": f"今天拍照辨識的免費次數（{limit} 張）已經用完囉，明天再試吧！",
            "items": [],
            "used": used,
            "limit": limit
        }), 429

    try:
        image_bytes = base64.b64decode(image_b64)
        today_str = datetime.now().strftime("%Y/%m/%d")
        prompt = (
            f"今天是 {today_str}。請辨識這張圖片（可能是藥袋、藥單、回診單或通知單），"
            "把裡面所有值得提醒的事項（例如回診日期時間、抽血檢查、領藥、重要注意事項）條列出來。"
            "請嚴格只回傳 JSON 陣列格式，不要加任何 markdown 標記或額外文字，格式如下："
            '[{"date":"YYYY/MM/DD","time":"HH:mm","content":"簡短清楚的繁體中文提醒內容"}]。'
            "如果單據上沒有明確時間，time 預設填 09:00；如果沒有明確日期，date 預設填今天。"
        )
        resp = gemini_client.models.generate_content(
            model=GEMINI_MODEL_SCAN,
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
                prompt
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1
            )
        )
        raw_text = (resp.text or "[]").strip()
        items = json.loads(raw_text)
        if not isinstance(items, list):
            items = []
        return jsonify({
            "status": "ok",
            "items": items,
            "used": used,
            "limit": limit
        })
    except Exception as e:
        return jsonify({"status": "error", "message": f"辨識失敗：{str(e)}", "items": []}), 500

@app.route("/ai/tts", methods=["POST"])
def ai_tts():
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"status": "error", "message": "文字不能為空"}), 400

    text = text[:300]

    async def synthesize():
        communicate = edge_tts.Communicate(text, TTS_VOICE, rate="-5%")
        audio_bytes = bytearray()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_bytes.extend(chunk["data"])
        return bytes(audio_bytes)

    try:
        mp3_data = asyncio.run(synthesize())
        return send_file(
            io.BytesIO(mp3_data),
            mimetype="audio/mpeg",
            as_attachment=False,
            download_name="reply.mp3"
        )
    except Exception as e:
        return jsonify({"status": "error", "message": f"語音合成失敗：{str(e)}"}), 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
