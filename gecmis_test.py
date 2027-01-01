"""Demirlee sinyal kurallarını geçmiş Binance verisinde dener. İşlem AÇMAZ.

Kullanım (demirlee_bot.py veya bot.py ile aynı klasörde):
    pip install requests tzdata
    python gecmis_test.py          # son 365 gün
    python gecmis_test.py 730      # son 730 gün
"""
import bisect
import csv
import importlib
import inspect
import json
import os
import sys
import time
import types
from pathlib import Path

SEMBOLLER = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
PENCERELER_DK = (15, 30, 60)
AYRILAN_ORAN = 0.25  # Son %25'lik dönem kontrol için ayrı raporlanır
ONBELLEK = Path("gecmis_veri")


# --- Botu Telegram/Flask olmadan yükle (yalnızca kuralları kullanıyoruz) ---
class _Sahte:
  def __init__(self, *a, **k):
    pass

  def __getattr__(self, ad):
    return lambda *a, **k: (lambda f: f)


_telebot = types.ModuleType("telebot")
_telebot.TeleBot = _Sahte
_tipler = types.ModuleType("telebot.types")
_tipler.InlineKeyboardButton = _tipler.InlineKeyboardMarkup = _Sahte
_flask = types.ModuleType("flask")
_flask.Flask = _Sahte
sys.modules.update({"telebot": _telebot, "telebot.types": _tipler, "flask": _flask})
os.environ.setdefault("TOKEN", "test")


def _bot_modulu_yukle():
  for aday in ("demirlee_bot", "bot"):
    if Path(f"{aday}.py").exists():
      return importlib.import_module(aday)
  raise SystemExit("demirlee_bot.py veya bot.py bulunamadı.")


bot = _bot_modulu_yukle()
gercek_get = bot.binance_get


def _json_oku(dosya: Path):
  if not dosya.exists():
    return None
  try:
    veri = json.loads(dosya.read_text(encoding="utf-8"))
    return veri if isinstance(veri, list) and len(veri) > 0 else None
  except Exception:
    return None


def _json_yaz(dosya: Path, veri):
  tmp = dosya.with_name(f"{dosya.name}.tmp")
  tmp.write_text(json.dumps(veri), encoding="utf-8")
  tmp.replace(dosya)


def indir(yol):
  son_hata = None
  for deneme in range(6):
    try:
      veri, _ = gercek_get(yol)
      time.sleep(0.08)
      return veri
    except Exception as e:
      son_hata = e
      msg = str(e)
      carpan = 3 if ("429" in msg or "418" in msg) else 1
      bekleme = min(120, 10 * (deneme + 1) * carpan)
      print(f"\nTekrar deneniyor ({e}) - {bekleme}sn")
      time.sleep(bekleme)
  raise SystemExit(f"Binance'a ulaşılamadı ({son_hata}).")


def mumlari_getir(sembol, aralik, baslangic_ms, bitis_ms):
  dosya = ONBELLEK / f"{sembol}_{aralik}_{baslangic_ms}_{bitis_ms}.json"
  cached = _json_oku(dosya)
  if cached is not None:
    return cached
  mumlar, t = [], baslangic_ms
  while t < bitis_ms:
    parca = indir(
        f"/api/v3/klines?symbol={sembol}&interval={aralik}"
        f"&startTime={t}&endTime={bitis_ms - 1}&limit=1000"
    )
    if not parca:
      break
    mumlar += [m[:6] for m in parca]
    t = parca[-1][0] + 1
    print(f"\r{sembol} {aralik}: {len(mumlar)} mum", end="")
  print()
  _json_yaz(dosya, mumlar)
  return mumlar


def _rejim_bul(btc_hacim, bayraklar):
  fn = getattr(bot, "rejim_anahtari_bul", None)
  if not callable(fn):
    return "NORMAL"
  params = inspect.signature(fn).parameters
  res = fn(btc_hacim, bayraklar) if len(params) >= 2 else fn(btc_hacim)
  return res[0] if isinstance(res, tuple) else res


def _rejim_cezasi_bul(rejim):
  state = getattr(bot, "hafiza_state", None)
  if not isinstance(state, dict):
    return 0.0
  agirlik = state.get("rejim_agirlik", {})
  return float(agirlik.get(rejim, {}).get("ceza", 0.0) or 0.0)


def _sinyal_gecerli_mi(rejim, hacim_orani, rsi, ceza_puani, yon):
  fn = getattr(bot, "sinyal_gecerli_mi", None)
  if not callable(fn):
    return True
  try:
    params = inspect.signature(fn).parameters
    args = [rejim, hacim_orani, rsi, ceza_puani, yon]
    return bool(fn(*args[: min(len(params), len(args))]))
  except TypeError:
    return bool(fn(rejim, hacim_orani, rsi, yon))


