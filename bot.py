import os
import threading
import time
from flask import Flask
import requests
import telebot
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup

TOKEN = os.environ.get(
    "TOKEN", "9167674098:AAHmzWHQOp9ABaQHq0Hhldj3_nKy_DPNrvs"
)
SENIN_CHAT_ID = 1580643378  # Otomatik alarmlar sadece sana gider

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

son_al_alarmi = 0
son_sat_alarmi = 0

# Özel fiyat alarmları listesi
ozel_alarmlar = []
alarm_lock = threading.Lock()

# "Başka Coin Yaz" butonuna basan kullanıcıları takip eder
coin_bekleyenler = set()

BINANCE_ENDPOINTS = [
    "https://api.binance.com",
    "https://api.binance.us",
]


@app.route("/")
def home():
  return "Demirlee Kripto Bot 7/24 Aktif (Binance Çoklu Coin + Menü Butonlu)!"


def binance_get(path):
  son_hata = None
  for base_url in BINANCE_ENDPOINTS:
    try:
      r = requests.get(f"{base_url}{path}", timeout=10)
      if r.status_code == 200:
        return r.json(), base_url
    except Exception as e:
      son_hata = e
  raise Exception(f"Binance bağlantı hatası veya geçersiz coin: {son_hata}")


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

  klines, _ = binance_get(
      f"/api/v3/klines?symbol={sembol}&interval=15m&limit=50"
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

  # Hacim Kontrolü
  son_hacim = hacimler[-1]
  ort_hacim = (
      sum(hacimler[-21:-1]) / 20
      if len(hacimler) >= 21
      else sum(hacimler) / len(hacimler)
  )
  hacim_orani = ((son_hacim / ort_hacim) - 1) * 100 if ort_hacim > 0 else 0

  borsa_adi = "Binance Global" if "binance.com" in kaynak else "Binance US"

  return fiyat, degisim, yuksek, dusuk, rsi, sma20, hacim_orani, borsa_adi


def coin_analiz_getir(sembol="BTCUSDT"):
  try:
    (
        fiyat,
        degisim,
        yuk
