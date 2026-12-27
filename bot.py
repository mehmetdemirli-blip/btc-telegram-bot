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
