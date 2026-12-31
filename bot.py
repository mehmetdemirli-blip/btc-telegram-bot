import base64
from collections import Counter
from datetime import datetime, timezone
from html import unescape
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from zoneinfo import ZoneInfo
from flask import Flask
import requests
import telebot
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup

TOKEN = os.environ.get("TOKEN", "").strip()
if not TOKEN:
  raise RuntimeError("TOKEN ortam değişkeni tanımlı değil.")

SENIN_CHAT_ID = 1580643378

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

_ham_gonder = bot.send_message


def _guvenli_gonder(chat_id, text, **kw):
  """Markdown ayrıştırılamazsa mesajı düz metin olarak tekrar gönderir."""
  try:
    return _ham_gonder(chat_id, text, **kw)
  except Exception as e:
    if not kw.get("parse_mode") or "can't parse entities" not in str(e):
      raise
    kw.pop("parse_mode")
    return _ham_gonder(chat_id, text, **kw)


bot.send_message = _guvenli_gonder

coin_bekleyenler = set()
ekle_bekleyenler = set()
cikar_bekleyenler = set()
liste_lock = threading.Lock()
gozlem_lock = threading.Lock()
alarm_lock = threading.Lock()
uyari_lock = threading.Lock()
haber_lock = threading.Lock()
karakutu_lock = threading.Lock()

tarama_listesi = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
son_pump_uyari = {}
son_kirilma_uyari = {}
son_sikisma_uyari = {}
TARAMA_BEKLEME_SN = 1800  # Aynı coin için 30 dk bekleme
SIKISMA_BEKLEME_SN = 7200  # Sıkışma alarmı için 120 dk spam koruması

# ==========================================
# SANAL SİMÜLASYON PARAMETRELERİ (GERÇEK İŞLEM YOK)
# ==========================================
DEMO_ASKIDA = True
SANAL_KOMISYON_PCT = 0.10  # Giriş+çıkış tahmini komisyon/kayma
SANAL_TP_PCT = 1.50
SANAL_SL_PCT = 1.00
GOZLEM_SURE_SN = 1800  # Sanal işlem 30 dk izlenir

# ==========================================
# NORMAL REJİM FİLTRE EŞİKLERİ
# ==========================================
TEMEL_HACIM_LIMIT = 50.0
NORMAL_HACIM_LIMIT = 65.0
NORMAL_CEZA_LIMIT = 0.25

# ==========================================
# STOP AVI / LİKİDİTE SÜPÜRME ŞÜPHESİ EŞİKLERİ
# ==========================================
STOP_AVI_FITIL_PCT = 0.80      # Fitil / geri dönüş eşiği (%)
STOP_AVI_HACIM_ESIGI = 40.0    # İğne anında hacim sıçraması (%)
RECLAIM_ESIK_PCT = 0.35        # Stop avı sonrası geri toplanma eşiği (%)

# ==========================================
# SANAL VADELİ (FUTURES) LONG/SHORT KİLİTLERİ
# ==========================================
FUTURES_CANLI_AKTIF = False     # Gerçek vadeli emir kesinlikle kapalı
SANAL_FUNDING_PCT = 0.01        # 30 dk pencere için temsili fonlama payı
ARDISIK_STOP_LIMIT = 2          # Aynı paritede soğuma başlatan ardışık STOP
COOLDOWN_SN = 3600              # Soğuma süresi (60 dk)
RECLAIM_YENIDEN_GIRIS_PCT = 0.50

vadeli_stop_sayaci = {}         # sembol -> ardışık STOP sayısı
vadeli_cooldown_bitis = {}      # sembol -> cooldown bitiş ts

# ==========================================
# KARA KUTU (POST-MORTEM) & BTC GÖLGE DOSYALARI
# ==========================================
KARAKUTU_DOSYASI = Path("stop_karakutu_v2.json")
BTC_SIKISMA_LOG_DOSYASI = Path("btc_sikisma_golge.json")
CEZA_DOSYASI = Path("hata_ceza_hafiza.json")
YEDEK_ESIK_ALT = 280
YEDEK_ESIK_UST = 299


# ==========================================
# ÇOKLU ALARM ALICILARI
# ==========================================
def _alarm_idler_yukle():
  idler = {SENIN_CHAT_ID}
  raw = os.environ.get("ALARM_CHAT_IDS", "").strip()
  if raw:
    for parca in raw.replace(";", ",").split(","):
      p = parca.strip()
      if p.lstrip("-").isdigit():
        idler.add(int(p))
  return idler


ALARM_CHAT_IDLER = _alarm_idler_yukle()
IZINLI_IDLER = frozenset(ALARM_CHAT_IDLER)


def alarm_gonder(metin, parse_mode="Markdown"):
  with alarm_lock:
    hedefler = list(ALARM_CHAT_IDLER)
  for cid in hedefler:
    try:
      bot.send_message(cid, metin, parse_mode=parse_mode)
    except Exception as e:
      print(f"Alarm gönderim hatası ({cid}): {e}")


def md_temizle(metin):
  """Dış kaynaklı metindeki Markdown karakterlerini temizler."""
  return re.sub(r"[_*`\[]", " ", metin)


# ==========================================
# CANLI KIRILMA & PİYASA GÖZLEM AYARLARI
# ==========================================
takip_aktif = True
takip_dakika = 5  # 5 veya 15 dk (/takip 5 veya /takip 15)
son_takip_zamani = 0.0

gozlem_aktif = True
MAX_GOZLEM_KAYIT = 300

# ==========================================
# MAKRO / ZAMAN FİLTRESİ (FED & PAZAR-PAZARTESİ)
# ==========================================
TR_TZ = ZoneInfo("Europe/Istanbul")
fed_alarm_bitis_ts = 0.0

# ==========================================
# NINJA NEWS HABER OKUYUCU
# ==========================================
NINJA_URL = "https://t.me/s/ninjanewstr"
HABER_KONTROL_SN = 120
son_haber_kontrol = 0.0
gorulen_post_idler = set()
ilk_haber_taramasi = True

MAKRO_KELIMELER = (
    "fed",
    "fomc",
    "powell",
    "faiz",
    "rate",
    "cpi",
    "enflasyon",
    "inflation",
    "pce",
    "nfp",
    "tarım dışı",
    "tutanak",
    "makro",
)

# ==========================================
# KALICI HAFIZA (GITHUB) & ÖĞRENME STATE
# ==========================================
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPO", "").strip()
GITHUB_LOG_PATH = os.environ.get("GITHUB_LOG_PATH", "gozlem_hafiza_v2.json").strip()

SELF_PING_URL = os.environ.get(
    "SELF_PING_URL", "https://btc-telegram-bot-zo5b.onrender.com"
).strip()
SELF_PING_DK = int(os.environ.get("SELF_PING_DK", "20"))

hafiza_state = {
    "kayitlar": [],
    "gorulen_idler": [],
    "rejim_agirlik": {
        "NORMAL": {"onay": 0, "fakeout": 0, "ceza": 0.0},
        "BTC_ZAYIF": {"onay": 0, "fakeout": 0, "ceza": 0.0},
        "FED_PENCERESI": {"onay": 0, "fakeout": 0, "ceza": 0.0},
        "PAZAR_PAZARTESI_22_09_TR": {"onay": 0, "fakeout": 0, "ceza": 0.0},
    },
    "sanal_ozet": {
        "islem": 0,
        "tp": 0,
        "stop": 0,
        "zaman": 0,
        "net_pnl_pct": 0.0,
        "tp_stop_pnl_pct": 0.0,
        "zaman_pnl_pct": 0.0,
        "zaman_ort_pct": 0.0,
    },
    "uyari_zamanlari": {
        "pump": {},
        "kirilma": {},
        "sikisma": {},
    },
    "son_sha": None,
    "son_kayit_ts": 0.0,
}

BINANCE_ENDPOINTS = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
]


# ==========================================
# YEREL JSON YARDIMCILARI (KARA KUTU & GÖLGE)
# ==========================================
def _yerel_json_yukle(dosya: Path, varsayilan):
  if not dosya.exists():
    return varsayilan
  try:
    return json.loads(dosya.read_text(encoding="utf-8"))
  except Exception:
    return varsayilan


