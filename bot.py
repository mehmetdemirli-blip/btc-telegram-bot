import os
import threading
import time
from flask import Flask
import requests
import telebot
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup

TOKEN = os.environ.get("TOKEN", "9167674098:AAHmzWHQOp9ABaQHq0Hhldj3_nKy_DPNrvs")
SENIN_CHAT_ID = 1580643378

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

son_al_alarmi = 0
son_sat_alarmi = 0
ozel_alarmlar = []
alarm_lock = threading.Lock()
coin_bekleyenler = set()

BINANCE_ENDPOINTS = [
    "https://api.binance.com",
    "https://api.binance.us",
]


@app.route("/")
def home():
  return "Demirlee Kripto Bot 7/24 Aktif!"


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


def sembol_duzenle(metin):
  s = metin.strip().upper().replace("/", "")
  if not s.endswith("USDT"):
    s += "USDT"
  return s


def fiyat_formatla(fiyat):
  if fiyat >= 100:
    return f"${fiyat:,.2f}"
  elif fiyat >= 1:
    return f"${fiyat:,.3f}"
  else:
    return f"${fiyat:,.6f}"


def fiyat_cek(sembol):
  data, _ = binance_get(f"/api/v3/ticker/price?symbol={sembol}")
  return float(data["price"])


def veri_cek_ve_hesapla(sembol="BTCUSDT"):
  ticker, kaynak = binance_get(f"/api/v3/ticker/24hr?symbol={sembol}")
  fiyat = float(ticker["lastPrice"])
  degisim = float(ticker["priceChangePercent"])
  yuksek = float(ticker["highPrice"])
  dusuk = float(ticker["lowPrice"])

  klines, _ = binance_get(f"/api/v3/klines?symbol={sembol}&interval=15m&limit=50")
  kapanislar = [float(k[4]) for k in klines]
  hacimler = [float(k[5]) for k in klines]

  farklar = [kapanislar[i] - kapanislar[i - 1] for i in range(1, len(kapanislar))]
  kazanc = [f if f > 0 else 0 for f in farklar[-14:]]
  kayip = [-f if f < 0 else 0 for f in farklar[-14:]]
  ort_kazanc = sum(kazanc) / 14
  ort_kayip = sum(kayip) / 14
  rsi = 100 if ort_kayip == 0 else 100 - (100 / (1 + (ort_kazanc / ort_kayip)))

  sma20 = sum(kapanislar[-20:]) / 20
  son_hacim = hacimler[-1]
  ort_hacim = sum(hacimler[-21:-1]) / 20 if len(hacimler) >= 21 else sum(hacimler) / len(hacimler)
  hacim_orani = ((son_hacim / ort_hacim) - 1) * 100 if ort_hacim > 0 else 0
  borsa_adi = "Binance Global" if "binance.com" in kaynak else "Binance US"

  return fiyat, degisim, yuksek, dusuk, rsi, sma20, hacim_orani, borsa_adi


