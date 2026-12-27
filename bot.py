import os
import threading
import time
from flask import Flask
import requests
import telebot

# Token'ı Render Environment Variables'da TOKEN olarak tanımlaman en güvenlisidir.
# Şimdilik sorunsuz çalışması için mevcut token yedek olarak bırakıldı.
TOKEN = os.environ.get(
    "TOKEN", "9167674098:AAHmzWHQOp9ABaQHq0Hhldj3_nKy_DPNrvs"
)
SENIN_CHAT_ID = 1580643378  # Otomatik alarmlar sadece sana gider

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

son_al_alarmi = 0
son_sat_alarmi = 0

# Önce Binance Global denenir; Render IP kısıtı olursa Binance US devreye girer
BINANCE_ENDPOINTS = [
    "https://api.binance.com",
    "https://api.binance.us",
]


@app.route("/")
def home():
    return "Demirlee BTC Bot 7/24 Aktif (Binance Entegreli)!"


def binance_get(path):
    son_hata = None
    for base_url in BINANCE_ENDPOINTS:
        try:
            r = requests.get(f"{base_url}{path}", timeout=10)
            if r.status_code == 200:
                return r.json(), base_url
        except Exception as e:
            son_hata = e
    raise Exception(f"Binance bağlantı hatası: {son_hata}")


def veri_cek_ve_hesapla():
    ticker, kaynak = binance_get("/api/v3/ticker/24hr?symbol=BTCUSDT")

    fiyat = float(ticker["lastPrice"])
    degisim = float(ticker["priceChangePercent"])
    yuksek = float(ticker["highPrice"])
    dusuk = float(ticker["lowPrice"])

    klines, _ = binance_get(
        "/api/v3/klines?symbol=BTCUSDT&interval=15m&limit=50"
    )
    kapanislar = [float(k[4]) for k in klines]
    hacimler = [float(k[5]) for k in klines]

    # RSI (14)
    farklar = [
        kapanislar[i] - kapanislar[i - 1] for i in range(1, len(kapanislar))
    ]
    kazanc = [f if f > 0 else 0 for f in farklar[-14:]]
    kayip = [-f if f < 0 else 0 for f in farklar[-14:]]
    ort_kazanc = sum(kazanc) / 14
    ort_kayip = sum(kayip) / 14
    rsi = 100 if ort_kayip == 0 else 100 - (100 / (1 + (ort_kazanc / ort_kayip)))

    # SMA20
    sma20 = sum(kapanislar[-20:]) / 20

    # Hacim Kontrolü (Son mum vs Son 20 mum ortalaması)
    son_hacim = hacimler[-1]
    ort_hacim = sum(hacimler[-21:-1]) / 20 if len(hacimler) >= 21 else sum(hacimler) / len(hacimler)
    hacim_orani = ((son_hacim / ort_hacim) - 1) * 100 if ort_hacim > 0 else 0

    borsa_adi = "Binance Global" if "binance.com" in kaynak else "Binance US"

    return fiyat, degisim, yuksek, dusuk, rsi, sma20, hacim_orani, borsa_adi


