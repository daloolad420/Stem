import os
import re
import logging
import asyncio
import aiohttp
import sqlite3
from bs4 import BeautifulSoup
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
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL_HOURS", "6")) * 3600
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
            gg_slug    TEXT NOT NULL,
            itad_id    TEXT,
            title      TEXT NOT NULL,
            max_price  REAL NOT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    con.commit()
    con.close()

def db_add_alert(user_id, username, gg_slug, itad_id, title, max_price):
    con = sqlite3.connect(DB_PATH)
    existing = con.execute(
        "SELECT id FROM alerts WHERE user_id=? AND gg_slug=?", (user_id, gg_slug)
    ).fetchone()
    if existing:
        con.execute(
            "UPDATE alerts SET max_price=?, username=? WHERE user_id=? AND gg_slug=?",
            (max_price, username, user_id, gg_slug)
        )
    else:
        con.execute(
            "INSERT INTO alerts (user_id, username, gg_slug, itad_id, title, max_price) VALUES (?,?,?,?,?,?)",
            (user_id, username, gg_slug, itad_id, title, max_price)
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
        "SELECT id, title, max_price, gg_slug FROM alerts WHERE user_id=? ORDER BY title",
        (user_id,)
    ).fetchall()
    con.close()
    return [{"id": r[0], "title": r[1], "max_price": r[2], "gg_slug": r[3]} for r in rows]

def db_get_all_alerts():
    con = sqlite3.connect(DB_PATH)
    rows = con.execute(
        "SELECT id, user_id, gg_slug, itad_id, title, max_price FROM alerts"
    ).fetchall()
    con.close()
    return [
        {"id": r[0], "user_id": r[1], "gg_slug": r[2],
         "itad_id": r[3], "title": r[4], "max_price": r[5]}
        for r in rows
    ]

# ─────────────────────────────────────────────
# GG.deals scraping
# ─────────────────────────────────────────────

async def ggdeals_search(session, query):
    url = f"https://gg.deals/games/?title={aiohttp.helpers.requote_uri(query)}"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; SteamDealBot/1.0)"}
    async with session.get(url, headers=headers) as r:
        if r.status != 200:
            return []
        html = await r.text()
    soup = BeautifulSoup(html, "html.parser")
    results = []
    for card in soup.select(".game-info-title")[:5]:
        a = card.find("a")
        if a:
            results.append({
                "title": a.get_text(strip=True),
                "slug":  a["href"].strip("/").split("/")[-1],
            })
    return results

async def ggdeals_prices(session, slug):
    url = f"https://gg.deals/game/{slug}/"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; SteamDealBot/1.0)"}
    async with session.get(url, headers=headers) as r:
        if r.status != 200:
            return []
        html = await r.text()
    soup = BeautifulSoup(html, "html.parser")
    deals = []

    def parse_price(text):
        """Extract float price from strings like '€4.99' or '4,99 €'."""
        clean = re.sub(r"[^\d.,]", "", text).replace(",", ".")
        try:
            return float(clean)
        except:
            return None

    # Official stores
    for row in soup.select(".game-deals-item")[:6]:
        shop_el  = row.select_one(".shop-name")
        price_el = row.select_one(".price-inner")
        link_el  = row.select_one("a.full-link") or row.select_one("a")
        if shop_el and price_el:
            price_val = parse_price(price_el.get_text(strip=True))
            deals.append({
                "shop":      shop_el.get_text(strip=True),
                "price_str": price_el.get_text(strip=True),
                "price_val": price_val,
                "url":       link_el["href"] if link_el else url,
                "keyshop":   False,
            })

    # Keyshops (K4G, Kinguin, Eneba…)
    for row in soup.select(".keyshop-deals-item")[:6]:
        shop_el  = row.select_one(".shop-name")
        price_el = row.select_one(".price-inner")
        link_el  = row.select_one("a.full-link") or row.select_one("a")
        if shop_el and price_el:
            price_val = parse_price(price_el.get_text(strip=True))
            deals.append({
                "shop":      shop_el.get_text(strip=True) + " 🔑",
                "price_str": price_el.get_text(strip=True),
                "price_val": price_val,
                "url":       link_el["href"] if link_el else url,
                "keyshop":   True,
            })

    # Sort by price ascending (None prices go last)
    deals.sort(key=lambda x: x["price_val"] if x["price_val"] is not None else 9999)
    return deals

def cheapest_price(deals):
    """Return the lowest numeric price found, or None."""
    vals = [d["price_val"] for d in deals if d["price_val"] is not None]
    return min(vals) if vals else None

# ─────────────────────────────────────────────
# ITAD helpers (optional, for official stores)
# ─────────────────────────────────────────────

async def itad_search(session, query):
    if not ITAD_API_KEY:
        return []
    url = "https://api.isthereanydeal.com/games/search/v1"
    async with session.get(url, params={"title": query, "key": ITAD_API_KEY}) as r:
        if r.status != 200:
            return []
        return (await r.json())[:5]

