"""
ALSHKA AI — Enterprise Discord Server Architecture & Wick-Inspired Security Suite.
الوحدة الكاملة لبناء السيرفر الاحترافي، الصلاحيات الدقيقة (RBAC)، 25 قناة لوق منفصلة،
نظام الحماية (Anti-Nuke / Anti-Raid / Anti-Spam / Quarantine / Lockdown / Panic Mode)،
التذاكر (Tickets + Transcript)، التحقق (Verification)، ونظام الإدارة والعقوبات بقاعدة بيانات SQLite في /data.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import re
import sqlite3
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Callable

import discord
from discord import app_commands

# ═══════════════════════════════════════════════════════════════════════════
# 1) الثوابت والهيكلية الكاملة للسيرفر (16 رتبة + 9 أقسام + 25 قناة لوق)
# ═══════════════════════════════════════════════════════════════════════════

ROLE_SPECS: list[dict] = [
    {"key": "owner", "name": "👑 Server Owner", "color": 0xF1C40F, "hoist": True, "mentionable": False, "tier": "owner"},
    {"key": "co_owner", "name": "💎 Co-Owner", "color": 0xE67E22, "hoist": True, "mentionable": False, "tier": "co_owner"},
    {"key": "head_admin", "name": "🔱 Head Administrator", "color": 0xE74C3C, "hoist": True, "mentionable": True, "tier": "head_admin"},
    {"key": "admin", "name": "🛡️ Administrator", "color": 0xC0392B, "hoist": True, "mentionable": True, "tier": "admin"},
    {"key": "mod", "name": "🔨 Moderator", "color": 0x3498DB, "hoist": True, "mentionable": True, "tier": "mod"},
    {"key": "jmod", "name": "🧰 Junior Moderator", "color": 0x5DADE2, "hoist": True, "mentionable": True, "tier": "jmod"},
    {"key": "support", "name": "🎫 Support Team", "color": 0x1ABC9C, "hoist": True, "mentionable": True, "tier": "support"},
    {"key": "bot_mgr", "name": "🤖 Bot Manager", "color": 0x9B59B6, "hoist": True, "mentionable": True, "tier": "bot_mgr"},
    {"key": "designer", "name": "🎨 Designer", "color": 0xE91E63, "hoist": True, "mentionable": False, "tier": "designer"},
    {"key": "vip", "name": "🎮 VIP", "color": 0xF39C12, "hoist": True, "mentionable": False, "tier": "vip"},
    {"key": "premium", "name": "⭐ Premium", "color": 0x2ECC71, "hoist": True, "mentionable": False, "tier": "premium"},
    {"key": "member", "name": "👥 Member", "color": 0x95A5A6, "hoist": False, "mentionable": False, "tier": "member"},
    {"key": "new_member", "name": "🆕 New Member", "color": 0xBDC3C7, "hoist": False, "mentionable": False, "tier": "new_member"},
    {"key": "muted", "name": "🔇 Muted", "color": 0x7F8C8D, "hoist": False, "mentionable": False, "tier": "muted"},
    {"key": "quarantine", "name": "🚫 Quarantine", "color": 0x2C3E50, "hoist": True, "mentionable": False, "tier": "quarantine"},
    {"key": "bots", "name": "🤖 Bots", "color": 0x5865F2, "hoist": True, "mentionable": False, "tier": "bots"},
]

GRANULAR_LOG_CHANNELS: list[tuple[str, str]] = [
    ("log-joins", "سجل انضمام الأعضاء الجدد"),
    ("log-leaves", "سجل مغادرة الأعضاء"),
    ("log-bans", "سجل الحظر وفك الحظر"),
    ("log-kicks", "سجل الطرد"),
    ("log-timeouts", "سجل التايم آوت"),
    ("log-warnings", "سجل التحذيرات"),
    ("log-messages", "سجل الرسائل العام والمسح الجماعي"),
    ("log-message-edits", "سجل تعديل الرسائل"),
    ("log-message-deletes", "سجل حذف الرسائل"),
    ("log-voice", "سجل الرومات الصوتية و AFK"),
    ("log-nickname", "سجل تغيير الألقاب"),
    ("log-roles", "سجل إنشاء وحذف وتعديل الرتب"),
    ("log-role-changes", "سجل إعطاء وسحب الرتب من الأعضاء"),
    ("log-channel-create", "سجل إنشاء القنوات والأقسام"),
    ("log-channel-delete", "سجل حذف القنوات والأقسام"),
    ("log-channel-update", "سجل تعديل القنوات والأقسام"),
    ("log-webhooks", "سجل الـ Webhooks"),
    ("log-invites", "سجل روابط الدعوة"),
    ("log-bots", "سجل إضافة ونشاط البوتات"),
    ("log-automod", "سجل Anti-Spam و AutoMod"),
    ("log-security", "سجل تنبيهات الحماية العامة و Anti-Raid"),
    ("log-anti-nuke", "سجل حماية Anti-Nuke والحجر"),
    ("log-lockdown", "سجل عمليات Lockdown و Panic Mode"),
    ("log-tickets", "سجل التذاكر وملفات Transcript"),
    ("log-server-settings", "سجل تعديل إعدادات السيرفر"),
]

SERVER_BLUEPRINT: list[dict] = [
    {
        "name": "📌 INFORMATION",
        "access": "info",
        "channels": [
            ("welcome", "text", "الترحيب والتحقق لفتح السيرفر"),
            ("server-rules", "text", "قوانين السيرفر الرسمية"),
            ("announcements", "text", "الإعلانات الرسمية"),
            ("server-news", "text", "أخبار وتحديثات السيرفر"),
            ("server-status", "text", "حالة السيرفر والخدمات"),
            ("roles", "text", "معلومات ورتب السيرفر"),
            ("faq", "text", "الأسئلة الشائعة"),
        ],
    },
    {
        "name": "👥 COMMUNITY",
        "access": "community",
        "channels": [
            ("general-chat", "text", "الشات العام للأعضاء"),
            ("media", "text", "الوسائط المتعددة"),
            ("pictures", "text", "الصور"),
            ("videos", "text", "الفيديوهات"),
            ("memes", "text", "الميمز والضحك"),
            ("suggestions", "text", "اقتراحات تطوير السيرفر"),
            ("polls", "text", "التصويتات"),
            ("bot-commands", "text", "أوامر البوتات"),
        ],
    },
    {
        "name": "🎮 GAMING",
        "access": "community",
        "channels": [
            ("gaming-chat", "text", "دردشة الألعاب"),
            ("game-news", "text", "أخبار الألعاب"),
            ("looking-for-team", "text", "البحث عن فريق للعب"),
            ("game-clips", "text", "لقطات الألعاب"),
            ("gaming-media", "text", "صور وفيديوهات الألعاب"),
        ],
    },
    {
        "name": "🎫 SUPPORT CENTER",
        "access": "support_center",
        "channels": [
            ("create-ticket", "text", "افتح تذكرة دعم فني أو بلاغ من هنا"),
            ("ticket-information", "text", "إرشادات استخدام نظام التذاكر"),
            ("support-faq", "text", "الأسئلة الشائعة للدعم الفني"),
        ],
    },
    {
        "name": "🔊 VOICE CHANNELS",
        "access": "voice",
        "channels": [
            ("🔊 General Voice", "voice", "public"),
            ("🔊 Gaming 1", "voice", "public"),
            ("🔊 Gaming 2", "voice", "public"),
            ("🔊 Music Room", "voice", "public"),
            ("🔊 AFK", "voice", "afk"),
            ("🔊 Staff Voice", "voice", "staff"),
            ("🔊 Admin Voice", "voice", "admin"),
            ("🔊 Private Room", "voice", "vip"),
        ],
    },
    {
        "name": "🛡️ SECURITY & LOGS",
        "access": "logs",
        "channels": [(name, "text", topic) for name, topic in GRANULAR_LOG_CHANNELS],
    },
    {
        "name": "👑 STAFF PRIVATE AREA",
        "access": "staff",
        "channels": [
            ("staff-chat", "text", "دردشة فريق الإدارة والمشرفين"),
            ("staff-announcements", "text", "توجيهات وإعلانات الفريق"),
            ("staff-reports", "text", "تقارير المشرفين"),
            ("staff-meetings", "text", "اجتماعات الإدارة"),
            ("staff-commands", "text", "أوامر الإشراف"),
            ("staff-notes", "text", "ملاحظات الفريق"),
            ("staff-suggestions", "text", "اقتراحات الفريق الإداري"),
        ],
    },
    {
        "name": "🔒 ADMIN PRIVATE AREA",
        "access": "admin",
        "channels": [
            ("admin-chat", "text", "دردشة الإدارة العليا"),
            ("admin-control", "text", "لوحة تحكم الإدارة العليا"),
            ("admin-reports", "text", "تقارير عليا"),
            ("admin-security", "text", "إدارة الحماية والأمان"),
            ("admin-backups", "text", "النسخ الاحتياطية لهيكلية السيرفر"),
            ("admin-decisions", "text", "قرارات الإدارة العليا"),
        ],
    },
    {
        "name": "⚙️ BOT CONTROL",
        "access": "bot_control",
        "channels": [
            ("bot-status", "text", "حالة البوتات"),
            ("bot-logs", "text", "سجل نشاط البوتات"),
            ("bot-errors", "text", "أخطاء البوتات"),
            ("bot-commands", "text", "أوامر إدارة البوتات"),
            ("bot-monitoring", "text", "مراقبة الأداء والأنظمة"),
        ],
    },
]

TICKET_TYPES: dict[str, tuple[str, str]] = {
    "general": ("🎫 General Support", "دعم عام واستفسارات"),
    "technical": ("🛠️ Technical Support", "مشاكل تقنية وبرمجية"),
    "report": ("🚨 Report Member", "الإبلاغ عن عضو مخالف"),
    "appeal": ("⚖️ Appeal Ban", "تقديم طلب فك حظر"),
    "staff_app": ("👑 Staff Application", "التقديم على الإدارة"),
    "partnership": ("🤝 Partnership", "طلبات الشراكة والإعلان"),
}

DEFAULT_BANNED_WORDS = ("كسم", "قحب", "شرموط", "عاهر", "نيك", "discord.gg/")


# ═══════════════════════════════════════════════════════════════════════════
# 2) قاعدة بيانات SQLite داخل /data/security.db
# ═══════════════════════════════════════════════════════════════════════════

class SecurityDB:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def _init(self):
        with self._conn() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS warnings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    mod_id INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mod_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    mod_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    reason TEXT,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tickets (
                    channel_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    owner_id INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    claimed_by INTEGER,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trusted_bots (
                    guild_id INTEGER NOT NULL,
                    bot_id INTEGER NOT NULL,
                    added_by INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, bot_id)
                );
                CREATE TABLE IF NOT EXISTS lockdown_state (
                    guild_id INTEGER NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id INTEGER NOT NULL,
                    prev_send INTEGER,
                    prev_connect INTEGER,
                    locked_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, target_type, target_id)
                );
                CREATE TABLE IF NOT EXISTS server_backups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )

    def add_warning(self, guild_id: int, user_id: int, mod_id: int, reason: str) -> int:
        now = time.time()
        with self._conn() as con:
            cur = con.execute(
                "INSERT INTO warnings (guild_id, user_id, mod_id, reason, created_at) VALUES (?, ?, ?, ?, ?)",
                (guild_id, user_id, mod_id, reason, now),
            )
            con.execute(
                "INSERT INTO mod_history (guild_id, user_id, mod_id, action, reason, created_at) VALUES (?, ?, ?, 'warn', ?, ?)",
                (guild_id, user_id, mod_id, reason, now),
            )
            return int(cur.lastrowid)

    def remove_warning(self, guild_id: int, warn_id: int) -> bool:
        with self._conn() as con:
            cur = con.execute("DELETE FROM warnings WHERE guild_id = ? AND id = ?", (guild_id, warn_id))
            return cur.rowcount > 0

    def list_warnings(self, guild_id: int, user_id: int) -> list[dict]:
        with self._conn() as con:
            rows = con.execute(
                "SELECT id, mod_id, reason, created_at FROM warnings WHERE guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT 20",
                (guild_id, user_id),
            ).fetchall()
            return [dict(r) for r in rows]

    def log_mod_action(self, guild_id: int, user_id: int, mod_id: int, action: str, reason: str = ""):
        with self._conn() as con:
            con.execute(
                "INSERT INTO mod_history (guild_id, user_id, mod_id, action, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (guild_id, user_id, mod_id, action, reason, time.time()),
            )

    def get_mod_history(self, guild_id: int, user_id: int) -> list[dict]:
        with self._conn() as con:
            rows = con.execute(
                "SELECT id, mod_id, action, reason, created_at FROM mod_history WHERE guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT 20",
                (guild_id, user_id),
            ).fetchall()
            return [dict(r) for r in rows]

    def create_ticket(self, channel_id: int, guild_id: int, owner_id: int, category: str):
        with self._conn() as con:
            con.execute(
                "INSERT OR REPLACE INTO tickets (channel_id, guild_id, owner_id, category, status, created_at) VALUES (?, ?, ?, ?, 'open', ?)",
                (channel_id, guild_id, owner_id, category, time.time()),
            )

    def get_ticket(self, channel_id: int) -> dict | None:
        with self._conn() as con:
            row = con.execute("SELECT * FROM tickets WHERE channel_id = ?", (channel_id,)).fetchone()
            return dict(row) if row else None

    def claim_ticket(self, channel_id: int, mod_id: int):
        with self._conn() as con:
            con.execute("UPDATE tickets SET claimed_by = ? WHERE channel_id = ?", (mod_id, channel_id))

    def close_ticket(self, channel_id: int):
        with self._conn() as con:
            con.execute("UPDATE tickets SET status = 'closed' WHERE channel_id = ?", (channel_id,))

    def add_trusted_bot(self, guild_id: int, bot_id: int, added_by: int):
        with self._conn() as con:
            con.execute(
                "INSERT OR REPLACE INTO trusted_bots (guild_id, bot_id, added_by) VALUES (?, ?, ?)",
                (guild_id, bot_id, added_by),
            )

    def remove_trusted_bot(self, guild_id: int, bot_id: int) -> bool:
        with self._conn() as con:
            cur = con.execute("DELETE FROM trusted_bots WHERE guild_id = ? AND bot_id = ?", (guild_id, bot_id))
            return cur.rowcount > 0

    def is_trusted_bot(self, guild_id: int, bot_id: int) -> bool:
        with self._conn() as con:
            row = con.execute("SELECT 1 FROM trusted_bots WHERE guild_id = ? AND bot_id = ?", (guild_id, bot_id)).fetchone()
            return row is not None

    def list_trusted_bots(self, guild_id: int) -> list[int]:
        with self._conn() as con:
            rows = con.execute("SELECT bot_id FROM trusted_bots WHERE guild_id = ?", (guild_id,)).fetchall()
            return [int(r["bot_id"]) for r in rows]

    def save_lockdown(self, guild_id: int, target_type: str, target_id: int, prev_send: bool | None, prev_connect: bool | None):
        ps = None if prev_send is None else (1 if prev_send else 0)
        pc = None if prev_connect is None else (1 if prev_connect else 0)
        with self._conn() as con:
            con.execute(
                "INSERT OR REPLACE INTO lockdown_state (guild_id, target_type, target_id, prev_send, prev_connect, locked_at) VALUES (?, ?, ?, ?, ?, ?)",
                (guild_id, target_type, target_id, ps, pc, time.time()),
            )

    def pop_lockdowns(self, guild_id: int, target_type: str | None = None, target_id: int | None = None) -> list[dict]:
        with self._conn() as con:
            if target_type and target_id is not None:
                rows = con.execute(
                    "SELECT * FROM lockdown_state WHERE guild_id = ? AND target_type = ? AND target_id = ?",
                    (guild_id, target_type, target_id),
                ).fetchall()
                con.execute(
                    "DELETE FROM lockdown_state WHERE guild_id = ? AND target_type = ? AND target_id = ?",
                    (guild_id, target_type, target_id),
                )
            elif target_type:
                rows = con.execute(
                    "SELECT * FROM lockdown_state WHERE guild_id = ? AND target_type = ?",
                    (guild_id, target_type),
                ).fetchall()
                con.execute("DELETE FROM lockdown_state WHERE guild_id = ? AND target_type = ?", (guild_id, target_type))
            else:
                rows = con.execute("SELECT * FROM lockdown_state WHERE guild_id = ?", (guild_id,)).fetchall()
                con.execute("DELETE FROM lockdown_state WHERE guild_id = ?", (guild_id,))
            return [dict(r) for r in rows]

    def save_backup(self, guild_id: int, snapshot: dict) -> int:
        with self._conn() as con:
            cur = con.execute(
                "INSERT INTO server_backups (guild_id, snapshot_json, created_at) VALUES (?, ?, ?)",
                (guild_id, json.dumps(snapshot, ensure_ascii=False), time.time()),
            )
            return int(cur.lastrowid)


# ═══════════════════════════════════════════════════════════════════════════
# 3) صلاحيات الرتب الدقيقة (Least Privilege RBAC)
# ═══════════════════════════════════════════════════════════════════════════

def _permissions_for_role(tier: str, bot_is_admin: bool) -> discord.Permissions:
    if tier in ("owner", "co_owner", "head_admin"):
        return discord.Permissions(administrator=True) if bot_is_admin else discord.Permissions(
            manage_guild=True, manage_channels=True, manage_roles=True, ban_members=True,
            kick_members=True, moderate_members=True, manage_messages=True, view_audit_log=True,
            mute_members=True, deafen_members=True, move_members=True, send_messages=True,
            connect=True, speak=True, stream=True,
        )
    if tier == "admin":
        # صلاحيات إدارية عالية بدون منح Administrator إلا للمستويات العليا
        return discord.Permissions(
            manage_channels=True, manage_roles=True, kick_members=True, ban_members=True,
            moderate_members=True, manage_messages=True, manage_nicknames=True, view_audit_log=True,
            mute_members=True, deafen_members=True, move_members=True, send_messages=True,
            read_message_history=True, embed_links=True, attach_files=True, connect=True, speak=True, stream=True,
        )
    if tier == "mod":
        return discord.Permissions(
            kick_members=True, moderate_members=True, manage_messages=True, manage_nicknames=True,
            mute_members=True, deafen_members=True, move_members=True, view_audit_log=True,
            send_messages=True, read_message_history=True, embed_links=True, attach_files=True,
            connect=True, speak=True, stream=True,
        )
    if tier == "jmod":
        # بدون Ban أو Kick أو Manage Roles
        return discord.Permissions(
            moderate_members=True, manage_messages=True, mute_members=True, move_members=True,
            send_messages=True, read_message_history=True, connect=True, speak=True,
        )
    if tier == "support":
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True, attach_files=True,
            manage_threads=True, connect=True, speak=True,
        )
    if tier == "bot_mgr":
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True, attach_files=True,
            use_application_commands=True, connect=True, speak=True,
        )
    if tier == "designer":
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True, attach_files=True,
            add_reactions=True, external_emojis=True, connect=True, speak=True, stream=True,
        )
    if tier in ("vip", "premium"):
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True, attach_files=True,
            add_reactions=True, external_emojis=True, change_nickname=True,
            connect=True, speak=True, stream=True, priority_speaker=(tier == "vip"),
        )
    if tier == "member":
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True, attach_files=True,
            add_reactions=True, use_application_commands=True, connect=True, speak=True, stream=True,
        )
    if tier == "new_member":
        return discord.Permissions(read_message_history=True, add_reactions=True)
    if tier in ("muted", "quarantine"):
        return discord.Permissions.none()
    if tier == "bots":
        return discord.Permissions(
            send_messages=True, read_message_history=True, embed_links=True, attach_files=True,
            connect=True, speak=True,
        )
    return discord.Permissions.none()


# ═══════════════════════════════════════════════════════════════════════════
# 4) واجهات التفاعل الدائمة (Verification + Tickets)
# ═══════════════════════════════════════════════════════════════════════════

class VerifyView(discord.ui.View):
    def __init__(self, suite: "SecuritySuite"):
        super().__init__(timeout=None)
        self.suite = suite

    @discord.ui.button(label="✅ تحقق وافتح السيرفر", style=discord.ButtonStyle.success, custom_id="alshka_verify_btn")
    async def btn_verify(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        member = interaction.user
        if not guild or not isinstance(member, discord.Member):
            return
        q_role = self.suite.get_role(guild, "quarantine")
        if q_role and q_role in member.roles:
            return await interaction.response.send_message("🚫 حسابك قيد الحجر الأمني (Quarantine) — تواصل مع الإدارة.", ephemeral=True)
        member_role = self.suite.get_role(guild, "member")
        new_role = self.suite.get_role(guild, "new_member")
        if not member_role:
            return await interaction.response.send_message("⚠️ رتبة الأعضاء غير موجودة حالياً.", ephemeral=True)
        try:
            if member_role not in member.roles:
                await member.add_roles(member_role, reason="اجتياز نظام التحقق")
            if new_role and new_role in member.roles:
                await member.remove_roles(new_role, reason="اجتياز نظام التحقق")
            await interaction.response.send_message("✅ تم التحقق بنجاح! تم فتح كل قنوات السيرفر لك، حياك الله.", ephemeral=True)
            await self.suite.log_event(
                guild, "log-security", "✅ تحقق عضو جديد",
                target=member, action="Verification Passed", color=discord.Color.green(),
            )
        except discord.Forbidden:
            await interaction.response.send_message("❌ رتبة البوت أقل من رتبة Member — ارفع رتبة البوت.", ephemeral=True)


class AddTicketMemberModal(discord.ui.Modal, title="➕ إضافة عضو للتذكرة"):
    member_id = discord.ui.TextInput(label="معرّف العضو (Discord User ID)", placeholder="مثال: 1242217463756881994", required=True, max_length=25)

    def __init__(self, suite: "SecuritySuite"):
        super().__init__()
        self.suite = suite

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        ch = interaction.channel
        if not guild or not isinstance(ch, discord.TextChannel):
            return
        try:
            uid = int(str(self.member_id.value).strip())
            m = guild.get_member(uid) or await guild.fetch_member(uid)
            await ch.set_permissions(m, view_channel=True, send_messages=True, read_message_history=True)
            await interaction.response.send_message(f"✅ تمت إضافة {m.mention} إلى هذه التذكرة.")
            await self.suite.log_event(
                guild, "log-tickets", "➕ إضافة عضو لتذكرة",
                target=m, actor=interaction.user, action="Ticket Add Member",
                affected=ch.mention, color=discord.Color.blurple(),
            )
        except Exception as e:
            await interaction.response.send_message(f"❌ تعذّرت إضافة العضو: `{e}`", ephemeral=True)


class TicketControlView(discord.ui.View):
    def __init__(self, suite: "SecuritySuite"):
        super().__init__(timeout=None)
        self.suite = suite

    @discord.ui.button(label="✋ استلام", style=discord.ButtonStyle.primary, custom_id="alshka_tkt_claim")
    async def btn_claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        ch = interaction.channel
        if not guild or not isinstance(ch, discord.TextChannel):
            return
        if not self.suite.is_support_or_staff(interaction.user):
            return await interaction.response.send_message("🔒 الاستلام لفريق الدعم والإدارة فقط.", ephemeral=True)
        self.suite.db.claim_ticket(ch.id, interaction.user.id)
        await interaction.response.send_message(f"✋ تم استلام التذكرة بواسطة {interaction.user.mention}.")
        await self.suite.log_event(
            guild, "log-tickets", "✋ استلام تذكرة",
            actor=interaction.user, action="Ticket Claimed", affected=ch.mention, color=discord.Color.blue(),
        )

    @discord.ui.button(label="➕ إضافة عضو", style=discord.ButtonStyle.secondary, custom_id="alshka_tkt_add")
    async def btn_add(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.suite.is_support_or_staff(interaction.user):
            return await interaction.response.send_message("🔒 هذا الزر لفريق الدعم والإدارة فقط.", ephemeral=True)
        await interaction.response.send_modal(AddTicketMemberModal(self.suite))

    @discord.ui.button(label="🔒 إغلاق + Transcript", style=discord.ButtonStyle.secondary, custom_id="alshka_tkt_close")
    async def btn_close(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        ch = interaction.channel
        if not guild or not isinstance(ch, discord.TextChannel):
            return
        tkt = self.suite.db.get_ticket(ch.id)
        if not self.suite.is_support_or_staff(interaction.user) and (not tkt or tkt["owner_id"] != interaction.user.id):
            return await interaction.response.send_message("🔒 فقط صاحب التذكرة أو الدعم يگدر يغلقها.", ephemeral=True)
        await interaction.response.defer()
        lines = [f"=== Ticket Transcript: #{ch.name} ({guild.name}) ==="]
        try:
            async for msg in ch.history(limit=250, oldest_first=True):
                ts = msg.created_at.strftime("%Y-%m-%d %H:%M:%S")
                lines.append(f"[{ts}] {msg.author} ({msg.author.id}): {msg.content}")
        except Exception:
            pass
        transcript_bytes = "\n".join(lines).encode("utf-8")
        self.suite.db.close_ticket(ch.id)
        if tkt:
            owner_m = guild.get_member(int(tkt["owner_id"]))
            if owner_m:
                try:
                    await ch.set_permissions(owner_m, view_channel=True, send_messages=False)
                except Exception:
                    pass
        await self.suite.log_event(
            guild, "log-tickets", "🔒 إغلاق تذكرة + Transcript",
            actor=interaction.user, action="Ticket Closed", affected=f"#{ch.name} (`{ch.id}`)",
            color=discord.Color.gold(),
            file_attachment=(f"transcript-{ch.name}.txt", transcript_bytes),
        )
        await interaction.followup.send("🔒 تم إغلاق التذكرة وحفظ ملف **Transcript** في `#log-tickets`. اضغط **🗑️ حذف التذكرة** لحذف القناة نهائياً.")

    @discord.ui.button(label="🗑️ حذف التذكرة", style=discord.ButtonStyle.danger, custom_id="alshka_tkt_delete")
    async def btn_delete(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        ch = interaction.channel
        if not guild or not isinstance(ch, discord.TextChannel):
            return
        if not self.suite.is_support_or_staff(interaction.user):
            return await interaction.response.send_message("🔒 الحذف لفريق الدعم والإدارة فقط.", ephemeral=True)
        await interaction.response.send_message("🗑️ جاري حذف التذكرة خلال 3 ثواني...")
        await self.suite.log_event(
            guild, "log-tickets", "🗑️ حذف تذكرة",
            actor=interaction.user, action="Ticket Deleted", affected=f"#{ch.name} (`{ch.id}`)",
            color=discord.Color.red(),
        )
        await asyncio.sleep(3)
        try:
            await ch.delete(reason=f"حذف تذكرة بواسطة {interaction.user}")
        except Exception:
            pass


class TicketOpenSelect(discord.ui.Select):
    def __init__(self, suite: "SecuritySuite"):
        self.suite = suite
        opts = [
            discord.SelectOption(label=label, value=key, description=desc)
            for key, (label, desc) in TICKET_TYPES.items()
        ]
        super().__init__(
            placeholder="🎫 اختر نوع التذكرة لفتحها...",
            min_values=1,
            max_values=1,
            options=opts,
            custom_id="alshka_ticket_select",
        )

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        member = interaction.user
        if not guild or not isinstance(member, discord.Member):
            return
        tkey = self.values[0]
        label, desc = TICKET_TYPES[tkey]
        await interaction.response.defer(ephemeral=True)
        cat = next((c for c in guild.categories if "support" in c.name.lower() or "ticket" in c.name.lower()), None)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True),
        }
        if guild.me:
            overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True)
        for rkey in ("owner", "co_owner", "head_admin", "admin", "mod", "support"):
            r = self.suite.get_role(guild, rkey)
            if r:
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
        safe_name = re.sub(r"[^a-z0-9\-]", "", f"{tkey}-{member.name.lower()}")[:28] or f"ticket-{member.id % 10000}"
        try:
            ch = await guild.create_text_channel(
                name=f"🎫-{safe_name}",
                category=cat,
                overwrites=overwrites,
                topic=f"{label} | Owner: {member.display_name} ({member.id})",
                reason=f"فتح تذكرة ({tkey}) بواسطة {member}",
            )
            self.suite.db.create_ticket(ch.id, guild.id, member.id, tkey)
            emb = discord.Embed(
                title=f"{label}",
                description=(
                    f"مرحباً {member.mention}!\n"
                    f"**القسم:** {desc}\n"
                    "اشرح مشكلتك أو طلبك بالتفصيل وسيتواصل معك فريق الدعم فوراً."
                ),
                color=discord.Color.from_rgb(88, 101, 242),
                timestamp=discord.utils.utcnow(),
            )
            await ch.send(content=f"{member.mention}", embed=emb, view=TicketControlView(self.suite))
            await interaction.followup.send(f"✅ تم فتح تذكرتك الخاصة: {ch.mention}", ephemeral=True)
            await self.suite.log_event(
                guild, "log-tickets", "🎫 فتح تذكرة جديدة",
                target=member, actor=member, action=f"Ticket Opened ({tkey})",
                affected=ch.mention, color=discord.Color.green(),
            )
        except Exception as e:
            await interaction.followup.send(f"❌ تعذّر فتح التذكرة: `{e}`", ephemeral=True)


class TicketPanelView(discord.ui.View):
    def __init__(self, suite: "SecuritySuite"):
        super().__init__(timeout=None)
        self.add_item(TicketOpenSelect(suite))


# ═══════════════════════════════════════════════════════════════════════════
# 5) المحرك الرئيسي للعمارة والحماية (SecuritySuite)
# ═══════════════════════════════════════════════════════════════════════════

class SecuritySuite:
    def __init__(
        self,
        bot: discord.Client,
        owner_id: int,
        data_dir: Path,
        load_settings: Callable,
        save_settings: Callable,
    ):
        self.bot = bot
        self.owner_id = owner_id
        self.data_dir = data_dir
        self.load_settings = load_settings
        self.save_settings = save_settings
        self.db = SecurityDB(data_dir / "security.db")

        # عدادات Anti-Nuke / Anti-Raid / Anti-Spam بالذاكرة
        self._nuke_actions: dict[tuple[int, int, str], deque[float]] = defaultdict(deque)
        self._join_spikes: dict[int, deque[float]] = defaultdict(deque)
        self._msg_times: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        self._last_msg_text: dict[tuple[int, int], tuple[str, int]] = {}
        self._raid_lock_until: dict[int, float] = {}

    # ── أدوات مساعدة للرتب والصلاحيات ──
    def get_role(self, guild: discord.Guild, role_key: str) -> discord.Role | None:
        cfg = self.load_settings(guild_id=guild.id)
        rmap = cfg.get("arch_roles") or {}
        rid = rmap.get(role_key)
        if rid:
            r = guild.get_role(int(rid))
            if r:
                return r
        spec = next((s for s in ROLE_SPECS if s["key"] == role_key), None)
        if spec:
            target = spec["name"].lower()
            for r in guild.roles:
                if r.name.lower() == target or target.split(" ", 1)[-1] in r.name.lower():
                    return r
        return None

    def is_owner_or_admin(self, member: discord.Member | discord.User) -> bool:
        if member.id == self.owner_id:
            return True
        if isinstance(member, discord.Member):
            if member.id == member.guild.owner_id or member.guild_permissions.administrator:
                return True
        return False

    def is_support_or_staff(self, member: discord.Member | discord.User) -> bool:
        if self.is_owner_or_admin(member):
            return True
        if isinstance(member, discord.Member):
            if member.guild_permissions.kick_members or member.guild_permissions.moderate_members or member.guild_permissions.manage_messages:
                return True
            for k in ("owner", "co_owner", "head_admin", "admin", "mod", "jmod", "support"):
                r = self.get_role(member.guild, k)
                if r and r in member.roles:
                    return True
        return False

    def is_protected(self, guild: discord.Guild, user_id: int) -> bool:
        return user_id in (self.owner_id, guild.owner_id, getattr(self.bot.user, "id", 0))

    # ── سجل التدقيق الموحّد لـ 25 قناة لوق منفصلة ──
    async def fetch_audit_actor(self, guild: discord.Guild, action: discord.AuditLogAction, target_id: int | None = None) -> tuple[discord.abc.User | None, str]:
        try:
            async for entry in guild.audit_logs(limit=4, action=action):
                if target_id is None or getattr(entry.target, "id", None) == target_id:
                    return entry.user, (entry.reason or "")
        except Exception:
            pass
        return None, ""

    async def log_event(
        self,
        guild: discord.Guild | None,
        channel_key: str,
        title: str,
        *,
        target: discord.abc.User | None = None,
        actor: discord.abc.User | None = None,
        action: str = "",
        reason: str = "",
        affected: str = "",
        extra_fields: list[tuple[str, str, bool]] | None = None,
        color: discord.Color = discord.Color.blurple(),
        file_attachment: tuple[str, bytes] | None = None,
    ):
        if guild is None:
            return
        cfg = self.load_settings(guild_id=guild.id)
        lmap = cfg.get("granular_logs") or {}
        cid = lmap.get(channel_key)
        ch = guild.get_channel(int(cid)) if cid else None
        if ch is None:
            ch = next((c for c in guild.text_channels if c.name.lower() == channel_key.lower()), None)
        if ch is None or not isinstance(ch, discord.TextChannel):
            return
        emb = discord.Embed(title=title, color=color, timestamp=discord.utils.utcnow())
        if target is not None:
            emb.add_field(name="👤 المستخدم", value=f"{getattr(target, 'mention', str(target))} (`{target.display_name}`)", inline=True)
            emb.add_field(name="🆔 Discord ID", value=f"`{target.id}`", inline=True)
        if action:
            emb.add_field(name="⚡ العملية", value=action[:200], inline=True)
        if actor is not None:
            emb.add_field(name="🛡️ المنفّذ", value=f"{getattr(actor, 'mention', str(actor))} (`{actor.id}`)", inline=True)
        if affected:
            emb.add_field(name="📍 العنصر المتأثر", value=affected[:300], inline=True)
        if reason:
            emb.add_field(name="📝 السبب", value=reason[:500], inline=False)
        for fn, fv, finl in (extra_fields or []):
            if fv:
                emb.add_field(name=fn, value=str(fv)[:950], inline=finl)
        emb.set_footer(text=f"ALSHKA Security • #{channel_key}")
        try:
            if file_attachment:
                fname, fbytes = file_attachment
                await ch.send(embed=emb, file=discord.File(io.BytesIO(fbytes), filename=fname))
            else:
                await ch.send(embed=emb)
        except Exception:
            pass

    # ── الحجر الأمني (Quarantine بدل الحظر الأعمى) ──
    async def quarantine_member(self, guild: discord.Guild, member: discord.Member, reason: str, channel_key: str = "log-anti-nuke"):
        if self.is_protected(guild, member.id):
            return
        me = guild.me
        if not me or not me.guild_permissions.manage_roles:
            return
        q_role = self.get_role(guild, "quarantine")
        try:
            removable = [r for r in member.roles if not r.is_default() and not r.managed and r < me.top_role]
            if removable:
                await member.remove_roles(*removable, reason=f"Quarantine: {reason}")
            if q_role and q_role < me.top_role:
                await member.add_roles(q_role, reason=f"Quarantine: {reason}")
            self.db.log_mod_action(guild.id, member.id, getattr(self.bot.user, "id", 0), "quarantine", reason)
            await self.log_event(
                guild, channel_key, "🚫 تفعيل الحجر الأمني (Quarantine)",
                target=member, action="Auto Quarantine", reason=reason, color=discord.Color.dark_red(),
            )
        except Exception as e:
            print(f"[Security] quarantine err: {e!r}"[:140])

    # ── النسخ الاحتياطي لهيكلية السيرفر ──
    def create_backup_snapshot(self, guild: discord.Guild) -> tuple[int, dict]:
        snap = {
            "guild_id": guild.id,
            "guild_name": guild.name,
            "afk_channel": guild.afk_channel.name if guild.afk_channel else None,
            "afk_timeout": guild.afk_timeout,
            "roles": [
                {"name": r.name, "color": r.color.value, "hoist": r.hoist, "perms": r.permissions.value}
                for r in reversed(guild.roles) if not r.is_default()
            ],
            "categories": [
                {
                    "name": c.name,
                    "channels": [
                        {"name": ch.name, "type": "voice" if isinstance(ch, discord.VoiceChannel) else "text"}
                        for ch in c.channels
                    ],
                }
                for c in guild.categories
            ],
        }
        bid = self.db.save_backup(guild.id, snap)
        bdir = self.data_dir / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / f"backup_{guild.id}_{bid}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        return bid, snap

    # ── بناء السيرفر الاحترافي الكامل (المراحل 1 إلى 9 بدون تكرار) ──
    async def build_enterprise_server(self, guild: discord.Guild) -> tuple[bool, str]:
        me = guild.me
        if not me or not (me.guild_permissions.manage_channels and me.guild_permissions.manage_roles):
            return False, "❌ البوت يحتاج صلاحية **Administrator** (أو Manage Channels + Manage Roles) لبناء السيرفر."

        # نسخة احتياطية قبل البدء
        backup_id, _ = self.create_backup_snapshot(guild)

        # المرحلة 2: إنشاء الرتب الـ 16 بالترتيب الهرمي
        bot_is_admin = me.guild_permissions.administrator
        role_map: dict[str, discord.Role] = {}
        role_ids_cfg: dict[str, int] = {}
        created_roles = 0
        existing_by_low = {r.name.lower(): r for r in guild.roles}

        for spec in ROLE_SPECS:
            existing = existing_by_low.get(spec["name"].lower())
            if existing is None:
                try:
                    existing = await guild.create_role(
                        name=spec["name"],
                        color=discord.Color(spec["color"]),
                        permissions=_permissions_for_role(spec["tier"], bot_is_admin),
                        hoist=spec["hoist"],
                        mentionable=spec["mentionable"],
                        reason="Enterprise Server Architecture Setup",
                    )
                    created_roles += 1
                    await asyncio.sleep(0.35)
                except Exception as e:
                    print(f"[Architect] role {spec['name']} err: {e!r}"[:120])
                    continue
            role_map[spec["key"]] = existing
            role_ids_cfg[spec["key"]] = existing.id

        # دالة بناء صلاحيات RBAC لكل قسم/قناة
        def _rbac_overwrites(mode: str) -> dict:
            ow: dict = {}
            everyone = guild.default_role
            r_member = role_map.get("member")
            r_new = role_map.get("new_member")
            r_muted = role_map.get("muted")
            r_quar = role_map.get("quarantine")
            r_vip = role_map.get("vip")
            r_prem = role_map.get("premium")
            r_sup = role_map.get("support")
            r_bmgr = role_map.get("bot_mgr")
            staff_keys = ("owner", "co_owner", "head_admin", "admin", "mod", "jmod")
            admin_keys = ("owner", "co_owner", "head_admin", "admin")

            if me:
                ow[me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, manage_messages=True, connect=True, speak=True)
            if r_quar:
                ow[r_quar] = discord.PermissionOverwrite(view_channel=False, send_messages=False, connect=False)
            if r_muted:
                ow[r_muted] = discord.PermissionOverwrite(send_messages=False, add_reactions=False, speak=False)

            if mode == "info":
                ow[everyone] = discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True)
                if r_new:
                    ow[r_new] = discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True)
                for k in admin_keys:
                    if role_map.get(k):
                        ow[role_map[k]] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
            elif mode == "community":
                ow[everyone] = discord.PermissionOverwrite(view_channel=False)
                if r_new:
                    ow[r_new] = discord.PermissionOverwrite(view_channel=False)
                if r_member:
                    ow[r_member] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
                for k in ("vip", "premium", "designer", "support", "bot_mgr") + staff_keys:
                    if role_map.get(k):
                        ow[role_map[k]] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
            elif mode == "support_center":
                ow[everyone] = discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True)
                if r_sup:
                    ow[r_sup] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
                for k in admin_keys:
                    if role_map.get(k):
                        ow[role_map[k]] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
            elif mode == "voice":
                ow[everyone] = discord.PermissionOverwrite(view_channel=False, connect=False)
                if r_member:
                    ow[r_member] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True)
                for k in ("vip", "premium", "designer", "support", "bot_mgr") + staff_keys:
                    if role_map.get(k):
                        ow[role_map[k]] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True)
            elif mode == "afk":
                ow[everyone] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=False)
            elif mode == "vip":
                ow[everyone] = discord.PermissionOverwrite(view_channel=False, connect=False)
                for r in (r_vip, r_prem):
                    if r:
                        ow[r] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, send_messages=True)
                for k in admin_keys:
                    if role_map.get(k):
                        ow[role_map[k]] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, send_messages=True)
            elif mode == "staff":
                ow[everyone] = discord.PermissionOverwrite(view_channel=False, connect=False)
                for k in staff_keys + ("support",):
                    if role_map.get(k):
                        ow[role_map[k]] = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True, speak=True)
            elif mode in ("admin", "logs"):
                ow[everyone] = discord.PermissionOverwrite(view_channel=False, connect=False)
                for k in admin_keys:
                    if role_map.get(k):
                        ow[role_map[k]] = discord.PermissionOverwrite(view_channel=True, send_messages=(mode == "admin"), connect=True, speak=True)
            elif mode == "bot_control":
                ow[everyone] = discord.PermissionOverwrite(view_channel=False)
                if r_bmgr:
                    ow[r_bmgr] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
                for k in admin_keys:
                    if role_map.get(k):
                        ow[role_map[k]] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
            return ow

        # المراحل 3 و 4 و 6 و 7: إنشاء الأقسام والقنوات بدون تكرار + ضبط RBAC + AFK + Panels
        created_cats = 0
        created_chans = 0
        granular_log_ids: dict[str, int] = {}
        afk_vc: discord.VoiceChannel | None = None
        welcome_ch: discord.TextChannel | None = None
        ticket_ch: discord.TextChannel | None = None
        backup_ch: discord.TextChannel | None = None

        existing_cats = {c.name.lower(): c for c in guild.categories}

        for sec in SERVER_BLUEPRINT:
            cat_name = sec["name"]
            cat_access = sec["access"]
            cat_obj = existing_cats.get(cat_name.lower())
            if cat_obj is None:
                try:
                    cat_obj = await guild.create_category(
                        name=cat_name,
                        overwrites=_rbac_overwrites(cat_access),
                        reason="Enterprise Server Architecture Setup",
                    )
                    existing_cats[cat_name.lower()] = cat_obj
                    created_cats += 1
                    await asyncio.sleep(0.35)
                except Exception as e:
                    print(f"[Architect] cat {cat_name} err: {e!r}"[:120])
                    continue

            existing_in_cat = {ch.name.lower(): ch for ch in cat_obj.channels}
            for ch_name, ch_type, ch_meta in sec["channels"]:
                ch_obj = existing_in_cat.get(ch_name.lower())
                if ch_obj is None:
                    try:
                        if ch_type == "voice":
                            v_mode = ch_meta if ch_meta in ("afk", "staff", "admin", "vip") else "voice"
                            ch_obj = await guild.create_voice_channel(
                                name=ch_name,
                                category=cat_obj,
                                overwrites=_rbac_overwrites(v_mode),
                                reason="Enterprise Server Architecture Setup",
                            )
                        else:
                            ch_obj = await guild.create_text_channel(
                                name=ch_name,
                                category=cat_obj,
                                topic=ch_meta,
                                overwrites=_rbac_overwrites(cat_access),
                                reason="Enterprise Server Architecture Setup",
                            )
                        created_chans += 1
                        await asyncio.sleep(0.35)
                    except Exception as e:
                        print(f"[Architect] ch {ch_name} err: {e!r}"[:120])
                        continue

                if ch_name == "🔊 AFK" and isinstance(ch_obj, discord.VoiceChannel):
                    afk_vc = ch_obj
                elif ch_name == "welcome" and isinstance(ch_obj, discord.TextChannel):
                    welcome_ch = ch_obj
                elif ch_name == "create-ticket" and isinstance(ch_obj, discord.TextChannel):
                    ticket_ch = ch_obj
                elif ch_name == "admin-backups" and isinstance(ch_obj, discord.TextChannel):
                    backup_ch = ch_obj
                if cat_access == "logs" and isinstance(ch_obj, discord.TextChannel):
                    granular_log_ids[ch_name] = ch_obj.id

        # المرحلة 6: ضبط روم AFK الرسمي من إعدادات Discord
        afk_status = "⚠️ لم يتم العثور على روم AFK"
        if afk_vc is not None:
            try:
                await guild.edit(afk_channel=afk_vc, afk_timeout=300, reason="ضبط روم AFK الرسمي")
                afk_status = f"✅ مضبوط رسمياً ({afk_vc.mention} — مهلة 5 دقائق)"
            except Exception as e:
                afk_status = f"⚠️ تعذّر ضبط AFK: {e}"

        # حفظ خرائط الرتب والـ 25 قناة لوق بشكل دائم في /data/settings.json
        self.save_settings(
            {"arch_roles": role_ids_cfg, "granular_logs": granular_log_ids},
            guild_id=guild.id,
        )

        # نشر لوحة التحقق في #welcome
        if welcome_ch is not None:
            try:
                v_emb = discord.Embed(
                    title=f"👋 مرحباً بك في {guild.name}",
                    description=(
                        "للدخول إلى باقي قنوات السيرفر، اقرأ القوانين في `#server-rules` ثم اضغط على زر التحقق بالأسفل.\n"
                        "🛡️ السيرفر محمي بأنظمة Anti-Nuke و Anti-Raid و Anti-Spam."
                    ),
                    color=discord.Color.green(),
                )
                await welcome_ch.send(embed=v_emb, view=VerifyView(self))
            except Exception:
                pass

        # نشر لوحة التذاكر في #create-ticket
        if ticket_ch is not None:
            try:
                t_emb = discord.Embed(
                    title="🎫 مركز الدعم الفني والتذاكر",
                    description=(
                        "اختر نوع التذكرة من القائمة بالأسفل لفتح قناة خاصة بك مع فريق الدعم:\n"
                        "• **General Support** • **Technical Support**\n"
                        "• **Report Member** • **Appeal Ban**\n"
                        "• **Staff Application** • **Partnership**"
                    ),
                    color=discord.Color.from_rgb(88, 101, 242),
                )
                await ticket_ch.send(embed=t_emb, view=TicketPanelView(self))
            except Exception:
                pass

        # حفظ نسخة احتياطية نهائية بعد البناء وإرسالها لـ #admin-backups
        final_bid, final_snap = self.create_backup_snapshot(guild)
        if backup_ch is not None:
            try:
                bbytes = json.dumps(final_snap, ensure_ascii=False, indent=2).encode("utf-8")
                await backup_ch.send(
                    content=f"💾 **نسخة احتياطية تلقائية رقم #{final_bid}** بعد اكتمال بناء السيرفر.",
                    file=discord.File(io.BytesIO(bbytes), filename=f"server_backup_{guild.id}_{final_bid}.json"),
                )
            except Exception:
                pass

        report = (
            f"✅ **اكتمل بناء وتأمين سيرفر `{guild.name}` بنجاح!**\n\n"
            f"• **الرتب الهرمية (16 رتبة):** تم إنشاء `{created_roles}` رتبة جديدة وربط كل الرتب بصلاحيات دقيقة (Least Privilege).\n"
            f"• **الأقسام (9 أقسام):** تم إنشاء `{created_cats}` قسم جديد بدون تكرار.\n"
            f"• **القنوات:** تم إنشاء `{created_chans}` قناة (تشمل **25 قناة لوق منفصلة** مخفية للإدارة فقط).\n"
            f"• **نظام AFK الرسمي:** {afk_status}.\n"
            f"• **لوحة التحقق:** تم نشرها في `#welcome`.\n"
            f"• **نظام التذاكر:** تم نشره في `#create-ticket` مع استلام + إضافة عضو + إغلاق + Transcript.\n"
            f"• **النسخة الاحتياطية:** محفوظة في `/data/security.db` ورقمها `#{final_bid}`.\n"
            f"• **أنظمة الحماية النشطة:** Anti-Nuke + Anti-Raid + Anti-Spam + Bot Guard + Lockdown (`/lockdown`) + Moderation (`/mod`)."
        )
        return True, report

    # ── فحص Anti-Nuke عبر نافذة زمنية ──
    async def _check_nuke_threshold(self, guild: discord.Guild, actor: discord.abc.User | None, action_type: str, limit: int, window: float, detail: str):
        if actor is None or self.is_protected(guild, actor.id):
            return
        now = time.monotonic()
        dq = self._nuke_actions[(guild.id, actor.id, action_type)]
        dq.append(now)
        while dq and (now - dq[0]) > window:
            dq.popleft()
        if len(dq) >= limit:
            dq.clear()
            m = guild.get_member(actor.id)
            if m:
                await self.quarantine_member(guild, m, f"Anti-Nuke: {action_type} ({detail})", channel_key="log-anti-nuke")
            await self.log_event(
                guild, "log-security", "🚨 تنبيه Anti-Nuke خطير",
                target=actor, actor=actor, action=action_type, reason=detail, color=discord.Color.dark_red(),
            )

    # ── تسجيل جميع أحداث Discord على البوت (متوافق 100% مع discord.Client) ──
    def _hook(self, event_name: str, handler):
        prev = getattr(self.bot, event_name, None)

        async def _wrapped(*args, **kwargs):
            if prev is not None:
                await prev(*args, **kwargs)
            try:
                await handler(*args, **kwargs)
            except Exception as e:
                print(f"[SecuritySuite] {event_name} err:", repr(e)[:150])

        setattr(self.bot, event_name, _wrapped)

    def attach_events(self):
        bot = self.bot

        async def _sec_on_ready():
            bot.add_view(VerifyView(self))
            bot.add_view(TicketPanelView(self))
            bot.add_view(TicketControlView(self))
            print("[SecuritySuite] Persistent Views (Verify + Tickets) & Protection Engine active")

        async def _sec_member_join(member: discord.Member):
            guild = member.guild
            # 1) مراقبة إضافة البوتات (Bot Guard)
            if member.bot:
                actor, _ = await self.fetch_audit_actor(guild, discord.AuditLogAction.bot_add, member.id)
                trusted = self.db.is_trusted_bot(guild.id, member.id)
                await self.log_event(
                    guild, "log-bots", "🤖 إضافة بوت للسيرفر",
                    target=member, actor=actor, action="Bot Added",
                    reason="بوت موثوق ✅" if trusted else "⚠️ بوت غير موجود بقائمة البوتات الموثوقة!",
                    color=discord.Color.green() if trusted else discord.Color.red(),
                )
                if not trusted and actor and not self.is_protected(guild, actor.id):
                    await self.quarantine_member(guild, member, "إضافة بوت غير موثوق بدون تصريح", channel_key="log-anti-nuke")
                return

            # 2) لوق الدخول
            age_days = (discord.utils.utcnow() - member.created_at).days
            await self.log_event(
                guild, "log-joins", "🟢 انضمام عضو جديد",
                target=member, action="Member Join",
                extra_fields=[("عمر الحساب", f"{age_days} يوم", True)],
                color=discord.Color.green(),
            )

            # 3) إعطاء رتبة New Member أو Quarantine للحسابات المشبوهة (< 3 أيام)
            if age_days < 3:
                await self.quarantine_member(guild, member, f"حساب جديد جداً ومشبوه (عمره {age_days} يوم)", channel_key="log-security")
            else:
                new_r = self.get_role(guild, "new_member")
                if new_r and guild.me and guild.me.guild_permissions.manage_roles and new_r < guild.me.top_role:
                    try:
                        await member.add_roles(new_r, reason="عضو جديد بانتظار التحقق")
                    except Exception:
                        pass

            # 4) Anti-Raid: اكتشاف هجوم دخول جماعي (>= 6 خلال 12 ثانية)
            now = time.monotonic()
            dq = self._join_spikes[guild.id]
            dq.append(now)
            while dq and (now - dq[0]) > 12.0:
                dq.popleft()
            if len(dq) >= 6 and now > self._raid_lock_until.get(guild.id, 0.0):
                self._raid_lock_until[guild.id] = now + 180.0
                dq.clear()
                await self.log_event(
                    guild, "log-security", "🚨 Anti-Raid: اكتشاف هجوم دخول جماعي!",
                    action="Auto Raid Lockdown", reason="دخول 6+ حسابات خلال 12 ثانية — تم تفعيل إقفال تلقائي",
                    color=discord.Color.dark_red(),
                )
                await self.apply_lockdown(guild, "server", reason="Anti-Raid Auto-Lockdown")

        async def _sec_member_remove(member: discord.Member):
            actor, reason = await self.fetch_audit_actor(member.guild, discord.AuditLogAction.kick, member.id)
            if actor:
                await self.log_event(
                    member.guild, "log-kicks", "👢 طرد عضو (Kick)",
                    target=member, actor=actor, action="Kick", reason=reason or "—", color=discord.Color.red(),
                )
            else:
                await self.log_event(
                    member.guild, "log-leaves", "🔴 مغادرة عضو",
                    target=member, action="Member Leave", color=discord.Color.orange(),
                )

        async def _sec_ban(guild: discord.Guild, user: discord.User | discord.Member):
            actor, reason = await self.fetch_audit_actor(guild, discord.AuditLogAction.ban, user.id)
            await self.log_event(
                guild, "log-bans", "🔨 حظر عضو (Ban)",
                target=user, actor=actor, action="Ban", reason=reason or "—", color=discord.Color.dark_red(),
            )
            await self._check_nuke_threshold(guild, actor, "mass_ban", limit=3, window=15.0, detail="حظر جماعي للأعضاء")

        async def _sec_unban(guild: discord.Guild, user: discord.User):
            actor, reason = await self.fetch_audit_actor(guild, discord.AuditLogAction.unban, user.id)
            await self.log_event(
                guild, "log-bans", "🔓 فك حظر عضو (Unban)",
                target=user, actor=actor, action="Unban", reason=reason or "—", color=discord.Color.green(),
            )

        async def _sec_member_update(before: discord.Member, after: discord.Member):
            guild = after.guild
            if before.nick != after.nick:
                await self.log_event(
                    guild, "log-nickname", "✏️ تغيير لقب عضو",
                    target=after, action="Nickname Update",
                    extra_fields=[("السابق", before.nick or before.name, True), ("الجديد", after.nick or after.name, True)],
                    color=discord.Color.gold(),
                )
            if before.timed_out_until != after.timed_out_until:
                actor, reason = await self.fetch_audit_actor(guild, discord.AuditLogAction.member_update, after.id)
                if after.timed_out_until:
                    await self.log_event(
                        guild, "log-timeouts", "⏳ تايم آوت لعضو",
                        target=after, actor=actor, action="Timeout", reason=reason or "—",
                        extra_fields=[("ينتهي", f"<t:{int(after.timed_out_until.timestamp())}:R>", True)],
                        color=discord.Color.orange(),
                    )
                else:
                    await self.log_event(
                        guild, "log-timeouts", "✅ فك التايم آوت",
                        target=after, actor=actor, action="Untimeout", color=discord.Color.green(),
                    )
            if before.roles != after.roles:
                added = [r for r in after.roles if r not in before.roles]
                removed = [r for r in before.roles if r not in after.roles]
                actor, _ = await self.fetch_audit_actor(guild, discord.AuditLogAction.member_role_update, after.id)
                fields = []
                if added:
                    fields.append(("➕ رتب أُضيفت", " ".join(r.mention for r in added), False))
                if removed:
                    fields.append(("➖ رتب أُزيلت", " ".join(r.mention for r in removed), False))
                if fields:
                    await self.log_event(
                        guild, "log-role-changes", "🎭 تغيير رتب عضو",
                        target=after, actor=actor, action="Member Roles Updated",
                        extra_fields=fields, color=discord.Color.blurple(),
                    )
                # Anti-Nuke: منع إعطاء رتبة Administrator بشكل غير مخوّل
                if any(r.permissions.administrator for r in added) and actor and not self.is_protected(guild, actor.id):
                    await self.log_event(
                        guild, "log-anti-nuke", "🚨 محاولة منح صلاحية Administrator!",
                        target=after, actor=actor, action="Unauthorized Admin Grant",
                        reason="تم رصد منح رتبة Administrator من غير مالك السيرفر", color=discord.Color.dark_red(),
                    )

        async def _sec_voice(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
            if member.bot:
                return
            guild = member.guild
            afk_id = guild.afk_channel.id if guild.afk_channel else None
            if before.channel is None and after.channel is not None:
                await self.log_event(
                    guild, "log-voice", "🟢 دخول روم صوتي",
                    target=member, action="Voice Join", affected=after.channel.name, color=discord.Color.green(),
                )
            elif before.channel is not None and after.channel is None:
                await self.log_event(
                    guild, "log-voice", "🔴 خروج من روم صوتي",
                    target=member, action="Voice Leave", affected=before.channel.name, color=discord.Color.red(),
                )
            elif before.channel and after.channel and before.channel.id != after.channel.id:
                is_afk_move = afk_id is not None and after.channel.id == afk_id
                title = "💤 انتقال تلقائي إلى روم AFK" if is_afk_move else "🔀 انتقال بين الرومات الصوتية"
                await self.log_event(
                    guild, "log-voice", title,
                    target=member, action="AFK Move" if is_afk_move else "Voice Move",
                    affected=f"{before.channel.name} -> {after.channel.name}", color=discord.Color.gold(),
                )

        async def _sec_antispam(message: discord.Message):
            # لا نسجل ولا نتدخل أبداً بالرسائل الخاصة (DMs)
            if not message.guild or message.author.bot:
                return
            if self.is_owner_or_admin(message.author):
                return
            guild = message.guild
            content = message.content or ""
            low = content.lower()
            now = time.monotonic()

            # 1) فحص سبام المنشنات (>= 5 منشنات)
            if len(message.mentions) >= 5 or message.mention_everyone:
                try:
                    await message.delete()
                except Exception:
                    pass
                await self.log_event(
                    guild, "log-automod", "🚫 Anti-Spam: سبام منشنات",
                    target=message.author, action="Mention Spam Blocked",
                    affected=message.channel.mention, color=discord.Color.red(),
                )
                return

            # 2) فحص روابط دعوات دسكورد والكلمات الممنوعة
            if any(w in low for w in DEFAULT_BANNED_WORDS):
                try:
                    await message.delete()
                except Exception:
                    pass
                await self.log_event(
                    guild, "log-automod", "🚫 AutoMod: رابط دعوة أو كلمة ممنوعة",
                    target=message.author, action="Content Filter Blocked",
                    affected=message.channel.mention, color=discord.Color.red(),
                )
                return

            # 3) فحص تكرار الرسائل السريع (>= 6 رسائل خلال 5 ثواني)
            key = (guild.id, message.author.id)
            dq = self._msg_times[key]
            dq.append(now)
            while dq and (now - dq[0]) > 5.0:
                dq.popleft()
            if len(dq) >= 6:
                dq.clear()
                try:
                    await message.delete()
                    if isinstance(message.author, discord.Member):
                        await message.author.timeout(datetime.timedelta(minutes=2), reason="Anti-Spam: إغراق سريع للرسائل")
                except Exception:
                    pass
                await self.log_event(
                    guild, "log-automod", "🔇 Anti-Spam: إغراق سريع للرسائل (Timeout 2m)",
                    target=message.author, action="Flood Spam Timeout",
                    affected=message.channel.mention, color=discord.Color.orange(),
                )
                return

            # 4) فحص نفس الرسالة مكررة 3 مرات متتالية
            if content.strip():
                prev_txt, cnt = self._last_msg_text.get(key, ("", 0))
                if content.strip() == prev_txt:
                    cnt += 1
                    self._last_msg_text[key] = (prev_txt, cnt)
                    if cnt >= 3:
                        self._last_msg_text[key] = ("", 0)
                        try:
                            await message.delete()
                        except Exception:
                            pass
                        await self.log_event(
                            guild, "log-automod", "🚫 Anti-Spam: تكرار نفس الرسالة",
                            target=message.author, action="Duplicate Message Deleted",
                            affected=message.channel.mention, color=discord.Color.orange(),
                        )
                else:
                    self._last_msg_text[key] = (content.strip(), 1)

        async def _sec_msg_del(message: discord.Message):
            if not message.guild or message.author.bot:
                return
            await self.log_event(
                message.guild, "log-message-deletes", "🗑️ حذف رسالة",
                target=message.author, action="Message Deleted",
                affected=message.channel.mention,
                extra_fields=[("المحتوى", (message.content or "*[مرفق أو غير متاح]*")[:900], False)],
                color=discord.Color.red(),
            )

        async def _sec_msg_edit(before: discord.Message, after: discord.Message):
            if not after.guild or after.author.bot or before.content == after.content:
                return
            await self.log_event(
                after.guild, "log-message-edits", "✏️ تعديل رسالة",
                target=after.author, action="Message Edited",
                affected=after.channel.mention,
                extra_fields=[("قبل", (before.content or "—")[:450], False), ("بعد", (after.content or "—")[:450], False)],
                color=discord.Color.gold(),
            )

        async def _sec_bulk_del(messages: list[discord.Message]):
            if not messages or not messages[0].guild:
                return
            await self.log_event(
                messages[0].guild, "log-messages", "🧹 مسح جماعي للرسائل",
                action=f"Bulk Delete ({len(messages)} messages)",
                affected=messages[0].channel.mention, color=discord.Color.dark_red(),
            )

        async def _sec_ch_create(channel: discord.abc.GuildChannel):
            actor, _ = await self.fetch_audit_actor(channel.guild, discord.AuditLogAction.channel_create, channel.id)
            await self.log_event(
                channel.guild, "log-channel-create", "🟢 إنشاء قناة/قسم",
                actor=actor, action="Channel Create", affected=f"{channel.name} (`{channel.id}`)", color=discord.Color.green(),
            )
            await self._check_nuke_threshold(channel.guild, actor, "channel_create", limit=5, window=12.0, detail="إنشاء قنوات جماعي")

        async def _sec_ch_delete(channel: discord.abc.GuildChannel):
            actor, _ = await self.fetch_audit_actor(channel.guild, discord.AuditLogAction.channel_delete, channel.id)
            await self.log_event(
                channel.guild, "log-channel-delete", "🗑️ حذف قناة/قسم",
                actor=actor, action="Channel Delete", affected=f"{channel.name} (`{channel.id}`)", color=discord.Color.red(),
            )
            await self._check_nuke_threshold(channel.guild, actor, "channel_delete", limit=3, window=12.0, detail="حذف قنوات جماعي")

        async def _sec_ch_update(before: discord.abc.GuildChannel, after: discord.abc.GuildChannel):
            if before.name == after.name:
                return
            actor, _ = await self.fetch_audit_actor(after.guild, discord.AuditLogAction.channel_update, after.id)
            await self.log_event(
                after.guild, "log-channel-update", "✏️ تعديل قناة/قسم",
                actor=actor, action="Channel Rename", affected=f"{before.name} -> {after.name}", color=discord.Color.gold(),
            )

        async def _sec_role_create(role: discord.Role):
            actor, _ = await self.fetch_audit_actor(role.guild, discord.AuditLogAction.role_create, role.id)
            await self.log_event(
                role.guild, "log-roles", "🟢 إنشاء رتبة",
                actor=actor, action="Role Create", affected=f"{role.name} (`{role.id}`)", color=discord.Color.green(),
            )
            await self._check_nuke_threshold(role.guild, actor, "role_create", limit=5, window=12.0, detail="إنشاء رتب جماعي")

        async def _sec_role_delete(role: discord.Role):
            actor, _ = await self.fetch_audit_actor(role.guild, discord.AuditLogAction.role_delete, role.id)
            await self.log_event(
                role.guild, "log-roles", "🗑️ حذف رتبة",
                actor=actor, action="Role Delete", affected=f"{role.name} (`{role.id}`)", color=discord.Color.red(),
            )
            await self._check_nuke_threshold(role.guild, actor, "role_delete", limit=3, window=12.0, detail="حذف رتب جماعي")

        async def _sec_role_update(before: discord.Role, after: discord.Role):
            if before.name == after.name and before.permissions == after.permissions:
                return
            actor, _ = await self.fetch_audit_actor(after.guild, discord.AuditLogAction.role_update, after.id)
            await self.log_event(
                after.guild, "log-roles", "✏️ تعديل رتبة/صلاحيات",
                actor=actor, action="Role Update", affected=f"{before.name} -> {after.name}", color=discord.Color.gold(),
            )
            if not before.permissions.administrator and after.permissions.administrator and actor and not self.is_protected(after.guild, actor.id):
                await self._check_nuke_threshold(after.guild, actor, "admin_perm_escalate", limit=1, window=60.0, detail=f"منح Administrator لرتبة {after.name}")

        async def _sec_webhooks(channel: discord.abc.GuildChannel):
            actor, _ = await self.fetch_audit_actor(channel.guild, discord.AuditLogAction.webhook_create)
            await self.log_event(
                channel.guild, "log-webhooks", "🔗 تحديث Webhooks",
                actor=actor, action="Webhook Update", affected=f"#{channel.name} (`{channel.id}`)", color=discord.Color.orange(),
            )
            await self._check_nuke_threshold(channel.guild, actor, "webhook_spam", limit=3, window=15.0, detail="إنشاء/تعديل Webhooks مشبوه")

        async def _sec_inv_create(invite: discord.Invite):
            if not invite.guild:
                return
            await self.log_event(
                invite.guild, "log-invites", "🔗 إنشاء رابط دعوة",
                actor=invite.inviter, action="Invite Create",
                affected=f"`{invite.code}` -> #{getattr(invite.channel, 'name', '?')}", color=discord.Color.green(),
            )

        async def _sec_inv_del(invite: discord.Invite):
            if not invite.guild:
                return
            await self.log_event(
                invite.guild, "log-invites", "🗑️ حذف رابط دعوة",
                action="Invite Delete", affected=f"`{invite.code}`", color=discord.Color.red(),
            )

        async def _sec_guild_update(before: discord.Guild, after: discord.Guild):
            if before.name == after.name and before.afk_channel == after.afk_channel and before.icon == after.icon:
                return
            actor, _ = await self.fetch_audit_actor(after, discord.AuditLogAction.guild_update)
            await self.log_event(
                after, "log-server-settings", "⚙️ تعديل إعدادات السيرفر",
                actor=actor, action="Server Settings Updated",
                affected=f"{before.name} -> {after.name}", color=discord.Color.gold(),
            )

        self._hook("on_ready", _sec_on_ready)
        self._hook("on_member_join", _sec_member_join)
        self._hook("on_member_remove", _sec_member_remove)
        self._hook("on_member_ban", _sec_ban)
        self._hook("on_member_unban", _sec_unban)
        self._hook("on_member_update", _sec_member_update)
        self._hook("on_voice_state_update", _sec_voice)
        self._hook("on_message", _sec_antispam)
        self._hook("on_message_delete", _sec_msg_del)
        self._hook("on_message_edit", _sec_msg_edit)
        self._hook("on_bulk_message_delete", _sec_bulk_del)
        self._hook("on_guild_channel_create", _sec_ch_create)
        self._hook("on_guild_channel_delete", _sec_ch_delete)
        self._hook("on_guild_channel_update", _sec_ch_update)
        self._hook("on_guild_role_create", _sec_role_create)
        self._hook("on_guild_role_delete", _sec_role_delete)
        self._hook("on_guild_role_update", _sec_role_update)
        self._hook("on_webhooks_update", _sec_webhooks)
        self._hook("on_invite_create", _sec_inv_create)
        self._hook("on_invite_delete", _sec_inv_del)
        self._hook("on_guild_update", _sec_guild_update)

    # ── نظام Lockdown & Panic Mode مع حفظ واسترجاع الصلاحيات السابقة ──
    async def apply_lockdown(
        self,
        guild: discord.Guild,
        scope: str,
        *,
        channel: discord.abc.GuildChannel | None = None,
        actor: discord.abc.User | None = None,
        reason: str = "Lockdown",
    ) -> str:
        everyone = guild.default_role
        locked = 0
        if scope == "channel" and channel is not None:
            ow = channel.overwrites_for(everyone)
            self.db.save_lockdown(guild.id, "channel", channel.id, ow.send_messages, ow.connect)
            ow.send_messages = False
            ow.connect = False
            await channel.set_permissions(everyone, overwrite=ow, reason=reason)
            locked = 1
        elif scope == "category" and isinstance(channel, discord.abc.GuildChannel) and getattr(channel, "category", None):
            for ch in channel.category.channels:
                ow = ch.overwrites_for(everyone)
                self.db.save_lockdown(guild.id, "channel", ch.id, ow.send_messages, ow.connect)
                ow.send_messages = False
                ow.connect = False
                try:
                    await ch.set_permissions(everyone, overwrite=ow, reason=reason)
                    locked += 1
                    await asyncio.sleep(0.25)
                except Exception:
                    pass
        elif scope == "invites":
            try:
                for inv in await guild.invites():
                    await inv.delete(reason=reason)
                    locked += 1
                    await asyncio.sleep(0.25)
            except Exception:
                pass
        elif scope in ("server", "panic"):
            for ch in list(guild.text_channels) + list(guild.voice_channels):
                if ch.category and "logs" in ch.category.name.lower():
                    continue
                ow = ch.overwrites_for(everyone)
                self.db.save_lockdown(guild.id, "channel", ch.id, ow.send_messages, ow.connect)
                ow.send_messages = False
                if isinstance(ch, discord.VoiceChannel):
                    ow.connect = False
                try:
                    await ch.set_permissions(everyone, overwrite=ow, reason=reason)
                    locked += 1
                    await asyncio.sleep(0.25)
                except Exception:
                    pass
            if scope == "panic":
                try:
                    for inv in await guild.invites():
                        await inv.delete(reason="Panic Mode")
                except Exception:
                    pass
        await self.log_event(
            guild, "log-lockdown", f"🔒 تفعيل Lockdown ({scope})",
            actor=actor, action=f"Lockdown: {scope}", reason=reason,
            affected=f"{locked} عنصر تم إقفاله", color=discord.Color.dark_red(),
        )
        return f"🔒 تم تفعيل **Lockdown ({scope})** بنجاح على **{locked}** عنصر."

    async def release_lockdown(self, guild: discord.Guild, actor: discord.abc.User | None = None, channel_id: int | None = None) -> str:
        rows = self.db.pop_lockdowns(guild.id, "channel" if channel_id else None, channel_id)
        restored = 0
        everyone = guild.default_role
        for r in rows:
            ch = guild.get_channel(int(r["target_id"]))
            if ch is None:
                continue
            ow = ch.overwrites_for(everyone)
            ow.send_messages = None if r["prev_send"] is None else bool(r["prev_send"])
            ow.connect = None if r["prev_connect"] is None else bool(r["prev_connect"])
            try:
                await ch.set_permissions(everyone, overwrite=ow, reason="فك Lockdown واستعادة الإعدادات السابقة")
                restored += 1
                await asyncio.sleep(0.25)
            except Exception:
                pass
        await self.log_event(
            guild, "log-lockdown", "🔓 فك Lockdown واستعادة الإعدادات",
            actor=actor, action="Unlock / Restore", affected=f"{restored} قناة تمت استعادتها",
            color=discord.Color.green(),
        )
        return f"🔓 تم فك الإقفال واستعادة الإعدادات السابقة لـ **{restored}** قناة."

    # ── تسجيل أوامر السلاش الاحترافية (/architect, /lockdown, /mod, /trustedbot) ──
    def register_commands(self):
        tree = self.bot.tree

        @tree.command(name="architect", description="بناء السيرفر الاحترافي الكامل (16 رتبة + 9 أقسام + 25 لوق + تذاكر + تحقق + AFK)")
        @app_commands.guild_only()
        async def architect_cmd(interaction: discord.Interaction):
            if not self.is_owner_or_admin(interaction.user):
                return await interaction.response.send_message("🔒 هذا الأمر لمالك السيرفر أو الأدمن فقط.", ephemeral=True)
            await interaction.response.defer(ephemeral=True)
            ok, report = await self.build_enterprise_server(interaction.guild)
            emb = discord.Embed(
                title="🏛️ التقرير النهائي — معمارية السيرفر الاحترافي",
                description=report[:4000],
                color=discord.Color.green() if ok else discord.Color.red(),
            )
            emb.set_footer(text="ALSHKA Enterprise Security Suite")
            await interaction.followup.send(embed=emb, ephemeral=True)

        @tree.command(name="lockdown", description="نظام إقفال الحماية (قناة / قسم / سيرفر كامل / دعوات / Panic Mode / فك الإقفال)")
        @app_commands.guild_only()
        @app_commands.choices(
            mode=[
                app_commands.Choice(name="🔒 إقفال هذه القناة فقط", value="channel"),
                app_commands.Choice(name="🔒 إقفال القسم بالكامل", value="category"),
                app_commands.Choice(name="🚨 إقفال السيرفر بالكامل", value="server"),
                app_commands.Choice(name="🔗 حذف وإقفال كل الدعوات", value="invites"),
                app_commands.Choice(name="☢️ Panic Mode (إقفال شامل + حذف الدعوات)", value="panic"),
                app_commands.Choice(name="🔓 فك الإقفال واستعادة الصلاحيات السابقة", value="unlock"),
            ]
        )
        async def lockdown_cmd(interaction: discord.Interaction, mode: app_commands.Choice[str], reason: str = "إجراء أمني"):
            if not self.is_owner_or_admin(interaction.user):
                return await interaction.response.send_message("🔒 نظام Lockdown للإدارة العليا فقط.", ephemeral=True)
            await interaction.response.defer(ephemeral=True)
            if mode.value == "unlock":
                msg = await self.release_lockdown(interaction.guild, actor=interaction.user)
            else:
                msg = await self.apply_lockdown(interaction.guild, mode.value, channel=interaction.channel, actor=interaction.user, reason=reason)
            await interaction.followup.send(msg, ephemeral=True)

        @tree.command(name="trustedbot", description="إدارة قائمة البوتات الموثوقة (إضافة / إزالة / عرض)")
        @app_commands.guild_only()
        @app_commands.choices(
            action=[
                app_commands.Choice(name="➕ إضافة بوت موثوق", value="add"),
                app_commands.Choice(name="➖ إزالة بوت", value="remove"),
                app_commands.Choice(name="📋 عرض القائمة", value="list"),
            ]
        )
        async def trustedbot_cmd(interaction: discord.Interaction, action: app_commands.Choice[str], bot_user: discord.User | None = None):
            if not self.is_owner_or_admin(interaction.user):
                return await interaction.response.send_message("🔒 للمطور ومالك السيرفر والأدمن فقط.", ephemeral=True)
            if action.value == "list":
                ids = self.db.list_trusted_bots(interaction.guild.id)
                txt = "\n".join(f"• <@{i}> (`{i}`)" for i in ids) if ids else "لا توجد بوتات مضافة بعد."
                return await interaction.response.send_message(f"🤖 **البوتات الموثوقة:**\n{txt}", ephemeral=True)
            if bot_user is None:
                return await interaction.response.send_message("⚠️ حدّد البوت المطلوب.", ephemeral=True)
            if action.value == "add":
                self.db.add_trusted_bot(interaction.guild.id, bot_user.id, interaction.user.id)
                return await interaction.response.send_message(f"✅ تمت إضافة {bot_user.mention} لقائمة البوتات الموثوقة.", ephemeral=True)
            self.db.remove_trusted_bot(interaction.guild.id, bot_user.id)
            return await interaction.response.send_message(f"🗑️ تمت إزالة {bot_user.mention} من القائمة.", ephemeral=True)

        @tree.command(name="mod", description="نظام الإدارة والعقوبات الكامل (Warn/Timeout/Kick/Ban/Softban/Clear/Slowmode/Nick/History)")
        @app_commands.guild_only()
        @app_commands.choices(
            action=[
                app_commands.Choice(name="⚠️ Warn (تحذير)", value="warn"),
                app_commands.Choice(name="✅ Unwarn (حذف تحذير برقم ID)", value="unwarn"),
                app_commands.Choice(name="⏳ Timeout (تايم آوت بالدقائق)", value="timeout"),
                app_commands.Choice(name="🔊 Untimeout (فك التايم آوت)", value="untimeout"),
                app_commands.Choice(name="👢 Kick (طرد)", value="kick"),
                app_commands.Choice(name="🔨 Ban (حظر)", value="ban"),
                app_commands.Choice(name="🔓 Unban (فك حظر بـ User ID)", value="unban"),
                app_commands.Choice(name="💨 Softban (حظر + مسح رسائل + فك حظر)", value="softban"),
                app_commands.Choice(name="🚫 Quarantine (حجر أمني)", value="quarantine"),
                app_commands.Choice(name="🧹 Clear (مسح رسائل بالعدد)", value="clear"),
                app_commands.Choice(name="🐢 Slowmode (بالثواني)", value="slowmode"),
                app_commands.Choice(name="✏️ Nickname (تغيير لقب)", value="nick"),
                app_commands.Choice(name="👤 Member Info (معلومات عضو)", value="info"),
                app_commands.Choice(name="📜 Moderation History (سجل العقوبات)", value="history"),
            ]
        )
        async def mod_cmd(
            interaction: discord.Interaction,
            action: app_commands.Choice[str],
            member: discord.Member | None = None,
            value: str = "",
            reason: str = "بدون سبب محدد",
        ):
            if not self.is_support_or_staff(interaction.user):
                return await interaction.response.send_message("🔒 هذا الأمر لفريق الإدارة والمشرفين فقط.", ephemeral=True)
            guild = interaction.guild
            act = action.value
            actor = interaction.user

            # حماية التدرّج الهرمي ومنع معاقبة الأعلى رتبة أو المالك
            if member is not None and act not in ("info", "history"):
                if self.is_protected(guild, member.id):
                    return await interaction.response.send_message("🛡️ لا يمكن تنفيذ عقوبة على مالك السيرفر أو المطور.", ephemeral=True)
                if isinstance(actor, discord.Member) and actor.id != self.owner_id and actor.id != guild.owner_id:
                    if member.top_role >= actor.top_role:
                        return await interaction.response.send_message("🛡️ لا يمكنك معاقبة شخص رتبته مساوية أو أعلى منك.", ephemeral=True)

            try:
                if act == "warn":
                    if not member:
                        return await interaction.response.send_message("⚠️ حدّد العضو.", ephemeral=True)
                    wid = self.db.add_warning(guild.id, member.id, actor.id, reason)
                    total = len(self.db.list_warnings(guild.id, member.id))
                    await self.log_event(guild, "log-warnings", f"⚠️ تحذير عضو (#{wid})", target=member, actor=actor, action="Warn", reason=reason, color=discord.Color.gold())
                    return await interaction.response.send_message(f"⚠️ تم تحذير {member.mention} (رقم التحذير: `#{wid}` | الإجمالي: `{total}`).", ephemeral=True)

                if act == "unwarn":
                    wid = int(value.strip())
                    ok = self.db.remove_warning(guild.id, wid)
                    return await interaction.response.send_message(f"✅ تم حذف التحذير `#{wid}`." if ok else "❌ لم يُعثر على هذا الرقم.", ephemeral=True)

                if act == "timeout":
                    if not member:
                        return await interaction.response.send_message("⚠️ حدّد العضو.", ephemeral=True)
                    mins = max(1, min(40320, int(value.strip() or "10")))
                    await member.timeout(datetime.timedelta(minutes=mins), reason=reason)
                    self.db.log_mod_action(guild.id, member.id, actor.id, f"timeout_{mins}m", reason)
                    return await interaction.response.send_message(f"⏳ تم إعطاء {member.mention} تايم آوت لمدة **{mins}** دقيقة.", ephemeral=True)

                if act == "untimeout":
                    if not member:
                        return await interaction.response.send_message("⚠️ حدّد العضو.", ephemeral=True)
                    await member.timeout(None, reason=reason)
                    self.db.log_mod_action(guild.id, member.id, actor.id, "untimeout", reason)
                    return await interaction.response.send_message(f"✅ تم فك التايم آوت عن {member.mention}.", ephemeral=True)

                if act == "kick":
                    if not member or not (self.is_owner_or_admin(actor) or actor.guild_permissions.kick_members):
                        return await interaction.response.send_message("🔒 لا تملك صلاحية الطرد أو لم تحدد العضو.", ephemeral=True)
                    await member.kick(reason=reason)
                    self.db.log_mod_action(guild.id, member.id, actor.id, "kick", reason)
                    return await interaction.response.send_message(f"👢 تم طرد **{member.display_name}**.", ephemeral=True)

                if act == "ban":
                    if not member or not (self.is_owner_or_admin(actor) or actor.guild_permissions.ban_members):
                        return await interaction.response.send_message("🔒 لا تملك صلاحية الحظر أو لم تحدد العضو.", ephemeral=True)
                    await member.ban(reason=reason, delete_message_seconds=0)
                    self.db.log_mod_action(guild.id, member.id, actor.id, "ban", reason)
                    return await interaction.response.send_message(f"🔨 تم حظر **{member.display_name}**.", ephemeral=True)

                if act == "unban":
                    if not (self.is_owner_or_admin(actor) or actor.guild_permissions.ban_members):
                        return await interaction.response.send_message("🔒 لا تملك صلاحية فك الحظر.", ephemeral=True)
                    uid = int(value.strip())
                    await guild.unban(discord.Object(id=uid), reason=reason)
                    self.db.log_mod_action(guild.id, uid, actor.id, "unban", reason)
                    return await interaction.response.send_message(f"🔓 تم فك الحظر عن `{uid}`.", ephemeral=True)

                if act == "softban":
                    if not member or not (self.is_owner_or_admin(actor) or actor.guild_permissions.ban_members):
                        return await interaction.response.send_message("🔒 لا تملك صلاحية الحظر أو لم تحدد العضو.", ephemeral=True)
                    await member.ban(reason=f"Softban: {reason}", delete_message_seconds=86400)
                    await guild.unban(member, reason="Softban auto-unban")
                    self.db.log_mod_action(guild.id, member.id, actor.id, "softban", reason)
                    return await interaction.response.send_message(f"💨 تم تنفيذ Softban على **{member.display_name}** (مسح رسائل 24 ساعة وفك الحظر).", ephemeral=True)

                if act == "quarantine":
                    if not member:
                        return await interaction.response.send_message("⚠️ حدّد العضو.", ephemeral=True)
                    await self.quarantine_member(guild, member, reason, channel_key="log-security")
                    return await interaction.response.send_message(f"🚫 تم وضع {member.mention} في الحجر الأمني (Quarantine).", ephemeral=True)

                if act == "clear":
                    if not isinstance(interaction.channel, discord.TextChannel):
                        return await interaction.response.send_message("⚠️ يعمل بالقنوات الكتابية فقط.", ephemeral=True)
                    amount = max(1, min(100, int(value.strip() or "10")))
                    await interaction.response.defer(ephemeral=True)
                    deleted = await interaction.channel.purge(limit=amount)
                    return await interaction.followup.send(f"🧹 تم مسح **{len(deleted)}** رسالة.", ephemeral=True)

                if act == "slowmode":
                    if not isinstance(interaction.channel, discord.TextChannel):
                        return await interaction.response.send_message("⚠️ يعمل بالقنوات الكتابية فقط.", ephemeral=True)
                    secs = max(0, min(21600, int(value.strip() or "0")))
                    await interaction.channel.edit(slowmode_delay=secs, reason=reason)
                    return await interaction.response.send_message(f"🐢 تم ضبط Slowmode على **{secs}** ثانية.", ephemeral=True)

                if act == "nick":
                    if not member:
                        return await interaction.response.send_message("⚠️ حدّد العضو.", ephemeral=True)
                    await member.edit(nick=value.strip() or None, reason=reason)
                    return await interaction.response.send_message(f"✏️ تم تحديث لقب {member.mention}.", ephemeral=True)

                if act == "info":
                    target = member or actor
                    warns = len(self.db.list_warnings(guild.id, target.id))
                    roles_txt = " ".join(r.mention for r in reversed(target.roles) if not r.is_default())[:900] if isinstance(target, discord.Member) else "—"
                    emb = discord.Embed(title=f"👤 معلومات {target.display_name}", color=discord.Color.blurple())
                    emb.set_thumbnail(url=target.display_avatar.url)
                    emb.add_field(name="🆔 ID", value=f"`{target.id}`", inline=True)
                    emb.add_field(name="⚠️ التحذيرات", value=f"`{warns}`", inline=True)
                    emb.add_field(name="📅 إنشاء الحساب", value=f"<t:{int(target.created_at.timestamp())}:R>", inline=True)
                    if isinstance(target, discord.Member) and target.joined_at:
                        emb.add_field(name="📥 الانضمام للسيرفر", value=f"<t:{int(target.joined_at.timestamp())}:R>", inline=True)
                    emb.add_field(name="🎭 الرتب", value=roles_txt or "لا توجد رتب", inline=False)
                    return await interaction.response.send_message(embed=emb, ephemeral=True)

                if act == "history":
                    target = member or actor
                    hist = self.db.get_mod_history(guild.id, target.id)
                    if not hist:
                        return await interaction.response.send_message(f"📜 لا يوجد سجل عقوبات لـ {target.mention}.", ephemeral=True)
                    lines = [
                        f"• `#{h['id']}` **{h['action']}** — {h['reason'] or '—'} (<t:{int(h['created_at'])}:R>)"
                        for h in hist[:15]
                    ]
                    return await interaction.response.send_message(f"📜 **سجل عقوبات {target.mention}:**\n" + "\n".join(lines), ephemeral=True)
            except discord.Forbidden:
                return await interaction.response.send_message("❌ رتبة البوت لا تملك الصلاحية الكافية أو أقل من رتبة الهدف.", ephemeral=True)
            except Exception as e:
                return await interaction.response.send_message(f"❌ خطأ بالتنفيذ: `{e}`", ephemeral=True)


def setup_security_suite(
    bot: discord.Client,
    owner_id: int,
    data_dir: Path,
    load_settings: Callable,
    save_settings: Callable,
) -> SecuritySuite:
    suite = SecuritySuite(bot, owner_id, data_dir, load_settings, save_settings)
    suite.attach_events()
    suite.register_commands()
    return suite