def btc_analiz_getir():
    try:
        (
            fiyat,
            degisim,
            yuksek,
            dusuk,
            rsi,
            sma20,
            hacim_orani,
            borsa_adi,
        ) = veri_cek_ve_hesapla()

        if hacim_orani >= 30:
            hacim_durum = f"🔥 Güçlü (+%{hacim_orani:.0f})"
        elif hacim_orani >= -20:
            hacim_durum = f"➖ Normal (%{hacim_orani:+.0f})"
        else:
            hacim_durum = f"❄️ Zayıf (%{hacim_orani:.0f})"

        if rsi < 35 and fiyat < sma20:
            karar = "🟢 GÜÇLÜ AL (Dip Bölgesi)"
            aksiyon = (
                f"Alım Aralığı: `${fiyat * 0.995:,.2f}` - `${fiyat:,.2f}`\n"
                f"🎯 Satış Hedefi (Kâr Al): `${fiyat * 1.025:,.2f}`\n"
                f"🛑 Zarar Kes (Stop): `${fiyat * 0.985:,.2f}`"
            )
        elif rsi < 45 and fiyat > sma20:
            karar = "🟢 AL (Yukarı Momentum Başladı)"
            aksiyon = (
                f"Alım Referansı: `${fiyat:,.2f}`\n"
                f"🎯 Satış Hedefi (Kâr Al): `${fiyat * 1.02:,.2f}`\n"
                f"🛑 Zarar Kes (Stop): `${sma20 * 0.99:,.2f}`"
            )
        elif rsi > 65:
            karar = "🔴 SAT / KÂR AL (Tepe Bölgesi)"
            aksiyon = (
                "Elinde varsa bu bölgeden satış/kâr realizasyonu düşünülebilir.\n"
                "📉 Tekrar alım için RSI'ın 40 altına inmesi beklenebilir."
            )
        else:
            karar = "🟡 BEKLE (Net Sinyal Yok)"
            aksiyon = (
                f"Piyasa yatayda. Alım için `${sma20 * 0.99:,.2f}` altı veya RSI < 35;\n"
                "Satış için RSI > 65 beklenebilir."
            )

        mesaj = (
            f"📊 *DEMİRLEE BTC ANALİZ ({borsa_adi})*\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💰 *Fiyat:* `${fiyat:,.2f}`\n"
            f"📈 *24s Değişim:* `%{degisim:.2f}`\n"
            f"🔼 *24s En Yüksek:* `${yuksek:,.2f}`\n"
            f"🔽 *24s En Düşük:* `${dusuk:,.2f}`\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📏 *RSI (15dk):* `{rsi:.1f}`\n"
            f"〰️ *SMA20 (15dk):* `${sma20:,.2f}`\n"
            f"📊 *Hacim (15dk):* {hacim_durum}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🚦 *SİNYAL:* *{karar}*\n\n"
            f"📌 *Önerilen Plan:*\n{aksiyon}\n\n"
            f"_*Yatırım tavsiyesi değildir, teknik indikatör çıktısıdır._"
        )
        return mesaj
    except Exception as e:
        return f"Hata oluştu: {e}"


def otomatik_alarm_dongusu():
    global son_al_alarmi, son_sat_alarmi
    while True:
        try:
            fiyat, degisim, yuksek, dusuk, rsi, sma20, hacim_orani, _ = veri_cek_ve_hesapla()
            simdi = time.time()

            if rsi < 35 and (simdi - son_al_alarmi > 3600):
                mesaj = (
                    f"🚨 *OTOMATİK ALARM: AL FIRSATI*\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"💰 *Fiyat:* `${fiyat:,.2f}`\n"
                    f"📏 *RSI (15dk):* `{rsi:.1f}` (35 altına indi!)\n"
                    f"🎯 *Hedef (Kâr Al):* `${fiyat * 1.025:,.2f}`\n"
                    f"🛑 *Stop-Loss:* `${fiyat * 0.985:,.2f}`"
                )
                bot.send_message(SENIN_CHAT_ID, mesaj, parse_mode="Markdown")
                son_al_alarmi = simdi

            elif rsi > 65 and (simdi - son_sat_alarmi > 3600):
                mesaj = (
                    f"🚨 *OTOMATİK ALARM: SAT / KÂR AL*\n"
                    f"━━━━━━━━━━━━━━━━━━\n"
                    f"💰 *Fiyat:* `${fiyat:,.2f}`\n"
                    f"📏 *RSI (15dk):* `{rsi:.1f}` (65 üstüne çıktı!)\n"
                    f"💡 *Not:* Elinde varsa kâr realizasyonu düşünülebilir."
                )
                bot.send_message(SENIN_CHAT_ID, mesaj, parse_mode="Markdown")
                son_sat_alarmi = simdi

        except Exception as e:
            print(f"Alarm kontrol hatası: {e}")

        time.sleep(300)


@bot.message_handler(commands=["start", "btc", "analiz"])
def analiz_gonder(message):
    bot.reply_to(message, "⏳ Binance verisi çekiliyor...")
    rapor = btc_analiz_getir()
    bot.send_message(message.chat.id, rapor, parse_mode="Markdown")


@bot.message_handler(func=lambda m: True)
def genel_cevap(message):
    if message.text and (
        "btc" in message.text.lower() or "analiz" in message.text.lower()
    ):
        analiz_gonder(message)
    else:
        bot.send_message(
            message.chat.id,
            "Anlık analiz için `/analiz` veya `btc` yazman yeterli.",
            parse_mode="Markdown",
        )


def botu_calistir():
    bot.infinity_polling(skip_pending=True)


if __name__ == "__main__":
    threading.Thread(target=otomatik_alarm_dongusu, daemon=True).start()
    threading.Thread(target=botu_calistir, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