def _yerel_json_kaydet(dosya: Path, veri) -> None:
  try:
    dosya.write_text(
        json.dumps(veri, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
  except Exception as e:
    print(f"Yerel JSON yazma hatası ({dosya}): {e}")


def _hata_anahtari(sembol: str, yon: str, seans: str, dusuk_hacim: bool) -> str:
  return f"{sembol.upper()}|{yon.upper()}|{seans}|low_vol={int(dusuk_hacim)}"


def stop_karakutu_kaydet(kayit_dict, net_pnl_pct):
  with karakutu_lock:
    sembol = str(kayit_dict.get("sembol", "")).upper()
    yon = str(kayit_dict.get("yon", "")).upper()
    seans = str(kayit_dict.get("seans") or seans_adi_tsi(kayit_dict.get("ts")))
    hacim = kayit_dict.get("hacim_orani")
    dusuk_hacim = isinstance(hacim, (int, float)) and hacim < 1.2

    mfe = float(kayit_dict.get("mfe_pct") or 0.0)
    ters_yon_donusu = bool(mfe >= 0.80)

    kayit = {
        "zaman_utc": datetime.now(timezone.utc).isoformat(),
        "sembol": sembol,
        "yon": yon,
        "rejim": kayit_dict.get("rejim", "NORMAL"),
        "seans": seans,
        "pnl_net_pct": round(float(net_pnl_pct), 3),
        "hacim_orani": hacim,
        "rsi": kayit_dict.get("rsi"),
        "bb_genislik": kayit_dict.get("bb_genislik"),
        "mfe_pct": mfe,
        "mae_pct": kayit_dict.get("mae_pct"),
        "alarm_susturuldu": bool(kayit_dict.get("alarm_susturuldu")),
        "ters_yon_donusu": ters_yon_donusu,
    }
    gecmis = _yerel_json_yukle(KARAKUTU_DOSYASI, [])
    gecmis.append(kayit)
    _yerel_json_kaydet(KARAKUTU_DOSYASI, gecmis[-500:])

    cezalar = _yerel_json_yukle(CEZA_DOSYASI, {})
    anahtar = _hata_anahtari(sembol, yon, seans, dusuk_hacim)
    cezalar[anahtar] = min(10, int(cezalar.get(anahtar, 0)) + 1)
    _yerel_json_kaydet(CEZA_DOSYASI, cezalar)


def kombinasyon_ceza_puani(sembol, yon, seans, hacim_orani):
  with karakutu_lock:
    cezalar = _yerel_json_yukle(CEZA_DOSYASI, {})
  dusuk_hacim = isinstance(hacim_orani, (int, float)) and hacim_orani < 1.2
  anahtar = _hata_anahtari(str(sembol), str(yon), str(seans), dusuk_hacim)
  return int(cezalar.get(anahtar, 0)) * 0.05


def btc_sikisma_golge_kontrol(
    sembol, fiyat, degisim_24s_pct, hacim_orani, bb_genislik, kapanislar, simdi, susturulmus_mu=False
):
  if sembol.upper() != "BTCUSDT" or len(kapanislar) < 25:
    return
  ma7 = sum(kapanislar[-7:]) / 7.0
  ma25 = sum(kapanislar[-25:]) / 25.0
  trend_yukari = ma7 > ma25
  if not (degisim_24s_pct >= 4.0 and hacim_orani >= 50.0 and bb_genislik <= 8.0 and trend_yukari):
    return

  with uyari_lock:
    son_golge = son_sikisma_uyari.get("BTCUSDT_GOLGE", 0.0)
    if simdi - son_golge < SIKISMA_BEKLEME_SN:
      return
    son_sikisma_uyari["BTCUSDT_GOLGE"] = simdi

  kayit = {
      "zaman_utc": datetime.now(timezone.utc).isoformat(),
      "sembol": "BTCUSDT",
      "fiyat": fiyat,
      "degisim_24s_pct": round(float(degisim_24s_pct), 2),
      "hacim_orani": round(float(hacim_orani), 2),
      "bb_genislik": round(float(bb_genislik), 3),
      "ma7": round(ma7, 2),
      "ma25": round(ma25, 2),
      "susturulmus_mu": bool(susturulmus_mu),
  }
  with karakutu_lock:
    gecmis = _yerel_json_yukle(BTC_SIKISMA_LOG_DOSYASI, [])
    gecmis.append(kayit)
    _yerel_json_kaydet(BTC_SIKISMA_LOG_DOSYASI, gecmis[-500:])


def hata_ozeti_raporu(son_n=50):
  with karakutu_lock:
    gecmis = _yerel_json_yukle(KARAKUTU_DOSYASI, [])[-son_n:]
    cezalar = _yerel_json_yukle(CEZA_DOSYASI, {})
    golgeler = _yerel_json_yukle(BTC_SIKISMA_LOG_DOSYASI, [])

  if not gecmis:
    return (
        "🖤 *STOP KARA KUTU ÖZETİ*\n"
        "• Henüz kayıtlı `STOP` yok.\n"
        f"• BTC Gölge Kırılım Logu: `{len(golgeler)}` kayıt"
    )

  yon_say = Counter(x.get("yon", "?") for x in gecmis)
  seans_say = Counter(x.get("seans", "?") for x in gecmis)
  donus_say = sum(1 for x in gecmis if x.get("ters_yon_donusu"))
  hacimler = [
      float(x["hacim_orani"])
      for x in gecmis
      if isinstance(x.get("hacim_orani"), (int, float))
  ]
  ort_hacim = f"%{sum(hacimler)/len(hacimler):+.1f}" if hacimler else "-"
  en_yuksek = sorted(cezalar.items(), key=lambda kv: kv[1], reverse=True)[:3]
  ceza_satir = "\n".join(f"  - `{k}`: `{v}`" for k, v in en_yuksek) if en_yuksek else "  - yok"

  return (
      f"🖤 *STOP KARA KUTU ÖZETİ (Son {len(gecmis)})*\n"
      "━━━━━━━━━━━━━━━━━━\n"
      f"• Yön: `{dict(yon_say)}`\n"
      f"• Seans: `{dict(seans_say)}`\n"
      f"• Ort. Hacim Oranı: `{ort_hacim}`\n"
      f"• Stop Sonrası Ters Dönüş: `{donus_say}`\n"
      f"• BTC Gölge Kırılım Logu: `{len(golgeler)}` kayıt\n"
      f"• Tekrarlayan Hata Sayaçları:\n{ceza_satir}"
  )


@app.route("/")
def home():
  return "Demirlee Gözlem + Öğrenen Bot 7/24 Aktif (Demo Askıda)"


def binance_get(path):
  son_hata = None
  for base_url in BINANCE_ENDPOINTS:
    try:
      r = requests.get(f"{base_url}{path}", timeout=10)
      if r.status_code == 200:
        return r.json(), base_url
      son_hata = f"HTTP {r.status_code}"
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


def pazar_pazartesi_penceresinde_mi(simdi_ts):
  dt = datetime.fromtimestamp(simdi_ts, tz=TR_TZ)
  wd = dt.weekday()
  saat = dt.hour + dt.minute / 60.0
  return (wd == 6 and saat >= 22.0) or (wd == 0 and saat < 9.0)


def makro_alarm_etiketi(simdi_ts):
  bayraklar = []
  if simdi_ts < fed_alarm_bitis_ts:
    kalan_dk = max(1, int((fed_alarm_bitis_ts - simdi_ts) / 60))
    bayraklar.append(f"FED_PENCERESI ({kalan_dk}dk)")
  if pazar_pazartesi_penceresinde_mi(simdi_ts):
    bayraklar.append("PAZAR_PAZARTESI_22_09_TR")
  return bayraklar


def rejim_anahtari_bul(btc_hacim, bayraklar):
  if any("FED_PENCERESI" in b for b in bayraklar):
    return "FED_PENCERESI"
  if "PAZAR_PAZARTESI_22_09_TR" in bayraklar:
    return "PAZAR_PAZARTESI_22_09_TR"
  if btc_hacim is not None and btc_hacim < 0:
    return "BTC_ZAYIF"
  return "NORMAL"


def seans_adi_tsi(ts):
  if not ts:
    return "DIGER"
  saat = datetime.fromtimestamp(float(ts), tz=TR_TZ).hour
  if 3 <= saat < 11:
    return "ASYA"
  if 11 <= saat < 16:
    return "AVRUPA"
  if 16 <= saat < 23:
    return "ABD"
  return "DIGER"


def seans_ozeti_olustur(kayitlar):
  seanslar = {
      ad: {"onay": 0, "fakeout": 0, "zaman": 0, "stop_avi": 0, "stop_avi_onay": 0}
      for ad in ("ASYA", "AVRUPA", "ABD", "DIGER")
  }
  for k in kayitlar or []:
    d = seanslar[seans_adi_tsi(k.get("ts"))]
    et = k.get("etiket_30m")
    if et == "ONAY":
      d["onay"] += 1
    elif et == "FAKEOUT":
      d["fakeout"] += 1
    if str(k.get("sanal_sonuc", "")).upper() == "ZAMAN":
      d["zaman"] += 1
    if k.get("stop_avi_suphesi"):
      d["stop_avi"] += 1
      if et == "ONAY":
        d["stop_avi_onay"] += 1
  return seanslar


def sinyal_gecerli_mi(rejim, hacim_orani, rsi=None, ceza_puani=0.0, yon=None):
  hacim_orani = float(hacim_orani or 0.0)
  ceza_puani = float(ceza_puani or 0.0)

  if hacim_orani < TEMEL_HACIM_LIMIT:
    return False

  if str(rejim).upper() == "NORMAL":
    if ceza_puani >= NORMAL_CEZA_LIMIT:
      return False
    if hacim_orani < NORMAL_HACIM_LIMIT:
      return False
    if rsi is not None and yon:
      yon_u = str(yon).upper()
      rsi_f = float(rsi)
      if yon_u in ("LONG", "YUKARI") and not (52.0 <= rsi_f <= 72.0):
        return False
      if yon_u in ("SHORT", "ASAGI") and not (28.0 <= rsi_f <= 48.0):
        return False

  return True


def stop_avi_suphesi_kontrol(sembol, fiyat, bb_alt, sma20, hacim_orani):
  if not bb_alt or bb_alt <= 0 or fiyat <= 0:
    return False, 0.0

  alt_sapma_pct = ((bb_alt - fiyat) / bb_alt) * 100.0
  sma_mesafe_pct = abs((fiyat - sma20) / sma20) * 100.0 if sma20 > 0 else 0.0

  if fiyat <= bb_alt * 1.002 and hacim_orani >= STOP_AVI_HACIM_ESIGI:
    skor = round(min(1.0, (hacim_orani / 100.0) + max(0.0, alt_sapma_pct) * 0.25), 3)
    if sma_mesafe_pct <= max(4.0, STOP_AVI_FITIL_PCT * 5.0):
      return True, skor
  return False, 0.0


def yonlu_sapma_pct(yon, giris, fiyat):
  if not giris or giris <= 0 or not fiyat or fiyat <= 0:
    return None
  if str(yon).upper() == "YUKARI":
    return ((fiyat - giris) / giris) * 100.0
  return ((giris - fiyat) / giris) * 100.0


def vadeli_cooldown_aktif_mi(sembol, simdi):
  with uyari_lock:
    bitis = vadeli_cooldown_bitis.get(sembol, 0.0)
    return simdi < bitis, max(0, int((bitis - simdi) / 60))


def vadeli_sonuc_isle(sembol, sonuc, simdi):
  sonuc_u = str(sonuc).upper()
  with uyari_lock:
    if sonuc_u in ("STOP", "SL"):
      sayac = vadeli_stop_sayaci.get(sembol, 0) + 1
      vadeli_stop_sayaci[sembol] = sayac
      if sayac >= ARDISIK_STOP_LIMIT:
        vadeli_cooldown_bitis[sembol] = simdi + COOLDOWN_SN
        vadeli_stop_sayaci[sembol] = 0
    elif sonuc_u == "TP":
      vadeli_stop_sayaci[sembol] = 0


def kaydi_degerlendir(k, mumlar, simdi):
  """1 dk mumlarıyla MFE/MAE, TP/STOP, reclaim ve 30 dk etiketini işler."""
  if k.get("etiket_30m") is not None:
    return False

  giris = float(k.get("fiyat") or 0.0)
  yon = str(k.get("yon") or "YUKARI").upper()
  ts = float(k.get("ts") or simdi)
  bitis = ts + GOZLEM_SURE_SN
  mumlar = [m for m in mumlar if len(m) >= 5 and (m[0] / 1000.0) < bitis]
  if giris <= 0 or not mumlar:
    return False

  mfe = float(k.get("mfe_pct") or 0.0)
  mae = float(k.get("mae_pct") or 0.0)

  for m in mumlar:
    yuksek, dusuk, kapanis = float(m[2]), float(m[3]), float(m[4])
    lehte = yonlu_sapma_pct(yon, giris, yuksek if yon == "YUKARI" else dusuk)
    aleyhte = yonlu_sapma_pct(yon, giris, dusuk if yon == "YUKARI" else yuksek)
    if lehte is not None:
      mfe = max(mfe, lehte)
    if aleyhte is not None:
      mae = min(mae, aleyhte)

    if "sanal_sonuc" not in k and aleyhte is not None and lehte is not None:
      if aleyhte <= -SANAL_SL_PCT:
        sanal_pozisyon_kapat(k, "STOP", -SANAL_SL_PCT)
        vadeli_sonuc_isle(k.get("sembol", ""), "STOP", time.time())
      elif lehte >= SANAL_TP_PCT:
        sanal_pozisyon_kapat(k, "TP", SANAL_TP_PCT)
        vadeli_sonuc_isle(k.get("sembol", ""), "TP", time.time())

    if k.get("stop_avi_suphesi") and k.get("reclaim_durum") is None:
      donus_pct = ((kapanis - giris) / giris) * 100.0
      if donus_pct >= RECLAIM_ESIK_PCT:
        k["reclaim_pct"] = round(donus_pct, 3)
        k["reclaim_ts"] = m[0] / 1000.0
        k["reclaim_durum"] = "GERI_TOPLANDI"
        if donus_pct >= RECLAIM_YENIDEN_GIRIS_PCT:
          k["reclaim_yeniden_giris_adayi"] = True

  k["mfe_pct"] = round(mfe, 3)
  k["mae_pct"] = round(mae, 3)

  if simdi >= bitis + 60:
    son_kapanis = float(mumlar[-1][4])
    yonlu = yonlu_sapma_pct(yon, giris, son_kapanis)
    if yonlu is not None:
      k["etiket_30m"] = "ONAY" if yonlu >= 0.5 else "FAKEOUT"
      if "sanal_sonuc" not in k:
        sanal_pozisyon_kapat(k, "ZAMAN", yonlu)
    if k.get("stop_avi_suphesi") and k.get("reclaim_durum") is None:
      k["reclaim_pct"] = round(((son_kapanis - giris) / giris) * 100.0, 3)
      k["reclaim_durum"] = "KALICI_KIRILIM"

  return True


def acik_gozlemleri_guncelle(simdi):
  with gozlem_lock:
    aciklar = [k for k in hafiza_state["kayitlar"] if k.get("etiket_30m") is None]

  veriler = []
  for k in aciklar:
    try:
      baslangic = int(float(k["ts"]) * 1000)
      mumlar, _ = binance_get(
          f"/api/v3/klines?symbol={k['sembol']}&interval=1m"
          f"&startTime={baslangic}&limit=31"
      )
      veriler.append((k, mumlar))
    except Exception as e:
      print(f"Gözlem güncelleme hatası ({k.get('sembol')}): {e}")

  with gozlem_lock:
    degisti = False
    for k, mumlar in veriler:
      degisti = kaydi_degerlendir(k, mumlar, simdi) or degisti
    if degisti:
      ogrenme_agirliklarini_guncelle()
      sanal_ozeti_guncelle()


def ogrenme_agirliklarini_guncelle():
  agirlik = hafiza_state["rejim_agirlik"]
  for k in agirlik:
    agirlik[k]["onay"] = 0
    agirlik[k]["fakeout"] = 0
    agirlik[k]["ceza"] = 0.0

  for kayit in hafiza_state["kayitlar"]:
    et = kayit.get("etiket_30m")
    if et not in ("ONAY", "FAKEOUT"):
      continue
    rejim = kayit.get("rejim") or rejim_anahtari_bul(
        kayit.get("btc_hacim"), kayit.get("bayraklar", [])
    )
    agirlik.setdefault(rejim, {"onay": 0, "fakeout": 0, "ceza": 0.0})
    if et == "ONAY":
      agirlik[rejim]["onay"] += 1
    else:
      agirlik[rejim]["fakeout"] += 1

  for rejim, d in agirlik.items():
    toplam = d["onay"] + d["fakeout"]
    if toplam >= 5:
      fake_oran = d["fakeout"] / toplam
      ceza = (fake_oran - 0.5) * 0.8
      d["ceza"] = round(max(-0.25, min(0.50, ceza)), 3)


def sanal_pozisyon_kapat(kayit, sonuc, ham_pct):
  net_pnl = round(ham_pct - SANAL_KOMISYON_PCT - SANAL_FUNDING_PCT, 3)
  kayit["sanal_sonuc"] = sonuc
  kayit["piyasa"] = "FUTURES_SANAL"
  kayit["sanal_pnl_pct"] = net_pnl
  kayit["sanal_cikis_ts"] = time.time()
  if str(sonuc).upper() in ("STOP", "SL"):
    stop_karakutu_kaydet(kayit, net_pnl)


def sanal_ozeti_guncelle():
  kapanan = [k for k in hafiza_state["kayitlar"] if "sanal_pnl_pct" in k]
  tp = stop = zaman = 0
  net_pnl = 0.0
  tp_stop_pnl = 0.0
  zaman_pnl = 0.0

  for k in kapanan:
    pnl = float(k.get("sanal_pnl_pct", 0.0))
    sonuc = str(k.get("sanal_sonuc", "ZAMAN")).upper()
    net_pnl += pnl
    if sonuc == "TP":
      tp += 1
      tp_stop_pnl += pnl
    elif sonuc in ("STOP", "SL"):
      stop += 1
      tp_stop_pnl += pnl
    else:
      zaman += 1
      zaman_pnl += pnl

  zaman_ort = (zaman_pnl / zaman) if zaman else 0.0
  hafiza_state["sanal_ozet"] = {
      "islem": len(kapanan),
      "tp": tp,
      "stop": stop,
      "zaman": zaman,
      "net_pnl_pct": round(net_pnl, 3),
      "tp_stop_pnl_pct": round(tp_stop_pnl, 3),
      "zaman_pnl_pct": round(zaman_pnl, 3),
      "zaman_ort_pct": round(zaman_ort, 3),
  }


def sanal_pnl_raporu():
  with gozlem_lock:
    s = dict(hafiza_state.get("sanal_ozet", {}))
    kayit_sayisi = len(hafiza_state["kayitlar"])
    kapanan = [k for k in hafiza_state["kayitlar"] if "sanal_pnl_pct" in k]
  ayrim = ""
  for ad, susturulmus in (("Alarmlı", False), ("Susturulan", True)):
    grup = [k for k in kapanan if bool(k.get("alarm_susturuldu")) == susturulmus]
    pnl = sum(float(k["sanal_pnl_pct"]) for k in grup)
    tp = sum(1 for k in grup if k.get("sanal_sonuc") == "TP")
    stop = sum(1 for k in grup if k.get("sanal_sonuc") == "STOP")
    ayrim += f"\n• {ad}: `{len(grup)}` işlem | TP `{tp}` / STOP `{stop}` | PnL `%{pnl:+.3f}`"
  for etiket, yon_set in (
      ("Long (YUKARI)", {"YUKARI", "LONG"}),
      ("Short (ASAGI)", {"ASAGI", "SHORT"}),
  ):
    grup = [k for k in kapanan if str(k.get("yon", "")).upper() in yon_set]
    pnl = sum(float(k["sanal_pnl_pct"]) for k in grup)
    tp = sum(1 for k in grup if k.get("sanal_sonuc") == "TP")
    stop = sum(1 for k in grup if k.get("sanal_sonuc") == "STOP")
    ayrim += f"\n• {etiket}: `{len(grup)}` | TP `{tp}` / STOP `{stop}` | PnL `%{pnl:+.3f}`"
  canli_durum = "AÇIK" if (FUTURES_CANLI_AKTIF and not DEMO_ASKIDA) else "ASKIDA"
  yedek_not = (
      "\n⚠️ *280-299 Bandı:* `gozlem_hafiza_v2.json` ve kara kutu yedeğini al!"
      if YEDEK_ESIK_ALT <= kayit_sayisi <= YEDEK_ESIK_UST
      else ""
  )
  return (
      "🧪 *DEMİRLEE SANAL LONG/SHORT RAPORU (KOMİSYON+FONLAMA)*\n"
      "━━━━━━━━━━━━━━━━━━\n"
      f"• Mod: `FUTURES_SANAL` | Canlı Emir: `{canli_durum}`\n"
      f"• Toplam Gözlem: `{kayit_sayisi}` | Kapanan Simülasyon: `{s.get('islem', 0)}`\n"
      f"• TP: `{s.get('tp', 0)}` | STOP: `{s.get('stop', 0)}` | ZAMAN: `{s.get('zaman', 0)}`\n"
      f"• Net Sanal PnL: `%{s.get('net_pnl_pct', 0.0):+.3f}` (Komisyon: `%{SANAL_KOMISYON_PCT:.2f}`, Fonlama: `%{SANAL_FUNDING_PCT:.2f}`)\n"
      f"• TP/STOP PnL: `%{s.get('tp_stop_pnl_pct', 0.0):+.3f}`\n"
      f"• Zaman Çıkışı PnL: `%{s.get('zaman_pnl_pct', 0.0):+.3f}` (Ort: `%{s.get('zaman_ort_pct', 0.0):+.3f}`)"
      + ayrim
      + yedek_not
  )


def _github_guncel_sha_al(headers):
  url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_LOG_PATH}"
  r = requests.get(url, headers=headers, timeout=10)
  if r.status_code == 200:
    return r.json().get("sha")
  return None


def github_hafiza_yukle():
  global ilk_haber_taramasi
  if not (GITHUB_TOKEN and GITHUB_REPO):
    return
  url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_LOG_PATH}"
  headers = {
      "Authorization": f"Bearer {GITHUB_TOKEN}",
      "Accept": "application/vnd.github+json",
  }
  try:
    r = requests.get(url, headers=headers, timeout=10)
    if r.status_code != 200:
      return
    veri = r.json()
    icerik = base64.b64decode(veri["content"]).decode("utf-8")
    parsed = json.loads(icerik)
    with gozlem_lock:
      hafiza_state["kayitlar"] = parsed.get("kayitlar", [])[-MAX_GOZLEM_KAYIT:]
      idler = parsed.get("gorulen_idler", [])[-200:]
      hafiza_state["gorulen_idler"] = idler
      with haber_lock:
        gorulen_post_idler.update(idler)
      if idler:
        ilk_haber_taramasi = False
      if "sanal_ozet" in parsed:
        hafiza_state["sanal_ozet"].update(parsed["sanal_ozet"])
      uz = parsed.get("uyari_zamanlari", {})
      with uyari_lock:
        son_pump_uyari.update(uz.get("pump", {}))
        son_kirilma_uyari.update(uz.get("kirilma", {}))
        son_sikisma_uyari.update(uz.get("sikisma", {}))
      hafiza_state["son_sha"] = veri.get("sha")
      ogrenme_agirliklarini_guncelle()
      sanal_ozeti_guncelle()
  except Exception as e:
    print(f"GitHub hafıza okuma hatası: {e}")


