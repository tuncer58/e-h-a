# Yapay Zeka Ekonomi & Kripto Haber Ajanı

Bilgisayarınız kapalıyken bile GitHub Actions üzerinde **7/24 ücretsiz** çalışan, küresel makroekonomi, Türkiye ekonomisi ve kripto piyasalarını takip ederek **Gemini (`google-genai`)** ile analiz edip özet bülteni kişisel Telegram hesabınıza gönderen modüler haber ajanıdır.

## Özellikler

- **Asenkron Paralel Veri Toplama (`fetcher.py`):** `aiohttp` + `feedparser` ile tüm RSS kaynaklarını paralel tarar, HTML etiketlerini temizler, son 6 saatteki haberleri süzer ve çöken/zaman aşımına uğrayan kaynakları sistemi durdurmadan atlar.
- **Yapılandırılmış AI Analizi (`agent.py`):** Güncel `google-genai` SDK'sı ve Pydantic `response_schema` kullanarak aynı olayın farklı sitelerdeki kopyalarını tekilleştirir, Türkçe özetler, 1–10 arası etki puanı ve `[POZİTİF]`, `[NEGATİF]`, `[NÖTR]` yönü üretir.
- **Kalıcı Durum ve Bellek (`state_manager.py`):** İşlenen haberlerin SHA-256 özetlerini `state.json` içinde saklar (son 500 kayıt ile otomatik temizlik) ve seçilen aktif modu korur.
- **Akıllı ve Güvenli Telegram Botu (`telegram_controller.py`):** Yalnızca yetkili `TELEGRAM_CHAT_ID` kullanıcısından gelen komutları işler; 4096 karakteri aşan bültenleri paragraf sınırlarından bölerek gönderir; eşik üstü yeni haber yoksa gereksiz mesaj atmadan sessizce kapanır.
- **Tam Otomasyon (`.github/workflows/news_agent.yml`):** Her 30 dakikada bir otomatik çalışır (`*/30 * * * *`), manuel tetiklenebilir (`workflow_dispatch`) ve güncel `state.json` dosyasını `git pull --rebase` korumasıyla repoya geri kaydeder.

## Proje Dosya Yapısı

```text
.
├── .github/
│   └── workflows/
│       └── news_agent.yml    # 30 dakikalık GitHub Actions otomasyonu
├── agent.py                  # google-genai + Pydantic yapılandırılmış analiz motoru
├── config.py                 # RSS kaynakları, model ayarları, modlar ve eşik değerleri
├── fetcher.py                # Asenkron RSS toplayıcı ve HTML temizleyici
├── main.py                   # Ana orkestratör boru hattı
├── state_manager.py          # state.json okuma/yazma ve son 500 hash yönetimi
├── telegram_controller.py    # Telegram Bot API, güvenlik ve mesaj bölme
├── requirements.txt          # Python bağımlılıkları
├── .env.example              # Örnek ortam değişkenleri şablonu
├── .gitignore
└── README.md
```

## Telegram Kullanım Modları ve Komutlar

Telegram sohbetinizden bota aşağıdaki komutları gönderebilirsiniz (komutlar bir sonraki çalışma döngüsünde veya manuel çalıştırmada uygulanır):

| Komut | Açıklama | Eşik Puanı |
| :--- | :--- | :---: |
| `/mod makro` | **Varsayılan:** Küresel makro (Fed, ECB, ABD verileri, emtia, tahvil) ve Türkiye ekonomisini (TCMB, BIST, döviz, enflasyon) dengeli özetler. | 5+ / 10 |
| `/mod btc` | Kripto kaynaklarını ve küresel makro verileri tarar; her makro gelişmeyi **Bitcoin ve kripto likiditesi üzerindeki olası fiyat/yön etkisine göre** yorumlar. | 5+ / 10 |
| `/mod yerel` | Sadece yurt içi ekonomi, TCMB kararları, BIST, kur ve vergi/regülasyon haberlerini süzer. | 5+ / 10 |
| `/mod acil` | Tüm kaynakları tarar; yalnızca **8 ve üzeri** etki puanı alan kritik piyasa kırılımlarında bildirim gönderir, rutin haberlerde sessiz kalır. | 8+ / 10 |
| `/durum` | Aktif modu, hafızadaki işlenmiş haber sayısını ve son çalışma zamanını döner. | — |
| `/yardim` | Kullanılabilir tüm komutları ve mod açıklamalarını listeler. | — |

## Kurulum ve İlk Canlı Test (Yerel)

1. `.env.example` dosyasını `.env` adıyla kopyalayıp değerleri doldurun:
   - `GEMINI_API_KEY`: [Google AI Studio](https://aistudio.google.com/apikey) üzerinden alın.
   - `TELEGRAM_BOT_TOKEN`: Telegram'da `@BotFather` üzerinden yeni bot oluşturarak alın.
   - `TELEGRAM_CHAT_ID`: `@userinfobot` veya bota mesaj attıktan sonra `https://api.telegram.org/bot<TOKEN>/getUpdates` üzerinden kendi Chat ID numaranızı alın.
2. Sanal ortamı kurup çalıştırın (Windows PowerShell):
   ```powershell
   python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt; .\.venv\Scripts\python.exe main.py
   ```

## GitHub Actions Üzerinde 7/24 Çalıştırma

1. Projeyi GitHub'da **private** (veya public) bir repoya yükleyin.
2. Repo ayarlarından **Settings → Secrets and variables → Actions → New repository secret** yolunu izleyerek şu 3 gizli anahtarı ekleyin:
   - `GEMINI_API_KEY`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
3. (Opsiyonel) Farklı bir Gemini modeli kullanmak isterseniz **Variables** sekmesine `GEMINI_MODEL` ekleyebilirsiniz (varsayılan: `gemini-3.8-flash`).
4. **Settings → Actions → General → Workflow permissions** altından **Read and write permissions** seçeneğinin aktif olduğundan emin olun (workflow içinde `permissions: contents: write` de tanımlıdır).
5. **Actions** sekmesinden **AI Economy & Crypto News Agent → Run workflow** butonuna basarak ilk bulut testini anında tetikleyebilirsiniz.
