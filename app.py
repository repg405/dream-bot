import os
import random
from flask import Flask, request, abort

# LINE 官方 SDK (v3)
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# Google Gemini AI SDK
from google import genai

app = Flask(__name__)

# --- 1. 設定金鑰（建議正式上線時改用環境變數） ---
LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "這裡填你的_LINE_Access_Token")
LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "這裡填你的_LINE_Channel_Secret")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "這裡填你的_Gemini_API_Key")

configuration = Configuration(access_token=LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)
ai_client = genai.Client(api_key=GEMINI_API_KEY)

# --- 2. 預先準備好的「今日運勢色卡」 ---
FORTUNE_CARDS = [
    {
        "color": "暖陽橘 🧡",
        "keyword": "行動與好運",
        "love": "★★★★☆",
        "work": "★★★★★",
        "message": "今天適合把一直想做的事情跨出第一步，你的熱情會吸引貴人幫忙！"
    },
    {
        "color": "迷霧藍 💙",
        "keyword": "沉澱與休息",
        "love": "★★★☆☆",
        "work": "★★★☆☆",
        "message": "最近是不是太累了？今天宜放慢腳步，給自己一杯好喝的飲料，答案會自己浮現。"
    },
    {
        "color": "森林綠 💚",
        "keyword": "療癒與轉機",
        "love": "★★★★☆",
        "work": "★★★★☆",
        "message": "原本卡住的事情今天會有小鬆動，試著換個角度想，會發現意想不到的好選擇。"
    },
    {
        "color": "薰衣草紫 💜",
        "keyword": "直覺與靈感",
        "love": "★★★★★",
        "work": "★★★☆☆",
        "message": "相信你今天的第一直覺！晚上特別適合記錄心情或聽首放鬆的音樂。"
    },
]

def ask_gemini_dream(dream_text: str) -> str:
    """呼叫 Gemini AI 進行解夢"""
    prompt = f"""
    你是一位溫柔、富有同理心且懂心理學與傳統象徵的解夢師。
    用戶昨晚夢到了：「{dream_text}」
    請用繁體中文、輕鬆好讀的語氣，分成以下三段回覆（總字數控制在 250 字內，適合在 LINE 閱讀）：
    1. 【潛意識解讀】：從心理壓力或情緒角度分析
    2. 【象徵與提醒】：這個夢可能帶來的生活小提示
    3. 【今日小行動】：給用戶一個今天就能做的小建議
    """
    try:
        response = ai_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        return response.text
    except Exception as e:
        return "抱歉，解夢師現在稍微有點忙碌，請晚一點再試試看喔！"

# --- 3. 接收 LINE 訊息的入口（Webhook） ---
@app.route("/callback", methods=['POST'])
def callback():
    signature = request.headers.get('X-Line-Signature', '')
    body = request.get_data(as_text=True)

    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)

    return 'OK'

# --- 4. 處理用戶傳來的文字訊息 ---
@handler.add(MessageEvent, message=TextMessageContent)
def handle_message(event):
    user_text = event.message.text.strip()

    # 功能一：抽卡 / 今日運勢
    if user_text in ["抽卡", "運勢", "今日運勢"]:
        card = random.choice(FORTUNE_CARDS)
        reply_text = (
            f"✨ 你的今日色卡：{card['color']}\n"
            f"🔑 關鍵字：{card['keyword']}\n"
            f"────────────\n"
            f"💕 感情：{card['love']}\n"
            f"💼 工作：{card['work']}\n"
            f"────────────\n"
            f"💌 今日小語：\n{card['message']}"
        )

    # 功能二：AI 解夢
    elif user_text.startswith("解夢"):
        # 把前面的「解夢」、「：」、「 」去掉，留下夢境內容
        dream_content = user_text.replace("解夢", "", 1).lstrip("：: ").strip()
        if not dream_content:
            reply_text = "想解夢的話，請輸入「解夢：你的夢境」\n例如：解夢：我夢到掉牙齒"
        else:
            reply_text = ask_gemini_dream(dream_content)

    # 其他訊息：引導教學
    else:
        reply_text = (
            "哈囉！歡迎來到你的專屬心靈小占卜 🌙\n\n"
            "你可以對我說：\n"
            "👉 「抽卡」：領取今天的幸運色卡與運勢\n"
            "👉 「解夢：昨晚的夢」：讓 AI 幫你解析夢境\n"
            "（例如：解夢：我夢到在天上飛）"
        )

    # 用免費的 Reply API 回覆用戶
    with ApiClient(configuration) as api_client:
        line_bot_api = MessagingApi(api_client)
        line_bot_api.reply_message(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=reply_text)]
            )
        )

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)