def github_hafiza_kaydet(zorla=False):
  if not (GITHUB_TOKEN and GITHUB_REPO):
    return
  simdi = time.time()
  with haber_lock:
    idler = list(dict.fromkeys(list(gorulen_post_idler)[-200:]))
  with uyari_lock:
    uyari_zamanlari = {
        "pump": dict(son_pump_uyari),
        "kirilma": dict(son_kirilma_uyari),
        "sikisma": dict(son_sikisma_uyari),
    }
  with gozlem_lock:
    if not zorla and (simdi - hafiza_state["son_kayit_ts"] < 900):
      return
    payload = {
        "guncelleme_ts": simdi,
        "kayitlar": hafiza_state["kayitlar"][-MAX_GOZLEM_KAYIT:],
        "gorulen_idler": idler,
        "rejim_agirlik": hafiza_state["rejim_agirlik"],
        "sanal_ozet": hafiza_state.get("sanal_ozet", {}),
        "uyari_zamanlari": uyari_zamanlari,
    }
    icerik = json.dumps(payload, ensure_ascii=False, indent=2)
    sha = hafiza_state.get("son_sha")
    hafiza_state["son_kayit_ts"] = simdi

  url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_LOG_PATH}"
  headers = {
      "Authorization": f"Bearer {GITHUB_TOKEN}",
      "Accept": "application/vnd.github+json",
  }
  encoded = base64.b64encode(icerik.encode("utf-8")).decode("utf-8")

  for deneme in range(2):
    body = {
        "message": "chore: demirlee gozlem hafizasi guncellendi",
        "content": encoded,
    }
    if sha:
      body["sha"] = sha
    try:
      r = requests.put(url, headers=headers, json=body, timeout=12)
      if r.status_code in (200, 201):
        with gozlem_lock:
          hafiza_state["son_sha"] = r.json().get("content", {}).get("sha")
        return
      if r.status_code in (409, 422) and deneme == 0:
        sha = _github_guncel_sha_al(headers)
        continue
      print(f"GitHub hafıza yazılamadı: HTTP {r.status_code}")
      return
    except Exception as e:
      print(f"GitHub hafıza yazma hatası: {e}")
      return