async def itad_prices(session, game_id):
    if not ITAD_API_KEY or not game_id:
        return []
    url = "https://api.isthereanydeal.com/games/prices/v3"
    async with session.post(url, params={"key": ITAD_API_KEY, "country": "ES"}, json=[game_id]) as r:
        if r.status != 200:
            return []
        data = await r.json()
        deals = []
        for item in (data or []):
            for deal in item.get("deals", []):
                deals.append({
                    "shop":      deal["shop"]["name"],
                    "price_str": f"€{deal['price']['amount']:.2f}",
                    "price_val": deal["price"]["amount"],
                    "url":       deal["url"],
                    "cut":       deal["cut"],
                    "keyshop":   False,
                })
        deals.sort(key=lambda x: x["price_val"])
        return deals[:6]

# ─────────────────────────────────────────────
# Message formatting
# ─────────────────────────────────────────────

def format_prices(gg_deals, itad_deals, title, gg_slug):
    gg_url = f"https://gg.deals/game/{gg_slug}/"
    lines = [f"🎮 *{title}*\n"]

    if gg_deals:
        lines.append("🔑 *Keyshops y tiendas* (GG.deals)\n")
        for d in gg_deals[:8]:
            lines.append(f"• [{d['shop']}]({d['url']}) — *{d['price_str']}*")
        lines.append(f"\n🔗 [Ver todas en GG.deals]({gg_url})")

    if itad_deals:
        lines.append("\n\n🏪 *Tiendas oficiales* (IsThereAnyDeal)\n")
        for d in itad_deals[:5]:
            cut = f"  `-{d['cut']}%`" if d.get("cut") else ""
            lines.append(f"• [{d['shop']}]({d['url']}) — *{d['price_str']}*{cut}")

    if not gg_deals and not itad_deals:
        return None

    lines.append("\n\n_Comprueba siempre el precio final en cada tienda._")
    return "\n".join(lines)

# ─────────────────────────────────────────────
# Alert checker (background task)
# ─────────────────────────────────────────────

async def check_alerts(app: Application):
    while True:
        await asyncio.sleep(CHECK_INTERVAL)
        logger.info("🔔 Comprobando alertas de precio…")
        alerts = db_get_all_alerts()
        if not alerts:
            continue

        async with aiohttp.ClientSession() as session:
            for alert in alerts:
                try:
                    deals = await ggdeals_prices(session, alert["gg_slug"])
                    lowest = cheapest_price(deals)

                    if lowest is not None and lowest <= alert["max_price"]:
                        best = next((d for d in deals if d["price_val"] == lowest), deals[0])
                        text = (
                            f"🚨 *¡Alerta de precio!*\n\n"
                            f"🎮 *{alert['title']}*\n"
                            f"💰 Precio actual más bajo: *{best['price_str']}*\n"
                            f"🏪 Tienda: [{best['shop']}]({best['url']})\n\n"
                            f"🔗 [Ver todas las ofertas](https://gg.deals/game/{alert['gg_slug']}/)\n\n"
                            f"_Tu alerta: precio ≤ €{alert['max_price']:.2f}_"
                        )
                        await app.bot.send_message(
                            chat_id=alert["user_id"],
                            text=text,
                            parse_mode="Markdown",
                            disable_web_page_preview=True
                        )
                        logger.info(f"Alerta enviada a {alert['user_id']}: {alert['title']} a {lowest}€")

                    await asyncio.sleep(2)
                except Exception as e:
                    logger.error(f"Error en alerta {alert['id']}: {e}")

# ─────────────────────────────────────────────
# Conversation state
# ─────────────────────────────────────────────

pending_alerts: dict[int, dict] = {}

# ─────────────────────────────────────────────
# Handlers
# ─────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👾 *Steam Deal Bot*\n\n"
        "Escríbeme el nombre de un juego y te busco las claves canjeables en Steam "
        "más baratas del mercado (K4G, Kinguin, Eneba, Fanatical…).\n\n"
        "Ejemplo: `Cyberpunk 2077`\n\n"
        "Comandos:\n"
        "/start — Este mensaje\n"
        "/ayuda — Cómo funciona\n"
        "/alertas — Ver y gestionar tus alertas",
        parse_mode="Markdown"
    )

