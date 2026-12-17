<p align="center">
  <img src="../logo.png" alt="SpoolPulse logosu" width="110" />
</p>

<h1 align="center">SpoolPulse</h1>

<p align="center"><b>Bambu Lab yazıcılar için kendi bilgisayarınızda çalışan filament, AMS ve baskı maliyeti takipçisi. Önce yerel ağ, bulut isteğe bağlı.</b></p>

<p align="center">
  <a href="../LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="MIT Lisansı" /></a>
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+" />
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20Docker-lightgrey" alt="macOS | Windows | Linux | Docker" />
  <img src="https://img.shields.io/badge/UI-EN%20%7C%20TR-blue" alt="EN | TR" />
</p>

<p align="center">🇬🇧 <a href="../README.md">English README</a></p>

> **Resmi olmayan topluluk projesidir. Bambu Lab ile bağlantılı değildir, Bambu Lab tarafından onaylanmamış veya desteklenmemektedir.**
> *Unofficial community project. Not affiliated with, endorsed by, or sponsored by Bambu Lab.*

FastAPI + SQLite arka uç, derleme gerektirmeyen karanlık temalı Türkçe / İngilizce arayüz (Tailwind + Alpine.js + Chart.js + Lucide, CDN üzerinden).
Verileriniz yerel bir SQLite dosyasında kalır.

## Ekran Görüntüleri

| Genel Bakış | Makara Envanteri | Projeler ve Maliyet |
|:---:|:---:|:---:|
| <img src="screenshots/SpoolPulse_1.png" alt="Genel Bakış: canlı yazıcı, çift nozul, AMS ve harici makaralar" width="300" /> | <img src="screenshots/SpoolPulse_2.png" alt="Makara envanteri" width="300" /> | <img src="screenshots/SpoolPulse_3.png" alt="Proje maliyeti ve önerilen satış fiyatı" width="300" /> |

## Öne Çıkan Özellikler

- **Önce Yerel Ağ (LAN-First) + isteğe bağlı Bambu Cloud:** yazıcıya yerelde ulaşılamazsa bulut üzerinden takip, eve dönünce otomatik yerel ağa geçiş.
- **Otomatik IP keşfi:** yazıcının IP'si değişirse SSDP / ağ taraması ile seri numarasından bulunur.
- **Çoklu AMS ve Harici Makara:** AMS, AMS Lite, AMS 2 Pro, AMS HT ünitelerinin hepsi ve harici makara(lar) ayrı ayrı izlenir.
- **Tekil makara kuralı:** bir fiziksel makara aynı anda yalnızca bir slota bağlanabilir (klonlama engeli).
- **AMS Auto-Refill:** baskı ortasında yedek slota geçişte gramaj iki makara arasında bölünerek, her biri kendi kg fiyatıyla düşülür.
- **Projeler ve Maliyet:** filament + elektrik (model referanslı) + ek maliyet + kâr marjı ile önerilen satış fiyatı.
- **Modele göre yazıcı ikonu:** A serisi açık kasa, X / P / H serisi kapalı kasa 3D yazıcı ikonu.
- **Her yerde çalışır:** Windows, macOS, Linux ve Docker; macOS'ta isteğe bağlı `SpoolPulse.app` ve menü çubuğu widget'ı.

## Desteklenen Yazıcılar