def haber_yorumla(metin):
  t = metin.lower()
  sahin = any(
      k in t
      for k in (
          "şahin", "hawkish", "sabit", "artış", "hike",
          "beklenti üstü", "yukarı", "sıkılaş",
      )
  )
  guvercin = any(
      k in t
      for k in (
          "güvercin", "dovish", "indirim", "cut",
          "beklenti altı", "gevşeme", "yumuşama",
      )
  )
  if sahin and not guvercin:
    return "🦅 *Şahin / Baskı:* Kısa vadede aşağı iğne ve likidite temizliği riski."
  if guvercin and not sahin:
    return "🕊️ *Güvercin / Destek:* Tepki alımı gelebilir ama ilk mumda fakeout kontrol et."
  return "⚡ *Yüksek Volatilite:* Yön netleşene kadar yeni girişte temkinli kal."


def ninja_haber_kontrol(simdi, zorla_chat_id=None):
  global son_haber_kontrol, fed_alarm_bitis_ts, ilk_haber_taramasi
  if zorla_chat_id is None and (simdi - son_haber_kontrol < HABER_KONTROL_SN):
    return
  son_haber_kontrol = simdi

  try:
    r = requests.get(
        NINJA_URL, timeout=10, headers={"User-Agent": "Mozilla/5.0"}
    )
    if r.status_code != 200:
      if zorla_chat_id:
        bot.send_message(zorla_chat_id, f"⚠️ Ninja News erişim kodu: {r.status_code}")
      return

    postlar = re.findall(
        r'data-post="([^"]+)".*?class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
        r.text,
        flags=re.S,
    )
    if not postlar:
      if zorla_chat_id:
        bot.send_message(zorla_chat_id, "ℹ️ Kanalda okunabilir metin bulunamadı.")
      return

    if zorla_chat_id is not None:
      post_id, raw_text = postlar[-1]
      temiz = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw_text))).strip()[:500]
      bot.send_message(
          zorla_chat_id,
          f"📰 *Son Ninja News* (`{post_id}`)\n{md_temizle(temiz)}\n\n{haber_yorumla(temiz)}",
          parse_mode="Markdown",
      )
      return

    if ilk_haber_taramasi:
      with haber_lock:
        for post_id, _ in postlar:
          gorulen_post_idler.add(post_id)
      ilk_haber_taramasi = False
      github_hafiza_kaydet(zorla=True)
      return

    yeni_haber = False
    for post_id, raw_text in postlar[-5:]:
      with haber_lock:
        if post_id in gorulen_post_idler:
          continue
        gorulen_post_idler.add(post_id)
      yeni_haber = True
      temiz = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw_text))).strip()
      if any(k in temiz.lower() for k in MAKRO_KELIMELER):
        fed_alarm_bitis_ts = max(fed_alarm_bitis_ts, simdi + 180 * 60)
        alarm_gonder(
            f"📰 *NINJA NEWS MAKRO ALARMI*\n━━━━━━━━━━━━━━━━━━\n"
            f"{md_temizle(temiz[:450])}\n\n{haber_yorumla(temiz)}\n"
            f"🚨 *FED Penceresi:* 180 dk aktif (gözlem modu)"
        )
    if yeni_haber:
      github_hafiza_kaydet()
  except Exception as e:
    print(f"Haber okuma hatası: {e}")
    if zorla_chat_id:
      bot.send_message(zorla_chat_id, f"❌ Haber okuma hatası: {e}")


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
  ticker, _ = binance_get(f"/api/v3/ticker/24hr?symbol={sembol}")
  fiyat = float(ticker["lastPrice"])
  degisim = float(ticker["priceChangePercent"])
  yuksek = float(ticker["highPrice"])
  dusuk = float(ticker["lowPrice"])

  klines, _ = binance_get(f"/api/v3/klines?symbol={sembol}&interval=15m&limit=61")
  if not klines or len(klines) < 22:
    raise ValueError(f"{sembol} için yetersiz 15m mum verisi")
  klines = klines[:-1]
  kapanislar = [float(k[4]) for k in klines]
  hacimler = [float(k[5]) for k in klines]

  farklar = [kapanislar[i] - kapanislar[i - 1] for i in range(1, len(kapanislar))]
  kazanc = [f if f > 0 else 0 for f in farklar[-14:]]
  kayip = [-f if f < 0 else 0 for f in farklar[-14:]]
  ort_kazanc = sum(kazanc) / 14
  ort_kayip = sum(kayip) / 14
  rsi = 100 if ort_kayip == 0 else 100 - (100 / (1 + (ort_kazanc / ort_kayip)))

  sma20 = sum(kapanislar[-20:]) / 20
  bb_ust, bb_alt, bb_genislik, bb_durum = bollinger_hesapla(kapanislar)

  son_hacim = hacimler[-1]
  ort_hacim = sum(hacimler[-21:-1]) / 20 if len(hacimler) >= 21 else sum(hacimler) / len(hacimler)
  hacim_orani = ((son_hacim / ort_hacim) - 1) * 100 if ort_hacim > 0 else 0
  degisim_15dk = ((kapanislar[-1] / kapanislar[-2]) - 1) * 100 if len(kapanislar) >= 2 and kapanislar[-2] > 0 else 0

  return (
      fiyat, degisim, yuksek, dusuk, rsi, sma20, hacim_orani,
      "Binance Global", bb_ust, bb_alt, bb_genislik, bb_durum, degisim_15dk, kapanislar,
  )


