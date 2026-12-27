import math
import os
import re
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

coin_bekleyenler = set()
ekle_bekleyenler = set()
cikar_bekleyenler = set()
liste_lock = threading.Lock()
demo_lock = threading.Lock()

# Başlangıçta senin tarama listen (/ekle ve /cikar ile değiştirebilirsin)
tarama_listesi = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
son_pump_uyari = {}
son_kirilma_uyari = {}
TARAMA_BEKLEME_SN = 1800  # Aynı coin için 30 dk bekleme

# ==========================================
# CANLI KIRILMA TAKİBİ AYARLARI
# ==========================================
takip_aktif = True
takip_dakika = 5  # 5 veya 15 dk (/takip 5 veya /takip 15)
son_takip_zamani = 0

# ==========================================
# DEMO (PAPER TRADING / AR-GE) AYARLARI
# ==========================================
demo_aktif = False
demo_kasa = 1000.0
demo_baslangic = 1000.0
demo_islem_tutari = 100.0
demo_tp_yuzde = 5.0  # Kâr Al %
demo_sl_yuzde = 2.0  # Zarar Kes %
demo_rsi_alim = 35.0  # Alım için RSI sınırı
demo_komisyon = 0.001  # %0.1 Binance spot komisyonu
demo_pozisyonlar = {}
demo_gecmis = []
demo_toplam_komisyon = 0.0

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


def bollinger_hesapla(kapanislar, periyot=20, carp=2):
  son_dilim = kapanislar[-periyot:]
  sma = sum(son_dilim) / periyot
  varyans = sum((x - sma) ** 2 for x in son_dilim) / periyot
  std = math.sqrt(varyans)
  ust_bant = sma + (carp * std)
  alt_bant = sma - (carp * std)
  genislik = ((ust_bant - alt_bant) / sma) * 100 if sma > 0 else 0

  gecmis_genislikler = []
  for i in range(periyot, len(kapanislar) + 1):
    dilim = kapanislar[i - periyot : i]
    m = sum(dilim) / periyot
    v = sum((x - m) ** 2 for x in dilim) / periyot
    s = math.sqrt(v)
    g = ((2 * carp * s) / m) * 100 if m > 0 else 0
    gecmis_genislikler.append(g)

  ort_genislik = (
      sum(gecmis_genislikler) / len(gecmis_genislikler)
      if gecmis_genislikler
      else genislik
  )

  if genislik < ort_genislik * 0.72 or genislik < 1.2:
    durum = "🔥 SIKIŞMA (Patlama Yakın!)"
  elif genislik > ort_genislik * 1.35:
    durum = "⚡ Yüksek Volatilite (Bant Açık)"
  else:
    durum = "➖ Normal Bant"

  return ust_bant, alt_bant, genislik, durum


def veri_cek_ve_hesapla(sembol="BTCUSDT"):
  ticker, kaynak = binance_get(f"/api/v3/ticker/24hr?symbol={sembol}")
  fiyat = float(ticker["lastPrice"])
  degisim = float(ticker["priceChangePercent"])
  yuksek = float(ticker["highPrice"])
  dusuk = float(ticker["lowPrice"])

  klines, _ = binance_get(
      f"/api/v3/klines?symbol={sembol}&interval=15m&limit=60"
  )
  kapanislar = [float(k[4]) for k in klines]
  hacimler = [float(k[5]) for k in klines]

  farklar = [
      kapanislar[i] - kapanislar[i - 1] for i in range(1, len(kapanislar))
  ]
  kazanc = [f if f > 0 else 0 for f in farklar[-14:]]
  kayip = [-f if f < 0 else 0 for f in farklar[-14:]]
  ort_kazanc = sum(kazanc) / 14
  ort_kayip = sum(kayip) / 14
  rsi = (
      100 if ort_kayip == 0 else 100 - (100 / (1 + (ort_kazanc / ort_kayip)))
  )

  sma20 = sum(kapanislar[-20:]) / 20
  bb_ust, bb_alt, bb_genislik, bb_durum = bollinger_hesapla(kapanislar)

  son_hacim = hacimler[-1]
  ort_hacim = (
      sum(hacimler[-21:-1]) / 20
      if len(hacimler) >= 21
      else sum(hacimler) / len(hacimler)
  )
  hacim_orani = ((son_hacim / ort_hacim) - 1) * 100 if ort_hacim > 0 else 0
  degisim_15dk = (
      ((kapanislar[-1] / kapanislar[-2]) - 1) * 100
      if len(kapanislar) >= 2 and kapanislar[-2] > 0
      else 0
  )
  borsa_adi = "Binance Global" if "binance.com" in kaynak else "Binance US"

  return (
      fiyat,
      degisim,
      yuksek,
      dusuk,
      rsi,
      sma20,
      hacim_orani,
      borsa_adi,
      bb_ust,
      bb_alt,
      bb_genislik,
      bb_durum,
      degisim_15dk,
  )


def pump_dump_kontrol(sembol):
  klines, _ = binance_get(f"/api/v3/klines?symbol={sembol}&interval=5m&limit=6")
  kapanislar = [float(k[4]) for k in klines]
  anlik_fiyat = kapanislar[-1]
  degisim_5dk = (
      ((anlik_fiyat / kapanislar[-2]) - 1) * 100
      if len(kapanislar) >= 2 and kapanislar[-2] > 0
      else 0
  )
  degisim_15dk = (
      ((anlik_fiyat / kapanislar[-4]) - 1) * 100
      if len(kapanislar) >= 4 and kapanislar[-4] > 0
      else 0
  )
  return anlik_fiyat, degisim_5dk, degisim_15dk