| Model | İkon | Çift nozul | Kabin sıcaklık sensörü | AMS tipleri | En fazla AMS ünitesi |
|---|---|:---:|:---:|---|:---:|
| X1 / X1 Carbon | Kapalı | – | ✅ | AMS, AMS 2 Pro, AMS HT | 4 |
| X1E | Kapalı | – | ✅ | AMS, AMS 2 Pro, AMS HT | 4 |
| P1P | Kapalı* | – | – | AMS, AMS 2 Pro, AMS HT | 4 |
| P1S | Kapalı | – | – | AMS, AMS 2 Pro, AMS HT | 4 |
| P2S | Kapalı | – | ✅ | AMS, AMS 2 Pro, AMS HT | 8 |
| A1 | Açık | – | – | AMS Lite; ya da AMS, AMS 2 Pro, AMS HT (firmware 01.07+, A1 hub) | 4 |
| A1 mini | Açık | – | – | AMS Lite; ya da AMS, AMS 2 Pro, AMS HT (firmware 01.07+, A1 hub) | 4 |
| H2D / H2D Pro | Kapalı | ✅ | ✅ | AMS, AMS 2 Pro, AMS HT | 12 |
| H2C | Kapalı | ✅ | ✅ | AMS, AMS 2 Pro, AMS HT | 12 |
| H2S | Kapalı | – | ✅ | AMS, AMS 2 Pro, AMS HT | 12 |
| X2D | Kapalı | ✅ | ✅ | AMS, AMS 2 Pro, AMS HT | 12 |
| Daha yeni / bilinmeyen modeller | seriye göre (A = açık) | canlı veriden | canlı veriden | canlı veriden | 4 |

\* P1P, P serisinin geri kalanı gibi kapalı (CoreXY) ikonla gösterilir.

Model şu sırayla tespit edilir: Ayarlar'daki elle seçim → yazıcının `get_version` yanıtı → Bambu Cloud cihaz listesi → seri numarası öneki (yalnızca ipucu).

## Hızlı Başlangıç

Gerekenler: **Python 3.9+** ya da Docker.

### Windows

