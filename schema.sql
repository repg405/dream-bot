-- 啟用 UUID 產生套件
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. 使用者資料表
CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    line_user_id    VARCHAR(128) UNIQUE,
    google_email    VARCHAR(255) UNIQUE,
    display_name    VARCHAR(100) NOT NULL,
    phone           VARCHAR(30),
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. 使用者個人偏好表
CREATE TABLE user_preferences (
    user_id         UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    language        VARCHAR(20) NOT NULL DEFAULT 'zh-TW',      -- zh-TW / nan-TW
    font_scale      VARCHAR(20) NOT NULL DEFAULT 'large',      -- normal / large / xlarge
    tts_voice       VARCHAR(80) NOT NULL DEFAULT 'zh-TW-HsiaoChenNeural',
    tts_rate        VARCHAR(20) NOT NULL DEFAULT '-5%',
    daily_ai_limit  INT NOT NULL DEFAULT 10,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. 家庭群組表
CREATE TABLE families (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_name     VARCHAR(100) NOT NULL,
    created_by      UUID NOT NULL REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. 家庭成員與角色表（後端判斷 role 的唯一依據，不信任前端傳入的 role）
CREATE TABLE family_members (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id       UUID NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role            VARCHAR(20) NOT NULL CHECK (role IN ('senior', 'family', 'admin')),
    nickname        VARCHAR(50),                               -- 例如：爸爸、媽媽、大兒子
    status          VARCHAR(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'invited', 'removed')),
    joined_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (family_id, user_id, role)
);

-- 5. 細粒度授權表（長輩本人逐項控制分享給誰）
CREATE TABLE permissions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id       UUID NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    grantor_id      UUID NOT NULL REFERENCES users(id),        -- 授權者（長輩本人）
    grantee_id      UUID NOT NULL REFERENCES users(id),        -- 被授權者（家人）
    scope           VARCHAR(50) NOT NULL CHECK (scope IN (
                        'vitality_summary',   -- 每日活力摘要（F01）
                        'schedule_read',      -- 查詢行程與提醒（F02）
                        'schedule_write',     -- 代建長輩提醒（F05）
                        'health_read',        -- 回診及健康提醒摘要（F04）
                        'alert_receive',      -- 接收關懷通知原因（F03）
                        'message_send'        -- 傳送家庭留言（F07/F08）
                    )),
    is_granted      BOOLEAN NOT NULL DEFAULT TRUE,
    granted_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at      TIMESTAMPTZ,
    expires_at      TIMESTAMPTZ,
    UNIQUE (family_id, grantor_id, grantee_id, scope)
);

-- 6. 長輩提醒表（S01, S03, S04, S05, F02, F04, F05）
CREATE TABLE senior_reminders (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id       UUID NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    senior_user_id  UUID NOT NULL REFERENCES users(id),        -- 資料所屬長輩
    created_by      UUID NOT NULL REFERENCES users(id),        -- 建立者（可能是本人或獲授權的家人）
    category        VARCHAR(30) NOT NULL DEFAULT 'life' CHECK (category IN ('life', 'medication', 'clinic', 'health')),
    remind_date     DATE NOT NULL,
    remind_time     TIME NOT NULL DEFAULT '09:00',
    content         TEXT NOT NULL,
    is_private      BOOLEAN NOT NULL DEFAULT FALSE,            -- TRUE 時即使家人有授權也看不到
    source          VARCHAR(30) NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'ai_chat', 'doc_scan', 'family_assist')),
    status          VARCHAR(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'cancelled')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 7. 家人自己的提醒表（F06：與長輩資料完全隔離）