def akilli_yorum_olustur(
    sembol,
    fiyat,
    yuksek,
    rsi,
    sma20,
    hacim_orani,
    bb_ust,
    bb_alt,
    bb_genislik,
    bb_durum,
    btc_veri=None,
):
  coin_adi = sembol.replace("USDT", "")
  sikisma_var = "SIKIŞMA" in bb_durum
  bant_araligi = bb_ust - bb_alt
  konum = ((fiyat - bb_alt) / bant_araligi) if bant_araligi > 0 else 0.5
  sma_fark_yuzde = ((fiyat - sma20) / sma20) * 100 if sma20 > 0 else 0

  # 1) Piyasa Konumu & Sıkışma Değerlendirmesi
  if konum >= 0.75:
    konum_metni = (
        f"Fiyat şu an Bollinger Üst Bandına ({fiyat_formatla(bb_ust)}) oldukça"
        " yakın bölgede fiyatlanıyor."
    )
  elif konum <= 0.25:
    konum_metni = (
        f"Fiyat şu an Bollinger Alt Bandına ({fiyat_formatla(bb_alt)}) dayanmış"
        " durumda."
    )
  else:
    konum_metni = (
        f"Fiyat bantların orta bölgesinde ({fiyat_formatla(sma20)} SMA20"
        f" etrafında, %{sma_fark_yuzde:+.2f} mesafede) dengelenmeye çalışıyor."
    )

  if sikisma_var:
    giris_cumlesi = (
        f"*{coin_adi} tarafında belirgin bir sıkışma var (%{bb_genislik:.2f}).*"
        f" {konum_metni} Bantların bu kadar daralması, yakında sert bir yönlü"
        " kırılım geleceğine işaret ediyor."
    )
  else:
    giris_cumlesi = (
        f"*{coin_adi} için bantlar normal açıklıkta (%{bb_genislik:.2f}).*"
        f" {konum_metni}"
    )

  # 2) Hacim & Momentum Sentezi (Her koşulda yorum üretir)
  yukari_puan = 0
  asagi_puan = 0
  detaylar = []

  if hacim_orani >= 50:
    detaylar.append(
        f"• *Hacim Patlaması (+%{hacim_orani:.0f}):* Ortalamanın çok üzerinde"
        " ciddi bir hareketlilik var. Sıkışma sırasında gelen bu hacim,"
        " kırılımın gerçek ve sert olma ihtimalini büyütür."
    )
    if fiyat >= sma20:
      yukari_puan += 2
    else:
      asagi_puan += 2
  elif hacim_orani >= 15:
    detaylar.append(
        f"• *Hacim Desteği (+%{hacim_orani:.0f}):* Hacim ortalamanın üzerinde,"
        " hareket kısmen destekleniyor."
    )
    if fiyat >= sma20:
      yukari_puan += 1
    else:
      asagi_puan += 1
  elif hacim_orani <= -20:
    detaylar.append(
        f"• *Zayıf Hacim (%{hacim_orani:.0f}):* Piyasa şu an isteksiz. Bu"
        " hacimle gelen kırılımların sahte (fakeout) kalıp geri dönme riski"
        " yüksek."
    )
  else:
    detaylar.append(
        f"• *Normal Hacim (%{hacim_orani:+.0f}):* Olağan dışı bir hacim artışı"
        " henüz yok; kırılım yönünü teyit etmek için hacim patlaması"
        " beklenmeli."
    )

  if rsi >= 65:
    asagi_puan += 2
    detaylar.append(
        f"• *RSI Yorulma Uyarısı ({rsi:.1f}):* Kısa vadede aşırı alım"
        " bölgesinde. Kâr satışları gelmeden buradan yukarı kovalamak riskli"
        " olabilir."
    )
  elif rsi >= 55:
    yukari_puan += 1
    detaylar.append(
        f"• *Alıcı İştahı (RSI {rsi:.1f}):* Momentum yukarı yönlü ama henüz"
        " aşırı alıma (65+) dayanmamış, yukarıda hâlâ yer var."
    )
  elif rsi <= 35:
    yukari_puan += 2
    detaylar.append(
        f"• *Aşırı Satım (RSI {rsi:.1f}):* Fiyat dip bölgesine inmiş, tepki"
        " alımı gelme potansiyeli oldukça yüksek."
    )
  elif rsi <= 45:
    asagi_puan += 1
    detaylar.append(
        f"• *Zayıf Momentum (RSI {rsi:.1f}):* Satıcılar biraz daha baskın;"
        " dönüş için SMA20 üstüne kalıcı geçiş beklenebilir."
    )
  else:
    detaylar.append(
        f"• *Dengeli RSI ({rsi:.1f}):* Fiyat ne aşırı ucuz ne aşırı şişkin;"
        " kırılım yönüne göre hızlı pozisyon değişebilir."
    )

  if fiyat > sma20:
    yukari_puan += 1
  else:
    asagi_puan += 1

  # 3) Altcoinler için BTC Çift Hacim Kontrolü
  if sembol != "BTCUSDT" and btc_veri is not None:
    btc_hacim_orani, btc_deg15 = btc_veri
    if hacim_orani >= 20 and btc_hacim_orani >= 20:
      detaylar.append(
          f"• *BTC Çift Onay:* Hem {coin_adi} hem BTC hacimli (BTC"
          f" %{btc_hacim_orani:+.0f}, 15dk %{btc_deg15:+.2f}). Hareketin kalıcı"
          " olma şansı yüksek."
      )
      yukari_puan += 1 if btc_deg15 >= 0 else 0
      asagi_puan += 1 if btc_deg15 < 0 else 0
    elif hacim_orani >= 20 and btc_hacim_orani < 20:
      detaylar.append(
          f"• *Tekil Hareket:* {coin_adi} hacimli ama BTC sakin"
          f" (%{btc_hacim_orani:+.0f}). Yükseliş BTC desteği olmadan erken"
          " yorulabilir."
      )
    elif hacim_orani < 20 and btc_hacim_orani >= 20:
      detaylar.append(
          f"• *BTC Etkisi:* {coin_adi} kendi başına zayıf; yönü büyük ölçüde"
          f" BTC'nin hacimli hareketi (%{btc_deg15:+.2f}) belirleyecek."
      )
    else:
      detaylar.append(
          f"• *Çift Zayıf Hacim:* Hem {coin_adi} hem BTC hacimsiz (BTC"
          f" %{btc_hacim_orani:+.0f}). Acele işlem açmak tuzak riski taşır."
      )

  # 4) Net Sonuç & Strateji Özeti
  if yukari_puan >= asagi_puan + 2:
    sonuc = (
        "📈 *Genel Kanaat:* Teknik tablo ve momentum *yukarı kırılıma daha"
        " yatkın*."
    )
  elif asagi_puan >= yukari_puan + 2:
    sonuc = (
        "📉 *Genel Kanaat:* Kısa vadede *geri çekilme / aşağı riskine daha"
        " yatkın*."
    )
  else:
    sonuc = (
        "⚖️ *Genel Kanaat:* Yön henüz net değil; hacmin hangi bandı kıracağını"
        " izlemek en sağlıklısı."
    )

  seviye_satiri = (
      f"• *Yukarı Onay:* `{fiyat_formatla(max(bb_ust, yuksek))}` üstünde kalıcı"
      f" kapanış\n• *Aşağı Risk:* `{fiyat_formatla(sma20)}` (SMA20) altı → hedef"
      f" `{fiyat_formatla(bb_alt)}`"
  )

  return (
      f"🧠 *AKILLI YORUM*\n{giris_cumlesi}\n\n"
      + "\n".join(detaylar)
      + f"\n\n{sonuc}\n\n🧭 *Kritik Seviyeler:*\n{seviye_satiri}"
  )