async def ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ *Cómo funciona*\n\n"
        "1. Escribe el nombre del juego.\n"
        "2. Elige el resultado correcto.\n"
        "3. Te muestro las claves más baratas en keyshops.\n"
        "4. Pulsa *🔔 Crear alerta* e indica el precio máximo que pagarías.\n"
        f"5. Te avisaré cada {CHECK_INTERVAL // 3600}h si aparece una clave por debajo de ese precio.\n\n"
        "🔑 = keyshop (revendedor de terceros). Úsalos bajo tu propio criterio.",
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
        lines.append(f"• *{a['title']}* — precio ≤ €{a['max_price']:.2f}")
        buttons.append([InlineKeyboardButton(
            f"🗑 Eliminar: {a['title'][:28]}",
            callback_data=f"del_alert|{a['id']}"
        )])

    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = update.message.text.strip()

    # Waiting for price input
    if user_id in pending_alerts and pending_alerts[user_id].get("action") == "awaiting_price":
        clean = re.sub(r"[^\d.,]", "", text).replace(",", ".")
        try:
            price = float(clean)
            if price <= 0:
                raise ValueError
        except:
            await update.message.reply_text(
                "Por favor escribe un precio válido, por ejemplo: `4.99`",
                parse_mode="Markdown"
            )
            return

        info = pending_alerts.pop(user_id)
        username = update.effective_user.username or ""
        db_add_alert(user_id, username, info["gg_slug"], info["itad_id"], info["title"], price)
        await update.message.reply_text(
            f"✅ *Alerta creada*\n\n"
            f"🎮 {info['title']}\n"
            f"💰 Te avisaré si aparece una clave a *€{price:.2f} o menos*\n\n"
            f"_Gestiona tus alertas con /alertas_",
            parse_mode="Markdown"
        )
        return

    if not text or text.startswith("/"):
        return

    msg = await update.message.reply_text(f"🔎 Buscando *{text}*…", parse_mode="Markdown")

    async with aiohttp.ClientSession() as session:
        gg_task   = ggdeals_search(session, text)
        itad_task = itad_search(session, text)
        gg_results, itad_results = await asyncio.gather(gg_task, itad_task)

    if not gg_results and not itad_results:
        await msg.edit_text("❌ No encontré resultados. Prueba con el título en inglés.")
        return

    buttons = []
    seen = set()
    for g in gg_results[:4]:
        key = g["title"].lower()
        if key not in seen:
            seen.add(key)
            itad_id = ""
            for ig in itad_results:
                if ig.get("title", "").lower() in key or key in ig.get("title", "").lower():
                    itad_id = ig.get("id", "")
                    break
            buttons.append([InlineKeyboardButton(
                g["title"], callback_data=f"game|{g['slug']}|{itad_id}"
            )])
    for ig in itad_results[:3]:
        key = ig.get("title", "").lower()
        if key not in seen:
            seen.add(key)
            buttons.append([InlineKeyboardButton(
                ig["title"], callback_data=f"game||{ig['id']}"
            )])

    if not buttons:
        await msg.edit_text("❌ No encontré resultados. Prueba con el título exacto.")
        return

    await msg.edit_text(
        f"🎮 Resultados para *{text}*\nElige el juego:",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data  = query.data
    user_id = update.effective_user.id

    # Delete alert
    if data.startswith("del_alert|"):
        alert_id = int(data.split("|")[1])
        removed = db_remove_alert(alert_id, user_id)
        await query.edit_message_text("🗑 Alerta eliminada." if removed else "No se encontró la alerta.")
        return

    # Create alert button
    if data.startswith("create_alert|"):
        _, gg_slug, itad_id, *title_parts = data.split("|")
        title = "|".join(title_parts)
        pending_alerts[user_id] = {
            "action": "awaiting_price",
            "gg_slug": gg_slug,
            "itad_id": itad_id,
            "title": title,
        }
        await query.edit_message_text(
            f"🔔 *Nueva alerta para* `{title}`\n\n"
            "¿Cuál es el precio máximo que pagarías por la clave?\n\n"
            "Escribe el importe en euros, por ejemplo: `4.99`",
            parse_mode="Markdown"
        )
        return

    # Game selected
    if data.startswith("game|"):
        parts   = data.split("|")
        gg_slug = parts[1]
        itad_id = parts[2] if len(parts) > 2 else ""

        await query.edit_message_text("⏳ Buscando precios…")

        async with aiohttp.ClientSession() as session:
            gg_task   = ggdeals_prices(session, gg_slug) if gg_slug else asyncio.sleep(0, result=[])
            itad_task = itad_prices(session, itad_id)
            gg_deals, itad_deals = await asyncio.gather(gg_task, itad_task)

        title = gg_slug.replace("-", " ").title() if gg_slug else "—"
        text  = format_prices(gg_deals, itad_deals, title, gg_slug)

        if not text:
            await query.edit_message_text("😕 No encontré precios ahora mismo. Inténtalo más tarde.")
            return

        alert_btn = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "🔔 Crear alerta de precio",
                callback_data=f"create_alert|{gg_slug}|{itad_id}|{title}"
            )
        ]])

        await query.edit_message_text(
            text,
            reply_markup=alert_btn,
            parse_mode="Markdown",
            disable_web_page_preview=True
        )

# ─────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────

def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("Falta TELEGRAM_TOKEN en las variables de entorno")

    db_init()

    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ayuda", ayuda))
    app.add_handler(CommandHandler("alertas", mis_alertas))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    loop = asyncio.get_event_loop()
    loop.create_task(check_alerts(app))

    logger.info(f"Bot iniciado. Alertas cada {CHECK_INTERVAL // 3600}h.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