CREATE TABLE family_reminders (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id   UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    target_senior_id UUID REFERENCES users(id),                -- 可選：提醒要聯絡哪位長輩
    remind_date     DATE NOT NULL,
    remind_time     TIME NOT NULL DEFAULT '19:00',
    content         TEXT NOT NULL,
    status          VARCHAR(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'cancelled')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 8. 家庭文字／語音留言表（S06, S07, F07, F08）
CREATE TABLE messages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id       UUID NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    sender_id       UUID NOT NULL REFERENCES users(id),
    receiver_id     UUID NOT NULL REFERENCES users(id),
    msg_type        VARCHAR(20) NOT NULL DEFAULT 'text' CHECK (msg_type IN ('text', 'voice')),
    content         TEXT NOT NULL,
    audio_url       TEXT,                                      -- 送出後才合成語音並記錄 URL
    delivery_status VARCHAR(20) NOT NULL DEFAULT 'sent' CHECK (delivery_status IN ('sent', 'delivered', 'failed')),
    is_read         BOOLEAN NOT NULL DEFAULT FALSE,
    read_at         TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 9. 關懷通知事件表（F03：明確區分「生活異常」與「裝置資料缺失」）
CREATE TABLE notification_events (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id           UUID NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    senior_user_id      UUID NOT NULL REFERENCES users(id),
    event_type          VARCHAR(40) NOT NULL CHECK (event_type IN (
                            'low_activity',         -- 活動量連續下降
                            'low_battery',          -- 裝置電量過低（資料品質提醒）
                            'missing_data',         -- 缺少資料（不可解讀為無活動）
                            'reminder_created'      -- 家人代建提醒通知
                        )),
    data_completeness   VARCHAR(20) NOT NULL DEFAULT 'complete' CHECK (data_completeness IN ('complete', 'partial', 'missing')),
    summary_text        TEXT NOT NULL,                         -- 白話給家人看的說明
    status              VARCHAR(20) NOT NULL DEFAULT 'unread' CHECK (status IN ('unread', 'acknowledged', 'resolved')),
    triggered_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at         TIMESTAMPTZ
);

-- 10. 待確認任務表（確認卡片草稿：防重複點擊＋有效期限）
CREATE TABLE pending_actions (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id         UUID NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    actor_user_id     UUID NOT NULL REFERENCES users(id),      -- 發起人
    target_user_id    UUID NOT NULL REFERENCES users(id),      -- 目標對象
    intent_code       VARCHAR(10) NOT NULL,                    -- S03 / S04 / S05 / S07 / S10 / F05 / F06 / F07 / F08
    idempotency_key   VARCHAR(100) NOT NULL UNIQUE,            -- 防重複點擊
    payload_json      JSONB NOT NULL,                          -- 確認卡片顯示與執行所需參數
    before_state_json JSONB,                                   -- 供 S10（改授權）或 S04（改提醒）顯示變更前後對比
    status            VARCHAR(20) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'cancelled', 'expired', 'failed')),
    expires_at        TIMESTAMPTZ NOT NULL,
    executed_at       TIMESTAMPTZ,
    error_message     TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 11. 稽核紀錄表（追蹤誰在何時執行了什麼）
CREATE TABLE action_logs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id      VARCHAR(100),
    family_id       UUID REFERENCES families(id),
    actor_user_id   UUID REFERENCES users(id),
    actor_role      VARCHAR(20),                               -- 由後端驗證後寫入
    target_user_id  UUID REFERENCES users(id),
    intent_code     VARCHAR(20),
    action_result   VARCHAR(20) NOT NULL CHECK (action_result IN ('success', 'denied', 'failed')),
    detail_json     JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 常用查詢索引
CREATE INDEX idx_senior_reminders_lookup ON senior_reminders(senior_user_id, remind_date, status);
CREATE INDEX idx_family_reminders_lookup ON family_reminders(owner_user_id, remind_date, status);
CREATE INDEX idx_permissions_check ON permissions(family_id, grantor_id, grantee_id, scope, is_granted);
CREATE INDEX idx_notification_events_lookup ON notification_events(senior_user_id, status, triggered_at DESC);
CREATE INDEX idx_pending_actions_actor ON pending_actions(actor_user_id, status, expires_at);