def coin_analiz_getir(sembol="BTCUSDT"):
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
        bb_ust,
        bb_alt,
        bb_genislik,
        bb_durum,
        _,
    ) = veri_cek_ve_hesapla(sembol)
    coin_adi = sembol.replace("USDT", "")

    btc_veri = None
    if sembol != "BTCUSDT":
      try:
        _, _, _, _, _, _, btc_hacim, _, _, _, _, _, btc_deg15 = (
            veri_cek_ve_hesapla("BTCUSDT")
        )
        btc_veri = (btc_hacim, btc_deg15)
      except Exception:
        btc_veri = None

    if hacim_orani >= 30:
      hacim_durum = f"🔥 Güçlü (+%{hacim_orani:.0f})"
    elif hacim_orani >= -20:
      hacim_durum = f"➖ Normal (%{hacim_orani:+.0f})"
    else:
      hacim_durum = f"❄️ Zayıf (%{hacim_orani:.0f})"

    if rsi < 35 and fiyat < sma20:
      karar = "🟢 GÜÇLÜ AL (Dip Bölgesi)"
    elif rsi < 45 and fiyat > sma20:
      karar = "🟢 AL (Yukarı Momentum Başladı)"
    elif rsi > 65:
      karar = "🔴 SAT / KÂR AL (Tepe Bölgesi)"
    else:
      karar = "🟡 BEKLE (Net Sinyal Yok)"

    yorum = akilli_yorum_olustur(
        sembol,
        fiyat,
        yuksek,
        rsi,
        sma20,
        hacim_orani,
        bb_ust,
        bb_alt,
        bb_genislik,
        bb_durum,
        btc_veri,
    )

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
        f"🎯 *Bollinger (20,2):* {bb_durum}\n"
        f"⬆️ *Üst Bant:* `{fiyat_formatla(bb_ust)}` | ⬇️ *Alt:*"
        f" `{fiyat_formatla(bb_alt)}`\n"
        f"↔️ *Bant Genişliği:* `%{bb_genislik:.2f}`\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🚦 *SİNYAL:* *{karar}*\n\n"
        f"{yorum}\n\n"
        f"_*Yatırım tavsiyesi değildir, teknik indikatör çıktısıdır._"
    )
    return mesaj
  except Exception:
    return (
        f"❌ `{sembol}` bulunamadı veya Binance'ten veri alınamadı.\nÖrnek"
        " kullanım: `/analiz eth` veya `/analiz sol`"
    )