def _son_mum_kirpiliyor_mu():
  fn = getattr(bot, "veri_cek_ve_hesapla", None)
  if not callable(fn):
    return True
  try:
    src = inspect.getsource(fn)
    return "[:-1]" in src or ".pop()" in src
  except Exception:
    return True


def gostergeler(sembol, mumlar15, son_kirp=True):
  """Her kapanmış 15 dk mumu için botun kendi hesabını çalıştırır."""
  sonuc = {}
  onceki_get = bot.binance_get
  try:
    for i in range(59, len(mumlar15)):
      pencere = mumlar15[i - 59 : i + 1]

      def sahte_get(yol, pencere=pencere, son_kirp=son_kirp):
        if "ticker" in yol:
          son = pencere[-1][4]
          return {
              "lastPrice": son,
              "priceChangePercent": 0,
              "highPrice": son,
              "lowPrice": son,
          }, ""
        return (pencere + [pencere[-1]] if son_kirp else pencere), ""

      bot.binance_get = sahte_get
      v = bot.veri_cek_ve_hesapla(sembol)
      kapanis_zamani = mumlar15[i][0] / 1000 + 900
      sonuc[kapanis_zamani] = {
          "rsi": v[4],
          "sma20": v[5],
          "hacim_orani": v[6],
          "bb_ust": v[8],
          "bb_alt": v[9],
          "bb_genislik": v[10],
          "sikisma": "SIKIŞMA" in v[11],
      }
  finally:
    bot.binance_get = onceki_get
  return sonuc


def sinyalleri_bul(sembol, mumlar5, g, btc_g, min_ts=None, max_ts=None):
  zamanlar = sorted(g)
  btc_zamanlar = sorted(btc_g)
  son_kirilma = son_sikisma = 0
  sinyaller = []
  for m in mumlar5:
    ts = m[0] / 1000 + 300
    if max_ts is not None and ts >= max_ts:
      break
    fiyat = float(m[4])
    i = bisect.bisect_right(zamanlar, ts) - 1
    j = bisect.bisect_right(btc_zamanlar, ts) - 1
    if i < 0 or j < 0:
      continue
    x = g[zamanlar[i]]
    btc_hacim = btc_g[btc_zamanlar[j]]["hacim_orani"]
    bayraklar = (
        ["PAZAR_PAZARTESI_22_09_TR"]
        if bot.pazar_pazartesi_penceresinde_mi(ts)
        else []
    )
    rejim = _rejim_bul(btc_hacim, bayraklar)
    ceza = _rejim_cezasi_bul(rejim)

    kirildi = False
    yon = None
    if ts - son_kirilma > bot.TARAMA_BEKLEME_SN:
      yon = (
          "YUKARI"
          if fiyat >= x["bb_ust"]
          else "ASAGI" if fiyat <= x["bb_alt"] else None
      )
      if yon and _sinyal_gecerli_mi(rejim, x["hacim_orani"], x["rsi"], ceza, yon):
        son_kirilma, kirildi = ts, True

    sikisma_uygun = False
    if x["sikisma"] and ts - son_sikisma > bot.SIKISMA_BEKLEME_SN:
      if _sinyal_gecerli_mi(rejim, x["hacim_orani"], x["rsi"], ceza, "YUKARI") and (
          fiyat >= x["bb_ust"] * 0.995 or x["rsi"] >= 58
      ):
        son_sikisma = ts
        sikisma_uygun = not kirildi

    if min_ts is not None and ts < min_ts:
      continue

    ortak = {
        "sembol": sembol,
        "ts": ts,
        "fiyat": fiyat,
        "rejim": rejim,
        "seans": bot.seans_adi_tsi(ts),
        "btc_hacim": round(btc_hacim, 2),
        "hacim_orani": round(x["hacim_orani"], 2),
        "rsi": round(x["rsi"], 2),
        "bb_genislik": round(x["bb_genislik"], 3),
    }
    if kirildi and yon:
      sinyaller.append({**ortak, "yon": yon, "sinyal_tipi": "KIRILIM"})
    elif sikisma_uygun:
      sinyaller.append({**ortak, "yon": "YUKARI", "sinyal_tipi": "SIKISMA"})
  return sinyaller