def pump_dump_kontrol(sembol):
  klines, _ = binance_get(f"/api/v3/klines?symbol={sembol}&interval=5m&limit=6")
  if not klines or len(klines) < 5:
    raise ValueError(f"{sembol} için yetersiz 5m mum verisi")
  kapanislar = [float(k[4]) for k in klines]
  anlik_fiyat = kapanislar[-1]
  degisim_5dk = ((anlik_fiyat / kapanislar[-2]) - 1) * 100 if len(kapanislar) >= 2 and kapanislar[-2] > 0 else 0
  degisim_15dk = ((anlik_fiyat / kapanislar[-4]) - 1) * 100 if len(kapanislar) >= 4 and kapanislar[-4] > 0 else 0
  return anlik_fiyat, degisim_5dk, degisim_15dk


def akilli_yorum_olustur(sembol, fiyat, yuksek, rsi, sma20, hacim_orani, bb_ust, bb_alt, bb_genislik, bb_durum, btc_veri=None):
  coin_adi = sembol.replace("USDT", "")
  sikisma_var = "SIKIŞMA" in bb_durum
  bant_araligi = bb_ust - bb_alt
  konum = ((fiyat - bb_alt) / bant_araligi) if bant_araligi > 0 else 0.5
  sma_fark_yuzde = ((fiyat - sma20) / sma20) * 100 if sma20 > 0 else 0

  if konum >= 0.75:
    konum_metni = f"Fiyat Bollinger Üst Bandına ({fiyat_formatla(bb_ust)}) yakın."
  elif konum <= 0.25:
    konum_metni = f"Fiyat Bollinger Alt Bandına ({fiyat_formatla(bb_alt)}) dayanmış."
  else:
    konum_metni = f"Fiyat SMA20 ({fiyat_formatla(sma20)}) etrafında %{sma_fark_yuzde:+.2f} mesafede."

  giris = f"*{coin_adi} sıkışma modunda (%{bb_genislik:.2f}).* {konum_metni}" if sikisma_var else f"*{coin_adi} bant açıklığı %{bb_genislik:.2f}.* {konum_metni}"
  detaylar = []
  if hacim_orani >= 50:
    detaylar.append(f"• *Hacim Patlaması (+%{hacim_orani:.0f}):* Kırılım teyidi güçlü.")
  elif hacim_orani <= -20:
    detaylar.append(f"• *Zayıf Hacim (%{hacim_orani:.0f}):* Fakeout riski yüksek.")
  else:
    detaylar.append(f"• *Hacim (%{hacim_orani:+.0f}):* Ek teyit izlenmeli.")

  if rsi >= 65:
    detaylar.append(f"• *RSI ({rsi:.1f}):* Aşırı alım / kâr realizasyonu riski.")
  elif rsi <= 35:
    detaylar.append(f"• *RSI ({rsi:.1f}):* Aşırı satım; düşüş kırılımında acele etme.")
  else:
    detaylar.append(f"• *RSI ({rsi:.1f}):* Dengeli momentum.")

  if sembol != "BTCUSDT" and btc_veri is not None:
    detaylar.append(f"• *BTC Bağlamı:* Hacim `%{btc_veri[0]:+.0f}`, 15dk `%{btc_veri[1]:+.2f}`.")

  bayraklar = makro_alarm_etiketi(time.time())
  rejim = rejim_anahtari_bul(btc_veri[0] if btc_veri else None, bayraklar)
  with gozlem_lock:
    ceza = hafiza_state["rejim_agirlik"].get(rejim, {}).get("ceza", 0.0)
  hafiza_not = f"\n• *Öğrenen Hafıza* (`{rejim}`): Ceza puanı `{ceza:+.3f}`."

  return (
      f"🧠 *AKILLI YORUM*\n{giris}\n\n"
      + "\n".join(detaylar)
      + hafiza_not
      + f"\n\n🧭 *Kritik Seviyeler:*\n• Yukarı: `{fiyat_formatla(max(bb_ust, yuksek))}` | Aşağı: `{fiyat_formatla(sma20)}` → `{fiyat_formatla(bb_alt)}`"
  )


