import os
import re
import logging
import asyncio
import aiohttp
import sqlite3
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    filters, ContextTypes, CallbackQueryHandler
)
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
ITAD_API_KEY   = os.environ.get("ITAD_API_KEY", "")
CHECK_INTERVAL = 6 * 3600  # check alerts every 6 hours
DB_PATH        = "alerts.db"
# ─────────────────────────────────────────────
# DATABASE
# ─────────────────────────────────────────────
def db_init():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL,
            username   TEXT,
            game_id    TEXT NOT NULL,
            title      TEXT NOT NULL,
            max_price  REAL NOT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    con.commit()
    con.close()
def db_add_alert(user_id, username, game_id, title, max_price):
    con = sqlite3.connect(DB_PATH)
    existing = con.execute(
        "SELECT id FROM alerts WHERE user_id=? AND game_id=?", (user_id, game_id)
    ).fetchone()
    if existing:
        con.execute(
            "UPDATE alerts SET max_price=?, username=? WHERE user_id=? AND game_id=?",
            (max_price, username, user_id, game_id)
        )
    else:
        con.execute(
            "INSERT INTO alerts (user_id, username, game_id, title, max_price) VALUES (?,?,?,?,?)",
            (user_id, username, game_id, title, max_price)
        )
    con.commit()
    con.close()
def db_remove_alert(alert_id, user_id):
    con = sqlite3.connect(DB_PATH)
    cur = con.execute("DELETE FROM alerts WHERE id=? AND user_id=?", (alert_id, user_id))
    con.commit()
    con.close()
    return cur.rowcount > 0
def db_get_user_alerts(user_id):
    con = sqlite3.connect(DB_PATH)
    rows = con.execute(
        "SELECT id, title, max_price, game_id FROM alerts WHERE user_id=? ORDER BY title",
        (user_id,)
    ).fetchall()
    con.close()
    return [{"id": r[0], "title": r[1], "max_price": r[2], "game_id": r[3]} for r in rows]
def db_get_all_alerts():
    con = sqlite3.connect(DB_PATH)
    rows = con.execute("SELECT id, user_id, game_id, title, max_price FROM alerts").fetchall()
    con.close()
    return [{"id": r[0], "user_id": r[1], "game_id": r[2], "title": r[3], "max_price": r[4]} for r in rows]
# ─────────────────────────────────────────────
# ITAD API
# ─────────────────────────────────────────────
ITAD_BASE = "https://api.isthereanydeal.com"
async def itad_search(session, query):
    """Search games by title, return list of {id, title, slug}."""
    url = f"{ITAD_BASE}/games/search/v1"
    params = {"title": query, "key": ITAD_API_KEY}
    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                logger.error(f"ITAD search error: {r.status}")
                return []
            data = await r.json()
            return data[:6]
    except Exception as e:
        logger.error(f"ITAD search exception: {e}")
        return []