def sinyali_sonuclandir(s):
  dosya = ONBELLEK / f"s_{s['sembol']}_{int(s['ts'])}.json"
  mumlar = _json_oku(dosya)
  if mumlar is None:
    # Sinyal anından 1 dk geriden alıp tam 65 mum çekerek sınır kaymalarını önle
    start_ms = max(0, int(s["ts"] * 1000) - 60_000)
    end_ms = int((s["ts"] + max(PENCERELER_DK) * 60 + 180) * 1000)
    mumlar = indir(
        f"/api/v3/klines?symbol={s['sembol']}&interval=1m"
        f"&startTime={start_ms}&endTime={end_ms}&limit=120"
    )
    if mumlar:
      _json_yaz(dosya, mumlar)

  onceki_sure = bot.GOZLEM_SURE_SN
  try:
    for dk in PENCERELER_DK:
      bot.GOZLEM_SURE_SN = dk * 60
      kayit = {"fiyat": s["fiyat"], "yon": s["yon"], "ts": s["ts"]}
      bot.kaydi_degerlendir(kayit, mumlar or [], s["ts"] + dk * 60 + 120)
      s[f"sonuc_{dk}dk"] = kayit.get("sanal_sonuc")
      s[f"pnl_{dk}dk"] = kayit.get("sanal_pnl_pct")
      s[f"mfe_{dk}dk"] = kayit.get("mfe_pct")
      s[f"mae_{dk}dk"] = kayit.get("mae_pct")
  finally:
    bot.GOZLEM_SURE_SN = onceki_sure


def ozet(baslik, sinyaller):
  print(f"\n=== {baslik}: {len(sinyaller)} sinyal ===")
  gruplar = {}
  for s in sinyaller:
    gruplar.setdefault((s["sembol"], s["sinyal_tipi"], s["yon"]), []).append(s)
  for anahtar, grup in sorted(gruplar.items()):
    print(" ".join(anahtar))
    for dk in PENCERELER_DK:
      kapanan = [s for s in grup if s.get(f"pnl_{dk}dk") is not None]
      if not kapanan:
        continue
      n = len(kapanan)
      tp = sum(s.get(f"sonuc_{dk}dk") == "TP" for s in kapanan)
      stop = sum(s.get(f"sonuc_{dk}dk") == "STOP" for s in kapanan)
      ort = sum(s[f"pnl_{dk}dk"] for s in kapanan) / n
      print(
          f"  {dk:>2} dk | n={n:<5} TP %{100 * tp / n:4.1f} | "
          f"STOP %{100 * stop / n:4.1f} | işlem başı net %{ort:+.3f}"
      )


def _donemi_calistir(etiket, veri, min_ts, max_ts, son_kirp):
  g = {s: gostergeler(s, veri[s][0], son_kirp=son_kirp) for s in SEMBOLLER}
  sinyaller = []
  for sembol in SEMBOLLER:
    sinyaller += sinyalleri_bul(
        sembol, veri[sembol][1], g[sembol], g["BTCUSDT"], min_ts=min_ts, max_ts=max_ts
    )
  sinyaller.sort(key=lambda s: s["ts"])
  for i, s in enumerate(sinyaller, 1):
    s["donem"] = etiket
    sinyali_sonuclandir(s)
    print(f"\r[{etiket}] Sinyal sonuçları: {i}/{len(sinyaller)}", end="")
  if sinyaller:
    print()
  return sinyaller


def main():
  gun = int(sys.argv[1]) if len(sys.argv) > 1 else 365
  ONBELLEK.mkdir(exist_ok=True)
  bitis = (int(time.time()) // 86400) * 86400 * 1000  # Bugün 00:00 UTC
  baslangic = bitis - gun * 86400 * 1000
  sinir_ms = baslangic + int((bitis - baslangic) * (1 - AYRILAN_ORAN))
  sinir_ts = sinir_ms / 1000
  son_kirp = _son_mum_kirpiliyor_mu()

  isitma_ms = 60 * 900 * 1000
  veri_eski = {}
  veri_son = {}
  for sembol in SEMBOLLER:
    veri_eski[sembol] = (
        mumlari_getir(sembol, "15m", baslangic, sinir_ms),
        mumlari_getir(sembol, "5m", baslangic, sinir_ms),
    )
    veri_son[sembol] = (
        mumlari_getir(sembol, "15m", max(baslangic, sinir_ms - isitma_ms), bitis),
        mumlari_getir(sembol, "5m", sinir_ms, bitis),
    )

  eski_sinyaller = _donemi_calistir("ESKI", veri_eski, None, sinir_ts, son_kirp)
  son_sinyaller = _donemi_calistir("SON", veri_son, sinir_ts, None, son_kirp)
  sinyaller = sorted(eski_sinyaller + son_sinyaller, key=lambda s: s["ts"])
  if not sinyaller:
    raise SystemExit("Hiç sinyal bulunamadı.")

  kolonlar = list(dict.fromkeys(k for s in sinyaller for k in s.keys()))
  with open("gecmis_sonuclar.csv", "w", newline="", encoding="utf-8") as f:
    yazici = csv.DictWriter(f, fieldnames=kolonlar, extrasaction="ignore")
    yazici.writeheader()
    yazici.writerows(sinyaller)

  ozet("ESKİ DÖNEM (kural aramak için)", eski_sinyaller)
  ozet("SON DÖNEM (kontrol için)", son_sinyaller)
  print("\nAyrıntılar: gecmis_sonuclar.csv")


if __name__ == "__main__":
  main()