**Kurulum sihirbazı (Python gerekmez):** [Releases](https://github.com/BugraSarac1/SpoolPulse/releases) sayfasından **`SpoolPulse-Setup.exe`** dosyasını indirip çalıştırın.

- Yalnızca sizin kullanıcınıza kurulur (yönetici izni gerekmez). Türkçe veya İngilizce kurulum, Başlat Menüsü kısayolu ve isteğe bağlı masaüstü kısayolu içerir.
- SpoolPulse arka planda çalışır; saatin yanındaki sistem tepsisinde ikonu görünür. Menüde **SpoolPulse'u Aç**, **Windows ile Başlat** ve **Çıkış** vardır.
- Tarayıcıda **http://127.0.0.1:8000** açılır. SpoolPulse zaten çalışıyorsa yeniden açmak yalnızca sayfayı açar. 8000 portu başka bir programdaysa sıradaki boş port kullanılır.
- Verileriniz `%LOCALAPPDATA%\SpoolPulse\data` klasöründe, günlükler `%LOCALAPPDATA%\SpoolPulse\logs` klasöründe durur. Kaldırıcı bu verileri silmeden önce sorar.
- Kurulum dosyası kod imzalı değil; Windows SmartScreen ilk açılışta uyarabilir: *Ek bilgi → Yine de çalıştır*.

**Kaynak koddan:**

1. [python.org](https://www.python.org/downloads/) üzerinden Python 3 kurun, **"Add python.exe to PATH"** kutusunu işaretleyin.
2. Depoyu indirin (yeşil **Code** → *Download ZIP*) ve açın.
3. **`start.bat`** dosyasına çift tıklayın.

### macOS ve Linux

```bash
git clone https://github.com/BugraSarac1/SpoolPulse.git && cd SpoolPulse
./start.sh
```

İsteğe bağlı (macOS): `./macos/install-app.sh` arka plan servisini (LaunchAgent) ve `/Applications/SpoolPulse.app`'i kurar.

- Menü çubuğunda yazıcı modeline göre açık ya da kapalı kasa yazıcı ikonu ve baskı yüzdesi görünür.
- Açılır menü bağlantı tipini gösterir: Yerel Ağ ya da Bambu Cloud.
- `./macos/uninstall-app.sh` servisi ve uygulamayı kaldırır; verileriniz korunur.

### Docker

```bash
docker compose up -d
```

Ardından **http://localhost:8000** adresini açın. Veritabanı sunucudaki `./data` klasöründe durur. `docker-compose.yml` içindeki `TZ` değerini saat diliminize ayarlayın.
Otomatik yazıcı keşfi (SSDP) Docker'ın köprü ağını geçemez: IP'yi elle girin ya da Linux'ta `network_mode: host` satırını açın.

### İlk açılış: Kurulum Sihirbazı

Başlatıcı sanal ortamı (`.venv`) kurar, bağımlılıkları yükler, sunucuyu **http://127.0.0.1:8000** adresinde başlatır ve tarayıcıyı açar.
İlk açılışta **Kurulum Sihirbazı** çıkar: Yerel Ağ (LAN), Bambu Cloud ya da Simülasyon. Her şey sonradan **Ayarlar**'dan değiştirilebilir.
Durdurmak için `Ctrl+C`. Farklı port için: `PORT=8001 ./start.sh`.

## Projeler ve Maliyet

- **Projeler** sekmesinde baskıları gruplayabilirsiniz (ör. "Figürler", "Müşteri Siparişi").
  - Her proje kartı şunları gösterir: bağlı baskılar, toplam gramaj, süre ve filament maliyeti.
  - İsteğe bağlı saatlik elektrik ücreti, ek maliyet ve kâr marjı girilirse toplam maliyet ve önerilen satış fiyatı da hesaplanır.
  - Kâr marjı için hızlı seçimler: %0, %30, %50, %100.
  - Kart üzerindeki **+ Baskı Ekle** tüm baskı geçmişini aranabilir bir listede açar. Başka projede olan baskılar etiketle gösterilir.
- **Elektrik referansı:** Ayarlar'daki **Yazıcı Modelime Göre Öner** düğmesi modelin ortalama gücünü doldurur.
  - Örnek değerler: A1 mini 95 W, A1 130 W, P1/X1 115 W, H2D/H2C/X2D 185 W.
  - Para biriminize göre referans konut kWh tarifesini de doldurur; bu değeri değiştirebilirsiniz.
  - Saatlik maliyet anlık gösterilir (ör. `~₺0,85 / saat`).
- **AMS kuralları:**
  - Bir makara aynı anda yalnızca bir slotta olabilir.
  - Boş eşleşme yoksa slot **Yeni Makara (Eşleşmedi)** olarak işaretlenir. **+ Yeni Makara Ekle** ile slotun materyal ve renginde 1000 g'lık bir makara tek tıkla eklenir.
  - **Auto-Refill:** Baskı sırasında AMS aynı materyal ve renkteki yedek slota geçerse biten makara 0 g ve "Bitti" yapılır. Kalan gramaj yedek makaradan, kendi kg fiyatıyla ayrı satır olarak düşülür.
- **Baskı Geçmişi**'nde satırların başındaki kutucuklarla birden fazla baskı seçilebilir.
  - Alttaki çubuk seçilenlerin toplam gramajını, süresini ve maliyetini gösterir.
  - **Projeye Ekle** ile seçilenler tek seferde bir projeye eklenir.
- Ana sayfadaki **Toplam Maliyet** kartı Bu Ay (varsayılan), Son 30 Gün ya da Tümü olarak gösterilebilir.

> Not: Arayüz kütüphaneleri CDN'den yüklendiği için tarayıcının internete erişimi olmalı. Yazıcıyla iletişim tamamen yerel ağda.

### Elle kurulum (isteğe bağlı)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn --factory app.main:create_app --host 127.0.0.1 --port 8000
```

### Testler

```bash
source .venv/bin/activate
pytest -q
```

### Windows kurulum dosyasını derleme

Windows'ta Python 3.9+ ve [Inno Setup 6](https://jrsoftware.org/isdl.php) ile:

```powershell
powershell -ExecutionPolicy Bypass -File windows\build-installer.ps1 -InstallDeps
```

Betik sırayla `logo.png` dosyasından `build\windows\SpoolPulse.ico` ikonunu, PyInstaller ile konsolsuz `dist\SpoolPulse\SpoolPulse.exe` dosyasını ve en son `dist\SpoolPulse-Setup.exe` kurulum dosyasını üretir.
GitHub Actions'taki [Build Windows installer](../.github/workflows/build-windows.yml) iş akışı aynısını yapar. *Actions* sekmesinden elle çalıştırılabilir; kurulum dosyası workflow artifact olarak indirilir. `v*` etiketi gönderildiğinde (örn. `v1.2.0`) `SpoolPulse-Setup.exe` o etiketin GitHub Release sayfasına da eklenir.

## Simülasyon Modu (yazıcı bilgisi yokken)

IP / Seri No / Access Code girilmemişse uygulama otomatik olarak **Simülasyon Modu**'nda açılır:

- Üst barda mor **"Simülasyon Modu Aktif"** rozeti vardır; tıklayınca **Simülasyon Kontrol Paneli** açılır:
  - **Örnek Baskı Başlat (Hızlı 15 sn)** – gerçek formatta bir `.gcode.3mf` üretilir, gerçek parser'dan geçer, canlı ilerleme akar, bitince gramaj makaradan düşülür.
  - **5 Renkli Örnek Baskı (4 AMS + 1 Harici)** – boş slotlara/harici makaraya varsayılan filament takar, 5 filamentli gerçek formatta
    `.3mf` üretir, yazıcı gibi `project_file` + `ams_mapping = [0, 1, 2, 3, 254]` yankılar, baskı boyunca `tray_now` renkler arasında gezer;
    bitince 5 makaradan ayrı ayrı gramaj düşülür.
  - **Renk kombinasyonu seçici** – 1-5 renk, harici makaralı / harici makarasız (ör. 2 renk = 1 AMS + Harici ya da 2 AMS).
    Slotlar rastgele ve bitişik olmayabilir (A1 + A3), filament sırası karışık eşlenir.
  - **Elektrik Kesintisi (Devam Et / İptal / Kurtarma Yok)** – baskı sürerken yazıcının elektriği kesilir: bağlantı kopar, açılışta AMS bir an
    boş ve durum IDLE %0 görünür, kurtarma ekranı (PAUSE) gelir; sonra baskı kaldığı yerden devam eder, iptal edilir ya da boşta kalır.
  - **Baskıyı %40'ta İptal Et (Fail)** – devam eden baskıyı (yoksa yenisini başlatıp) %40'ta iptal eder; gramajın %40'ı düşülür.
  - **AMS Slot Rengini Değiştir** – bir slotun (veya "Harici" seçiliyse harici makaranın) materyal/rengini değiştirir; akıllı eşleştirme devreye girer (otomatik bağlama / "Seçim Gerekli" / "Eşleşme Yok").
- Her simüle baskıdan önce yazıcının eski `FINISH` sinyalini tekrar yayınlama davranışı da taklit edilir (durum makinesi bunu yok sayar).
- İlk açılışta örnek makaralar (Siyah PLA 1000 g, Siyah PETG 850 g, Beyaz PLA 620 g, Turuncu PLA 400 g, Mavi PLA 120 g – kritik stok) ve örnek baskı geçmişi eklenir.
  Gerçek kullanıma geçerken **Ayarlar → Örnek Verileri Temizle** ile silebilirsiniz (kendi eklediğiniz kayıtlara dokunmaz).

## Gerçek Yazıcıya Bağlanma

1. Yazıcıda yerel ağ erişimini açın: Ayarlar → Ağ → **LAN Only Mode**. Yeni firmware sürümlerinde üçüncü parti yazılımların
   MQTT/FTPS erişimi için ayrıca **Developer Mode** seçeneğinin de açık olması gerekebilir.
2. Gerekli bilgileri yazıcı ekranından alın:
   - **IP adresi**: Ayarlar → WLAN / Ağ
   - **Access Code** (8 haneli): Ayarlar → WLAN / Ağ (LAN bölümü)
   - **Seri Numarası (SN)**: Ayarlar → Cihaz (veya Bambu Studio → Cihaz)
3. Uygulamada **Ayarlar** sekmesine girin, IP / SN / Access Code alanlarını doldurun.
4. **Bağlantıyı Test Et**'e basın. MQTT (8883) ve FTPS (990) ayrı ayrı test edilir; hata olursa Türkçe tanı mesajı görünür
   (ör. "Access Code hatalı", "IP adresine ulaşılamadı", "Bağlantı başarılı ancak rapor gelmedi – Seri Numarası hatalı olabilir").
5. **Simülasyon Modu** anahtarını kapatıp **Kaydet**'e basın. Üst barda bağlantı rozeti yeşil **"Bağlı"** olmalı.
6. **Ayarlar → Örnek Verileri Temizle** ile örnek verileri silin ve **Makaralar** sekmesinden kendi makaralarınızı ekleyin.

Alternatif olarak bilgileri `.env` dosyasına da yazabilirsiniz (`.env.example`'ı kopyalayın). Arayüzde girilen değerler önceliklidir.

## Hibrit Bağlantı: Önce Yerel Ağ, Ulaşılamazsa Bambu Cloud

Okuldayken / ev ağı dışındayken de canlı durum ve geçmiş takip edilir.

1. **Ayarlar → Bambu Cloud Hesabı** bölümünden e-posta + şifre ile giriş yapın. Bambu e-postanıza 6 haneli kod
   gönderirse (ya da hesapta doğrulayıcı uygulamalı 2FA açıksa) kodu aynı bölüme girin.
   **Şifre saklanmaz**: veritabanına yalnızca oturum token'ı (~90 gün geçerli), kullanıcı kimliği (`uid`) ve
   gösterim için e-posta yazılır. JSON dışa aktarımında token `***` olarak maskelenir. **Çıkış Yap** hepsini siler.
2. Bağlanırken önce kayıtlı IP'nin 8883 portu ~3 sn yoklanır. Ulaşılamazsa `us.mqtt.bambulab.com:8883`'e
   (`u_<uid>` / token, sertifika doğrulamalı TLS) bağlanılır ve aynı `device/<SN>/report` konusu dinlenir.
3. Buluttayken 2 dakikada bir yerel IP yoklanır; eve dönünce bağlantı sessizce yerel ağa geçer. Bu sırada yazıcının
   IP'si değişmişse yalnızca SSDP yayınları pasif olarak dinlenir (okul / iş ağında port taraması yapılmaz).
4. Üst bardaki rozet: **Bağlı (Yerel)** veya **Bağlı (Bulut)**.
5. Ev ağı dışında FTPS (990) çalışmaz. Bunun yerine önizleme görseli (`cover`), gramaj (`weight`) ve AMS eşleşmesi
   (`amsDetailMapping`) Bambu Cloud HTTPS API'sinden (`my/tasks`) alınır. Bu senkronizasyon 5 dakikada bir çalışır ve
   ağ 8883'ü engellese bile HTTPS (443) üzerinden çalışmaya devam eder:
   - bitmiş / iptal edilmiş baskılar geçmişe eklenir ve makaralardan düşülür (iptalde süreyle orantılı),
   - görseli ya da gramajı eksik kalan kayıtlar tamamlanır,
   - canlı bağlantı yokken "yazdırılıyor" kalmış kayıt buluttaki sonuca göre kapatılır,
   - mükerrer kayıt oluşmaz: bulut görev kimliği, zaman aralığı çakışması ve ad + başlangıç zamanı kontrol edilir
     (silinen baskılar geri gelmez). Takip başlamadan önceki eski bulut geçmişi içe aktarılmaz.
   "Buluttan Geçmişi Senkronize Et" düğmesiyle de elle başlatılabilir.

> ⚠️ Bulut modu için yazıcının Bambu hesabınıza bağlı olması ve **LAN Only Mode'un kapalı** olması gerekir
> (LAN Only'de yazıcı buluta hiç bağlanmaz, yalnızca yerel bağlantı çalışır). Bambu Cloud API'si resmî olarak
> belgelenmemiştir (topluluk belgeleri: OpenBambuAPI, ha-bambulab); Bambu değişiklik yaparsa giriş akışı etkilenebilir.

## Nasıl Çalışır?

### Veri hattı
```
MQTT raporu (veya simülatör) ─► delta birleştirme ─► AMS senkronizasyonu + akıllı eşleştirme
                                                  └─► durum makinesi ─► baskı kaydı / gramaj düşümü ─► SSE ─► arayüz
                                    RUNNING başında ─► FTPS ile aktif .3mf indir ─► parser ─► gramaj + önizleme
```

- **MQTT**: `8883` TLS (sertifika doğrulaması kapalı – yazıcı self-signed), kullanıcı `bblp`, şifre Access Code,
  `device/{SN}/report` aboneliği, bağlanınca `pushall`. Kopmada üstel geri çekilme (1 s → 2 s → … → 60 s) ile yeniden bağlanır.
  P1/A1 serisinin gönderdiği kısmi (delta) raporlar son bilinen durumla birleştirilir.
- **Implicit FTPS**: `990` portu, `ftplib.FTP_TLS` alt sınıfı; soket `connect` anında TLS ile sarılır ve veri kanalı kontrol kanalının
  TLS oturumunu yeniden kullanır (Bambu firmware'inin istediği "session reuse").
- **Durum makinesi**: Bir baskı ancak bu oturumda **önce `RUNNING` görüldükten sonra** gelen `FINISH`/`FAILED` ile kesinleşir.
  Bağlanır bağlanmaz gelen eski `FINISH` yok sayılır. Uygulama baskı sırasında yeniden başlarsa yarım kalan kaydı sahiplenir.
- **Gramaj düşümü**: `FINISH` → `slice_info.config`'teki net gramaj; `FAILED`/iptal → son ilerleme yüzdesiyle orantılı gramaj.
  Her filament satırı ne kadar düşüldüğünü (`deducted_g`) saklar; makara değiştirme, elle düzeltme ve silme işlemleri tutarlı iade yapar.
- **Akıllı eşleştirme**: AMS `tray_type` + `tray_color` değişince aynı materyal ailesindeki aktif makaralar arasında **CIEDE2000** renk farkı
  (tolerans Ayarlar'dan, varsayılan ΔE 20) ile arama yapılır. Tek aday → otomatik bağlanır; birden fazla yakın aday → sarı
  **"Seçim Gerekli"**; aday yok → **"Eşleşme Yok"**. Başka slotta takılı makaralar ikinci planda tutulur.
- **Çok renkli baskı / Harici Makara**: `.3mf`'teki plakanın **tüm** filamentleri (`filament_id`, tür, renk, `used_g`/`used_m` –
  model + flush + temizleme kulesi toplamı) ayrı satır olarak tutulur. Her satır yazıcının `ams_mapping` (çift nozulda `ams_mapping2`)
  değeriyle fiziksel slota bağlanır: `0..15` → AMS A1…D4, `254` → **Harici Makara** (`vt_tray`; çift nozullu X2D/H2D'de `vir_slot` 254/255).
  Eşleme yoksa (elle yüklenen .3mf, eski firmware) her satır AMS + harici makara arasında **materyal + en yakın renk** ile, mümkünse
  farklı slotlara dağıtılarak eşlenir. `FINISH`'te her makaradan kendi gramajı, `FAILED`'da son yüzdeyle orantılı gramaj düşülür.
  Eşleşmeyen satır tek başına **"Atanmamış"** kalır (diğerleri yine düşülür); baskı detayındaki öneri butonuyla tek tıkla atanır
  (`POST /api/jobs/{id}/filaments/{satır}/assign`). Ana sayfada AMS'in yanında ayrı **Harici Makara** kartı vardır; yazıcı
  ekranından tür/renk seçilmemiş olsa bile makara elle bağlanabilir.
- **Elektrik kesintisi**: Yazıcı açılırken bir an IDLE/FAILED bildirirse kayıt geçici olarak orantılı gramajla kapanır; 24 saat içinde aynı
  baskı kaldığı yüzdeden RUNNING olursa **aynı kayıt yeniden açılır**, düşülen gramaj iade edilir ve bitişte her makaradan bir kez düşülür
  (yeni kayıt / çift düşüm olmaz). Kurtarma ekranındaki %0 ilerlemeyi sıfırlamaz. `ams_mapping` ve kullanılan tepsiler baskı kaydında da
  saklanır; bilgisayar da kapanıp uygulama yeniden açılırsa eşleme kaybolmaz. Açılışta AMS tepsileri bir an boş görünürse elle yapılmış
  makara seçimleri aynı tür + renk geri gelince geri yüklenir. Yazıcının açık `FINISH`'iyle kapanmış baskı asla yeniden açılmaz; aynı dosya
  %0'dan yeniden basılırsa yeni kayıt olur.
- **Atanmamış Baskılar**: Makarası belirlenemeyen (veya .3mf verisi alınamayan) baskılar kaybolmaz; "Atanmamış" kuyruğuna düşer,
  Genel Bakış'ta uyarı bandı çıkar. Baskı detayından makara seçip gramajı düzelterek atayabilirsiniz.
- **FTPS Senkronizasyonu**: Baskı Geçmişi'ndeki **"Yazıcıyla Senkronize Et (FTPS)"** yazıcının kök, `/cache` ve `/model` dizinlerindeki
  `.3mf` dosyalarından henüz kaydı olmayanları (en fazla 10 yeni dosya) tamamlanmış baskı olarak içe aktarır. Kartta gönderilip hiç basılmamış
  dosyalar da gelebilir; gereksizleri silerken "gramajı iade et" seçeneğini kullanın.
- **Otomatik senkronizasyon**: Uygulama açılınca ve MQTT bağlanınca aynı tarama arka planda çalışır. Kayıt kontrolü **dosya adı + mtime** iledir.
  Yalnızca takip başladıktan sonraki dosyalara bakar; SD karttaki daha eski dosyalar sadece elle senkronizasyonla alınır. Silinen baskılar geri gelmez.
- **Baskı kimliği**: Baskılar ada göre değil yazıcının `subtask_id` değerine göre ayrılır; aynı dosyanın yeniden basımı ayrı kayıttır.
  Uygulama kapalıyken biten baskının bitişi, son bilinen kalan süreye (yoksa 3MF tahminine) göre hesaplanır ve notlarda belirtilir.
- **Yazıcı IP keşfi**: Kayıtlı IP'ye açılışta 1, kopmadan sonra art arda 2 denemede ulaşılamazsa yazıcı seri numarasından aranır: önce SSDP (UDP 2021/1990),
  sonra `/24` ağında 8883 taraması (yazıcı kapalıyken en fazla 10 dakikada bir). Yeni IP veritabanına (tanımlıysa `.env`'e de) yazılır, bağlantı sunucu yeniden başlamadan taşınır.
  Her aday TLS sertifikasındaki seri numarasıyla doğrulanır; Access Code tanınmayan cihaza gönderilmez.
  Elle: Ayarlar → **Yazıcıyı Ağda Bul** ya da `python -m app.services.discovery [--scan]`.
- **Saat**: Veritabanı ve API her zaman UTC (`2026-12-14T08:10:17Z`), arayüz ve aylık istatistikler bilgisayarın saat dilimiyle (`BAMBU_TIMEZONE` ile değiştirilebilir).

## Klasör Yapısı

```
app/
  main.py                 FastAPI uygulama fabrikası (create_app)
  config.py               yollar, .env
  database.py             SQLite / SQLAlchemy
  models.py               Spool, PrintJob, JobFilament, AmsSlot, Setting
  schemas.py              Pydantic v2 şemaları
  context.py              bağımlılık enjeksiyonu
  api/                    spools, jobs, projects, printer (SSE, AMS, simülasyon), settings, stats
  services/
    mqtt_client.py        MQTT/TLS istemcisi + backoff + bağlantı testi
    discovery.py          yazıcı IP keşfi (SSDP + ağ taraması)
    ftps_client.py        Implicit FTPS istemcisi + bağlantı testi
    threemf_parser.py     .3mf ayrıştırıcı + thumbnail kaydı
    threemf_builder.py    gerçek formatta örnek .3mf üretici (simülasyon/test)
    matcher.py            CIEDE2000 + materyal eşleştirme
    ams.py                AMS slot senkronizasyonu
    print_tracker.py      durum makinesi
    print_history.py      "bu baskı zaten kayıtlı mı?" kontrolü
    jobs.py               baskı kaydı ve gramaj muhasebesi
    simulator.py          sahte yazıcı
    printer_manager.py    gerçek/simülasyon orkestrasyonu
    printer_models.py     yazıcı modeli tespiti ve yetenekleri
    bambu_cloud.py        Bambu Cloud giriş / görev / cihaz API istemcisi
    projects.py           proje maliyeti ve önerilen satış fiyatı
    seed.py               örnek veriler
  static/                 index.html, app.js, i18n.js, i18n/en.json, styles.css
tests/                    pytest testleri
windows/                  Windows tepsi başlatıcısı (launcher.py), PyInstaller spec, Inno Setup kurulum betiği
data/                     SQLite veritabanı ve thumbnail'ler (otomatik oluşur; Windows kurulumunda %LOCALAPPDATA%\SpoolPulse\data)
```

## Yedekleme

Ayarlar → **SQLite Yedeği İndir** (tam veritabanı) veya **JSON Dışa Aktar**. Veritabanı dosyası: `data/bambu_tracker.db`, Windows kurulumunda `%LOCALAPPDATA%\SpoolPulse\data\bambu_tracker.db` (eski kurulumların verisi korunsun diye dosya adı değiştirilmedi).
JSON dışa aktarımında Access Code maskelenir.

## Sorun Giderme

| Belirti | Çözüm |
|---|---|
| "Yetkisiz: Access Code hatalı" | Yazıcı ekranındaki güncel kodu girin (kod yenilenmiş olabilir); LAN Only / Developer Mode açık mı kontrol edin. |
| "Zaman aşımı" | IP değiştiyse uygulama kendisi bulur (yaklaşık 1 dk). Bulamazsa bilgisayar ve yazıcı aynı ağda olmalı. |
| "Rapor gelmedi" | Seri numarası hatalı olabilir (büyük harf, boşluksuz). |
| Baskı "Atanmamış" düştü | AMS slotunda makara seçilmemiş veya .3mf indirilemedi; baskı detayından makara seçin. |
| Arayüz stilsiz | Tarayıcının CDN'lere (cdn.tailwindcss.com, jsdelivr, unpkg) erişimi olmalı. |

## Feragatname ve Lisans

**Resmi olmayan topluluk projesidir. Bambu Lab ile bağlantılı değildir, Bambu Lab tarafından onaylanmamış veya desteklenmemektedir.**
*Unofficial community project. Not affiliated with, endorsed by, or sponsored by Bambu Lab.*
Yazıcı iletişimi topluluk tersine mühendisliğine dayanır; kullanım sorumluluğu size aittir. "Bambu Lab" ve model adları sahiplerinin ticari markalarıdır.

[MIT Lisansı](../LICENSE) ile yayımlanmıştır.