async def itad_prices(session, game_id):
    """Get prices for a game from ITAD, sorted cheapest first."""
    url = f"{ITAD_BASE}/games/prices/v3"
    params = {"key": ITAD_API_KEY, "country": "ES", "shops": "61,35,16,15,13,28,77,86"}
    try:
        async with session.post(url, params=params, json=[game_id],
                                timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                logger.error(f"ITAD prices error: {r.status}")
                return []
            data = await r.json()
            deals = []
            for item in (data or []):
                for deal in item.get("deals", []):
                    deals.append({
                        "shop":      deal["shop"]["name"],
                        "price_val": deal["price"]["amount"],
                        "price_str": f"€{deal['price']['amount']:.2f}",
                        "regular":   deal["regular"]["amount"],
                        "cut":       deal["cut"],
                        "url":       deal["url"],
                    })
            deals.sort(key=lambda x: x["price_val"])
            return deals
    except Exception as e:
        logger.error(f"ITAD prices exception: {e}")
        return []
async def itad_lowest(session, game_id):
    """Return lowest current price for a game, or None."""
    deals = await itad_prices(session, game_id)
    if not deals:
        return None, None
    best = deals[0]
    return best["price_val"], best
# ─────────────────────────────────────────────
# Formatting
# ─────────────────────────────────────────────
def format_prices(deals, title, game_id):
    if not deals:
        return None
    itad_url = f"https://isthereanydeal.com/game/{game_id}/info/"
    lines = [f"🎮 *{title}*\n"]
    lines.append("💰 *Precios más baratos ahora mismo:*\n")
    for d in deals[:10]:
        cut = f"  `-{d['cut']}%`" if d.get("cut") else ""
        lines.append(f"• [{d['shop']}]({d['url']}) — *{d['price_str']}*{cut}")
    lines.append(f"\n🔗 [Ver historial de precios en ITAD]({itad_url})")
    lines.append("\n_Comprueba siempre el precio final en cada tienda._")
    return "\n".join(lines)
# ─────────────────────────────────────────────
# Alert checker
# ─────────────────────────────────────────────
async def check_alerts(app: Application):
    await asyncio.sleep(60)  # wait for bot to fully start
    while True:
        logger.info("🔔 Comprobando alertas…")
        alerts = db_get_all_alerts()
        if alerts:
            async with aiohttp.ClientSession() as session:
                for alert in alerts:
                    try:
                        lowest_val, best = await itad_lowest(session, alert["game_id"])
                        if lowest_val is not None and lowest_val <= alert["max_price"]:
                            text = (
                                f"🚨 *¡Alerta de precio!*\n\n"
                                f"🎮 *{alert['title']}*\n"
                                f"💰 Precio actual: *€{lowest_val:.2f}*\n"
                                f"🏪 Tienda: [{best['shop']}]({best['url']})\n\n"
                                f"_Tu alerta: precio ≤ €{alert['max_price']:.2f}_"
                            )
                            await app.bot.send_message(
                                chat_id=alert["user_id"],
                                text=text,
                                parse_mode="Markdown",
                                disable_web_page_preview=True
                            )
                            logger.info(f"Alerta enviada: {alert['title']} a €{lowest_val}")
                        await asyncio.sleep(1)
                    except Exception as e:
                        logger.error(f"Error alerta {alert['id']}: {e}")
        await asyncio.sleep(CHECK_INTERVAL)
# ─────────────────────────────────────────────
# Conversation state
# ─────────────────────────────────────────────
pending_alerts: dict[int, dict] = {}
# ─────────────────────────────────────────────
# Handlers
# ─────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👾 *Kirkey Bot*\n\n"
        "Escríbeme el nombre de un juego y te busco las claves Steam "
        "más baratas del mercado.\n\n"
        "Ejemplo: `Grand Theft Auto V`\n\n"
        "/alertas — Ver tus alertas de precio\n"
        "/ayuda — Cómo funciona",
        parse_mode="Markdown"
    )
async def ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ *Cómo funciona*\n\n"
        "1. Escribe el nombre del juego en inglés.\n"
        "2. Elige el resultado correcto.\n"
        "3. Te muestro las tiendas más baratas ahora mismo.\n"
        "4. Pulsa *🔔 Crear alerta* e indica el precio máximo.\n"
        "5. Te avisaré si aparece una clave por debajo de ese precio.\n\n"
        "Las alertas se comprueban cada 6 horas.",
        parse_mode="Markdown"
    )