def pozisyon_hesapla_mesaj(kasa, risk_yuzde, giris, stop):
  if kasa <= 0 or risk_yuzde <= 0 or giris <= 0 or stop <= 0:
    return "❌ Tüm değerler 0'dan büyük olmalıdır."
  if risk_yuzde > 100:
    return "❌ Risk yüzdesi 100'den büyük olamaz."
  fark = abs(giris - stop)
  if fark == 0:
    return "❌ Giriş ve stop fiyatı aynı olamaz."

  yon = "LONG (Alım) 📈" if giris > stop else "SHORT (Satım) 📉"
  risk_tutari = kasa * (risk_yuzde / 100.0)
  adet = risk_tutari / fark
  pozisyon_buyuklugu = adet * giris
  kasa_orani = (pozisyon_buyuklugu / kasa) * 100
  stop_yuzde = (fark / giris) * 100
  tp_1_2 = giris + (2 * fark) if giris > stop else giris - (2 * fark)
  kar_1_2 = risk_tutari * 2

  not_satiri = ""
  if pozisyon_buyuklugu > kasa:
    kaldirac = pozisyon_buyuklugu / kasa
    not_satiri = (
        f"\n⚠️ *Not:* Bu işlem kasanı aşıyor (en az `{kaldirac:.2f}x` kaldıraç"
        " gerekir)."
    )

  adet_str = f"{adet:,.4f}" if adet < 100 else f"{adet:,.2f}"
  return (
      "🧮 *POZİSYON BÜYÜKLÜĞÜ HESAPLANDI*\n"
      "━━━━━━━━━━━━━━━━━━\n"
      f"🧭 *Yön:* {yon}\n"
      f"💼 *Kasa:* `${kasa:,.2f}`\n"
      f"🛡️ *Risk:* `%{risk_yuzde:g}` (`${risk_tutari:,.2f}`)\n"
      f"🚪 *Giriş:* `{fiyat_formatla(giris)}`\n"
      f"🛑 *Stop:* `{fiyat_formatla(stop)}` (`-%{stop_yuzde:.2f}`)\n"
      "━━━━━━━━━━━━━━━━━━\n"
      f"📦 *Alınacak Adet:* `{adet_str}`\n"
      f"💵 *Pozisyon Tutarı:* `${pozisyon_buyuklugu:,.2f}` (Kasanın"
      f" `%{kasa_orani:.1f}`'i)\n"
      f"🎯 *1:2 R/R Hedefi:* `{fiyat_formatla(tp_1_2)}` (`+${kar_1_2:,.2f}`)"
      f"{not_satiri}"
  )


def dogal_risk_coz(metin):
  sayilar = re.findall(r"\d+(?:[.,]\d+)?", metin)
  if len(sayilar) >= 4:
    return [float(s.replace(",", ".")) for s in sayilar[:4]]
  return None


def bekleyenleri_temizle(chat_id):
  coin_bekleyenler.discard(chat_id)
  ekle_bekleyenler.discard(chat_id)
  cikar_bekleyenler.discard(chat_id)


def listeye_coin_ekle(chat_id, parcalar):
  eklenenler = []
  with liste_lock:
    for p in parcalar:
      sembol = sembol_duzenle(p)
      if sembol not in tarama_listesi:
        tarama_listesi.append(sembol)
        eklenenler.append(sembol.replace("USDT", ""))
  if eklenenler:
    bot.send_message(
        chat_id,
        f"✅ Listeye eklendi: {', '.join(f'`{e}`' for e in eklenenler)}",
        parse_mode="Markdown",
    )
  else:
    bot.send_message(chat_id, "ℹ️ Yazdığın coinler zaten listende var.")


def listeden_coin_cikar(chat_id, parcalar):
  cikarilanlar = []
  with liste_lock:
    for p in parcalar:
      sembol = sembol_duzenle(p)
      if sembol in tarama_listesi:
        tarama_listesi.remove(sembol)
        cikarilanlar.append(sembol.replace("USDT", ""))
  if cikarilanlar:
    bot.send_message(
        chat_id,
        f"🗑️ Listeden çıkarıldı: {', '.join(f'`{c}`' for c in cikarilanlar)}",
        parse_mode="Markdown",
    )
  else:
    bot.send_message(chat_id, "ℹ️ Yazdığın coinler listende bulunamadı.")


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
  markup.add(InlineKeyboardButton("✍️ Başka Coin Yaz", callback_data="coin_OZEL"))
  return markup


