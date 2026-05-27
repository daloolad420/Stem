# 🎮 Steam Deal Bot

Bot de Telegram que busca las llaves de Steam más baratas comparando **tiendas oficiales** (IsThereAnyDeal) y **keyshops** (GG.deals — K4G, Kinguin, Eneba…).

Incluye sistema de **alertas por descuento**: te notifica automáticamente cuando un juego baja del % que tú elijas.

---

## ⚙️ Configuración paso a paso

### 1. Crear el bot en Telegram
1. Abre Telegram y busca **@BotFather**
2. Envía `/newbot` y sigue las instrucciones
3. Guarda el **token** (ej: `123456:ABCdef...`)

### 2. Obtener API key de IsThereAnyDeal (opcional, gratis)
1. Ve a https://isthereanydeal.com/api/
2. Regístrate y crea una app → copia tu **API key**

> Si no la configuras, el bot funciona igualmente con GG.deals.

### 3. Subir a Railway

1. Sube esta carpeta a un repo de GitHub
2. Ve a https://railway.app → **New Project → Deploy from GitHub repo**
3. En **Variables**, añade:

| Variable | Valor |
|----------|-------|
| `TELEGRAM_TOKEN` | Tu token de BotFather |
| `ITAD_API_KEY` | Tu key de ITAD *(opcional)* |
| `CHECK_INTERVAL_HOURS` | Cada cuántas horas comprobar alertas (por defecto: `6`) |

4. Railway despliega automáticamente ✅

---

## 💬 Comandos del bot

| Comando | Descripción |
|---------|-------------|
| `/start` | Mensaje de bienvenida |
| `/ayuda` | Cómo funciona |
| `/alertas` | Ver y eliminar tus alertas activas |
| (cualquier texto) | Busca precios del juego |

## 🔔 Cómo funcionan las alertas

1. Busca un juego y elige el resultado correcto
2. Pulsa **🔔 Crear alerta de descuento**
3. Escribe el % mínimo (ej: `70`)
4. El bot comprueba precios cada X horas y te avisa si hay un descuento igual o mayor

---

## 📁 Archivos

```
steam-deal-bot/
├── bot.py           # Código principal
├── requirements.txt # Dependencias
├── railway.toml     # Config de despliegue
└── README.md        # Esta guía
```

---

## ⚠️ Aviso

Los keyshops (🔑) son revendedores de terceros no oficiales. Úsalos bajo tu propio criterio.