def coin_analiz_getir(sembol="BTCUSDT"):
  try:
    fiyat, degisim, yuksek, dusuk, rsi, sma20, hacim_orani, borsa_adi, bb_ust, bb_alt, bb_genislik, bb_durum, _, _ = veri_cek_ve_hesapla(sembol)
    coin_adi = sembol.replace("USDT", "")
    btc_veri = None
    if sembol != "BTCUSDT":
      try:
        _, _, _, _, _, _, btc_hacim, _, _, _, _, _, btc_deg15, _ = veri_cek_ve_hesapla("BTCUSDT")
        btc_veri = (btc_hacim, btc_deg15)
      except Exception:
        btc_veri = None
    yorum = akilli_yorum_olustur(sembol, fiyat, yuksek, rsi, sma20, hacim_orani, bb_ust, bb_alt, bb_genislik, bb_durum, btc_veri)
    bayraklar = makro_alarm_etiketi(time.time())
    makro_not = f"\n🚨 *Rejim:* `{', '.join(bayraklar)}`" if bayraklar else ""
    return (
        f"📊 *DEMİRLEE {coin_adi} GÖZLEM ({borsa_adi})*\n━━━━━━━━━━━━━━━━━━\n"
        f"💰 `{fiyat_formatla(fiyat)}` | 24s `%{degisim:+.2f}` | RSI `{rsi:.1f}`\n"
        f"🎯 {bb_durum} (`%{bb_genislik:.2f}`) | ⬆️ `{fiyat_formatla(bb_ust)}` ⬇️ `{fiyat_formatla(bb_alt)}`\n"
        f"🚦 *MOD:* Gözlem (Demo Askıda){makro_not}\n\n{yorum}"
    )
  except Exception as e:
    print(f"Analiz hatası ({sembol}): {e}")
    return f"❌ `{md_temizle(sembol)}` verisi alınamadı."


def gozlem_kaydet_ve_etiketle(
    simdi,
    sembol,
    yon,
    fiyat,
    btc_veri,
    bayraklar,
    stop_avi_suphesi=False,
    stop_avi_skor=0.0,
    alarm_susturuldu=False,
    hacim_orani=None,
    rsi=None,
    bb_genislik=None,
    sinyal_tipi=None,
):
  with gozlem_lock:
    btc_hacim = btc_veri[0] if btc_veri else None
    kayitlar = hafiza_state["kayitlar"]
    kayitlar.append({
        "id": (kayitlar[-1]["id"] + 1) if kayitlar else 1,
        "sembol": sembol,
        "yon": yon,
        "piyasa": "FUTURES_SANAL",
        "fiyat": fiyat,
        "btc_hacim": btc_hacim,
        "btc_deg15": btc_veri[1] if btc_veri else None,
        "bayraklar": list(bayraklar),
        "rejim": rejim_anahtari_bul(btc_hacim, bayraklar),
        "ts": simdi,
        "etiket_30m": None,
        "hacim_orani": None if hacim_orani is None else round(hacim_orani, 2),
        "rsi": None if rsi is None else round(rsi, 2),
        "bb_genislik": None if bb_genislik is None else round(bb_genislik, 3),
        "seans": seans_adi_tsi(simdi),
        "sinyal_tipi": sinyal_tipi,
        "veri_havuzu": "v2_baglam",
        "alarm_susturuldu": bool(alarm_susturuldu),
        "stop_avi_suphesi": bool(stop_avi_suphesi),
        "stop_avi_skor": float(stop_avi_skor if stop_avi_suphesi else 0.0),
        "mfe_pct": 0.0,
        "mae_pct": 0.0,
        "reclaim_pct": None,
        "reclaim_durum": None,
        "reclaim_ts": None,
        "reclaim_yeniden_giris_adayi": False,
    })
    if len(kayitlar) > MAX_GOZLEM_KAYIT:
      del kayitlar[: len(kayitlar) - MAX_GOZLEM_KAYIT]
    sanal_ozeti_guncelle()

  github_hafiza_kaydet()


def ogrenme_raporu_olustur():
  with gozlem_lock:
    kayitlar = list(hafiza_state["kayitlar"])
    agirlik = {k: dict(v) for k, v in hafiza_state["rejim_agirlik"].items()}
  etiketli = [k for k in kayitlar if k.get("etiket_30m") in ("ONAY", "FAKEOUT")]
  onay = sum(1 for k in etiketli if k["etiket_30m"] == "ONAY")
  fakeout = sum(1 for k in etiketli if k["etiket_30m"] == "FAKEOUT")
  oran = (onay / len(etiketli) * 100) if etiketli else 0.0
  kalici = "🟢 GitHub Aktif" if (GITHUB_TOKEN and GITHUB_REPO) else "🟡 RAM (Token Yok)"
  seanslar = seans_ozeti_olustur(kayitlar)

  mfe_kayitlar = [float(k["mfe_pct"]) for k in kayitlar if k.get("mfe_pct") is not None]
  mae_kayitlar = [float(k["mae_pct"]) for k in kayitlar if k.get("mae_pct") is not None]
  reclaim_sayisi = sum(1 for k in kayitlar if k.get("reclaim_durum") == "GERI_TOPLANDI")
  mfe_ort = (sum(mfe_kayitlar) / len(mfe_kayitlar)) if mfe_kayitlar else 0.0
  mae_ort = (sum(mae_kayitlar) / len(mae_kayitlar)) if mae_kayitlar else 0.0

  satirlar = [
      "🧠 *DEMİRLEE ÖĞRENME & HAFIZA RAPORU*",
      "━━━━━━━━━━━━━━━━━━",
      f"💾 *Hafıza:* {kalici} | *Kayıt:* `{len(kayitlar)}`",
      f"✅ *Onay:* `{onay}` | ⚠️ *Fakeout:* `{fakeout}` | *İsabet:* `%{oran:.1f}`",
      f"📏 *MFE/MAE Ort:* `%{mfe_ort:+.2f}` / `%{mae_ort:+.2f}` | *Reclaim:* `{reclaim_sayisi}`",
      "━━━━━━━━━━━━━━━━━━",
  ]
  for r_adi, d in agirlik.items():
    satirlar.append(
        f"• `{r_adi}`: `{d['onay']}` onay / `{d['fakeout']}` fakeout | ceza `{d['ceza']:+.3f}`"
    )
  satirlar.append("━━━━━━━━━━━━━━━━━━")
  satirlar.append("🕒 *TSİ Seans Dağılımı (Onay / Fakeout / Zaman | Av):*")
  for s_adi in ("ASYA", "AVRUPA", "ABD", "DIGER"):
    sd = seanslar[s_adi]
    oran_av = (sd["stop_avi"] / max(1, sd["onay"] + sd["fakeout"])) * 100.0
    satirlar.append(
        f"• `{s_adi}`: `{sd['onay']}` / `{sd['fakeout']}` / `{sd['zaman']}` "
        f"| 🪤 `{sd['stop_avi']}` (`%{oran_av:.0f}`, onay `{sd['stop_avi_onay']}`)"
    )
  return "\n".join(satirlar)


def pozisyon_hesapla_mesaj(kasa, risk_yuzde, giris, stop):
  if kasa <= 0 or risk_yuzde <= 0 or giris <= 0 or stop <= 0 or risk_yuzde > 100:
    return "❌ Geçersiz değer."
  fark = abs(giris - stop)
  if fark == 0:
    return "❌ Giriş ve stop aynı olamaz."
  risk_tutari = kasa * (risk_yuzde / 100.0)
  adet = risk_tutari / fark
  return (
      f"🧮 *Risk:* `${risk_tutari:,.2f}` | *Adet:* `{adet:,.4f}` | "
      f"*Pozisyon:* `${adet * giris:,.2f}`"
  )


def dogal_risk_coz(metin):
  sayilar = re.findall(r"\d+(?:[.,]\d+)?", metin)
  return [float(s.replace(",", ".")) for s in sayilar[:4]] if len(sayilar) >= 4 else None


def bekleyenleri_temizle(chat_id):
  coin_bekleyenler.discard(chat_id)
  ekle_bekleyenler.discard(chat_id)
  cikar_bekleyenler.discard(chat_id)


def listeye_coin_ekle(chat_id, parcalar):
  eklenenler = []
  for p in parcalar:
    sembol = sembol_duzenle(p)
    if not sembol.isalnum():
      continue
    try:
      binance_get(f"/api/v3/ticker/price?symbol={sembol}")
    except Exception:
      bot.send_message(chat_id, f"⚠️ {sembol} Binance'ta doğrulanamadı.")
      continue
    with liste_lock:
      if sembol not in tarama_listesi:
        tarama_listesi.append(sembol)
        eklenenler.append(sembol.replace("USDT", ""))
  bot.send_message(chat_id, f"✅ Eklendi: {', '.join(eklenenler)}" if eklenenler else "ℹ️ Yeni coin eklenmedi.")


def listeden_coin_cikar(chat_id, parcalar):
  cikarilanlar = []
  with liste_lock:
    for p in parcalar:
      sembol = sembol_duzenle(p)
      if sembol in tarama_listesi:
        tarama_listesi.remove(sembol)
        cikarilanlar.append(sembol.replace("USDT", ""))
  bot.send_message(chat_id, f"🗑️ Çıkarıldı: {', '.join(cikarilanlar)}" if cikarilanlar else "ℹ️ Listede yok.")