def demo_rapor_olustur():
  with demo_lock:
    durum_yazi = "🟢 AÇIK" if demo_aktif else "🔴 KAPALI"
    toplam_islem = len(demo_gecmis)
    kazanan = sum(1 for x in demo_gecmis if x["kar_usd"] > 0)
    kaybeden = toplam_islem - kazanan
    win_rate = (kazanan / toplam_islem * 100) if toplam_islem > 0 else 0
    net_kar = sum(x["kar_usd"] for x in demo_gecmis)
    acik_poz_tutar = sum(p["tutar"] for p in demo_pozisyonlar.values())

    satirlar = [
        "🧪 *DEMO (AR-GE) RAPORU*",
        "━━━━━━━━━━━━━━━━━━",
        f"⚙️ *Durum:* {durum_yazi}",
        f"💼 *Sanal Nakit:* `${demo_kasa:,.2f}`",
        f"📦 *Açık Pozisyonda:* `${acik_poz_tutar:,.2f}`",
        f"📊 *Ayarlar:* TP `+%{demo_tp_yuzde:g}` | SL `-%{demo_sl_yuzde:g}` |"
        f" Tutar `${demo_islem_tutari:g}` | RSI `< {demo_rsi_alim:g}`",
        "━━━━━━━━━━━━━━━━━━",
        f"📈 *Toplam Kapanan:* `{toplam_islem}` (`{kazanan}` Kâr / `{kaybeden}`"
        " Zarar)",
        f"🎯 *Win Rate:* `%{win_rate:.1f}` | *Net:* `${net_kar:+,.2f}`",
        f"🧾 *Sanal Komisyon:* `${demo_toplam_komisyon:,.2f}`",
    ]
    if demo_pozisyonlar:
      satirlar.append("━━━━━━━━━━━━━━━━━━")
      satirlar.append("📂 *Açık Demo Pozisyonlar:*")
      for sym, p in demo_pozisyonlar.items():
        satirlar.append(
            f"• `{sym.replace('USDT', '')}` | Giriş:"
            f" `{fiyat_formatla(p['giris'])}` | TP:"
            f" `{fiyat_formatla(p['tp'])}` | SL: `{fiyat_formatla(p['sl'])}`"
        )
  return "\n".join(satirlar)


def otomatik_tarayici_dongusu():
  global demo_kasa, demo_toplam_komisyon, son_takip_zamani
  while True:
    simdi = time.time()
    with liste_lock:
      aktif_liste = list(tarama_listesi)

    # Canlı kırılma takibi zamanı geldi mi? (5 dk veya 15 dk)
    kirilma_kontrol_et = takip_aktif and (
        simdi - son_takip_zamani >= takip_dakika * 60
    )
    if kirilma_kontrol_et:
      son_takip_zamani = simdi

    btc_veri = None
    if kirilma_kontrol_et and aktif_liste:
      try:
        _, _, _, _, _, _, btc_hacim, _, _, _, _, _, btc_deg15 = (
            veri_cek_ve_hesapla("BTCUSDT")
        )
        btc_veri = (btc_hacim, btc_deg15)
      except Exception:
        btc_veri = None

    for sembol in aktif_liste:
      coin_adi = sembol.replace("USDT", "")

      # 1) Pump / Dump Kontrolü
      try:
        anlik, deg_5, deg_15 = pump_dump_kontrol(sembol)
        if (abs(deg_5) >= 3.0 or abs(deg_15) >= 4.0) and (
            simdi - son_pump_uyari.get(sembol, 0) > TARAMA_BEKLEME_SN
        ):
          baslik = (
              "🚀 *PUMP TESPİT EDİLDİ!*"
              if deg_15 >= 0
              else "💥 *DUMP TESPİT EDİLDİ!*"
          )
          bot.send_message(
              SENIN_CHAT_ID,
              f"{baslik}\n━━━━━━━━━━━━━━━━━━\n🪙 *Coin:* `{coin_adi}`\n💰"
              f" *Fiyat:* `{fiyat_formatla(anlik)}`\n⏱️ *5dk:* `%{deg_5:+.2f}` |"
              f" *15dk:* `%{deg_15:+.2f}`",
              parse_mode="Markdown",
          )
          son_pump_uyari[sembol] = simdi
      except Exception as e:
        print(f"Pump tarayıcı hatası ({sembol}): {e}")

      # 2) Canlı Kırılma Alarmı + Demo Motoru (Gerekiyorsa 15dk verisi çek)
      if kirilma_kontrol_et or demo_aktif:
        try:
          (
              fiyat,
              _,
              yuksek,
              _,
              rsi,
              sma20,
              hacim_orani,
              _,
              bb_ust,
              bb_alt,
              bb_genislik,
              bb_durum,
              _,
          ) = veri_cek_ve_hesapla(sembol)

          # 2a) Canlı Kırılma Alarmı (Bant dışı kırılım + hacim)
          if kirilma_kontrol_et and (
              simdi - son_kirilma_uyari.get(sembol, 0) > TARAMA_BEKLEME_SN
          ):
            kirilma_yonu = None
            if fiyat >= bb_ust and hacim_orani >= 15:
              kirilma_yonu = "🚀 *YUKARI KIRILIM ALARMI!*"
            elif fiyat <= bb_alt and hacim_orani >= 15:
              kirilma_yonu = "🔻 *AŞAĞI KIRILIM ALARMI!*"

            if kirilma_yonu:
              btc_not = ""
              if sembol != "BTCUSDT" and btc_veri is not None:
                btc_not = (
                    f"\n🔗 *BTC Durumu:* Hacim `%{btc_veri[0]:+.0f}` | 15dk"
                    f" `%{btc_veri[1]:+.2f}`"
                )

              alarm_mesaj = (
                  f"{kirilma_yonu}\n"
                  "━━━━━━━━━━━━━━━━━━\n"
                  f"🪙 *Coin:* `{coin_adi}` (`{takip_dakika}dk` takip)\n"
                  f"💰 *Fiyat:* `{fiyat_formatla(fiyat)}`\n"
                  f"📊 *Hacim:* `+%{hacim_orani:.0f}` | *RSI:* `{rsi:.1f}`\n"
                  f"↔️ *Bant:* `{fiyat_formatla(bb_alt)}` —"
                  f" `{fiyat_formatla(bb_ust)}` (`%{bb_genislik:.2f}`)"
                  f"{btc_not}"
              )
              bot.send_message(SENIN_CHAT_ID, alarm_mesaj, parse_mode="Markdown")
              son_kirilma_uyari[sembol] = simdi

          # 2b) Demo (Paper Trading) Motoru
          if demo_aktif:
            with demo_lock:
              if sembol in demo_pozisyonlar:
                p = demo_pozisyonlar[sembol]
                satis_nedeni = (
                    "KÂR AL (TP) 🎯"
                    if fiyat >= p["tp"]
                    else ("ZARAR KES (SL) 🛑" if fiyat <= p["sl"] else None)
                )
                if satis_nedeni:
                  brut_gelir = p["adet"] * fiyat
                  komisyon = brut_gelir * demo_komisyon
                  net_gelir = brut_gelir - komisyon
                  kar_usd = net_gelir - p["tutar"]
                  kar_yuzde = (kar_usd / p["tutar"]) * 100
                  demo_kasa += net_gelir
                  demo_toplam_komisyon += komisyon
                  demo_gecmis.append({
                      "sembol": sembol,
                      "kar_usd": kar_usd,
                      "kar_yuzde": kar_yuzde,
                      "neden": satis_nedeni,
                  })
                  del demo_pozisyonlar[sembol]
                  bot.send_message(
                      SENIN_CHAT_ID,
                      f"🧪 *DEMO SATIŞ —"
                      f" {satis_nedeni}*\n━━━━━━━━━━━━━━━━━━\n🪙 *Coin:*"
                      f" `{coin_adi}`\n💰 *Net:* `${kar_usd:+,.2f}`"
                      f" (`%{kar_yuzde:+.2f}`)\n💼 *Kasa:* `${demo_kasa:,.2f}`",
                      parse_mode="Markdown",
                  )
              elif rsi < demo_rsi_alim and demo_kasa >= demo_islem_tutari:
                komisyon = demo_islem_tutari * demo_komisyon
                adet = (demo_islem_tutari - komisyon) / fiyat
                tp_fiyat = fiyat * (1 + demo_tp_yuzde / 100.0)
                sl_fiyat = fiyat * (1 - demo_sl_yuzde / 100.0)
                demo_kasa -= demo_islem_tutari
                demo_toplam_komisyon += komisyon
                demo_pozisyonlar[sembol] = {
                    "giris": fiyat,
                    "adet": adet,
                    "tutar": demo_islem_tutari,
                    "tp": tp_fiyat,
                    "sl": sl_fiyat,
                }
                bot.send_message(
                    SENIN_CHAT_ID,
                    f"🧪 *DEMO ALIM*\n━━━━━━━━━━━━━━━━━━\n🪙 *Coin:*"
                    f" `{coin_adi}` (RSI: `{rsi:.1f}`)\n💰 *Giriş:*"
                    f" `{fiyat_formatla(fiyat)}`\n🎯 *TP:*"
                    f" `{fiyat_formatla(tp_fiyat)}` | 🛑 *SL:*"
                    f" `{fiyat_formatla(sl_fiyat)}`",
                    parse_mode="Markdown",
                )
        except Exception as e:
          print(f"Takip/Demo hatası ({sembol}): {e}")

      time.sleep(0.5)

    time.sleep(60)


