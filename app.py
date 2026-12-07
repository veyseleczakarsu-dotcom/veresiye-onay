# -*- coding: utf-8 -*-
"""
Eczane Veresiye Onay Programı
-----------------------------
Sadece Python'un kendi kütüphaneleriyle çalışır (ek kurulum gerekmez).
Çalıştırma:  python app.py   (veya baslat.bat dosyasına çift tıklayın)
Tarayıcıda:  http://127.0.0.1:8765
"""
import base64
import configparser
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from http import cookies

if getattr(sys, "frozen", False):
    # exe olarak çalışıyor: veriler exe'nin yanında, arayüz dosyaları exe'nin içinde
    BASE = os.path.dirname(os.path.abspath(sys.executable))
    PAKET = getattr(sys, "_MEIPASS", BASE)
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
    PAKET = BASE
# Kayıtlar programın nerede durduğundan bağımsız, SABİT bir klasörde tutulur.
# Böylece programın yeni sürümü başka klasöre açılsa ya da exe'ye geçilse de aynı kayıtlar kullanılır.
ANA_VERI_DIR = os.environ.get("VERESIYE_VERI") or os.path.join(os.path.expanduser("~"), "VeresiyeOnay")
# Deneme ortamı: gerçek kayıtlardan tamamen ayrı bir klasör (ANA_VERI_DIR/deneme). SMS gitmez.
DENEME = os.environ.get("VERESIYE_DENEME") == "1"
DENEME_DIR = os.path.join(ANA_VERI_DIR, "deneme")
DENEME_SIL_ISARETI = os.path.join(ANA_VERI_DIR, "deneme_silinecek")
VERI_DIR = DENEME_DIR if DENEME else ANA_VERI_DIR
os.makedirs(VERI_DIR, exist_ok=True)
DB_PATH = os.path.join(VERI_DIR, "veresiye.db")
CFG_PATH = os.path.join(VERI_DIR, "ayarlar.ini")
SMS_LOG = os.path.join(VERI_DIR, "sms_kayit.txt")
YEDEK_DIR = os.path.join(VERI_DIR, "yedekler")
STATIC_DIR = os.path.join(PAKET, "arayuz")


def _db_ozet(yol):
    """Bir veritabanı dosyasındaki hasta/işlem sayısı; okunamazsa None."""
    try:
        c = sqlite3.connect(f"file:{yol}?mode=ro", uri=True, timeout=2)
        try:
            h = c.execute("SELECT COUNT(*) FROM hasta").fetchone()[0]
            i = c.execute("SELECT COUNT(*) FROM islem").fetchone()[0]
            son = c.execute("SELECT MAX(zaman) FROM denetim").fetchone()[0]
            ornek = [r[0] for r in c.execute("SELECT ad_soyad FROM hasta ORDER BY id LIMIT 5")]
        finally:
            c.close()
        return {"yol": yol, "hasta": h, "islem": i, "son_kayit": son, "ornek_hastalar": ornek}
    except Exception:
        return None


def _eski_kurulumdan_tasi():
    """Sabit klasörde kayıt yoksa, programın yanında (eski yöntem) duran kayıtları KOPYALAR. Eski dosyalar silinmez."""
    if os.path.exists(DB_PATH):
        return
    for ad in ("veresiye.db", "ayarlar.ini", "sms_kayit.txt"):
        eski = os.path.join(BASE, ad)
        if os.path.isfile(eski) and not os.path.exists(os.path.join(VERI_DIR, ad)):
            shutil.copy2(eski, os.path.join(VERI_DIR, ad))


_eski_kurulumdan_tasi()

# Pencereli exe'de konsol yok; hata yazıları kaybolmasın diye dosyaya yazılır
if sys.stdout is None or sys.stderr is None:
    _log = open(os.path.join(VERI_DIR, "program_kayit.txt"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log

LOCK = threading.RLock()
SESSIONS = {}  # token -> {"pid": int, "son": float}

VARSAYILAN_AYARLAR = """\
; Eczane Veresiye Onay Programı ayarları
; Bu dosyayı Not Defteri ile açıp düzenleyebilirsiniz. Değişiklikten sonra programı yeniden başlatın.

[genel]
eczane_adi = Eczanemiz
port = 8765
; evet yaparsanız aynı ağdaki diğer bilgisayarlar da (ör. ikinci kasa) programa bağlanabilir
dis_erisim = hayir
; bu kadar dakika işlem yapılmazsa personel oturumu kapanır (başkasının adına işlem yapılmasın diye)
oturum_zaman_asimi_dakika = 15
; program açıkken kaç saatte bir otomatik yedek alınsın
yedek_saat_araligi = 6
; yedeklerin ayrıca kopyalanacağı ikinci klasör (USB bellek, OneDrive/Google Drive klasörü vb.). Boşsa kopyalanmaz.
ek_yedek_klasoru =

[sms]
; sahte       : SMS gönderilmez, kod ekranda ve sms_kayit.txt dosyasında görünür (TEST İÇİN)
; netgsm      : Netgsm hesabı ile gerçek SMS
; iletimerkezi: İleti Merkezi hesabı ile gerçek SMS
saglayici = sahte
kod_suresi_dakika = 5
en_fazla_deneme = 3
tekrar_gonderme_bekleme_saniye = 2
; bir işlem için en fazla kaç kez kod gönderilebilir
islem_basina_en_fazla_sms = 5
; hastanın yetkili yakını onay verince hastanın kendisine de bilgi SMS'i gitsin mi (evet/hayir)
yakin_isleminde_hastaya_bilgi = evet

[netgsm]
kullanici_kodu =
sifre =
; Netgsm'de onaylı SMS başlığınız (gönderici adı)
baslik =

[guncelleme]
; Program açılınca yeni sürüm var mı diye bakar, varsa indirip doğrular ve bir sonraki açılışta yeni sürüm çalışır.
otomatik = evet
; Güncellemelerin yayınlandığı GitHub deposu (kullanici/depo)
depo = veyseleczakarsu-dotcom/veresiye-onay
; kaç dakikada bir yeni sürüme bakılsın (en az 5)
kontrol_araligi_dakika = 10

[iletimerkezi]
api_key =
api_secret =
baslik =

[eposta]
; Her gün kayıtların özeti (hasta bilgisi olmadan, sadece sayılar ve zincir özeti) bu adrese e-postayla gider.
; Programda Yönetim > Günlük kayıt özeti e-postası bölümünden ayarlanır.
adres =
uygulama_sifresi =
alici =
sunucu = smtp.gmail.com
port = 587
saat = 19
"""


# ----------------------------------------------------------------- yardımcılar
def simdi():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def pin_hash(pin, tuz):
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(tuz), 120_000).hex()


def telefon_duzelt(t):
    d = re.sub(r"\D", "", t or "")
    if d.startswith("90") and len(d) == 12:
        d = d[2:]
    if d.startswith("0") and len(d) == 11:
        d = d[1:]
    if not (len(d) == 10 and d.startswith("5")):
        raise ApiHata("Telefon numarası geçersiz. 05XX XXX XX XX biçiminde cep telefonu girin.")
    return d


def telefon_goster(d):
    return f"0{d[0:3]} {d[3:6]} {d[6:8]} {d[8:10]}" if d and len(d) == 10 and d.isdigit() else esc(d or "")


class ApiHata(Exception):
    def __init__(self, mesaj, kod=400):
        super().__init__(mesaj)
        self.mesaj = mesaj
        self.kod = kod


def ayarlari_yukle():
    if not os.path.exists(CFG_PATH):
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            f.write(VARSAYILAN_AYARLAR)
    c = configparser.ConfigParser(interpolation=None)  # şifrelerde % olabilir
    c.read_string(VARSAYILAN_AYARLAR)
    c.read(CFG_PATH, encoding="utf-8")
    return c


def _ayar_tasi(bolum, anahtar, eski, yeni):
    """Kullanıcının ayarlar.ini dosyasında eski varsayılan değer duruyorsa yenisiyle değiştirir (yorumlar korunur)."""
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            metin = f.read()
    except OSError:
        return
    desen = re.compile(rf"^(\s*{re.escape(anahtar)}\s*=\s*){re.escape(eski)}[ \t]*$", re.M)
    yeni_metin, n = desen.subn(lambda m: m.group(1) + yeni, metin)
    if n:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            f.write(yeni_metin)


ayarlari_yukle()
_ayar_tasi("sms", "tekrar_gonderme_bekleme_saniye", "60", "2")  # 1.0.8: kullanıcı isteğiyle 60 sn -> 2 sn
CFG = ayarlari_yukle()
if DENEME:  # deneme ortamında asla gerçek SMS gitmez, güncelleme yapılmaz
    CFG.set("sms", "saglayici", "sahte")
    CFG.set("guncelleme", "otomatik", "hayir")
OTURUM_SURESI = CFG.getint("genel", "oturum_zaman_asimi_dakika") * 60


def test_modu():
    return CFG.get("sms", "saglayici").strip().lower() == "sahte"


def gercek_sms_sart():
    """Gerçek kayıtlarda test modu (SMS gitmeyen mod) yasak: SMS gitmeden veresiye/ödeme yapılamaz."""
    if test_modu() and not DENEME:
        raise ApiHata("SMS ayarı yapılmamış (test modu). Gerçek kayıtlarda SMS gitmeden işlem yapılamaz. Netgsm "
                      "bilgilerini Yönetim > SMS ayarları bölümüne yazın. Denemek için Yönetim > "
                      "Deneme ortamını kullanın.", 403)


def tc_dogru(tc):
    if not re.fullmatch(r"[1-9]\d{10}", tc):
        return False
    d = [int(c) for c in tc]
    return (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10 == d[9] and sum(d[:10]) % 10 == d[10]


# ----------------------------------------------------------------- veritabanı
SEMA = """
CREATE TABLE IF NOT EXISTS personel(
  id INTEGER PRIMARY KEY, ad TEXT NOT NULL, pin_tuz TEXT NOT NULL, pin_hash TEXT NOT NULL,
  yonetici INTEGER NOT NULL DEFAULT 0, aktif INTEGER NOT NULL DEFAULT 1, olusturma TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS hasta(
  id INTEGER PRIMARY KEY, ad_soyad TEXT NOT NULL, telefon TEXT NOT NULL UNIQUE,
  aydinlatma_zamani TEXT, olusturma TEXT NOT NULL, olusturan_id INTEGER REFERENCES personel(id),
  tc_kimlik TEXT, kimlik_goruldu INTEGER NOT NULL DEFAULT 0, aktif INTEGER NOT NULL DEFAULT 1);

CREATE TABLE IF NOT EXISTS ilac(barkod TEXT PRIMARY KEY, ad TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS islem(
  id INTEGER PRIMARY KEY,
  hasta_id INTEGER NOT NULL REFERENCES hasta(id),
  personel_id INTEGER NOT NULL REFERENCES personel(id),
  durum TEXT NOT NULL DEFAULT 'bekliyor',   -- bekliyor | onaylandi | iptal
  olusturma TEXT NOT NULL,
  onay_zamani TEXT, onaylayan_id INTEGER REFERENCES personel(id),
  odeme_zamani TEXT, odeme_personel_id INTEGER REFERENCES personel(id), odeme_notu TEXT,
  iptal_zamani TEXT, iptal_eden_id INTEGER REFERENCES personel(id),
  notlar TEXT, ithal_id INTEGER, eski_no INTEGER,
  onay_ad TEXT, onay_tc TEXT, onay_telefon TEXT);  -- onay anındaki hasta kimliği (sonradan değişmez)

CREATE TABLE IF NOT EXISTS islem_kalem(
  id INTEGER PRIMARY KEY, islem_id INTEGER NOT NULL REFERENCES islem(id),
  barkod TEXT, ilac_adi TEXT NOT NULL, adet INTEGER NOT NULL, seri_no TEXT, skt TEXT, parti_no TEXT);

CREATE TABLE IF NOT EXISTS otp(
  id INTEGER PRIMARY KEY, islem_id INTEGER NOT NULL REFERENCES islem(id),
  telefon TEXT NOT NULL, mesaj TEXT NOT NULL,
  kod_tuz TEXT NOT NULL, kod_hash TEXT NOT NULL,
  gonderim TEXT NOT NULL, gonderim_ts REAL NOT NULL, son_gecerlilik_ts REAL NOT NULL,
  deneme INTEGER NOT NULL DEFAULT 0,
  durum TEXT NOT NULL DEFAULT 'aktif',      -- aktif | kullanildi | gecersiz
  saglayici TEXT, saglayici_ref TEXT, saglayici_yanit TEXT,
  teslim_durumu TEXT, teslim_zamani TEXT,
  yakin_id INTEGER,   -- 1.0.34: doluysa kod hastanın yetkili yakınına gitti
  teslim_alan TEXT);  -- 1.0.35: hasta yerine gelen (tek seferlik) kişi {ad, telefon}; kod yine hastaya gider

-- Başka bir kayıt dosyasından birleştirilen veriler
CREATE TABLE IF NOT EXISTS ithal(
  id INTEGER PRIMARY KEY, zaman TEXT NOT NULL, kaynak TEXT NOT NULL, kaynak_son_hash TEXT NOT NULL,
  kaynak_zincir_saglam INTEGER NOT NULL, ozet TEXT NOT NULL, kaynak_ilk_hash TEXT);
-- Kaynak dosyanın denetim kayıtları, kendi hash'leriyle birebir (kendi içinde doğrulanabilir)
CREATE TABLE IF NOT EXISTS ithal_denetim(
  id INTEGER PRIMARY KEY, ithal_id INTEGER NOT NULL REFERENCES ithal(id), eski_id INTEGER NOT NULL,
  zaman TEXT NOT NULL, personel_id INTEGER, personel_adi TEXT, olay TEXT NOT NULL,
  eski_islem_id INTEGER, islem_id INTEGER, veri TEXT NOT NULL, onceki_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS ithal_denetim_degismez BEFORE UPDATE ON ithal_denetim
  BEGIN SELECT RAISE(ABORT, 'Aktarilan denetim kaydi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS ithal_denetim_silinmez BEFORE DELETE ON ithal_denetim
  BEGIN SELECT RAISE(ABORT, 'Aktarilan denetim kaydi silinemez'); END;

-- Kısmi ödemeler: tutar tutulmaz, sadece kısmi ödeme yapıldığı, zamanı, personeli ve notu
CREATE TABLE IF NOT EXISTS kismi_odeme(
  id INTEGER PRIMARY KEY, islem_id INTEGER NOT NULL REFERENCES islem(id), zaman TEXT NOT NULL,
  personel_id INTEGER REFERENCES personel(id), notu TEXT, tutar TEXT,
  kalem_id INTEGER REFERENCES islem_kalem(id));  -- 1.0.33: doluysa bu kısmi ödeme o ilaca (satıra) ait
CREATE TRIGGER IF NOT EXISTS kismi_odeme_degismez BEFORE UPDATE ON kismi_odeme
  BEGIN SELECT RAISE(ABORT, 'Kismi odeme kaydi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS kismi_odeme_silinmez BEFORE DELETE ON kismi_odeme
  BEGIN SELECT RAISE(ABORT, 'Kismi odeme kaydi silinemez'); END;
-- Yanlış girilen kısmi ödemenin geri alınması: asıl kayıt silinmez, yanına (hasta onaylı) geri alma kaydı eklenir
CREATE TABLE IF NOT EXISTS kismi_iptal(
  id INTEGER PRIMARY KEY, kismi_id INTEGER NOT NULL UNIQUE REFERENCES kismi_odeme(id), zaman TEXT NOT NULL,
  personel_id INTEGER REFERENCES personel(id), sebep TEXT, talep_id INTEGER);
CREATE TRIGGER IF NOT EXISTS kismi_iptal_degismez BEFORE UPDATE ON kismi_iptal
  BEGIN SELECT RAISE(ABORT, 'Kismi odeme geri alma kaydi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS kismi_iptal_silinmez BEFORE DELETE ON kismi_iptal
  BEGIN SELECT RAISE(ABORT, 'Kismi odeme geri alma kaydi silinemez'); END;
-- 1.0.33: ilaç ilaç ödeme. Bir veresiyenin tek bir ilacı (satırı) hastanın onayladığı talep ile "ödendi" olur.
-- Asıl kayıt silinmez; yanlışsa yanına (hasta onaylı) geri alma kaydı eklenir.
CREATE TABLE IF NOT EXISTS kalem_odeme(
  id INTEGER PRIMARY KEY, kalem_id INTEGER NOT NULL REFERENCES islem_kalem(id), islem_id INTEGER NOT NULL REFERENCES islem(id),
  zaman TEXT NOT NULL, personel_id INTEGER REFERENCES personel(id), notu TEXT, talep_id INTEGER);
CREATE TRIGGER IF NOT EXISTS kalem_odeme_degismez BEFORE UPDATE ON kalem_odeme
  BEGIN SELECT RAISE(ABORT, 'Ilac odeme kaydi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS kalem_odeme_silinmez BEFORE DELETE ON kalem_odeme
  BEGIN SELECT RAISE(ABORT, 'Ilac odeme kaydi silinemez'); END;
CREATE TABLE IF NOT EXISTS kalem_odeme_iptal(
  id INTEGER PRIMARY KEY, kalem_odeme_id INTEGER NOT NULL UNIQUE REFERENCES kalem_odeme(id), zaman TEXT NOT NULL,
  personel_id INTEGER REFERENCES personel(id), sebep TEXT, talep_id INTEGER, geri_alma_id INTEGER);
CREATE TRIGGER IF NOT EXISTS kalem_odeme_iptal_degismez BEFORE UPDATE ON kalem_odeme_iptal
  BEGIN SELECT RAISE(ABORT, 'Ilac odemesi geri alma kaydi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS kalem_odeme_iptal_silinmez BEFORE DELETE ON kalem_odeme_iptal
  BEGIN SELECT RAISE(ABORT, 'Ilac odemesi geri alma kaydi silinemez'); END;

-- 1.0.34: hastanın yetkili yakını (eşi, çocuğu vb.). Yetki hastanın kendi telefonuna giden kodla bir kez verilir;
-- sonra yakın gelince kod yakının telefonuna gider. Onaylı yakının kimliği değişmez, sadece yetkisi kaldırılabilir.
CREATE TABLE IF NOT EXISTS yakin(
  id INTEGER PRIMARY KEY, hasta_id INTEGER NOT NULL REFERENCES hasta(id), ad TEXT NOT NULL, yakinlik TEXT NOT NULL,
  telefon TEXT NOT NULL, durum TEXT NOT NULL DEFAULT 'bekliyor',  -- bekliyor | aktif | gecersiz | kaldirildi
  olusturma TEXT NOT NULL, personel_id INTEGER REFERENCES personel(id), kod_tuz TEXT, kod_hash TEXT, gonderim_ts REAL,
  son_gecerlilik_ts REAL, deneme INTEGER NOT NULL DEFAULT 0, sms_sayisi INTEGER NOT NULL DEFAULT 1, saglayici TEXT,
  saglayici_ref TEXT, mesaj TEXT, hasta_telefon TEXT, onay_zamani TEXT, onaylayan_id INTEGER,
  kaldirma_zamani TEXT, kaldiran_id INTEGER, kaldirma_sebep TEXT, ithal_id INTEGER);
CREATE TRIGGER IF NOT EXISTS yakin_silinmez BEFORE DELETE ON yakin
  BEGIN SELECT RAISE(ABORT, 'Yakin kaydi silinemez'); END;
CREATE TRIGGER IF NOT EXISTS yakin_kilidi BEFORE UPDATE ON yakin
  WHEN OLD.durum IN ('aktif', 'kaldirildi') AND (OLD.durum = 'kaldirildi' OR NEW.durum NOT IN ('aktif', 'kaldirildi')
    OR NEW.hasta_id IS NOT OLD.hasta_id OR NEW.ad IS NOT OLD.ad OR NEW.yakinlik IS NOT OLD.yakinlik
    OR NEW.telefon IS NOT OLD.telefon OR NEW.kod_hash IS NOT OLD.kod_hash OR NEW.onay_zamani IS NOT OLD.onay_zamani
    OR NEW.saglayici_ref IS NOT OLD.saglayici_ref OR NEW.mesaj IS NOT OLD.mesaj OR NEW.hasta_telefon IS NOT OLD.hasta_telefon
    OR NEW.olusturma IS NOT OLD.olusturma)
  BEGIN SELECT RAISE(ABORT, 'Onaylanmis yakin kaydi degistirilemez (sadece yetkisi kaldirilabilir)'); END;

-- Borçtan düşme / düzeltme talepleri: hasta SMS koduyla onaylamadan hiçbir ödeme yazılmaz
CREATE TABLE IF NOT EXISTS odeme_talep(
  id INTEGER PRIMARY KEY, hasta_id INTEGER NOT NULL REFERENCES hasta(id), personel_id INTEGER, olusturma TEXT NOT NULL,
  plan TEXT NOT NULL, telefon TEXT NOT NULL, mesaj TEXT, kod_tuz TEXT NOT NULL, kod_hash TEXT NOT NULL,
  gonderim_ts REAL NOT NULL, son_gecerlilik_ts REAL NOT NULL, sms_sayisi INTEGER NOT NULL DEFAULT 1,
  deneme INTEGER NOT NULL DEFAULT 0, durum TEXT NOT NULL DEFAULT 'aktif', saglayici TEXT, saglayici_ref TEXT,
  onay_zamani TEXT, yakin_id INTEGER);  -- yakin_id doluysa kodu hastanın yetkili yakını onayladı

-- Borçtan düşmeyi geri almak için hastaya giden onay kodları
CREATE TABLE IF NOT EXISTS geri_alma_kod(
  id INTEGER PRIMARY KEY, islem_id INTEGER NOT NULL REFERENCES islem(id), sebep TEXT NOT NULL, telefon TEXT NOT NULL,
  mesaj TEXT, kod_tuz TEXT NOT NULL, kod_hash TEXT NOT NULL, gonderim TEXT NOT NULL, gonderim_ts REAL NOT NULL,
  son_gecerlilik_ts REAL NOT NULL, deneme INTEGER NOT NULL DEFAULT 0, durum TEXT NOT NULL DEFAULT 'aktif',
  personel_id INTEGER, saglayici TEXT, saglayici_ref TEXT, hedef_odeme_zamani TEXT);

CREATE TABLE IF NOT EXISTS tel_degisim(
  id INTEGER PRIMARY KEY, hasta_id INTEGER NOT NULL REFERENCES hasta(id), yeni_telefon TEXT NOT NULL,
  kod_tuz TEXT NOT NULL, kod_hash TEXT NOT NULL, gonderim_ts REAL NOT NULL, son_gecerlilik_ts REAL NOT NULL,
  deneme INTEGER NOT NULL DEFAULT 0, durum TEXT NOT NULL DEFAULT 'aktif', personel_id INTEGER, saglayici_ref TEXT);

CREATE TABLE IF NOT EXISTS denetim(
  id INTEGER PRIMARY KEY, zaman TEXT NOT NULL, personel_id INTEGER, olay TEXT NOT NULL,
  islem_id INTEGER, veri TEXT NOT NULL, onceki_hash TEXT NOT NULL, hash TEXT NOT NULL);

-- Denetim kaydı ve onaylanmış işlemlerin ilaç listesi program üzerinden değiştirilemez/silinemez
CREATE TRIGGER IF NOT EXISTS denetim_degismez BEFORE UPDATE ON denetim
  BEGIN SELECT RAISE(ABORT, 'Denetim kaydi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS denetim_silinmez BEFORE DELETE ON denetim
  BEGIN SELECT RAISE(ABORT, 'Denetim kaydi silinemez'); END;
CREATE TRIGGER IF NOT EXISTS kalem_degismez BEFORE UPDATE ON islem_kalem
  BEGIN SELECT RAISE(ABORT, 'Ilac kalemi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS kalem_silinmez BEFORE DELETE ON islem_kalem
  BEGIN SELECT RAISE(ABORT, 'Ilac kalemi silinemez'); END;
CREATE TRIGGER IF NOT EXISTS islem_silinmez BEFORE DELETE ON islem
  BEGIN SELECT RAISE(ABORT, 'Islem silinemez'); END;
CREATE TRIGGER IF NOT EXISTS otp_silinmez BEFORE DELETE ON otp
  BEGIN SELECT RAISE(ABORT, 'SMS kaydi silinemez'); END;
DROP TRIGGER IF EXISTS onay_geri_alinmaz;
DROP TRIGGER IF EXISTS islem_onay_kilidi;
-- Onaylanmış işlemde sadece borçtan düşme bilgileri değişebilir
CREATE TRIGGER islem_onay_kilidi BEFORE UPDATE ON islem
  WHEN OLD.durum = 'onaylandi' AND (NEW.durum IS NOT OLD.durum OR NEW.hasta_id IS NOT OLD.hasta_id
    OR NEW.personel_id IS NOT OLD.personel_id OR NEW.olusturma IS NOT OLD.olusturma
    OR NEW.onay_zamani IS NOT OLD.onay_zamani OR NEW.onaylayan_id IS NOT OLD.onaylayan_id
    OR NEW.notlar IS NOT OLD.notlar OR NEW.ithal_id IS NOT OLD.ithal_id OR NEW.eski_no IS NOT OLD.eski_no
    OR NEW.onay_ad IS NOT OLD.onay_ad OR NEW.onay_tc IS NOT OLD.onay_tc OR NEW.onay_telefon IS NOT OLD.onay_telefon)
  BEGIN SELECT RAISE(ABORT, 'Onaylanmis islem degistirilemez'); END;
-- Bir işlem ancak hastanın kullandığı SMS koduyla onaylı olabilir (başka dosyadan aktarılanlar hariç)
CREATE TRIGGER IF NOT EXISTS onay_kodsuz_olmaz BEFORE UPDATE OF durum ON islem
  WHEN NEW.durum = 'onaylandi' AND OLD.durum IS NOT 'onaylandi' AND NEW.ithal_id IS NULL
    AND NOT EXISTS (SELECT 1 FROM otp WHERE islem_id = NEW.id AND durum = 'kullanildi')
  BEGIN SELECT RAISE(ABORT, 'SMS kodu kullanilmadan islem onaylanamaz'); END;
-- 1.0.28: kurallar onaylanan planın kalemine bağlandı (eski hâlleri kaldırılıp yeniden kurulur)
DROP TRIGGER IF EXISTS odeme_kodsuz_olmaz;
DROP TRIGGER IF EXISTS kismi_odeme_kodsuz_olmaz;
DROP TRIGGER IF EXISTS kismi_iptal_kodsuz_olmaz;
DROP TRIGGER IF EXISTS geri_acma_kodsuz_olmaz;
DROP TRIGGER IF EXISTS kalem_odeme_kodsuz_olmaz;
DROP TRIGGER IF EXISTS kalem_iptal_kodsuz_olmaz;
-- Borçtan düşme ancak bu kaydı "tamamen kapanacak" diye içeren, hastanın onayladığı talep ile yazılabilir
-- (1.0.33: ya da talepte ilaçları tek tek ödenip kapanacak diye geçiyorsa ve gerçekten bütün ilaçları ödenmişse)
CREATE TRIGGER odeme_kodsuz_olmaz BEFORE UPDATE OF odeme_zamani ON islem
  WHEN NEW.odeme_zamani IS NOT NULL AND NEW.odeme_zamani IS NOT OLD.odeme_zamani AND NEW.ithal_id IS NULL
    AND NOT EXISTS (SELECT 1 FROM odeme_talep t WHERE t.hasta_id = NEW.hasta_id AND t.durum = 'kullanildi'
                    AND t.onay_zamani = NEW.odeme_zamani
                    AND (EXISTS (SELECT 1 FROM json_each(t.plan, '$.tam') WHERE value = NEW.id)
                         OR (EXISTS (SELECT 1 FROM json_each(t.plan, '$.ilac.kapanan') WHERE value = NEW.id)
                             AND NOT EXISTS (SELECT 1 FROM islem_kalem k WHERE k.islem_id = NEW.id
                                             AND NOT EXISTS (SELECT 1 FROM kalem_odeme o WHERE o.kalem_id = k.id
                                                             AND NOT EXISTS (SELECT 1 FROM kalem_odeme_iptal c
                                                                             WHERE c.kalem_odeme_id = o.id))))))
  BEGIN SELECT RAISE(ABORT, 'Hasta onayi olmadan borctan dusulemez'); END;
-- Düşülmüş borcu geri açmak: bu kaydı içeren onaylı düzeltme talebi (ya da ödenmiş ilacının geri alınmasıyla açılması)
-- ya da bu düşmeye bağlı kullanılmış geri alma kodu şart
CREATE TRIGGER geri_acma_kodsuz_olmaz BEFORE UPDATE OF odeme_zamani ON islem
  WHEN OLD.odeme_zamani IS NOT NULL AND NEW.odeme_zamani IS NULL AND NEW.ithal_id IS NULL
    AND NOT EXISTS (SELECT 1 FROM odeme_talep t WHERE t.hasta_id = NEW.hasta_id AND t.durum = 'kullanildi'
                    AND t.onay_zamani >= OLD.odeme_zamani
                    AND (EXISTS (SELECT 1 FROM json_each(t.plan, '$.geri_ac') WHERE value = NEW.id)
                         OR EXISTS (SELECT 1 FROM json_each(t.plan, '$.ilac.acilan') WHERE value = NEW.id)))
    AND NOT EXISTS (SELECT 1 FROM geri_alma_kod g WHERE g.islem_id = NEW.id AND g.durum = 'kullanildi'
                    AND g.hedef_odeme_zamani = OLD.odeme_zamani)
  BEGIN SELECT RAISE(ABORT, 'Hasta onayi olmadan borc geri acilamaz'); END;
-- Kısmi ödeme: bu kaydı (ya da bu ilacı) ve tutarını içeren onaylı talep şart; aynı talep ikinci kez kullanılamaz
CREATE TRIGGER kismi_odeme_kodsuz_olmaz BEFORE INSERT ON kismi_odeme
  WHEN (SELECT ithal_id FROM islem WHERE id = NEW.islem_id) IS NULL
    AND (CASE WHEN NEW.kalem_id IS NULL THEN
           NOT EXISTS (SELECT 1 FROM odeme_talep t JOIN islem i ON i.id = NEW.islem_id
                       WHERE t.hasta_id = i.hasta_id AND t.durum = 'kullanildi' AND t.onay_zamani = NEW.zaman
                       AND json_extract(t.plan, '$.kismi."' || NEW.islem_id || '"') IS NOT NULL)
           OR EXISTS (SELECT 1 FROM kismi_odeme WHERE islem_id = NEW.islem_id AND zaman = NEW.zaman AND kalem_id IS NULL)
         ELSE
           NOT EXISTS (SELECT 1 FROM islem_kalem k WHERE k.id = NEW.kalem_id AND k.islem_id = NEW.islem_id)
           OR NOT EXISTS (SELECT 1 FROM odeme_talep t JOIN islem i ON i.id = NEW.islem_id
                          WHERE t.hasta_id = i.hasta_id AND t.durum = 'kullanildi' AND t.onay_zamani = NEW.zaman
                          AND json_extract(t.plan, '$.ilac.kismi."' || NEW.kalem_id || '"') IS NOT NULL)
           OR EXISTS (SELECT 1 FROM kismi_odeme WHERE kalem_id = NEW.kalem_id AND zaman = NEW.zaman)
         END)
  BEGIN SELECT RAISE(ABORT, 'Hasta onayi olmadan kismi odeme yazilamaz'); END;
-- Kısmi ödemeyi geri almak: bu kısmi ödemeyi içeren, aynı hastanın onaylı talebi şart
CREATE TRIGGER kismi_iptal_kodsuz_olmaz BEFORE INSERT ON kismi_iptal
  WHEN (SELECT i.ithal_id FROM kismi_odeme k JOIN islem i ON i.id = k.islem_id WHERE k.id = NEW.kismi_id) IS NULL
    AND NOT EXISTS (SELECT 1 FROM odeme_talep t JOIN kismi_odeme k ON k.id = NEW.kismi_id JOIN islem i ON i.id = k.islem_id
                    WHERE t.id = NEW.talep_id AND t.durum = 'kullanildi' AND t.onay_zamani = NEW.zaman
                    AND t.hasta_id = i.hasta_id
                    AND json_extract(t.plan, '$.kismi_iptal."' || NEW.kismi_id || '"') IS NOT NULL)
  BEGIN SELECT RAISE(ABORT, 'Hasta onayi olmadan kismi odeme geri alinamaz'); END;
-- İlaç ödendi: bu ilacı "ödenecek" diye içeren, aynı hastanın onaylı talebi şart; ilaç onaylı ve açık bir veresiyede
-- olmalı ve şu an ödenmiş olmamalı
CREATE TRIGGER kalem_odeme_kodsuz_olmaz BEFORE INSERT ON kalem_odeme
  WHEN (SELECT ithal_id FROM islem WHERE id = NEW.islem_id) IS NULL
    AND (NOT EXISTS (SELECT 1 FROM islem_kalem k JOIN islem i ON i.id = k.islem_id WHERE k.id = NEW.kalem_id
                     AND k.islem_id = NEW.islem_id AND i.durum = 'onaylandi' AND i.odeme_zamani IS NULL)
         OR NOT EXISTS (SELECT 1 FROM odeme_talep t JOIN islem i ON i.id = NEW.islem_id
                        WHERE t.id = NEW.talep_id AND t.hasta_id = i.hasta_id AND t.durum = 'kullanildi'
                        AND t.onay_zamani = NEW.zaman
                        AND EXISTS (SELECT 1 FROM json_each(t.plan, '$.ilac.tam') WHERE value = NEW.kalem_id))
         OR EXISTS (SELECT 1 FROM kalem_odeme o WHERE o.kalem_id = NEW.kalem_id
                    AND NOT EXISTS (SELECT 1 FROM kalem_odeme_iptal c WHERE c.kalem_odeme_id = o.id)))
  BEGIN SELECT RAISE(ABORT, 'Hasta onayi olmadan ilac odendi yazilamaz'); END;
-- İlaç ödemesini geri almak: bu ilacı (ya da bu ödemeyle kapanan veresiyeyi) geri açan onaylı talep,
-- ya da bu düşmeye bağlı kullanılmış geri alma kodu şart
CREATE TRIGGER kalem_iptal_kodsuz_olmaz BEFORE INSERT ON kalem_odeme_iptal
  WHEN (SELECT i.ithal_id FROM kalem_odeme o JOIN islem i ON i.id = o.islem_id WHERE o.id = NEW.kalem_odeme_id) IS NULL
    AND NOT EXISTS (SELECT 1 FROM odeme_talep t JOIN kalem_odeme o ON o.id = NEW.kalem_odeme_id JOIN islem i ON i.id = o.islem_id
                    WHERE t.id = NEW.talep_id AND t.durum = 'kullanildi' AND t.onay_zamani = NEW.zaman
                    AND t.hasta_id = i.hasta_id
                    AND (EXISTS (SELECT 1 FROM json_each(t.plan, '$.ilac.geri_ac') WHERE value = o.kalem_id)
                         OR (o.zaman = i.odeme_zamani
                             AND EXISTS (SELECT 1 FROM json_each(t.plan, '$.geri_ac') WHERE value = o.islem_id))))
    AND NOT EXISTS (SELECT 1 FROM geri_alma_kod g JOIN kalem_odeme o ON o.id = NEW.kalem_odeme_id
                    WHERE g.id = NEW.geri_alma_id AND g.islem_id = o.islem_id AND g.durum = 'kullanildi'
                    AND g.hedef_odeme_zamani = o.zaman)
  BEGIN SELECT RAISE(ABORT, 'Hasta onayi olmadan ilac odemesi geri alinamaz'); END;
CREATE TRIGGER IF NOT EXISTS iptal_kilidi BEFORE UPDATE ON islem
  WHEN OLD.durum = 'iptal'
  BEGIN SELECT RAISE(ABORT, 'Iptal edilmis islem degistirilemez'); END;
-- SMS gittikten sonra ilaç listesine ekleme yapılamaz
CREATE TRIGGER IF NOT EXISTS kalem_sms_sonrasi_eklenmez BEFORE INSERT ON islem_kalem
  WHEN EXISTS (SELECT 1 FROM otp WHERE islem_id = NEW.islem_id)
    OR (SELECT durum FROM islem WHERE id = NEW.islem_id) <> 'bekliyor'
  BEGIN SELECT RAISE(ABORT, 'SMS gonderildikten sonra ilac eklenemez'); END;
-- Hasta onaylı ödeme / geri alma / telefon değişikliği kayıtları kullanıldıktan sonra değiştirilemez
CREATE TRIGGER IF NOT EXISTS odeme_talep_kilidi BEFORE UPDATE ON odeme_talep WHEN OLD.durum = 'kullanildi'
  BEGIN SELECT RAISE(ABORT, 'Onaylanmis odeme kaydi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS odeme_talep_silinmez BEFORE DELETE ON odeme_talep
  BEGIN SELECT RAISE(ABORT, 'Odeme kaydi silinemez'); END;
CREATE TRIGGER IF NOT EXISTS geri_alma_kod_kilidi BEFORE UPDATE ON geri_alma_kod WHEN OLD.durum = 'kullanildi'
  BEGIN SELECT RAISE(ABORT, 'Kullanilmis kod kaydi degistirilemez'); END;
CREATE TRIGGER IF NOT EXISTS geri_alma_kod_silinmez BEFORE DELETE ON geri_alma_kod
  BEGIN SELECT RAISE(ABORT, 'Kod kaydi silinemez'); END;
CREATE TRIGGER IF NOT EXISTS tel_degisim_kilidi BEFORE UPDATE ON tel_degisim WHEN OLD.durum = 'kullanildi'
  BEGIN SELECT RAISE(ABORT, 'Kullanilmis kod kaydi degistirilemez'); END;
-- Onayda kullanılmış kodun kaydı değiştirilemez (sadece teslim raporu eklenebilir)
DROP TRIGGER IF EXISTS otp_kilidi;
CREATE TRIGGER otp_kilidi BEFORE UPDATE ON otp
  WHEN OLD.durum = 'kullanildi' AND (NEW.durum IS NOT OLD.durum OR NEW.telefon IS NOT OLD.telefon
    OR NEW.mesaj IS NOT OLD.mesaj OR NEW.gonderim IS NOT OLD.gonderim OR NEW.kod_hash IS NOT OLD.kod_hash
    OR NEW.saglayici_ref IS NOT OLD.saglayici_ref OR NEW.islem_id IS NOT OLD.islem_id OR NEW.yakin_id IS NOT OLD.yakin_id
    OR NEW.teslim_alan IS NOT OLD.teslim_alan)
  BEGIN SELECT RAISE(ABORT, 'Kullanilmis kod kaydi degistirilemez'); END;
"""


def ara_bicim(metin):
    """Aramada büyük/küçük harf farkını kaldırır (Türkçe dahil): İSMAİL = ismail, ILGAZ = ılgaz = ilgaz."""
    if metin is None:
        return None
    return str(metin).replace("İ", "i").replace("I", "i").replace("ı", "i").lower().replace("i\u0307", "i")


def baglan():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.create_function("ara", 1, ara_bicim, deterministic=True)
    con.execute("PRAGMA foreign_keys=ON")
    return con


YEDEK_ADI = re.compile(r"(veresiye|geriyukleme_oncesi|sifirlama_oncesi)_\d{8}_\d{6}(_\d+)?\.db")


YEDEK_HATA = {"son": None}


def yedek_al(on_ek="veresiye", bozuksa_sakla=False):
    """Çalışırken de tutarlı kopya alan SQLite yedekleme. Önce geçici dosyaya alınır, kontrol edilir,
    sağlamsa asıl adıyla kaydedilir (yarım/bozuk yedek listede kalmaz). Son 60 düzenli yedeği tutar;
    geri yükleme öncesi yedekleri ("geriyukleme_oncesi_") hiç silinmez."""
    if not os.path.exists(DB_PATH):
        return None
    os.makedirs(YEDEK_DIR, exist_ok=True)
    with LOCK:  # ad seçimi ve yazım aynı kilit altında: aynı anda iki yedek aynı adı alamaz
        ad = on_ek + "_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        hedef, n = os.path.join(YEDEK_DIR, ad + ".db"), 1
        while os.path.exists(hedef) or os.path.exists(hedef + ".yaziliyor"):
            n += 1
            hedef = os.path.join(YEDEK_DIR, f"{ad}_{n}.db")
        gecici = hedef + ".yaziliyor"
        open(gecici, "wb").close()  # adı ayır
        kaynak = baglan()
        hedef_con = sqlite3.connect(gecici)
        try:
            kaynak.backup(hedef_con)
            sonuc = hedef_con.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            hedef_con.close()
            kaynak.close()
    YEDEK_HATA["bozuk_kopya"] = None
    if sonuc != "ok":
        YEDEK_HATA["son"] = f"{simdi()} · yedek kontrolden geçemedi: {sonuc}"
        try:
            if bozuksa_sakla:  # incelenebilsin diye bozuk hâli de saklanır (listede görünmez)
                os.replace(gecici, hedef + ".bozuk")
                if os.path.getsize(hedef + ".bozuk") > 0:
                    YEDEK_HATA["bozuk_kopya"] = hedef + ".bozuk"
            else:
                os.remove(gecici)
        except OSError:
            pass
        return None
    YEDEK_HATA["son"] = None
    os.replace(gecici, hedef)
    yedekler = sorted(f for f in os.listdir(YEDEK_DIR) if f.startswith("veresiye_"))
    for eski in yedekler[:-60]:
        try:
            os.remove(os.path.join(YEDEK_DIR, eski))
        except OSError:
            pass
    ek_yedege_kopyala(hedef)
    return hedef


EK_YEDEK = {"son": None, "hata": None}


def ek_yedek_klasoru():
    return (CFG.get("genel", "ek_yedek_klasoru", fallback="") or "").strip()


def ek_yedege_kopyala(dosya):
    """Yedeği ikinci bir klasöre de kopyalar (bilgisayar bozulursa kayıtlar kaybolmasın). Son 60 kopya tutulur."""
    k = ek_yedek_klasoru()
    if not k or DENEME:
        return
    try:
        hedef_dir = os.path.join(k, "VeresiyeOnay_yedek")
        os.makedirs(hedef_dir, exist_ok=True)
        son = os.path.join(hedef_dir, os.path.basename(dosya))
        shutil.copy2(dosya, son + ".yaziliyor")  # önce geçici adla; yarım kopya yedek gibi görünmesin
        os.replace(son + ".yaziliyor", son)
        for eski in sorted(f for f in os.listdir(hedef_dir) if f.startswith("veresiye_"))[:-60]:
            try:
                os.remove(os.path.join(hedef_dir, eski))
            except OSError:
                pass
        EK_YEDEK.update(son=simdi(), hata=None)
    except Exception as e:
        EK_YEDEK.update(hata=f"{simdi()} · {e}")


def db_saglik_kontrol():
    """Açılışta kayıt dosyasının bozulup bozulmadığına ve denetim zincirine bakar."""
    try:
        c = baglan()
        try:
            r = c.execute("PRAGMA quick_check").fetchone()[0]
            z = denetimi_dogrula(c)
        finally:
            c.close()
        DB_SAGLIK.update(dosya=r, zincir_saglam=z["saglam"], zincir_mesaj=z["mesaj"])
        c = baglan()
        try:
            DB_SAGLIK["anlam"] = anlamsal_kontrol(c)
        finally:
            c.close()
    except Exception as e:
        DB_SAGLIK.update(dosya=f"okunamadı: {e}", zincir_saglam=False, zincir_mesaj=str(e))


DB_SAGLIK = {"dosya": "ok", "zincir_saglam": True, "zincir_mesaj": "", "anlam": []}


# ----------------------------------------------------------------- günlük e-posta özeti (bağımsız zaman kanıtı)
EPOSTA = {"son": None, "hata": None}


def eposta_ayarli():
    e = CFG["eposta"]
    return bool(e.get("adres", "").strip() and e.get("uygulama_sifresi", "").strip()) and not DENEME


def gunluk_ozet_metni(con):
    """Hasta bilgisi İÇERMEYEN özet: sayılar + denetim zincirinin son özeti. E-posta sağlayıcısının (Gmail)
    kendi sunucusunda tarihli olarak durduğu için kayıtların o gün o hâlde olduğunun bağımsız kanıtıdır."""
    z = denetimi_dogrula(con)
    bugun = datetime.now().astimezone().strftime("%Y-%m-%d")
    say = lambda q, *a: con.execute(q, a).fetchone()[0]
    onayli = say("SELECT COUNT(*) FROM islem WHERE durum='onaylandi'")
    acik = say("SELECT COUNT(*) FROM islem WHERE durum='onaylandi' AND odeme_zamani IS NULL")
    b_onay = say("SELECT COUNT(*) FROM islem WHERE durum='onaylandi' AND substr(onay_zamani,1,10)=?", bugun)
    b_dus = say("SELECT COUNT(*) FROM islem WHERE substr(odeme_zamani,1,10)=?", bugun)
    b_kismi = say("SELECT COUNT(*) FROM kismi_odeme WHERE substr(zaman,1,10)=?", bugun)
    b_ilac = say("SELECT COUNT(*) FROM kalem_odeme WHERE substr(zaman,1,10)=?", bugun)
    satirlar = [
        f"{CFG.get('genel', 'eczane_adi')} - Veresiye Onay günlük kayıt özeti",
        "",
        "Bu e-posta program tarafından otomatik gönderildi. Lütfen silmeyin: kayıtların bu tarihte bu hâlde",
        "olduğunun, bilgisayardan bağımsız kanıtıdır. Hasta bilgisi içermez.",
        "",
        f"Gönderim zamanı        : {tarih_g(simdi())}",
        f"Program sürümü         : {SURUM}",
        f"Denetim kaydı sayısı   : {z['adet']}",
        f"Son kayıt özeti (hash) : {z.get('son_hash', '-')}",
        f"Zincir kontrolü        : {'SAĞLAM' if z['saglam'] else 'BOZUK - ' + z['mesaj']}",
        "",
        f"Onaylı veresiye (toplam)      : {onayli}",
        f"Açık borç                      : {acik}",
        f"Bugün onaylanan veresiye       : {b_onay}",
        f"Bugün borçtan düşülen          : {b_dus}",
        f"Bugün kısmi ödeme              : {b_kismi}",
        f"Bugün tek tek ödenen ilaç      : {b_ilac}",
    ]
    anlam = anlamsal_kontrol(con)
    if anlam:
        # dışarı giden e-postada kayıt numarası yok, sadece sayı (ayrıntı programdaki Kayıt bütünlüğü ekranında)
        satirlar += ["", f"UYARI: {len(anlam)} kaydın arkasında hasta onayı bulunamadı. Ayrıntı için programda "
                         "Yönetim > Kayıt bütünlüğü."]
    return "\n".join(satirlar), z


def eposta_gonder(konu, metin):
    import smtplib
    import ssl
    from email.message import EmailMessage
    e = dict(CFG["eposta"])  # ayarlar tek seferde okunur: gönderim sırasında değişse de karışmaz
    m = EmailMessage()
    m["From"] = e["adres"].strip()
    m["To"] = (e.get("alici") or "").strip() or e["adres"].strip()
    m["Subject"] = konu
    m.set_content(metin)
    port = int(e.get("port") or 587)
    baglam = ssl.create_default_context()
    if port == 465:
        s = smtplib.SMTP_SSL(e["sunucu"].strip(), port, timeout=30, context=baglam)
    else:
        s = smtplib.SMTP(e["sunucu"].strip(), port, timeout=30)
        s.starttls(context=baglam)
    try:
        s.login(e["adres"].strip(), re.sub(r"\s", "", e["uygulama_sifresi"]))
        s.send_message(m)
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return m["To"]


EPOSTA_KILIDI = threading.Lock()


def gunluk_ozet_gonder(pid=None, otomatik=False, yetki=None):
    """Aynı anda iki gönderim (otomatik + elle) olmasın. Uygunluk ve yetki kilit alındıktan sonra yeniden kontrol edilir."""
    if not EPOSTA_KILIDI.acquire(timeout=60):
        raise ApiHata("Şu an zaten bir özet gönderiliyor, biraz sonra bakın.")
    try:
        if yetki:
            with LOCK:
                yetki()
        if otomatik and _son_ozet_gunu() == datetime.now().astimezone().date():
            return None  # beklerken başka bir gönderim bugünün özetini göndermiş
        return _gunluk_ozet_gonder(pid)
    finally:
        EPOSTA_KILIDI.release()


def _gunluk_ozet_gonder(pid=None):
    """Özeti hazırlar (kilit altında), gönderir (kilitsiz: yavaş e-posta programı bekletmesin), kayda geçer."""
    with LOCK:
        c = baglan()
        try:
            metin, z = gunluk_ozet_metni(c)
        finally:
            c.close()
    konu = f"{CFG.get('genel', 'eczane_adi')} veresiye kayıt özeti {gun_g(simdi())}"
    try:
        alici = eposta_gonder(konu, metin)
    except Exception as e:
        EPOSTA.update(hata=f"{simdi()} · {e}")
        if "535" in str(e) or "Username and Password" in str(e):
            raise ApiHata("Gmail adresi ya da uygulama şifresi kabul edilmedi. Uygulama şifresini (normal Gmail şifreniz "
                          "değil) yeniden oluşturup yazın. Ayar kaydedildi.")
        print("E-posta gönderilemedi:", e)
        raise ApiHata("E-posta gönderilemedi. İnternet bağlantısını ve ayarları kontrol edin. Ayrıntı program_kayit.txt dosyasında.")
    with LOCK:
        c = baglan()
        try:
            denetime_yaz(c, pid, "GUNLUK_OZET_GONDERILDI", None,
                         {"alici": alici, "kayit_sayisi": z["adet"], "son_hash": z.get("son_hash"), "zincir_saglam": z["saglam"]})
            c.commit()
        finally:
            c.close()
    EPOSTA.update(son=simdi(), hata=None)
    return alici


def _son_ozet_gunu():
    c = baglan()
    try:
        r = c.execute("SELECT zaman FROM denetim WHERE olay='GUNLUK_OZET_GONDERILDI' ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        c.close()
    return datetime.fromisoformat(r[0]).astimezone().date() if r else None


def eposta_dongusu():
    """Günde bir kez, ayarlı saatten sonra özeti gönderir. Bir gün atlandıysa (program kapalıydı) açılınca gönderir."""
    time.sleep(60)
    while True:
        try:
            if eposta_ayarli() and not tasindi():
                simdi_dt = datetime.now().astimezone()
                son = _son_ozet_gunu()
                bugun = simdi_dt.date()
                saat = CFG.getint("eposta", "saat", fallback=19)
                if son != bugun and (simdi_dt.hour >= saat or (son and son < bugun - timedelta(days=1))):
                    gunluk_ozet_gonder(otomatik=True)
        except Exception as e:
            EPOSTA.update(hata=f"{simdi()} · {e}")
        time.sleep(600)


def anlamsal_kontrol(con):
    """Zincirin sağlam olması tek başına yetmez: her onaylı kaydın, her borçtan düşmenin ve her kısmi ödemenin
    arkasında zincirde ilgili hasta onayı olayı var mı, onaylı işlemin kullanılmış SMS kodu var mı, bakar.
    (Başka dosyadan aktarılan kayıtlar kendi aktarılmış zincirleriyle ayrıca gösterilir, burada sayılmaz.)"""
    sorun = []
    olaylar = {}
    for r in con.execute("SELECT olay, islem_id FROM denetim WHERE islem_id IS NOT NULL AND olay IN "
                         "('HASTA_KOD_ILE_ONAYLADI','DENEME_KAYDI','BORCTAN_DUSULDU','KISMI_ODEME','ILAC_ODENDI')"):
        olaylar.setdefault(r[1], set()).add(r[0])
    for r in con.execute("SELECT i.id, i.odeme_zamani, EXISTS(SELECT 1 FROM otp o WHERE o.islem_id=i.id AND "
                         "o.durum='kullanildi') AS kodlu, EXISTS(SELECT 1 FROM odeme_talep t WHERE t.hasta_id=i.hasta_id AND "
                         "t.durum='kullanildi' AND t.onay_zamani=i.odeme_zamani AND (EXISTS(SELECT 1 FROM json_each(t.plan,'$.tam') "
                         "WHERE value=i.id) OR EXISTS(SELECT 1 FROM json_each(t.plan,'$.ilac.kapanan') WHERE value=i.id))) AS talepli "
                         "FROM islem i WHERE i.durum='onaylandi' AND i.ithal_id IS NULL"):
        o = olaylar.get(r["id"], set())
        if "DENEME_KAYDI" in o:
            continue
        if not (r["kodlu"] and "HASTA_KOD_ILE_ONAYLADI" in o):
            sorun.append(f"{r['id']} numaralı kayıt onaylı görünüyor ama arkasında hastanın kod onayı yok.")
        if r["odeme_zamani"] and ("BORCTAN_DUSULDU" not in o or not r["talepli"]):
            sorun.append(f"{r['id']} numaralı kayıt borçtan düşülmüş görünüyor ama bu düşmeyi içeren hasta onaylı talep yok.")
    # her kısmi ödeme ve geri alınması, kendisini içeren hasta onaylı talebe tek tek bağlanır
    for r in con.execute("SELECT k.id, k.islem_id, EXISTS(SELECT 1 FROM odeme_talep t WHERE t.hasta_id=i.hasta_id AND "
                         "t.durum='kullanildi' AND t.onay_zamani=k.zaman AND "
                         "CASE WHEN k.kalem_id IS NULL THEN json_extract(t.plan, '$.kismi.\"' || k.islem_id || '\"') "
                         "ELSE json_extract(t.plan, '$.ilac.kismi.\"' || k.kalem_id || '\"') END IS NOT NULL) AS talepli "
                         "FROM kismi_odeme k JOIN islem i ON i.id=k.islem_id WHERE i.ithal_id IS NULL"):
        if "DENEME_KAYDI" in olaylar.get(r["islem_id"], set()):
            continue
        if "KISMI_ODEME" not in olaylar.get(r["islem_id"], set()) or not r["talepli"]:
            sorun.append(f"{r['islem_id']} numaralı kaydın {r['id']} numaralı kısmi ödemesinin arkasında hasta onaylı talep yok.")
    for r in con.execute("SELECT c.id, k.islem_id, EXISTS(SELECT 1 FROM odeme_talep t WHERE t.id=c.talep_id AND "
                         "t.durum='kullanildi' AND t.onay_zamani=c.zaman AND t.hasta_id=i.hasta_id AND "
                         "json_extract(t.plan, '$.kismi_iptal.\"' || c.kismi_id || '\"') IS NOT NULL) AS talepli "
                         "FROM kismi_iptal c JOIN kismi_odeme k ON k.id=c.kismi_id JOIN islem i ON i.id=k.islem_id "
                         "WHERE i.ithal_id IS NULL"):
        if not r["talepli"] and "DENEME_KAYDI" not in olaylar.get(r["islem_id"], set()):
            sorun.append(f"{r['islem_id']} numaralı kaydın kısmi ödeme geri alması hasta onaylı bir talebe bağlı değil.")
    # 1.0.34: her yetkili yakının arkasında hastanın kendi koduyla verdiği yetki olayı olmalı; yakına giden kodla
    # onaylanan her veresiye/ödeme, yetki verildikten sonra olmalı
    yetkiler = set()
    for r in con.execute("SELECT veri FROM denetim WHERE olay='YAKIN_YETKILENDIRILDI'"):
        try:
            yetkiler.add(json.loads(r[0]).get("yakin_id"))
        except ValueError:
            pass
    for r in con.execute("SELECT id, hasta_id FROM yakin WHERE (durum IN ('aktif','kaldirildi') OR onay_zamani IS NOT NULL) "
                         "AND ithal_id IS NULL"):
        if r["id"] not in yetkiler:
            sorun.append(f"Bir yetkili yakın kaydının (no {r['id']}) arkasında hastanın verdiği kod onayı yok.")
    for r in con.execute("SELECT o.islem_id, y.id AS yid, y.onay_zamani AS yz, i.onay_zamani AS iz, y.hasta_id, i.hasta_id AS ih "
                         "FROM otp o JOIN islem i ON i.id=o.islem_id LEFT JOIN yakin y ON y.id=o.yakin_id "
                         "WHERE o.yakin_id IS NOT NULL AND o.durum='kullanildi' AND i.ithal_id IS NULL"):
        if not r["yid"] or not r["yz"] or r["yz"] > (r["iz"] or "") or r["hasta_id"] != r["ih"]:
            sorun.append(f"{r['islem_id']} numaralı kaydı onaylayan yakının, o an hastanın verdiği yetkisi yok.")
    for r in con.execute("SELECT t.id, t.onay_zamani AS tz, y.id AS yid, y.onay_zamani AS yz, y.hasta_id, t.hasta_id AS th "
                         "FROM odeme_talep t LEFT JOIN yakin y ON y.id=t.yakin_id WHERE t.yakin_id IS NOT NULL "
                         "AND t.durum='kullanildi'"):
        if not r["yid"] or not r["yz"] or r["yz"] > (r["tz"] or "") or r["hasta_id"] != r["th"]:
            sorun.append(f"{r['id']} numaralı ödeme onayını veren yakının, o an hastanın verdiği yetkisi yok.")
    # 1.0.33: ilaç ilaç ödemeler ve geri alınmaları
    for r in con.execute("SELECT o.id, o.islem_id, EXISTS(SELECT 1 FROM odeme_talep t WHERE t.id=o.talep_id AND "
                         "t.hasta_id=i.hasta_id AND t.durum='kullanildi' AND t.onay_zamani=o.zaman AND "
                         "EXISTS(SELECT 1 FROM json_each(t.plan,'$.ilac.tam') WHERE value=o.kalem_id)) AS talepli "
                         "FROM kalem_odeme o JOIN islem i ON i.id=o.islem_id WHERE i.ithal_id IS NULL"):
        if "ILAC_ODENDI" not in olaylar.get(r["islem_id"], set()) or not r["talepli"]:
            sorun.append(f"{r['islem_id']} numaralı kaydın bir ilacının ödemesinin arkasında hasta onaylı talep yok.")
    for r in con.execute("SELECT c.id, o.islem_id, (EXISTS(SELECT 1 FROM odeme_talep t WHERE t.id=c.talep_id AND "
                         "t.hasta_id=i.hasta_id AND t.durum='kullanildi' AND t.onay_zamani=c.zaman AND "
                         "(EXISTS(SELECT 1 FROM json_each(t.plan,'$.ilac.geri_ac') WHERE value=o.kalem_id) OR "
                         "EXISTS(SELECT 1 FROM json_each(t.plan,'$.geri_ac') WHERE value=o.islem_id))) OR "
                         "EXISTS(SELECT 1 FROM geri_alma_kod g WHERE g.id=c.geri_alma_id AND g.islem_id=o.islem_id AND "
                         "g.durum='kullanildi' AND g.hedef_odeme_zamani=o.zaman)) AS talepli "
                         "FROM kalem_odeme_iptal c JOIN kalem_odeme o ON o.id=c.kalem_odeme_id JOIN islem i ON i.id=o.islem_id "
                         "WHERE i.ithal_id IS NULL"):
        if not r["talepli"]:
            sorun.append(f"{r['islem_id']} numaralı kaydın bir ilaç ödemesinin geri alınması hasta onayına bağlı değil.")
    return sorun[:200]


def yedek_dongusu():
    aralik = max(1, CFG.getint("genel", "yedek_saat_araligi")) * 3600
    while True:
        time.sleep(aralik)
        try:
            yedek_al()
        except Exception as e:
            print("Otomatik yedek alınamadı:", e)


def _kolon_ekle(con, tablo, kolon, tanim):
    if kolon not in [r[1] for r in con.execute(f"PRAGMA table_info({tablo})")]:
        con.execute(f"ALTER TABLE {tablo} ADD COLUMN {kolon} {tanim}")


def _sema_ifadeleri(metin):
    """SEMA metnini tek tek SQL ifadelerine böler (tetikleyici gövdesindeki ';' ifadeyi bölmez)."""
    tampon = ""
    for satir in metin.splitlines(keepends=True):
        if satir.strip().startswith("--") and not tampon.strip():
            continue
        tampon += satir
        if sqlite3.complete_statement(tampon):
            yield tampon
            tampon = ""
    if tampon.strip():
        yield tampon


def db_hazirla(yedekle=True):
    """Şema geçişi tek parça yapılır: elektrik kesilir ya da bir adım hata verirse hiçbir değişiklik kalmaz
    (yarım kalmış tetikleyici kaldırma/yeniden kurma olmaz)."""
    if yedekle:
        yedek_al()
    con = baglan()
    con.isolation_level = None
    con.execute("BEGIN IMMEDIATE")
    try:
        # eski sürümden gelen veritabanına yeni sütunları ekle
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='hasta'").fetchone():
            _kolon_ekle(con, "hasta", "tc_kimlik", "TEXT")
            _kolon_ekle(con, "hasta", "kimlik_goruldu", "INTEGER NOT NULL DEFAULT 0")
            _kolon_ekle(con, "otp", "teslim_durumu", "TEXT")
            _kolon_ekle(con, "otp", "teslim_zamani", "TEXT")
            _kolon_ekle(con, "islem", "ithal_id", "INTEGER")
            _kolon_ekle(con, "islem", "eski_no", "INTEGER")
            _kolon_ekle(con, "hasta", "aktif", "INTEGER NOT NULL DEFAULT 1")
            for k in ("onay_ad", "onay_tc", "onay_telefon"):  # 1.0.25: onay anındaki hasta kimliği
                _kolon_ekle(con, "islem", k, "TEXT")
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='geri_alma_kod'").fetchone():
                _kolon_ekle(con, "geri_alma_kod", "hedef_odeme_zamani", "TEXT")
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='ithal'").fetchone():
                _kolon_ekle(con, "ithal", "kaynak_ilk_hash", "TEXT")
            _kolon_ekle(con, "otp", "yakin_id", "INTEGER")  # 1.0.34: tetikleyiciden önce
            _kolon_ekle(con, "otp", "teslim_alan", "TEXT")  # 1.0.35
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='odeme_talep'").fetchone():
                _kolon_ekle(con, "odeme_talep", "yakin_id", "INTEGER")
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='kismi_odeme'").fetchone():
                _kolon_ekle(con, "kismi_odeme", "tutar", "TEXT")
                _kolon_ekle(con, "kismi_odeme", "kalem_id", "INTEGER")  # 1.0.33: tetikleyiciden önce
        for ifade in _sema_ifadeleri(SEMA):
            con.execute(ifade)
        _kolon_ekle(con, "kismi_odeme", "tutar", "TEXT")  # 1.0.15 öncesi kısmi ödeme tablosu
        for k in ("seri_no", "skt", "parti_no"):  # 1.0.32: ilaç karekodu (İTS)
            _kolon_ekle(con, "islem_kalem", k, "TEXT")
        # 1.0.36: önceki sürümde başka dosyadan aktarılıp canlı (aktif) kalmış yakın yetkileri geçmiş kayda çevrilir
        aktarilan = [tuple(r) for r in con.execute("SELECT id, hasta_id FROM yakin WHERE durum='aktif' AND ithal_id IS NOT NULL")]
        for yid, hid in aktarilan:
            con.execute("UPDATE yakin SET durum='kaldirildi', kaldirma_zamani=?, kaldirma_sebep=? WHERE id=?",
                        (simdi(), YAKIN_AKTARILDI, yid))
            denetime_yaz(con, None, "YAKIN_YETKISI_KALDIRILDI", None, {"hasta_id": hid, "yakin_id": yid,
                                                                       "sebep": YAKIN_AKTARILDI})
        if not DENEME:  # test modunda (SMS gitmeden) üretilmiş, henüz kullanılmamış kodlar gerçek kayıtlarda geçersiz
            for t in ("otp", "odeme_talep", "geri_alma_kod"):
                con.execute(f"UPDATE {t} SET durum='gecersiz' WHERE durum='aktif' AND lower(trim(coalesce(saglayici,'')))"
                            " NOT IN ('netgsm','iletimerkezi')")
            con.execute("UPDATE tel_degisim SET durum='gecersiz' WHERE durum='aktif' AND coalesce(saglayici_ref,'') LIKE 'TEST-%'")
            con.execute("UPDATE yakin SET durum='gecersiz' WHERE durum='bekliyor' AND lower(trim(coalesce(saglayici,'')))"
                        " NOT IN ('netgsm','iletimerkezi')")
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def denetime_yaz(con, personel_id, olay, islem_id=None, veri=None):
    r = con.execute("SELECT hash, zaman FROM denetim ORDER BY id DESC LIMIT 1").fetchone()
    onceki = r["hash"] if r else "0" * 64
    zaman = simdi()
    # bilgisayar saati geriye alınmışsa bunu da kayda geçir (tarih oynamasını görünür kılar)
    if r and olay != "SAAT_GERIYE_ALINMIS":
        try:
            fark = (datetime.fromisoformat(r["zaman"]) - datetime.fromisoformat(zaman)).total_seconds()
        except ValueError:
            fark = 0
        if fark > 120:
            onceki = denetime_yaz(con, personel_id, "SAAT_GERIYE_ALINMIS", None,
                                  {"onceki_kayit_zamani": r["zaman"], "simdiki_saat": zaman, "fark_saniye": int(fark)})
    vj = json.dumps(veri or {}, ensure_ascii=False, sort_keys=True)
    h = sha256(f"{onceki}|{zaman}|{personel_id}|{olay}|{islem_id}|{vj}")
    con.execute(
        "INSERT INTO denetim(zaman, personel_id, olay, islem_id, veri, onceki_hash, hash) VALUES(?,?,?,?,?,?,?)",
        (zaman, personel_id, olay, islem_id, vj, onceki, h),
    )
    return h


def denetimi_dogrula(con):
    onceki = "0" * 64
    adet = 0
    for r in con.execute("SELECT * FROM denetim ORDER BY id"):
        beklenen = sha256(f"{onceki}|{r['zaman']}|{r['personel_id']}|{r['olay']}|{r['islem_id']}|{r['veri']}")
        if r["onceki_hash"] != onceki or r["hash"] != beklenen:
            return {"saglam": False, "adet": adet, "hata_kayit": r["id"],
                    "mesaj": f"{r['id']} numaralı denetim kaydında bozulma var. Kayıtlar sonradan değiştirilmiş olabilir."}
        onceki = r["hash"]
        adet += 1
    return {"saglam": True, "adet": adet, "son_hash": onceki,
            "mesaj": f"{adet} denetim kaydı kontrol edildi, zincir sağlam."}


# ----------------------------------------------------------------- SMS
SMS_SAYAC = {}  # telefon -> son bir saatteki kod SMS'lerinin zamanları
SMS_SAATLIK_SINIR = 15


def sms_sinir(telefon):
    """Aynı numaraya bir saatte en fazla 15 onay kodu gider (yeni işlem açarak sınırı aşmak engellenir)."""
    t = time.time()
    if telefon not in SMS_SAYAC:  # program yeniden açıldıysa son bir saatte gidenler kayıtlardan sayılır
        SMS_SAYAC[telefon] = []
        try:
            c = baglan()
            try:
                # yerinde güncellenen kayıtlarda (ödeme talebi, yakın yetkisi) tekrar gönderimler sms_sayisi ile sayılır
                for q in ("SELECT gonderim_ts, 1 FROM otp WHERE telefon=? AND gonderim_ts>?",
                          "SELECT gonderim_ts, sms_sayisi FROM odeme_talep WHERE telefon=? AND gonderim_ts>?",
                          "SELECT gonderim_ts, 1 FROM geri_alma_kod WHERE telefon=? AND gonderim_ts>?",
                          "SELECT gonderim_ts, 1 FROM tel_degisim WHERE yeni_telefon=? AND gonderim_ts>?",
                          "SELECT gonderim_ts, sms_sayisi FROM yakin WHERE hasta_telefon=? AND gonderim_ts>?"):
                    for r in c.execute(q, (telefon, t - 3600)):
                        SMS_SAYAC[telefon] += [r[0]] * max(1, int(r[1] or 1))
            finally:
                c.close()
        except sqlite3.DatabaseError:
            pass
    l = [x for x in SMS_SAYAC.get(telefon, []) if t - x < 3600]
    if len(l) >= SMS_SAATLIK_SINIR:
        raise ApiHata("Bu numaraya son bir saatte çok fazla kod gönderildi. Biraz sonra tekrar deneyin.", 429)
    l.append(t)
    SMS_SAYAC[telefon] = l


def sms_hata(ham):
    """1.0.36: SMS firmasının ham yanıtı ekrana taşınmaz; sadece bilinen hata kodunun açıklaması gösterilir
    (ham yanıt denetim kaydında ve program_kayit.txt'de kalır)."""
    m = re.match(r"Netgsm hata (\w+): ([^(]*)", ham or "")
    if m:
        return f"Netgsm hata {m.group(1)}: {m.group(2).strip()}"
    if (ham or "").startswith("Test modu"):
        return ham
    return "SMS firmasına ulaşılamadı ya da istek reddedildi. İnternet bağlantısını ve Yönetim > SMS ayarlarını kontrol edin."


def sms_gonder(telefon, mesaj):
    """(basarili, saglayici_ref, ham_yanit) döndürür. telefon: 5XXXXXXXXX"""
    s = CFG.get("sms", "saglayici").strip().lower()
    if s == "sahte" and not DENEME:
        return False, "", "Test modu gerçek kayıtlarda kapalı: SMS ayarı yapılmamış."
    if s == "sahte":
        ref = "TEST-" + secrets.token_hex(4)
        with open(SMS_LOG, "a", encoding="utf-8") as f:
            f.write(f"{simdi()}  {telefon_goster(telefon)}  [{ref}]  {mesaj}\n")
        return True, ref, "sahte mod: SMS gonderilmedi, dosyaya yazildi"
    if s == "netgsm":
        return _netgsm(telefon, mesaj)
    if s == "iletimerkezi":
        return _iletimerkezi(telefon, mesaj)
    raise ApiHata(f"ayarlar.ini içindeki SMS sağlayıcısı tanınmadı: {s}")


_DOGRUDAN = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def dis_ac(req, timeout):
    """İnternete (Netgsm, GitHub) giden istek. 1.0.46: önce vekil sunucusuz (doğrudan) dener; olmazsa Windows'un
    vekil ayarıyla dener. Kasadaki bilgisayarda Fiddler gibi bir programın bıraktığı vekil ayarı SMS'i ve
    güncellemeyi durdurmasın."""
    try:
        return _DOGRUDAN.open(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except Exception as e1:
        if not urllib.request.getproxies():
            raise
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except Exception as e2:
            raise urllib.error.URLError(f"doğrudan: {e1}; vekil ile: {e2}")


def _hata_ozet(e):
    m = str(getattr(e, "reason", "") or e)
    if "11001" in m or "getaddrinfo" in m or "Name or service" in m:
        return "internet yok ya da adres çözülemiyor"
    if "CERTIFICATE" in m.upper():
        return "güvenli bağlantı sertifikası doğrulanamadı"
    if "timed out" in m or "10060" in m:
        return "zaman aşımı"
    if "10061" in m or "refused" in m:
        return "bağlantı reddedildi"
    return m[:120]


def _http_json(url, veri, basliklar):
    req = urllib.request.Request(url, data=json.dumps(veri, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json", **basliklar}, method="POST")
    try:
        with dis_ac(req, 20) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.read().decode("utf-8", "replace") or f"HTTP {e.code}"
    except Exception as e:  # ağ hatası
        print("SMS sağlayıcısına bağlanılamadı:", e)
        raise ApiHata(f"SMS sağlayıcısına bağlanılamadı ({_hata_ozet(e)}). İnternet bağlantısını kontrol edin.", 502)


def _netgsm(telefon, mesaj):
    # Netgsm REST v2 (https://www.netgsm.com.tr/dokuman/) — gerçek hesapla test edilmeli
    k = CFG["netgsm"]
    if not (k.get("kullanici_kodu") and k.get("sifre") and k.get("baslik")):
        raise ApiHata("Netgsm bilgileri ayarlar.ini dosyasında eksik.")
    auth = base64.b64encode(f"{k['kullanici_kodu']}:{k['sifre']}".encode()).decode()
    veri = {"msgheader": k["baslik"], "encoding": "TR", "iysfilter": "0",
            "messages": [{"msg": mesaj, "no": telefon}]}
    ham = _http_json("https://api.netgsm.com.tr/sms/rest/v2/send", veri, {"Authorization": "Basic " + auth})
    try:
        j = json.loads(ham)
    except ValueError:
        return False, "", ham
    kod = str(j.get("code"))
    if kod == "00":
        return True, str(j.get("jobid", "")), ham
    return False, "", f"Netgsm hata {kod}: {NETGSM_HATA.get(kod, 'Bilinmeyen hata')} ({ham[:200]})"


NETGSM_HATA = {
    "20": "Mesaj metninde sorun var ya da mesaj çok uzun.",
    "30": "Kullanıcı kodu/şifre hatalı ya da bu kullanıcının API izni yok (Netgsm panelinden API yetkisi ve IP kısıtını kontrol edin).",
    "40": "SMS başlığı (gönderici adı) Netgsm'de tanımlı değil. ayarlar.ini'deki başlığı kontrol edin.",
    "50": "Numara İYS kontrolüne takıldı.", "51": "Hesabınızda İYS marka kaydı yok.",
    "70": "Gönderilen bilgilerde hata var (numara ya da parametre).",
    "80": "Gönderim sınırı aşıldı, biraz sonra tekrar deneyin.", "85": "Aynı numaraya kısa sürede çok fazla aynı mesaj gönderildi.",
    "100": "Netgsm sistem hatası.", "101": "Netgsm sistem hatası.",
}

NETGSM_TESLIM = {
    0: "İletilmeyi bekliyor", 1: "Telefona iletildi", 2: "Zaman aşımı, iletilemedi", 3: "Hatalı numara",
    4: "Gönderilemedi", 11: "Operatör kabul etmedi", 12: "İletim hatası", 13: "Mükerrer gönderim",
    14: "Bakiye yetersiz", 15: "Kara listede", 16: "İYS reddetti", 17: "İYS hatası",
}


def netgsm_teslim_sorgula(jobid):
    """(durum_metni, teslim_zamani, ham) döndürür."""
    k = CFG["netgsm"]
    auth = base64.b64encode(f"{k['kullanici_kodu']}:{k['sifre']}".encode()).decode()
    ham = _http_json("https://api.netgsm.com.tr/sms/rest/v2/report", {"jobids": [jobid]},
                     {"Authorization": "Basic " + auth})
    try:
        j = json.loads(ham)
        if str(j.get("code")) != "00" or not j.get("jobs"):
            return None, None, ham
        is_ = j["jobs"][0]
        st = int(is_.get("status", -1))
        return NETGSM_TESLIM.get(st, f"Durum kodu {st}"), is_.get("deliveredDate"), ham
    except (ValueError, KeyError, TypeError):
        return None, None, ham


def _iletimerkezi(telefon, mesaj):
    # İleti Merkezi API v1 (https://www.toplusmsapi.com/) — gerçek hesapla test edilmeli
    k = CFG["iletimerkezi"]
    if not (k.get("api_key") and k.get("api_secret") and k.get("baslik")):
        raise ApiHata("İleti Merkezi bilgileri ayarlar.ini dosyasında eksik.")
    h = hmac.new(k["api_secret"].encode(), k["api_key"].encode(), hashlib.sha256).hexdigest()
    veri = {"request": {
        "authentication": {"key": k["api_key"], "hash": h},
        "order": {"sender": k["baslik"], "sendDateTime": [], "iys": "0",
                  "message": {"text": mesaj, "receipents": {"number": [telefon]}}}}}
    ham = _http_json("https://api.iletimerkezi.com/v1/send-sms/json", veri, {})
    try:
        j = json.loads(ham)["response"]
        ok = str(j["status"]["code"]) == "200"
        return ok, str(j.get("order", {}).get("id", "")), ham
    except (ValueError, KeyError, TypeError):
        return False, "", ham


def ilac_listesi_metni(kalemler):
    toplam = {}  # karekodla her kutu ayrı satır olur; SMS'te aynı ilaç birleştirilir
    for k in kalemler:
        toplam[k["ilac_adi"]] = toplam.get(k["ilac_adi"], 0) + k["adet"]
    return ", ".join(a + (f" x{n}" if n > 1 else "") for a, n in toplam.items())


def sms_metni(eczane, kalemler, kod, islem_id, hasta_adi=None):
    # Hastanın neyi onayladığını tam görmesi için TÜM ilaçlar yazılır (uzun listede SMS birden fazla parça olabilir)
    liste = ilac_listesi_metni(kalemler)
    if hasta_adi:  # kod hastanın yetkili yakınına ya da hasta yerine gelen kişiye gidiyor
        return (f"{eczane} veresiye no {islem_id}, {hasta_adi} adina: {liste}. Onay kodunuz: {kod} . "
                f"Bu kodu eczane personeline soylemeniz, bu ilaclari {hasta_adi} adina veresiye (borc) aldiginizi "
                f"onayladiginiz anlamina gelir.")
    return (f"{eczane} veresiye no {islem_id}: {liste}. Onay kodunuz: {kod} . "
            f"Bu kodu eczane personeline soylemeniz, bu ilaclari veresiye (borc) aldiginizi onayladiginiz anlamina gelir.")


def kod_gonder(con, islem, personel_id, yakin=None, gelen=None):
    kalemler = [dict(r) for r in con.execute("SELECT * FROM islem_kalem WHERE islem_id=?", (islem["id"],))]
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (islem["hasta_id"],)).fetchone()
    con.execute("UPDATE otp SET durum='gecersiz' WHERE islem_id=? AND durum='aktif'", (islem["id"],))
    kod = f"{secrets.randbelow(1_000_000):06d}"
    tuz = secrets.token_hex(16)
    hedef_tel = yakin["telefon"] if yakin else (gelen["telefon"] if gelen else hasta["telefon"])
    mesaj = sms_metni(CFG.get("genel", "eczane_adi"), kalemler, kod, islem["id"],
                      hasta["ad_soyad"] if (yakin or gelen) else None)
    sms_sinir(hedef_tel)
    ok, ref, ham = sms_gonder(hedef_tel, mesaj)
    sure = CFG.getint("sms", "kod_suresi_dakika") * 60
    t = time.time()
    maskeli = mesaj.replace(kod, "******")
    cur = con.execute(
        "INSERT INTO otp(islem_id, telefon, mesaj, kod_tuz, kod_hash, gonderim, gonderim_ts, son_gecerlilik_ts,"
        " durum, saglayici, saglayici_ref, saglayici_yanit, yakin_id, teslim_alan) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (islem["id"], hedef_tel, maskeli, tuz, sha256(tuz + kod), simdi(), t, t + sure,
         "aktif" if ok else "gecersiz", CFG.get("sms", "saglayici"), ref, ham[:2000], yakin["id"] if yakin else None,
         json.dumps(gelen, ensure_ascii=False) if gelen else None))
    denetime_yaz(con, personel_id, "SMS_KODU_GONDERILDI" if ok else "SMS_GONDERILEMEDI", islem["id"], {
        "otp_id": cur.lastrowid, "telefon": hedef_tel, "mesaj": maskeli,
        "saglayici": CFG.get("sms", "saglayici"), "saglayici_ref": ref,
        **({"yakin": yakin_ozet(yakin)} if yakin else {}), **({"teslim_alan": gelen} if gelen else {})})
    con.commit()
    if not ok:
        raise ApiHata("SMS gönderilemedi. " + sms_hata(ham), 502)
    sonuc = {"gonderildi": True, "telefon": telefon_goster(hedef_tel), "sure_dakika": sure // 60,
             "yakin": yakin_ozet(yakin) if yakin else None, "gelen": gelen}
    if test_modu():
        sonuc["test_kodu"] = kod
    return sonuc


# ----------------------------------------------------------------- sorgular
GERCEK_SAGLAYICI = ("netgsm", "iletimerkezi")


def islem_ozet(con, r):
    d = dict(r)
    d["kalemler"] = [dict(k) for k in con.execute(
        "SELECT k.id, k.barkod, k.ilac_adi, k.adet, k.seri_no, k.skt, k.parti_no, o.zaman AS odeme_zamani, "
        "p.ad AS odeme_personel FROM islem_kalem k LEFT JOIN kalem_odeme o ON o.kalem_id=k.id AND NOT EXISTS "
        "(SELECT 1 FROM kalem_odeme_iptal c WHERE c.kalem_odeme_id=o.id) LEFT JOIN personel p ON p.id=o.personel_id "
        "WHERE k.islem_id=? GROUP BY k.id ORDER BY k.id", (r["id"],))]
    d["telefon_g"] = telefon_goster(d.get("telefon"))
    d["kismi_odemeler"] = [dict(k) for k in con.execute(
        "SELECT k.id, k.zaman, k.notu, k.tutar, k.kalem_id, kl.ilac_adi, p.ad AS personel_adi, ki.zaman AS iptal_zamani, "
        "ki.sebep AS iptal_sebep FROM kismi_odeme k LEFT JOIN personel p ON p.id=k.personel_id "
        "LEFT JOIN kismi_iptal ki ON ki.kismi_id=k.id LEFT JOIN islem_kalem kl ON kl.id=k.kalem_id "
        "WHERE k.islem_id=? ORDER BY k.id", (r["id"],))]
    for k in d["kalemler"]:
        k["kismi"] = [{"tutar": x["tutar"], "zaman": x["zaman"]} for x in d["kismi_odemeler"]
                      if x["kalem_id"] == k["id"] and not x["iptal_zamani"]]
    d["odenen_ilac"] = sum(1 for k in d["kalemler"] if k["odeme_zamani"])
    d["kanit"] = None
    if d["durum"] == "onaylandi":
        s = [(x[0] or "").strip().lower() for x in con.execute(
            "SELECT saglayici FROM otp WHERE islem_id=? AND durum='kullanildi'", (r["id"],))]
        # sadece bilinen gerçek SMS firmasıyla kullanılmış kod "SMS kanıtı" sayılır (boş/bilinmeyen sağlayıcı sayılmaz)
        d["kanit"] = "sms" if any(x in GERCEK_SAGLAYICI for x in s) else ("test" if "sahte" in s else "yok")
        y = con.execute("SELECT y.id, y.ad, y.yakinlik, y.telefon, y.onay_zamani, y.durum FROM otp o JOIN yakin y ON "
                        "y.id=o.yakin_id WHERE o.islem_id=? AND o.durum='kullanildi' ORDER BY o.id DESC LIMIT 1",
                        (r["id"],)).fetchone()
        d["onay_yakin"] = dict(y, telefon_g=telefon_goster(y["telefon"])) if y else None
        g = con.execute("SELECT teslim_alan FROM otp WHERE islem_id=? AND durum='kullanildi' ORDER BY id DESC LIMIT 1",
                        (r["id"],)).fetchone()
        d["teslim_alan"] = json.loads(g[0]) if g and g[0] else None
        if d.get("ithal_id") and not d["teslim_alan"] and not d["onay_yakin"]:
            # 1.0.36: aktarılan kayıtta onaylayanın kim olduğu kaynağın kendi zincirindeki onay olayından okunur
            e = con.execute("SELECT veri FROM ithal_denetim WHERE islem_id=? AND olay='HASTA_KOD_ILE_ONAYLADI' "
                            "ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
            try:
                v = json.loads(e[0]) if e else None
            except ValueError:
                v = None
            if v and isinstance(v.get("teslim_alan"), dict):
                d["teslim_alan"] = {k: str(v["teslim_alan"].get(k)) for k in ("ad", "telefon", "tc") if v["teslim_alan"].get(k)}
            elif not v or v.get("yakin") or v.get("onaylayan"):
                d["onaylayan_belirsiz"] = True  # hasta onayladı diye gösterilmez
        if d["teslim_alan"]:
            d["gelen_bilgi"] = gelen_bilgi_durumu(con, r["id"])
        if d["teslim_alan"] and d["teslim_alan"].get("telefon"):
            d["teslim_alan"]["telefon_g"] = telefon_goster(d["teslim_alan"]["telefon"])
    return d


def gelen_bilgi_durumu(con, islem_id=None, talep_id=None):
    """Hasta yerine gelen kişi onayladığında hastaya zorunlu bilgi SMS'i gerçekten gitti mi (kayıtlardan bakılır;
    sabit metinle 'gönderildi' denmez)."""
    for tablo in ("denetim", "ithal_denetim"):
        if talep_id is not None and tablo == "ithal_denetim":
            continue
        q = (f"SELECT zaman FROM {tablo} WHERE olay='BILGI_SMS_GONDERILDI' AND "
             "json_extract(veri,'$.amac')='baska_kisi_islemi_bilgisi' AND ")
        r = (con.execute(q + "islem_id=? ORDER BY id LIMIT 1", (islem_id,)).fetchone() if talep_id is None else
             con.execute(q + "json_extract(veri,'$.talep')=? ORDER BY id LIMIT 1", (talep_id,)).fetchone())
        if r:
            return {"gonderildi": True, "zaman": r[0]}
    return {"gonderildi": False}


def tc_maske(tc):
    return (tc[:3] + "******" + tc[-2:]) if tc and len(tc) > 5 else tc


def maskele(ctx, d):
    """T.C. kimlik numarasını yönetici olmayan personele maskeli gösterir (KVKK: gereği kadar veri)."""
    p = ctx.get("personel")
    if p is not None and not p["yonetici"]:
        for k in ("tc_kimlik", "onay_tc"):
            if d.get(k):
                d[k] = tc_maske(d[k])
        if isinstance(d.get("teslim_alan"), dict) and d["teslim_alan"].get("tc"):
            d["teslim_alan"] = dict(d["teslim_alan"], tc=tc_maske(d["teslim_alan"]["tc"]))
    return d


ISLEM_SORGU = """
SELECT i.*, h.ad_soyad, h.telefon, h.tc_kimlik, h.kimlik_goruldu, p.ad AS personel_adi, po.ad AS onaylayan_adi,
       pd.ad AS odeme_personel_adi, pi.ad AS iptal_eden_adi
FROM islem i JOIN hasta h ON h.id=i.hasta_id
JOIN personel p ON p.id=i.personel_id
LEFT JOIN personel po ON po.id=i.onaylayan_id
LEFT JOIN personel pd ON pd.id=i.odeme_personel_id
LEFT JOIN personel pi ON pi.id=i.iptal_eden_id
"""


def islem_getir(con, iid):
    r = con.execute(ISLEM_SORGU + " WHERE i.id=?", (iid,)).fetchone()
    if not r:
        raise ApiHata("İşlem bulunamadı.", 404)
    return r


# ----------------------------------------------------------------- API
ROUTES = []


def route(method, pattern, giris=True, yonetici=False, kilitsiz=False):
    """kilitsiz: uzun süren ağ işi yapan (e-posta gibi) uç; ortak kilidi kendi içinde sadece gerektiği kadar alır."""
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn, giris, yonetici, kilitsiz))
        return fn
    return deco


@route("GET", "/api/durum", giris=False)
def api_durum(ctx, con):
    kurulum = con.execute("SELECT COUNT(*) FROM personel").fetchone()[0] == 0
    p = ctx["personel"]
    return {"uygulama": "VeresiyeOnay", "surum": SURUM,
            "kurulum_gerekli": kurulum, "eczane_adi": CFG.get("genel", "eczane_adi"),
            "sms_saglayici": CFG.get("sms", "saglayici"), "test_modu": test_modu(), "deneme": DENEME,
            "yeniden_baslatabilir": bool(EXE_YOLU), "tasindi": tasindi(),
            "db_saglik": DB_SAGLIK if p else {"dosya": DB_SAGLIK["dosya"], "zincir_saglam": DB_SAGLIK["zincir_saglam"],
                                               "anlam": bool(DB_SAGLIK.get("anlam"))},
            "oturum_dakika": OTURUM_SURESI // 60,
            "personel": {"id": p["id"], "ad": p["ad"], "yonetici": bool(p["yonetici"])} if p else None,
            # ağdaki başka bir bilgisayardan bakılıyorsa personel adları listelenmez, ad elle yazılır
            "ad_ile_giris": not _yerel(ctx),
            "personeller": [dict(r) for r in con.execute("SELECT id, ad FROM personel WHERE aktif=1 ORDER BY ad")]
                           if _yerel(ctx) or p else []}


def _yerel(ctx):
    return (ctx.get("istemci") or "127.0.0.1") in ("127.0.0.1", "::1", "localhost")


def _kurulum_yerel(ctx):
    """1.0.36: ilk kurulum ve ilk kayıt devri sadece programın çalıştığı bilgisayardan yapılır (ağdaki başka biri
    ilk yöneticiyi oluşturamasın, kayıt dosyasını değiştiremesin)."""
    if not _yerel(ctx):
        raise ApiHata("İlk kurulum sadece programın kurulu olduğu bilgisayardan yapılabilir.", 403)


ATLA = {"appdata", "node_modules", ".git", "$recycle.bin", "windows", "program files", "program files (x86)",
        "programdata", "site-packages", "__pycache__", "yedekler", "pencere_ayarlari"}


def eski_kayitlari_bul():
    """Bilgisayarda (kullanıcı klasörü ve programın çevresi) başka veresiye.db dosyalarını arar."""
    import tempfile
    # Geçici klasör de taranır: zip dosyası çıkarılmadan içinden açılan program kayıtlarını oraya yazmış olabilir
    kokler = [os.path.expanduser("~"), tempfile.gettempdir(), os.path.dirname(BASE), BASE]
    if os.name == "nt":
        kokler += [f"{h}:\\" for h in "CDEF" if os.path.exists(f"{h}:\\")]
    bulunan, gorulen = [], set()
    bitis = time.time() + 20
    for kok in kokler:
        kok_derinlik = kok.rstrip("\\/").count(os.sep)
        for dizin, alt, dosyalar in os.walk(kok):
            if time.time() > bitis:
                break
            derinlik = dizin.rstrip("\\/").count(os.sep) - kok_derinlik
            alt[:] = [a for a in alt if a.lower() not in ATLA and not a.startswith(".") and derinlik < 5]
            if "veresiye.db" in dosyalar:
                yol = os.path.normcase(os.path.abspath(os.path.join(dizin, "veresiye.db")))
                if yol in gorulen or yol == os.path.normcase(os.path.abspath(DB_PATH)):
                    continue
                gorulen.add(yol)
                oz = _db_ozet(os.path.join(dizin, "veresiye.db"))
                if oz and (oz["hasta"] or oz["islem"]):
                    bulunan.append(oz)
    return sorted(bulunan, key=lambda x: x["son_kayit"] or "", reverse=True)


def _iceri_alinabilir(con):
    return con.execute("SELECT COUNT(*) FROM islem").fetchone()[0] == 0


@route("GET", "/api/eski_kayitlar", giris=False)
def api_eski_kayitlar(ctx, con):
    kurulum = con.execute("SELECT COUNT(*) FROM personel").fetchone()[0] == 0
    if kurulum:
        _kurulum_yerel(ctx)
    if not kurulum and not (ctx["personel"] and ctx["personel"]["yonetici"]):
        raise ApiHata("Bu işlem için yönetici girişi gerekli.", 403)
    bulunan = eski_kayitlari_bul()
    for b in bulunan:
        try:
            k = sqlite3.connect(f"file:{b['yol']}?mode=ro", uri=True)
            r = k.execute("SELECT hash FROM denetim ORDER BY id DESC LIMIT 1").fetchone()
            k.close()
            b["eklendi"] = bool(r and con.execute("SELECT 1 FROM ithal WHERE kaynak_son_hash=?", (r[0],)).fetchone())
        except Exception:
            b["eklendi"] = False
    return {"bulunan": bulunan, "iceri_alinabilir": _iceri_alinabilir(con), "veri_klasoru": VERI_DIR}


@route("POST", "/api/eski_kayit_al", giris=False)
def api_eski_kayit_al(ctx, con):
    kurulum = con.execute("SELECT COUNT(*) FROM personel").fetchone()[0] == 0
    if kurulum:
        _kurulum_yerel(ctx)
    if not kurulum and not (ctx["personel"] and ctx["personel"]["yonetici"]):
        raise ApiHata("Bu işlem için yönetici girişi gerekli.", 403)
    if not _iceri_alinabilir(con):
        raise ApiHata("Bu programda zaten veresiye işlemleri var; üzerine eski kayıt alınamaz. Bize yazın, birleştirelim.")
    yol = ctx["veri"].get("yol") or ""
    if os.path.basename(yol) != "veresiye.db" or not os.path.isfile(yol) or not _db_ozet(yol):
        raise ApiHata("Seçilen dosya okunamadı.")
    # 1.0.36: kontrol edilen ile alınan aynı dosya olsun: önce bir kopya alınır, kontrol de aktarma da kopyadan yapılır
    kopya = os.path.join(VERI_DIR, "eski_kayit_kaynagi.tmp")
    try:
        shutil.copyfile(yol, kopya)
    except OSError:
        raise ApiHata("Seçilen dosya okunamadı.")
    try:
        _kopyayi_yukle(con, kopya, os.path.normcase(os.path.abspath(os.path.dirname(yol))) ==
                       os.path.normcase(os.path.abspath(DENEME_DIR)))
    finally:
        try:
            os.remove(kopya)
        except OSError:
            pass
    # eski klasörde SMS ayarı yapılmışsa ve burada hâlâ test modundaysa SADECE SMS ve eczane adı ayarları alınır
    eski_ayar = os.path.join(os.path.dirname(yol), "ayarlar.ini")
    c = None
    if os.path.isfile(eski_ayar):
        c = configparser.ConfigParser(interpolation=None)  # şifrelerde % olabilir
        try:
            c.read(eski_ayar, encoding="utf-8")
        except (configparser.Error, UnicodeDecodeError):
            c = None
    ayar_alindi = _ayarlari_al(_izinli_ayarlar(c)) if c else False
    _yukleme_bitir(yol)
    SESSIONS.clear()
    ctx["cerez"] = ""
    return {"ok": True, "ayar_alindi": ayar_alindi, "ozet": _db_ozet(DB_PATH)}


IZINLI_AYAR = {"netgsm": ("kullanici_kodu", "sifre", "baslik"), "iletimerkezi": ("api_key", "api_secret", "baslik")}


def _izinli_ayarlar(c):
    """Başka kurulumdan alınabilecek ayarlar: sadece SMS firması bilgileri ve eczane adı (izin listesi)."""
    saglayici = c.get("sms", "saglayici", fallback="sahte").strip().lower()
    if saglayici not in GERCEK_SAGLAYICI:
        return {}
    return {"saglayici": saglayici, "eczane_adi": c.get("genel", "eczane_adi", fallback="").strip()[:60],
            "sms": {a: c.get(saglayici, a, fallback="") for a in IZINLI_AYAR[saglayici]}}


def _ayarlari_al(a):
    if not a or not test_modu() or a.get("saglayici") not in GERCEK_SAGLAYICI:
        return False
    for anahtar in IZINLI_AYAR[a["saglayici"]]:
        _ayar_yaz(a["saglayici"], anahtar, str((a.get("sms") or {}).get(anahtar) or ""))
    if a.get("eczane_adi"):
        _ayar_yaz("genel", "eczane_adi", str(a["eczane_adi"])[:60])
    _ayar_yaz("sms", "saglayici", a["saglayici"])
    return True


def _kopyayi_yukle(con, kopya, deneme_klasoru=False):
    """Kontrol edilmiş kayıt kopyasını bu programın kayıt dosyası yapar (ilk kurulumda). con kapatılır."""
    k = sqlite3.connect(f"file:{kopya}?mode=ro", uri=True)
    k.row_factory = sqlite3.Row
    try:
        try:
            if k.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ApiHata("Seçilen dosya bozuk; alınmaz.")
            kden = k.execute("SELECT * FROM denetim ORDER BY id").fetchall()
        except sqlite3.DatabaseError:
            raise ApiHata("Gelen dosya bu programın kayıt dosyası değil ya da bozuk; alınmaz.")
    finally:
        k.close()
    if not _zincir_dogrula_rows(kden)[0]:
        raise ApiHata("Bu dosyanın denetim zinciri bozuk (kayıtları program dışından değiştirilmiş olabilir); alınmaz.")
    if deneme_klasoru or any(d["olay"] in ("DENEME_ORTAMI_KURULDU", "DENEME_KAYDI") for d in kden):
        raise ApiHata("Bu bir deneme ortamı dosyası; içindeki kayıtlar gerçek değil, alınmaz.")
    con.close()
    yedek_al()  # şimdiki (boş) kayıtların yedeği
    kaynak = sqlite3.connect(f"file:{kopya}?mode=ro", uri=True)
    hedef = sqlite3.connect(DB_PATH)
    try:
        kaynak.backup(hedef)  # kontrol edilmiş kopya aktarılır; eski dosyanın kendisi değişmez
    finally:
        kaynak.close()
        hedef.close()


def _yukleme_bitir(kaynak):
    db_hazirla(yedekle=False)
    c2 = baglan()
    denetime_yaz(c2, None, "ESKI_KAYITLAR_ALINDI", None, {"kaynak": kaynak})
    c2.commit()
    c2.close()


# ----------------------------------------------------------- 1.0.39: ağ üzerinden taşıma (USB'siz)
TASIMA = {}  # eski bilgisayarda: tek kullanımlık geri alma anahtarının özeti


@route("POST", "/api/tasima_ver", yonetici=True)
def api_tasima_ver(ctx, con):
    """ESKİ bilgisayarda çalışır: yeni (ana) bilgisayar bu adrese bağlanıp kayıtları ister. Önce burada kayıt tutma
    kapatılır (arada yeni kayıt olmasın), sonra kayıtların tutarlı bir kopyası ve izinli ayarlar gönderilir."""
    if _yerel(ctx):
        raise ApiHata("Kayıtlar, yeni bilgisayardaki programın ilk açılış ekranından alınır.")
    if DENEME or tasindi():
        raise ApiHata("Bu bilgisayardaki kayıtlar taşınamaz (deneme ortamı ya da zaten taşınmış).")
    zaman = simdi()
    _ayar_yaz("genel", "tasindi", zaman)  # bu andan sonra bu bilgisayarda yeni istek kabul edilmez
    try:
        denetime_yaz(con, ctx["personel"]["id"], "KAYITLAR_TASINDI", None, {"zaman": zaman, "alan": ctx.get("istemci")})
        con.commit()
        yol = yedek_al()
        if not yol:
            raise ApiHata("Bu bilgisayarda kayıtların kopyası alınamadı. " + (YEDEK_HATA["son"] or ""))
        with open(yol, "rb") as f:
            veri = f.read()
        c = configparser.ConfigParser(interpolation=None)
        c.read(CFG_PATH, encoding="utf-8")
        anahtar = secrets.token_urlsafe(24)
        TASIMA["anahtar"] = sha256(anahtar)
        return {"db": base64.b64encode(veri).decode(), "ozet": hashlib.sha256(veri).hexdigest(),
                "ayar": _izinli_ayarlar(c), "geri_al": anahtar}
    except Exception:
        _ayar_yaz("genel", "tasindi", "")
        raise


@route("POST", "/api/tasima_iptal", giris=False)
def api_tasima_iptal(ctx, con):
    """Yeni bilgisayar kayıtları kuramazsa eski bilgisayardaki kapatmayı geri alır (tek kullanımlık anahtarla)."""
    a = str(ctx["veri"].get("geri_al") or "")
    if not TASIMA.get("anahtar") or not hmac.compare_digest(sha256(a), TASIMA["anahtar"]):
        raise ApiHata("Geçersiz istek.", 403)
    TASIMA.clear()
    _ayar_yaz("genel", "tasindi", "")
    denetime_yaz(con, None, "KAYIT_TASIMA_GERI_ALINDI", None, {})
    con.commit()
    return {"ok": True}


def _uzak_istek(op, adres, yol, veri):
    req = urllib.request.Request(adres + yol, data=json.dumps(veri).encode(),
                                 headers={"Content-Type": "application/json", "X-Veresiye": "1"})
    try:
        with op.open(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            hata = json.loads(e.read()).get("hata")
        except Exception:
            hata = None
        raise ApiHata("Eski bilgisayar: " + (hata or f"istek reddedildi ({e.code})."))
    except (urllib.error.URLError, OSError, ValueError):
        raise ApiHata("Eski bilgisayara bağlanılamadı. Adresi kontrol edin; eski bilgisayarda program açık olmalı ve "
                      "Yönetim > 'Diğer bilgisayarlardan bağlanmayı aç' yapılmış olmalı.")


@route("POST", "/api/tasima_al", giris=False)
def api_tasima_al(ctx, con):
    """YENİ bilgisayarda, ilk kurulumda: eski bilgisayara ağ üzerinden bağlanıp bütün kayıtları ve SMS ayarını alır."""
    import http.cookiejar
    if con.execute("SELECT COUNT(*) FROM personel").fetchone()[0] > 0 or not _iceri_alinabilir(con):
        raise ApiHata("Bu programda zaten kayıt var; taşıma sadece ilk kurulumda yapılır.")
    _kurulum_yerel(ctx)
    v = ctx["veri"]
    adres = str(v.get("adres") or "").strip().rstrip("/")
    if not re.match(r"^https?://", adres):
        adres = "http://" + adres
    u = urllib.parse.urlparse(adres)
    if u.scheme != "http" or not u.hostname or u.path not in ("", "/") or u.hostname in ("127.0.0.1", "localhost", "::1"):
        raise ApiHata("Eski bilgisayarın adresini, orada Yönetim'de yazdığı gibi girin (ör. http://LAPTOP:8765).")
    adres = f"http://{u.netloc}"
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}),  # eczane içi bağlantı vekil sunucudan geçmesin
                                     urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    _uzak_istek(op, adres, "/api/giris", {"personel_ad": str(v.get("ad") or ""), "pin": str(v.get("pin") or "")})
    r = _uzak_istek(op, adres, "/api/tasima_ver", {})
    kopya = os.path.join(VERI_DIR, "tasima_kaynagi.tmp")
    try:
        veri = base64.b64decode(r.get("db") or "")
        if hashlib.sha256(veri).hexdigest() != r.get("ozet"):
            raise ApiHata("Kayıtlar eksik geldi; yeniden deneyin.")
        with open(kopya, "wb") as f:
            f.write(veri)
        _kopyayi_yukle(con, kopya)
    except Exception as e:
        try:  # eski bilgisayarda kayıt tutma yeniden açılsın, kayıtlar orada kalsın
            _uzak_istek(op, adres, "/api/tasima_iptal", {"geri_al": r.get("geri_al")})
        except ApiHata:
            pass
        if isinstance(e, ApiHata):
            raise
        print("Taşıma kurulamadı:", e)
        raise ApiHata("Kayıtlar bu bilgisayara kurulamadı; eski bilgisayarda kayıtlar olduğu gibi duruyor.")
    finally:
        try:
            os.remove(kopya)
        except OSError:
            pass
    ayar_alindi = _ayarlari_al(r.get("ayar"))
    _yukleme_bitir(adres)
    SESSIONS.clear()
    ctx["cerez"] = ""
    return {"ok": True, "ayar_alindi": ayar_alindi, "ozet": _db_ozet(DB_PATH)}


def _zincir_dogrula_rows(rows):
    onceki = "0" * 64
    for r in rows:
        beklenen = sha256(f"{onceki}|{r['zaman']}|{r['personel_id']}|{r['olay']}|{r['islem_id']}|{r['veri']}")
        if r["onceki_hash"] != onceki or r["hash"] != beklenen:
            return False, onceki
        onceki = r["hash"]
    return True, onceki


def _iso(x, bos=True):
    """Aktarılan dosyadaki tarihleri doğrular (tarih yerine başka bir şey yazılmışsa aktarma durur)."""
    if x is None and bos:
        return None
    try:
        datetime.fromisoformat(str(x))
        return str(x)
    except ValueError:
        raise ApiHata("Kaynak dosyada geçersiz tarih var; bu dosya aktarılamaz.")


def _tablo_var(k, ad):
    return bool(k.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (ad,)).fetchone())


def _ithal_yeni_hareketler(con, k, ilk_hash, onceki):
    """Aynı kaynağın yeni kopyasında, daha önce aktarılmış veresiyelere sonradan eklenen hareketleri bulur
    (borçtan düşme, geri açma, onay/iptal, kısmi ödeme ve geri alınması)."""
    sonuc = []
    kismi_var, iptal_var = _tablo_var(k, "kismi_odeme"), _tablo_var(k, "kismi_iptal")
    for src in onceki:
        src = dict(src)
        h = con.execute("SELECT i.* FROM islem i JOIN ithal t ON t.id=i.ithal_id WHERE t.kaynak_ilk_hash=? AND i.eski_no=? "
                        "ORDER BY i.id LIMIT 1", (ilk_hash, src["id"])).fetchone()
        if not h:
            continue
        g = {"hedef": h["id"], "eski_no": src["id"], "kismi": [], "iptal": [], "ilac": [], "ilac_iptal": []}
        # kaynak ilaç satırı -> buradaki satır (aynı sırayla aktarıldılar)
        ks = [r[0] for r in k.execute("SELECT id FROM islem_kalem WHERE islem_id=? ORDER BY id", (src["id"],))]
        hs = [r[0] for r in con.execute("SELECT id FROM islem_kalem WHERE islem_id=? ORDER BY id", (h["id"],))]
        klmap = dict(zip(ks, hs)) if len(ks) == len(hs) else {}
        if klmap and _tablo_var(k, "kalem_odeme"):
            mevcut_o = {}
            for x in con.execute("SELECT o.*, c.id AS iptal_id FROM kalem_odeme o LEFT JOIN kalem_odeme_iptal c "
                                 "ON c.kalem_odeme_id=o.id WHERE o.islem_id=?", (h["id"],)):
                mevcut_o.setdefault((x["kalem_id"], x["zaman"]), []).append(x)
            ipt_var = _tablo_var(k, "kalem_odeme_iptal")
            for x in k.execute("SELECT * FROM kalem_odeme WHERE islem_id=? ORDER BY id", (src["id"],)):
                if x["kalem_id"] not in klmap:
                    continue
                anahtar = (klmap[x["kalem_id"]], _iso(x["zaman"], False))
                eslesen = mevcut_o.get(anahtar) or []
                hedef_o = eslesen.pop(0) if eslesen else None
                kiptal = k.execute("SELECT * FROM kalem_odeme_iptal WHERE kalem_odeme_id=?", (x["id"],)).fetchone() \
                    if ipt_var else None
                if not hedef_o:
                    g["ilac"].append({"kalem_id": anahtar[0], "zaman": anahtar[1], "personel_id": x["personel_id"],
                                      "notu": x["notu"], "iptal": dict(kiptal) if kiptal else None})
                elif kiptal and not hedef_o["iptal_id"]:
                    g["ilac_iptal"].append({**dict(kiptal), "kalem_odeme_id": hedef_o["id"]})
        if h["durum"] == "bekliyor" and src["durum"] in ("onaylandi", "iptal"):
            g["durum"] = src
            var = {(x["gonderim"], x["kod_hash"]) for x in con.execute("SELECT gonderim, kod_hash FROM otp WHERE islem_id=?",
                                                                       (h["id"],))}
            g["otp"] = [dict(o) for o in k.execute("SELECT * FROM otp WHERE islem_id=? ORDER BY id", (src["id"],))
                        if (_iso(o["gonderim"], False), o["kod_hash"]) not in var]
            for o in g["otp"]:
                y = k.execute("SELECT * FROM yakin WHERE id=?", (o["yakin_id"],)).fetchone() \
                    if o.get("yakin_id") and _tablo_var(k, "yakin") else None
                o["_yakin"] = dict(y) if y else None
            g["hasta"] = h["hasta_id"]
        if h["durum"] != "iptal" and (src["durum"] == "onaylandi" or h["durum"] == "onaylandi") \
                and _iso(src.get("odeme_zamani")) != h["odeme_zamani"]:
            g["odeme"] = src
        if kismi_var:
            mevcut = {}
            for x in con.execute("SELECT k.*, c.id AS iptal_id FROM kismi_odeme k LEFT JOIN kismi_iptal c ON c.kismi_id=k.id "
                                 "WHERE k.islem_id=?", (h["id"],)):
                mevcut.setdefault((x["zaman"], x["tutar"]), []).append(x)
            for x in k.execute("SELECT * FROM kismi_odeme WHERE islem_id=? ORDER BY id", (src["id"],)):
                x = dict(x)
                tutar = tutar_bicim(tutar_kurus(x["tutar"])) if x.get("tutar") else x.get("tutar")
                anahtar = (_iso(x["zaman"], False), tutar)
                eslesen = mevcut.get(anahtar) or []
                hedef_k = eslesen.pop(0) if eslesen else None
                kiptal = k.execute("SELECT * FROM kismi_iptal WHERE kismi_id=?", (x["id"],)).fetchone() if iptal_var else None
                if not hedef_k:
                    g["kismi"].append({"zaman": anahtar[0], "tutar": tutar, "personel_id": x.get("personel_id"),
                                       "notu": x.get("notu"), "iptal": dict(kiptal) if kiptal else None,
                                       "kalem_id": klmap.get(x.get("kalem_id"))})
                elif kiptal and not hedef_k["iptal_id"]:
                    g["iptal"].append({**dict(kiptal), "kismi_id": hedef_k["id"]})
        # 1.0.36: bu dosyada kayda sonradan YEREL ödeme hareketi yapıldıysa (hasta burada kodla onayladıysa)
        # kaynak kopyanın ödeme durumu onun üzerine yazılmaz; çakışma olarak gösterilir, yerel hareket korunur
        if ("odeme" in g or g["kismi"] or g["iptal"] or g["ilac"] or g["ilac_iptal"]) and con.execute(
                "SELECT 1 FROM denetim WHERE islem_id=? AND olay IN " + ODEME_OLAYLARI + " LIMIT 1", (h["id"],)).fetchone():
            g.pop("odeme", None)
            g["kismi"], g["iptal"], g["ilac"], g["ilac_iptal"] = [], [], [], []
            g["cakisma"] = True
        if "durum" in g or "odeme" in g or g["kismi"] or g["iptal"] or g["ilac"] or g["ilac_iptal"] or g.get("cakisma"):
            sonuc.append(g)
    return sonuc


ODEME_OLAYLARI = ("('BORCTAN_DUSULDU','BORCTAN_DUSME_GERI_ALINDI','KISMI_ODEME','KISMI_ODEME_GERI_ALINDI','ILAC_ODENDI',"
                  "'ILAC_ODEMESI_GERI_ALINDI')")


def _ithal_teslim(o):
    """1.0.36: kaynakta kodu hasta yerine gelen kişi onayladıysa bu bilgi aktarımda kaybolmaz
    (kaybolursa kayıt yanlışlıkla 'hasta onayladı' görünürdü)."""
    t = o["teslim_alan"] if "teslim_alan" in o.keys() else None  # eski kaynakta bu sütun yok
    if not t:
        return None
    try:
        v = json.loads(t)
        if not isinstance(v, dict) or not str(v.get("ad") or "").strip() or not re.fullmatch(r"5\d{9}", str(v.get("telefon") or "")):
            raise ValueError
    except (TypeError, ValueError):
        raise ApiHata("Kaynak dosyada 'hasta yerine gelen kişi' bilgisi bozuk bir kayıt var; bu dosya aktarılamaz.")
    return json.dumps({k: str(v[k]) for k in ("ad", "telefon", "tc") if v.get(k)}, ensure_ascii=False)


def _ithal_yakin(con, y, hedef_hasta, ithal_id=None):
    """Aktarılan kodun gittiği yetkili yakını bu dosyada bulur ya da (aktarıldığı belli olacak şekilde) ekler."""
    if not y:
        return None
    r = con.execute("SELECT id FROM yakin WHERE hasta_id=? AND telefon=? AND onay_zamani IS ?",
                    (hedef_hasta, y["telefon"], _iso(y.get("onay_zamani")))).fetchone()
    if r:
        return r[0]
    return con.execute(
        "INSERT INTO yakin(hasta_id, ad, yakinlik, telefon, durum, olusturma, kod_tuz, kod_hash, saglayici, saglayici_ref, mesaj,"
        " hasta_telefon, onay_zamani, kaldirma_zamani, kaldirma_sebep, ithal_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        # 1.0.36: aktarılan yetki burada ASLA canlı (aktif) olmaz; sadece o kodun kime gittiğinin geçmiş kanıtıdır.
        # Bu dosyada o yakına kod gidebilmesi için hastadan burada yeniden yetki kodu alınmalıdır.
        (hedef_hasta, str(y["ad"]), str(y["yakinlik"]), y["telefon"],
         "kaldirildi" if y["durum"] in ("aktif", "kaldirildi") else "gecersiz", _iso(y["olusturma"], False), y.get("kod_tuz"),
         y.get("kod_hash"), y.get("saglayici"), y.get("saglayici_ref"), y.get("mesaj"), y.get("hasta_telefon"),
         _iso(y.get("onay_zamani")), _iso(y.get("kaldirma_zamani")) or simdi(),
         y.get("kaldirma_sebep") or YAKIN_AKTARILDI, ithal_id or -1)).lastrowid


YAKIN_AKTARILDI = "Başka kayıt dosyasından aktarıldı (geçmiş kayıt); burada kullanmak için hastadan yeniden yetki alınmalı"


def _ithal_hareket_uygula(con, guncel, P):
    ozet = []
    for g in guncel:
        for o in g.get("otp", []):
            con.execute("INSERT INTO otp(islem_id, telefon, mesaj, kod_tuz, kod_hash, gonderim, gonderim_ts,"
                        " son_gecerlilik_ts, deneme, durum, saglayici, saglayici_ref, saglayici_yanit, teslim_durumu,"
                        " teslim_zamani, yakin_id, teslim_alan) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (g["hedef"], o["telefon"], o["mesaj"], o["kod_tuz"], o["kod_hash"], _iso(o["gonderim"], False),
                         o["gonderim_ts"], o["son_gecerlilik_ts"], o["deneme"],
                         "gecersiz" if o["durum"] == "aktif" else o["durum"], o["saglayici"], o["saglayici_ref"],
                         o["saglayici_yanit"], o.get("teslim_durumu"), _iso(o.get("teslim_zamani")),
                         _ithal_yakin(con, o.get("_yakin"), g.get("hasta")), _ithal_teslim(o)))
        if "durum" in g:
            s = g["durum"]
            con.execute("UPDATE islem SET durum=?, onay_zamani=?, onaylayan_id=?, iptal_zamani=?, iptal_eden_id=?, "
                        "onay_ad=?, onay_tc=?, onay_telefon=? WHERE id=?",
                        (s["durum"], _iso(s.get("onay_zamani")), P(s.get("onaylayan_id")), _iso(s.get("iptal_zamani")),
                         P(s.get("iptal_eden_id")), s.get("onay_ad"), s.get("onay_tc"), s.get("onay_telefon"), g["hedef"]))
        if "odeme" in g:
            s = g["odeme"]
            con.execute("UPDATE islem SET odeme_zamani=?, odeme_personel_id=?, odeme_notu=? WHERE id=?",
                        (_iso(s.get("odeme_zamani")), P(s.get("odeme_personel_id")), s.get("odeme_notu"), g["hedef"]))
        for x in g["kismi"]:
            yeni = con.execute("INSERT INTO kismi_odeme(islem_id, zaman, personel_id, notu, tutar, kalem_id) VALUES(?,?,?,?,?,?)",
                               (g["hedef"], x["zaman"], P(x["personel_id"]), x["notu"], x["tutar"], x.get("kalem_id"))).lastrowid
            if x["iptal"]:
                g["iptal"].append({**x["iptal"], "kismi_id": yeni})
        for x in g["iptal"]:
            con.execute("INSERT INTO kismi_iptal(kismi_id, zaman, personel_id, sebep, talep_id) VALUES(?,?,?,?,NULL)",
                        (x["kismi_id"], _iso(x["zaman"], False), P(x.get("personel_id")), x.get("sebep")))
        for x in g.get("ilac", []):
            yeni = con.execute("INSERT INTO kalem_odeme(kalem_id, islem_id, zaman, personel_id, notu) VALUES(?,?,?,?,?)",
                               (x["kalem_id"], g["hedef"], x["zaman"], P(x["personel_id"]), x["notu"])).lastrowid
            if x["iptal"]:
                g["ilac_iptal"].append({**x["iptal"], "kalem_odeme_id": yeni})
        for x in g.get("ilac_iptal", []):
            con.execute("INSERT INTO kalem_odeme_iptal(kalem_odeme_id, zaman, personel_id, sebep) VALUES(?,?,?,?)",
                        (x["kalem_odeme_id"], _iso(x["zaman"], False), P(x.get("personel_id")), x.get("sebep")))
        ozet.append({"islem": g["hedef"], "eski_no": g["eski_no"], "durum": "durum" in g, "odeme": "odeme" in g,
                     "kismi": len(g["kismi"]), "kismi_iptal": len(g["iptal"]), "ilac_odeme": len(g.get("ilac", [])),
                     "ilac_odeme_iptal": len(g.get("ilac_iptal", [])), "cakisma": bool(g.get("cakisma"))})
    return ozet


@route("POST", "/api/eski_kayit_birlestir", yonetici=True)
def api_eski_kayit_birlestir(ctx, con):
    """Başka bir kayıt dosyasındaki hastaları, ilaçları, veresiye işlemlerini ve kısmi ödemeleri mevcut kayıtlara EKLER.
    Hiçbir mevcut kayıt silinmez/değişmez. Kaynağın denetim zinciri birebir saklanır ve bu programın
    zincirine kaynağın son özeti (hash) yazılarak bağlanır. Zinciri bozuk dosya ve deneme dosyası alınmaz."""
    yol = ctx["veri"].get("yol") or ""
    if os.path.basename(yol) != "veresiye.db" or not os.path.isfile(yol) or not _db_ozet(yol):
        raise ApiHata("Seçilen dosya okunamadı.")
    if os.path.normcase(os.path.abspath(yol)) == os.path.normcase(os.path.abspath(DB_PATH)):
        raise ApiHata("Bu, programın şu anki kayıt dosyası.")
    # kontrol edilen ile aktarılan aynı dosya olsun: kaynak önce bir kez kopyalanır, her şey kopyadan okunur
    kopya = os.path.join(VERI_DIR, "aktarma_kaynagi.tmp")
    try:
        shutil.copyfile(yol, kopya)
    except OSError:
        raise ApiHata("Seçilen dosya okunamadı.")
    k = sqlite3.connect(f"file:{kopya}?mode=ro", uri=True)
    k.row_factory = sqlite3.Row
    try:
        if k.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ApiHata("Seçilen dosya bozuk; aktarılamaz.")
        kden = k.execute("SELECT * FROM denetim ORDER BY id").fetchall()
        saglam, son_hash = _zincir_dogrula_rows(kden)
        if not saglam:
            raise ApiHata("Bu dosyanın denetim zinciri bozuk (kayıtları program dışından değiştirilmiş olabilir). "
                          "Kanıt değeri tartışmalı olacağı için aktarılmaz.")
        if not kden:
            raise ApiHata("Bu dosyada denetim kaydı yok; aktarılamaz.")
        if (any(d["olay"] in ("DENEME_ORTAMI_KURULDU", "DENEME_KAYDI") for d in kden)
                or os.path.normcase(os.path.abspath(os.path.dirname(yol))) == os.path.normcase(os.path.abspath(DENEME_DIR))):
            raise ApiHata("Bu bir deneme ortamı dosyası; içindeki kayıtlar gerçek değil, aktarılmaz.")
        ilk_hash = kden[0]["hash"]
        con.execute("UPDATE ithal SET kaynak_ilk_hash=(SELECT hash FROM ithal_denetim d WHERE d.ithal_id=ithal.id "
                    "ORDER BY eski_id LIMIT 1) WHERE kaynak_ilk_hash IS NULL")
        onceden_map = {}
        for r in con.execute("SELECT i.eski_no, i.id FROM islem i JOIN ithal t ON t.id=i.ithal_id "
                             "WHERE t.kaynak_ilk_hash=? ORDER BY i.id", (ilk_hash,)):
            onceden_map.setdefault(r[0], r[1])
        onceden = set(onceden_map)
        if con.execute("SELECT 1 FROM ithal WHERE kaynak_son_hash=?", (son_hash,)).fetchone():
            raise ApiHata("Bu kayıtlar daha önce eklenmiş.")
        kaynak_islem = k.execute("SELECT * FROM islem ORDER BY id").fetchall()
        alinacak = [i for i in kaynak_islem if i["id"] not in onceden]
        guncel = _ithal_yeni_hareketler(con, k, ilk_hash, [i for i in kaynak_islem if i["id"] in onceden])
        if kaynak_islem and not alinacak and not guncel:
            raise ApiHata("Bu dosyadaki bütün veresiyeler ve hareketleri daha önce eklenmiş.")
        # telefonu aynı ama T.C. numarası farklı hasta varsa (numara el değiştirmiş olabilir) aktarma yapılmaz
        catisma, uyari = [], []
        for h in k.execute("SELECT * FROM hasta"):
            var = con.execute("SELECT * FROM hasta WHERE telefon=?", (h["telefon"],)).fetchone()
            if not var:
                continue
            ktc = h["tc_kimlik"] if "tc_kimlik" in h.keys() else None
            ayni_tc = bool(ktc and var["tc_kimlik"] and ktc == var["tc_kimlik"])
            if ktc and var["tc_kimlik"] and ktc != var["tc_kimlik"]:
                catisma.append(f"{h['ad_soyad']} / {var['ad_soyad']} ({telefon_goster(h['telefon'])}, T.C. farklı)")
            elif ara_bicim(" ".join(str(h["ad_soyad"]).split())) != ara_bicim(var["ad_soyad"]) and not ayni_tc:
                catisma.append(f"{h['ad_soyad']} / {var['ad_soyad']} ({telefon_goster(h['telefon'])}, ad farklı)")
        if catisma:
            raise ApiHata("Aynı telefon numarası iki dosyada farklı kişilere kayıtlı görünüyor (adı ya da T.C. numarası "
                          "farklı). Yanlış hastaya borç yazılmasın diye aktarma yapılmadı. Önce hasta adlarını iki tarafta "
                          "aynı yapın ya da T.C. numaralarını girin: " + "; ".join(catisma[:5]))
        con.commit()
        yedek_al()  # birleştirmeden önceki halin yedeği
        pid = ctx["personel"]["id"]
        cur = con.execute("INSERT INTO ithal(zaman, kaynak, kaynak_son_hash, kaynak_zincir_saglam, ozet, kaynak_ilk_hash)"
                          " VALUES(?,?,?,?,?,?)", (simdi(), yol, son_hash, 1, "{}", ilk_hash))
        iid = cur.lastrowid
        # personel: aynı ad varsa ona eşle, yoksa sadece kayıtlarda adı görünsün diye GİRİŞ YAPAMAZ (pasif) olarak ekle
        pmap, padi = {}, {}
        for p in k.execute("SELECT * FROM personel"):
            padi[p["id"]] = p["ad"]
            var = con.execute("SELECT id FROM personel WHERE ara(ad)=?", (ara_bicim(p["ad"]),)).fetchone()
            if var:
                pmap[p["id"]] = var[0]
            else:
                pmap[p["id"]] = con.execute(
                    "INSERT INTO personel(ad, pin_tuz, pin_hash, yonetici, aktif, olusturma) VALUES(?,?,?,0,0,?)",
                    (p["ad"], secrets.token_hex(16), "aktarildi-giris-yok", _iso(p["olusturma"], False))).lastrowid
        P = lambda x: pmap.get(x) if x is not None else None
        # hasta: aynı telefon varsa ona eşle
        hmap, yeni_hasta = {}, 0
        for h in k.execute("SELECT * FROM hasta"):
            h = dict(h)
            var = con.execute("SELECT id FROM hasta WHERE telefon=?", (h["telefon"],)).fetchone()
            if var:
                hmap[h["id"]] = var[0]
            else:
                yeni_hasta += 1
                hmap[h["id"]] = con.execute(
                    "INSERT INTO hasta(ad_soyad, telefon, aydinlatma_zamani, olusturma, olusturan_id, tc_kimlik, kimlik_goruldu)"
                    " VALUES(?,?,?,?,?,?,?)", (str(h["ad_soyad"]), telefon_duzelt(h["telefon"]), _iso(h.get("aydinlatma_zamani")),
                                               _iso(h["olusturma"], False), P(h.get("olusturan_id")), h.get("tc_kimlik"),
                                               1 if h.get("kimlik_goruldu") else 0)).lastrowid
        for i in k.execute("SELECT * FROM ilac"):
            con.execute("INSERT OR IGNORE INTO ilac(barkod, ad) VALUES(?,?)", (i["barkod"], i["ad"]))
        # işlemler (orijinal tarih ve personel bilgileriyle)
        imap, kanitsiz, klmap = {}, 0, {}
        for i in alinacak:
            i = dict(i)
            yeni = con.execute(
                "INSERT INTO islem(hasta_id, personel_id, durum, olusturma, notlar, ithal_id, eski_no) VALUES(?,?,?,?,?,?,?)",
                (hmap[i["hasta_id"]], P(i["personel_id"]), "bekliyor", _iso(i["olusturma"], False), i.get("notlar"), iid,
                 i["id"])).lastrowid
            imap[i["id"]] = yeni
            for kl in k.execute("SELECT * FROM islem_kalem WHERE islem_id=? ORDER BY id", (i["id"],)):
                try:
                    ham = kl["adet"]
                    if isinstance(ham, float) or not re.fullmatch(r"\d{1,3}", str(ham).strip()):
                        raise ValueError  # kesirli ya da sayı olmayan adet yuvarlanmaz, dosya reddedilir
                    adet = int(str(ham).strip())
                    if not 1 <= adet <= 999:
                        raise ValueError
                except (TypeError, ValueError):
                    raise ApiHata("Kaynak dosyada geçersiz ilaç adedi var; bu dosya aktarılamaz.")
                kk = {x: (str(kl[x])[:20] if x in kl.keys() and kl[x] is not None else None) for x in ("seri_no", "skt", "parti_no")}
                klmap[kl["id"]] = con.execute(
                    "INSERT INTO islem_kalem(islem_id, barkod, ilac_adi, adet, seri_no, skt, parti_no) VALUES(?,?,?,?,?,?,?)",
                    (yeni, kl["barkod"], str(kl["ilac_adi"]), adet, kk["seri_no"], kk["skt"], kk["parti_no"])).lastrowid
            kodlu = False
            for o in k.execute("SELECT * FROM otp WHERE islem_id=? ORDER BY id", (i["id"],)):
                o = dict(o)
                kodlu = kodlu or (o["durum"] == "kullanildi" and (o["saglayici"] or "").strip().lower() in GERCEK_SAGLAYICI)
                ky = k.execute("SELECT * FROM yakin WHERE id=?", (o["yakin_id"],)).fetchone() \
                    if o.get("yakin_id") and _tablo_var(k, "yakin") else None
                con.execute("INSERT INTO otp(islem_id, telefon, mesaj, kod_tuz, kod_hash, gonderim, gonderim_ts,"
                            " son_gecerlilik_ts, deneme, durum, saglayici, saglayici_ref, saglayici_yanit, teslim_durumu,"
                            " teslim_zamani, yakin_id, teslim_alan) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (yeni, o["telefon"], o["mesaj"], o["kod_tuz"], o["kod_hash"], _iso(o["gonderim"], False),
                             o["gonderim_ts"], o["son_gecerlilik_ts"], o["deneme"],
                             "gecersiz" if o["durum"] == "aktif" else o["durum"], o["saglayici"], o["saglayici_ref"],
                             o["saglayici_yanit"], o.get("teslim_durumu"), _iso(o.get("teslim_zamani")),
                             _ithal_yakin(con, dict(ky) if ky else None, hmap[i["hasta_id"]], iid), _ithal_teslim(o)))
            if i["durum"] == "onaylandi" and not kodlu:
                kanitsiz += 1
            con.execute("UPDATE islem SET durum=?, onay_zamani=?, onaylayan_id=?, odeme_zamani=?, odeme_personel_id=?,"
                        " odeme_notu=?, iptal_zamani=?, iptal_eden_id=?, onay_ad=?, onay_tc=?, onay_telefon=? WHERE id=?",
                        (i["durum"] if i["durum"] in ("bekliyor", "onaylandi", "iptal") else "iptal",
                         _iso(i.get("onay_zamani")), P(i.get("onaylayan_id")), _iso(i.get("odeme_zamani")),
                         P(i.get("odeme_personel_id")), i.get("odeme_notu"), _iso(i.get("iptal_zamani")),
                         P(i.get("iptal_eden_id")), i.get("onay_ad"), i.get("onay_tc"), i.get("onay_telefon"), yeni))
        # kısmi ödemeler ve geri alınmaları
        kmap, kismi_adet = {}, 0
        if _tablo_var(k, "kismi_odeme"):
            for x in k.execute("SELECT * FROM kismi_odeme ORDER BY id"):
                x = dict(x)
                if x["islem_id"] not in imap:
                    continue
                tutar = x.get("tutar")
                if tutar:
                    tutar = tutar_bicim(tutar_kurus(tutar))
                kmap[x["id"]] = con.execute(
                    "INSERT INTO kismi_odeme(islem_id, zaman, personel_id, notu, tutar, kalem_id) VALUES(?,?,?,?,?,?)",
                    (imap[x["islem_id"]], _iso(x["zaman"], False), P(x.get("personel_id")), x.get("notu"), tutar,
                     klmap.get(x.get("kalem_id")))).lastrowid
                kismi_adet += 1
        if _tablo_var(k, "kismi_iptal"):
            for x in k.execute("SELECT * FROM kismi_iptal ORDER BY id"):
                if x["kismi_id"] in kmap:
                    con.execute("INSERT INTO kismi_iptal(kismi_id, zaman, personel_id, sebep, talep_id) VALUES(?,?,?,?,NULL)",
                                (kmap[x["kismi_id"]], _iso(x["zaman"], False), P(x["personel_id"]), x["sebep"]))
        # ilaç ilaç ödemeler ve geri alınmaları (1.0.33 ve sonrası kaynak)
        if _tablo_var(k, "kalem_odeme"):
            komap = {}
            for x in k.execute("SELECT * FROM kalem_odeme ORDER BY id"):
                if x["islem_id"] in imap and x["kalem_id"] in klmap:
                    komap[x["id"]] = con.execute(
                        "INSERT INTO kalem_odeme(kalem_id, islem_id, zaman, personel_id, notu, talep_id) VALUES(?,?,?,?,?,NULL)",
                        (klmap[x["kalem_id"]], imap[x["islem_id"]], _iso(x["zaman"], False), P(x["personel_id"]),
                         x["notu"])).lastrowid
            if _tablo_var(k, "kalem_odeme_iptal"):
                for x in k.execute("SELECT * FROM kalem_odeme_iptal ORDER BY id"):
                    if x["kalem_odeme_id"] in komap:
                        con.execute("INSERT INTO kalem_odeme_iptal(kalem_odeme_id, zaman, personel_id, sebep) VALUES(?,?,?,?)",
                                    (komap[x["kalem_odeme_id"]], _iso(x["zaman"], False), P(x["personel_id"]), x["sebep"]))
        guncellenen = _ithal_hareket_uygula(con, guncel, P)
        cakisan = {g["islem"] for g in guncellenen if g.get("cakisma")}  # uygulanmayan kaynak olayları bu kayda bağlanmaz
        for d in kden:
            con.execute("INSERT INTO ithal_denetim(ithal_id, eski_id, zaman, personel_id, personel_adi, olay, eski_islem_id,"
                        " islem_id, veri, onceki_hash, hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (iid, d["id"], d["zaman"], d["personel_id"], padi.get(d["personel_id"]), d["olay"], d["islem_id"],
                         imap.get(d["islem_id"]) or (onceden_map.get(d["islem_id"]) if onceden_map.get(d["islem_id"])
                                                     not in cakisan else None), d["veri"], d["onceki_hash"], d["hash"]))
        ozet = {"kaynak": yol, "yeni_hasta": yeni_hasta, "islem": len(imap), "kismi_odeme": kismi_adet,
                "atlanan_onceden_eklenmis": len(kaynak_islem) - len(alinacak), "sms_kaniti_olmayan": kanitsiz,
                "kaynak_denetim_kaydi": len(kden), "kaynak_son_hash": son_hash, "kaynak_ilk_hash": ilk_hash,
                "kaynak_zincir_saglam": True, "isim_farkli_eslesen": uyari[:20],
                "onceden_alinan_kayitlarda_yeni_hareket": guncellenen,
                "cakisma_yerel_korundu": [g["eski_no"] for g in guncellenen if g.get("cakisma")],
                "islem_eslesme": {str(a): b for a, b in imap.items()}}
        con.execute("UPDATE ithal SET ozet=? WHERE id=?", (json.dumps(ozet, ensure_ascii=False), iid))
        denetime_yaz(con, pid, "KAYIT_BIRLESTIRILDI", None, ozet)
        con.commit()
        return ozet
    finally:
        k.close()
        try:
            os.remove(kopya)
        except OSError:
            pass


@route("POST", "/api/kurulum", giris=False)
def api_kurulum(ctx, con):
    if con.execute("SELECT COUNT(*) FROM personel").fetchone()[0] > 0:
        raise ApiHata("Kurulum zaten yapılmış.")
    _kurulum_yerel(ctx)
    pid = _personel_ekle(con, ctx["veri"], yonetici=True, ekleyen=None)
    return _oturum_ac(ctx, pid)


def _personel_ekle(con, v, yonetici, ekleyen):
    ad = (v.get("ad") or "").strip()
    pin = str(v.get("pin") or "").strip()
    if not ad:
        raise ApiHata("Personel adı girin.")
    if not re.fullmatch(r"\d{4,8}", pin):
        raise ApiHata("Şifre 4-8 haneli rakam olmalı.")
    if con.execute("SELECT 1 FROM personel WHERE ara(ad)=?", (ara_bicim(ad),)).fetchone():
        raise ApiHata("Bu adla bir personel zaten var. Kayıtlarda karışmasın diye soyadını da yazın.")
    tuz = secrets.token_hex(16)
    cur = con.execute("INSERT INTO personel(ad, pin_tuz, pin_hash, yonetici, olusturma) VALUES(?,?,?,?,?)",
                      (ad, tuz, pin_hash(pin, tuz), 1 if yonetici else 0, simdi()))
    denetime_yaz(con, ekleyen, "PERSONEL_EKLENDI", None, {"personel_id": cur.lastrowid, "ad": ad, "yonetici": bool(yonetici)})
    con.commit()
    return cur.lastrowid


def _oturum_ac(ctx, pid):
    token = secrets.token_urlsafe(24)
    SESSIONS[token] = {"pid": pid, "son": time.time()}
    ctx["cerez"] = token
    return {"ok": True}


GIRIS_DENEME = {}
GIRIS_TOPLU = [0, 0.0, 0.0]


@route("POST", "/api/giris", giris=False)
def api_giris(ctx, con):
    v = ctx["veri"]
    if v.get("personel_ad") is not None:  # ağdan girişte ad elle yazılır
        r_ = con.execute("SELECT id FROM personel WHERE ara(ad)=? AND aktif=1",
                         (ara_bicim(" ".join(str(v["personel_ad"]).split())),)).fetchone()
        pid = r_[0] if r_ else -2
    else:
        pid = int(v.get("personel_id") or 0)
    # 1.0.36: sayaç hesap + bağlanan bilgisayar başınadır (ağdaki biri kasadaki personeli kilitleyemez), 5 dakikalık
    # pencere dolunca sıfırlanır; olmayan hesap da aynı şekilde kilitlenir (yanıttan hesabın var olduğu anlaşılmaz)
    anahtar = (pid, ctx.get("istemci") or "127.0.0.1")
    d = GIRIS_DENEME.get(anahtar, [0, 0.0])
    if time.time() - d[1] >= 300:
        d = [0, 0.0]
    if d[0] >= 5:
        raise ApiHata("Çok fazla hatalı şifre. 5 dakika sonra tekrar deneyin.", 429)
    p = con.execute("SELECT * FROM personel WHERE id=? AND aktif=1", (pid,)).fetchone()
    if not p or not hmac.compare_digest(pin_hash(str(v.get("pin") or ""), p["pin_tuz"]), p["pin_hash"]):
        GIRIS_DENEME[anahtar] = [d[0] + 1, d[1] or time.time()]
        if len(GIRIS_DENEME) > 5000:  # bellek şişmesin: sadece süresi geçmiş sayaçlar silinir
            for k_ in [k_ for k_, x in GIRIS_DENEME.items() if time.time() - x[1] >= 300]:
                del GIRIS_DENEME[k_]
        if p:
            denetime_yaz(con, None, "HATALI_GIRIS", None, {"personel_id": pid, "deneme": d[0] + 1})
            con.commit()
        else:  # olmayan ya da pasif hesap: toplu sayılır, kayda en fazla 5 dakikada bir yazılır
            b_ = GIRIS_TOPLU
            b_[0] += 1
            if time.time() - b_[2] > 300:
                denetime_yaz(con, None, "HATALI_GIRIS", None, {"bilinmeyen_ya_da_pasif_hesap": True, "deneme": b_[0]})
                con.commit()
                b_[0], b_[2] = 0, time.time()
        raise ApiHata("Şifre hatalı.", 401)
    GIRIS_DENEME.pop(anahtar, None)
    denetime_yaz(con, pid, "GIRIS", None, {})
    con.commit()
    return _oturum_ac(ctx, pid)


@route("POST", "/api/cikis")
def api_cikis(ctx, con):
    SESSIONS.pop(ctx.get("token"), None)
    ctx["cerez"] = ""
    return {"ok": True}


GS = "\x1d"
_KAREKOD_SABIT = {"01": 14, "17": 6, "11": 6, "15": 6}
_KAREKOD_DEGISKEN = ("21", "10")


def _gtin_gecerli(g):
    if not re.fullmatch(r"\d{14}", g):
        return False
    t = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(g[:13]))
    return (10 - t % 10) % 10 == int(g[13])


def _skt_gecerli(x):
    if not re.fullmatch(r"\d{6}", x):
        return False
    ay, gun = int(x[2:4]), int(x[4:6])
    return 1 <= ay <= 12 and 0 <= gun <= 31


def karekod_coz(metin):
    """İlaç kutusundaki karekodu (GS1 DataMatrix, İTS) çözer: GTIN (01), seri no (21), son kullanma (17), parti (10).
    Okuyucu ayraç karakterini (GS) göndermese de alanlar ayrılır. Karekod değilse None döner."""
    s = (metin or "").strip()
    s = re.sub(r"^\](d2|C1|Q3|e0)", "", s)  # okuyucunun eklediği sembol öneki
    s = s.replace("<GS>", GS).replace("\u001d", GS).replace("|", GS)
    if not s.startswith("01") or len(s) < 16:
        return None

    def coz(i, alanlar):
        """Bütün geçerli bölmeleri döndürür (ayraç yoksa birden fazla olabilir)."""
        while i < len(s) and s[i] == GS:
            i += 1
        if i == len(s):
            return [alanlar] if "01" in alanlar else []
        ai = s[i:i + 2]
        if ai in alanlar:
            return []
        if ai in _KAREKOD_SABIT:
            n = _KAREKOD_SABIT[ai]
            d = s[i + 2:i + 2 + n]
            if len(d) != n or (ai == "01" and not _gtin_gecerli(d)) or (ai != "01" and not _skt_gecerli(d)):
                return []
            return coz(i + 2 + n, {**alanlar, ai: d})
        if ai in _KAREKOD_DEGISKEN:
            bas = i + 2
            gs = s.find(GS, bas)
            if gs != -1 and gs - bas <= 20:
                d = s[bas:gs]
                return coz(gs, {**alanlar, ai: d}) if d else []
            sonuc = []
            for n in range(1, min(20, len(s) - bas) + 1):  # ayraç yok: bütün uygun bölmeler denenir
                d = s[bas:bas + n]
                if GS in d:
                    break
                sonuc += coz(bas + n, {**alanlar, ai: d})
            return sonuc
        return []

    adaylar = coz(0, {})
    if not adaylar:
        return None
    # ayraç yoksa en çok alanı (seri, son kullanma, parti) ayırabilen bölme seçilir
    a = max(adaylar, key=lambda x: (len(x), len(x.get("21", ""))))
    gtin = a["01"]
    skt = None
    if "17" in a:
        y, m, g = 2000 + int(a["17"][:2]), int(a["17"][2:4]), int(a["17"][4:6])
        skt = f"{y:04d}-{m:02d}" + (f"-{g:02d}" if g else "")
    return {"gtin": gtin, "barkod": gtin[1:] if gtin.startswith("0") else gtin,
            "seri": a.get("21"), "skt": skt, "parti": a.get("10")}


@route("GET", "/api/ilac")
def api_ilac_bul(ctx, con):
    b = (ctx["q"].get("barkod") or "").strip()
    kk = karekod_coz(b)
    if kk:
        b = kk["barkod"]
    r = con.execute("SELECT * FROM ilac WHERE barkod=?", (b,)).fetchone()
    if not r and kk:
        r = con.execute("SELECT * FROM ilac WHERE barkod=?", (kk["gtin"],)).fetchone()
    sonuc = {"bulundu": bool(r), "barkod": b, "ad": r["ad"] if r else "", "karekod": kk}
    if kk and kk["seri"]:  # bu kutu daha önce bir veresiyede verildi mi
        o = con.execute("SELECT k.islem_id, i.durum FROM islem_kalem k JOIN islem i ON i.id=k.islem_id WHERE k.barkod=? "
                        "AND k.seri_no=? AND i.durum<>'iptal' ORDER BY k.id DESC LIMIT 1", (b, kk["seri"])).fetchone()
        if o:
            sonuc["onceki_islem"] = {"no": o[0], "durum": o[1]}
    return sonuc


@route("POST", "/api/ilac")
def api_ilac_kaydet(ctx, con):
    b = (ctx["veri"].get("barkod") or "").strip()
    ad = (ctx["veri"].get("ad") or "").strip()
    if not b or not ad:
        raise ApiHata("Barkod ve ilaç adı gerekli.")
    var = con.execute("SELECT ad FROM ilac WHERE barkod=?", (b,)).fetchone()
    if var and var["ad"] == ad:
        return {"ok": True}
    if var and not ctx["personel"]["yonetici"]:
        raise ApiHata("Bu barkod zaten başka bir adla kayıtlı; değiştirmeyi sadece yönetici yapabilir.", 403)
    con.execute("INSERT INTO ilac(barkod, ad) VALUES(?,?) ON CONFLICT(barkod) DO UPDATE SET ad=excluded.ad", (b, ad))
    denetime_yaz(con, ctx["personel"]["id"], "ILAC_ADI_DEGISTI" if var else "ILAC_EKLENDI", None,
                 {"barkod": b, "eski": var["ad"] if var else None, "yeni": ad})
    con.commit()
    return {"ok": True}


@route("GET", "/api/hastalar")
def api_hastalar(ctx, con):
    q = (ctx["q"].get("q") or "").strip()
    rakam = re.sub(r"\D", "", q)
    tum = ctx["q"].get("tum") == "1"  # Hastalar ekranı pasifleri de görür
    sql = """SELECT h.*, (SELECT COUNT(*) FROM islem i WHERE i.hasta_id=h.id AND i.durum='onaylandi'
             AND i.odeme_zamani IS NULL) AS acik_borc,
             (SELECT COUNT(*) FROM islem i WHERE i.hasta_id=h.id) AS islem_sayisi FROM hasta h"""
    aktif = "" if tum else " AND h.aktif=1"
    sinir = 200 if tum else 30
    if q:
        tc_q = f"{q}%" if ctx["personel"]["yonetici"] else (q if len(rakam) == 11 else "\x00")  # personel: sadece tam T.C.
        rows = con.execute(sql + f" WHERE (ara(h.ad_soyad) LIKE ? OR (?<>'' AND h.telefon LIKE ?) OR h.tc_kimlik LIKE ?){aktif}"
                           f" ORDER BY h.ad_soyad LIMIT {sinir}", (f"%{ara_bicim(q)}%", rakam, f"%{rakam.lstrip('0')}%", tc_q))
    else:
        rows = con.execute(sql + f" WHERE 1=1{aktif} ORDER BY h.id DESC LIMIT {sinir}")
    return [maskele(ctx, dict(r, telefon_g=telefon_goster(r["telefon"]))) for r in rows]


@route("POST", r"/api/hasta/(\d+)/duzelt")
def api_hasta_duzelt(ctx, con, hid):
    """Hasta bilgisini düzeltir. Eski ve yeni değerler, yapan personel ve sebeple denetim kaydına yazılır.
    Telefon burada değişmez (yeni numaraya kod gönderilerek değişir)."""
    h = con.execute("SELECT * FROM hasta WHERE id=?", (int(hid),)).fetchone()
    if not h:
        raise ApiHata("Hasta bulunamadı.", 404)
    if not ctx["personel"]["yonetici"] and con.execute(
            "SELECT 1 FROM islem WHERE hasta_id=? AND durum='onaylandi'", (h["id"],)).fetchone():
        raise ApiHata("Bu hastanın onaylı veresiyesi var; bilgisini sadece yönetici düzeltebilir.", 403)
    v = ctx["veri"]
    ad = " ".join((v.get("ad_soyad") or "").split())
    if len(ad) < 3:
        raise ApiHata("Hastanın adını ve soyadını girin.")
    tc_girilen = str(v.get("tc_kimlik") or "")
    tc = h["tc_kimlik"] if "*" in tc_girilen else (re.sub(r"\D", "", tc_girilen) or None)  # maskeli gelirse değişmedi
    if tc and not tc_dogru(tc):
        raise ApiHata("T.C. kimlik numarası geçersiz. Rakamları kontrol edin ya da boş bırakın.")
    kimlik = 1 if v.get("kimlik_goruldu") else 0
    aydinlatma = h["aydinlatma_zamani"] or (simdi() if v.get("aydinlatma") else None)
    if h["aydinlatma_zamani"] and not v.get("aydinlatma"):
        aydinlatma = None
    yeni = {"ad_soyad": ad, "tc_kimlik": tc, "kimlik_goruldu": kimlik, "aydinlatma_zamani": aydinlatma}
    degisen = {k: {"eski": h[k], "yeni": yeni[k]} for k in yeni if (h[k] or None) != (yeni[k] or None)}
    if not degisen:
        return {"ok": True, "degisen": 0}
    sebep = (v.get("sebep") or "").strip()
    if not sebep:
        raise ApiHata("Düzeltme sebebini yazın (ör. \"T.C. no yanlış girilmişti\").")
    con.execute("UPDATE hasta SET ad_soyad=?, tc_kimlik=?, kimlik_goruldu=?, aydinlatma_zamani=? WHERE id=?",
                (ad, tc, kimlik, aydinlatma, h["id"]))
    denetime_yaz(con, ctx["personel"]["id"], "HASTA_DUZELTILDI", None,
                 {"hasta_id": h["id"], "degisiklik": degisen, "sebep": sebep})
    if "ad_soyad" in degisen or "tc_kimlik" in degisen:  # kod beklerken kimlik değiştiyse hasta eski kimlikle onaylamasın
        con.execute("UPDATE otp SET durum='gecersiz' WHERE durum='aktif' AND islem_id IN (SELECT id FROM islem WHERE hasta_id=?)",
                    (h["id"],))
        con.execute("UPDATE odeme_talep SET durum='gecersiz' WHERE durum='aktif' AND hasta_id=?", (h["id"],))
        con.execute("UPDATE geri_alma_kod SET durum='gecersiz' WHERE durum='aktif' AND islem_id IN "
                    "(SELECT id FROM islem WHERE hasta_id=?)", (h["id"],))
        # 1.0.36: bekleyen yakın yetkisi kodu ve telefon değişikliği kodu da geçersiz olur
        con.execute("UPDATE yakin SET durum='gecersiz' WHERE durum='bekliyor' AND hasta_id=?", (h["id"],))
        con.execute("UPDATE tel_degisim SET durum='gecersiz' WHERE durum='aktif' AND hasta_id=?", (h["id"],))
    con.commit()
    return {"ok": True, "degisen": len(degisen)}


@route("POST", r"/api/hasta/(\d+)/sil")
def api_hasta_sil(ctx, con, hid):
    """Veresiye işlemi hiç olmayan hasta tamamen silinir. İşlemi olan hasta ispat için silinemez, pasife alınır."""
    h = con.execute("SELECT * FROM hasta WHERE id=?", (int(hid),)).fetchone()
    if not h:
        raise ApiHata("Hasta bulunamadı.", 404)
    sebep = (ctx["veri"].get("sebep") or "").strip()
    if not sebep:
        raise ApiHata("Silme sebebini yazın.")
    n = con.execute("SELECT COUNT(*) FROM islem WHERE hasta_id=?", (h["id"],)).fetchone()[0]
    if n:
        raise ApiHata(f"Bu hastanın {n} veresiye işlemi var. İspat kayıtları korunmak zorunda olduğu için silinemez; "
                      "bunun yerine \"Pasife al\" kullanın.")
    con.execute("DELETE FROM tel_degisim WHERE hasta_id=?", (h["id"],))
    con.execute("DELETE FROM hasta WHERE id=?", (h["id"],))
    denetime_yaz(con, ctx["personel"]["id"], "HASTA_SILINDI", None,
                 {"hasta_id": h["id"], "ad_soyad": h["ad_soyad"], "sebep": sebep})
    con.commit()
    return {"ok": True}


@route("POST", r"/api/hasta/(\d+)/aktif")
def api_hasta_aktif(ctx, con, hid):
    h = con.execute("SELECT * FROM hasta WHERE id=?", (int(hid),)).fetchone()
    if not h:
        raise ApiHata("Hasta bulunamadı.", 404)
    aktif = 1 if ctx["veri"].get("aktif") else 0
    sebep = (ctx["veri"].get("sebep") or "").strip()
    if not aktif and not sebep:
        raise ApiHata("Pasife alma sebebini yazın.")
    if not aktif and not ctx["personel"]["yonetici"] and con.execute(
            "SELECT 1 FROM islem WHERE hasta_id=? AND durum='onaylandi' AND odeme_zamani IS NULL", (h["id"],)).fetchone():
        raise ApiHata("Bu hastanın açık borcu var; pasife almayı sadece yönetici yapabilir.", 403)
    con.execute("UPDATE hasta SET aktif=? WHERE id=?", (aktif, h["id"]))
    denetime_yaz(con, ctx["personel"]["id"], "HASTA_AKTIF" if aktif else "HASTA_PASIF", None,
                 {"hasta_id": h["id"], "sebep": sebep})
    con.commit()
    return {"ok": True}


@route("GET", r"/api/hasta/(\d+)/gecmis")
def api_hasta_gecmis(ctx, con, hid):
    g = _hasta_gecmisi(con, int(hid))
    if not ctx["personel"]["yonetici"]:  # eski/yeni T.C. değerleri sadece yöneticiye
        g = [dict(x, veri={"sebep": x["veri"].get("sebep")}) for x in g]
    return g


def _hasta_gecmisi(con, hid):
    sonuc = []
    for r in con.execute("SELECT d.*, p.ad AS personel_adi FROM denetim d LEFT JOIN personel p ON p.id=d.personel_id "
                         "WHERE d.olay IN ('HASTA_EKLENDI','HASTA_DUZELTILDI','TELEFON_DEGISTI','HASTA_PASIF','HASTA_AKTIF') "
                         "ORDER BY d.id"):
        try:
            v = json.loads(r["veri"])
        except ValueError:
            continue
        if v.get("hasta_id") == hid:
            sonuc.append({"zaman": r["zaman"], "olay": r["olay"], "personel_adi": r["personel_adi"], "veri": v, "sira": r["id"]})
    return sonuc


@route("POST", "/api/hastalar")
def api_hasta_ekle(ctx, con):
    v = ctx["veri"]
    ad = " ".join((v.get("ad_soyad") or "").split())
    if len(ad) < 3:
        raise ApiHata("Hastanın adını ve soyadını girin.")
    tel = telefon_duzelt(v.get("telefon"))
    if con.execute("SELECT 1 FROM hasta WHERE telefon=?", (tel,)).fetchone():
        raise ApiHata("Bu telefon numarasıyla kayıtlı bir hasta zaten var. Aramadan bulabilirsiniz.")
    aydinlatma = simdi() if v.get("aydinlatma") else None
    tc = re.sub(r"\D", "", v.get("tc_kimlik") or "") or None
    if tc and not tc_dogru(tc):
        raise ApiHata("T.C. kimlik numarası geçersiz. Boş bırakabilir ya da düzeltebilirsiniz.")
    kimlik = 1 if v.get("kimlik_goruldu") else 0
    cur = con.execute("INSERT INTO hasta(ad_soyad, telefon, aydinlatma_zamani, olusturma, olusturan_id, tc_kimlik, kimlik_goruldu)"
                      " VALUES(?,?,?,?,?,?,?)", (ad, tel, aydinlatma, simdi(), ctx["personel"]["id"], tc, kimlik))
    denetime_yaz(con, ctx["personel"]["id"], "HASTA_EKLENDI", None,
                 {"hasta_id": cur.lastrowid, "ad_soyad": ad, "telefon": tel, "aydinlatma_verildi": bool(aydinlatma),
                  "tc_kimlik": tc, "kimlik_goruldu": bool(kimlik)})
    con.commit()
    return {"id": cur.lastrowid, "ad_soyad": ad, "telefon": tel, "telefon_g": telefon_goster(tel)}


@route("POST", r"/api/hasta/(\d+)/telefon", yonetici=True)
def api_tel_degis(ctx, con, hid):
    gercek_sms_sart()
    """Telefon değişikliği: yeni numaraya kod gider, hasta kodu söyleyince numara değişir."""
    h = con.execute("SELECT * FROM hasta WHERE id=?", (int(hid),)).fetchone()
    if not h:
        raise ApiHata("Hasta bulunamadı.", 404)
    tel = telefon_duzelt(ctx["veri"].get("telefon"))
    if tel == h["telefon"]:
        raise ApiHata("Bu numara zaten kayıtlı.")
    if con.execute("SELECT 1 FROM hasta WHERE telefon=?", (tel,)).fetchone():
        raise ApiHata("Bu numara başka bir hastaya kayıtlı.")
    son = con.execute("SELECT MAX(gonderim_ts) FROM tel_degisim WHERE hasta_id=?", (h["id"],)).fetchone()[0]
    if son and time.time() - son < CFG.getint("sms", "tekrar_gonderme_bekleme_saniye"):
        raise ApiHata("Yeni kod için biraz bekleyin.")
    con.execute("UPDATE tel_degisim SET durum='gecersiz' WHERE hasta_id=? AND durum='aktif'", (h["id"],))
    kod = f"{secrets.randbelow(1_000_000):06d}"
    tuz = secrets.token_hex(16)
    sms_sinir(tel)
    ok, ref, ham = sms_gonder(tel, f"{CFG.get('genel', 'eczane_adi')}: Bu numarayi veresiye kaydiniza tanimlamak icin kod: {kod}")
    if not ok:
        raise ApiHata("SMS gönderilemedi. " + sms_hata(ham), 502)
    t = time.time()
    con.execute("INSERT INTO tel_degisim(hasta_id, yeni_telefon, kod_tuz, kod_hash, gonderim_ts, son_gecerlilik_ts,"
                " personel_id, saglayici_ref) VALUES(?,?,?,?,?,?,?,?)",
                (h["id"], tel, tuz, sha256(tuz + kod), t, t + CFG.getint("sms", "kod_suresi_dakika") * 60,
                 ctx["personel"]["id"], ref))
    denetime_yaz(con, ctx["personel"]["id"], "TELEFON_DEGISIM_KODU", None,
                 {"hasta_id": h["id"], "eski": h["telefon"], "yeni": tel, "saglayici_ref": ref})
    con.commit()
    r = {"gonderildi": True, "telefon": telefon_goster(tel)}
    if test_modu():
        r["test_kodu"] = kod
    return r


@route("POST", r"/api/hasta/(\d+)/telefon_onayla", yonetici=True)
def api_tel_onayla(ctx, con, hid):
    h = con.execute("SELECT * FROM hasta WHERE id=?", (int(hid),)).fetchone()
    d = con.execute("SELECT * FROM tel_degisim WHERE hasta_id=? AND durum='aktif' ORDER BY id DESC LIMIT 1",
                    (int(hid),)).fetchone()
    if not h or not d or time.time() > d["son_gecerlilik_ts"]:
        raise ApiHata("Geçerli bir kod yok. Yeniden kod gönderin.")
    kod = re.sub(r"\D", "", str(ctx["veri"].get("kod") or ""))
    if not hmac.compare_digest(sha256(d["kod_tuz"] + kod), d["kod_hash"]):
        deneme = d["deneme"] + 1
        con.execute("UPDATE tel_degisim SET deneme=?, durum=? WHERE id=?",
                    (deneme, "gecersiz" if deneme >= CFG.getint("sms", "en_fazla_deneme") else "aktif", d["id"]))
        con.commit()
        raise ApiHata("Kod hatalı.")
    if con.execute("SELECT 1 FROM hasta WHERE telefon=?", (d["yeni_telefon"],)).fetchone():
        raise ApiHata("Bu numara başka bir hastaya kayıtlı.")
    con.execute("UPDATE tel_degisim SET durum='kullanildi' WHERE id=?", (d["id"],))
    con.execute("UPDATE hasta SET telefon=? WHERE id=?", (d["yeni_telefon"], h["id"]))
    # eski numaraya gitmiş, henüz kullanılmamış bütün onay kodları geçersiz olur
    con.execute("UPDATE otp SET durum='gecersiz' WHERE durum='aktif' AND islem_id IN (SELECT id FROM islem WHERE hasta_id=?)",
                (h["id"],))
    con.execute("UPDATE odeme_talep SET durum='gecersiz' WHERE durum='aktif' AND hasta_id=?", (h["id"],))
    con.execute("UPDATE geri_alma_kod SET durum='gecersiz' WHERE durum='aktif' AND islem_id IN "
                "(SELECT id FROM islem WHERE hasta_id=?)", (h["id"],))
    con.execute("UPDATE yakin SET durum='gecersiz' WHERE durum='bekliyor' AND hasta_id=?", (h["id"],))  # 1.0.36
    con.execute("UPDATE tel_degisim SET durum='gecersiz' WHERE durum='aktif' AND hasta_id=? AND id<>?", (h["id"], d["id"]))
    denetime_yaz(con, ctx["personel"]["id"], "TELEFON_DEGISTI", None,
                 {"hasta_id": h["id"], "eski": h["telefon"], "yeni": d["yeni_telefon"]})
    con.commit()
    # Eski numaraya bilgi: numara hastanın bilgisi dışında değiştirildiyse fark etsin
    try:
        yeni_g = telefon_goster(d["yeni_telefon"])
        maske = yeni_g[:4] + " *** ** " + yeni_g[-2:]
        ok, ref, ham = sms_gonder(h["telefon"], f"{CFG.get('genel', 'eczane_adi')}: Veresiye kaydinizdaki telefon numarasi "
                                  f"{maske} olarak degistirildi. Bilginiz disindaysa lutfen eczaneyle gorusun.")
        denetime_yaz(con, ctx["personel"]["id"], "BILGI_SMS_GONDERILDI" if ok else "SMS_GONDERILEMEDI", None,
                     {"amac": "eski_numaraya_bilgi", "hasta_id": h["id"], "telefon": h["telefon"], "saglayici_ref": ref})
        con.commit()
    except Exception:
        pass
    return {"ok": True, "telefon": d["yeni_telefon"], "telefon_g": telefon_goster(d["yeni_telefon"])}


# ----------------------------------------------------------------- yetkili yakın (1.0.34)
def yakin_aktif(con, hasta_id, yid):
    """Kodun gideceği kişi: None = hastanın kendisi; değilse bu hastanın aktif (hasta onaylı) yakını olmalı."""
    if yid in (None, "", 0, "0"):
        return None
    try:
        yid = int(yid)
    except (TypeError, ValueError):
        raise ApiHata("Geçersiz yakın seçimi.")
    y = con.execute("SELECT * FROM yakin WHERE id=?", (yid,)).fetchone()
    if not y or y["hasta_id"] != hasta_id:
        raise ApiHata("Seçilen yakın bu hastaya kayıtlı değil.")
    if y["durum"] != "aktif":
        raise ApiHata(f"{y['ad']} için hastanın verdiği yetki kaldırılmış ya da hiç onaylanmamış. "
                      "Kodu hastanın kendisine gönderin ya da yakını yeniden ekletin.")
    return y


def gelen_kisi(v, yakin, hasta=None):
    """Hasta yerine tek seferlik gelen kişi (şoför, komşu vb.) ve hastaya ulaşılamıyor: {ad, telefon, tc}.
    Kod GELEN KİŞİNİN telefonuna gider. Bu kayıt "hasta onayı yok" olarak işaretlenir ve hastaya her zaman
    bilgi SMS'i gider (kapatılamaz), böylece hasta itiraz edecekse haberi olur."""
    g = v.get("gelen") if isinstance(v.get("gelen"), dict) else None
    if not g:
        return None
    if yakin:
        raise ApiHata("Ya yetkili yakını ya da 'başka biri' seçeneğini seçin, ikisini birden değil.")
    ad = " ".join(str(g.get("ad") or "").split())
    if len(ad) < 3 or len(ad) > 60:
        raise ApiHata("Gelen kişinin adını ve soyadını yazın.")
    if not str(g.get("telefon") or "").strip():
        raise ApiHata("Gelen kişinin cep telefonunu yazın; onay kodu bu numaraya gider.")
    tel = telefon_duzelt(g.get("telefon"))
    if hasta is not None and tel == hasta["telefon"]:
        raise ApiHata("Bu numara hastanın kendi numarası; 'Hastanın kendisi'ni seçin.")
    tc = re.sub(r"\D", "", str(g.get("tc") or ""))
    if tc and not tc_dogru(tc):
        raise ApiHata("Gelen kişinin T.C. kimlik numarası hatalı. Boş da bırakabilirsiniz.")
    return {"ad": ad, "telefon": tel, "tc": tc or None}


def hastaya_bilgi_gelen(con, pid, islem_id, hasta_id, metin, ek):
    """Hasta yerine gelen kişi kodla onayladığında hastaya giden zorunlu bilgi SMS'i."""
    return bilgi_sms(con, pid, {"id": islem_id, "hasta_id": hasta_id}, metin, {"amac": "baska_kisi_islemi_bilgisi", **ek})


def yakin_hastaya_bilgi_acik():
    return CFG.get("sms", "yakin_isleminde_hastaya_bilgi", fallback="evet").strip().lower() in ("evet", "1", "true", "acik")


def yakin_ozet(y):
    return {"id": y["id"], "ad": y["ad"], "yakinlik": y["yakinlik"], "telefon": y["telefon"],
            "telefon_g": telefon_goster(y["telefon"])}


def _yakin_kodu_gonder(con, y, hasta, pid):
    kod = f"{secrets.randbelow(1_000_000):06d}"
    tuz = secrets.token_hex(16)
    mesaj = (f"{CFG.get('genel', 'eczane_adi')}: {y['ad']} ({y['yakinlik']}, tel {telefon_goster(y['telefon'])}) sizin "
             f"adiniza veresiye ilac alabilsin ve odemelerinizi onaylayabilsin diye yetkili yakininiz olarak kaydedilmek "
             f"isteniyor. Kabul ediyorsaniz kodu eczane personeline soyleyin: {kod} . Kabul etmiyorsaniz soylemeyin.")
    sms_sinir(hasta["telefon"])
    ok, ref, ham = sms_gonder(hasta["telefon"], mesaj)
    if not ok:
        denetime_yaz(con, pid, "SMS_GONDERILEMEDI", None, {"amac": "yakin_yetkisi", "hasta_id": hasta["id"], "yanit": ham[:300]})
        con.commit()
        print("SMS gönderilemedi:", ham[:300])
        raise ApiHata("SMS gönderilemedi. Ayrıntı program_kayit.txt dosyasında.", 502)
    return kod, tuz, time.time(), ref, mesaj.replace(kod, "******")


@route("GET", r"/api/hasta/(\d+)/yakinlar")
def api_yakinlar(ctx, con, hid):
    return [dict(r, telefon_g=telefon_goster(r["telefon"])) for r in con.execute(
        "SELECT y.id, y.ad, y.yakinlik, y.telefon, y.durum, y.olusturma, y.onay_zamani, y.kaldirma_zamani, y.kaldirma_sebep, "
        "p.ad AS ekleyen FROM yakin y LEFT JOIN personel p ON p.id=y.personel_id WHERE y.hasta_id=? AND "
        "(y.durum IN ('aktif','kaldirildi') OR (y.durum='bekliyor' AND y.son_gecerlilik_ts > ?)) ORDER BY y.id",
        (int(hid), time.time()))]


@route("POST", r"/api/hasta/(\d+)/yakin")
def api_yakin_ekle(ctx, con, hid):
    """Yakın ekleme: hastanın KENDİ telefonuna kod gider; hasta kodu söyleyince (ya da telefonla iletince) yakın yetkili olur."""
    gercek_sms_sart()
    pid = ctx["personel"]["id"]
    h = con.execute("SELECT * FROM hasta WHERE id=?", (int(hid),)).fetchone()
    if not h:
        raise ApiHata("Hasta bulunamadı.", 404)
    if not h["aktif"]:
        raise ApiHata("Bu hasta pasife alınmış.")
    v = ctx["veri"]
    ad = " ".join(str(v.get("ad") or "").split())
    yakinlik = " ".join(str(v.get("yakinlik") or "").split())
    if len(ad) < 3 or len(ad) > 60:
        raise ApiHata("Yakının adını ve soyadını yazın.")
    if not yakinlik or len(yakinlik) > 30:
        raise ApiHata("Yakınlığı yazın (ör. Eşi, Oğlu, Kızı).")
    tel = telefon_duzelt(v.get("telefon"))
    if tel == h["telefon"]:
        raise ApiHata("Yakının telefonu hastanın kendi telefonuyla aynı olamaz.")
    if con.execute("SELECT 1 FROM yakin WHERE hasta_id=? AND telefon=? AND durum='aktif'", (h["id"], tel)).fetchone():
        raise ApiHata("Bu telefon bu hastanın yetkili yakını olarak zaten kayıtlı.")
    if con.execute("SELECT COUNT(*) FROM yakin WHERE hasta_id=? AND durum='aktif'", (h["id"],)).fetchone()[0] >= 5:
        raise ApiHata("Bir hastanın en fazla 5 yetkili yakını olabilir. Önce birinin yetkisini kaldırın.")
    son = con.execute("SELECT MAX(gonderim_ts) FROM yakin WHERE hasta_id=?", (h["id"],)).fetchone()[0]
    if son and time.time() - son < CFG.getint("sms", "tekrar_gonderme_bekleme_saniye"):
        raise ApiHata("Yeni kod için biraz bekleyin.")
    con.execute("UPDATE yakin SET durum='gecersiz' WHERE hasta_id=? AND durum='bekliyor'", (h["id"],))
    y = {"ad": ad, "yakinlik": yakinlik, "telefon": tel}
    kod, tuz, t, ref, maskeli = _yakin_kodu_gonder(con, y, h, pid)
    yid = con.execute("INSERT INTO yakin(hasta_id, ad, yakinlik, telefon, olusturma, personel_id, kod_tuz, kod_hash, gonderim_ts,"
                      " son_gecerlilik_ts, saglayici, saglayici_ref, mesaj, hasta_telefon) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (h["id"], ad, yakinlik, tel, simdi(), pid, tuz, sha256(tuz + kod), t,
                       t + CFG.getint("sms", "kod_suresi_dakika") * 60, CFG.get("sms", "saglayici"), ref, maskeli,
                       h["telefon"])).lastrowid
    denetime_yaz(con, pid, "YAKIN_YETKI_KODU_GONDERILDI", None, {"hasta_id": h["id"], "yakin_id": yid, **y,
                                                                  "hasta_telefon": h["telefon"], "mesaj": maskeli,
                                                                  "saglayici_ref": ref})
    con.commit()
    r = {"yakin_id": yid, "telefon": telefon_goster(h["telefon"]), "mesaj": maskeli}
    if test_modu():
        r["test_kodu"] = kod
    return r


@route("POST", r"/api/yakin/(\d+)/tekrar")
def api_yakin_tekrar(ctx, con, yid):
    gercek_sms_sart()
    pid = ctx["personel"]["id"]
    y = con.execute("SELECT * FROM yakin WHERE id=?", (int(yid),)).fetchone()
    if not y or y["durum"] not in ("bekliyor", "gecersiz") or y["onay_zamani"]:
        raise ApiHata("Bu yakın için bekleyen bir onay yok.")
    h = con.execute("SELECT * FROM hasta WHERE id=?", (y["hasta_id"],)).fetchone()
    if h["telefon"] != y["hasta_telefon"]:
        raise ApiHata("Hastanın telefonu bu arada değişmiş. Yakını yeniden ekleyin.")
    if time.time() - (y["gonderim_ts"] or 0) < CFG.getint("sms", "tekrar_gonderme_bekleme_saniye"):
        raise ApiHata("Yeni kod için biraz bekleyin.")
    if y["sms_sayisi"] >= CFG.getint("sms", "islem_basina_en_fazla_sms"):
        raise ApiHata("Bu yakın için gönderilebilecek en fazla SMS sayısına ulaşıldı. Yakını yeniden ekleyin.")
    con.execute("UPDATE yakin SET durum='gecersiz' WHERE hasta_id=? AND durum='bekliyor' AND id<>?", (h["id"], y["id"]))
    kod, tuz, t, ref, maskeli = _yakin_kodu_gonder(con, y, h, pid)
    con.execute("UPDATE yakin SET kod_tuz=?, kod_hash=?, gonderim_ts=?, son_gecerlilik_ts=?, deneme=0, durum='bekliyor', "
                "sms_sayisi=sms_sayisi+1, saglayici=?, saglayici_ref=?, mesaj=? WHERE id=?",
                (tuz, sha256(tuz + kod), t, t + CFG.getint("sms", "kod_suresi_dakika") * 60, CFG.get("sms", "saglayici"),
                 ref, maskeli, y["id"]))
    denetime_yaz(con, pid, "YAKIN_YETKI_KODU_GONDERILDI", None, {"hasta_id": h["id"], "yakin_id": y["id"], "tekrar": True,
                                                                  "hasta_telefon": h["telefon"], "saglayici_ref": ref})
    con.commit()
    r = {"yakin_id": y["id"], "telefon": telefon_goster(h["telefon"]), "mesaj": maskeli}
    if test_modu():
        r["test_kodu"] = kod
    return r


@route("POST", r"/api/yakin/(\d+)/onayla")
def api_yakin_onayla(ctx, con, yid):
    pid = ctx["personel"]["id"]
    y = con.execute("SELECT * FROM yakin WHERE id=?", (int(yid),)).fetchone()
    if not y or y["durum"] != "bekliyor" or time.time() > (y["son_gecerlilik_ts"] or 0):
        raise ApiHata("Geçerli bir kod yok. Kodu tekrar gönderin.")
    h = con.execute("SELECT * FROM hasta WHERE id=?", (y["hasta_id"],)).fetchone()
    if h["telefon"] != y["hasta_telefon"]:
        raise ApiHata("Hastanın telefonu bu arada değişmiş. Yakını yeniden ekleyin.")
    kod = re.sub(r"\D", "", str(ctx["veri"].get("kod") or ""))
    if not hmac.compare_digest(sha256(y["kod_tuz"] + kod), y["kod_hash"]):
        deneme = y["deneme"] + 1
        bitti = deneme >= CFG.getint("sms", "en_fazla_deneme")
        con.execute("UPDATE yakin SET deneme=?, durum=? WHERE id=?", (deneme, "gecersiz" if bitti else "bekliyor", y["id"]))
        denetime_yaz(con, pid, "HATALI_KOD", None, {"amac": "yakin_yetkisi", "yakin_id": y["id"], "deneme": deneme})
        con.commit()
        raise ApiHata("Kod hatalı." + (" Deneme hakkı bitti, kodu tekrar gönderin." if bitti else ""))
    zaman = simdi()
    con.execute("UPDATE yakin SET durum='aktif', onay_zamani=?, onaylayan_id=? WHERE id=?", (zaman, pid, y["id"]))
    denetime_yaz(con, pid, "YAKIN_YETKILENDIRILDI", None, {
        "hasta_id": h["id"], "yakin_id": y["id"], "ad": y["ad"], "yakinlik": y["yakinlik"], "telefon": y["telefon"],
        "hasta_telefon": h["telefon"], "hasta_kodla_onayladi": True, "mesaj": y["mesaj"],
        "saglayici": y["saglayici"], "saglayici_ref": y["saglayici_ref"], "onay_zamani": zaman})
    con.commit()
    return {"ok": True}


@route("POST", r"/api/yakin/(\d+)/kaldir")
def api_yakin_kaldir(ctx, con, yid):
    """Yetkiyi kaldırmak hastanın aleyhine değildir: kod istemez. Bu yakına gitmiş, kullanılmamış kodlar geçersiz olur."""
    pid = ctx["personel"]["id"]
    y = con.execute("SELECT * FROM yakin WHERE id=?", (int(yid),)).fetchone()
    if not y or y["durum"] not in ("aktif", "bekliyor"):
        raise ApiHata("Bu yakının yetkisi zaten yok.")
    sebep = (ctx["veri"].get("sebep") or "").strip() or None
    yeni = "kaldirildi" if y["durum"] == "aktif" else "gecersiz"
    con.execute("UPDATE yakin SET durum=?, kaldirma_zamani=?, kaldiran_id=?, kaldirma_sebep=? WHERE id=?",
                (yeni, simdi(), pid, sebep, y["id"]))
    con.execute("UPDATE otp SET durum='gecersiz' WHERE yakin_id=? AND durum='aktif'", (y["id"],))
    con.execute("UPDATE odeme_talep SET durum='gecersiz' WHERE yakin_id=? AND durum='aktif'", (y["id"],))
    denetime_yaz(con, pid, "YAKIN_YETKISI_KALDIRILDI", None, {"hasta_id": y["hasta_id"], "yakin_id": y["id"], "ad": y["ad"],
                                                               "yakinlik": y["yakinlik"], "sebep": sebep})
    con.commit()
    return {"ok": True}


@route("POST", "/api/sms_yakin_bilgi", yonetici=True)
def api_sms_yakin_bilgi(ctx, con):
    acik = bool(ctx["veri"].get("acik"))
    _ayar_yaz("sms", "yakin_isleminde_hastaya_bilgi", "evet" if acik else "hayir")
    denetime_yaz(con, ctx["personel"]["id"], "SMS_AYARLANDI", None, {"yakin_isleminde_hastaya_bilgi": acik})
    con.commit()
    return {"ok": True}


@route("POST", r"/api/islem/(\d+)/teslim_sorgula")
def api_teslim(ctx, con, iid):
    """SMS firmasından mesajın telefona ulaşıp ulaşmadığını sorar ve kayda geçirir."""
    satirlar = con.execute("SELECT * FROM otp WHERE islem_id=? AND saglayici_ref IS NOT NULL AND saglayici_ref<>''",
                           (int(iid),)).fetchall()
    sonuc = []
    for o in satirlar:
        if (o["saglayici"] or "").strip().lower() != "netgsm":
            sonuc.append({"otp_id": o["id"], "durum": "Test modu / bu sağlayıcı için sorgu yok"})
            continue
        durum, zaman, ham = netgsm_teslim_sorgula(o["saglayici_ref"])
        if durum:
            con.execute("UPDATE otp SET teslim_durumu=?, teslim_zamani=? WHERE id=?", (durum, zaman, o["id"]))
            denetime_yaz(con, ctx["personel"]["id"], "SMS_TESLIM_RAPORU", int(iid),
                         {"otp_id": o["id"], "saglayici_ref": o["saglayici_ref"], "durum": durum, "teslim_zamani": zaman,
                          "ham_yanit": ham[:1000]})
        sonuc.append({"otp_id": o["id"], "durum": durum or ("Rapor alınamadı. " + sms_hata(ham)), "teslim_zamani": zaman})
    con.commit()
    return sonuc


@route("POST", "/api/sifre_degistir")
def api_sifre_degistir(ctx, con):
    p = ctx["personel"]
    v = ctx["veri"]
    if not hmac.compare_digest(pin_hash(str(v.get("eski") or ""), p["pin_tuz"]), p["pin_hash"]):
        raise ApiHata("Mevcut şifre hatalı.")
    _pin_yaz(con, p["id"], str(v.get("yeni") or ""), p["id"], "SIFRE_DEGISTI", koru=ctx.get("token"))
    return {"ok": True}


@route("POST", r"/api/personel/(\d+)/sifre", yonetici=True)
def api_sifre_sifirla(ctx, con, hid):
    _pin_yaz(con, int(hid), str(ctx["veri"].get("pin") or ""), ctx["personel"]["id"], "SIFRE_SIFIRLANDI")
    return {"ok": True}


def oturumlari_kapat(pid, haric=None):
    """Bir personelin açık oturumlarını kapatır (şifre değişince, sıfırlanınca, pasife alınınca)."""
    for t, s in list(SESSIONS.items()):
        if s["pid"] == pid and t != haric:
            SESSIONS.pop(t, None)
    try:  # bu kişiye ait bekleyen güncelleme devri de geçersiz olsun
        with open(DEVIR_DOSYASI, encoding="utf-8") as f:
            if json.load(f).get("pid") == pid:
                f.close()
                os.remove(DEVIR_DOSYASI)
    except (OSError, ValueError):
        pass


def _pin_yaz(con, pid, pin, yapan, olay, koru=None):
    if not re.fullmatch(r"\d{4,8}", pin):
        raise ApiHata("Şifre 4-8 haneli rakam olmalı.")
    tuz = secrets.token_hex(16)
    con.execute("UPDATE personel SET pin_tuz=?, pin_hash=? WHERE id=?", (tuz, pin_hash(pin, tuz), pid))
    denetime_yaz(con, yapan, olay, None, {"personel_id": pid})
    con.commit()
    oturumlari_kapat(pid, haric=koru)


@route("GET", "/api/yedek", yonetici=True)
def api_yedek_indir(ctx, con):
    yol = yedek_al()
    if not yol:
        raise ApiHata("Yedek alınamadı: kayıt dosyası kontrolden geçmedi. " + (YEDEK_HATA["son"] or ""))
    denetime_yaz(con, ctx["personel"]["id"], "YEDEK_INDIRILDI", None, {"dosya": os.path.basename(yol)})
    con.commit()
    with open(yol, "rb") as f:
        return ("DOSYA", f.read(), os.path.basename(yol))


def _ayar_yaz(bolum, anahtar, deger):
    """ayarlar.ini'de tek bir değeri, sadece kendi bölümü içinde değiştirir (yorumlar korunur); yoksa bölümün altına ekler."""
    deger = str(deger).replace("\r", "").replace("\n", "")
    with open(CFG_PATH, encoding="utf-8") as f:
        satirlar = f.read().split("\n")
    bas = next((i for i, x in enumerate(satirlar) if x.strip() == f"[{bolum}]"), None)
    if bas is None:
        satirlar += ["", f"[{bolum}]", f"{anahtar} = {deger}"]
    else:
        son = next((i for i in range(bas + 1, len(satirlar)) if satirlar[i].strip().startswith("[")), len(satirlar))
        desen = re.compile(rf"^\s*{re.escape(anahtar)}\s*=")
        yer = next((i for i in range(bas + 1, son) if desen.match(satirlar[i])), None)
        if yer is None:
            satirlar.insert(bas + 1, f"{anahtar} = {deger}")
        else:
            satirlar[yer] = f"{anahtar} = {deger}"
    gecici = CFG_PATH + ".yaziliyor"
    with open(gecici, "w", encoding="utf-8") as f:
        f.write("\n".join(satirlar))
    os.replace(gecici, CFG_PATH)
    if not CFG.has_section(bolum):
        CFG.add_section(bolum)
    CFG.set(bolum, anahtar, deger)


def _yedek_klasorleri():
    l = [YEDEK_DIR]
    if ek_yedek_klasoru():
        l.append(os.path.join(ek_yedek_klasoru(), "VeresiyeOnay_yedek"))
    return l


@route("GET", "/api/yedekler", yonetici=True)
def api_yedekler(ctx, con):
    liste = []
    for i, k in enumerate(_yedek_klasorleri()):
        try:
            dosyalar = sorted((f for f in os.listdir(k) if YEDEK_ADI.fullmatch(f)),
                              key=lambda f: f.split("_", 1 if f.startswith("veresiye_") else 2)[-1], reverse=True)
        except OSError:
            continue
        for f in dosyalar[:40]:
            oz = _db_ozet(os.path.join(k, f)) or {}
            liste.append({"yol": os.path.join(k, f), "ad": f, "geri_yukleme_oncesi": f.startswith("geriyukleme_oncesi_"),
                          "sifirlama_oncesi": f.startswith("sifirlama_oncesi_"),
                          "yer": "Bu bilgisayar" if i == 0 else "İkinci yedek klasörü",
                          "hasta": oz.get("hasta"), "islem": oz.get("islem"), "son_kayit": oz.get("son_kayit")})
    return {"yedekler": liste, "ek_klasor": ek_yedek_klasoru(), "ek_durum": EK_YEDEK, "yedek_klasoru": YEDEK_DIR,
            "yedek_hata": YEDEK_HATA["son"],
            "saglik": DB_SAGLIK}


@route("POST", "/api/ek_yedek_klasoru", yonetici=True)
def api_ek_yedek_klasoru(ctx, con):
    k = (ctx["veri"].get("klasor") or "").strip().strip('"')
    if k:
        if not os.path.isdir(k):
            raise ApiHata("Bu klasör bulunamadı. Klasörün yolunu kopyalayıp yapıştırın (ör. D:\\ ya da OneDrive klasörü).")
        try:
            deneme = os.path.join(k, ".veresiye_yazma_denemesi")
            with open(deneme, "w") as f:
                f.write("x")
            os.remove(deneme)
        except OSError:
            raise ApiHata("Bu klasöre yazılamıyor. Başka bir klasör seçin.")
        if os.path.normcase(os.path.abspath(k)).startswith(os.path.normcase(os.path.abspath(VERI_DIR))):
            raise ApiHata("İkinci yedek, programın kendi klasörü dışında bir yerde olmalı.")
    _ayar_yaz("genel", "ek_yedek_klasoru", k)
    denetime_yaz(con, ctx["personel"]["id"], "EK_YEDEK_KLASORU", None, {"klasor": k})
    con.commit()
    if k:
        yedek_al()
        if EK_YEDEK["hata"]:
            raise ApiHata("Klasör kaydedildi ama yedek kopyalanamadı: " + EK_YEDEK["hata"])
    return {"ok": True, "ek_durum": EK_YEDEK}


def _yedek_dosyasi(yol, kopya=None):
    """Yedeği kontrol eder. kopya verilirse yedek önce oraya bir kez kopyalanır ve kontrol o kopyada yapılır
    (kontrol edilen dosya ile geri yüklenen dosya aynı olsun; arada değişmesin)."""
    kl = [os.path.normcase(os.path.abspath(k)) for k in _yedek_klasorleri()]
    if (os.path.normcase(os.path.dirname(os.path.abspath(yol))) not in kl
            or not YEDEK_ADI.fullmatch(os.path.basename(yol)) or not os.path.isfile(yol)):
        raise ApiHata("Yedek dosyası bulunamadı.")
    if kopya:
        try:
            shutil.copyfile(yol, kopya)
        except OSError as e:
            print("Yedek kopyalanamadı:", e)
            raise ApiHata("Yedek kopyalanamadı. Ayrıntı program_kayit.txt dosyasında.")
        yol = kopya
    try:
        k = sqlite3.connect(f"file:{yol}?mode=ro", uri=True)
        k.row_factory = sqlite3.Row
        sag = k.execute("PRAGMA quick_check").fetchone()[0]
        z = denetimi_dogrula(k)
    except Exception as e:
        print("Yedek okunamadı:", e)
        raise ApiHata("Bu yedek okunamadı (bozuk ya da bu programın dosyası değil). Başka bir yedek seçin.")
    if sag != "ok":
        k.close()
        raise ApiHata("Bu yedek dosyası da bozuk. Daha eski bir yedek seçin.")
    if not z["saglam"]:
        k.close()
        raise ApiHata("Bu yedeğin denetim zinciri bozuk (kayıtları program dışından değiştirilmiş olabilir); geri "
                      "yüklenmez. Başka bir yedek seçin ya da bize haber verin.")
    if k.execute("SELECT 1 FROM denetim WHERE olay IN ('DENEME_ORTAMI_KURULDU','DENEME_KAYDI') LIMIT 1").fetchone() and not DENEME:
        k.close()
        raise ApiHata("Bu bir deneme ortamı yedeği; gerçek kayıtların yerine konulmaz.")
    return k, z


def yedek_farki(con, k):
    """Yedeğe dönülürse şimdiki kayıtlardan nelerin kaybolacağını çıkarır."""
    def harita(c):
        return {r["id"]: (r["durum"], r["odeme_zamani"]) for r in c.execute("SELECT id, durum, odeme_zamani FROM islem")}
    simdi_, yedek = harita(con), harita(k)
    kaybolan_onay = sorted(i for i, (d, _) in simdi_.items() if d == "onaylandi" and yedek.get(i, (None,))[0] != "onaylandi")
    odeme_degisen = sorted(i for i, (d, o) in simdi_.items() if d == "onaylandi" and i in yedek and yedek[i][1] != o)
    def kume(c, tablo):
        try:
            return {r[0] for r in c.execute(f"SELECT id FROM {tablo}")}
        except sqlite3.DatabaseError:
            return set()
    kaybolan_kismi = len(kume(con, "kismi_odeme") - kume(k, "kismi_odeme"))
    kaybolan_kismi_iptal = len(kume(con, "kismi_iptal") - kume(k, "kismi_iptal"))
    kaybolan_ilac_odeme = len(kume(con, "kalem_odeme") - kume(k, "kalem_odeme"))
    kaybolan_ilac_iptal = len(kume(con, "kalem_odeme_iptal") - kume(k, "kalem_odeme_iptal"))
    den = con.execute("SELECT COUNT(*) FROM denetim").fetchone()[0] - k.execute("SELECT COUNT(*) FROM denetim").fetchone()[0]
    # aynı numaralı satırın içeriği de karşılaştırılır (iki yönde): başka bir geçmişten gelen yedekte aynı no farklı kayıt olabilir
    def kolonlar(c, tablo):
        try:
            return [r[1] for r in c.execute(f"PRAGMA table_info({tablo})")]
        except sqlite3.DatabaseError:
            return []

    def icerik(c, tablo, kol):
        try:
            return {r[0]: tuple(r) for r in c.execute(f"SELECT {', '.join(kol)} FROM {tablo}")} if kol else {}
        except sqlite3.DatabaseError:
            return {}
    degisen = {}
    for tablo in ("hasta", "islem", "islem_kalem", "kismi_odeme", "kismi_iptal", "kalem_odeme", "kalem_odeme_iptal", "yakin"):
        # eski sürümün yedeğinde sonradan eklenmiş (boş) sütunlar yok: ortak sütunlar karşılaştırılır
        ka, kb = kolonlar(con, tablo), kolonlar(k, tablo)
        ortak = [x for x in ka if x in kb] if kb else []
        a, b = icerik(con, tablo, ortak or ka), icerik(k, tablo, ortak)
        n = sum(1 for i in a.keys() & b.keys() if a[i] != b[i]) + len(b.keys() ^ a.keys())
        if n:
            degisen[tablo] = n
    # yedeğin son denetim kaydı şimdiki zincirde aynı yerde değilse yedek bu kayıtların eski hâli değil, ayrı bir geçmiştir
    son_k = k.execute("SELECT id, hash FROM denetim ORDER BY id DESC LIMIT 1").fetchone()
    ayrisik = bool(son_k) and not con.execute("SELECT 1 FROM denetim WHERE id=? AND hash=?", (son_k[0], son_k[1])).fetchone()
    son_c = con.execute("SELECT hash FROM denetim ORDER BY id DESC LIMIT 1").fetchone()
    son_y = son_k[1] if son_k else ""
    anahtar = sha256(f"{son_y}|{son_c[0] if son_c else ''}|{json.dumps(degisen, sort_keys=True)}")[:12]
    return {"kaybolan_onayli": kaybolan_onay, "odeme_durumu_degisen": odeme_degisen, "kaybolan_kismi_odeme": kaybolan_kismi,
            "kaybolan_kismi_iptal": kaybolan_kismi_iptal, "kaybolan_ilac_odeme": kaybolan_ilac_odeme,
            "kaybolan_ilac_odeme_iptal": kaybolan_ilac_iptal, "kaybolan_denetim_kaydi": max(0, den),
            "farkli_ya_da_eklenecek": degisen, "zincir_ayrisik": ayrisik, "anahtar": anahtar}


def _kayip_var(f):
    return bool(f["kaybolan_onayli"] or f["odeme_durumu_degisen"] or f["kaybolan_kismi_odeme"] or f["kaybolan_kismi_iptal"]
                or f.get("kaybolan_ilac_odeme") or f.get("kaybolan_ilac_odeme_iptal")
                or f["farkli_ya_da_eklenecek"] or f["zincir_ayrisik"])


def bekleyen_kodlari_iptal(con):
    """Geri yüklemeden sonra eski dosyadan geri gelen, henüz kullanılmamış bütün kodlar geçersiz (yeniden kod istenir)."""
    for t in ("otp", "odeme_talep", "geri_alma_kod", "tel_degisim"):
        con.execute(f"UPDATE {t} SET durum='gecersiz' WHERE durum='aktif'")
    con.execute("UPDATE yakin SET durum='gecersiz' WHERE durum='bekliyor'")
    try:
        os.remove(DEVIR_DOSYASI)
    except OSError:
        pass


@route("POST", "/api/yedek_karsilastir", yonetici=True)
def api_yedek_karsilastir(ctx, con):
    yol = ctx["veri"].get("yol") or ""
    kopya = os.path.join(VERI_DIR, "karsilastirma_kaynagi.tmp")
    k, z = _yedek_dosyasi(yol, kopya)
    try:
        fark = yedek_farki(con, k)
        # 1.0.36: onay anahtarı yedek dosyasının TAM içeriğine de bağlıdır (aynı sayıları veren başka bir dosya geçmez)
        fark["anahtar"] = sha256(fark["anahtar"] + "|" + _dosya_ozet(kopya))
        return fark
    finally:
        k.close()
        try:
            os.remove(kopya)
        except OSError:
            pass


def _dosya_ozet(yol):
    h = hashlib.sha256()
    with open(yol, "rb") as f:
        for parca in iter(lambda: f.read(1 << 20), b""):
            h.update(parca)
    return h.hexdigest()


def _kopyada_kodlari_iptal(yol):
    """Geri yüklenecek kopyada bekleyen kodlar, kopya canlı dosyanın yerine GEÇMEDEN önce geçersiz yapılır."""
    c = sqlite3.connect(yol)
    try:
        for t, kosul in (("otp", "durum='aktif'"), ("odeme_talep", "durum='aktif'"), ("geri_alma_kod", "durum='aktif'"),
                         ("tel_degisim", "durum='aktif'"), ("yakin", "durum='bekliyor'")):
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone():
                c.execute(f"UPDATE {t} SET durum='gecersiz' WHERE {kosul}")
        c.commit()
    finally:
        c.close()


@route("POST", "/api/yedek_geri_yukle", yonetici=True)
def api_yedek_geri_yukle(ctx, con):
    """Seçilen yedeği kayıt dosyasının yerine koyar. Önce şimdiki hâlin yedeği alınır (silinmez, geri dönülebilsin).
    Zinciri bozuk yedek yüklenmez. Kaybolacak kayıtlar denetim kaydına ve geri yükleme öncesi yedeğe yazılır."""
    yol = ctx["veri"].get("yol") or ""
    kopya = os.path.join(VERI_DIR, "geri_yukleme_kaynagi.tmp")
    k, z = _yedek_dosyasi(yol, kopya)
    try:
        fark = yedek_farki(con, k)
    finally:
        k.close()
    try:
        fark["anahtar"] = sha256(fark["anahtar"] + "|" + _dosya_ozet(kopya))
        # yönetici, gösterilen karşılaştırmayı onaylamış olmalı: aradan kayıt ya da yedek değiştiyse anahtar tutmaz
        if ctx["veri"].get("anahtar") != fark["anahtar"]:
            raise ApiHata("Karşılaştırma gösterildikten sonra kayıtlar değişmiş. Yedekleri yeniden listeleyip tekrar deneyin.")
        if ctx["veri"].get("onay") != "GERİ YÜKLE":
            raise ApiHata("Geri yükleme için GERİ YÜKLE yazılmalı.")
        pid, ad = ctx["personel"]["id"], ctx["personel"]["ad"]
        onceki = _db_ozet(DB_PATH)
        con.commit()
        onceki_yedek = yedek_al("geriyukleme_oncesi", bozuksa_sakla=True)
        # yedek alınamadıysa durulur; sadece şimdiki dosya zaten bozuksa (bozuk hâli ".bozuk" olarak saklandı) devam edilir
        if not onceki_yedek and not YEDEK_HATA.get("bozuk_kopya"):
            raise ApiHata("Şimdiki kayıtların yedeği alınamadı; geri yükleme yapılmadı. " + (YEDEK_HATA["son"] or ""))
        # 1.0.36: kodların iptali ve oturum devrinin silinmesi, canlı dosya değişmeden ÖNCE yapılır
        _kopyada_kodlari_iptal(kopya)
        try:
            os.remove(DEVIR_DOSYASI)
        except FileNotFoundError:
            pass
        except OSError:
            raise ApiHata("Güncelleme oturum dosyası silinemedi; geri yükleme yapılmadı. Programı kapatıp açın, tekrar deneyin.")
        con.close()
        kaynak = sqlite3.connect(f"file:{kopya}?mode=ro", uri=True)  # kontrol edilen kopyanın kendisi yüklenir
        hedef = sqlite3.connect(DB_PATH)
        kaynak.backup(hedef)
        kaynak.close()
        hedef.close()
    finally:
        try:
            os.remove(kopya)
        except OSError:
            pass
    db_hazirla(yedekle=False)
    c2 = baglan()
    bekleyen_kodlari_iptal(c2)
    denetime_yaz(c2, pid if c2.execute("SELECT 1 FROM personel WHERE id=?", (pid,)).fetchone() else None,
                 "YEDEKTEN_GERI_YUKLENDI", None, {"yedek": os.path.basename(yol), "yapan": ad,
                 "onceki_hal_yedegi": os.path.basename(onceki_yedek or ""), "onceki_ozet": onceki,
                 "yedek_zinciri_saglam": z["saglam"], "kaybolan": fark})
    c2.commit()
    c2.close()
    db_saglik_kontrol()
    SESSIONS.clear()
    ctx["cerez"] = ""
    return {"ok": True}


def _kayit_sayilari(con):
    say = lambda q: con.execute(q).fetchone()[0]
    return {"hasta": say("SELECT COUNT(*) FROM hasta"), "veresiye": say("SELECT COUNT(*) FROM islem"),
            "onayli": say("SELECT COUNT(*) FROM islem WHERE durum='onaylandi'"),
            "acik_borc": say("SELECT COUNT(*) FROM islem WHERE durum='onaylandi' AND odeme_zamani IS NULL"),
            "gercek_sms_ile_onayli": say("SELECT COUNT(DISTINCT islem_id) FROM otp WHERE durum='kullanildi' AND "
                                         "lower(trim(coalesce(saglayici,''))) IN ('netgsm','iletimerkezi')"),
            "personel": say("SELECT COUNT(*) FROM personel"),
            # gerçek kullanıma geçildiğini gösteren her iz: gerçek SMS ile kullanılmış kod ya da başka dosyadan aktarım
            "gercek_iz": say("SELECT (SELECT COUNT(*) FROM otp WHERE durum='kullanildi' AND " + GERCEK_SQL + ")"
                             " + (SELECT COUNT(*) FROM odeme_talep WHERE durum='kullanildi' AND " + GERCEK_SQL + ")"
                             " + (SELECT COUNT(*) FROM yakin WHERE durum IN ('aktif','kaldirildi') AND " + GERCEK_SQL + ")"
                             " + (SELECT COUNT(*) FROM ithal)")}


GERCEK_SQL = "lower(trim(coalesce(saglayici,''))) IN ('netgsm','iletimerkezi')"


@route("POST", "/api/kayitlari_sifirla", yonetici=True)
def api_kayitlari_sifirla(ctx, con):
    """Gerçek kullanıma başlarken deneme amaçlı girilmiş bütün hasta ve veresiye kayıtlarını kaldırır.
    Personel (şifreleriyle) ve ayarlar (SMS, e-posta) aynen kalır. Hiçbir şey geri dönülmez biçimde yok edilmez:
    önceki hâl "sifirlama_oncesi_" yedeği olarak saklanır (otomatik silinmez). Yeni kayıt zinciri, eskisinin son
    özetiyle (hash) başlar."""
    say = _kayit_sayilari(con)
    if ctx["veri"].get("onizle"):
        return say
    if say["gercek_iz"]:
        # 1.0.36: gerçek hasta kaydı olan dosya bu düğmeyle asla temizlenmez (yönetici şifresi ele geçse bile)
        raise ApiHata("Bu programda gerçek SMS ile onaylanmış ya da başka dosyadan aktarılmış kayıtlar var. "
                      "Gerçek kayıtlar silinemez; temizleme sadece hiç gerçek kullanılmamış (deneme) kayıtlar içindir.")
    if ctx["veri"].get("onay") != "SIFIRLA":
        raise ApiHata("Sıfırlamak için SIFIRLA yazılmalı.")
    pid, ad = ctx["personel"]["id"], ctx["personel"]["ad"]
    eski_son = con.execute("SELECT hash FROM denetim ORDER BY id DESC LIMIT 1").fetchone()
    personel = [tuple(x) for x in con.execute("SELECT id, ad, pin_tuz, pin_hash, yonetici, aktif, olusturma FROM personel")]
    con.commit()
    arsiv = yedek_al("sifirlama_oncesi")
    if not arsiv:
        raise ApiHata("Önce şimdiki kayıtların yedeği alınamadı; hiçbir şey silinmedi. " + (YEDEK_HATA["son"] or ""))
    gecici = os.path.join(VERI_DIR, "sifirlama_yeni.tmp")
    try:
        if os.path.exists(gecici):
            os.remove(gecici)
        y = sqlite3.connect(gecici)
        y.row_factory = sqlite3.Row
        for ifade in _sema_ifadeleri(SEMA):
            y.execute(ifade)
        y.executemany("INSERT INTO personel(id, ad, pin_tuz, pin_hash, yonetici, aktif, olusturma) VALUES(?,?,?,?,?,?,?)",
                      personel)
        denetime_yaz(y, pid, "KAYITLAR_SIFIRLANDI", None, {
            "yapan": ad, "onceki_son_hash": eski_son[0] if eski_son else None,
            "onceki_hal_yedegi": os.path.basename(arsiv), "silinen": say})
        y.commit()
        con.close()
        hedef = sqlite3.connect(DB_PATH)
        try:
            y.backup(hedef)
        finally:
            hedef.close()
            y.close()
    finally:
        try:
            os.remove(gecici)
        except OSError:
            pass
    db_hazirla(yedekle=False)
    try:
        os.remove(DEVIR_DOSYASI)
    except OSError:
        pass
    db_saglik_kontrol()
    SESSIONS.clear()
    ctx["cerez"] = ""
    return {"ok": True, "arsiv": os.path.basename(arsiv)}


@route("POST", "/api/islem")
def api_islem_ac(ctx, con):
    gercek_sms_sart()
    v = ctx["veri"]
    pid = ctx["personel"]["id"]
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (int(v.get("hasta_id") or 0),)).fetchone()
    if not hasta:
        raise ApiHata("Önce hastayı seçin.")
    if not hasta["aktif"]:
        raise ApiHata("Bu hasta pasife alınmış. Hastalar ekranından tekrar aktif yapabilirsiniz.")
    yakin = yakin_aktif(con, hasta["id"], v.get("yakin_id"))  # hasta yerine yetkili yakını geldiyse
    gelen = gelen_kisi(v, yakin, hasta)  # ya da tek seferlik başka biri geldiyse (kod ona gider)
    kalemler, seriler = [], set()
    for k in v.get("kalemler") or []:
        ad = (k.get("ilac_adi") or "").strip()
        adet = int(k.get("adet") or 1)
        if not ad or adet < 1 or adet > 999:
            raise ApiHata("İlaç listesinde adı ya da adedi hatalı bir satır var.")
        barkod = (k.get("barkod") or "").strip() or None
        seri = (k.get("seri") or "").strip() or None
        skt = (k.get("skt") or "").strip() or None
        parti = (k.get("parti") or "").strip() or None
        if any(x and (len(x) > 20 or not x.isprintable()) for x in (seri, parti)) or (skt and not re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", skt)):
            raise ApiHata("Karekod bilgisi hatalı bir satır var. O ilacı silip yeniden okutun.")
        if seri:
            if adet != 1:
                raise ApiHata("Karekodlu kutunun adedi 1 olmalı; her kutuyu ayrı okutun.")
            if (barkod, seri) in seriler:
                raise ApiHata(f"{ad} kutusu (seri no {seri}) listede iki kez var.")
            seriler.add((barkod, seri))
            o = con.execute("SELECT k.islem_id FROM islem_kalem k JOIN islem i ON i.id=k.islem_id WHERE k.barkod IS ? "
                            "AND k.seri_no=? AND i.durum='onaylandi' LIMIT 1", (barkod, seri)).fetchone()
            if o:
                raise ApiHata(f"{ad} kutusu (seri no {seri}) daha önce {o[0]} numaralı onaylı veresiyede verilmiş. "
                              "Aynı kutu iki kez verilemez; kutuyu kontrol edin.")
        kalemler.append((barkod, ad, adet, seri, skt, parti))
    if not kalemler:
        raise ApiHata("En az bir ilaç okutun.")
    cur = con.execute("INSERT INTO islem(hasta_id, personel_id, olusturma, notlar) VALUES(?,?,?,?)",
                      (hasta["id"], pid, simdi(), (v.get("notlar") or "").strip() or None))
    iid = cur.lastrowid
    for b, ad, adet, seri, skt, parti in kalemler:
        con.execute("INSERT INTO islem_kalem(islem_id, barkod, ilac_adi, adet, seri_no, skt, parti_no) VALUES(?,?,?,?,?,?,?)",
                    (iid, b, ad, adet, seri, skt, parti))
    denetime_yaz(con, pid, "VERESIYE_ACILDI", iid, {
        "hasta_id": hasta["id"], "ad_soyad": hasta["ad_soyad"], "telefon": hasta["telefon"],
        "kalemler": [dict({"barkod": b, "ilac_adi": a, "adet": n},
                          **({"seri_no": sr, "skt": sk, "parti_no": pa} if sr else {}))
                     for b, a, n, sr, sk, pa in kalemler]})
    con.commit()
    islem = con.execute("SELECT * FROM islem WHERE id=?", (iid,)).fetchone()
    try:
        sonuc = kod_gonder(con, islem, pid, yakin, gelen)
    except ApiHata as e:
        return {"islem_id": iid, "gonderildi": False, "hata": e.mesaj}
    sonuc["islem_id"] = iid
    return sonuc


@route("POST", r"/api/islem/(\d+)/kod_gonder")
def api_kod_tekrar(ctx, con, iid):
    gercek_sms_sart()
    islem = con.execute("SELECT * FROM islem WHERE id=?", (int(iid),)).fetchone()
    if not islem or islem["durum"] != "bekliyor":
        raise ApiHata("Bu işlem onay beklemiyor.")
    son = con.execute("SELECT MAX(gonderim_ts) FROM otp WHERE islem_id=?", (islem["id"],)).fetchone()[0]
    bekle = CFG.getint("sms", "tekrar_gonderme_bekleme_saniye")
    adet = con.execute("SELECT COUNT(*) FROM otp WHERE islem_id=?", (islem["id"],)).fetchone()[0]
    sinir = CFG.getint("sms", "islem_basina_en_fazla_sms")
    if adet >= sinir:
        raise ApiHata(f"Bu işlem için en fazla {sinir} kod gönderilebilir. İşlemi iptal edip yeniden başlatın.")
    if son and time.time() - son < bekle:
        raise ApiHata(f"Yeni kod için {int(bekle - (time.time() - son)) + 1} saniye bekleyin.")
    if "yakin_id" in ctx["veri"] or "gelen" in ctx["veri"]:  # kod kime gitsin (ekranda değiştirildiyse)
        yid, gelen = ctx["veri"].get("yakin_id"), None
        yakin = yakin_aktif(con, islem["hasta_id"], yid)
        gelen = gelen_kisi(ctx["veri"], yakin, con.execute("SELECT * FROM hasta WHERE id=?", (islem["hasta_id"],)).fetchone())
    else:  # yoksa son kod kime gittiyse ona
        r = con.execute("SELECT yakin_id, teslim_alan FROM otp WHERE islem_id=? ORDER BY id DESC LIMIT 1",
                        (islem["id"],)).fetchone()
        yakin = yakin_aktif(con, islem["hasta_id"], r[0] if r else None)
        gelen = json.loads(r[1]) if r and r[1] else None
    sonuc = kod_gonder(con, islem, ctx["personel"]["id"], yakin, gelen)
    sonuc["islem_id"] = islem["id"]
    return sonuc


@route("POST", r"/api/islem/(\d+)/onayla")
def api_onayla(ctx, con, iid):
    pid = ctx["personel"]["id"]
    islem = con.execute("SELECT * FROM islem WHERE id=?", (int(iid),)).fetchone()
    if not islem or islem["durum"] != "bekliyor":
        raise ApiHata("Bu işlem onay beklemiyor.")
    kod = re.sub(r"\D", "", str(ctx["veri"].get("kod") or ""))
    o = con.execute("SELECT * FROM otp WHERE islem_id=? AND durum='aktif' ORDER BY id DESC LIMIT 1",
                    (islem["id"],)).fetchone()
    if not o:
        raise ApiHata("Geçerli bir kod yok. Yeni kod gönderin.")
    if time.time() > o["son_gecerlilik_ts"]:
        con.execute("UPDATE otp SET durum='gecersiz' WHERE id=?", (o["id"],))
        denetime_yaz(con, pid, "KOD_SURESI_DOLDU", islem["id"], {"otp_id": o["id"]})
        con.commit()
        raise ApiHata("Kodun süresi dolmuş. Yeni kod gönderin.")
    deneme = o["deneme"] + 1
    if not hmac.compare_digest(sha256(o["kod_tuz"] + kod), o["kod_hash"]):
        en_fazla = CFG.getint("sms", "en_fazla_deneme")
        yeni_durum = "gecersiz" if deneme >= en_fazla else "aktif"
        con.execute("UPDATE otp SET deneme=?, durum=? WHERE id=?", (deneme, yeni_durum, o["id"]))
        denetime_yaz(con, pid, "HATALI_KOD", islem["id"], {"otp_id": o["id"], "deneme": deneme})
        con.commit()
        if yeni_durum == "gecersiz":
            raise ApiHata("Kod hatalı. Deneme hakkı bitti, yeni kod gönderin.")
        raise ApiHata(f"Kod hatalı. Kalan deneme: {en_fazla - deneme}")
    zaman = simdi()
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (islem["hasta_id"],)).fetchone()
    yakin = None
    if o["yakin_id"]:
        y = con.execute("SELECT * FROM yakin WHERE id=?", (o["yakin_id"],)).fetchone()
        if not y or y["durum"] != "aktif" or y["hasta_id"] != hasta["id"] or y["telefon"] != o["telefon"]:
            raise ApiHata("Kodun gittiği yakının yetkisi bu arada kaldırılmış. Kodu hastaya ya da başka bir yetkili "
                          "yakına yeniden gönderin.")
        yakin = yakin_ozet(y)
    # 1.0.36: aynı karekodlu kutu iki bekleyen kayda girmişse, ikincisi onaylanırken de yakalanır
    cift = con.execute("SELECT k.ilac_adi, k.seri_no, k2.islem_id FROM islem_kalem k JOIN islem_kalem k2 ON k2.barkod IS k.barkod "
                       "AND k2.seri_no=k.seri_no AND k2.islem_id<>k.islem_id JOIN islem i2 ON i2.id=k2.islem_id AND "
                       "i2.durum='onaylandi' WHERE k.islem_id=? AND k.seri_no IS NOT NULL LIMIT 1", (islem["id"],)).fetchone()
    if cift:
        raise ApiHata(f"{cift[0]} kutusu (seri no {cift[1]}) bu arada {cift[2]} numaralı veresiyede onaylandı. Aynı kutu iki "
                      "kez verilemez; bu işlemi iptal edip kutuyu kontrol ederek yeniden başlatın.")
    con.execute("UPDATE otp SET deneme=?, durum='kullanildi' WHERE id=?", (deneme, o["id"]))
    # onay anındaki hasta kimliği kayda sabitlenir: hasta bilgisi sonradan düzeltilse de belge bunu gösterir
    con.execute("UPDATE islem SET durum='onaylandi', onay_zamani=?, onaylayan_id=?, onay_ad=?, onay_tc=?, onay_telefon=?"
                " WHERE id=?", (zaman, pid, hasta["ad_soyad"], hasta["tc_kimlik"], hasta["telefon"],  # kod başkasına gitse de
                                islem["id"]))
    h = denetime_yaz(con, pid, "HASTA_KOD_ILE_ONAYLADI", islem["id"], {
        "otp_id": o["id"], "telefon": o["telefon"], "sms_gonderim": o["gonderim"],
        "saglayici": o["saglayici"], "saglayici_ref": o["saglayici_ref"], "onay_zamani": zaman,
        "ad_soyad": hasta["ad_soyad"], "tc_kimlik": hasta["tc_kimlik"],
        **({"onaylayan": "yetkili_yakin", "yakin": yakin} if yakin else {}),
        **({"teslim_alan": json.loads(o["teslim_alan"])} if o["teslim_alan"] else {})})
    con.commit()
    r = {"ok": True, "islem_id": islem["id"], "onay_zamani": zaman, "denetim_hash": h,
         "sms_metni": o["mesaj"], "sms_telefon": telefon_goster(o["telefon"]), "sms_gonderim": o["gonderim"], "yakin": yakin,
         "gelen": json.loads(o["teslim_alan"]) if o["teslim_alan"] else None}
    if r["gelen"] and r["gelen"].get("tc") and not ctx["personel"]["yonetici"]:
        r["gelen"] = dict(r["gelen"], tc=tc_maske(r["gelen"]["tc"]))  # listede olduğu gibi maskeli
    if r["gelen"]:  # hastanın onayı yok: hastaya her zaman bilgi gider
        kalemler = [dict(x) for x in con.execute("SELECT * FROM islem_kalem WHERE islem_id=?", (islem["id"],))]
        r["bilgi_sms"] = hastaya_bilgi_gelen(con, pid, islem["id"], hasta["id"], gelen_satis_bilgi_metni(islem["id"], kalemler,
                                                                                                    r["gelen"]), {})
    elif yakin and yakin_hastaya_bilgi_acik():
        kalemler = [dict(x) for x in con.execute("SELECT * FROM islem_kalem WHERE islem_id=?", (islem["id"],))]
        r["bilgi_sms"] = bilgi_sms(con, pid, islem, f"{CFG.get('genel', 'eczane_adi')}: Yakininiz {yakin['ad']} ({yakin['yakinlik']}) "
                                   f"sizin adiniza veresiye no {islem['id']} ile ilac aldi: {ilac_listesi_metni(kalemler)}. "
                                   f"Bilginiz disindaysa lutfen eczaneyle gorusun.", {"amac": "yakin_islemi_bilgisi"})
    return r


@route("POST", r"/api/islem/(\d+)/bilgi_tekrar")
def api_bilgi_tekrar(ctx, con, iid):
    gercek_sms_sart()
    if gelen_bilgi_durumu(con, int(iid))["gonderildi"]:
        raise ApiHata("Hastaya bilgi SMS'i zaten gönderilmiş.")
    r = gelen_bilgi_gonder(con, ctx["personel"]["id"], "islem", int(iid))
    if not r["gonderildi"]:
        raise ApiHata("Bilgi SMS'i yine gönderilemedi. İnternet bağlantısını ve SMS ayarını kontrol edin; program 15 dakikada "
                      "bir kendisi de yeniden dener.", 502)
    return {"ok": True}


@route("POST", r"/api/islem/(\d+)/iptal")
def api_iptal(ctx, con, iid):
    pid = ctx["personel"]["id"]
    islem = con.execute("SELECT * FROM islem WHERE id=?", (int(iid),)).fetchone()
    if not islem or islem["durum"] != "bekliyor":
        raise ApiHata("Sadece onay bekleyen işlemler iptal edilebilir.")
    con.execute("UPDATE islem SET durum='iptal', iptal_zamani=?, iptal_eden_id=? WHERE id=?", (simdi(), pid, islem["id"]))
    con.execute("UPDATE otp SET durum='gecersiz' WHERE islem_id=? AND durum='aktif'", (islem["id"],))
    denetime_yaz(con, pid, "ISLEM_IPTAL", islem["id"], {"sebep": (ctx["veri"].get("sebep") or "").strip()})
    con.commit()
    return {"ok": True}


def gun_g(iso):
    """SMS için kısa tarih (bilgisayarın yerel saatine göre)."""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return esc(iso)


def tutar_coz(metin):
    """'150', '150,50', '1.500', '1.500,75 TL' gibi yazımları okunur hale getirir: '150 TL', '1.500,75 TL'."""
    return tutar_bicim(tutar_kurus(metin))


def tutar_bicim(kurus):
    tam = f"{kurus // 100:,}".replace(",", ".")
    k = kurus % 100
    return f"{tam},{k:02d} TL" if k else f"{tam} TL"


def tutar_kurus(metin):
    t = re.sub(r"(?i)tl|₺|\s", "", str(metin or ""))
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d{1,2})?", t):
        t = t.replace(".", "")
    t = t.replace(",", ".")
    if not re.fullmatch(r"\d{1,7}(\.\d{1,2})?", t) or float(t) <= 0:
        raise ApiHata("Kısmi ödeme tutarını rakamla yazın (ör. 150 ya da 150,50).")
    tam, _, kurus = t.partition(".")
    return int(tam) * 100 + int((kurus + "00")[:2])


def gelen_satis_bilgi_metni(islem_id, kalemler, gelen):
    return (f"{CFG.get('genel', 'eczane_adi')}: Sizin adiniza veresiye no {islem_id} ile {ilac_listesi_metni(kalemler)} "
            f"ilaclarini {gelen['ad']} (tel {telefon_goster(gelen['telefon'])}) teslim aldi. Bilginiz disindaysa "
            f"lutfen eczaneyle gorusun.")


def odeme_bilgi_metni(plan, yakin=None):
    ilac = plan.get("ilac") or {}
    tum_kismi = [int(v) for v in (plan.get("kismi") or {}).values()] + [int(v) for v in (ilac.get("kismi") or {}).values()]
    ne = []
    if plan["tam"] or ilac.get("kapanan"):
        ne.append("veresiye no " + ", ".join(str(i) for i in sorted(plan["tam"] + ilac.get("kapanan", []))) + " kapandi")
    if ilac.get("tam"):
        ne.append(f"{len(ilac['tam'])} ilac odendi")
    if tum_kismi:
        ne.append(f"{tutar_bicim(sum(tum_kismi))} kismi odeme")
    gt = plan.get("getiren")
    kim = (f"{gt['ad']} (tel {telefon_goster(gt['telefon'])})" if gt
           else f"Yakininiz {yakin['ad']} ({yakin['yakinlik']})")
    return (f"{CFG.get('genel', 'eczane_adi')}: {kim} sizin adiniza odeme yapti ve onayladi: {', '.join(ne)}. "
            f"Bilginiz disindaysa lutfen eczaneyle gorusun.")


def gitmeyen_gelen_bilgileri(con, gun=7):
    """Hasta yerine gelen kişinin onayladığı, ama hastaya zorunlu bilgi SMS'i henüz GİTMEMİŞ işlemler ve ödemeler."""
    sinir = (datetime.now().astimezone() - timedelta(days=gun)).isoformat(timespec="seconds")
    sonuc = []
    for r in con.execute("SELECT DISTINCT o.islem_id FROM otp o JOIN islem i ON i.id=o.islem_id WHERE o.durum='kullanildi' "
                         "AND o.teslim_alan IS NOT NULL AND i.ithal_id IS NULL AND i.onay_zamani>=?", (sinir,)):
        if not gelen_bilgi_durumu(con, r[0])["gonderildi"]:
            sonuc.append(("islem", r[0]))
    for r in con.execute("SELECT id FROM odeme_talep WHERE durum='kullanildi' AND json_extract(plan,'$.getiren') IS NOT NULL "
                         "AND onay_zamani>=?", (sinir,)):
        if not gelen_bilgi_durumu(con, talep_id=r[0])["gonderildi"]:
            sonuc.append(("talep", r[0]))
    return sonuc


def gelen_bilgi_gonder(con, pid, tur, no):
    """Gitmemiş zorunlu bilgi SMS'ini (yeniden) gönderir."""
    if tur == "islem":
        o = con.execute("SELECT o.teslim_alan, i.hasta_id FROM otp o JOIN islem i ON i.id=o.islem_id WHERE o.islem_id=? AND "
                        "o.durum='kullanildi' AND o.teslim_alan IS NOT NULL ORDER BY o.id DESC LIMIT 1", (no,)).fetchone()
        if not o:
            raise ApiHata("Bu kayıtta hasta yerine gelen kişi onayı yok.")
        kalemler = [dict(x) for x in con.execute("SELECT * FROM islem_kalem WHERE islem_id=?", (no,))]
        return hastaya_bilgi_gelen(con, pid, no, o["hasta_id"], gelen_satis_bilgi_metni(no, kalemler, json.loads(o["teslim_alan"])),
                                   {"tekrar": True})
    t = con.execute("SELECT * FROM odeme_talep WHERE id=? AND durum='kullanildi'", (no,)).fetchone()
    plan = json.loads(t["plan"]) if t else {}
    if not plan.get("getiren"):
        raise ApiHata("Bu ödemede hasta yerine gelen kişi onayı yok.")
    return bilgi_sms(con, pid, {"id": None, "hasta_id": t["hasta_id"]}, odeme_bilgi_metni(plan),
                     {"amac": "baska_kisi_islemi_bilgisi", "talep": t["id"], "tekrar": True})


def gelen_bilgi_dongusu():
    """1.0.36: zorunlu bilgi SMS'i gidemediyse (SMS firması hatası, internet kesintisi, program kapanması) 15 dakikada
    bir yeniden denenir; her kayıt için en fazla 8 deneme."""
    time.sleep(90)
    while True:
        try:
            if not test_modu() and not tasindi():
                with LOCK:
                    c = baglan()
                    try:
                        for tur, no in gitmeyen_gelen_bilgileri(c):
                            alan = "islem_id" if tur == "islem" else "json_extract(veri,'$.talep')"
                            deneme = c.execute(f"SELECT COUNT(*) FROM denetim WHERE olay='SMS_GONDERILEMEDI' AND {alan}=? AND "
                                               "json_extract(veri,'$.amac')='baska_kisi_islemi_bilgisi'", (no,)).fetchone()[0]
                            if deneme < 8:
                                gelen_bilgi_gonder(c, None, tur, no)
                    finally:
                        c.close()
        except Exception as e:
            print("Bilgi SMS'i yeniden denenemedi:", e)
        time.sleep(900)


def bilgi_sms(con, pid, islem, mesaj, ek=None):
    """Ödeme sonrası hastaya bilgi SMS'i. Gönderilemese de ödeme kaydı geçerli kalır."""
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (islem["hasta_id"],)).fetchone()
    try:
        ok, ref, ham = sms_gonder(hasta["telefon"], mesaj)
    except Exception as e:  # ağ hatası vb.
        ok, ref, ham = False, "", str(e)
    if ok:
        denetime_yaz(con, pid, "BILGI_SMS_GONDERILDI", islem["id"],
                     {"telefon": hasta["telefon"], "mesaj": mesaj, "saglayici_ref": ref, **(ek or {})})
    else:
        denetime_yaz(con, pid, "SMS_GONDERILEMEDI", islem["id"], {"amac": "odeme_bilgisi", "mesaj": mesaj, "yanit": ham[:300], **(ek or {})})
    con.commit()
    return {"gonderildi": ok, "mesaj": mesaj, "telefon": telefon_goster(hasta["telefon"]), "hata": None if ok else sms_hata(ham)}


def aktif_kalem_odeme(con, kalem_id):
    """Bu ilacın (satırın) şu an geçerli ödeme kaydı (geri alınmamış), yoksa None."""
    return con.execute("SELECT o.* FROM kalem_odeme o WHERE o.kalem_id=? AND NOT EXISTS (SELECT 1 FROM kalem_odeme_iptal c "
                       "WHERE c.kalem_odeme_id=o.id) ORDER BY o.id DESC LIMIT 1", (kalem_id,)).fetchone()


def odeme_plani_coz(con, veri):
    """Ekranda seçilen ödeme planını doğrular. kalemler: [{id, tur: tam|kismi, tutar}], geri_ac: [id] (düzeltme),
    kismi_iptal: [kısmi ödeme id], ilaclar: [{id: ilaç satırı id, tur: tam|kismi, tutar}] (ilaç ilaç ödeme),
    ilac_geri_al: [ilaç satırı id] (düzeltme). Hepsi aynı hastanın olmalı.
    Döner: (hasta_id, tamlar, kismiler{id: kuruş}, geri_aclar, iptaller, ilac{tam, kismi, geri_ac, kapanan, acilan})."""
    try:
        kalemler = [(int(k["id"]), k.get("tur") or "tam", k.get("tutar")) for k in (veri.get("kalemler") or [])]
        geri_ac = sorted({int(x) for x in (veri.get("geri_ac") or [])})
        kismi_iptal = sorted({int(x) for x in (veri.get("kismi_iptal") or [])})
        ilaclar = [(int(k["id"]), k.get("tur") or "tam", k.get("tutar")) for k in (veri.get("ilaclar") or [])]
        ilac_geri = sorted({int(x) for x in (veri.get("ilac_geri_al") or [])})
    except (TypeError, ValueError, KeyError, AttributeError):
        raise ApiHata("Geçersiz seçim.")
    if not kalemler and not geri_ac and not kismi_iptal and not ilaclar and not ilac_geri:
        raise ApiHata("Hiçbir kayıt seçilmedi.")
    if len({k[0] for k in kalemler}) != len(kalemler) or set(geri_ac) & {k[0] for k in kalemler}:
        raise ApiHata("Aynı kayıt iki kez seçilmiş.")
    if len({k[0] for k in ilaclar}) != len(ilaclar) or set(ilac_geri) & {k[0] for k in ilaclar}:
        raise ApiHata("Aynı ilaç iki kez seçilmiş.")
    hastalar, tamlar, kismiler = set(), [], {}
    for i, tur, tutar in kalemler:
        x = con.execute("SELECT * FROM islem WHERE id=?", (i,)).fetchone()
        if not x or x["durum"] != "onaylandi":
            raise ApiHata(f"{i} numaralı kayıt onaylanmış bir veresiye değil.")
        if x["odeme_zamani"]:
            raise ApiHata(f"{i} numaralı kayıt zaten borçtan düşülmüş.")
        hastalar.add(x["hasta_id"])
        if tur == "tam":
            tamlar.append(i)
        elif tur == "kismi":
            try:
                kismiler[i] = tutar_kurus(tutar)
            except ApiHata:
                raise ApiHata(f"{i} numaralı kayıt için kısmi ödeme tutarını rakamla yazın (ör. 150 ya da 150,50).")
        else:
            raise ApiHata("Geçersiz ödeme türü.")
    geri_zaman = veri.get("geri_ac_zaman")  # kayıtlı talepte: hastanın geri açılmasını onayladığı düşme hangisi
    for i in geri_ac:
        x = con.execute("SELECT * FROM islem WHERE id=?", (i,)).fetchone()
        if not x or not x["odeme_zamani"]:
            raise ApiHata(f"{i} numaralı kayıt borçtan düşülmemiş, geri açılamaz.")
        if geri_zaman is not None and geri_zaman.get(str(i)) != x["odeme_zamani"]:
            raise ApiHata(f"{i} numaralı kayıt kod beklenirken yeniden düşülmüş. Ödeme ekranını kapatıp baştan başlayın.")
        hastalar.add(x["hasta_id"])
    iptaller = {}
    for k in kismi_iptal:
        x = con.execute("SELECT k.*, i.hasta_id, i.durum FROM kismi_odeme k JOIN islem i ON i.id=k.islem_id WHERE k.id=?",
                        (k,)).fetchone()
        if not x:
            raise ApiHata("Geri alınacak kısmi ödeme bulunamadı.")
        if con.execute("SELECT 1 FROM kismi_iptal WHERE kismi_id=?", (k,)).fetchone():
            raise ApiHata(f"{x['islem_id']} numaralı kaydın bu kısmi ödemesi zaten geri alınmış.")
        hastalar.add(x["hasta_id"])
        iptaller[k] = (x["islem_id"], x["tutar"], x["zaman"][:10])
    # ilaç ilaç ödeme
    toptan = {k[0] for k in kalemler} | set(geri_ac)
    ilac = {"tam": [], "kismi": {}, "geri_ac": [], "kapanan": [], "acilan": []}
    dokunulan = {}

    def satir(kid):
        x = con.execute("SELECT k.id, k.islem_id, k.ilac_adi, i.hasta_id, i.durum, i.odeme_zamani FROM islem_kalem k "
                        "JOIN islem i ON i.id=k.islem_id WHERE k.id=?", (kid,)).fetchone()
        if not x or x["durum"] != "onaylandi":
            raise ApiHata("Seçilen ilaç onaylanmış bir veresiyede bulunamadı.")
        if x["islem_id"] in toptan:
            raise ApiHata(f"{x['islem_id']} numaralı kayıt hem kaydın tamamı için hem de ilaç ilaç seçilmiş. "
                          "Bu kayıt için ikisinden birini seçin.")
        hastalar.add(x["hasta_id"])
        dokunulan[x["islem_id"]] = x["odeme_zamani"]
        return x
    for kid, tur, tutar in ilaclar:
        x = satir(kid)
        if x["odeme_zamani"]:
            raise ApiHata(f"{x['islem_id']} numaralı kayıt zaten borçtan düşülmüş.")
        if aktif_kalem_odeme(con, kid):
            raise ApiHata(f"{x['islem_id']} numaralı kayıttaki {x['ilac_adi']} zaten ödenmiş.")
        if tur == "tam":
            ilac["tam"].append(kid)
        elif tur == "kismi":
            try:
                ilac["kismi"][kid] = tutar_kurus(tutar)
            except ApiHata:
                raise ApiHata(f"{x['islem_id']} numaralı kayıttaki {x['ilac_adi']} için kısmi ödeme tutarını rakamla yazın "
                              "(ör. 150 ya da 150,50).")
        else:
            raise ApiHata("Geçersiz ödeme türü.")
    for kid in ilac_geri:
        x = satir(kid)
        if not aktif_kalem_odeme(con, kid):
            raise ApiHata(f"{x['islem_id']} numaralı kayıttaki {x['ilac_adi']} ödenmiş görünmüyor, geri alınacak bir şey yok.")
        ilac["geri_ac"].append(kid)
    for iid, odeme_zamani in sorted(dokunulan.items()):
        satirlar = [r[0] for r in con.execute("SELECT id FROM islem_kalem WHERE islem_id=?", (iid,))]
        odenmis = {k for k in satirlar if aktif_kalem_odeme(con, k)}
        if odeme_zamani:
            # kapalı kayıtta bir ilacın ödemesi geri alınırsa kayıt tekrar açık borç olur; bu sadece kayıt
            # ilaç ilaç ödenerek kapandıysa olur (toptan kapanan kayıt önce toptan geri açılır)
            if odenmis != set(satirlar):
                raise ApiHata(f"{iid} numaralı kayıt toptan borçtan düşülmüş. Tek bir ilacını geri almak için önce kaydı "
                              "'Geri aç' ile tekrar açık borç yapın.")
            ilac["acilan"].append(iid)
        else:
            sonra = (odenmis - set(ilac["geri_ac"])) | set(ilac["tam"])
            if satirlar and set(satirlar) <= sonra:
                ilac["kapanan"].append(iid)  # bütün ilaçları ödenmiş olacak: kayıt da kapanır
    ilac["tam"].sort()
    if len(hastalar) != 1:
        raise ApiHata("Bütün kayıtlar aynı hastanın olmalı.")
    return hastalar.pop(), sorted(tamlar), kismiler, geri_ac, iptaller, ilac


def kapatan_ilac_odemeleri(con, islem):
    """Kaydı kapatan onayda (son ilaçları ödenerek kapandıysa) ödendi yazılan ilaçlar. Kayıt toptan geri açılınca
    sadece bunlar geri alınır; daha önceki ayrı onaylarla ödenen ilaçlar ödenmiş kalır."""
    if not islem["odeme_zamani"]:
        return []
    return con.execute(
        "SELECT o.* FROM kalem_odeme o JOIN odeme_talep t ON t.id=o.talep_id WHERE o.islem_id=? AND o.zaman=? "
        "AND t.onay_zamani=o.zaman AND t.durum='kullanildi' AND EXISTS (SELECT 1 FROM json_each(t.plan, '$.ilac.kapanan') "
        "WHERE value=o.islem_id) AND NOT EXISTS (SELECT 1 FROM kalem_odeme_iptal c WHERE c.kalem_odeme_id=o.id) ORDER BY o.id",
        (islem["id"], islem["odeme_zamani"])).fetchall()


def ilac_adlari(con, kidler):
    """{satır id: (veresiye no, ilaç adı)}"""
    if not kidler:
        return {}
    return {r[0]: (r[1], r[2]) for r in con.execute(
        f"SELECT id, islem_id, ilac_adi FROM islem_kalem WHERE id IN ({','.join('?' * len(kidler))})", list(kidler))}


def _ilac_gruplari(kidler, adlar):
    """Seçilen ilaç satırlarını veresiye no'ya göre, aynı ilacı adetle birleştirerek yazar:
    'veresiye no 1: CONCOR x2, ARVELES'"""
    g = {}
    for kid in kidler:
        iid, ad = adlar[kid]
        g.setdefault(iid, {})
        g[iid][ad] = g[iid].get(ad, 0) + 1
    return "; ".join(f"veresiye no {iid}: " + ", ".join(a + (f" x{n}" if n > 1 else "") for a, n in d.items())
                     for iid, d in sorted(g.items()))


def odeme_sms_metni(eczane, tamlar, kismiler, geri_ac, kod, iptaller=None, ilac=None, adlar=None, kimin=None):
    """Hastaya giden onay SMS'i. Hasta neyi onayladığını tam görsün diye her kayıt numarası, ilaç ilaç ödemede her ilacın
    adı ve her tutar yazılır (uzun planda SMS birden fazla parça olarak gider)."""
    no = lambda l: ", ".join(str(i) for i in l)
    ilac = ilac or {}
    ikismi = {int(k): v for k, v in (ilac.get("kismi") or {}).items()}
    tum_kismi = list(kismiler.values()) + list(ikismi.values())
    toplam = tutar_bicim(sum(tum_kismi)) if tum_kismi else ""
    son = f"Onayliyorsaniz kodu eczane personeline soyleyin: {kod} . Kabul etmiyorsaniz soylemeyin."
    iptaller = iptaller or {}
    parca = []
    if iptaller:
        parca.append("geri alinacak kismi odeme: " + ", ".join(
            f"veresiye no {v[0]} kismi odeme no {k}" + (f" ({v[2]})" if len(v) > 2 else "") + f": {v[1] or '-'}"
            for k, v in sorted(iptaller.items())))
    if geri_ac:
        parca.append(f"tekrar acik borc yapilacak veresiye no: {no(geri_ac)}")
    if tamlar:
        parca.append(f"tamamen kapanacak veresiye no: {no(tamlar)}")
    if kismiler:
        parca.append("kismi odeme: " + ", ".join(f"no {i}: {tutar_bicim(k)}" for i, k in sorted(kismiler.items())))
    if ilac.get("geri_ac"):
        parca.append("odenmemis (borc) yapilacak ilaclar: " + _ilac_gruplari(ilac["geri_ac"], adlar))
    if ilac.get("acilan"):
        parca.append(f"bu nedenle tekrar acik borc olacak veresiye no: {no(ilac['acilan'])}")
    if ilac.get("tam"):
        parca.append("odenecek ilaclar: " + _ilac_gruplari(ilac["tam"], adlar))
    if ilac.get("kapanan"):
        parca.append(f"bununla butun ilaclari odenip tamamen kapanacak veresiye no: {no(ilac['kapanan'])}")
    if ikismi:
        parca.append("ilac icin kismi odeme: " + ", ".join(
            f"veresiye no {adlar[k][0]} {adlar[k][1]}: {tutar_bicim(v)}" for k, v in sorted(ikismi.items())))
    if len(tum_kismi) > 1:
        parca.append(f"kismi odemeler toplami: {toplam}")
    if kimin:  # kod hastanın yetkili yakınına gidiyor
        return f"{eczane}: {kimin} adina odeme icin {'; '.join(parca)}. {son}"
    return f"{eczane}: Odemeniz icin {'; '.join(parca)}. {son}"


def _odeme_kodu_gonder(con, talep_id, hasta, plan, pid):
    kod = f"{secrets.randbelow(1_000_000):06d}"
    tuz = secrets.token_hex(16)
    kismiler = {int(k): v for k, v in plan["kismi"].items()}
    iptaller = {int(k): tuple(v) for k, v in plan.get("kismi_iptal", {}).items()}
    ilac = plan.get("ilac") or {}
    adlar = ilac_adlari(con, set(ilac.get("tam", [])) | set(ilac.get("geri_ac", [])) | {int(k) for k in ilac.get("kismi", {})})
    yakin = plan.get("yakin") or plan.get("getiren")
    hedef_tel = yakin["telefon"] if yakin else hasta["telefon"]
    mesaj = odeme_sms_metni(CFG.get("genel", "eczane_adi"), plan["tam"], kismiler, plan["geri_ac"], kod, iptaller, ilac, adlar,
                            hasta["ad_soyad"] if yakin else None)
    if len(mesaj) > 900:  # kısaltıp ayrıntı kaybetmek yerine: daha az kayıtla, iki seferde yapılsın
        raise ApiHata("Seçilen kayıtlar/ilaçlar tek onay SMS'ine sığmıyor. Hasta her şeyi görebilsin diye kısaltma yapılmaz; "
                      "bir kısmını seçip iki seferde düşün.")
    sms_sinir(hedef_tel)
    ok, ref, ham = sms_gonder(hedef_tel, mesaj)
    if not ok:
        denetime_yaz(con, pid, "SMS_GONDERILEMEDI", None, {"amac": "odeme_onayi", "hasta_id": hasta["id"], "yanit": ham[:300]})
        con.commit()
        raise ApiHata("SMS gönderilemedi. " + sms_hata(ham), 502)
    t = time.time()
    maskeli = mesaj.replace(kod, "******")
    return kod, tuz, t, ref, maskeli


@route("POST", "/api/odeme_talep")
def api_odeme_talep(ctx, con):
    """Borçtan düşme / kısmi ödeme / düzeltme planını kaydeder ve hastaya özet + onay kodu gönderir.
    Kod girilene kadar hiçbir kayıt değişmez."""
    gercek_sms_sart()
    pid = ctx["personel"]["id"]
    v = ctx["veri"]
    hasta_id, tamlar, kismiler, geri_ac, iptaller, ilac = odeme_plani_coz(con, v)
    if (geri_ac or iptaller or ilac["geri_ac"]) and not ctx["personel"]["yonetici"]:
        raise ApiHata("Yapılmış bir ödemeyi geri almak için yönetici yetkisi gerekir.", 403)
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (hasta_id,)).fetchone()
    yakin = yakin_aktif(con, hasta_id, v.get("yakin_id"))
    gelen = gelen_kisi(v, yakin, hasta)
    if (yakin or gelen) and (geri_ac or iptaller or ilac["geri_ac"]):
        raise ApiHata("Yapılmış bir ödemeyi geri almayı (borcu tekrar açmayı) sadece hastanın kendisi onaylayabilir. "
                      "Kodu hastaya gönderin.")
    plan = {"tam": tamlar, "kismi": {str(i): k for i, k in kismiler.items()}, "geri_ac": geri_ac,
            "kismi_iptal": {str(k): list(v) for k, v in iptaller.items()},
            "geri_ac_zaman": {str(i): con.execute("SELECT odeme_zamani FROM islem WHERE id=?", (i,)).fetchone()[0]
                              for i in geri_ac},
            "not": (v.get("not") or "").strip() or None, "sebep": (v.get("sebep") or "").strip() or None,
            "hesap_imza": hesap_imzasi(con, hasta_id)}
    if any(ilac[x] for x in ilac):
        plan["ilac"] = {**ilac, "kismi": {str(k): t for k, t in ilac["kismi"].items()}}
    if yakin:
        plan["yakin"] = {k: yakin[k] for k in ("id", "ad", "yakinlik", "telefon")}
    if gelen:
        plan["getiren"] = gelen  # ödemeyi getiren (tek seferlik) kişi; kod ona gider, hastanın onayı yok
    if (geri_ac or iptaller or ilac["geri_ac"]) and not plan["sebep"]:
        raise ApiHata("Düzeltme sebebini yazın.")
    con.execute("UPDATE odeme_talep SET durum='gecersiz' WHERE hasta_id=? AND durum='aktif'", (hasta_id,))
    kod, tuz, t, ref, maskeli = _odeme_kodu_gonder(con, None, hasta, plan, pid)
    tid = con.execute("INSERT INTO odeme_talep(hasta_id, personel_id, olusturma, plan, telefon, mesaj, kod_tuz, kod_hash,"
                      " gonderim_ts, son_gecerlilik_ts, saglayici, saglayici_ref, yakin_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (hasta_id, pid, simdi(), json.dumps(plan, ensure_ascii=False),
                       (yakin or gelen or hasta)["telefon"], maskeli, tuz,
                       sha256(tuz + kod), t, t + CFG.getint("sms", "kod_suresi_dakika") * 60,
                       CFG.get("sms", "saglayici"), ref, yakin["id"] if yakin else None)).lastrowid
    denetime_yaz(con, pid, "ODEME_ONAY_KODU_GONDERILDI", None,
                 {"talep": tid, "hasta_id": hasta_id, "plan": plan, "mesaj": maskeli, "saglayici_ref": ref})
    con.commit()
    r = {"talep_id": tid, "telefon": telefon_goster((yakin or gelen or hasta)["telefon"]), "mesaj": maskeli,
         "yakin": yakin_ozet(yakin) if yakin else None, "gelen": gelen}
    if test_modu():
        r["test_kodu"] = kod
    return r


def _talep_yakini(con, d, plan):
    """Talebin kodu yakına gittiyse o yakın hâlâ yetkili mi (yetki kaldırıldıysa kod kullanılamaz)."""
    py = plan.get("yakin")
    if not py and not d["yakin_id"]:
        return None
    y = con.execute("SELECT * FROM yakin WHERE id=?", (d["yakin_id"] or 0,)).fetchone()
    if not py or not y or y["id"] != py.get("id") or y["durum"] != "aktif" or y["hasta_id"] != d["hasta_id"] \
            or y["telefon"] != py.get("telefon"):
        raise ApiHata("Kodun gittiği yakının yetkisi bu arada kaldırılmış. Ödeme ekranını kapatıp baştan başlayın.")
    return y


def _talep_yetki(ctx, plan):
    if (plan.get("geri_ac") or plan.get("kismi_iptal") or (plan.get("ilac") or {}).get("geri_ac")) \
            and not ctx["personel"]["yonetici"]:
        raise ApiHata("Bu ödeme düzeltmesini sadece yönetici tamamlayabilir.", 403)


def hesap_imzasi(con, hasta_id):
    """Hastanın kimliği ve bütün hesap hareketlerinin özeti: SMS gittikten sonra araya bir hareket ya da kimlik
    değişikliği girerse hasta artık başka bir hesap görüntüsünü onaylamış olur; talep reddedilir."""
    h = con.execute("SELECT ad_soyad, tc_kimlik, telefon FROM hasta WHERE id=?", (hasta_id,)).fetchone()
    isl = con.execute("SELECT id, durum, odeme_zamani FROM islem WHERE hasta_id=? ORDER BY id", (hasta_id,)).fetchall()
    ko = con.execute("SELECT k.id FROM kismi_odeme k JOIN islem i ON i.id=k.islem_id WHERE i.hasta_id=? ORDER BY k.id",
                     (hasta_id,)).fetchall()
    ki = con.execute("SELECT c.id FROM kismi_iptal c JOIN kismi_odeme k ON k.id=c.kismi_id JOIN islem i ON i.id=k.islem_id "
                     "WHERE i.hasta_id=? ORDER BY c.id", (hasta_id,)).fetchall()
    parca = [tuple(h) if h else None, [tuple(x) for x in isl], [x[0] for x in ko], [x[0] for x in ki]]
    io = [x[0] for x in con.execute("SELECT o.id FROM kalem_odeme o JOIN islem i ON i.id=o.islem_id WHERE i.hasta_id=? "
                                    "ORDER BY o.id", (hasta_id,))]
    ic = [x[0] for x in con.execute("SELECT c.id FROM kalem_odeme_iptal c JOIN kalem_odeme o ON o.id=c.kalem_odeme_id "
                                    "JOIN islem i ON i.id=o.islem_id WHERE i.hasta_id=? ORDER BY c.id", (hasta_id,))]
    if io or ic:  # 1.0.33 (ilaç ilaç ödemesi olmayan hesapta özet eskisiyle aynı kalır)
        parca += [io, ic]
    return sha256(json.dumps(parca))[:16]


def _plan_yeniden_dogrula(con, plan):
    """Kayıtlı talebi, kod beklenirken kayıtlarda değişiklik olmuş mu diye yeniden kontrol eder."""
    sonuc = _plan_coz_kayitli(con, plan)
    if plan.get("hesap_imza") and plan["hesap_imza"] != hesap_imzasi(con, sonuc[0]):
        raise ApiHata("Kod beklenirken bu hastanın hesabında ya da bilgisinde değişiklik oldu. "
                      "Hasta eski hâli onaylamış olur; ödeme ekranını kapatıp baştan başlayın.")
    eski = plan.get("ilac") or {}
    for x in ("kapanan", "acilan"):  # SMS'te yazan kapanma/açılma ile şimdiki hesap aynı olmalı
        if sorted(eski.get(x) or []) != sorted(sonuc[5][x]):
            raise ApiHata("Kod beklenirken bu hastanın hesabında değişiklik oldu. Ödeme ekranını kapatıp baştan başlayın.")
    return sonuc


def _plan_coz_kayitli(con, plan):
    return odeme_plani_coz(con, {
        "kalemler": [{"id": i, "tur": "tam"} for i in plan["tam"]] +
                    [{"id": int(i), "tur": "kismi", "tutar": tutar_bicim(k)} for i, k in plan["kismi"].items()],
        "geri_ac": plan["geri_ac"], "kismi_iptal": list(plan.get("kismi_iptal", {})),
        "geri_ac_zaman": plan.get("geri_ac_zaman", {str(i): None for i in plan["geri_ac"]}),
        "ilaclar": [{"id": k, "tur": "tam"} for k in (plan.get("ilac") or {}).get("tam", [])] +
                   [{"id": int(k), "tur": "kismi", "tutar": tutar_bicim(t)}
                    for k, t in ((plan.get("ilac") or {}).get("kismi") or {}).items()],
        "ilac_geri_al": (plan.get("ilac") or {}).get("geri_ac", [])})


@route("POST", r"/api/odeme_talep/(\d+)/tekrar")
def api_odeme_talep_tekrar(ctx, con, tid):
    gercek_sms_sart()
    pid = ctx["personel"]["id"]
    d = con.execute("SELECT * FROM odeme_talep WHERE id=?", (int(tid),)).fetchone()
    if not d or d["durum"] == "kullanildi":
        raise ApiHata("Bu ödeme zaten onaylanmış ya da bulunamadı.")
    _talep_yetki(ctx, json.loads(d["plan"]))
    if time.time() - d["gonderim_ts"] < CFG.getint("sms", "tekrar_gonderme_bekleme_saniye"):
        raise ApiHata("Yeni kod için biraz bekleyin.")
    if d["sms_sayisi"] >= CFG.getint("sms", "islem_basina_en_fazla_sms"):
        raise ApiHata("Bu ödeme için gönderilebilecek en fazla SMS sayısına ulaşıldı. Vazgeçip yeniden başlayın.")
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (d["hasta_id"],)).fetchone()
    plan = json.loads(d["plan"])
    _plan_yeniden_dogrula(con, plan)  # kayıtlar bu arada değişmiş mi
    yakin = _talep_yakini(con, d, plan)
    con.execute("UPDATE odeme_talep SET durum='gecersiz' WHERE hasta_id=? AND durum='aktif' AND id<>?", (d["hasta_id"], d["id"]))
    kod, tuz, t, ref, maskeli = _odeme_kodu_gonder(con, d["id"], hasta, plan, pid)
    con.execute("UPDATE odeme_talep SET kod_tuz=?, kod_hash=?, gonderim_ts=?, son_gecerlilik_ts=?, sms_sayisi=sms_sayisi+1,"
                " deneme=0, durum='aktif', saglayici_ref=?, mesaj=?, telefon=? WHERE id=?",
                (tuz, sha256(tuz + kod), t, t + CFG.getint("sms", "kod_suresi_dakika") * 60, ref, maskeli,
                 (yakin or plan.get("getiren") or hasta)["telefon"], d["id"]))
    denetime_yaz(con, pid, "ODEME_ONAY_KODU_GONDERILDI", None,
                 {"talep": d["id"], "hasta_id": d["hasta_id"], "tekrar": True,
                  "telefon": (yakin or plan.get("getiren") or hasta)["telefon"], "mesaj": maskeli, "saglayici_ref": ref})
    con.commit()
    r = {"talep_id": d["id"], "telefon": telefon_goster((yakin or plan.get("getiren") or hasta)["telefon"]), "mesaj": maskeli,
         "yakin": yakin_ozet(yakin) if yakin else None, "gelen": plan.get("getiren")}
    if test_modu():
        r["test_kodu"] = kod
    return r


@route("POST", r"/api/odeme_talep/(\d+)/onayla")
def api_odeme_talep_onayla(ctx, con, tid):
    pid = ctx["personel"]["id"]
    d = con.execute("SELECT * FROM odeme_talep WHERE id=?", (int(tid),)).fetchone()
    if not d or d["durum"] != "aktif" or time.time() > d["son_gecerlilik_ts"]:
        raise ApiHata("Geçerli bir kod yok. Kodu tekrar gönderin.")
    _talep_yetki(ctx, json.loads(d["plan"]))
    kod = re.sub(r"\D", "", str(ctx["veri"].get("kod") or ""))
    if not hmac.compare_digest(sha256(d["kod_tuz"] + kod), d["kod_hash"]):
        deneme = d["deneme"] + 1
        bitti = deneme >= CFG.getint("sms", "en_fazla_deneme")
        con.execute("UPDATE odeme_talep SET deneme=?, durum=? WHERE id=?", (deneme, "gecersiz" if bitti else "aktif", d["id"]))
        denetime_yaz(con, pid, "HATALI_KOD", None, {"amac": "odeme_onayi", "talep": d["id"], "deneme": deneme})
        con.commit()
        raise ApiHata("Kod hatalı." + (" Deneme hakkı bitti, kodu tekrar gönderin." if bitti else ""))
    plan = json.loads(d["plan"])
    kismiler = {int(i): k for i, k in plan["kismi"].items()}
    _plan_yeniden_dogrula(con, plan)  # kod beklerken kayıtlar değişmiş olabilir
    yakin = _talep_yakini(con, d, plan)
    ilac = plan.get("ilac") or {}
    ikismi = {int(k): v for k, v in (ilac.get("kismi") or {}).items()}
    adlar = ilac_adlari(con, set(ilac.get("tam", [])) | set(ilac.get("geri_ac", [])) | set(ikismi))
    zaman = simdi()
    notu = plan.get("not")
    con.execute("UPDATE odeme_talep SET durum='kullanildi', onay_zamani=? WHERE id=?", (zaman, d["id"]))
    ortak = {"talep": d["id"], "hasta_kodla_onayladi": True, "saglayici_ref": d["saglayici_ref"],
             **({"getiren": plan["getiren"]} if plan.get("getiren") else {}),
             **({"onaylayan": "yetkili_yakin", "yakin": yakin_ozet(yakin)} if yakin else {})}
    iptaller = {int(k): v for k, v in plan.get("kismi_iptal", {}).items()}
    for k, v_ in sorted(iptaller.items()):
        iid, tutar = v_[0], v_[1]
        x = con.execute("SELECT * FROM kismi_odeme WHERE id=?", (k,)).fetchone()
        con.execute("INSERT INTO kismi_iptal(kismi_id, zaman, personel_id, sebep, talep_id) VALUES(?,?,?,?,?)",
                    (k, zaman, pid, plan.get("sebep"), d["id"]))
        denetime_yaz(con, pid, "KISMI_ODEME_GERI_ALINDI", iid, {"kismi_id": k, "tutar": tutar, "onceki_zaman": x["zaman"],
                     "onceki_not": x["notu"], "sebep": plan.get("sebep"), **ortak})
    for kid in ilac.get("geri_ac", []):
        o = aktif_kalem_odeme(con, kid)
        con.execute("INSERT INTO kalem_odeme_iptal(kalem_odeme_id, zaman, personel_id, sebep, talep_id) VALUES(?,?,?,?,?)",
                    (o["id"], zaman, pid, plan.get("sebep"), d["id"]))
        denetime_yaz(con, pid, "ILAC_ODEMESI_GERI_ALINDI", o["islem_id"], {
            "kalem_id": kid, "ilac": adlar[kid][1], "kalem_odeme_id": o["id"], "onceki_zaman": o["zaman"],
            "sebep": plan.get("sebep"), **ortak})
    for i in plan["geri_ac"] + ilac.get("acilan", []):
        x = con.execute("SELECT * FROM islem WHERE id=?", (i,)).fetchone()
        if i in plan["geri_ac"]:
            # bu düşmeyle (aynı onayda) ödendi yazılan ilaçlar da geri açılır; daha önce ayrıca ödenenler ödenmiş kalır
            for o in kapatan_ilac_odemeleri(con, x):
                con.execute("INSERT INTO kalem_odeme_iptal(kalem_odeme_id, zaman, personel_id, sebep, talep_id) "
                            "VALUES(?,?,?,?,?)", (o["id"], zaman, pid, plan.get("sebep"), d["id"]))
                denetime_yaz(con, pid, "ILAC_ODEMESI_GERI_ALINDI", i, {
                    "kalem_id": o["kalem_id"], "kalem_odeme_id": o["id"], "onceki_zaman": o["zaman"],
                    "kayit_geri_acildigi_icin": True, "sebep": plan.get("sebep"), **ortak})
        con.execute("UPDATE islem SET odeme_zamani=NULL, odeme_personel_id=NULL, odeme_notu=NULL WHERE id=?", (i,))
        denetime_yaz(con, pid, "BORCTAN_DUSME_GERI_ALINDI", i, {"onceki_odeme_zamani": x["odeme_zamani"],
                     "onceki_odeme_notu": x["odeme_notu"], "sebep": plan.get("sebep"), "duzeltme": True,
                     **({"ilac_odemesi_geri_alindigi_icin": True} if i not in plan["geri_ac"] else {}), **ortak})
    for i in plan["tam"]:
        con.execute("UPDATE islem SET odeme_zamani=?, odeme_personel_id=?, odeme_notu=? WHERE id=?", (zaman, pid, notu, i))
        denetime_yaz(con, pid, "BORCTAN_DUSULDU", i, {"zaman": zaman, "not": notu, **ortak})
    for kid in ilac.get("tam", []):
        iid = adlar[kid][0]
        oid = con.execute("INSERT INTO kalem_odeme(kalem_id, islem_id, zaman, personel_id, notu, talep_id) VALUES(?,?,?,?,?,?)",
                          (kid, iid, zaman, pid, notu, d["id"])).lastrowid
        denetime_yaz(con, pid, "ILAC_ODENDI", iid, {"kalem_id": kid, "ilac": adlar[kid][1], "kalem_odeme_id": oid,
                                                     "zaman": zaman, "not": notu, **ortak})
    for i in ilac.get("kapanan", []):
        con.execute("UPDATE islem SET odeme_zamani=?, odeme_personel_id=?, odeme_notu=? WHERE id=?", (zaman, pid, notu, i))
        denetime_yaz(con, pid, "BORCTAN_DUSULDU", i, {"zaman": zaman, "not": notu, "butun_ilaclari_odendi": True, **ortak})
    for i, k in sorted(kismiler.items()):
        t = tutar_bicim(k)
        con.execute("INSERT INTO kismi_odeme(islem_id, zaman, personel_id, notu, tutar) VALUES(?,?,?,?,?)", (i, zaman, pid, notu, t))
        denetime_yaz(con, pid, "KISMI_ODEME", i, {"zaman": zaman, "tutar": t, "not": notu, **ortak})
    for kid, k in sorted(ikismi.items()):
        t, iid = tutar_bicim(k), adlar[kid][0]
        con.execute("INSERT INTO kismi_odeme(islem_id, zaman, personel_id, notu, tutar, kalem_id) VALUES(?,?,?,?,?,?)",
                    (iid, zaman, pid, notu, t, kid))
        denetime_yaz(con, pid, "KISMI_ODEME", iid, {"zaman": zaman, "tutar": t, "not": notu, "kalem_id": kid,
                                                    "ilac": adlar[kid][1], **ortak})
    denetime_yaz(con, pid, "ODEME_HASTA_ONAYLADI", None, {"talep": d["id"], "hasta_id": d["hasta_id"], "plan": plan,
                                                          "mesaj": d["mesaj"], "telefon": d["telefon"],
                                                          "onaylayan": "hasta_yerine_gelen" if plan.get("getiren") else
                                                          "yetkili_yakin" if yakin else "hasta"})
    # bu kayıtlar için bekleyen eski geri alma kodları artık geçersiz (başka bir düşmeyi geri almasın)
    for i in plan["tam"] + plan["geri_ac"] + ilac.get("kapanan", []) + ilac.get("acilan", []):
        con.execute("UPDATE geri_alma_kod SET durum='gecersiz' WHERE islem_id=? AND durum='aktif'", (i,))
    con.commit()
    tum_kismi = list(kismiler.values()) + list(ikismi.values())
    bilgi = None
    gt = plan.get("getiren")
    if gt or (yakin and yakin_hastaya_bilgi_acik()):
        x = {"id": None, "hasta_id": d["hasta_id"]}
        bilgi = bilgi_sms(con, pid, x, odeme_bilgi_metni(plan, yakin),
                          {"amac": "baska_kisi_islemi_bilgisi" if gt else "yakin_islemi_bilgisi", "talep": d["id"]})
    return {"ok": True, "bilgi_sms": bilgi, "yakin": yakin_ozet(yakin) if yakin else None, "gelen": gt, "tam": len(plan["tam"]), "kismi": len(kismiler), "geri_ac": len(plan["geri_ac"]),
            "kismi_iptal": len(iptaller), "ilac_tam": len(ilac.get("tam", [])), "ilac_kismi": len(ikismi),
            "ilac_geri_ac": len(ilac.get("geri_ac", [])), "kapanan": len(ilac.get("kapanan", [])),
            "acilan": len(ilac.get("acilan", [])),
            "toplam": tutar_bicim(sum(tum_kismi)) if tum_kismi else ""}


@route("POST", r"/api/islem/(\d+)/odeme_geri_al", yonetici=True)
def api_odeme_geri(ctx, con, iid):
    gercek_sms_sart()
    # Geri alma hemen yapılmaz: hastaya SMS kodu gider, hasta kodu söyleyince geri alınır.
    pid = ctx["personel"]["id"]
    islem = con.execute("SELECT * FROM islem WHERE id=?", (int(iid),)).fetchone()
    if not islem or not islem["odeme_zamani"]:
        raise ApiHata("Bu veresiye borçtan düşülmemiş.")
    sebep = (ctx["veri"].get("sebep") or "").strip()
    if not sebep:
        raise ApiHata("Geri alma sebebini yazın.")
    son = con.execute("SELECT MAX(gonderim_ts), COUNT(*) FROM geri_alma_kod WHERE islem_id=? AND gonderim>=?",
                      (islem["id"], islem["odeme_zamani"])).fetchone()
    if son[0] and time.time() - son[0] < CFG.getint("sms", "tekrar_gonderme_bekleme_saniye"):
        raise ApiHata("Yeni kod için biraz bekleyin.")
    if son[1] >= CFG.getint("sms", "islem_basina_en_fazla_sms"):
        raise ApiHata("Bu geri alma için gönderilebilecek en fazla SMS sayısına ulaşıldı.")
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (islem["hasta_id"],)).fetchone()
    con.execute("UPDATE geri_alma_kod SET durum='gecersiz' WHERE islem_id=? AND durum='aktif'", (islem["id"],))
    kod = f"{secrets.randbelow(1_000_000):06d}"
    tuz = secrets.token_hex(16)
    mesaj = (f"{CFG.get('genel', 'eczane_adi')} veresiye no {islem['id']}: odendi olarak kaydedilen bu borcunuz "
             f"tekrar ACIK BORC yapilmak isteniyor. Kabul ediyorsaniz kodu eczane personeline soyleyin: {kod} . "
             f"Kabul etmiyorsaniz kodu soylemeyin, borcunuz odenmis olarak kalir.")
    sms_sinir(hasta["telefon"])
    ok, ref, ham = sms_gonder(hasta["telefon"], mesaj)
    if not ok:
        denetime_yaz(con, pid, "SMS_GONDERILEMEDI", islem["id"], {"amac": "borctan_dusme_geri_alma", "yanit": ham[:300]})
        con.commit()
        raise ApiHata("SMS gönderilemedi. " + sms_hata(ham), 502)
    t = time.time()
    con.execute("INSERT INTO geri_alma_kod(islem_id, sebep, telefon, mesaj, kod_tuz, kod_hash, gonderim, gonderim_ts,"
                " son_gecerlilik_ts, personel_id, saglayici, saglayici_ref, hedef_odeme_zamani) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (islem["id"], sebep, hasta["telefon"], mesaj.replace(kod, "******"), tuz, sha256(tuz + kod), simdi(), t,
                 t + CFG.getint("sms", "kod_suresi_dakika") * 60, pid, CFG.get("sms", "saglayici"), ref,
                 islem["odeme_zamani"]))
    denetime_yaz(con, pid, "GERI_ALMA_KODU_GONDERILDI", islem["id"],
                 {"telefon": hasta["telefon"], "sebep": sebep, "saglayici_ref": ref})
    con.commit()
    r = {"gonderildi": True, "telefon": telefon_goster(hasta["telefon"])}
    if test_modu():
        r["test_kodu"] = kod
    return r


@route("POST", r"/api/islem/(\d+)/odeme_geri_al_onayla", yonetici=True)
def api_odeme_geri_onayla(ctx, con, iid):
    pid = ctx["personel"]["id"]
    islem = con.execute("SELECT * FROM islem WHERE id=?", (int(iid),)).fetchone()
    if not islem or not islem["odeme_zamani"]:
        raise ApiHata("Bu veresiye borçtan düşülmemiş.")
    d = con.execute("SELECT * FROM geri_alma_kod WHERE islem_id=? AND durum='aktif' ORDER BY id DESC LIMIT 1",
                    (islem["id"],)).fetchone()
    if not d or time.time() > d["son_gecerlilik_ts"] or d["hedef_odeme_zamani"] != islem["odeme_zamani"]:
        raise ApiHata("Geçerli bir kod yok. Hastaya yeniden kod gönderin.")
    kod = re.sub(r"\D", "", str(ctx["veri"].get("kod") or ""))
    if not hmac.compare_digest(sha256(d["kod_tuz"] + kod), d["kod_hash"]):
        deneme = d["deneme"] + 1
        bitti = deneme >= CFG.getint("sms", "en_fazla_deneme")
        con.execute("UPDATE geri_alma_kod SET deneme=?, durum=? WHERE id=?", (deneme, "gecersiz" if bitti else "aktif", d["id"]))
        denetime_yaz(con, pid, "HATALI_KOD", islem["id"], {"amac": "borctan_dusme_geri_alma", "deneme": deneme})
        con.commit()
        raise ApiHata("Kod hatalı." + (" Deneme hakkı bitti, yeni kod gönderin." if bitti else ""))
    con.execute("UPDATE geri_alma_kod SET durum='kullanildi' WHERE id=?", (d["id"],))
    zaman = simdi()
    # bu düşmeyle (aynı onayda) ödendi yazılan ilaçlar da geri açılır; daha önce ayrıca ödenenler ödenmiş kalır
    for o in kapatan_ilac_odemeleri(con, islem):
        con.execute("INSERT INTO kalem_odeme_iptal(kalem_odeme_id, zaman, personel_id, sebep, geri_alma_id) VALUES(?,?,?,?,?)",
                    (o["id"], zaman, pid, d["sebep"], d["id"]))
        denetime_yaz(con, pid, "ILAC_ODEMESI_GERI_ALINDI", islem["id"], {
            "kalem_id": o["kalem_id"], "kalem_odeme_id": o["id"], "onceki_zaman": o["zaman"], "kayit_geri_acildigi_icin": True,
            "sebep": d["sebep"], "hasta_kodla_onayladi": True, "saglayici_ref": d["saglayici_ref"]})
    con.execute("UPDATE islem SET odeme_zamani=NULL, odeme_personel_id=NULL, odeme_notu=NULL WHERE id=?", (islem["id"],))
    # bu hastanın bekleyen ödeme talepleri eski duruma göre hazırlanmıştı: geçersiz
    con.execute("UPDATE odeme_talep SET durum='gecersiz' WHERE hasta_id=? AND durum='aktif'", (islem["hasta_id"],))
    denetime_yaz(con, pid, "BORCTAN_DUSME_GERI_ALINDI", islem["id"], {
        "onceki_odeme_zamani": islem["odeme_zamani"], "sebep": d["sebep"], "hasta_kodla_onayladi": True,
        "saglayici_ref": d["saglayici_ref"]})
    con.commit()
    return {"ok": True}


@route("GET", "/api/islemler")
def api_islemler(ctx, con):
    q = (ctx["q"].get("q") or "").strip()
    durum = ctx["q"].get("durum") or "acik"
    kosul, par = [], []
    if durum == "acik":
        kosul.append("i.durum='onaylandi' AND i.odeme_zamani IS NULL")
    elif durum == "odendi":
        kosul.append("i.durum='onaylandi' AND i.odeme_zamani IS NOT NULL")
    elif durum == "kismi":
        kosul.append("i.durum='onaylandi' AND i.odeme_zamani IS NULL AND EXISTS (SELECT 1 FROM kismi_odeme k WHERE k.islem_id=i.id"
                     " AND NOT EXISTS (SELECT 1 FROM kismi_iptal ki WHERE ki.kismi_id=k.id))")
    elif durum in ("bekliyor", "iptal"):
        kosul.append("i.durum=?")
        par.append(durum)
    # tarih aralığı (YYYY-AA-GG); tarihler yerel saatle kaydedildiği için ilk 10 karakter yerel gündür
    alan = {"alim": "i.olusturma", "onay": "i.onay_zamani", "odeme": "i.odeme_zamani"}.get(ctx["q"].get("tarih_turu"), "i.olusturma")
    for anahtar, isaret in (("bas", ">="), ("bit", "<=")):
        t = (ctx["q"].get(anahtar) or "").strip()
        if t:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
                raise ApiHata("Tarih geçersiz.")
            kosul.append(f"{alan} IS NOT NULL AND substr({alan},1,10) {isaret} ?")
            par.append(t)
    if ctx["q"].get("hasta_id"):
        kosul.append("i.hasta_id=?")
        par.append(int(ctx["q"]["hasta_id"]))
    if q:
        rakam = re.sub(r"\D", "", q).lstrip("0")
        kosul.append("(ara(h.ad_soyad) LIKE ? OR (?<>'' AND h.telefon LIKE ?) OR CAST(i.id AS TEXT)=? OR EXISTS("
                     "SELECT 1 FROM islem_kalem k WHERE k.islem_id=i.id AND (ara(k.ilac_adi) LIKE ? OR k.barkod=? OR k.seri_no=?)))")
        par += [f"%{ara_bicim(q)}%", rakam, f"%{rakam}%", q, f"%{ara_bicim(q)}%", q, q]
    sql = ISLEM_SORGU + (" WHERE " + " AND ".join(kosul) if kosul else "") + " ORDER BY i.id DESC LIMIT 300"
    return [maskele(ctx, islem_ozet(con, r)) for r in con.execute(sql, par)]


@route("GET", r"/api/islem/(\d+)")
def api_islem_detay(ctx, con, iid):
    d = islem_ozet(con, islem_getir(con, int(iid)))
    d["sms"] = [{k: r[k] for k in ("id", "telefon", "mesaj", "gonderim", "deneme", "durum", "saglayici", "saglayici_ref",
                                   "teslim_durumu", "teslim_zamani")}
                for r in con.execute("SELECT * FROM otp WHERE islem_id=? ORDER BY id", (int(iid),))]
    d["denetim"] = [dict(r) for r in con.execute(
        "SELECT d.*, p.ad AS personel_adi FROM denetim d LEFT JOIN personel p ON p.id=d.personel_id "
        "WHERE d.islem_id=? ORDER BY d.id", (int(iid),))]
    eski = [dict(r, ithal=True) for r in con.execute(
        "SELECT id, zaman, olay, personel_adi, hash, eski_id FROM ithal_denetim WHERE id IN (SELECT MIN(id) FROM ithal_denetim "
        "WHERE islem_id=? GROUP BY hash) ORDER BY id", (int(iid),))]  # aynı kaynak iki kez aktarıldıysa olay bir kez
    d["denetim"] = eski + d["denetim"]
    if ctx.get("personel") is not None and not ctx["personel"]["yonetici"]:
        for x in d["denetim"]:
            x.pop("veri", None)  # ham veri T.C. gibi kişisel bilgi içerebilir
    if d.get("ithal_id"):
        r = con.execute("SELECT * FROM ithal WHERE id=?", (d["ithal_id"],)).fetchone()
        d["ithal"] = {"zaman": r["zaman"], "kaynak": r["kaynak"], "zincir_saglam": bool(r["kaynak_zincir_saglam"]),
                      "son_hash": r["kaynak_son_hash"]} if r else None
    return maskele(ctx, d)


@route("GET", "/api/denetim/dogrula")
def api_dogrula(ctx, con):
    return dict(denetimi_dogrula(con), anlam=anlamsal_kontrol(con))


@route("GET", "/api/denetim", yonetici=True)
def api_denetim(ctx, con):
    sonuc = []
    for r in con.execute(
            "SELECT d.*, p.ad AS personel_adi, i.notlar AS islem_notu FROM denetim d "
            "LEFT JOIN personel p ON p.id=d.personel_id LEFT JOIN islem i ON i.id=d.islem_id "
            "ORDER BY d.id DESC LIMIT 300"):
        d = dict(r)
        try:
            v = json.loads(d["veri"])
        except ValueError:
            v = {}
        notlar = []
        if d["olay"] == "VERESIYE_ACILDI" and d.pop("islem_notu", None):
            notlar.append(r["islem_notu"])
        d.pop("islem_notu", None)
        if isinstance(v, dict) and v.get("tutar"):
            notlar.append("Tutar: " + str(v["tutar"]))
        for anahtar in ("not", "sebep"):
            if isinstance(v, dict) and v.get(anahtar):
                notlar.append(str(v[anahtar]))
        d["not"] = " · ".join(notlar)
        sonuc.append(d)
    return sonuc


@route("GET", "/api/personel", yonetici=True)
def api_personel_liste(ctx, con):
    return [dict(r) for r in con.execute("SELECT id, ad, yonetici, aktif, olusturma FROM personel ORDER BY ad")]


@route("POST", "/api/personel", yonetici=True)
def api_personel_ekle(ctx, con):
    pid = _personel_ekle(con, ctx["veri"], bool(ctx["veri"].get("yonetici")), ctx["personel"]["id"])
    return {"id": pid}


@route("POST", r"/api/personel/(\d+)/aktif", yonetici=True)
def api_personel_aktif(ctx, con, hid):
    hid = int(hid)
    aktif = 1 if ctx["veri"].get("aktif") else 0
    if hid == ctx["personel"]["id"] and not aktif:
        raise ApiHata("Kendinizi pasif yapamazsınız.")
    p = con.execute("SELECT * FROM personel WHERE id=?", (hid,)).fetchone()
    if not p:
        raise ApiHata("Personel bulunamadı.", 404)
    if aktif and p["pin_hash"] == "aktarildi-giris-yok":
        raise ApiHata("Bu personel başka dosyadan aktarıldı ve şifresi yok. Önce \"Şifre sıfırla\" ile yeni şifre verin.")
    con.execute("UPDATE personel SET aktif=? WHERE id=?", (aktif, hid))
    denetime_yaz(con, ctx["personel"]["id"], "PERSONEL_AKTIF" if aktif else "PERSONEL_PASIF", None, {"personel_id": hid})
    con.commit()
    oturumlari_kapat(hid)
    return {"ok": True}


@route("GET", "/api/eposta", yonetici=True)
def api_eposta(ctx, con):
    e = CFG["eposta"]
    return {"adres": e.get("adres", ""), "alici": e.get("alici", ""), "saat": e.get("saat", "19"),
            "sifre_var": bool(e.get("uygulama_sifresi", "").strip()), "son": EPOSTA["son"], "hata": EPOSTA["hata"],
            "deneme": DENEME}


@route("POST", "/api/eposta", yonetici=True)
def api_eposta_kaydet(ctx, con):
    if DENEME:
        raise ApiHata("Deneme ortamında e-posta ayarı yapılmaz.")
    v = ctx["veri"]
    adres = (v.get("adres") or "").strip()
    alici = (v.get("alici") or "").strip()
    for a in (adres, alici):
        if a and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", a):
            raise ApiHata("E-posta adresi geçersiz: " + a)
    try:
        saat = int(v.get("saat") or 19)
        assert 0 <= saat <= 23
    except (ValueError, AssertionError):
        raise ApiHata("Saat 0 ile 23 arasında olmalı.")
    sifre = re.sub(r"\s", "", v.get("sifre") or "")
    if adres and not sifre and not CFG.get("eposta", "uygulama_sifresi", fallback="").strip():
        raise ApiHata("Uygulama şifresini yazın.")
    if not adres:
        sifre = ""
    for k, d in (("adres", adres), ("alici", alici), ("saat", str(saat))):
        _ayar_yaz("eposta", k, d)
    if sifre or not adres:
        _ayar_yaz("eposta", "uygulama_sifresi", sifre)
    denetime_yaz(con, ctx["personel"]["id"], "EPOSTA_AYARLANDI", None, {"adres": adres, "alici": alici, "saat": saat})
    con.commit()
    if not adres:
        return {"ok": True, "kapali": True}
    return {"ok": True}


@route("POST", "/api/eposta/gonder", yonetici=True, kilitsiz=True)
def api_eposta_gonder(ctx, con):
    if not eposta_ayarli():
        raise ApiHata("E-posta ayarlı değil.")
    pid, token = ctx["personel"]["id"], ctx["token"]

    def yetki():  # kilit beklenirken oturum kapanmış ya da yetki alınmış olabilir
        c = baglan()
        try:
            p = c.execute("SELECT 1 FROM personel WHERE id=? AND aktif=1 AND yonetici=1", (pid,)).fetchone()
        finally:
            c.close()
        if not p or token not in SESSIONS:
            raise ApiHata("Oturum kapalı, tekrar giriş yapın.", 401)
    return {"ok": True, "alici": gunluk_ozet_gonder(pid, yetki=yetki)}


@route("GET", "/api/sms_ayar", yonetici=True)
def api_sms_ayar(ctx, con):
    k = CFG["netgsm"] if CFG.has_section("netgsm") else {}
    return {"saglayici": CFG.get("sms", "saglayici"), "kullanici_kodu": (k.get("kullanici_kodu") or "").strip(),
            "baslik": (k.get("baslik") or "").strip(), "sifre_var": bool((k.get("sifre") or "").strip()), "deneme": DENEME,
            "yakin_bilgi": yakin_hastaya_bilgi_acik()}


@route("POST", "/api/sms_ayar", yonetici=True)
def api_sms_ayar_kaydet(ctx, con):
    """Netgsm bilgilerini kaydeder ve SMS modunu netgsm yapar. Şifre ekrana hiç geri gönderilmez."""
    if DENEME:
        raise ApiHata("Deneme ortamında SMS ayarı yapılmaz (orada SMS hiç gitmez). Önce Deneme'den çıkın.")
    v = ctx["veri"]
    kod = re.sub(r"\s", "", str(v.get("kullanici_kodu") or ""))
    baslik = str(v.get("baslik") or "").strip()
    sifre = str(v.get("sifre") or "").strip()
    if not re.fullmatch(r"[0-9A-Za-z_.-]{4,40}", kod):
        raise ApiHata("Kullanıcı kodunu Netgsm'deki gibi yazın (genelde Netgsm'e giriş yaptığınız 850'li numara).")
    if not baslik or len(baslik) > 11:
        raise ApiHata("SMS başlığını Netgsm'deki gibi yazın (en fazla 11 karakter).")
    if not sifre and not CFG.get("netgsm", "sifre", fallback="").strip():
        raise ApiHata("Netgsm şifresini (API şifresi) yazın.")
    _ayar_yaz("netgsm", "kullanici_kodu", kod)
    _ayar_yaz("netgsm", "baslik", baslik)
    if sifre:
        _ayar_yaz("netgsm", "sifre", sifre)
    _ayar_yaz("sms", "saglayici", "netgsm")
    denetime_yaz(con, ctx["personel"]["id"], "SMS_AYARLANDI", None, {"saglayici": "netgsm", "kullanici_kodu": kod,
                                                                     "baslik": baslik, "sifre_degisti": bool(sifre)})
    con.commit()
    return {"ok": True}


@route("POST", "/api/sms_test", yonetici=True)
def api_sms_test(ctx, con):
    tel = telefon_duzelt(ctx["veri"].get("telefon"))
    ok, ref, ham = sms_gonder(tel, f"{CFG.get('genel', 'eczane_adi')}: Veresiye programi SMS deneme mesaji.")
    denetime_yaz(con, ctx["personel"]["id"], "SMS_TEST", None, {"telefon": tel, "basarili": ok, "ref": ref})
    con.commit()
    return {"basarili": ok, "ref": ref, "yanit": ham[:500]}


# ----------------------------------------------------------------- ispat belgesi (yazdırılabilir)
def esc(s):
    return ("" if s is None else str(s)).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def dokum_html(con, hid, bas="", bit="", yonetici=True):
    """Hastanın genel hesap dökümü: özet + bütün veresiyeler tek tabloda. Veresiye tutarı yoktur,
    sadece kısmi ödemelerde ödenen tutar toplanır."""
    h = con.execute("SELECT * FROM hasta WHERE id=?", (hid,)).fetchone()
    if not h:
        return "<p>Hasta bulunamadı.</p>"
    bas = bas if re.fullmatch(r"\d{4}-\d{2}-\d{2}", bas or "") else ""
    bit = bit if re.fullmatch(r"\d{4}-\d{2}-\d{2}", bit or "") else ""
    kosul, par = ["i.hasta_id=?"], [hid]
    if bas:
        kosul.append("substr(i.olusturma,1,10) >= ?"); par.append(bas)
    if bit:
        kosul.append("substr(i.olusturma,1,10) <= ?"); par.append(bit)
    liste = [islem_ozet(con, r) for r in con.execute(ISLEM_SORGU + " WHERE " + " AND ".join(kosul) + " ORDER BY i.olusturma", par)]
    disarida_acik = 0
    if bas or bit:
        icerde = {x["id"] for x in liste}
        disarida_acik = sum(1 for r in con.execute("SELECT id FROM islem WHERE hasta_id=? AND durum='onaylandi' AND odeme_zamani IS NULL", (hid,))
                            if r["id"] not in icerde)
    onayli = [x for x in liste if x["durum"] == "onaylandi"]
    kanitsiz = sum(1 for x in onayli if x["kanit"] in ("test", "yok"))
    kapali = [x for x in onayli if x["odeme_zamani"]]
    acik = [x for x in onayli if not x["odeme_zamani"]]
    aktif_kismi = lambda x: [k for k in x["kismi_odemeler"] if not k.get("iptal_zamani")]
    kismili_acik = [x for x in acik if aktif_kismi(x)]
    kismi_kurus = 0
    kismi_adet = 0
    for x in onayli:
        for k in aktif_kismi(x):
            kismi_adet += 1
            try:
                kismi_kurus += tutar_kurus(k["tutar"]) if k["tutar"] else 0
            except ApiHata:
                pass
    tarihler = [x["olusturma"] for x in onayli]
    gun = lambda iso: gun_g(iso) if iso else "-"
    ozet = f"""<table class="k">
<tr><td>Toplam veresiye (onaylı)</td><td><b>{len(onayli)}</b>{f" <span class='no'>(bunların {kanitsiz} tanesinde gerçek SMS onay kanıtı yok)</span>" if kanitsiz else ""}</td></tr>
<tr><td>Tamamen ödenip kapanan</td><td><b class="ok">{len(kapali)}</b></td></tr>
<tr><td>Açık borç</td><td><b class="no">{len(acik)}</b>{f" (bunların {len(kismili_acik)} tanesinde kısmi ödeme var)" if kismili_acik else ""}</td></tr>
<tr><td>Alınan kısmi ödemeler</td><td>{kismi_adet} kez, toplam <b>{tutar_bicim(kismi_kurus) if kismi_adet else "0 TL"}</b></td></tr>
<tr><td>İlk / son veresiye</td><td>{gun(min(tarihler)) if tarihler else "-"} &middot; {gun(max(tarihler)) if tarihler else "-"}</td></tr>
{f"<tr><td>Onay bekleyen / iptal</td><td>{sum(1 for x in liste if x['durum']=='bekliyor')} / {sum(1 for x in liste if x['durum']=='iptal')}</td></tr>" if len(liste) != len(onayli) else ""}
</table>"""
    def durum(x):
        return durum_(x) + (" <span class='no'>(SMS kanıtı yok)</span>" if x["kanit"] in ("test", "yok") else "")
    def durum_(x):
        if x["durum"] == "iptal":
            return "<span class='no'>İptal</span>"
        if x["durum"] == "bekliyor":
            return "Onay bekliyor"
        if x.get("teslim_alan"):
            return (("<b class='ok'>Ödendi</b>" if x["odeme_zamani"] else "<b class='no'>Açık</b>")
                    + f" <span class='no'>(hasta onayı yok, teslim alan: {esc(x['teslim_alan']['ad'])})</span>")
        if x["odeme_zamani"]:
            return "<b class='ok'>Ödendi</b>"
        return ("<b class='no'>Açık</b>" + (" (kısmi ödemeli)" if aktif_kismi(x) else "")
                + (f" ({x['odenen_ilac']}/{len(x['kalemler'])} ilaç ödendi)" if x.get("odenen_ilac") else ""))
    def kismi(x):
        return "<br>".join(f"{gun(k['zaman'])}: {esc(k['tutar'] or '-')}" + (f" ({esc(k['ilac_adi'])})" if k.get("ilac_adi") else "")
                           + (" <s>geri alındı</s>" if k.get("iptal_zamani") else "") for k in x["kismi_odemeler"]) or ""
    def ilaclar(x):
        kutu = sum(int(k["adet"] or 1) for k in x["kalemler"])
        ust = (f"<b>Toplam {kutu} kutu</b><br>" if len(x["kalemler"]) > 1 else "")
        return ust + "<br>".join(f"{i + 1}. " + esc(k["ilac_adi"]) + (f" ×{esc(k['adet'])}" if k["adet"] != 1 else "")
                           + (f" <span class='ok'>(ödendi {gun(k['odeme_zamani'])})</span>"
                              if k.get("odeme_zamani") and not x["odeme_zamani"] else "") for i, k in enumerate(x["kalemler"]))
    satirlar = "".join(
        f"<tr class='{'kapali' if x['odeme_zamani'] else ''}'><td>{x['id']}</td><td>{gun(x['olusturma'])}</td>"
        f"<td>{ilaclar(x)}</td>"
        f"<td>{durum(x)}</td><td>{gun(x['odeme_zamani']) if x['odeme_zamani'] else ''}</td><td>{kismi(x)}</td></tr>"
        for x in liste) or "<tr><td colspan='6'>Bu aralıkta kayıt yok.</td></tr>"
    aralik = (f"{gun_g(bas + 'T00:00:00') if bas else 'başlangıç'} – {gun_g(bit + 'T00:00:00') if bit else 'bugün'}"
              if bas or bit else "Bütün kayıtlar")
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><title>Hesap dökümü · {esc(h['ad_soyad'])}</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;max-width:900px;margin:24px auto;padding:0 16px;color:#111;font-size:14px}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:15px;margin:22px 0 6px;border-bottom:1px solid #999}}
table{{border-collapse:collapse;width:100%}} td,th{{border:1px solid #bbb;padding:5px 7px;text-align:left;vertical-align:top}}
th{{background:#eee}} .ok{{color:#065f2c}} .no{{color:#9a1b1b}} tr.kapali td{{color:#555}}
.k td:first-child{{width:240px;font-weight:600;background:#f6f6f6}} .np{{margin:10px 0}}
@media print{{.np,button{{display:none}}}}</style></head><body>
<div style="float:right" class="np"><button onclick="history.length>1?history.back():location.href='/'" style="padding:8px 14px">&larr; Programa dön</button>
<button onclick="print()" style="padding:8px 14px">Yazdır / PDF</button></div>
<h1>{esc(CFG.get('genel','eczane_adi'))}</h1><div>Hasta hesap dökümü &middot; Döküm tarihi: {gun_g(simdi())}</div>
<h2>{esc(h['ad_soyad'])} &middot; {telefon_goster(h['telefon'])}{f" &middot; T.C. {esc(h['tc_kimlik'] if yonetici else tc_maske(h['tc_kimlik']))}" if h['tc_kimlik'] else ""}</h2>
<form class="np" method="get" onsubmit="event.preventDefault();location.replace('/dokum/{hid}?bas='+this.bas.value+'&bit='+this.bit.value)">
Tarih aralığı (alım tarihine göre): <input type="date" name="bas" value="{bas}"> – <input type="date" name="bit" value="{bit}">
<button>Göster</button></form>
<div class="np">Hızlı seçim: <button type="button" onclick="ay(1)">Son 1 ay</button> <button type="button" onclick="ay(3)">Son 3 ay</button>
<button type="button" onclick="ay(6)">Son 6 ay</button> <button type="button" onclick="ay(12)">Son 1 yıl</button>
<button type="button" onclick="location.replace('/dokum/{hid}')">Bütün kayıtlar</button></div>
<script>function g(d){{return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0')}}
function ay(n){{const d=new Date();d.setMonth(d.getMonth()-n);location.replace('/dokum/{hid}?bas='+g(d)+'&bit='+g(new Date()))}}</script>
<p><b>{aralik}</b></p>
{f"<p class='no'><b>Dikkat:</b> Bu tarih aralığının dışında bu hastanın <b>{disarida_acik}</b> açık (ödenmemiş) veresiyesi daha var. Hepsini görmek için &quot;Bütün kayıtlar&quot;a basın.</p>" if disarida_acik else ""}
<h2>Özet</h2>{ozet}
<h2>Veresiyeler</h2>
<table><tr><th>No</th><th>Alım tarihi</th><th>İlaçlar</th><th>Durum</th><th>Borçtan düşülme</th><th>Kısmi ödemeler</th></tr>{satirlar}</table>
<p style="font-size:12px;color:#444;margin-top:18px">Programda ilaç tutarları tutulmaz; sadece kısmi ödemelerde ödenen tutar yazılır.
Her kaydın ayrıntılı ve kanıt niteliğindeki belgesi için programda kaydın "Belge / yazdır" düğmesini kullanın.</p>
</body></html>"""


def tarih_g(iso):
    if not iso:
        return "-"
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M:%S")
    except (TypeError, ValueError):
        return esc(iso)


OLAY_ADI = {
    "VERESIYE_ACILDI": "Veresiye kaydı açıldı", "SMS_KODU_GONDERILDI": "Onay kodu SMS ile gönderildi",
    "SMS_GONDERILEMEDI": "SMS gönderilemedi", "HATALI_KOD": "Hatalı kod girildi",
    "KOD_SURESI_DOLDU": "Kodun süresi doldu", "HASTA_KOD_ILE_ONAYLADI": "Hasta SMS koduyla onayladı",
    "ISLEM_IPTAL": "İşlem iptal edildi", "BORCTAN_DUSULDU": "Borçtan düşüldü",
    "BORCTAN_DUSME_GERI_ALINDI": "Borçtan düşme geri alındı (hasta kodla onayladı)",
    "BILGI_SMS_GONDERILDI": "Hastaya bilgi SMS'i gönderildi",
    "ODEME_ONAY_KODU_GONDERILDI": "Ödeme için hastaya onay kodu gönderildi",
    "ODEME_HASTA_ONAYLADI": "Hasta ödemeyi kodla onayladı",
    "KISMI_ODEME_GERI_ALINDI": "Kısmi ödeme geri alındı (hasta kodla onayladı)",
    "YAKIN_YETKI_KODU_GONDERILDI": "Yakın yetkisi için hastaya kod gönderildi",
    "YAKIN_YETKILENDIRILDI": "Hasta, yakınına kodla yetki verdi", "YAKIN_YETKISI_KALDIRILDI": "Yakının yetkisi kaldırıldı",
    "ILAC_ODENDI": "İlaç ödendi (hasta kodla onayladı)", "ILAC_ODEMESI_GERI_ALINDI": "İlaç ödemesi geri alındı (hasta kodla onayladı)",
    "YEDEKTEN_GERI_YUKLENDI": "Kayıtlar yedekten geri yüklendi", "EK_YEDEK_KLASORU": "İkinci yedek klasörü ayarlandı",
    "DENEME_KAYDI": "DENEME KAYDI (gerçek değil)", "DENEME_ORTAMI_KURULDU": "Deneme ortamı kuruldu",
    "DENEME_ORTAMINA_GECILDI": "Deneme ortamına geçildi",
    "GERI_ALMA_KODU_GONDERILDI": "Borçtan düşmeyi geri almak için hastaya kod gönderildi", "SMS_TESLIM_RAPORU": "SMS firmasından teslim raporu alındı",
    "SAAT_GERIYE_ALINMIS": "UYARI: Bilgisayar saati geriye alınmış", "ESKI_KAYITLAR_ALINDI": "Eski kayıtlar içeri alındı",
    "GUNCELLEME": "Program güncellendi", "KAYIT_BIRLESTIRILDI": "Başka kayıt dosyası eklendi",
    "HASTA_DUZELTILDI": "Hasta bilgisi düzeltildi", "KISMI_ODEME": "Kısmi ödeme yapıldı", "HASTA_SILINDI": "Hasta silindi",
    "HASTA_PASIF": "Hasta pasife alındı", "HASTA_AKTIF": "Hasta aktif yapıldı", "SURUM_GERI_ALINDI": "Önceki sürüme dönüldü",
    "GUNLUK_OZET_GONDERILDI": "Günlük kayıt özeti e-postayla gönderildi", "EPOSTA_AYARLANDI": "E-posta ayarı değişti",
    "ILAC_ADI_DEGISTI": "İlaç adı değiştirildi", "ILAC_EKLENDI": "Yeni ilaç barkodu kaydedildi", "HATALI_GIRIS": "Hatalı şifre denemesi",
}


KOD_DURUM = {"aktif": "Geçerli", "kullanildi": "Kullanıldı (onay verildi)", "gecersiz": "Geçersiz"}


def odeme_onaylari(con, iid):
    """Bu kayıttaki her borçtan düşme / kısmi ödeme / geri alma için hastanın hangi SMS'i kodla onayladığı."""
    sonuc, gorulen = [], set()
    OLAYLAR = ("('BORCTAN_DUSULDU','KISMI_ODEME','BORCTAN_DUSME_GERI_ALINDI','KISMI_ODEME_GERI_ALINDI','ILAC_ODENDI',"
               "'ILAC_ODEMESI_GERI_ALINDI')")
    satirlar = [(r, True) for r in con.execute(f"SELECT * FROM ithal_denetim WHERE id IN (SELECT MIN(id) FROM ithal_denetim WHERE islem_id=? GROUP BY hash) AND olay IN {OLAYLAR} "
                                               "ORDER BY id", (iid,))]
    satirlar += [(r, False) for r in con.execute(f"SELECT * FROM denetim WHERE islem_id=? AND olay IN {OLAYLAR} ORDER BY id",
                                                 (iid,))]
    for r, ithal in satirlar:
        try:
            v = json.loads(r["veri"])
        except ValueError:
            continue
        t = None
        if ithal:
            pass  # onay kodunun kaydı aktarılan dosyada; zincirdeki olay burada gösterilir
        elif v.get("talep"):
            t = con.execute("SELECT telefon, mesaj, saglayici, saglayici_ref, onay_zamani, yakin_id FROM odeme_talep WHERE id=? "
                            "AND durum='kullanildi'", (v["talep"],)).fetchone()
        elif v.get("hasta_kodla_onayladi"):
            t = con.execute("SELECT telefon, mesaj, saglayici, saglayici_ref, NULL AS onay_zamani FROM geri_alma_kod "
                            "WHERE islem_id=? AND durum='kullanildi' AND saglayici_ref IS ?", (iid, v.get("saglayici_ref"))).fetchone()
        ilac = v.get("ilac")
        if not ilac and v.get("kalem_id") and not ithal:
            x = con.execute("SELECT ilac_adi FROM islem_kalem WHERE id=?", (v["kalem_id"],)).fetchone()
            ilac = x[0] if x else None
        yk = v.get("yakin") if isinstance(v.get("yakin"), dict) else None
        gelen = None
        if isinstance(v.get("getiren"), dict):
            yk = None
            gelen = {"ad": str(v["getiren"].get("ad")),
                     "bilgi": gelen_bilgi_durumu(con, talep_id=v.get("talep")) if not ithal else None}
        sonuc.append({"zaman": r["zaman"], "olay": r["olay"], "tutar": v.get("tutar"), "talep": v.get("talep"), "ilac": ilac,
                      "yakin": yk, "gelen": gelen,
                      "telefon": t["telefon"] if t else None, "mesaj": t["mesaj"] if t else None,
                      "saglayici": t["saglayici"] if t else None, "saglayici_ref": t["saglayici_ref"] if t else v.get("saglayici_ref"),
                      "kodla": bool(t) or (ithal and bool(v.get("hasta_kodla_onayladi"))), "ithal": ithal,
                      "ilk": (ithal, v.get("talep"), v.get("saglayici_ref"), r["olay"]) not in gorulen})
        gorulen.add((ithal, v.get("talep"), v.get("saglayici_ref"), r["olay"]))
    return sonuc


def kalem_odeme_yazi(d, k):
    """Belgede/dökümde bir ilaç satırının ödeme durumu."""
    if k.get("odeme_zamani"):
        y = f"<b class='ok'>Ödendi</b> {tarih_g(k['odeme_zamani'])}"
    elif d.get("odeme_zamani"):
        y = "<b class='ok'>Ödendi</b> (kayıtla birlikte)"
    else:
        y = "Ödenmedi" if d.get("durum") == "onaylandi" else "-"
    for x in k.get("kismi") or []:
        y += f"<br>Kısmi: {esc(x['tutar'])} ({tarih_g(x['zaman'])})"
    return y


def belge_html(con, iid, yonetici=True):
    d = api_islem_detay({"personel": {"yonetici": yonetici}}, con, iid)
    zincir = denetimi_dogrula(con)
    kalem = "".join(f"<tr><td>{i+1}</td><td>{esc(k['ilac_adi'])}</td><td>{esc(k['barkod'] or '-')}</td>"
                    f"<td>{esc(k.get('seri_no') or '-')}</td><td>{esc(k.get('skt') or '-')}</td><td>{esc(k.get('parti_no') or '-')}</td>"
                    f"<td>{esc(k['adet'])}</td><td>{kalem_odeme_yazi(d, k)}</td></tr>" for i, k in enumerate(d["kalemler"]))
    sms = "".join(f"<tr><td>{tarih_g(s['gonderim'])}</td><td>{telefon_goster(s['telefon'])}</td><td>{esc(s['saglayici'])}</td>"
                  f"<td>{esc(s['saglayici_ref'])}</td><td>{KOD_DURUM.get(s['durum'], esc(s['durum']))}</td>"
                  f"<td>{esc(s['teslim_durumu'] or 'Sorgulanmadı')}{(' · ' + esc(s['teslim_zamani'])) if s['teslim_zamani'] else ''}</td></tr>"
                  for s in d["sms"])
    kutu = "<div style='border:3px solid #b42318;color:#b42318;padding:10px;font-weight:700;margin:12px 0'>{}</div>"
    if DENEME:
        uyari = kutu.format("BU BİR DENEME ORTAMI KAYDIDIR. GERÇEK DEĞİLDİR, İSPAT DEĞERİ YOKTUR.")
    elif d["kanit"] == "test" or any((s["saglayici"] or "").strip().lower() == "sahte" for s in d["sms"]):
        uyari = kutu.format("BU İŞLEM TEST MODUNDA YAPILMIŞTIR. SMS GERÇEKTEN GÖNDERİLMEMİŞTİR, İSPAT DEĞERİ YOKTUR.")
    elif d["kanit"] == "yok":
        uyari = kutu.format("BU KAYDIN ARKASINDA KULLANILMIŞ BİR SMS ONAY KODU YOKTUR (başka bir kayıt dosyasından "
                            "aktarılmıştır). HASTA ONAYININ İSPATI OLARAK KULLANILAMAZ.")
    else:
        uyari = ""
    saat_uyari = con.execute("SELECT COUNT(*) FROM denetim WHERE olay='SAAT_GERIYE_ALINMIS'").fetchone()[0]
    den = "".join(f"<tr><td>{esc(('E-' + str(r['eski_id'])) if r.get('ithal') else r['id'])}</td><td>{tarih_g(r['zaman'])}</td><td>{esc(OLAY_ADI.get(r['olay'], r['olay']))}</td>"
                  f"<td>{esc(r['personel_adi'] or '-')}</td><td class='h'>{esc(r['hash'])}</td></tr>" for r in d["denetim"])
    it = d.get("ithal")
    ithal_notu = (f"<p class='not'>Bu işlem {tarih_g(it['zaman'])} tarihinde programın önceki bir kayıt dosyasından "
                  f"aktarılmıştır (eski işlem no {esc(d.get('eski_no'))}). E- ile başlayan denetim kayıtları o dosyadan birebir "
                  f"alınmıştır; o dosyanın kendi zinciri aktarım sırasında "
                  f"{'SAĞLAM' if it['zincir_saglam'] else 'BOZUK'} bulunmuş ve son özeti ({esc(it['son_hash'][:16])}…) bu programın "
                  f"zincirine yazılmıştır.</p>") if it else ""
    ALAN = {"ad_soyad": "Ad soyad", "tc_kimlik": "T.C. kimlik no", "kimlik_goruldu": "Kimlik görüldü",
            "aydinlatma_zamani": "Aydınlatma"}
    gecmis = [g for g in _hasta_gecmisi(con, d["hasta_id"]) if g["olay"] in ("HASTA_DUZELTILDI", "TELEFON_DEGISTI")]
    satirlar = []
    for g in gecmis:
        if g["olay"] == "TELEFON_DEGISTI":
            ne = f"Telefon: {telefon_goster(g['veri'].get('eski'))} → {telefon_goster(g['veri'].get('yeni'))} (yeni numaraya kod ile doğrulandı)"
        else:
            def deger(k, x):
                if k == "kimlik_goruldu":
                    return "Evet" if x else "Hayır"
                if k == "aydinlatma_zamani":
                    return "Verildi" if x else "Verilmedi"
                if k == "tc_kimlik" and not yonetici:
                    return esc(tc_maske(x) or "-")
                return esc(x or "-")
            ne = "; ".join(f"{ALAN.get(k, k)}: {deger(k, x.get('eski'))} → {deger(k, x.get('yeni'))}"
                           for k, x in g["veri"].get("degisiklik", {}).items()) + f" · Sebep: {esc(g['veri'].get('sebep'))}"
        satirlar.append(f"<tr><td>{tarih_g(g['zaman'])}</td><td>{esc(g['personel_adi'] or '-')}</td><td>{ne}</td></tr>")
    hasta_gecmis = ("<h2>Hasta bilgisinde yapılan düzeltmeler</h2><table><tr><th>Zaman</th><th>Personel</th><th>Değişiklik</th></tr>"
                    + "".join(satirlar) + "</table>") if satirlar else ""
    kismi = "<br>".join(f"{tarih_g(k['zaman'])}" + (f" &middot; {esc(k['ilac_adi'])}" if k.get("ilac_adi") else "")
                        + (f" &middot; <b>{esc(k['tutar'])}</b>" if k["tutar"] else "") + f" &middot; {esc(k['personel_adi'] or '-')}" + (f" &middot; Not: {esc(k['notu'])}" if k["notu"] else "")
                        + (f" <b class='no'>&middot; GERİ ALINDI {tarih_g(k['iptal_zamani'])} (hasta kodla onayladı) &middot; Sebep: {esc(k['iptal_sebep'] or '-')}</b>" if k["iptal_zamani"] else "")
                        for k in d["kismi_odemeler"]) or "Yok"
    yk = d.get("onay_yakin")
    yakin_satiri = (f"<tr><td>Kodu onaylayan</td><td>Hastanın yetkili yakını: <b>{esc(yk['ad'])}</b> ({esc(yk['yakinlik'])}) "
                    f"&middot; {telefon_goster(yk['telefon'])}<br><span style='font-size:12px'>Bu yetkiyi hasta, kendi telefonuna "
                    f"gelen kodla {tarih_g(yk['onay_zamani'])} tarihinde verdi"
                    f"{' (yetki sonradan kaldırıldı)' if yk['durum'] == 'kaldirildi' else ''}.</span></td></tr>") if yk else ""
    ta = d.get("teslim_alan")
    if ta:
        tc_g = ta.get("tc") if yonetici else tc_maske(ta.get("tc")) if ta.get("tc") else None
        yakin_satiri += (f"<tr><td>Kodu onaylayan / teslim alan</td><td><b class='no'>HASTANIN ONAYI YOK.</b> "
                         f"Hasta yerine gelen <b>{esc(ta['ad'])}</b> &middot; {telefon_goster(ta['telefon'])}"
                         f"{(' &middot; T.C. ' + esc(tc_g)) if tc_g else ''}"
                         f"<br><span style='font-size:12px'>Onay kodu bu kişinin telefonuna gitti ve bu kişi onayladı. "
                         + (f"Hastaya ayrıca bilgi SMS'i gönderildi ({tarih_g(d['gelen_bilgi']['zaman'])}).</span>"
                            if (d.get("gelen_bilgi") or {}).get("gonderildi") else
                            "</span><b class='no'>Hastaya bilgi SMS'i GÖNDERİLEMEDİ</b> (kayıtlarda gönderim yok).")
                         + "</td></tr>")
    if d["durum"] == "onaylandi" and d["kanit"] == "sms" and yk:
        durum = f"<b class='ok'>HASTANIN YETKİLİ YAKINI TARAFINDAN SMS KODUYLA ONAYLANDI</b> &middot; {tarih_g(d['onay_zamani'])}"
    elif d["durum"] == "onaylandi" and d["kanit"] == "sms" and ta:
        durum = (f"<b class='no'>HASTA ONAYI YOK &middot; HASTA YERİNE GELEN KİŞİ ({esc(ta['ad'])}) SMS KODUYLA ONAYLADI</b> "
                 f"&middot; {tarih_g(d['onay_zamani'])}")
    elif d["durum"] == "onaylandi" and d["kanit"] == "sms" and d.get("onaylayan_belirsiz"):
        durum = (f"<b class='no'>SMS KODUYLA ONAYLANDI (başka dosyadan aktarılan kayıt; kodu hastanın mı, yakınının mı, "
                 f"hasta yerine gelen birinin mi onayladığı kaynak kayıttan doğrulanamadı)</b> &middot; {tarih_g(d['onay_zamani'])}")
    elif d["durum"] == "onaylandi" and d["kanit"] == "sms":
        durum = f"<b class='ok'>HASTA TARAFINDAN SMS KODUYLA ONAYLANDI</b> &middot; {tarih_g(d['onay_zamani'])}"
    elif d["durum"] == "onaylandi" and d["kanit"] == "test":
        durum = f"<b class='no'>TEST MODUNDA ONAYLANDI (SMS gerçekten gitmedi, ispat değeri yok)</b> &middot; {tarih_g(d['onay_zamani'])}"
    elif d["durum"] == "onaylandi":
        durum = f"<b class='no'>ONAYLI OLARAK AKTARILDI, SMS ONAY KANITI YOK</b> &middot; {tarih_g(d['onay_zamani'])}"
    elif d["durum"] == "iptal":
        durum = "<b class='no'>İPTAL EDİLDİ</b>"
    else:
        durum = "<b class='no'>ONAY BEKLİYOR (hasta henüz onaylamadı)</b>"
    odeme = (f"{tarih_g(d['odeme_zamani'])} &middot; {esc(d['odeme_personel_adi'])}" + (f" &middot; Not: {esc(d['odeme_notu'])}" if d["odeme_notu"] else "")
             if d["odeme_zamani"] else "Henüz borçtan düşülmedi")
    OLAY_K = {"BORCTAN_DUSULDU": "Borçtan düşüldü", "KISMI_ODEME": "Kısmi ödeme",
              "BORCTAN_DUSME_GERI_ALINDI": "Borçtan düşme geri alındı", "KISMI_ODEME_GERI_ALINDI": "Kısmi ödeme geri alındı",
              "ILAC_ODENDI": "İlaç ödendi", "ILAC_ODEMESI_GERI_ALINDI": "İlaç ödemesi geri alındı"}
    oo = odeme_onaylari(con, iid)
    odeme_tablo = ("<h2>Ödeme hareketleri ve hastanın onayı</h2><table><tr><th>Zaman</th><th>Hareket</th><th>Hasta onayı</th>"
                   "<th>Telefon</th><th>Sağlayıcı mesaj no</th></tr>" + "".join(
        f"<tr><td>{tarih_g(o['zaman'])}</td><td>{esc(OLAY_K.get(o['olay'], o['olay']))}{(' &middot; ' + esc(o['ilac'])) if o['ilac'] else ''}{(' &middot; ' + esc(o['tutar'])) if o['tutar'] else ''}</td>"
        f"<td>{(('<b class=no>HASTA ONAYI YOK:</b> hasta yerine gelen ' + esc(o['gelen']['ad']) + ' SMS koduyla onayladı. '
                 + ('' if not o['gelen']['bilgi'] else 'Hastaya bilgi SMS&#39;i gönderildi.' if o['gelen']['bilgi']['gonderildi']
                    else '<b class=no>Hastaya bilgi SMS&#39;i gönderilemedi.</b>')) if o['gelen'] else
               ('Hastanın yetkili yakını ' + esc(o['yakin']['ad']) + ' (' + esc(o['yakin']['yakinlik']) + ') SMS koduyla onayladı') if o['yakin'] else 'SMS koduyla onayladı') + (' (kaydı aktarılan dosyada)' if o['ithal'] else '') if o['kodla'] else 'Kod kaydı yok (eski sürümde yapılmış)'}</td>"
        f"<td>{telefon_goster(o['telefon']) if o['telefon'] else '-'}</td><td>{esc(o['saglayici_ref'] or '-')}</td></tr>"
        + (f"<tr><td colspan='5' style='font-size:12px'>{'Onaylanan SMS' if o['gelen'] or o['yakin'] else 'Hastanın onayladığı SMS'}: {esc(o['mesaj'])}</td></tr>" if o["mesaj"] and o["ilk"] else "")
        for o in oo) + "</table>") if oo else ""
    # onay anındaki hasta kimliği (sonradan düzeltilse de değişmez)
    kim_onay = d["kimlik_goruldu"]
    kimlik_dogrulanamadi = False
    if d.get("onay_ad"):
        ad_onay, tc_onay = d["onay_ad"], d.get("onay_tc")
        tel_onay = d.get("onay_telefon")
        if ta and tel_onay == ta.get("telefon"):
            # 1.0.35 kaydı: alana yanlışlıkla gelen kişinin telefonu yazılmıştı; hastanın o anki telefonu, aynı anda
            # hastaya giden zorunlu bilgi SMS'inin numarasıdır
            b = con.execute("SELECT json_extract(veri,'$.telefon') FROM denetim WHERE islem_id=? AND olay='BILGI_SMS_GONDERILDI' "
                            "AND json_extract(veri,'$.amac')='baska_kisi_islemi_bilgisi' ORDER BY id LIMIT 1", (iid,)).fetchone()
            tel_onay = b[0] if b and b[0] else d["telefon"]
    else:
        # 1.0.25 öncesi kayıt: onay anındaki kimlik, onaydan SONRAKİ düzeltmeler geriye doğru çözülerek bulunur
        ad_onay, tc_onay, tel_onay = d["ad_soyad"], d["tc_kimlik"], d["telefon"]
        # sıralama saate göre değil zincirdeki sıra numarasına göre yapılır (aynı saniye ya da geri alınmış saat yanıltmasın)
        onay_olay = con.execute("SELECT id FROM denetim WHERE islem_id=? AND olay='HASTA_KOD_ILE_ONAYLADI' ORDER BY id LIMIT 1",
                                (iid,)).fetchone()
        if d["durum"] == "onaylandi" and (d.get("ithal_id") or not onay_olay):
            kimlik_dogrulanamadi = True
        if onay_olay:
            try:
                for g in reversed(gecmis):  # en yeniden geriye: en eski düzeltmenin "eski" değeri kalır
                    if g["sira"] <= onay_olay[0]:
                        break
                    v = g["veri"]
                    if g["olay"] == "TELEFON_DEGISTI" and v.get("eski"):
                        tel_onay = v["eski"]
                    for k, x in (v.get("degisiklik") or {}).items():
                        if k == "ad_soyad":
                            ad_onay = x.get("eski")
                        elif k == "tc_kimlik":
                            tc_onay = tc_maske(x.get("eski")) if not yonetici else x.get("eski")
                        elif k == "kimlik_goruldu":
                            kim_onay = x.get("eski")
            except (TypeError, ValueError):
                pass
        if d["sms"] and d["kanit"]:
            tel_onay = next((x["telefon"] for x in reversed(d["sms"]) if x["durum"] == "kullanildi"), tel_onay)
    farkli = (d["ad_soyad"] != ad_onay or (d["tc_kimlik"] or None) != (tc_onay or None) or d["telefon"] != tel_onay)
    simdiki = (f"<tr><td>Hastanın şu anki kaydı</td><td>{esc(d['ad_soyad'])} &middot; {telefon_goster(d['telefon'])}"
               f"{(' &middot; T.C. ' + esc(d['tc_kimlik'])) if d['tc_kimlik'] else ''} <i>(onaydan sonra düzeltilmiş)</i></td></tr>"
               if farkli else "")
    etiket = "onay anında" if d["durum"] == "onaylandi" else "kayıttaki"
    if kimlik_dogrulanamadi:
        etiket = "kayıttaki; onay anındaki kimlik doğrulanamadı"
        farkli = False
    nd = 'class="np" style="padding:8px 14px;border:1px solid #888;color:#111;text-decoration:none"'
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><title>Veresiye İşlem Belgesi #{d['id']}</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;max-width:820px;margin:24px auto;padding:0 16px;color:#111;font-size:14px}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:15px;margin:22px 0 6px;border-bottom:1px solid #999}}
table{{border-collapse:collapse;width:100%}} td,th{{border:1px solid #bbb;padding:5px 7px;text-align:left;vertical-align:top}}
th{{background:#eee}} .h{{font-family:Consolas,monospace;font-size:10px;word-break:break-all}} .ok{{color:#065f2c}} .no{{color:#9a1b1b}}
.k td:first-child{{width:200px;font-weight:600;background:#f6f6f6}} .not{{font-size:12px;color:#444;margin-top:18px}}
@media print{{button,.np{{display:none}}}}</style></head><body>
<div style="float:right"><button onclick="history.length>1?history.back():location.href='/'" style="padding:8px 14px">&larr; Programa dön</button>
<button onclick="print()" style="padding:8px 14px">Yazdır</button></div>
<h1>{esc(CFG.get('genel','eczane_adi'))}</h1><div>Veresiye İşlem Belgesi &middot; İşlem No: <b>{d['id']}</b> &middot; Belge tarihi: {tarih_g(simdi())}</div>
{uyari}{ithal_notu}<h2>Özet</h2><table class="k">
<tr><td>Durum</td><td>{durum}</td></tr>
<tr><td>Hasta ({etiket})</td><td>{esc(ad_onay)}</td></tr>
<tr><td>Cep telefonu ({etiket})</td><td>{telefon_goster(tel_onay)}</td></tr>
{f"<tr><td>T.C. kimlik no ({etiket})</td><td>{esc(tc_onay)}</td></tr>" if tc_onay else ""}
{simdiki}{yakin_satiri}
<tr><td>Kimliği görüldü mü</td><td>{'Evet' if kim_onay else 'Belirtilmemiş'}</td></tr>
<tr><td>Kaydı açan personel</td><td>{esc(d['personel_adi'])} &middot; {tarih_g(d['olusturma'])}</td></tr>
<tr><td>Kodu sisteme giren personel</td><td>{esc(d['onaylayan_adi'] or '-')}</td></tr>
<tr><td>Kısmi ödemeler</td><td>{kismi}</td></tr>
<tr><td>Borçtan düşülme</td><td>{odeme}</td></tr>
{f"<tr><td>Not</td><td>{esc(d['notlar'])}</td></tr>" if d['notlar'] else ""}
</table>
{hasta_gecmis}<h2>Alınan ilaçlar (toplam {sum(int(k.get('adet') or 1) for k in d['kalemler'])} kutu)</h2><table><tr><th>#</th><th>İlaç</th><th>Barkod</th><th>Karekod seri no</th><th>Son kullanma</th><th>Parti no</th><th>Adet</th><th>Ödeme</th></tr>{kalem}</table>
{odeme_tablo}
<h2>Gönderilen onay SMS'leri</h2><table><tr><th>Gönderim</th><th>Telefon</th><th>Sağlayıcı</th><th>Sağlayıcı mesaj no</th><th>Kod durumu</th><th>Telefona teslim</th></tr>{sms}</table>
<p style="font-size:12px">SMS metni: {esc(d['sms'][-1]['mesaj']) if d['sms'] else '-'}</p>
<h2>Denetim kayıtları (değiştirilemez zincir)</h2><table><tr><th>No</th><th>Zaman</th><th>Olay</th><th>Personel</th><th>Kayıt özeti (SHA-256)</th></tr>{den}</table>
<p>Zincir kontrolü: {'<b class="ok">' if zincir['saglam'] else '<b class="no">'}{esc(zincir['mesaj'])}</b></p>
{f"<p class='no'>Not: Kayıtlarda bilgisayar saatinin {saat_uyari} kez geriye alındığı görülmüştür.</p>" if saat_uyari else ""}
<p class="not">Bu belge, eczane veresiye programının kayıtlarından otomatik üretilmiştir. Her denetim kaydı bir öncekinin özetini içerir;
geriye dönük bir değişiklik zinciri bozar ve kontrol sırasında görünür. SMS sağlayıcısının kendi gönderim kayıtları
(sağlayıcı mesaj no ile) bağımsız bir kanıt olarak ayrıca istenebilir.</p>
</body></html>"""


# ----------------------------------------------------------------- HTTP
GUVENLIK_BASLIKLARI = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                                "form-action 'self'"),
)
EN_BUYUK_ISTEK = 1_000_000  # bayt
# Bu adresler arka planda kendiliğinden sorulur; oturum süresini uzatmazlar
OTURUM_UZATMAZ = ("/api/guncelleme", "/api/durum")


class Isleyici(http.server.BaseHTTPRequestHandler):
    server_version = "Veresiye/1.0"
    timeout = 30  # yavaş/yarım bırakılan bağlantı programı bekletmesin

    def log_message(self, *a):
        pass

    def _gonder(self, kod, govde, tur="application/json; charset=utf-8", cerez=None):
        if getattr(self, "_tampon", None) is not None:  # kilit içindeyken yanıt bekletilir, kilit bırakılınca yazılır
            self._tampon.append(lambda: self._gonder(kod, govde, tur, cerez))
            return
        b = govde if isinstance(govde, bytes) else govde.encode("utf-8")
        self.send_response(kod)
        self.send_header("Content-Type", tur)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        for ad, deger in GUVENLIK_BASLIKLARI:
            self.send_header(ad, deger)
        if cerez is not None:
            self.send_header("Set-Cookie", f"oturum={cerez}; Path=/; HttpOnly; SameSite=Strict"
                             + ("" if cerez else "; Max-Age=0"))
        self.end_headers()
        self.wfile.write(b)

    def _personel(self, con, uzat=True):
        try:
            c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return None, None
        token = c["oturum"].value if "oturum" in c else None
        s = SESSIONS.get(token)
        if not s or time.time() - s["son"] > OTURUM_SURESI:
            SESSIONS.pop(token, None)
            return token, None
        p = con.execute("SELECT * FROM personel WHERE id=? AND aktif=1", (s["pid"],)).fetchone()
        if not p:
            SESSIONS.pop(token, None)
            return token, None
        if uzat:
            s["son"] = time.time()
        return token, p

    def do_GET(self):
        self._isle("GET")

    def do_POST(self):
        self._isle("POST")

    def _dosya(self, veri, ad):
        if getattr(self, "_tampon", None) is not None:
            self._tampon.append(lambda: self._dosya(veri, ad))
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{ad}"')
        self.send_header("Content-Length", str(len(veri)))
        self.send_header("Cache-Control", "no-store")
        for ad_, deger in GUVENLIK_BASLIKLARI:
            self.send_header(ad_, deger)
        self.end_headers()
        self.wfile.write(veri)

    def _isle(self, method):
        # Başka bir sitenin tarayıcı üzerinden programa ulaşmasını engelle (DNS rebinding)
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        if not izinli_host(host):
            return self._gonder(403, "Izin yok", "text/plain")
        u = urllib.parse.urlparse(self.path)
        yol = u.path
        if tasindi() and yol not in ("/api/durum", "/api/tasima_iptal") and (yol.startswith("/api/") or yol.startswith("/belge/") or yol.startswith("/dokum/")):
            # 1.0.38: kayıtlar başka (ana) bilgisayara taşındıysa bu bilgisayarda hiçbir kayıt açılmaz ve yazılmaz
            return self._gonder(410, json.dumps({"hata": "Bu bilgisayardaki kayıtlar başka bilgisayara taşındı. Programı "
                                                         "ana bilgisayarın adresinden kullanın."}))
        if method == "GET" and yol == "/kisayol":
            # diğer bilgisayarın masaüstüne konacak kısayol: tıklayınca program bu adresle tarayıcıda açılır
            return self._dosya(f"[InternetShortcut]\r\nURL=http://{self.headers.get('Host')}/\r\n".encode(), "Veresiye.url")
        if method == "GET" and not yol.startswith("/api/") and not yol.startswith("/belge/") and not yol.startswith("/dokum/"):
            return self._statik(yol)
        veri = {}
        if method == "POST":
            # gövde, ortak kilit alınmadan ve boyutu sınırlı okunur (yavaş/kocaman istek programı kilitlemesin)
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > EN_BUYUK_ISTEK:
                self.close_connection = True
                return self._gonder(413, json.dumps({"hata": "İstek çok büyük."}))
            try:
                ham = self.rfile.read(n) if n else b""
            except OSError:
                return
            # CSRF koruması: istek kendi sayfamızdan gelmeli. Başka bir site tarayıcıya bu özel başlığı ekletemez.
            org = self.headers.get("Origin")
            if ((org and urllib.parse.urlparse(org).netloc != self.headers.get("Host"))
                    or self.headers.get("X-Veresiye") != "1"):
                return self._gonder(403, json.dumps({"hata": "İzin verilmeyen istek."}))
            try:
                veri = json.loads(ham.decode("utf-8") or "{}") if ham else {}
                if not isinstance(veri, dict):
                    raise ValueError
            except (ValueError, UnicodeDecodeError):
                return self._gonder(400, json.dumps({"hata": "Geçersiz istek."}))
        kilitsiz = any(rt[5] and rt[0] == method and rt[1].match(yol) for rt in ROUTES)
        self._tampon = []
        try:
            if kilitsiz:
                self._calistir(method, yol, u, veri)
            else:
                with LOCK:
                    self._calistir(method, yol, u, veri)
        finally:
            bekleyen, self._tampon = self._tampon, None
        for f in bekleyen:  # yanıt, ortak kilit bırakıldıktan sonra yazılır (yavaş istemci diğerlerini bekletmesin)
            try:
                f()
            except OSError:
                pass

    def _calistir(self, method, yol, u, veri):
        if True:
            con = baglan()
            try:
                token, p = self._personel(con, uzat=yol not in OTURUM_UZATMAZ)
                m = re.match(r"^/belge/(\d+)$", yol)
                if m:
                    if not p:
                        return self._gonder(401, "<p>Önce programa giriş yapın.</p>", "text/html; charset=utf-8")
                    return self._gonder(200, belge_html(con, int(m.group(1)), bool(p["yonetici"])), "text/html; charset=utf-8")
                m = re.match(r"^/dokum/(\d+)$", yol)
                if m:
                    if not p:
                        return self._gonder(401, "<p>Önce programa giriş yapın.</p>", "text/html; charset=utf-8")
                    q = urllib.parse.parse_qs(u.query)
                    return self._gonder(200, dokum_html(con, int(m.group(1)), q.get("bas", [""])[0], q.get("bit", [""])[0],
                                                        bool(p["yonetici"])), "text/html; charset=utf-8")
                for rm, rx, fn, giris, yonetici, _k in ROUTES:
                    mm = rx.match(yol)
                    if rm == method and mm:
                        if giris and not p:
                            raise ApiHata("Oturum kapalı, tekrar giriş yapın.", 401)
                        if yonetici and not p["yonetici"]:
                            raise ApiHata("Bu işlem için yönetici yetkisi gerekli.", 403)
                        ctx = {"personel": p, "token": token, "veri": veri, "istemci": self.client_address[0],
                               "q": {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}}
                        sonuc = fn(ctx, con, *mm.groups())
                        if isinstance(sonuc, tuple) and sonuc[0] == "DOSYA":
                            return self._dosya(sonuc[1], sonuc[2])
                        return self._gonder(200, json.dumps(sonuc, ensure_ascii=False), cerez=ctx.get("cerez"))
                raise ApiHata("Bulunamadı.", 404)
            except ApiHata as e:
                con.rollback()
                self._gonder(e.kod, json.dumps({"hata": e.mesaj}, ensure_ascii=False))
            except sqlite3.IntegrityError as e:  # tetikleyici kuralları (kendi mesajlarımız) gösterilir
                con.rollback()
                self._gonder(409, json.dumps({"hata": "Veritabanı bu değişikliğe izin vermedi: " + str(e)[:200]}, ensure_ascii=False))
            except sqlite3.DatabaseError as e:
                con.rollback()
                print("Veritabanı hatası:", e)
                self._gonder(500, json.dumps({"hata": "Kayıt dosyasında bir sorun oldu. Ayrıntı program_kayit.txt dosyasına "
                                                      "yazıldı."}, ensure_ascii=False))
            except Exception:  # beklenmeyen: ayrıntı ekrana değil program_kayit.txt'ye
                con.rollback()
                import traceback
                traceback.print_exc()
                self._gonder(500, json.dumps({"hata": "Beklenmeyen bir hata oldu. Ayrıntı program_kayit.txt dosyasına "
                                                      "yazıldı."}, ensure_ascii=False))
            finally:
                con.close()

    def _statik(self, yol):
        if yol in ("/", ""):
            yol = "/index.html"
        kok = os.path.realpath(STATIC_DIR)
        tam = os.path.realpath(os.path.join(kok, urllib.parse.unquote(yol).lstrip("/\\")))
        try:
            icinde = os.path.commonpath([kok, tam]) == kok
        except ValueError:  # farklı sürücü (Windows)
            icinde = False
        if not icinde or not os.path.isfile(tam):
            return self._gonder(404, "Bulunamadı", "text/plain; charset=utf-8")
        tur = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
               ".css": "text/css; charset=utf-8"}.get(os.path.splitext(tam)[1], "application/octet-stream")
        with open(tam, "rb") as f:
            self._gonder(200, f.read(), tur)


class Sunucu(http.server.ThreadingHTTPServer):
    # Windows'ta aynı portu iki programın açabilmesini engeller (programın iki kez açılması)
    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    # aynı anda en fazla 32 bağlantı: çok sayıda yarım bağlantı açılarak programın kilitlenmesi önlenir
    _yer = threading.BoundedSemaphore(32)

    def process_request(self, request, client_address):
        if not self._yer.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._yer.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._yer.release()


DIS_ERISIM = CFG.get("genel", "dis_erisim").strip().lower() == "evet"
_AG_ONBELLEK = {"zaman": 0.0, "adresler": [], "adlar": set()}


def tasindi():
    """Kayıtlar başka bilgisayara taşındıysa taşınma zamanı (ayarlar.ini [genel] tasindi), yoksa boş."""
    return CFG.get("genel", "tasindi", fallback="").strip() if not DENEME else ""


def ag_adresleri():
    """Bu bilgisayarın yerel ağdaki adresleri ve adı (diğer bilgisayarlar programa bunlarla bağlanır)."""
    import socket
    if time.time() - _AG_ONBELLEK["zaman"] < 60:
        return _AG_ONBELLEK
    ipler = []
    try:  # asıl ağ kartının adresi (dışarıya paket gitmez, sadece yol seçilir)
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            u.connect(("10.255.255.255", 1))
            ipler.append(u.getsockname()[0])
        finally:
            u.close()
    except OSError:
        pass
    ad = socket.gethostname()
    try:
        ipler += socket.gethostbyname_ex(ad)[2]
    except OSError:
        pass
    ipler = [i for i in dict.fromkeys(ipler) if not i.startswith("127.") and not i.startswith("169.254.")]
    _AG_ONBELLEK.update(zaman=time.time(), adresler=ipler, ad=ad,
                        adlar={ad.lower(), ad.lower() + ".local", *ipler, "127.0.0.1", "localhost", "::1"})
    return _AG_ONBELLEK


def izinli_host(host):
    """1.0.37: ağ açıkken de sadece bu bilgisayarın kendi adı ya da adresiyle gelen istekler kabul edilir
    (başka bir sitenin tarayıcı üzerinden programa ulaşması, DNS rebinding, engellenir)."""
    host = host.lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    if not DIS_ERISIM:
        return False
    if host in ag_adresleri()["adlar"]:
        return True
    _AG_ONBELLEK["zaman"] = 0.0  # adres değişmiş olabilir (DHCP): bir kez yeniden bak
    return host in ag_adresleri()["adlar"]


# ----------------------------------------------------------------- otomatik güncelleme
def _surum_oku():
    try:
        with open(os.path.join(PAKET, "surum.txt"), encoding="utf-8") as f:
            return f.read().strip().lstrip("vV") or "0.0.0"
    except OSError:
        return "0.0.0"


SURUM = _surum_oku()
GUNCELLEME_DOSYASI = os.path.join(VERI_DIR, "guncelleme.json")
GUNCELLEME = {"durum": "bakilmadi", "mesaj": "", "yeni_surum": None}
EXE_YOLU = os.path.abspath(sys.executable) if getattr(sys, "frozen", False) else None


def _surum_tuple(v):
    try:
        return tuple(int(x) for x in re.findall(r"\d+", v)[:3])
    except ValueError:
        return (0,)


def _gdurum_oku():
    try:
        with open(GUNCELLEME_DOSYASI, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _gdurum_yaz(d):
    tmp = GUNCELLEME_DOSYASI + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, GUNCELLEME_DOSYASI)


def _api_adresi():
    # test için değiştirilebilir; normalde GitHub
    return os.environ.get("VERESIYE_GUNCELLEME_API") or "https://api.github.com"


def _indir(url, zaman_asimi=60):
    if not (url.startswith("https://") or url.startswith("http://127.0.0.1")):
        raise ValueError("Güvensiz adres: " + url)
    req = urllib.request.Request(url, headers={"User-Agent": "VeresiyeOnay/" + SURUM,
                                               "Accept": "application/octet-stream, application/json"})
    if url.startswith("http://127.0.0.1"):
        with urllib.request.urlopen(req, timeout=zaman_asimi) as r:
            return r.read()
    with dis_ac(req, zaman_asimi) as r:
        return r.read()


GUNCELLEME_KILIDI = threading.Lock()


def guncelleme_kontrol(indir=True):
    """Aynı anda iki güncelleme (otomatik + elle) çalışmasın."""
    if not GUNCELLEME_KILIDI.acquire(blocking=False):
        return dict(GUNCELLEME, mesaj=GUNCELLEME.get("mesaj") or "Güncellemeye zaten bakılıyor.")
    try:
        return _guncelleme_kontrol(indir)
    finally:
        GUNCELLEME_KILIDI.release()


def _guncelleme_kontrol(indir=True):
    """GitHub'daki son sürüme bakar. Daha yeniyse exe'yi indirir, SHA-256 ile doğrular ve değiştirir.
    Kayıtlara (VERI_DIR) hiç dokunmaz. Yeni exe bir sonraki açılışta çalışır."""
    depo = CFG.get("guncelleme", "depo", fallback="").strip()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", depo):
        GUNCELLEME.update(durum="kapali", mesaj="Güncelleme deposu ayarlı değil.")
        return GUNCELLEME
    try:
        rel = json.loads(_indir(f"{_api_adresi()}/repos/{depo}/releases/latest", 20).decode("utf-8"))
        yeni = (rel.get("tag_name") or "").lstrip("vV")
        gd = _gdurum_oku()
        if _surum_tuple(yeni) <= _surum_tuple(SURUM):
            GUNCELLEME.update(durum="guncel", mesaj=f"Program güncel (sürüm {SURUM}).", yeni_surum=None)
            return GUNCELLEME
        if yeni in gd.get("kotu_surumler", []):
            GUNCELLEME.update(durum="guncel", mesaj=f"Sürüm {yeni} bu bilgisayarda açılamadığı için atlandı.")
            return GUNCELLEME
        if gd.get("durum") == "hazir" and gd.get("yeni_surum") == yeni:
            GUNCELLEME.update(durum="hazir", yeni_surum=yeni,
                              mesaj=f"Yeni sürüm {yeni} indirildi. Programı yeniden başlatınca geçerli olur.")
            return GUNCELLEME
        GUNCELLEME.update(durum="var", yeni_surum=yeni, mesaj=f"Yeni sürüm var: {yeni}")
        if not (indir and EXE_YOLU):
            if not EXE_YOLU:
                GUNCELLEME["mesaj"] += " (Program exe olarak çalışmadığı için otomatik kurulmaz.)"
            return GUNCELLEME
        varliklar = {a.get("name"): a.get("browser_download_url") for a in rel.get("assets", [])}
        exe_url = varliklar.get("VeresiyeOnay.exe")
        sha_url = varliklar.get("VeresiyeOnay.exe.sha256")
        if not (exe_url and sha_url):
            raise ValueError("Yayında exe veya doğrulama dosyası yok.")
        beklenen = _indir(sha_url, 20).decode("ascii", "replace").split()[0].strip().lower()
        GUNCELLEME.update(durum="iniyor", mesaj=f"Sürüm {yeni} indiriliyor…")
        veri = _indir(exe_url, 300)
        if not re.fullmatch(r"[0-9a-f]{64}", beklenen) or hashlib.sha256(veri).hexdigest() != beklenen:
            raise ValueError("İndirilen dosya doğrulanamadı (SHA-256 tutmadı). Güncelleme yapılmadı.")
        klasor = os.path.dirname(EXE_YOLU)
        ad = os.path.basename(EXE_YOLU)
        kok, uzanti = os.path.splitext(ad)
        yeni_yol = os.path.join(klasor, f"{kok}.yeni{uzanti}")
        eski_yol = os.path.join(klasor, f"{kok}.eski{uzanti}")
        with open(yeni_yol, "wb") as f:
            f.write(veri)
        if os.name != "nt":
            os.chmod(yeni_yol, 0o755)
        if os.path.exists(eski_yol):
            os.remove(eski_yol)
        os.replace(EXE_YOLU, eski_yol)      # çalışan exe'nin adı değiştirilebilir (Windows izin verir)
        for deneme in range(10):            # virüs programı yeni dosyayı kısa süre kilitleyebilir
            try:
                os.replace(yeni_yol, EXE_YOLU)
                break
            except OSError:
                if deneme == 9:
                    os.replace(eski_yol, EXE_YOLU)  # olmadıysa eskisini yerine koy
                    raise
                time.sleep(1)
        gd.update(durum="hazir", onceki_surum=SURUM, yeni_surum=yeni, deneme=0, zaman=simdi())
        _gdurum_yaz(gd)
        GUNCELLEME.update(durum="hazir", yeni_surum=yeni,
                          mesaj=f"Yeni sürüm {yeni} indirildi ve doğrulandı. Programı yeniden başlatınca geçerli olur.")
    except Exception as e:
        GUNCELLEME.update(durum="hata", mesaj=f"Güncellemeye bakılamadı: {e}")
    return GUNCELLEME


def guncelleme_acilis_kontrolu():
    """Açılışta çağrılır. Yeni sürüm üst üste açılamazsa eski sürüme döner."""
    gd = _gdurum_oku()
    if not EXE_YOLU or gd.get("durum") not in ("hazir", "deneniyor") or gd.get("yeni_surum") != SURUM:
        return False
    gd["durum"] = "deneniyor"
    gd["deneme"] = int(gd.get("deneme", 0)) + 1
    _gdurum_yaz(gd)
    if gd["deneme"] >= 2:
        # önceki açılış sağlıklı bitmedi: eski sürüme dön
        eski_surume_don("Yeni sürüm açılırken sorun çıktı.")
        return True
    return False


def guncelleme_basarili(adres=None):
    if adres:
        # programın gerçekten çalıştığını kendine sorarak doğrula
        try:
            time.sleep(2)
            with urllib.request.urlopen(adres + "/api/durum", timeout=10) as r:
                j = json.loads(r.read())
            if j.get("uygulama") != "VeresiyeOnay" or j.get("surum") != SURUM:
                raise ValueError("açılan program beklenen sürüm değil")
        except Exception as e:
            print("Açılış kontrolü başarısız:", e)
            return
    gd = _gdurum_oku()
    if gd.get("durum") == "deneniyor" and gd.get("yeni_surum") == SURUM:
        gd.update(durum="tamam", deneme=0, son_basarili=SURUM, zaman=simdi())
        _gdurum_yaz(gd)


def eski_surume_don(sebep, yeniden_ac=True):
    """Önceki exe'yi geri koyar, bu sürümü 'kötü' olarak işaretler ve eski sürümü başlatır."""
    if not EXE_YOLU:
        raise ApiHata("Program exe olarak çalışmıyor.")
    klasor = os.path.dirname(EXE_YOLU)
    kok, uzanti = os.path.splitext(os.path.basename(EXE_YOLU))
    eski_yol = os.path.join(klasor, f"{kok}.eski{uzanti}")
    if not os.path.exists(eski_yol):
        raise ApiHata("Önceki sürüm bulunamadı.")
    kotu = os.path.join(klasor, f"{kok}.sorunlu{uzanti}")
    if os.path.exists(kotu):
        os.remove(kotu)
    os.replace(EXE_YOLU, kotu)
    os.replace(eski_yol, EXE_YOLU)
    gd = _gdurum_oku()
    gd.setdefault("kotu_surumler", [])
    if SURUM not in gd["kotu_surumler"]:
        gd["kotu_surumler"].append(SURUM)
    gd.update(durum="geri_alindi", sebep=sebep, zaman=simdi())
    _gdurum_yaz(gd)
    print("Eski sürüme dönüldü:", sebep)
    if yeniden_ac:
        _programi_yeniden_ac()


DEVIR_DOSYASI = os.path.join(VERI_DIR, "devir.json")
DEVIR_SURESI = 90  # saniye: yeni sürüm bu süre içinde açılmazsa devir geçersiz olur


def _oturum_devri_hazirla(token):
    """Yeniden başlatmada açık oturumu yeni sürüme aktarmak için tek kullanımlık, kısa ömürlü bir kod üretir.
    Dosyaya sadece kodun özeti yazılır; kodun kendisi yeni programa ortam değişkeniyle verilir."""
    s = SESSIONS.get(token)
    if not s:
        return None
    kod = secrets.token_urlsafe(32)
    c = baglan()
    try:
        p = c.execute("SELECT pin_hash FROM personel WHERE id=?", (s["pid"],)).fetchone()
    finally:
        c.close()
    tmp = DEVIR_DOSYASI + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"kod_hash": sha256(kod), "pid": s["pid"], "son": s["son"], "bitis": time.time() + DEVIR_SURESI,
                   "veri_klasoru": os.path.abspath(VERI_DIR),
                   "pin_ozet": sha256(p[0] if p else "")}, f)
    os.replace(tmp, DEVIR_DOSYASI)
    return kod


@route("POST", "/api/devir", giris=False)
def api_devir(ctx, con):
    kod = str(ctx["veri"].get("kod") or "")
    try:
        with open(DEVIR_DOSYASI, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        raise ApiHata("Oturum aktarılamadı, lütfen giriş yapın.", 401)
    if time.time() > d.get("bitis", 0) or d.get("veri_klasoru") != os.path.abspath(VERI_DIR):
        try:
            os.remove(DEVIR_DOSYASI)
        except OSError:
            pass
        raise ApiHata("Oturum aktarılamadı, lütfen giriş yapın.", 401)
    if not kod or not hmac.compare_digest(sha256(kod), d.get("kod_hash", "")):
        raise ApiHata("Oturum aktarılamadı, lütfen giriş yapın.", 401)
    try:
        os.remove(DEVIR_DOSYASI)  # tek kullanımlık: silinemiyorsa tekrar kullanılabilir olmasın diye devir yapılmaz
    except OSError:
        raise ApiHata("Oturum aktarılamadı, lütfen giriş yapın.", 401)
    if time.time() - d.get("son", 0) > OTURUM_SURESI:
        raise ApiHata("Oturum aktarılamadı, lütfen giriş yapın.", 401)
    p = con.execute("SELECT * FROM personel WHERE id=? AND aktif=1", (d["pid"],)).fetchone()
    # şifre bu arada değiştiyse (ya da kayıtlar geri yüklendiyse) devir geçersiz
    # 1.0.36: şifre özeti olmayan eski biçim kabul edilmez (sadece yeniden giriş istenir)
    if not p or "pin_ozet" not in d or not hmac.compare_digest(sha256(p["pin_hash"] or ""), str(d["pin_ozet"])):
        raise ApiHata("Oturum aktarılamadı, lütfen giriş yapın.", 401)
    token = secrets.token_urlsafe(24)
    SESSIONS[token] = {"pid": p["id"], "son": d["son"]}  # hareketsizlik süresi kaldığı yerden devam eder
    ctx["cerez"] = token
    denetime_yaz(con, p["id"], "OTURUM_GUNCELLEMEDE_DEVAM", None, {"surum": SURUM})
    con.commit()
    return {"ok": True}


def _programi_yeniden_ac(devir_kodu=None, deneme=None):
    import subprocess
    bayrak = 0x00000008 if os.name == "nt" else 0  # DETACHED_PROCESS
    # Yeni exe kendi dosyalarını yeniden açsın (eski sürümün geçici klasörünü kullanmasın)
    env = {k: v for k, v in os.environ.items() if not (k.startswith("_PYI") or k.startswith("_MEIPASS"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env.pop("VERESIYE_DEVIR", None)
    if deneme is not None:
        env.pop("VERESIYE_DENEME", None)
        if deneme:
            env["VERESIYE_DENEME"] = "1"
    if devir_kodu:
        env["VERESIYE_DEVIR"] = devir_kodu
    subprocess.Popen([EXE_YOLU, "--bekle"], cwd=os.path.dirname(EXE_YOLU), close_fds=True, creationflags=bayrak, env=env)
    threading.Timer(0.7, lambda: os._exit(0)).start()


def guncelleme_dongusu():
    if CFG.get("guncelleme", "otomatik", fallback="evet").strip().lower() != "evet":
        GUNCELLEME.update(durum="kapali", mesaj="Otomatik güncelleme kapalı.")
        return
    time.sleep(10)
    while True:
        guncelleme_kontrol()
        try:
            dk = max(5, CFG.getint("guncelleme", "kontrol_araligi_dakika"))
        except ValueError:
            dk = 10
        time.sleep(dk * 60)


@route("GET", "/api/guncelleme")
def api_guncelleme(ctx, con):
    gd = _gdurum_oku()
    return dict(GUNCELLEME, surum=SURUM, exe=bool(EXE_YOLU),
                geri_alindi=gd.get("durum") == "geri_alindi" and gd.get("sebep"),
                eski_var=bool(EXE_YOLU and os.path.exists(os.path.join(
                    os.path.dirname(EXE_YOLU), os.path.splitext(os.path.basename(EXE_YOLU))[0] + ".eski"
                    + os.path.splitext(EXE_YOLU)[1]))))


@route("POST", "/api/guncelleme/kontrol", yonetici=True)
def api_guncelleme_kontrol(ctx, con):
    return dict(guncelleme_kontrol(), surum=SURUM)


@route("GET", "/api/ag", yonetici=True)
def api_ag(ctx, con):
    a = ag_adresleri()
    port = CFG.getint("genel", "port")
    return {"acik": DIS_ERISIM, "ayarda_acik": CFG.get("genel", "dis_erisim").strip().lower() == "evet",
            "bu_bilgisayar": _yerel(ctx), "bilgisayar_adi": a.get("ad"), "port": port,
            "adresler": [f"http://{x}:{port}" for x in [a.get("ad")] + a["adresler"] if x],
            "yeniden_baslatabilir": bool(EXE_YOLU), "deneme": DENEME}


@route("POST", "/api/ag", yonetici=True)
def api_ag_ayar(ctx, con):
    """Diğer bilgisayarlardan bağlanmayı açar/kapatır. Sadece programın kurulu olduğu (ana) bilgisayardan."""
    if not _yerel(ctx):
        raise ApiHata("Bu ayar sadece ana bilgisayardan (programın kurulu olduğu) değiştirilebilir.", 403)
    if DENEME:
        raise ApiHata("Deneme ortamında bu ayar değiştirilemez.")
    acik = bool(ctx["veri"].get("acik"))
    _ayar_yaz("genel", "dis_erisim", "evet" if acik else "hayir")
    denetime_yaz(con, ctx["personel"]["id"], "AG_ERISIMI", None, {"acik": acik})
    con.commit()
    if EXE_YOLU:
        _programi_yeniden_ac(_oturum_devri_hazirla(ctx["token"]))
        return {"ok": True, "yeniden_aciliyor": True}
    return {"ok": True, "yeniden_aciliyor": False}


@route("POST", "/api/tasindi", yonetici=True)
def api_tasindi(ctx, con):
    """Kayıtlar kasadaki (ana) bilgisayara taşınırken eski bilgisayarda kayıt tutmayı kalıcı olarak kapatır.
    Kayıt dosyası silinmez (arşiv olarak kalır); ayar ayarlar.ini'de olduğu için taşınan kopyaya geçmez."""
    if not _yerel(ctx):
        raise ApiHata("Bu işlem sadece bu bilgisayarın kendisinden yapılabilir.", 403)
    if DENEME:
        raise ApiHata("Deneme ortamında bu işlem yapılamaz. Önce deneme ortamını kapatın.")
    if ctx["veri"].get("onay") != "TAŞIDIM":
        raise ApiHata("Onaylamak için büyük harflerle TAŞIDIM yazın.")
    zaman = simdi()
    denetime_yaz(con, ctx["personel"]["id"], "KAYITLAR_TASINDI", None, {"zaman": zaman})
    con.commit()
    yedek_al()
    _ayar_yaz("genel", "tasindi", zaman)
    _ayar_yaz("genel", "dis_erisim", "hayir")
    SESSIONS.clear()
    ctx["cerez"] = ""
    return {"ok": True}


@route("POST", "/api/guncelleme/yeniden_baslat")
def api_yeniden_baslat(ctx, con):
    if GUNCELLEME.get("durum") != "hazir" or not EXE_YOLU:
        raise ApiHata("Kurulacak güncelleme yok.")
    denetime_yaz(con, ctx["personel"]["id"], "GUNCELLEME", None, {"eski": SURUM, "yeni": GUNCELLEME.get("yeni_surum")})
    con.commit()
    _programi_yeniden_ac(_oturum_devri_hazirla(ctx["token"]))
    return {"ok": True}


DENEME_ILACLAR = ["Parol 500 mg", "Majezik 100 mg", "Augmentin BID 1000 mg", "Arveles 25 mg", "Coraspin 100 mg",
                  "Glifor 1000 mg", "Concor 5 mg", "Lansor 30 mg", "Nexium 40 mg", "Beloc Zok 50 mg",
                  "Dolorex", "Aferin Forte", "Calpol Şurup", "Cipro 500 mg", "Desal 40 mg", "Euthyrox 100 mcg",
                  "Ventolin İnhaler", "Xyzal 5 mg", "Ator 20 mg", "Diovan 160 mg"]


def deneme_verisi_olustur(gercek_con, adet=50):
    """Deneme klasörüne sıfırdan bir veritabanı kurar: personel (aynı şifreler) + Nikan adına rastgele onaylı borçlar."""
    import random
    shutil.rmtree(DENEME_DIR, ignore_errors=True)
    os.makedirs(DENEME_DIR, exist_ok=True)
    with open(os.path.join(DENEME_DIR, "ayarlar.ini"), "w", encoding="utf-8") as f:
        f.write(f"[genel]\neczane_adi = {CFG.get('genel', 'eczane_adi')}\n\n[sms]\nsaglayici = sahte\n\n[guncelleme]\notomatik = hayir\n")
    c = sqlite3.connect(os.path.join(DENEME_DIR, "veresiye.db"))
    c.row_factory = sqlite3.Row
    try:
        c.executescript(SEMA)
        for p in gercek_con.execute("SELECT id, ad, pin_tuz, pin_hash, yonetici, aktif, olusturma FROM personel"):
            c.execute("INSERT INTO personel(id, ad, pin_tuz, pin_hash, yonetici, aktif, olusturma) VALUES(?,?,?,?,?,?,?)", tuple(p))
        pid = gercek_con.execute("SELECT id FROM personel WHERE aktif=1 AND yonetici=1 ORDER BY id LIMIT 1").fetchone()[0]
        simdi_dt = datetime.now().astimezone()
        hid = c.execute("INSERT INTO hasta(ad_soyad, telefon, olusturma, olusturan_id) VALUES(?,?,?,?)",
                        ("Nikan (DENEME)", "5000000001", (simdi_dt - timedelta(days=200)).isoformat(timespec="seconds"), pid)).lastrowid
        denetime_yaz(c, pid, "DENEME_ORTAMI_KURULDU", None, {"adet": adet})
        zamanlar = sorted(simdi_dt - timedelta(days=random.uniform(1, 180)) for _ in range(adet))
        for z in zamanlar:
            zs = z.isoformat(timespec="seconds")
            iid = c.execute("INSERT INTO islem(hasta_id, personel_id, olusturma, notlar) VALUES(?,?,?,?)",
                            (hid, pid, zs, "DENEME KAYDI")).lastrowid
            for ilac in random.sample(DENEME_ILACLAR, random.randint(1, 3)):
                c.execute("INSERT INTO islem_kalem(islem_id, ilac_adi, adet) VALUES(?,?,?)", (iid, ilac, random.randint(1, 2)))
            onay = (z + timedelta(minutes=random.randint(1, 5))).isoformat(timespec="seconds")
            tuz = secrets.token_hex(16)
            c.execute("INSERT INTO otp(islem_id, telefon, mesaj, kod_tuz, kod_hash, gonderim, gonderim_ts, son_gecerlilik_ts,"
                      " durum, saglayici, saglayici_ref) VALUES(?,?,?,?,?,?,?,?,'kullanildi','sahte','DENEME')",
                      (iid, "5000000001", "DENEME KAYDI (SMS gonderilmedi)", tuz, sha256(tuz + "deneme"), zs, z.timestamp(),
                       z.timestamp() + 300))
            c.execute("UPDATE islem SET durum='onaylandi', onay_zamani=?, onaylayan_id=?, onay_ad=?, onay_telefon=? WHERE id=?",
                      (onay, pid, "Nikan (DENEME)", "5000000001", iid))
            denetime_yaz(c, pid, "DENEME_KAYDI", iid, {"not": "Deneme için otomatik oluşturuldu, gerçek değil"})
        c.commit()
    finally:
        c.close()


@route("POST", "/api/deneme/ac", yonetici=True)
def api_deneme_ac(ctx, con):
    if DENEME:
        raise ApiHata("Zaten deneme ortamındasınız.")
    if not EXE_YOLU:
        raise ApiHata("Deneme ortamı sadece exe programında açılabilir.")
    deneme_verisi_olustur(con)
    denetime_yaz(con, ctx["personel"]["id"], "DENEME_ORTAMINA_GECILDI", None, {})
    con.commit()
    try:
        os.remove(DENEME_SIL_ISARETI)
    except OSError:
        pass
    _programi_yeniden_ac(None, deneme=True)  # oturum aktarılmaz: deneme ortamında yeniden giriş yapılır
    return {"ok": True}


@route("POST", "/api/deneme/kapat")
def api_deneme_kapat(ctx, con):
    if not DENEME:
        raise ApiHata("Deneme ortamında değilsiniz.")
    if not EXE_YOLU:
        raise ApiHata("Program yeniden başlatılamıyor.")
    with open(DENEME_SIL_ISARETI, "w", encoding="utf-8") as f:
        f.write(simdi())
    _programi_yeniden_ac(None, deneme=False)  # oturum aktarılmaz: gerçek kayıtlara şifreyle girilir
    return {"ok": True}


def deneme_artiklarini_sil():
    """Gerçek ortama dönüldüğünde deneme klasörünü siler (deneme programı kapandıktan sonra)."""
    if DENEME or not os.path.exists(DENEME_SIL_ISARETI):
        return
    for _ in range(20):
        shutil.rmtree(DENEME_DIR, ignore_errors=True)
        if not os.path.exists(DENEME_DIR):
            break
        time.sleep(0.5)
    try:
        os.remove(DENEME_SIL_ISARETI)
    except OSError:
        pass


@route("POST", "/api/guncelleme/geri_don", yonetici=True)
def api_geri_don(ctx, con):
    if not GUNCELLEME_KILIDI.acquire(blocking=False):
        raise ApiHata("Şu anda güncelleme yapılıyor. Biraz sonra tekrar deneyin.")
    try:
        try:
            eski_surume_don("Yönetici önceki sürüme döndü.", yeniden_ac=False)
        except Exception as e:
            denetime_yaz(con, ctx["personel"]["id"], "SURUM_GERI_ALMA_BASARISIZ", None, {"surum": SURUM, "hata": str(e)[:200]})
            con.commit()
            raise
        # 1.0.36: "geri alındı" kaydı ancak dosya değişimi başarıyla bittikten sonra yazılır
        denetime_yaz(con, ctx["personel"]["id"], "SURUM_GERI_ALINDI", None, {"surum": SURUM})
        con.commit()
        _programi_yeniden_ac()
    finally:
        GUNCELLEME_KILIDI.release()
    return {"ok": True}


def uyar(mesaj):
    """Konsolu olmayan exe'de kullanıcıya pencereyle haber verir."""
    print(mesaj)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, mesaj, "Veresiye Onay", 0x30)
        except Exception:
            pass


def _edge_yolu():
    for kok in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if kok:
            yol = os.path.join(kok, "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.isfile(yol):
                return yol
    return None


def pencere_ac(adres, srv=None):
    """Programı kendi penceresinde açar. Sırayla: pywebview penceresi, Edge uygulama penceresi, normal tarayıcı.
    pywebview penceresi kapanınca program da kapanır. True dönerse pencere kapanmıştır."""
    # 1.0.40: bilgisayarda Fiddler gibi bir vekil (proxy) programı kuruluysa, programın kendi penceresi ona takılmasın
    # (kendi bilgisayarımızdaki adrese doğrudan bağlanılır)
    ek = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    if "--no-proxy-server" not in ek:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (ek + " --no-proxy-server").strip()
    try:
        import webview  # pywebview (exe yapılırken pakete eklenir)
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
        except Exception:
            pass
        webview.create_window(f"{CFG.get('genel', 'eczane_adi')} · Veresiye Onay", adres,
                              width=1280, height=880, min_size=(900, 600))
        webview.start()
        return True
    except Exception as e:
        print("Pencere açılamadı, Edge/tarayıcı deneniyor:", e)
    edge = _edge_yolu() if os.name == "nt" else None
    if edge:
        import subprocess
        subprocess.Popen([edge, f"--app={adres}", "--window-size=1280,880", "--no-proxy-server",
                          "--user-data-dir=" + os.path.join(VERI_DIR, "pencere_ayarlari")])
    else:
        webbrowser.open(adres)
    return False


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    port = CFG.getint("genel", "port")
    host = "0.0.0.0" if DIS_ERISIM else "127.0.0.1"
    adres = f"http://127.0.0.1:{port}"
    if guncelleme_acilis_kontrolu():
        time.sleep(2)
        return
    srv = None
    bitis = time.time() + (20 if "--bekle" in sys.argv else 0)  # yeniden başlatmada eski pencerenin kapanmasını bekle
    while srv is None:
        try:
            srv = Sunucu((host, port), Isleyici)
        except OSError:
            if time.time() < bitis:
                time.sleep(0.5)
                continue
            # Portta gerçekten bu program mı çalışıyor? Başka bir program olabilir: o zaman pencere açılmaz
            try:
                with urllib.request.urlopen(adres + "/api/durum", timeout=5) as r:
                    bizim = json.loads(r.read()).get("uygulama") == "VeresiyeOnay"
            except Exception:
                bizim = False
            if bizim:
                print("Program zaten açık. Pencereyi açıyorum:", adres)
                pencere_ac(adres)
            else:
                uyar(f"{port} numaralı kapı (port) başka bir program tarafından kullanılıyor. Veresiye programı açılamadı. "
                     "Bilgisayarı yeniden başlatıp tekrar deneyin; düzelmezse bize haber verin.")
            return
    try:
        db_hazirla()
    except Exception as e:
        # yeni sürüm kayıtları açamazsa hemen eski sürüme dön
        gd = _gdurum_oku()
        if EXE_YOLU and gd.get("durum") == "deneniyor" and gd.get("yeni_surum") == SURUM:
            srv.server_close()
            eski_surume_don(f"Yeni sürüm kayıtları açamadı: {e}")
            time.sleep(2)
            return
        raise
    db_saglik_kontrol()
    threading.Thread(target=deneme_artiklarini_sil, daemon=True).start()
    threading.Thread(target=yedek_dongusu, daemon=True).start()
    threading.Thread(target=eposta_dongusu, daemon=True).start()
    threading.Thread(target=gelen_bilgi_dongusu, daemon=True).start()
    threading.Thread(target=guncelleme_dongusu, daemon=True).start()
    threading.Thread(target=guncelleme_basarili, args=(adres,), daemon=True).start()
    print("=" * 60)
    print(f" Eczane Veresiye Onay Programı çalışıyor (sürüm {SURUM})")
    print(f" Adres: {adres}")
    print(f" SMS modu: {CFG.get('sms', 'saglayici')}" + ("  (TEST: SMS gitmez!)" if test_modu() else ""))
    print("=" * 60)
    if "--tarayici-acma" in sys.argv:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    devir = os.environ.pop("VERESIYE_DEVIR", "")
    acilis = adres + (f"/?devir={urllib.parse.quote(devir)}" if devir else "")
    if pencere_ac(acilis, srv):
        srv.shutdown()  # program penceresi kapatıldı
        return
    # Edge/tarayıcı ile açıldıysa sunucu bu pencere (veya arka plan) açık kaldıkça çalışır
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