def coin_analiz_getir(sembol="BTCUSDT"):
  try:
    fiyat, degisim, yuksek, dusuk, rsi, sma20, hacim_orani, borsa_adi = veri_cek_ve_hesapla(sembol)
    coin_adi = sembol.replace("USDT", "")

    if hacim_orani >= 30:
      hacim_durum = f"🔥 Güçlü (+%{hacim_orani:.0f})"
    elif hacim_orani >= -20:
      hacim_durum = f"➖ Normal (%{hacim_orani:+.0f})"
    else:
      hacim_durum = f"❄️ Zayıf (%{hacim_orani:.0f})"

    if rsi < 35 and fiyat < sma20:
      karar = "🟢 GÜÇLÜ AL (Dip Bölgesi)"
      aksiyon = f"Alım Aralığı: `{fiyat_formatla(fiyat * 0.995)}` - `{fiyat_formatla(fiyat)}`\n🎯 Satış Hedefi (Kâr Al): `{fiyat_formatla(fiyat * 1.025)}`\n🛑 Zarar Kes (Stop): `{fiyat_formatla(fiyat * 0.985)}`"
    elif rsi < 45 and fiyat > sma20:
      karar = "🟢 AL (Yukarı Momentum Başladı)"
      aksiyon = f"Alım Referansı: `{fiyat_formatla(fiyat)}`\n🎯 Satış Hedefi (Kâr Al): `{fiyat_formatla(fiyat * 1.02)}`\n🛑 Zarar Kes (Stop): `{fiyat_formatla(sma20 * 0.99)}`"
    elif rsi > 65:
      karar = "🔴 SAT / KÂR AL (Tepe Bölgesi)"
      aksiyon = "Elinde varsa bu bölgeden satış/kâr realizasyonu düşünülebilir.\n📉 Tekrar alım için RSI'ın 40 altına inmesi beklenebilir."
    else:
      karar = "🟡 BEKLE (Net Sinyal Yok)"
      aksiyon = f"Piyasa yatayda. Alım için `{fiyat_formatla(sma20 * 0.99)}` altı veya RSI < 35;\nSatış için RSI > 65 beklenebilir."

    mesaj = (
        f"📊 *DEMİRLEE {coin_adi} ANALİZ ({borsa_adi})*\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💰 *Fiyat:* `{fiyat_formatla(fiyat)}`\n"
        f"📈 *24s Değişim:* `%{degisim:.2f}`\n"
        f"🔼 *24s En Yüksek:* `{fiyat_formatla(yuksek)}`\n"
        f"🔽 *24s En Düşük:* `{fiyat_formatla(dusuk)}`\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📏 *RSI (15dk):* `{rsi:.1f}`\n"
        f"〰️ *SMA20 (15dk):* `{fiyat_formatla(sma20)}`\n"
        f"📊 *Hacim (15dk):* {hacim_durum}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🚦 *SİNYAL:* *{karar}*\n\n"
        f"📌 *Önerilen Plan:*\n{aksiyon}\n\n"
        f"_*Yatırım tavsiyesi değildir, teknik indikatör çıktısıdır._"
    )
    return mesaj
  except Exception:
    return f"❌ `{sembol}` bulunamadı veya Binance'ten veri alınamadı.\nÖrnek kullanım: `/analiz eth` veya `/analiz sol`"


def coin_secim_butonlari():
  markup = InlineKeyboardMarkup(row_width=4)
  markup.add(
      InlineKeyboardButton("🪙 BTC", callback_data="coin_BTC"),
      InlineKeyboardButton("🪙 ETH", callback_data="coin_ETH"),
      InlineKeyboardButton("🪙 SOL", callback_data="coin_SOL"),
      InlineKeyboardButton("🪙 ADA", callback_data="coin_ADA"),
  )
  markup.add(
      InlineKeyboardButton("🪙 AVAX", callback_data="coin_AVAX"),
      InlineKeyboardButton("🪙 XRP", callback_data="coin_XRP"),
      InlineKeyboardButton("🪙 DOGE", callback_data="coin_DOGE"),
  )
  markup.add(
      InlineKeyboardButton("✍️ Başka Coin Yaz", callback_data="coin_OZEL")
  )
  return markup


def otomatik_alarm_dongusu():
  global son_al_alarmi, son_sat_alarmi
  while True:
    try:
      fiyat, _, _, _, rsi, _, _, _ = veri_cek_ve_hesapla("BTCUSDT")
      simdi = time.time()

      if rsi < 35 and (simdi - son_al_alarmi > 3600):
        mesaj = f"🚨 *OTOMATİK ALARM: BTC AL FIRSATI*\n━━━━━━━━━━━━━━━━━━\n💰 *Fiyat:* `{fiyat_formatla(fiyat)}`\n📏 *RSI (15dk):* `{rsi:.1f}` (35 altına indi!)\n🎯 *Hedef (Kâr Al):* `{fiyat_formatla(fiyat * 1.025)}`\n🛑 *Stop-Loss:* `{fiyat_formatla(fiyat * 0.985)}`"
        bot.send_message(SENIN_CHAT_ID, mesaj, parse_mode="Markdown")
        son_al_alarmi = simdi

      elif rsi > 65 and (simdi - son_sat_alarmi > 3600):
        mesaj = f"🚨 *OTOMATİK ALARM: BTC SAT / KÂR AL*\n━━━━━━━━━━━━━━━━━━\n💰 *Fiyat:* `{fiyat_formatla(fiyat)}`\n📏 *RSI (15dk):* `{rsi:.1f}` (65 üstüne çıktı!)\n💡 *Not:* Elinde varsa kâr realizasyonu düşünülebilir."
        bot.send_message(SENIN_CHAT_ID, mesaj, parse_mode="Markdown")
        son_sat_alarmi = simdi
    except Exception as e:
      print(f"Otomatik RSI alarm hatası: {e}")

    try:
      with alarm_lock:
        kontrol_listesi = list(ozel_alarmlar)

      tetiklenenler = []
      for alarm in kontrol_listesi:
        try:
          anlik = fiyat_cek(alarm["sembol"])
          kosul_ust = alarm["yon"] == "UST" and anlik >= alarm["hedef"]
          kosul_alt = alarm["yon"] == "ALT" and anlik <= alarm["hedef"]
          if kosul_ust or kosul_alt:
            coin_adi = alarm["sembol"].replace("USDT", "")
            yon_yazi = "üstüne çıktı 📈" if alarm["yon"] == "UST" else "altına düştü 📉"
            mesaj = f"🔔 *FİYAT ALARMI ÇALDI!*\n━━━━━━━━━━━━━━━━━━\n🪙 *Coin:* `{coin_adi}`\n🎯 *Hedef:* `{fiyat_formatla(alarm['hedef'])}`\n💰 *Anlık Fiyat:* `{fiyat_formatla(anlik)}`\nℹ️ Fiyat hedefinin {yon_yazi}"
            bot.send_message(alarm["chat_id"], mesaj, parse_mode="Markdown")
            tetiklenenler.append(alarm)
        except Exception as e:
          print(f"Özel alarm kontrol hatası ({alarm['sembol']}): {e}")

      if tetiklenenler:
        with alarm_lock:
          for t in tetiklenenler:
            if t in ozel_alarmlar:
              ozel_alarmlar.remove(t)
    except Exception as e:
      print(f"Özel alarm döngü hatası: {e}")

    time.sleep(60)