@bot.message_handler(commands=["start", "help", "yardim"])
def yardim_gonder(message):
  bekleyenleri_temizle(message.chat.id)
  mesaj = (
      "🤖 *DEMİRLEE KRİPTO BOT*\n"
      "━━━━━━━━━━━━━━━━━━\n"
      "🔔 *Canlı Kırılma Takibi:*\n"
      "`/takip ac` | `/takip kapat`\n"
      "`/takip 5` → 5 dk'da bir tara\n"
      "`/takip 15` → 15 dk'da bir tara\n\n"
      "🧪 *Demo Otomatik Al-Sat:*\n"
      "`/demo ac` | `/demo kapat` | `/demo durum`\n"
      "`/demo_ayar 5 2 100 35` → (TP%, SL%, Tutar$, RSI)\n\n"
      "📊 *Analiz & Liste:*\n"
      "`/analiz` | `/tara` | `/liste` | `/ekle` | `/cikar`\n"
      "`/risk 1000 2 100 95`"
  )
  bot.send_message(message.chat.id, mesaj, parse_mode="Markdown")


@bot.message_handler(commands=["takip"])
def takip_komut(message):
  global takip_aktif, takip_dakika, son_takip_zamani
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.lower().split()
  if len(parcalar) < 2:
    durum = "🟢 AÇIK" if takip_aktif else "🔴 KAPALI"
    bot.send_message(
        message.chat.id,
        f"🔔 *Canlı Kırılma Takibi:* {durum}\n⏱️ *Sıklık:* Her"
        f" `{takip_dakika}` dakikada bir\n\nKomutlar: `/takip ac`, `/takip"
        " kapat`, `/takip 5`, `/takip 15`",
        parse_mode="Markdown",
    )
    return

  alt = parcalar[1]
  if alt == "ac":
    takip_aktif = True
    son_takip_zamani = 0
    bot.send_message(
        message.chat.id,
        f"🟢 *Canlı Kırılma Takibi AÇILDI* (her `{takip_dakika}` dk'da bir).",
        parse_mode="Markdown",
    )
  elif alt == "kapat":
    takip_aktif = False
    bot.send_message(
        message.chat.id,
        "🔴 *Canlı Kırılma Takibi KAPATILDI.*",
        parse_mode="Markdown",
    )
  elif alt.isdigit() and int(alt) in (5, 15):
    takip_dakika = int(alt)
    takip_aktif = True
    son_takip_zamani = 0
    bot.send_message(
        message.chat.id,
        f"✅ Canlı takip sıklığı *{takip_dakika} dakikada bir* olarak ayarlandı"
        " ve aktif edildi.",
        parse_mode="Markdown",
    )
  else:
    bot.send_message(
        message.chat.id,
        "Kullanım: `/takip ac`, `/takip kapat`, `/takip 5` veya `/takip 15`",
        parse_mode="Markdown",
    )