async def mis_alertas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    alerts = db_get_user_alerts(user_id)
    if not alerts:
        await update.message.reply_text(
            "No tienes alertas activas.\nBusca un juego y pulsa 🔔 para crear una."
        )
        return
    lines = ["🔔 *Tus alertas activas:*\n"]
    buttons = []
    for a in alerts:
        lines.append(f"• *{a['title']}* — avísame si baja de €{a['max_price']:.2f}")
        buttons.append([InlineKeyboardButton(
            f"🗑 Eliminar: {a['title'][:28]}",
            callback_data=f"del|{a['id']}"
        )])
    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = update.message.text.strip()
    # Waiting for price
    if user_id in pending_alerts and pending_alerts[user_id].get("action") == "awaiting_price":
        clean = re.sub(r"[^\d.,]", "", text).replace(",", ".")
        try:
            price = float(clean)
            if price <= 0:
                raise ValueError
        except:
            await update.message.reply_text(
                "Escribe un precio válido, por ejemplo: `4.99`",
                parse_mode="Markdown"
            )
            return
        info = pending_alerts.pop(user_id)
        db_add_alert(user_id, update.effective_user.username or "", info["game_id"], info["title"], price)
        await update.message.reply_text(
            f"✅ *Alerta creada*\n\n"
            f"🎮 {info['title']}\n"
            f"💰 Te aviso si baja de *€{price:.2f}*\n\n"
            f"_Gestiona tus alertas con /alertas_",
            parse_mode="Markdown"
        )
        return
    if not text or text.startswith("/"):
        return
    if not ITAD_API_KEY:
        await update.message.reply_text(
            "⚠️ Falta configurar la API key de IsThereAnyDeal.\n"
            "Añade la variable ITAD\\_API\\_KEY en Railway.",
            parse_mode="Markdown"
        )
        return
    msg = await update.message.reply_text(f"🔎 Buscando *{text}*…", parse_mode="Markdown")
    async with aiohttp.ClientSession() as session:
        results = await itad_search(session, text)
    if not results:
        await msg.edit_text("❌ No encontré resultados. Prueba con el título en inglés.")
        return
    buttons = []
    for g in results[:5]:
        buttons.append([InlineKeyboardButton(
            g.get("title", "—"),
            callback_data=f"game|{g['id']}|{g.get('title','')[:40]}"
        )])
    await msg.edit_text(
        f"🎮 Resultados para *{text}*\nElige el juego:",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data    = query.data
    user_id = update.effective_user.id
    if data.startswith("del|"):
        removed = db_remove_alert(int(data.split("|")[1]), user_id)
        await query.edit_message_text("🗑 Alerta eliminada." if removed else "No se encontró.")
        return
    if data.startswith("create_alert|"):
        _, game_id, *title_parts = data.split("|")
        title = "|".join(title_parts)
        pending_alerts[user_id] = {"action": "awaiting_price", "game_id": game_id, "title": title}
        await query.edit_message_text(
            f"🔔 *Alerta para* `{title}`\n\n"
            "¿Cuál es el precio máximo que pagarías?\n"
            "Escribe el importe en euros, por ejemplo: `4.99`",
            parse_mode="Markdown"
        )
        return
    if data.startswith("game|"):
        _, game_id, *title_parts = data.split("|")
        title = "|".join(title_parts)
        await query.edit_message_text("⏳ Obteniendo precios…")
        async with aiohttp.ClientSession() as session:
            deals = await itad_prices(session, game_id)
        text = format_prices(deals, title, game_id)
        if not text:
            await query.edit_message_text("😕 No encontré precios ahora mismo. Inténtalo más tarde.")
            return
        alert_btn = InlineKeyboardMarkup([[
            InlineKeyboardButton("🔔 Crear alerta de precio", callback_data=f"create_alert|{game_id}|{title}")
        ]])
        await query.edit_message_text(
            text, reply_markup=alert_btn, parse_mode="Markdown", disable_web_page_preview=True
        )
# ─────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────
def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("Falta TELEGRAM_TOKEN")
    db_init()
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ayuda", ayuda))
    app.add_handler(CommandHandler("alertas", mis_alertas))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    loop = asyncio.get_event_loop()
    loop.create_task(check_alerts(app))
    logger.info("Bot iniciado.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
if __name__ == "__main__":
    main()