@bot.message_handler(commands=["start", "help", "yardim"])
def yardim_gonder(message):
  coin_bekleyenler.discard(message.chat.id)
  mesaj = (
      "🤖 *DEMİRLEE KRİPTO BOT*\n"
      "━━━━━━━━━━━━━━━━━━\n"
      "📊 *Analiz Komutları:*\n"
      "`/analiz` → Coin seçim butonlarını açar\n"
      "`/analiz eth` → Doğrudan ETH (veya istediğin coin) analizi\n\n"
      "🔔 *Özel Alarm Komutları:*\n"
      "`/alarm 98000` → BTC için fiyat alarmı\n"
      "`/alarm sol 220` → SOL için fiyat alarmı\n"
      "`/alarmlar` → Kurulu alarmları gör\n"
      "`/alarm_sil` → Tüm alarmları temizle"
  )
  bot.send_message(message.chat.id, mesaj, parse_mode="Markdown")


@bot.message_handler(commands=["btc"])
def btc_gonder(message):
  coin_bekleyenler.discard(message.chat.id)
  bot.reply_to(message, "⏳ BTC verisi Binance'ten çekiliyor...")
  rapor = coin_analiz_getir("BTCUSDT")
  bot.send_message(message.chat.id, rapor, parse_mode="Markdown")


@bot.message_handler(commands=["analiz"])
def analiz_gonder(message):
  coin_bekleyenler.discard(message.chat.id)
  parcalar = message.text.split()
  if len(parcalar) >= 2:
    sembol = sembol_duzenle(parcalar[1])
    coin_adi = sembol.replace("USDT", "")
    bot.reply_to(message, f"⏳ {coin_adi} verisi Binance'ten çekiliyor...")
    rapor = coin_analiz_getir(sembol)
    bot.send_message(message.chat.id, rapor, parse_mode="Markdown")
  else:
    bot.send_message(
        message.chat.id,
        "🔎 *Hangi coini analiz edeyim?*\nAşağıdan seçebilir veya başka bir coin yazabilirsin:",
        parse_mode="Markdown",
        reply_markup=coin_secim_butonlari(),
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("coin_"))
def coin_buton_islem(call):
  secim = call.data.replace("coin_", "")
  chat_id = call.message.chat.id
  bot.answer_callback_query(call.id)

  if secim == "OZEL":
    coin_bekleyenler.add(chat_id)
    bot.send_message(chat_id, "✍️ Analiz etmek istediğin coinin kodunu yaz (örnek: `bnb`, `link`, `pepe`):", parse_mode="Markdown")
  else:
    coin_bekleyenler.discard(chat_id)
    sembol = sembol_duzenle(secim)
    bot.send_message(chat_id, f"⏳ {secim} verisi Binance'ten çekiliyor...")
    rapor = coin_analiz_getir(sembol)
    bot.send_message(chat_id, rapor, parse_mode="Markdown")