@bot.message_handler(commands=["demo"])
def demo_komut(message):
  global demo_aktif, demo_kasa, demo_toplam_komisyon
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.lower().split()
  if len(parcalar) < 2 or parcalar[1] == "durum":
    bot.send_message(
        message.chat.id, demo_rapor_olustur(), parse_mode="Markdown"
    )
    return
  alt = parcalar[1]
  if alt == "ac":
    with demo_lock:
      demo_aktif = True
    bot.send_message(
        message.chat.id,
        "🟢 *Demo Otomatik Al-Sat AÇILDI!*",
        parse_mode="Markdown",
    )
  elif alt == "kapat":
    with demo_lock:
      demo_aktif = False
    bot.send_message(
        message.chat.id,
        "🔴 *Demo Otomatik Al-Sat KAPATILDI.*",
        parse_mode="Markdown",
    )
  elif alt == "sifirla":
    with demo_lock:
      demo_kasa = demo_baslangic
      demo_pozisyonlar.clear()
      demo_gecmis.clear()
      demo_toplam_komisyon = 0.0
    bot.send_message(
        message.chat.id,
        f"🔄 Demo kasa `${demo_baslangic:,.2f}` olarak sıfırlandı.",
        parse_mode="Markdown",
    )


@bot.message_handler(commands=["demo_ayar"])
def demo_ayar_komut(message):
  global demo_tp_yuzde, demo_sl_yuzde, demo_islem_tutari, demo_rsi_alim
  bekleyenleri_temizle(message.chat.id)
  sayilar = re.findall(r"\d+(?:[.,]\d+)?", message.text)
  if len(sayilar) < 4:
    bot.reply_to(
        message, "⚙️ *Kullanım:* `/demo_ayar 5 2 100 35`", parse_mode="Markdown"
    )
    return
  tp, sl, tutar, rsi_sinir = [float(s.replace(",", ".")) for s in sayilar[:4]]
  with demo_lock:
    demo_tp_yuzde, demo_sl_yuzde, demo_islem_tutari, demo_rsi_alim = (
        tp,
        sl,
        tutar,
        rsi_sinir,
    )
  bot.send_message(
      message.chat.id,
      f"✅ *Demo Ayarları:* TP `+%{tp:g}` | SL `-%{sl:g}` | Tutar `${tutar:g}`"
      f" | RSI `< {rsi_sinir:g}`",
      parse_mode="Markdown",
  )


@bot.message_handler(commands=["liste"])
def liste_goster(message):
  bekleyenleri_temizle(message.chat.id)
  with liste_lock:
    if not tarama_listesi:
      bot.send_message(
          message.chat.id,
          "📭 Listen boş. `/ekle` ile coin ekle.",
          parse_mode="Markdown",
      )
      return
    isimler = [f"`{s.replace('USDT', '')}`" for s in tarama_listesi]
  bot.send_message(
      message.chat.id,
      f"📋 *Tarama Listen ({len(isimler)} coin):*\n" + ", ".join(isimler),
      parse_mode="Markdown",
  )


@bot.message_handler(commands=["ekle"])
def liste_ekle(message):
  chat_id = message.chat.id
  bekleyenleri_temizle(chat_id)
  parcalar = message.text.split()[1:]
  if not parcalar:
    ekle_bekleyenler.add(chat_id)
    bot.send_message(
        chat_id,
        "✍️ Eklemek istediğin coinin adını yaz (örnek: `avax` veya `link"
        " sui`):",
        parse_mode="Markdown",
    )
    return
  listeye_coin_ekle(chat_id, parcalar)


@bot.message_handler(commands=["cikar", "sil"])
def liste_cikar(message):
  chat_id = message.chat.id
  bekleyenleri_temizle(chat_id)
  parcalar = message.text.split()[1:]
  if not parcalar:
    cikar_bekleyenler.add(chat_id)
    bot.send_message(
        chat_id,
        "✍️ Çıkarmak istediğin coinin adını yaz:",
        parse_mode="Markdown",
    )
    return
  listeden_coin_cikar(chat_id, parcalar)


