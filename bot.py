import asyncio
import logging
import os
from collections import deque
from datetime import datetime
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    filters, ContextTypes
)
from telegram.error import RetryAfter, TimedOut, NetworkError
import json
import sys

logging.basicConfig(
    format='%(asctime)s - %(levelname)s - %(message)s',
    level=logging.INFO,
    stream=sys.stdout
)
logger = logging.getLogger(__name__)

# ═════════════════════════════════════════════════════════════════════════════
#  CONFIGURATION
# ═════════════════════════════════════════════════════════════════════════════

TOKEN = os.getenv("BOT_TOKEN", "8733027276:AAGWFkXReEHLxQQ_ljOMepdOwBGmp_wdl3Q")
ADMIN_ID = int(os.getenv("ADMIN_ID", "7899705077"))

SOURCE_CHAT_ID = -3752928145      # Où prendre les vidéos
DESTINATION_CHAT_ID = -1004427372382  # Où les envoyer

CONFIG_FILE = "config.json"

# File d'attente pour traitement séquentiel
send_queue = deque()
queue_lock = asyncio.Lock()
is_processing = False
is_fetching_history = False

# Stats
stats = {
    "photos": 0,
    "videos": 0,
    "errors": 0,
    "date": datetime.now().date().isoformat(),
    "last_message_id": 0  # Pour éviter les doublons
}