@bot.message_handler(commands=["alarm"])
def alarm_kur(message):
  coin_bekleyenler.discard(message.chat.id)
  parcalar = message.text.split()
  if len(parcalar) == 2:
    sembol = "BTCUSDT"
    hedef_str = parcalar[1]
  elif len(parcalar) >= 3:
    sembol = sembol_duzenle(parcalar[1])
    hedef_str = parcalar[2]
  else:
    bot.reply_to(message, "⚠️ Kullanım örneği:\n`/alarm 98000` (BTC için)\n`/alarm eth 3500` (ETH için)", parse_mode="Markdown")
    return

  try:
    hedef = float(hedef_str.replace(",", "."))
    anlik = fiyat_cek(sembol)
    yon = "UST" if hedef > anlik else "ALT"
    yon_yazi = "üstüne çıkınca" if yon == "UST" else "altına düşünce"

    with alarm_lock:
      ozel_alarmlar.append({"chat_id": message.chat.id, "sembol": sembol, "hedef": hedef, "yon": yon})

    coin_adi = sembol.replace("USDT", "")
    mesaj = f"✅ *Alarm Kuruldu!*\n🪙 *Coin:* `{coin_adi}`\n💰 *Şu An:* `{fiyat_formatla(anlik)}`\n🎯 *Hedef:* `{fiyat_formatla(hedef)}` ({yon_yazi} haber vereceğim)"
    bot.send_message(message.chat.id, mesaj, parse_mode="Markdown")
  except Exception:
    bot.reply_to(message, "❌ Geçersiz coin veya fiyat girdin.\nÖrnek: `/alarm 98000` veya `/alarm sol 210`", parse_mode="Markdown")


@bot.message_handler(commands=["alarmlar"])
def alarmlari_goster(message):
  coin_bekleyenler.discard(message.chat.id)
  with alarm_lock:
    kullanici_alarmlari = [a for a in ozel_alarmlar if a["chat_id"] == message.chat.id]

  if not kullanici_alarmlari:
    bot.send_message(message.chat.id, "📭 Kurulu özel alarmın yok.\nKurmak için örnek: `/alarm 98000`", parse_mode="Markdown")
    return

  satirlar = ["🔔 *Aktif Özel Alarmların:*", "━━━━━━━━━━━━━━━━━━"]
  for i, a in enumerate(kullanici_alarmlar, 1):
    coin_adi = a["sembol"].replace("USDT", "")
    yon_ikon = "📈" if a["yon"] == "UST" else "📉"
    satirlar.append(f"{i}. `{coin_adi}` → {yon_ikon} `{fiyat_formatla(a['hedef'])}`")
  satirlar.append("\nSilmek için: `/alarm_sil`")
  bot.send_message(message.chat.id, "\n".join(satirlar), parse_mode="Markdown")


@bot.message_handler(commands=["alarm_sil"])
def alarmlari_sil(message):
  coin_bekleyenler.discard(message.chat.id)
  with alarm_lock:
    ozel_alarmlar[:] = [a for a in ozel_alarmlar if a["chat_id"] != message.chat.id]
  bot.send_message(message.chat.id, "🗑️ Tüm özel alarmların temizlendi.")


@bot.message_handler(func=lambda m: True)
def genel_cevap(message):
  if not message.text:
    return
  chat_id = message.chat.id
  metin = message.text.strip()

  if chat_id in coin_bekleyenler:
    coin_bekleyenler.discard(chat_id)
    sembol = sembol_duzenle(metin.split()[0])
    coin_adi = sembol.replace("USDT", "")
    bot.reply_to(message, f"⏳ {coin_adi} verisi Binance'ten çekiliyor...")
    rapor = coin_analiz_getir(sembol)
    bot.send_message(chat_id, rapor, parse_mode="Markdown")
    return

  alt_metin = metin.lower()
  if "btc" in alt_metin or "analiz" in alt_metin:
    analiz_gonder(message)
  else:
    bot.send_message(chat_id, "Analiz için `/analiz` yazıp butonlardan seçebilir veya `/analiz eth` gönderebilirsin.", parse_mode="Markdown")


def botu_calistir():
  bot.infinity_polling(skip_pending=True)


if __name__ == "__main__":
  threading.Thread(target=otomatik_alarm_dongusu, daemon=True).start()
  threading.Thread(target=botu_calistir, daemon=True).start()
  port = int(os.environ.get("PORT", 10000))
  app.run(host="0.0.0.0", port=port)