@bot.message_handler(commands=["tara", "tarama", "pump"])
def tara_komut(message):
  bekleyenleri_temizle(message.chat.id)
  with liste_lock:
    aktif_liste = list(tarama_listesi)
  if not aktif_liste:
    bot.send_message(
        message.chat.id,
        "📭 Listen boş. Önce `/ekle` ile coin ekle.",
        parse_mode="Markdown",
    )
    return
  bot.reply_to(message, "🔎 Seçili coinlerin taranıyor...")
  satirlar = ["📡 *SEÇİLİ LİSTE PUMP/DUMP TARAMASI*", "━━━━━━━━━━━━━━━━━━"]
  for sembol in aktif_liste:
    try:
      _, deg_5, deg_15 = pump_dump_kontrol(sembol)
      ikon = "🚀" if deg_15 >= 3 else ("💥" if deg_15 <= -3 else "▫️")
      satirlar.append(
          f"{ikon} `{sembol.replace('USDT', ''):<5}` | 5dk: `%{deg_5:+.2f}` |"
          f" 15dk: `%{deg_15:+.2f}`"
      )
    except Exception:
      satirlar.append(f"❌ `{sembol.replace('USDT', '')}` veri alınamadı")
  bot.send_message(message.chat.id, "\n".join(satirlar), parse_mode="Markdown")


@bot.message_handler(commands=["risk", "pozisyon"])
def risk_komut(message):
  bekleyenleri_temizle(message.chat.id)
  degerler = dogal_risk_coz(message.text)
  if degerler:
    bot.send_message(
        message.chat.id,
        pozisyon_hesapla_mesaj(*degerler),
        parse_mode="Markdown",
    )
  else:
    bot.reply_to(
        message, "🧮 *Kullanım:* `/risk 1000 2 100 95`", parse_mode="Markdown"
    )


@bot.message_handler(commands=["btc"])
def btc_gonder(message):
  bekleyenleri_temizle(message.chat.id)
  bot.reply_to(message, "⏳ BTC verisi Binance'ten çekiliyor...")
  bot.send_message(
      message.chat.id, coin_analiz_getir("BTCUSDT"), parse_mode="Markdown"
  )


@bot.message_handler(commands=["analiz"])
def analiz_gonder(message):
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.split()
  if len(parcalar) >= 2:
    sembol = sembol_duzenle(parcalar[1])
    bot.reply_to(
        message,
        f"⏳ {sembol.replace('USDT', '')} verisi Binance'ten çekiliyor...",
    )
    bot.send_message(
        message.chat.id, coin_analiz_getir(sembol), parse_mode="Markdown"
    )
  else:
    bot.send_message(
        message.chat.id,
        "🔎 *Hangi coini analiz edeyim?*",
        parse_mode="Markdown",
        reply_markup=coin_secim_butonlari(),
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("coin_"))
def coin_buton_islem(call):
  secim = call.data.replace("coin_", "")
  chat_id = call.message.chat.id
  bot.answer_callback_query(call.id)
  if secim == "OZEL":
    bekleyenleri_temizle(chat_id)
    coin_bekleyenler.add(chat_id)
    bot.send_message(
        chat_id,
        "✍️ Analiz etmek istediğin coinin kodunu yaz:",
        parse_mode="Markdown",
    )
  else:
    bekleyenleri_temizle(chat_id)
    bot.send_message(
        chat_id, f"⏳ {secim} verisi Binance'ten çekiliyor..."
    )
    bot.send_message(
        chat_id,
        coin_analiz_getir(sembol_duzenle(secim)),
        parse_mode="Markdown",
    )


@bot.message_handler(func=lambda m: True)
def genel_cevap(message):
  if not message.text:
    return
  chat_id = message.chat.id
  metin = message.text.strip()
  if chat_id in ekle_bekleyenler:
    ekle_bekleyenler.discard(chat_id)
    listeye_coin_ekle(chat_id, metin.replace(",", " ").split())
    return
  if chat_id in cikar_bekleyenler:
    cikar_bekleyenler.discard(chat_id)
    listeden_coin_cikar(chat_id, metin.replace(",", " ").split())
    return
  if chat_id in coin_bekleyenler:
    coin_bekleyenler.discard(chat_id)
    sembol = sembol_duzenle(metin.split()[0])
    bot.reply_to(
        message,
        f"⏳ {sembol.replace('USDT', '')} verisi Binance'ten çekiliyor...",
    )
    bot.send_message(chat_id, coin_analiz_getir(sembol), parse_mode="Markdown")
    return
  alt_metin = metin.lower()
  if "kasa" in alt_metin and "stop" in alt_metin:
    degerler = dogal_risk_coz(metin)
    if degerler:
      bot.send_message(
          chat_id, pozisyon_hesapla_mesaj(*degerler), parse_mode="Markdown"
      )
      return
  if "btc" in alt_metin or "analiz" in alt_metin:
    analiz_gonder(message)
  else:
    bot.send_message(
        chat_id,
        "Takip: `/takip` | Demo: `/demo` | Analiz: `/analiz` | Tarama:"
        " `/tara` | Liste: `/liste`",
        parse_mode="Markdown",
    )


def botu_calistir():
  bot.infinity_polling(skip_pending=True)


if __name__ == "__main__":
  threading.Thread(target=otomatik_tarayici_dongusu, daemon=True).start()
  threading.Thread(target=botu_calistir, daemon=True).start()
  port = int(os.environ.get("PORT", 10000))
  app.run(host="0.0.0.0", port=port)