def load_config():
    default = {
        "source": SOURCE_CHAT_ID,
        "destination": DESTINATION_CHAT_ID,
        "paused": False,
        "last_processed_message_id": 0
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r") as f:
                return json.load(f)
        except:
            return default
    else:
        save_config(default)
        return default


def save_config(config):
    with open(CONFIG_FILE, "w") as f:
        json.dump(config, f, indent=2)


def reset_stats_if_new_day():
    today = datetime.now().date().isoformat()
    if stats["date"] != today:
        stats["photos"] = 0
        stats["videos"] = 0
        stats["errors"] = 0
        stats["date"] = today


def is_admin(update: Update) -> bool:
    return update.effective_user and update.effective_user.id == ADMIN_ID


# ═════════════════════════════════════════════════════════════════════════════
#  COMMANDES
# ═════════════════════════════════════════════════════════════════════════════

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.message.reply_text("❌ Admin seulement")
        return
    text = (
        "🤖 *Bot Telegram - Transfert vidéos*\n\n"
        "*Commandes:*\n"
        "/status — État du bot\n"
        "/stats — Stats du jour\n"
        "/gethistory — Récupérer les 2000+ anciennes vidéos\n"
        "/pause — Pause\n"
        "/resume — Relancer\n"
        "/clear — Vider la file\n"
        "/help — Cette aide"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    config = load_config()
    paused = "⏸ En pause" if config.get("paused") else "✅ Actif"
    text = (
        f"📊 *État*\n\n"
        f"Statut: {paused}\n"
        f"Source: `{config.get('source')}`\n"
        f"Destination: `{config.get('destination')}`\n"
        f"En attente: {len(send_queue)}"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    reset_stats_if_new_day()
    text = (
        f"📈 *Stats {stats['date']}*\n\n"
        f"📷 Photos: {stats['photos']}\n"
        f"🎬 Vidéos: {stats['videos']}\n"
        f"❌ Erreurs: {stats['errors']}"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    config = load_config()
    config["paused"] = True
    save_config(config)
    await update.message.reply_text("⏸ En pause")


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    config = load_config()
    config["paused"] = False
    save_config(config)
    await update.message.reply_text("▶️ Relancé")


async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    send_queue.clear()
    await update.message.reply_text("🗑 File vidée")


async def cmd_gethistory(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    
    global is_fetching_history
    if is_fetching_history:
        await update.message.reply_text("⏳ Récupération déjà en cours...")
        return
    
    is_fetching_history = True
    config = load_config()
    source = config.get("source", SOURCE_CHAT_ID)
    destination = config.get("destination", DESTINATION_CHAT_ID)
    
    try:
        await update.message.reply_text("⏳ Récupération des messages (peut prendre 5-10 min)...")
        
        message_count = 0
        media_count = 0
        
        # Récupérer jusqu'à 5000 messages (API limit)
        async for message in context.bot.get_chat_history(source, limit=5000):
            message_count += 1
            
            if message.photo or message.video or message.animation or message.video_note:
                media_count += 1
                await handle_media_direct(message, context.application)
                
                if message_count % 100 == 0:
                    logger.info(f"Traité {message_count} messages, {media_count} médias")
            
            if message_count % 50 == 0:
                await asyncio.sleep(1)  # Éviter le flood
        
        await update.message.reply_text(
            f"✅ Récupération terminée!\n\n"
            f"Messages vérifiés: {message_count}\n"
            f"Médias enqueued: {media_count}\n"
            f"En attente: {len(send_queue)}"
        )
    except Exception as e:
        logger.error(f"Erreur récupération: {e}")
        await update.message.reply_text(f"❌ Erreur: {e}")
    finally:
        is_fetching_history = False


# ═════════════════════════════════════════════════════════════════════════════
#  TRANSFERT MÉDIA
# ═════════════════════════════════════════════════════════════════════════════

async def send_with_retry(send_func, *args, max_retries=3, **kwargs):
    """Envoie avec retry + gestion du flood"""
    for attempt in range(max_retries):
        try:
            return await send_func(*args, **kwargs)
        except RetryAfter as e:
            wait = e.retry_after + 1
            logger.warning(f"Flood Telegram: attente {wait}s")
            await asyncio.sleep(wait)
        except (TimedOut, NetworkError) as e:
            wait = 2 ** attempt
            logger.warning(f"Erreur réseau, retry dans {wait}s: {e}")
            await asyncio.sleep(wait)
        except Exception as e:
            logger.error(f"Erreur envoi: {e}")
            stats["errors"] += 1
            return None
    
    stats["errors"] += 1
    logger.error(f"Envoi échoué après {max_retries} tentatives")
    return None


async def process_queue(app):
    """Traite la file d'attente sans accumuler"""
    global is_processing
    
    async with queue_lock:
        if is_processing:
            return
        is_processing = True
    
    try:
        processed = 0
        while send_queue:
            task = send_queue.popleft()
            try:
                await task(app)
                processed += 1
                if processed % 10 == 0:
                    logger.info(f"Traité {processed} médias, {len(send_queue)} restants")
            except Exception as e:
                logger.error(f"Erreur traitement queue: {e}")
            
            await asyncio.sleep(0.3)  # Délai entre envois
    finally:
        async with queue_lock:
            is_processing = False


async def handle_media_direct(message, app):
    """Envoie un média directement (pour historique)"""
    config = load_config()
    destination = config.get("destination", DESTINATION_CHAT_ID)
    
    reset_stats_if_new_day()
    
    # Photo
    if message.photo:
        file_id = message.photo[-1].file_id
        caption = message.caption or ""
        
        async def send_photo(app):
            result = await send_with_retry(
                app.bot.send_photo,
                chat_id=destination,
                photo=file_id,
                caption=caption
            )
            if result:
                stats["photos"] += 1
                logger.info(f"✅ Photo envoyée")
        
        send_queue.append(send_photo)
    
    # Vidéo
    elif message.video:
        video = message.video
        file_id = video.file_id
        caption = message.caption or ""
        
        async def send_video(app):
            result = await send_with_retry(
                app.bot.send_video,
                chat_id=destination,
                video=file_id,
                caption=caption,
                supports_streaming=True,
                width=video.width if video.width else None,
                height=video.height if video.height else None,
                duration=video.duration if video.duration else None
            )
            if result:
                stats["videos"] += 1
                logger.info(f"✅ Vidéo envoyée ({stats['videos']} total)")
        
        send_queue.append(send_video)
    
    # Animation (GIF)
    elif message.animation:
        file_id = message.animation.file_id
        caption = message.caption or ""
        
        async def send_anim(app):
            result = await send_with_retry(
                app.bot.send_animation,
                chat_id=destination,
                animation=file_id,
                caption=caption
            )
            if result:
                stats["videos"] += 1
        
        send_queue.append(send_anim)
    
    # Vidéo note
    elif message.video_note:
        file_id = message.video_note.file_id
        
        async def send_vnote(app):
            result = await send_with_retry(
                app.bot.send_video_note,
                chat_id=destination,
                video_note=file_id
            )
            if result:
                stats["videos"] += 1
        
        send_queue.append(send_vnote)


async def handle_new_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reçoit les nouveaux médias"""
    config = load_config()
    
    if config.get("paused"):
        return
    
    message = update.message or update.channel_post
    if not message:
        return
    
    # Vérifier si c'est du bon groupe source
    if message.chat.id != config.get("source", SOURCE_CHAT_ID):
        return
    
    # Éviter les doublons
    if message.message_id <= stats.get("last_message_id", 0):
        return
    
    stats["last_message_id"] = message.message_id
    
    if message.photo or message.video or message.animation or message.video_note:
        await handle_media_direct(message, context.application)
        asyncio.create_task(process_queue(context.application))


# ═════════════════════════════════════════════════════════════════════════════
#  DÉMARRAGE
# ═════════════════════════════════════════════════════════════════════════════

async def on_startup(app):
    logger.info("=" * 80)
    logger.info("🚀 BOT DÉMARRÉ")
    logger.info("=" * 80)
    config = load_config()
    logger.info(f"Source: {config.get('source', SOURCE_CHAT_ID)}")
    logger.info(f"Destination: {config.get('destination', DESTINATION_CHAT_ID)}")
    logger.info(f"Pour récupérer l'historique (2000+ vidéos): /gethistory")
    logger.info("=" * 80)


def main():
    if not TOKEN:
        raise ValueError("❌ BOT_TOKEN manquant")
    
    app = (
        Application.builder()
        .token(TOKEN)
        .read_timeout(30)
        .write_timeout(30)
        .connect_timeout(30)
        .pool_timeout(30)
        .build()
    )
    
    app.post_init = on_startup
    
    # Commandes
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("clear", cmd_clear))
    app.add_handler(CommandHandler("gethistory", cmd_gethistory))
    
    # Nouveaux médias
    media_filter = filters.PHOTO | filters.VIDEO | filters.ANIMATION | filters.VIDEO_NOTE
    app.add_handler(MessageHandler(media_filter, handle_new_media))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST & media_filter, handle_new_media))
    
    logger.info("🤖 En attente de médias...")
    app.run_polling(
        drop_pending_updates=False,
        allowed_updates=["message", "channel_post"]
    )


if __name__ == "__main__":
    main()