def coin_secim_butonlari():
  markup = InlineKeyboardMarkup(row_width=4)
  markup.add(
      InlineKeyboardButton("🪙 BTC", callback_data="coin_BTC"),
      InlineKeyboardButton("🪙 ETH", callback_data="coin_ETH"),
      InlineKeyboardButton("🪙 SOL", callback_data="coin_SOL"),
      InlineKeyboardButton("🪙 ADA", callback_data="coin_ADA"),
  )
  markup.add(InlineKeyboardButton("✍️ Başka Coin Yaz", callback_data="coin_OZEL"))
  return markup


def kirilim_tara(sembol, simdi, btc_veri):
  coin_adi = sembol.replace("USDT", "")
  fiyat, degisim_24s, _, _, rsi, sma20, hacim_orani, _, bb_ust, bb_alt, bb_genislik, bb_durum, _, kapanislar = veri_cek_ve_hesapla(sembol)
  bayraklar = makro_alarm_etiketi(simdi)
  rejim = rejim_anahtari_bul(btc_veri[0] if btc_veri else None, bayraklar)
  with gozlem_lock:
    rejim_ceza = hafiza_state["rejim_agirlik"].get(rejim, {}).get("ceza", 0.0)
  susturuldu = rejim == "NORMAL" and float(rejim_ceza or 0.0) >= NORMAL_CEZA_LIMIT

  if sembol == "BTCUSDT":
    btc_sikisma_golge_kontrol(
        sembol=sembol,
        fiyat=fiyat,
        degisim_24s_pct=degisim_24s,
        hacim_orani=hacim_orani,
        bb_genislik=bb_genislik,
        kapanislar=kapanislar,
        simdi=simdi,
        susturulmus_mu=susturuldu,
    )

  with uyari_lock:
    son_kirilma = son_kirilma_uyari.get(sembol, 0)
    son_sikisma = son_sikisma_uyari.get(sembol, 0)

  kirilma_kaydedildi = False
  if simdi - son_kirilma > TARAMA_BEKLEME_SN:
    yon = "YUKARI" if fiyat >= bb_ust else ("ASAGI" if fiyat <= bb_alt else None)
    cooldown_var, _ = vadeli_cooldown_aktif_mi(sembol, simdi)
    seans = seans_adi_tsi(simdi)
    hata_cezasi = kombinasyon_ceza_puani(sembol, yon or "YUKARI", seans, hacim_orani)
    if yon and not cooldown_var and sinyal_gecerli_mi(rejim, hacim_orani, rsi, hata_cezasi, yon):
      stop_avi_mi, stop_avi_skor = stop_avi_suphesi_kontrol(
          sembol, fiyat, bb_alt, sma20, hacim_orani
      )
      avi_aktif = bool(yon == "ASAGI" and stop_avi_mi)
      with uyari_lock:
        son_kirilma_uyari[sembol] = simdi
      kirilma_kaydedildi = True
      if gozlem_aktif:
        gozlem_kaydet_ve_etiketle(
            simdi, sembol, yon, fiyat, btc_veri, bayraklar,
            stop_avi_suphesi=avi_aktif,
            stop_avi_skor=stop_avi_skor,
            alarm_susturuldu=susturuldu,
            hacim_orani=hacim_orani,
            rsi=rsi,
            bb_genislik=bb_genislik,
            sinyal_tipi="KIRILIM",
        )
      if not susturuldu:
        btc_not = f"\n🔗 BTC: `%{btc_veri[0]:+.0f}` | 15dk `%{btc_veri[1]:+.2f}`" if (sembol != "BTCUSDT" and btc_veri) else ""
        makro_not = f"\n🚨 Rejim: `{', '.join(bayraklar)}`" if bayraklar else ""
        stop_avi_not = (
            f"\n🪤 Stop Patlatma Şüphesi: EVET (skor `{stop_avi_skor:.2f}`)"
            if avi_aktif
            else ""
        )
        ikon = "🚀" if yon == "YUKARI" else "🔻"
        alarm_gonder(
            f"{ikon} *{yon} KIRILIM GÖZLEMİ* (`{coin_adi}`)\n"
            f"💰 `{fiyat_formatla(fiyat)}` | Hacim `%{hacim_orani:+.0f}` | RSI `{rsi:.1f}`\n"
            f"🧠 Rejim `{rejim}` ceza `{rejim_ceza:+.3f}` | Hata ceza `{hata_cezasi:.2f}`{btc_not}{makro_not}{stop_avi_not}"
        )

  if "SIKIŞMA" in bb_durum and (simdi - son_sikisma > SIKISMA_BEKLEME_SN):
    cooldown_var, _ = vadeli_cooldown_aktif_mi(sembol, simdi)
    seans = seans_adi_tsi(simdi)
    hata_cezasi = kombinasyon_ceza_puani(sembol, "YUKARI", seans, hacim_orani)
    yukari_egilim = (
        not cooldown_var
        and sinyal_gecerli_mi(rejim, hacim_orani, rsi, hata_cezasi, "YUKARI")
        and (fiyat >= bb_ust * 0.995 or rsi >= 58)
    )
    if yukari_egilim:
      with uyari_lock:
        son_sikisma_uyari[sembol] = simdi
      if gozlem_aktif and not kirilma_kaydedildi:
        gozlem_kaydet_ve_etiketle(
            simdi, sembol, "YUKARI", fiyat, btc_veri, bayraklar,
            alarm_susturuldu=susturuldu,
            hacim_orani=hacim_orani,
            rsi=rsi,
            bb_genislik=bb_genislik,
            sinyal_tipi="SIKISMA",
        )
      if not susturuldu:
        alarm_gonder(
            f"🔥📈 *SIKIŞMA → YUKARI PATLAMA ADAYI* (`{coin_adi}`)\n"
            f"💰 `{fiyat_formatla(fiyat)}` | Bant `%{bb_genislik:.2f}` | Hacim `%{hacim_orani:+.0f}` | RSI `{rsi:.1f}`"
        )


def otomatik_tarayici_dongusu():
  global son_takip_zamani
  while True:
    try:
      simdi = time.time()
      ninja_haber_kontrol(simdi)
      acik_gozlemleri_guncelle(simdi)

      with liste_lock:
        aktif_liste = list(tarama_listesi)

      kirilma_kontrol_et = takip_aktif and (simdi - son_takip_zamani >= takip_dakika * 60)
      if kirilma_kontrol_et:
        son_takip_zamani = simdi

      btc_veri = None
      if kirilma_kontrol_et and aktif_liste:
        try:
          _, _, _, _, _, _, btc_hacim, _, _, _, _, _, btc_deg15, _ = veri_cek_ve_hesapla("BTCUSDT")
          btc_veri = (btc_hacim, btc_deg15)
        except Exception as e:
          print(f"BTC verisi alınamadı: {e}")

      for sembol in aktif_liste:
        coin_adi = sembol.replace("USDT", "")
        try:
          anlik, deg_5, deg_15 = pump_dump_kontrol(sembol)
          with uyari_lock:
            son_pump = son_pump_uyari.get(sembol, 0)
          if (abs(deg_5) >= 3.0 or abs(deg_15) >= 4.0) and (simdi - son_pump > TARAMA_BEKLEME_SN):
            with uyari_lock:
              son_pump_uyari[sembol] = simdi
            baslik = "🚀 *PUMP!*" if deg_15 >= 0 else "💥 *DUMP!*"
            alarm_gonder(
                f"{baslik} `{coin_adi}` `{fiyat_formatla(anlik)}` (5dk `%{deg_5:+.2f}`, 15dk `%{deg_15:+.2f}`)"
            )
        except Exception as e:
          print(f"Pump hatası ({sembol}): {e}")

        if kirilma_kontrol_et:
          try:
            kirilim_tara(sembol, simdi, btc_veri)
          except Exception as e:
            print(f"Gözlem hatası ({sembol}): {e}")
        time.sleep(0.5)

      github_hafiza_kaydet()
    except Exception as e:
      print(f"Tarayıcı döngü hatası: {e}")
    time.sleep(60)


def keepalive_dongusu():
  if not SELF_PING_URL:
    return
  while True:
    time.sleep(max(5, SELF_PING_DK) * 60)
    try:
      requests.get(SELF_PING_URL, timeout=15)
    except Exception as e:
      print(f"Keep-alive ping hatası: {e}")


@bot.message_handler(func=lambda m: m.chat.id not in IZINLI_IDLER)
def yetkisiz_mesaj(message):
  bot.send_message(message.chat.id, f"⛔ Yetkiniz yok. Chat ID: {message.chat.id}")


@bot.message_handler(commands=["start", "help", "yardim"])
def yardim_gonder(message):
  bekleyenleri_temizle(message.chat.id)
  bot.send_message(
      message.chat.id,
      "🔭 *DEMİRLEE GÖZLEM + ÖĞRENEN BOT (DEMO ASKIDA)*\n"
      "`/haber_test` | `/fed 180` | `/fed kapat`\n"
      "`/ogrenme_rapor` | `/sanal_pnl` | `/hata_ozeti` | `/gozlem ac` | `/gozlem kapat`\n"
      "`/alarm_ac` | `/alarm_kapat` | `/takip 5` | `/takip 15`\n"
      "`/analiz` | `/tara` | `/liste` | `/ekle` | `/cikar` | `/risk`",
      parse_mode="Markdown",
  )


@bot.message_handler(commands=["hata_ozeti"])
def hata_ozeti_komut(message):
  bekleyenleri_temizle(message.chat.id)
  bot.send_message(message.chat.id, hata_ozeti_raporu(), parse_mode="Markdown")


@bot.message_handler(commands=["sanal_pnl"])
def sanal_pnl_komut(message):
  bekleyenleri_temizle(message.chat.id)
  bot.send_message(message.chat.id, sanal_pnl_raporu(), parse_mode="Markdown")


@bot.message_handler(commands=["alarm_ac"])
def alarm_ac_komut(message):
  with alarm_lock:
    ALARM_CHAT_IDLER.add(message.chat.id)
  bot.send_message(
      message.chat.id,
      f"🔔 Otomatik alarmlar açıldı (ID: `{message.chat.id}`).",
      parse_mode="Markdown",
  )


@bot.message_handler(commands=["alarm_kapat"])
def alarm_kapat_komut(message):
  with alarm_lock:
    ALARM_CHAT_IDLER.discard(message.chat.id)
  bot.send_message(message.chat.id, "🔕 Otomatik alarmlar kapatıldı.")


@bot.message_handler(commands=["haber_test"])
def haber_test_komut(message):
  bekleyenleri_temizle(message.chat.id)
  ninja_haber_kontrol(time.time(), zorla_chat_id=message.chat.id)


@bot.message_handler(commands=["ogrenme_rapor", "gozlem_rapor"])
def ogrenme_rapor_komut(message):
  bekleyenleri_temizle(message.chat.id)
  bot.send_message(message.chat.id, ogrenme_raporu_olustur(), parse_mode="Markdown")


@bot.message_handler(commands=["fed"])
def fed_komut(message):
  global fed_alarm_bitis_ts
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.lower().split()
  if len(parcalar) >= 2 and parcalar[1] == "kapat":
    fed_alarm_bitis_ts = 0.0
    bot.send_message(message.chat.id, "🔕 FED penceresi kapatıldı.")
    return
  dk = int(parcalar[1]) if (len(parcalar) >= 2 and parcalar[1].isdigit()) else 180
  fed_alarm_bitis_ts = time.time() + dk * 60
  bot.send_message(message.chat.id, f"🚨 FED penceresi `{dk}` dk aktif.", parse_mode="Markdown")


@bot.message_handler(commands=["gozlem"])
def gozlem_komut(message):
  global gozlem_aktif
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.lower().split()
  if len(parcalar) >= 2 and parcalar[1] == "ac":
    gozlem_aktif = True
    bot.send_message(message.chat.id, "🟢 Gözlem açıldı.")
  elif len(parcalar) >= 2 and parcalar[1] == "kapat":
    gozlem_aktif = False
    bot.send_message(message.chat.id, "🔴 Gözlem kapatıldı.")
  else:
    bot.send_message(message.chat.id, ogrenme_raporu_olustur(), parse_mode="Markdown")


@bot.message_handler(commands=["takip"])
def takip_komut(message):
  global takip_aktif, takip_dakika, son_takip_zamani
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.lower().split()
  if len(parcalar) >= 2 and parcalar[1] == "ac":
    takip_aktif = True
    son_takip_zamani = 0.0
    bot.send_message(message.chat.id, f"🟢 Takip açıldı ({takip_dakika} dk).")
  elif len(parcalar) >= 2 and parcalar[1] == "kapat":
    takip_aktif = False
    bot.send_message(message.chat.id, "🔴 Takip kapatıldı.")
  elif len(parcalar) >= 2 and parcalar[1].isdigit() and int(parcalar[1]) in (5, 15):
    takip_dakika = int(parcalar[1])
    takip_aktif = True
    son_takip_zamani = 0.0
    bot.send_message(message.chat.id, f"✅ Takip {takip_dakika} dk.")
  else:
    bot.send_message(message.chat.id, ogrenme_raporu_olustur(), parse_mode="Markdown")


@bot.message_handler(commands=["liste"])
def liste_goster(message):
  bekleyenleri_temizle(message.chat.id)
  with liste_lock:
    isimler = [s.replace("USDT", "") for s in tarama_listesi]
  bot.send_message(message.chat.id, "📋 " + (", ".join(isimler) or "Boş"))


@bot.message_handler(commands=["ekle"])
def liste_ekle(message):
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.split()[1:]
  if not parcalar:
    ekle_bekleyenler.add(message.chat.id)
    bot.send_message(message.chat.id, "✍️ Eklenecek coinleri yaz:")
    return
  listeye_coin_ekle(message.chat.id, parcalar)


@bot.message_handler(commands=["cikar", "sil"])
def liste_cikar(message):
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.split()[1:]
  if not parcalar:
    cikar_bekleyenler.add(message.chat.id)
    bot.send_message(message.chat.id, "✍️ Çıkarılacak coinleri yaz:")
    return
  listeden_coin_cikar(message.chat.id, parcalar)


@bot.message_handler(commands=["tara", "tarama", "pump"])
def tara_komut(message):
  bekleyenleri_temizle(message.chat.id)
  with liste_lock:
    aktif_liste = list(tarama_listesi)
  satirlar = ["📡 *TARAMA*"]
  for sembol in aktif_liste:
    try:
      _, d5, d15 = pump_dump_kontrol(sembol)
      satirlar.append(f"• `{sembol.replace('USDT', '')}` 5dk `%{d5:+.2f}` | 15dk `%{d15:+.2f}`")
    except Exception:
      satirlar.append(f"• `{sembol.replace('USDT', '')}` hata")
  bot.send_message(message.chat.id, "\n".join(satirlar), parse_mode="Markdown")


@bot.message_handler(commands=["risk", "pozisyon"])
def risk_komut(message):
  bekleyenleri_temizle(message.chat.id)
  degerler = dogal_risk_coz(message.text)
  bot.send_message(message.chat.id, pozisyon_hesapla_mesaj(*degerler) if degerler else "Kullanım: `/risk 1000 2 100 95`", parse_mode="Markdown")


@bot.message_handler(commands=["analiz", "btc"])
def analiz_gonder(message):
  bekleyenleri_temizle(message.chat.id)
  parcalar = message.text.split()
  if message.text.startswith("/btc"):
    bot.send_message(message.chat.id, coin_analiz_getir("BTCUSDT"), parse_mode="Markdown")
  elif len(parcalar) >= 2:
    bot.send_message(message.chat.id, coin_analiz_getir(sembol_duzenle(parcalar[1])), parse_mode="Markdown")
  else:
    bot.send_message(message.chat.id, "Coin seç:", reply_markup=coin_secim_butonlari())


@bot.callback_query_handler(func=lambda call: call.data.startswith("coin_"))
def coin_buton_islem(call):
  secim = call.data.replace("coin_", "")
  chat_id = call.message.chat.id
  bot.answer_callback_query(call.id)
  if chat_id not in IZINLI_IDLER:
    return
  if secim == "OZEL":
    bekleyenleri_temizle(chat_id)
    coin_bekleyenler.add(chat_id)
    bot.send_message(chat_id, "✍️ Coin kodu yaz:")
  else:
    bot.send_message(chat_id, coin_analiz_getir(sembol_duzenle(secim)), parse_mode="Markdown")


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
    bot.send_message(chat_id, coin_analiz_getir(sembol_duzenle(metin.split()[0])), parse_mode="Markdown")
    return
  bot.send_message(chat_id, "Rapor: `/ogrenme_rapor` | PnL: `/sanal_pnl` | Hata: `/hata_ozeti`", parse_mode="Markdown")


def botu_calistir():
  while True:
    try:
      bot.infinity_polling(
          skip_pending=True,
          timeout=20,
          long_polling_timeout=20,
          logger_level=None,
      )
    except Exception as e:
      print(f"Polling kesintisi, 8sn sonra yeniden deneniyor: {e}")
      time.sleep(8)


if __name__ == "__main__":
  github_hafiza_yukle()
  threading.Thread(target=otomatik_tarayici_dongusu, daemon=True).start()
  threading.Thread(target=keepalive_dongusu, daemon=True).start()
  threading.Thread(target=botu_calistir, daemon=True).start()
  port = int(os.environ.get("PORT", 10000))
  app.run(host="0.0.0.0", port=port)
