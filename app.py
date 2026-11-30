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
    return f"0{d[0:3]} {d[3:6]} {d[6:8]} {d[8:10]}" if d and len(d) == 10 else (d or "")


class ApiHata(Exception):
    def __init__(self, mesaj, kod=400):
        super().__init__(mesaj)
        self.mesaj = mesaj
        self.kod = kod


def ayarlari_yukle():
    if not os.path.exists(CFG_PATH):
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            f.write(VARSAYILAN_AYARLAR)
    c = configparser.ConfigParser()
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
  notlar TEXT, ithal_id INTEGER, eski_no INTEGER);

CREATE TABLE IF NOT EXISTS islem_kalem(
  id INTEGER PRIMARY KEY, islem_id INTEGER NOT NULL REFERENCES islem(id),
  barkod TEXT, ilac_adi TEXT NOT NULL, adet INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS otp(
  id INTEGER PRIMARY KEY, islem_id INTEGER NOT NULL REFERENCES islem(id),
  telefon TEXT NOT NULL, mesaj TEXT NOT NULL,
  kod_tuz TEXT NOT NULL, kod_hash TEXT NOT NULL,
  gonderim TEXT NOT NULL, gonderim_ts REAL NOT NULL, son_gecerlilik_ts REAL NOT NULL,
  deneme INTEGER NOT NULL DEFAULT 0,
  durum TEXT NOT NULL DEFAULT 'aktif',      -- aktif | kullanildi | gecersiz
  saglayici TEXT, saglayici_ref TEXT, saglayici_yanit TEXT,
  teslim_durumu TEXT, teslim_zamani TEXT);

-- Başka bir kayıt dosyasından birleştirilen veriler
CREATE TABLE IF NOT EXISTS ithal(
  id INTEGER PRIMARY KEY, zaman TEXT NOT NULL, kaynak TEXT NOT NULL, kaynak_son_hash TEXT NOT NULL,
  kaynak_zincir_saglam INTEGER NOT NULL, ozet TEXT NOT NULL);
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
  personel_id INTEGER REFERENCES personel(id), notu TEXT, tutar TEXT);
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

-- Borçtan düşme / düzeltme talepleri: hasta SMS koduyla onaylamadan hiçbir ödeme yazılmaz
CREATE TABLE IF NOT EXISTS odeme_talep(
  id INTEGER PRIMARY KEY, hasta_id INTEGER NOT NULL REFERENCES hasta(id), personel_id INTEGER, olusturma TEXT NOT NULL,
  plan TEXT NOT NULL, telefon TEXT NOT NULL, mesaj TEXT, kod_tuz TEXT NOT NULL, kod_hash TEXT NOT NULL,
  gonderim_ts REAL NOT NULL, son_gecerlilik_ts REAL NOT NULL, sms_sayisi INTEGER NOT NULL DEFAULT 1,
  deneme INTEGER NOT NULL DEFAULT 0, durum TEXT NOT NULL DEFAULT 'aktif', saglayici TEXT, saglayici_ref TEXT,
  onay_zamani TEXT);

-- Borçtan düşmeyi geri almak için hastaya giden onay kodları
CREATE TABLE IF NOT EXISTS geri_alma_kod(
  id INTEGER PRIMARY KEY, islem_id INTEGER NOT NULL REFERENCES islem(id), sebep TEXT NOT NULL, telefon TEXT NOT NULL,
  mesaj TEXT, kod_tuz TEXT NOT NULL, kod_hash TEXT NOT NULL, gonderim TEXT NOT NULL, gonderim_ts REAL NOT NULL,
  son_gecerlilik_ts REAL NOT NULL, deneme INTEGER NOT NULL DEFAULT 0, durum TEXT NOT NULL DEFAULT 'aktif',
  personel_id INTEGER, saglayici TEXT, saglayici_ref TEXT);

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
-- Onaylanmış işlemde sadece borçtan düşme bilgileri değişebilir
CREATE TRIGGER IF NOT EXISTS islem_onay_kilidi BEFORE UPDATE ON islem
  WHEN OLD.durum = 'onaylandi' AND (NEW.durum IS NOT OLD.durum OR NEW.hasta_id IS NOT OLD.hasta_id
    OR NEW.personel_id IS NOT OLD.personel_id OR NEW.olusturma IS NOT OLD.olusturma
    OR NEW.onay_zamani IS NOT OLD.onay_zamani OR NEW.onaylayan_id IS NOT OLD.onaylayan_id
    OR NEW.notlar IS NOT OLD.notlar)
  BEGIN SELECT RAISE(ABORT, 'Onaylanmis islem degistirilemez'); END;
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
CREATE TRIGGER IF NOT EXISTS otp_kilidi BEFORE UPDATE ON otp
  WHEN OLD.durum = 'kullanildi' AND (NEW.durum IS NOT OLD.durum OR NEW.telefon IS NOT OLD.telefon
    OR NEW.mesaj IS NOT OLD.mesaj OR NEW.gonderim IS NOT OLD.gonderim OR NEW.kod_hash IS NOT OLD.kod_hash
    OR NEW.saglayici_ref IS NOT OLD.saglayici_ref OR NEW.islem_id IS NOT OLD.islem_id)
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


def yedek_al():
    """Çalışırken de tutarlı kopya alan SQLite yedekleme. Son 60 yedeği tutar."""
    if not os.path.exists(DB_PATH):
        return None
    os.makedirs(YEDEK_DIR, exist_ok=True)
    ad = "veresiye_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    hedef, n = os.path.join(YEDEK_DIR, ad + ".db"), 1
    while os.path.exists(hedef):  # aynı saniyede ikinci yedek öncekinin üzerine yazmasın
        n += 1
        hedef = os.path.join(YEDEK_DIR, f"{ad}_{n}.db")
    with LOCK:
        kaynak = baglan()
        hedef_con = sqlite3.connect(hedef)
        kaynak.backup(hedef_con)
        hedef_con.close()
        kaynak.close()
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
        shutil.copy2(dosya, os.path.join(hedef_dir, os.path.basename(dosya)))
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
    except Exception as e:
        DB_SAGLIK.update(dosya=f"okunamadı: {e}", zincir_saglam=False, zincir_mesaj=str(e))


DB_SAGLIK = {"dosya": "ok", "zincir_saglam": True, "zincir_mesaj": ""}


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


def db_hazirla(yedekle=True):
    if yedekle:
        yedek_al()
    con = baglan()
    # eski sürümden gelen veritabanına yeni sütunları ekle
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='hasta'").fetchone():
        _kolon_ekle(con, "hasta", "tc_kimlik", "TEXT")
        _kolon_ekle(con, "hasta", "kimlik_goruldu", "INTEGER NOT NULL DEFAULT 0")
        _kolon_ekle(con, "otp", "teslim_durumu", "TEXT")
        _kolon_ekle(con, "otp", "teslim_zamani", "TEXT")
        _kolon_ekle(con, "islem", "ithal_id", "INTEGER")
        _kolon_ekle(con, "islem", "eski_no", "INTEGER")
        _kolon_ekle(con, "hasta", "aktif", "INTEGER NOT NULL DEFAULT 1")
    con.executescript(SEMA)
    _kolon_ekle(con, "kismi_odeme", "tutar", "TEXT")  # 1.0.15 öncesi kısmi ödeme tablosu
    con.commit()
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
def sms_gonder(telefon, mesaj):
    """(basarili, saglayici_ref, ham_yanit) döndürür. telefon: 5XXXXXXXXX"""
    s = CFG.get("sms", "saglayici").strip().lower()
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


def _http_json(url, veri, basliklar):
    req = urllib.request.Request(url, data=json.dumps(veri, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json", **basliklar}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.read().decode("utf-8", "replace") or f"HTTP {e.code}"
    except Exception as e:  # ağ hatası
        raise ApiHata(f"SMS sağlayıcısına bağlanılamadı: {e}", 502)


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


def sms_metni(eczane, kalemler, kod, islem_id):
    # Hastanın neyi onayladığını tam görmesi için TÜM ilaçlar yazılır (uzun listede SMS birden fazla parça olabilir)
    liste = ", ".join(f"{k['ilac_adi']}" + (f" x{k['adet']}" if k["adet"] > 1 else "") for k in kalemler)
    return (f"{eczane} veresiye no {islem_id}: {liste}. Onay kodunuz: {kod} . "
            f"Bu kodu eczane personeline soylemeniz, bu ilaclari veresiye (borc) aldiginizi onayladiginiz anlamina gelir.")


def kod_gonder(con, islem, personel_id):
    kalemler = [dict(r) for r in con.execute("SELECT * FROM islem_kalem WHERE islem_id=?", (islem["id"],))]
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (islem["hasta_id"],)).fetchone()
    con.execute("UPDATE otp SET durum='gecersiz' WHERE islem_id=? AND durum='aktif'", (islem["id"],))
    kod = f"{secrets.randbelow(1_000_000):06d}"
    tuz = secrets.token_hex(16)
    mesaj = sms_metni(CFG.get("genel", "eczane_adi"), kalemler, kod, islem["id"])
    ok, ref, ham = sms_gonder(hasta["telefon"], mesaj)
    sure = CFG.getint("sms", "kod_suresi_dakika") * 60
    t = time.time()
    maskeli = mesaj.replace(kod, "******")
    cur = con.execute(
        "INSERT INTO otp(islem_id, telefon, mesaj, kod_tuz, kod_hash, gonderim, gonderim_ts, son_gecerlilik_ts,"
        " durum, saglayici, saglayici_ref, saglayici_yanit) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (islem["id"], hasta["telefon"], maskeli, tuz, sha256(tuz + kod), simdi(), t, t + sure,
         "aktif" if ok else "gecersiz", CFG.get("sms", "saglayici"), ref, ham[:2000]))
    denetime_yaz(con, personel_id, "SMS_KODU_GONDERILDI" if ok else "SMS_GONDERILEMEDI", islem["id"], {
        "otp_id": cur.lastrowid, "telefon": hasta["telefon"], "mesaj": maskeli,
        "saglayici": CFG.get("sms", "saglayici"), "saglayici_ref": ref})
    con.commit()
    if not ok:
        raise ApiHata("SMS gönderilemedi. Sağlayıcı yanıtı: " + ham[:300], 502)
    sonuc = {"gonderildi": True, "telefon": telefon_goster(hasta["telefon"]), "sure_dakika": sure // 60}
    if test_modu():
        sonuc["test_kodu"] = kod
    return sonuc


# ----------------------------------------------------------------- sorgular
def islem_ozet(con, r):
    d = dict(r)
    d["kalemler"] = [dict(k) for k in con.execute(
        "SELECT barkod, ilac_adi, adet FROM islem_kalem WHERE islem_id=? ORDER BY id", (r["id"],))]
    d["telefon_g"] = telefon_goster(d.get("telefon"))
    d["kismi_odemeler"] = [dict(k) for k in con.execute(
        "SELECT k.id, k.zaman, k.notu, k.tutar, p.ad AS personel_adi, ki.zaman AS iptal_zamani, ki.sebep AS iptal_sebep "
        "FROM kismi_odeme k LEFT JOIN personel p ON p.id=k.personel_id LEFT JOIN kismi_iptal ki ON ki.kismi_id=k.id "
        "WHERE k.islem_id=? ORDER BY k.id", (r["id"],))]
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


def route(method, pattern, giris=True, yonetici=False):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn, giris, yonetici))
        return fn
    return deco


@route("GET", "/api/durum", giris=False)
def api_durum(ctx, con):
    kurulum = con.execute("SELECT COUNT(*) FROM personel").fetchone()[0] == 0
    p = ctx["personel"]
    return {"kurulum_gerekli": kurulum, "eczane_adi": CFG.get("genel", "eczane_adi"),
            "sms_saglayici": CFG.get("sms", "saglayici"), "test_modu": test_modu(), "deneme": DENEME,
            "yeniden_baslatabilir": bool(EXE_YOLU),
            "db_saglik": DB_SAGLIK if p else {"dosya": DB_SAGLIK["dosya"], "zincir_saglam": DB_SAGLIK["zincir_saglam"]},
            "oturum_dakika": OTURUM_SURESI // 60,
            "personel": {"id": p["id"], "ad": p["ad"], "yonetici": bool(p["yonetici"])} if p else None,
            "personeller": [dict(r) for r in con.execute("SELECT id, ad FROM personel WHERE aktif=1 ORDER BY ad")]}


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
    if not kurulum and not (ctx["personel"] and ctx["personel"]["yonetici"]):
        raise ApiHata("Bu işlem için yönetici girişi gerekli.", 403)
    if not _iceri_alinabilir(con):
        raise ApiHata("Bu programda zaten veresiye işlemleri var; üzerine eski kayıt alınamaz. Bize yazın, birleştirelim.")
    yol = ctx["veri"].get("yol") or ""
    if os.path.basename(yol) != "veresiye.db" or not os.path.isfile(yol) or not _db_ozet(yol):
        raise ApiHata("Seçilen dosya okunamadı.")
    con.close()
    yedek_al()  # şimdiki (boş) kayıtların yedeği
    kaynak = sqlite3.connect(f"file:{yol}?mode=ro", uri=True)
    hedef = sqlite3.connect(DB_PATH)
    kaynak.backup(hedef)  # eski dosya olduğu gibi kopyalanır, kendisi değişmez
    kaynak.close()
    hedef.close()
    # eski klasörde SMS ayarı yapılmışsa ve burada hâlâ test modundaysa ayarları da al
    eski_ayar = os.path.join(os.path.dirname(yol), "ayarlar.ini")
    ayar_alindi = False
    if os.path.isfile(eski_ayar) and test_modu():
        c = configparser.ConfigParser()
        c.read(eski_ayar, encoding="utf-8")
        if c.get("sms", "saglayici", fallback="sahte").strip().lower() != "sahte":
            shutil.copy2(eski_ayar, CFG_PATH)
            ayar_alindi = True
    db_hazirla(yedekle=False)
    c2 = baglan()
    denetime_yaz(c2, None, "ESKI_KAYITLAR_ALINDI", None, {"kaynak": yol})
    c2.commit()
    c2.close()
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


@route("POST", "/api/eski_kayit_birlestir", yonetici=True)
def api_eski_kayit_birlestir(ctx, con):
    """Başka bir kayıt dosyasındaki hastaları, ilaçları ve veresiye işlemlerini mevcut kayıtlara EKLER.
    Hiçbir mevcut kayıt silinmez/değişmez. Kaynağın denetim zinciri birebir saklanır ve bu programın
    zincirine kaynağın son özeti (hash) yazılarak bağlanır."""
    yol = ctx["veri"].get("yol") or ""
    if os.path.basename(yol) != "veresiye.db" or not os.path.isfile(yol) or not _db_ozet(yol):
        raise ApiHata("Seçilen dosya okunamadı.")
    if os.path.normcase(os.path.abspath(yol)) == os.path.normcase(os.path.abspath(DB_PATH)):
        raise ApiHata("Bu, programın şu anki kayıt dosyası.")
    k = sqlite3.connect(f"file:{yol}?mode=ro", uri=True)
    k.row_factory = sqlite3.Row
    try:
        kden = k.execute("SELECT * FROM denetim ORDER BY id").fetchall()
        saglam, son_hash = _zincir_dogrula_rows(kden)
        if con.execute("SELECT 1 FROM ithal WHERE kaynak_son_hash=?", (son_hash,)).fetchone():
            raise ApiHata("Bu kayıtlar daha önce eklenmiş.")
        con.commit()
        yedek_al()  # birleştirmeden önceki halin yedeği
        pid = ctx["personel"]["id"]
        cur = con.execute("INSERT INTO ithal(zaman, kaynak, kaynak_son_hash, kaynak_zincir_saglam, ozet) VALUES(?,?,?,?,?)",
                          (simdi(), yol, son_hash, 1 if saglam else 0, "{}"))
        iid = cur.lastrowid
        # personel: aynı ad varsa ona eşle, yoksa eski şifresiyle ekle
        pmap, padi = {}, {}
        for p in k.execute("SELECT * FROM personel"):
            padi[p["id"]] = p["ad"]
            var = con.execute("SELECT id FROM personel WHERE lower(ad)=lower(?)", (p["ad"],)).fetchone()
            if var:
                pmap[p["id"]] = var[0]
            else:
                pmap[p["id"]] = con.execute(
                    "INSERT INTO personel(ad, pin_tuz, pin_hash, yonetici, aktif, olusturma) VALUES(?,?,?,?,?,?)",
                    (p["ad"], p["pin_tuz"], p["pin_hash"], p["yonetici"], p["aktif"], p["olusturma"])).lastrowid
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
                    " VALUES(?,?,?,?,?,?,?)", (h["ad_soyad"], h["telefon"], h.get("aydinlatma_zamani"), h["olusturma"],
                                               P(h.get("olusturan_id")), h.get("tc_kimlik"), h.get("kimlik_goruldu") or 0)).lastrowid
        for i in k.execute("SELECT * FROM ilac"):
            con.execute("INSERT OR IGNORE INTO ilac(barkod, ad) VALUES(?,?)", (i["barkod"], i["ad"]))
        # işlemler (orijinal tarih ve personel bilgileriyle)
        imap = {}
        for i in k.execute("SELECT * FROM islem ORDER BY id"):
            i = dict(i)
            yeni = con.execute(
                "INSERT INTO islem(hasta_id, personel_id, durum, olusturma, notlar, ithal_id, eski_no) VALUES(?,?,?,?,?,?,?)",
                (hmap[i["hasta_id"]], P(i["personel_id"]), "bekliyor", i["olusturma"], i.get("notlar"), iid, i["id"])).lastrowid
            imap[i["id"]] = yeni
            for kl in k.execute("SELECT * FROM islem_kalem WHERE islem_id=? ORDER BY id", (i["id"],)):
                con.execute("INSERT INTO islem_kalem(islem_id, barkod, ilac_adi, adet) VALUES(?,?,?,?)",
                            (yeni, kl["barkod"], kl["ilac_adi"], kl["adet"]))
            con.execute("UPDATE islem SET durum=?, onay_zamani=?, onaylayan_id=?, odeme_zamani=?, odeme_personel_id=?,"
                        " odeme_notu=?, iptal_zamani=?, iptal_eden_id=? WHERE id=?",
                        (i["durum"], i.get("onay_zamani"), P(i.get("onaylayan_id")), i.get("odeme_zamani"),
                         P(i.get("odeme_personel_id")), i.get("odeme_notu"), i.get("iptal_zamani"),
                         P(i.get("iptal_eden_id")), yeni))
            for o in k.execute("SELECT * FROM otp WHERE islem_id=? ORDER BY id", (i["id"],)):
                o = dict(o)
                con.execute("INSERT INTO otp(islem_id, telefon, mesaj, kod_tuz, kod_hash, gonderim, gonderim_ts,"
                            " son_gecerlilik_ts, deneme, durum, saglayici, saglayici_ref, saglayici_yanit, teslim_durumu,"
                            " teslim_zamani) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (yeni, o["telefon"], o["mesaj"], o["kod_tuz"], o["kod_hash"], o["gonderim"], o["gonderim_ts"],
                             o["son_gecerlilik_ts"], o["deneme"],
                             "gecersiz" if o["durum"] == "aktif" else o["durum"], o["saglayici"], o["saglayici_ref"],
                             o["saglayici_yanit"], o.get("teslim_durumu"), o.get("teslim_zamani")))
        for d in kden:
            con.execute("INSERT INTO ithal_denetim(ithal_id, eski_id, zaman, personel_id, personel_adi, olay, eski_islem_id,"
                        " islem_id, veri, onceki_hash, hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (iid, d["id"], d["zaman"], d["personel_id"], padi.get(d["personel_id"]), d["olay"], d["islem_id"],
                         imap.get(d["islem_id"]), d["veri"], d["onceki_hash"], d["hash"]))
        ozet = {"kaynak": yol, "yeni_hasta": yeni_hasta, "islem": len(imap), "kaynak_denetim_kaydi": len(kden),
                "kaynak_son_hash": son_hash, "kaynak_zincir_saglam": saglam,
                "islem_eslesme": {str(a): b for a, b in imap.items()}}
        con.execute("UPDATE ithal SET ozet=? WHERE id=?", (json.dumps(ozet, ensure_ascii=False), iid))
        denetime_yaz(con, pid, "KAYIT_BIRLESTIRILDI", None, ozet)
        con.commit()
        return ozet
    finally:
        k.close()


@route("POST", "/api/kurulum", giris=False)
def api_kurulum(ctx, con):
    if con.execute("SELECT COUNT(*) FROM personel").fetchone()[0] > 0:
        raise ApiHata("Kurulum zaten yapılmış.")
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


@route("POST", "/api/giris", giris=False)
def api_giris(ctx, con):
    v = ctx["veri"]
    pid = int(v.get("personel_id") or 0)
    d = GIRIS_DENEME.get(pid, [0, 0.0])
    if d[0] >= 5 and time.time() - d[1] < 300:
        raise ApiHata("Çok fazla hatalı şifre. 5 dakika sonra tekrar deneyin.", 429)
    p = con.execute("SELECT * FROM personel WHERE id=? AND aktif=1", (pid,)).fetchone()
    if not p or not hmac.compare_digest(pin_hash(str(v.get("pin") or ""), p["pin_tuz"]), p["pin_hash"]):
        GIRIS_DENEME[pid] = [d[0] + 1, time.time()]
        raise ApiHata("Şifre hatalı.", 401)
    GIRIS_DENEME.pop(pid, None)
    denetime_yaz(con, pid, "GIRIS", None, {})
    con.commit()
    return _oturum_ac(ctx, pid)


@route("POST", "/api/cikis")
def api_cikis(ctx, con):
    SESSIONS.pop(ctx.get("token"), None)
    ctx["cerez"] = ""
    return {"ok": True}


@route("GET", "/api/ilac")
def api_ilac_bul(ctx, con):
    b = (ctx["q"].get("barkod") or "").strip()
    r = con.execute("SELECT * FROM ilac WHERE barkod=?", (b,)).fetchone()
    return {"bulundu": bool(r), "barkod": b, "ad": r["ad"] if r else ""}


@route("POST", "/api/ilac")
def api_ilac_kaydet(ctx, con):
    b = (ctx["veri"].get("barkod") or "").strip()
    ad = (ctx["veri"].get("ad") or "").strip()
    if not b or not ad:
        raise ApiHata("Barkod ve ilaç adı gerekli.")
    con.execute("INSERT INTO ilac(barkod, ad) VALUES(?,?) ON CONFLICT(barkod) DO UPDATE SET ad=excluded.ad", (b, ad))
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
        rows = con.execute(sql + f" WHERE (ara(h.ad_soyad) LIKE ? OR (?<>'' AND h.telefon LIKE ?) OR h.tc_kimlik LIKE ?){aktif}"
                           f" ORDER BY h.ad_soyad LIMIT {sinir}", (f"%{ara_bicim(q)}%", rakam, f"%{rakam.lstrip('0')}%", f"{q}%"))
    else:
        rows = con.execute(sql + f" WHERE 1=1{aktif} ORDER BY h.id DESC LIMIT {sinir}")
    return [dict(r, telefon_g=telefon_goster(r["telefon"])) for r in rows]


@route("POST", r"/api/hasta/(\d+)/duzelt")
def api_hasta_duzelt(ctx, con, hid):
    """Hasta bilgisini düzeltir. Eski ve yeni değerler, yapan personel ve sebeple denetim kaydına yazılır.
    Telefon burada değişmez (yeni numaraya kod gönderilerek değişir)."""
    h = con.execute("SELECT * FROM hasta WHERE id=?", (int(hid),)).fetchone()
    if not h:
        raise ApiHata("Hasta bulunamadı.", 404)
    v = ctx["veri"]
    ad = " ".join((v.get("ad_soyad") or "").split())
    if len(ad) < 3:
        raise ApiHata("Hastanın adını ve soyadını girin.")
    tc = re.sub(r"\D", "", v.get("tc_kimlik") or "") or None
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
    con.execute("UPDATE hasta SET aktif=? WHERE id=?", (aktif, h["id"]))
    denetime_yaz(con, ctx["personel"]["id"], "HASTA_AKTIF" if aktif else "HASTA_PASIF", None,
                 {"hasta_id": h["id"], "sebep": sebep})
    con.commit()
    return {"ok": True}


@route("GET", r"/api/hasta/(\d+)/gecmis")
def api_hasta_gecmis(ctx, con, hid):
    return _hasta_gecmisi(con, int(hid))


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
            sonuc.append({"zaman": r["zaman"], "olay": r["olay"], "personel_adi": r["personel_adi"], "veri": v})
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
    ok, ref, ham = sms_gonder(tel, f"{CFG.get('genel', 'eczane_adi')}: Bu numarayi veresiye kaydiniza tanimlamak icin kod: {kod}")
    if not ok:
        raise ApiHata("SMS gönderilemedi: " + ham[:300], 502)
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
        sonuc.append({"otp_id": o["id"], "durum": durum or ("Rapor alınamadı: " + ham[:200]), "teslim_zamani": zaman})
    con.commit()
    return sonuc


@route("POST", "/api/sifre_degistir")
def api_sifre_degistir(ctx, con):
    p = ctx["personel"]
    v = ctx["veri"]
    if not hmac.compare_digest(pin_hash(str(v.get("eski") or ""), p["pin_tuz"]), p["pin_hash"]):
        raise ApiHata("Mevcut şifre hatalı.")
    _pin_yaz(con, p["id"], str(v.get("yeni") or ""), p["id"], "SIFRE_DEGISTI")
    return {"ok": True}


@route("POST", r"/api/personel/(\d+)/sifre", yonetici=True)
def api_sifre_sifirla(ctx, con, hid):
    _pin_yaz(con, int(hid), str(ctx["veri"].get("pin") or ""), ctx["personel"]["id"], "SIFRE_SIFIRLANDI")
    return {"ok": True}


def _pin_yaz(con, pid, pin, yapan, olay):
    if not re.fullmatch(r"\d{4,8}", pin):
        raise ApiHata("Şifre 4-8 haneli rakam olmalı.")
    tuz = secrets.token_hex(16)
    con.execute("UPDATE personel SET pin_tuz=?, pin_hash=? WHERE id=?", (tuz, pin_hash(pin, tuz), pid))
    denetime_yaz(con, yapan, olay, None, {"personel_id": pid})
    con.commit()


@route("GET", "/api/yedek", yonetici=True)
def api_yedek_indir(ctx, con):
    yol = yedek_al()
    denetime_yaz(con, ctx["personel"]["id"], "YEDEK_INDIRILDI", None, {"dosya": os.path.basename(yol)})
    con.commit()
    with open(yol, "rb") as f:
        return ("DOSYA", f.read(), os.path.basename(yol))


def _ayar_yaz(bolum, anahtar, deger):
    """ayarlar.ini'de tek bir değeri değiştirir (yorumlar korunur); yoksa bölümün altına ekler."""
    with open(CFG_PATH, encoding="utf-8") as f:
        metin = f.read()
    desen = re.compile(rf"^(\s*{re.escape(anahtar)}\s*=).*$", re.M)
    if desen.search(metin):
        metin = desen.sub(lambda m: m.group(1) + " " + deger, metin, count=1)
    elif re.search(rf"^\[{re.escape(bolum)}\]\s*$", metin, re.M):
        metin = re.sub(rf"^(\[{re.escape(bolum)}\]\s*)$", lambda m: m.group(1) + f"\n{anahtar} = {deger}", metin, count=1, flags=re.M)
    else:
        metin += f"\n[{bolum}]\n{anahtar} = {deger}\n"
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        f.write(metin)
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
            dosyalar = sorted((f for f in os.listdir(k) if re.fullmatch(r"veresiye_\d{8}_\d{6}(_\d+)?\.db", f)), reverse=True)
        except OSError:
            continue
        for f in dosyalar[:30]:
            oz = _db_ozet(os.path.join(k, f)) or {}
            liste.append({"yol": os.path.join(k, f), "ad": f, "yer": "Bu bilgisayar" if i == 0 else "İkinci yedek klasörü",
                          "hasta": oz.get("hasta"), "islem": oz.get("islem"), "son_kayit": oz.get("son_kayit")})
    return {"yedekler": liste, "ek_klasor": ek_yedek_klasoru(), "ek_durum": EK_YEDEK, "yedek_klasoru": YEDEK_DIR,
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


@route("POST", "/api/yedek_geri_yukle", yonetici=True)
def api_yedek_geri_yukle(ctx, con):
    """Seçilen yedeği kayıt dosyasının yerine koyar. Önce şimdiki hâlin yedeği alınır (geri dönülebilsin)."""
    yol = ctx["veri"].get("yol") or ""
    kl = [os.path.normcase(os.path.abspath(k)) for k in _yedek_klasorleri()]
    if (os.path.normcase(os.path.dirname(os.path.abspath(yol))) not in kl
            or not re.fullmatch(r"veresiye_\d{8}_\d{6}(_\d+)?\.db", os.path.basename(yol)) or not os.path.isfile(yol)):
        raise ApiHata("Yedek dosyası bulunamadı.")
    try:
        k = sqlite3.connect(f"file:{yol}?mode=ro", uri=True)
        k.row_factory = sqlite3.Row
        sag = k.execute("PRAGMA quick_check").fetchone()[0]
        z = denetimi_dogrula(k)
        k.close()
    except Exception as e:
        raise ApiHata(f"Bu yedek okunamadı: {e}")
    if sag != "ok":
        raise ApiHata("Bu yedek dosyası da bozuk. Daha eski bir yedek seçin.")
    pid, ad = ctx["personel"]["id"], ctx["personel"]["ad"]
    onceki = _db_ozet(DB_PATH)
    con.commit()
    con.close()
    onceki_yedek = yedek_al()
    kaynak = sqlite3.connect(f"file:{yol}?mode=ro", uri=True)
    hedef = sqlite3.connect(DB_PATH)
    kaynak.backup(hedef)
    kaynak.close()
    hedef.close()
    db_hazirla(yedekle=False)
    c2 = baglan()
    denetime_yaz(c2, pid if c2.execute("SELECT 1 FROM personel WHERE id=?", (pid,)).fetchone() else None,
                 "YEDEKTEN_GERI_YUKLENDI", None, {"yedek": os.path.basename(yol), "yapan": ad,
                 "onceki_hal_yedegi": os.path.basename(onceki_yedek or ""), "onceki_ozet": onceki,
                 "yedek_zinciri_saglam": z["saglam"]})
    c2.commit()
    c2.close()
    db_saglik_kontrol()
    SESSIONS.clear()
    ctx["cerez"] = ""
    return {"ok": True}


@route("POST", "/api/islem")
def api_islem_ac(ctx, con):
    v = ctx["veri"]
    pid = ctx["personel"]["id"]
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (int(v.get("hasta_id") or 0),)).fetchone()
    if not hasta:
        raise ApiHata("Önce hastayı seçin.")
    if not hasta["aktif"]:
        raise ApiHata("Bu hasta pasife alınmış. Hastalar ekranından tekrar aktif yapabilirsiniz.")
    kalemler = []
    for k in v.get("kalemler") or []:
        ad = (k.get("ilac_adi") or "").strip()
        adet = int(k.get("adet") or 1)
        if not ad or adet < 1 or adet > 999:
            raise ApiHata("İlaç listesinde adı ya da adedi hatalı bir satır var.")
        kalemler.append(((k.get("barkod") or "").strip() or None, ad, adet))
    if not kalemler:
        raise ApiHata("En az bir ilaç okutun.")
    cur = con.execute("INSERT INTO islem(hasta_id, personel_id, olusturma, notlar) VALUES(?,?,?,?)",
                      (hasta["id"], pid, simdi(), (v.get("notlar") or "").strip() or None))
    iid = cur.lastrowid
    for b, ad, adet in kalemler:
        con.execute("INSERT INTO islem_kalem(islem_id, barkod, ilac_adi, adet) VALUES(?,?,?,?)", (iid, b, ad, adet))
    denetime_yaz(con, pid, "VERESIYE_ACILDI", iid, {
        "hasta_id": hasta["id"], "ad_soyad": hasta["ad_soyad"], "telefon": hasta["telefon"],
        "kalemler": [{"barkod": b, "ilac_adi": a, "adet": n} for b, a, n in kalemler]})
    con.commit()
    islem = con.execute("SELECT * FROM islem WHERE id=?", (iid,)).fetchone()
    try:
        sonuc = kod_gonder(con, islem, pid)
    except ApiHata as e:
        return {"islem_id": iid, "gonderildi": False, "hata": e.mesaj}
    sonuc["islem_id"] = iid
    return sonuc


@route("POST", r"/api/islem/(\d+)/kod_gonder")
def api_kod_tekrar(ctx, con, iid):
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
    sonuc = kod_gonder(con, islem, ctx["personel"]["id"])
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
    con.execute("UPDATE otp SET deneme=?, durum='kullanildi' WHERE id=?", (deneme, o["id"]))
    con.execute("UPDATE islem SET durum='onaylandi', onay_zamani=?, onaylayan_id=? WHERE id=?", (zaman, pid, islem["id"]))
    h = denetime_yaz(con, pid, "HASTA_KOD_ILE_ONAYLADI", islem["id"], {
        "otp_id": o["id"], "telefon": o["telefon"], "sms_gonderim": o["gonderim"],
        "saglayici": o["saglayici"], "saglayici_ref": o["saglayici_ref"], "onay_zamani": zaman})
    con.commit()
    return {"ok": True, "islem_id": islem["id"], "onay_zamani": zaman, "denetim_hash": h,
            "sms_metni": o["mesaj"], "sms_telefon": telefon_goster(o["telefon"]), "sms_gonderim": o["gonderim"]}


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
        return str(iso or "")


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
    return {"gonderildi": ok, "mesaj": mesaj, "telefon": telefon_goster(hasta["telefon"]), "hata": None if ok else ham[:300]}


def odeme_plani_coz(con, veri):
    """Ekranda seçilen ödeme planını doğrular. kalemler: [{id, tur: tam|kismi, tutar}], geri_ac: [id] (düzeltme).
    Hepsi aynı hastanın olmalı. Döner: (hasta_id, tamlar, kismiler{id: kuruş}, geri_aclar)."""
    try:
        kalemler = [(int(k["id"]), k.get("tur") or "tam", k.get("tutar")) for k in (veri.get("kalemler") or [])]
        geri_ac = sorted({int(x) for x in (veri.get("geri_ac") or [])})
        kismi_iptal = sorted({int(x) for x in (veri.get("kismi_iptal") or [])})
    except (TypeError, ValueError, KeyError):
        raise ApiHata("Geçersiz seçim.")
    if not kalemler and not geri_ac and not kismi_iptal:
        raise ApiHata("Hiçbir kayıt seçilmedi.")
    if len({k[0] for k in kalemler}) != len(kalemler) or set(geri_ac) & {k[0] for k in kalemler}:
        raise ApiHata("Aynı kayıt iki kez seçilmiş.")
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
    for i in geri_ac:
        x = con.execute("SELECT * FROM islem WHERE id=?", (i,)).fetchone()
        if not x or not x["odeme_zamani"]:
            raise ApiHata(f"{i} numaralı kayıt borçtan düşülmemiş, geri açılamaz.")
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
        iptaller[k] = (x["islem_id"], x["tutar"])
    if len(hastalar) != 1:
        raise ApiHata("Bütün kayıtlar aynı hastanın olmalı.")
    return hastalar.pop(), sorted(tamlar), kismiler, geri_ac, iptaller


def odeme_sms_metni(eczane, tamlar, kismiler, geri_ac, kod, iptaller=None):
    """Hastaya giden onay SMS'i. Kısa tutulabiliyorsa kayıt numaraları da yazılır."""
    no = lambda l: ", ".join(str(i) for i in l)
    toplam = tutar_bicim(sum(kismiler.values())) if kismiler else ""
    son = f"Onayliyorsaniz kodu eczane personeline soyleyin: {kod} . Kabul etmiyorsaniz soylemeyin."
    iptaller = iptaller or {}
    parca = []
    if iptaller:
        parca.append("geri alinacak kismi odeme: " + ", ".join(f"no {i}: {t or '-'}" for i, t in sorted(iptaller.values())))
    if geri_ac:
        parca.append(f"tekrar acik borc yapilacak veresiye no: {no(geri_ac)}")
    if tamlar:
        parca.append(f"tamamen kapanacak veresiye no: {no(tamlar)}")
    if kismiler:
        parca.append("kismi odeme: " + ", ".join(f"no {i}: {tutar_bicim(k)}" for i, k in sorted(kismiler.items())))
    uzun = f"{eczane}: Odemeniz icin {'; '.join(parca)}. {son}"
    if len(uzun) <= 300:
        return uzun
    parca = []
    if iptaller:
        parca.append(f"{len(iptaller)} kismi odeme geri alinacak")
    if geri_ac:
        parca.append(f"{len(geri_ac)} veresiye tekrar acik borc yapilacak")
    if tamlar:
        parca.append(f"{len(tamlar)} veresiye kapanacak")
    if kismiler:
        parca.append(f"{len(kismiler)} veresiyeye toplam {toplam} kismi odeme yazilacak")
    return f"{eczane}: Odemeniz ile {', '.join(parca)}. {son}"


def _odeme_kodu_gonder(con, talep_id, hasta, plan, pid):
    kod = f"{secrets.randbelow(1_000_000):06d}"
    tuz = secrets.token_hex(16)
    kismiler = {int(k): v for k, v in plan["kismi"].items()}
    iptaller = {int(k): tuple(v) for k, v in plan.get("kismi_iptal", {}).items()}
    mesaj = odeme_sms_metni(CFG.get("genel", "eczane_adi"), plan["tam"], kismiler, plan["geri_ac"], kod, iptaller)
    ok, ref, ham = sms_gonder(hasta["telefon"], mesaj)
    if not ok:
        denetime_yaz(con, pid, "SMS_GONDERILEMEDI", None, {"amac": "odeme_onayi", "hasta_id": hasta["id"], "yanit": ham[:300]})
        con.commit()
        raise ApiHata("SMS gönderilemedi: " + ham[:300], 502)
    t = time.time()
    maskeli = mesaj.replace(kod, "******")
    return kod, tuz, t, ref, maskeli


@route("POST", "/api/odeme_talep")
def api_odeme_talep(ctx, con):
    """Borçtan düşme / kısmi ödeme / düzeltme planını kaydeder ve hastaya özet + onay kodu gönderir.
    Kod girilene kadar hiçbir kayıt değişmez."""
    pid = ctx["personel"]["id"]
    v = ctx["veri"]
    hasta_id, tamlar, kismiler, geri_ac, iptaller = odeme_plani_coz(con, v)
    if (geri_ac or iptaller) and not ctx["personel"]["yonetici"]:
        raise ApiHata("Yapılmış bir ödemeyi geri almak için yönetici yetkisi gerekir.", 403)
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (hasta_id,)).fetchone()
    plan = {"tam": tamlar, "kismi": {str(i): k for i, k in kismiler.items()}, "geri_ac": geri_ac,
            "kismi_iptal": {str(k): list(v) for k, v in iptaller.items()},
            "not": (v.get("not") or "").strip() or None, "sebep": (v.get("sebep") or "").strip() or None}
    if (geri_ac or iptaller) and not plan["sebep"]:
        raise ApiHata("Düzeltme sebebini yazın.")
    con.execute("UPDATE odeme_talep SET durum='gecersiz' WHERE hasta_id=? AND durum='aktif'", (hasta_id,))
    kod, tuz, t, ref, maskeli = _odeme_kodu_gonder(con, None, hasta, plan, pid)
    tid = con.execute("INSERT INTO odeme_talep(hasta_id, personel_id, olusturma, plan, telefon, mesaj, kod_tuz, kod_hash,"
                      " gonderim_ts, son_gecerlilik_ts, saglayici, saglayici_ref) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (hasta_id, pid, simdi(), json.dumps(plan, ensure_ascii=False), hasta["telefon"], maskeli, tuz,
                       sha256(tuz + kod), t, t + CFG.getint("sms", "kod_suresi_dakika") * 60,
                       CFG.get("sms", "saglayici"), ref)).lastrowid
    denetime_yaz(con, pid, "ODEME_ONAY_KODU_GONDERILDI", None,
                 {"talep": tid, "hasta_id": hasta_id, "plan": plan, "mesaj": maskeli, "saglayici_ref": ref})
    con.commit()
    r = {"talep_id": tid, "telefon": telefon_goster(hasta["telefon"]), "mesaj": maskeli}
    if test_modu():
        r["test_kodu"] = kod
    return r


@route("POST", r"/api/odeme_talep/(\d+)/tekrar")
def api_odeme_talep_tekrar(ctx, con, tid):
    pid = ctx["personel"]["id"]
    d = con.execute("SELECT * FROM odeme_talep WHERE id=?", (int(tid),)).fetchone()
    if not d or d["durum"] == "kullanildi":
        raise ApiHata("Bu ödeme zaten onaylanmış ya da bulunamadı.")
    if time.time() - d["gonderim_ts"] < CFG.getint("sms", "tekrar_gonderme_bekleme_saniye"):
        raise ApiHata("Yeni kod için biraz bekleyin.")
    if d["sms_sayisi"] >= CFG.getint("sms", "islem_basina_en_fazla_sms"):
        raise ApiHata("Bu ödeme için gönderilebilecek en fazla SMS sayısına ulaşıldı. Vazgeçip yeniden başlayın.")
    hasta = con.execute("SELECT * FROM hasta WHERE id=?", (d["hasta_id"],)).fetchone()
    plan = json.loads(d["plan"])
    odeme_plani_coz(con, {"kalemler": [{"id": i, "tur": "tam"} for i in plan["tam"]] +
                          [{"id": int(i), "tur": "kismi", "tutar": tutar_bicim(k)} for i, k in plan["kismi"].items()],
                          "geri_ac": plan["geri_ac"], "kismi_iptal": list(plan.get("kismi_iptal", {}))})  # kayıtlar bu arada değişmiş mi
    con.execute("UPDATE odeme_talep SET durum='gecersiz' WHERE hasta_id=? AND durum='aktif' AND id<>?", (d["hasta_id"], d["id"]))
    kod, tuz, t, ref, maskeli = _odeme_kodu_gonder(con, d["id"], hasta, plan, pid)
    con.execute("UPDATE odeme_talep SET kod_tuz=?, kod_hash=?, gonderim_ts=?, son_gecerlilik_ts=?, sms_sayisi=sms_sayisi+1,"
                " deneme=0, durum='aktif', saglayici_ref=?, mesaj=? WHERE id=?",
                (tuz, sha256(tuz + kod), t, t + CFG.getint("sms", "kod_suresi_dakika") * 60, ref, maskeli, d["id"]))
    denetime_yaz(con, pid, "ODEME_ONAY_KODU_GONDERILDI", None,
                 {"talep": d["id"], "hasta_id": d["hasta_id"], "tekrar": True, "saglayici_ref": ref})
    con.commit()
    r = {"talep_id": d["id"], "telefon": telefon_goster(hasta["telefon"]), "mesaj": maskeli}
    if test_modu():
        r["test_kodu"] = kod
    return r


@route("POST", r"/api/odeme_talep/(\d+)/onayla")
def api_odeme_talep_onayla(ctx, con, tid):
    pid = ctx["personel"]["id"]
    d = con.execute("SELECT * FROM odeme_talep WHERE id=?", (int(tid),)).fetchone()
    if not d or d["durum"] != "aktif" or time.time() > d["son_gecerlilik_ts"]:
        raise ApiHata("Geçerli bir kod yok. Kodu tekrar gönderin.")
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
    odeme_plani_coz(con, {"kalemler": [{"id": i, "tur": "tam"} for i in plan["tam"]] +
                          [{"id": i, "tur": "kismi", "tutar": tutar_bicim(k)} for i, k in kismiler.items()],
                          "geri_ac": plan["geri_ac"], "kismi_iptal": list(plan.get("kismi_iptal", {}))})  # kod beklerken kayıtlar değişmiş olabilir
    zaman = simdi()
    notu = plan.get("not")
    con.execute("UPDATE odeme_talep SET durum='kullanildi', onay_zamani=? WHERE id=?", (zaman, d["id"]))
    ortak = {"talep": d["id"], "hasta_kodla_onayladi": True, "saglayici_ref": d["saglayici_ref"]}
    iptaller = {int(k): v for k, v in plan.get("kismi_iptal", {}).items()}
    for k, (iid, tutar) in sorted(iptaller.items()):
        x = con.execute("SELECT * FROM kismi_odeme WHERE id=?", (k,)).fetchone()
        con.execute("INSERT INTO kismi_iptal(kismi_id, zaman, personel_id, sebep, talep_id) VALUES(?,?,?,?,?)",
                    (k, zaman, pid, plan.get("sebep"), d["id"]))
        denetime_yaz(con, pid, "KISMI_ODEME_GERI_ALINDI", iid, {"kismi_id": k, "tutar": tutar, "onceki_zaman": x["zaman"],
                     "onceki_not": x["notu"], "sebep": plan.get("sebep"), **ortak})
    for i in plan["geri_ac"]:
        x = con.execute("SELECT * FROM islem WHERE id=?", (i,)).fetchone()
        con.execute("UPDATE islem SET odeme_zamani=NULL, odeme_personel_id=NULL, odeme_notu=NULL WHERE id=?", (i,))
        denetime_yaz(con, pid, "BORCTAN_DUSME_GERI_ALINDI", i, {"onceki_odeme_zamani": x["odeme_zamani"],
                     "onceki_odeme_notu": x["odeme_notu"], "sebep": plan.get("sebep"), "duzeltme": True, **ortak})
    for i in plan["tam"]:
        con.execute("UPDATE islem SET odeme_zamani=?, odeme_personel_id=?, odeme_notu=? WHERE id=?", (zaman, pid, notu, i))
        denetime_yaz(con, pid, "BORCTAN_DUSULDU", i, {"zaman": zaman, "not": notu, **ortak})
    for i, k in sorted(kismiler.items()):
        t = tutar_bicim(k)
        con.execute("INSERT INTO kismi_odeme(islem_id, zaman, personel_id, notu, tutar) VALUES(?,?,?,?,?)", (i, zaman, pid, notu, t))
        denetime_yaz(con, pid, "KISMI_ODEME", i, {"zaman": zaman, "tutar": t, "not": notu, **ortak})
    denetime_yaz(con, pid, "ODEME_HASTA_ONAYLADI", None, {"talep": d["id"], "hasta_id": d["hasta_id"], "plan": plan,
                                                          "mesaj": d["mesaj"]})
    con.commit()
    return {"ok": True, "tam": len(plan["tam"]), "kismi": len(kismiler), "geri_ac": len(plan["geri_ac"]),
            "kismi_iptal": len(iptaller),
            "toplam": tutar_bicim(sum(kismiler.values())) if kismiler else ""}


@route("POST", r"/api/islem/(\d+)/odeme_geri_al", yonetici=True)
def api_odeme_geri(ctx, con, iid):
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
    ok, ref, ham = sms_gonder(hasta["telefon"], mesaj)
    if not ok:
        denetime_yaz(con, pid, "SMS_GONDERILEMEDI", islem["id"], {"amac": "borctan_dusme_geri_alma", "yanit": ham[:300]})
        con.commit()
        raise ApiHata("SMS gönderilemedi: " + ham[:300], 502)
    t = time.time()
    con.execute("INSERT INTO geri_alma_kod(islem_id, sebep, telefon, mesaj, kod_tuz, kod_hash, gonderim, gonderim_ts,"
                " son_gecerlilik_ts, personel_id, saglayici, saglayici_ref) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (islem["id"], sebep, hasta["telefon"], mesaj.replace(kod, "******"), tuz, sha256(tuz + kod), simdi(), t,
                 t + CFG.getint("sms", "kod_suresi_dakika") * 60, pid, CFG.get("sms", "saglayici"), ref))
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
    if not d or time.time() > d["son_gecerlilik_ts"]:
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
    con.execute("UPDATE islem SET odeme_zamani=NULL, odeme_personel_id=NULL, odeme_notu=NULL WHERE id=?", (islem["id"],))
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
                     "SELECT 1 FROM islem_kalem k WHERE k.islem_id=i.id AND (ara(k.ilac_adi) LIKE ? OR k.barkod=?)))")
        par += [f"%{ara_bicim(q)}%", rakam, f"%{rakam}%", q, f"%{ara_bicim(q)}%", q]
    sql = ISLEM_SORGU + (" WHERE " + " AND ".join(kosul) if kosul else "") + " ORDER BY i.id DESC LIMIT 300"
    return [islem_ozet(con, r) for r in con.execute(sql, par)]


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
        "SELECT id, zaman, olay, personel_adi, hash, eski_id FROM ithal_denetim WHERE islem_id=? ORDER BY id", (int(iid),))]
    d["denetim"] = eski + d["denetim"]
    if d.get("ithal_id"):
        r = con.execute("SELECT * FROM ithal WHERE id=?", (d["ithal_id"],)).fetchone()
        d["ithal"] = {"zaman": r["zaman"], "kaynak": r["kaynak"], "zincir_saglam": bool(r["kaynak_zincir_saglam"]),
                      "son_hash": r["kaynak_son_hash"]} if r else None
    return d


@route("GET", "/api/denetim/dogrula")
def api_dogrula(ctx, con):
    return denetimi_dogrula(con)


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
    con.execute("UPDATE personel SET aktif=? WHERE id=?", (aktif, hid))
    denetime_yaz(con, ctx["personel"]["id"], "PERSONEL_AKTIF" if aktif else "PERSONEL_PASIF", None, {"personel_id": hid})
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


def dokum_html(con, hid, bas="", bit=""):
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
    onayli = [x for x in liste if x["durum"] == "onaylandi"]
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
<tr><td>Toplam veresiye (onaylı)</td><td><b>{len(onayli)}</b></td></tr>
<tr><td>Tamamen ödenip kapanan</td><td><b class="ok">{len(kapali)}</b></td></tr>
<tr><td>Açık borç</td><td><b class="no">{len(acik)}</b>{f" (bunların {len(kismili_acik)} tanesinde kısmi ödeme var)" if kismili_acik else ""}</td></tr>
<tr><td>Alınan kısmi ödemeler</td><td>{kismi_adet} kez, toplam <b>{tutar_bicim(kismi_kurus) if kismi_adet else "0 TL"}</b></td></tr>
<tr><td>İlk / son veresiye</td><td>{gun(min(tarihler)) if tarihler else "-"} &middot; {gun(max(tarihler)) if tarihler else "-"}</td></tr>
{f"<tr><td>Onay bekleyen / iptal</td><td>{sum(1 for x in liste if x['durum']=='bekliyor')} / {sum(1 for x in liste if x['durum']=='iptal')}</td></tr>" if len(liste) != len(onayli) else ""}
</table>"""
    def durum(x):
        if x["durum"] == "iptal":
            return "<span class='no'>İptal</span>"
        if x["durum"] == "bekliyor":
            return "Onay bekliyor"
        if x["odeme_zamani"]:
            return "<b class='ok'>Ödendi</b>"
        return "<b class='no'>Açık</b>" + (" (kısmi ödemeli)" if aktif_kismi(x) else "")
    def kismi(x):
        return "<br>".join(f"{gun(k['zaman'])}: {esc(k['tutar'] or '-')}"
                           + (" <s>geri alındı</s>" if k.get("iptal_zamani") else "") for k in x["kismi_odemeler"]) or ""
    def ilaclar(x):
        return "<br>".join(esc(k["ilac_adi"]) + (f" ×{k['adet']}" if k["adet"] > 1 else "") for k in x["kalemler"])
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
<h2>{esc(h['ad_soyad'])} &middot; {telefon_goster(h['telefon'])}{f" &middot; T.C. {esc(h['tc_kimlik'])}" if h['tc_kimlik'] else ""}</h2>
<form class="np" method="get" onsubmit="event.preventDefault();location.replace('/dokum/{hid}?bas='+this.bas.value+'&bit='+this.bit.value)">
Tarih aralığı (alım tarihine göre): <input type="date" name="bas" value="{bas}"> – <input type="date" name="bit" value="{bit}">
<button>Göster</button> <button type="button" onclick="location.replace('/dokum/{hid}')">Hepsi</button></form>
<p><b>{aralik}</b></p>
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
    except ValueError:
        return iso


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
    "YEDEKTEN_GERI_YUKLENDI": "Kayıtlar yedekten geri yüklendi", "EK_YEDEK_KLASORU": "İkinci yedek klasörü ayarlandı",
    "DENEME_KAYDI": "DENEME KAYDI (gerçek değil)", "DENEME_ORTAMI_KURULDU": "Deneme ortamı kuruldu",
    "DENEME_ORTAMINA_GECILDI": "Deneme ortamına geçildi",
    "GERI_ALMA_KODU_GONDERILDI": "Borçtan düşmeyi geri almak için hastaya kod gönderildi", "SMS_TESLIM_RAPORU": "SMS firmasından teslim raporu alındı",
    "SAAT_GERIYE_ALINMIS": "UYARI: Bilgisayar saati geriye alınmış", "ESKI_KAYITLAR_ALINDI": "Eski kayıtlar içeri alındı",
    "GUNCELLEME": "Program güncellendi", "KAYIT_BIRLESTIRILDI": "Başka kayıt dosyası eklendi",
    "HASTA_DUZELTILDI": "Hasta bilgisi düzeltildi", "KISMI_ODEME": "Kısmi ödeme yapıldı", "HASTA_SILINDI": "Hasta silindi",
    "HASTA_PASIF": "Hasta pasife alındı", "HASTA_AKTIF": "Hasta aktif yapıldı", "SURUM_GERI_ALINDI": "Önceki sürüme dönüldü",
}


KOD_DURUM = {"aktif": "Geçerli", "kullanildi": "Kullanıldı (onay verildi)", "gecersiz": "Geçersiz"}


def belge_html(con, iid):
    d = api_islem_detay({}, con, iid)
    zincir = denetimi_dogrula(con)
    kalem = "".join(f"<tr><td>{i+1}</td><td>{esc(k['ilac_adi'])}</td><td>{esc(k['barkod'] or '-')}</td><td>{k['adet']}</td></tr>"
                    for i, k in enumerate(d["kalemler"]))
    sms = "".join(f"<tr><td>{tarih_g(s['gonderim'])}</td><td>{telefon_goster(s['telefon'])}</td><td>{esc(s['saglayici'])}</td>"
                  f"<td>{esc(s['saglayici_ref'])}</td><td>{KOD_DURUM.get(s['durum'], esc(s['durum']))}</td>"
                  f"<td>{esc(s['teslim_durumu'] or 'Sorgulanmadı')}{(' · ' + esc(s['teslim_zamani'])) if s['teslim_zamani'] else ''}</td></tr>"
                  for s in d["sms"])
    test_islem = any((s["saglayici"] or "").strip().lower() == "sahte" for s in d["sms"])
    uyari = ("<div style='border:3px solid #b42318;color:#b42318;padding:10px;font-weight:700;margin:12px 0'>"
             "BU İŞLEM TEST MODUNDA YAPILMIŞTIR. SMS GERÇEKTEN GÖNDERİLMEMİŞTİR, İSPAT DEĞERİ YOKTUR.</div>") if test_islem else ""
    saat_uyari = con.execute("SELECT COUNT(*) FROM denetim WHERE olay='SAAT_GERIYE_ALINMIS'").fetchone()[0]
    den = "".join(f"<tr><td>{('E-' + str(r['eski_id'])) if r.get('ithal') else r['id']}</td><td>{tarih_g(r['zaman'])}</td><td>{esc(OLAY_ADI.get(r['olay'], r['olay']))}</td>"
                  f"<td>{esc(r['personel_adi'] or '-')}</td><td class='h'>{r['hash']}</td></tr>" for r in d["denetim"])
    it = d.get("ithal")
    ithal_notu = (f"<p class='not'>Bu işlem {tarih_g(it['zaman'])} tarihinde programın önceki bir kayıt dosyasından "
                  f"aktarılmıştır (eski işlem no {d.get('eski_no')}). E- ile başlayan denetim kayıtları o dosyadan birebir "
                  f"alınmıştır; o dosyanın kendi zinciri aktarım sırasında "
                  f"{'SAĞLAM' if it['zincir_saglam'] else 'BOZUK'} bulunmuş ve son özeti ({it['son_hash'][:16]}…) bu programın "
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
                return esc(x or "-")
            ne = "; ".join(f"{ALAN.get(k, k)}: {deger(k, x.get('eski'))} → {deger(k, x.get('yeni'))}"
                           for k, x in g["veri"].get("degisiklik", {}).items()) + f" · Sebep: {esc(g['veri'].get('sebep'))}"
        satirlar.append(f"<tr><td>{tarih_g(g['zaman'])}</td><td>{esc(g['personel_adi'] or '-')}</td><td>{ne}</td></tr>")
    hasta_gecmis = ("<h2>Hasta bilgisinde yapılan düzeltmeler</h2><table><tr><th>Zaman</th><th>Personel</th><th>Değişiklik</th></tr>"
                    + "".join(satirlar) + "</table>") if satirlar else ""
    kismi = "<br>".join(f"{tarih_g(k['zaman'])}" + (f" &middot; <b>{esc(k['tutar'])}</b>" if k["tutar"] else "") + f" &middot; {esc(k['personel_adi'] or '-')}" + (f" &middot; Not: {esc(k['notu'])}" if k["notu"] else "")
                        + (f" <b class='no'>&middot; GERİ ALINDI {tarih_g(k['iptal_zamani'])} (hasta kodla onayladı) &middot; Sebep: {esc(k['iptal_sebep'] or '-')}</b>" if k["iptal_zamani"] else "")
                        for k in d["kismi_odemeler"]) or "Yok"
    if d["durum"] == "onaylandi":
        durum = f"<b class='ok'>HASTA TARAFINDAN SMS KODUYLA ONAYLANDI</b> &middot; {tarih_g(d['onay_zamani'])}"
    elif d["durum"] == "iptal":
        durum = "<b class='no'>İPTAL EDİLDİ</b>"
    else:
        durum = "<b class='no'>ONAY BEKLİYOR (hasta henüz onaylamadı)</b>"
    odeme = (f"{tarih_g(d['odeme_zamani'])} &middot; {esc(d['odeme_personel_adi'])}" + (f" &middot; Not: {esc(d['odeme_notu'])}" if d["odeme_notu"] else "")
             if d["odeme_zamani"] else "Henüz borçtan düşülmedi")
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
<tr><td>Hasta</td><td>{esc(d['ad_soyad'])}</td></tr>
<tr><td>Cep telefonu</td><td>{telefon_goster(d['telefon'])}</td></tr>
{f"<tr><td>T.C. kimlik no</td><td>{esc(d['tc_kimlik'])}</td></tr>" if d['tc_kimlik'] else ""}
<tr><td>Kimliği görüldü mü</td><td>{'Evet, kayıt sırasında' if d['kimlik_goruldu'] else 'Belirtilmemiş'}</td></tr>
<tr><td>Kaydı açan personel</td><td>{esc(d['personel_adi'])} &middot; {tarih_g(d['olusturma'])}</td></tr>
<tr><td>Kodu sisteme giren personel</td><td>{esc(d['onaylayan_adi'] or '-')}</td></tr>
<tr><td>Kısmi ödemeler</td><td>{kismi}</td></tr>
<tr><td>Borçtan düşülme</td><td>{odeme}</td></tr>
{f"<tr><td>Not</td><td>{esc(d['notlar'])}</td></tr>" if d['notlar'] else ""}
</table>
{hasta_gecmis}<h2>Alınan ilaçlar</h2><table><tr><th>#</th><th>İlaç</th><th>Barkod</th><th>Adet</th></tr>{kalem}</table>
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
class Isleyici(http.server.BaseHTTPRequestHandler):
    server_version = "Veresiye/1.0"

    def log_message(self, *a):
        pass

    def _gonder(self, kod, govde, tur="application/json; charset=utf-8", cerez=None):
        b = govde if isinstance(govde, bytes) else govde.encode("utf-8")
        self.send_response(kod)
        self.send_header("Content-Type", tur)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        if cerez is not None:
            self.send_header("Set-Cookie", f"oturum={cerez}; Path=/; HttpOnly; SameSite=Strict"
                             + ("" if cerez else "; Max-Age=0"))
        self.end_headers()
        self.wfile.write(b)

    def _personel(self, con):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        token = c["oturum"].value if "oturum" in c else None
        s = SESSIONS.get(token)
        if not s or time.time() - s["son"] > OTURUM_SURESI:
            return token, None
        s["son"] = time.time()
        p = con.execute("SELECT * FROM personel WHERE id=? AND aktif=1", (s["pid"],)).fetchone()
        return token, p

    def do_GET(self):
        self._isle("GET")

    def do_POST(self):
        self._isle("POST")

    def _dosya(self, veri, ad):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{ad}"')
        self.send_header("Content-Length", str(len(veri)))
        self.end_headers()
        self.wfile.write(veri)

    def _isle(self, method):
        # Başka bir sitenin tarayıcı üzerinden programa ulaşmasını engelle (DNS rebinding)
        if not DIS_ERISIM:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if host not in ("127.0.0.1", "localhost", "::1"):
                return self._gonder(403, "Izin yok", "text/plain")
        u = urllib.parse.urlparse(self.path)
        yol = u.path
        if method == "GET" and not yol.startswith("/api/") and not yol.startswith("/belge/") and not yol.startswith("/dokum/"):
            return self._statik(yol)
        if method == "POST":
            # basit CSRF koruması: sadece kendi sayfamızdan gelen istekler
            org = self.headers.get("Origin")
            if org and urllib.parse.urlparse(org).netloc != self.headers.get("Host"):
                return self._gonder(403, json.dumps({"hata": "İzin verilmeyen istek."}))
        with LOCK:
            con = baglan()
            try:
                token, p = self._personel(con)
                m = re.match(r"^/belge/(\d+)$", yol)
                if m:
                    if not p:
                        return self._gonder(401, "<p>Önce programa giriş yapın.</p>", "text/html; charset=utf-8")
                    return self._gonder(200, belge_html(con, int(m.group(1))), "text/html; charset=utf-8")
                m = re.match(r"^/dokum/(\d+)$", yol)
                if m:
                    if not p:
                        return self._gonder(401, "<p>Önce programa giriş yapın.</p>", "text/html; charset=utf-8")
                    q = urllib.parse.parse_qs(u.query)
                    return self._gonder(200, dokum_html(con, int(m.group(1)), q.get("bas", [""])[0], q.get("bit", [""])[0]),
                                        "text/html; charset=utf-8")
                for rm, rx, fn, giris, yonetici in ROUTES:
                    mm = rx.match(yol)
                    if rm == method and mm:
                        if giris and not p:
                            raise ApiHata("Oturum kapalı, tekrar giriş yapın.", 401)
                        if yonetici and not p["yonetici"]:
                            raise ApiHata("Bu işlem için yönetici yetkisi gerekli.", 403)
                        veri = {}
                        if method == "POST":
                            n = int(self.headers.get("Content-Length") or 0)
                            if n:
                                veri = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                        ctx = {"personel": p, "token": token, "veri": veri,
                               "q": {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}}
                        sonuc = fn(ctx, con, *mm.groups())
                        if isinstance(sonuc, tuple) and sonuc[0] == "DOSYA":
                            return self._dosya(sonuc[1], sonuc[2])
                        return self._gonder(200, json.dumps(sonuc, ensure_ascii=False), cerez=ctx.get("cerez"))
                raise ApiHata("Bulunamadı.", 404)
            except ApiHata as e:
                con.rollback()
                self._gonder(e.kod, json.dumps({"hata": e.mesaj}, ensure_ascii=False))
            except sqlite3.DatabaseError as e:
                con.rollback()
                self._gonder(409, json.dumps({"hata": "Veritabanı bu değişikliğe izin vermedi: " + str(e)}, ensure_ascii=False))
            except Exception as e:  # beklenmeyen
                con.rollback()
                import traceback
                traceback.print_exc()
                self._gonder(500, json.dumps({"hata": "Beklenmeyen hata: " + str(e)}, ensure_ascii=False))
            finally:
                con.close()

    def _statik(self, yol):
        if yol in ("/", ""):
            yol = "/index.html"
        tam = os.path.normpath(os.path.join(STATIC_DIR, yol.lstrip("/")))
        if not tam.startswith(STATIC_DIR) or not os.path.isfile(tam):
            return self._gonder(404, "Bulunamadı", "text/plain; charset=utf-8")
        tur = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
               ".css": "text/css; charset=utf-8"}.get(os.path.splitext(tam)[1], "application/octet-stream")
        with open(tam, "rb") as f:
            self._gonder(200, f.read(), tur)


class Sunucu(http.server.ThreadingHTTPServer):
    # Windows'ta aynı portu iki programın açabilmesini engeller (programın iki kez açılması)
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


DIS_ERISIM = CFG.get("genel", "dis_erisim").strip().lower() == "evet"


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
    with urllib.request.urlopen(req, timeout=zaman_asimi) as r:
        return r.read()


def guncelleme_kontrol(indir=True):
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
                json.loads(r.read())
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


def _oturum_devri_hazirla(token, dosya=None):
    """Yeniden başlatmada açık oturumu yeni sürüme aktarmak için tek kullanımlık, kısa ömürlü bir kod üretir.
    Dosyaya sadece kodun özeti yazılır; kodun kendisi yeni programa ortam değişkeniyle verilir."""
    s = SESSIONS.get(token)
    if not s:
        return None
    kod = secrets.token_urlsafe(32)
    dosya = dosya or DEVIR_DOSYASI
    tmp = dosya + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"kod_hash": sha256(kod), "pid": s["pid"], "son": s["son"], "bitis": time.time() + DEVIR_SURESI}, f)
    os.replace(tmp, dosya)
    return kod


@route("POST", "/api/devir", giris=False)
def api_devir(ctx, con):
    kod = str(ctx["veri"].get("kod") or "")
    try:
        with open(DEVIR_DOSYASI, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        raise ApiHata("Oturum aktarılamadı, lütfen giriş yapın.", 401)
    try:
        os.remove(DEVIR_DOSYASI)  # tek kullanımlık: doğru da yanlış da olsa bir kez denenir
    except OSError:
        pass
    if (not kod or not hmac.compare_digest(sha256(kod), d.get("kod_hash", "")) or time.time() > d.get("bitis", 0)
            or time.time() - d.get("son", 0) > OTURUM_SURESI):
        raise ApiHata("Oturum aktarılamadı, lütfen giriş yapın.", 401)
    p = con.execute("SELECT * FROM personel WHERE id=? AND aktif=1", (d["pid"],)).fetchone()
    if not p:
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
            c.execute("UPDATE islem SET durum='onaylandi', onay_zamani=?, onaylayan_id=? WHERE id=?", (onay, pid, iid))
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
    _programi_yeniden_ac(_oturum_devri_hazirla(ctx["token"], os.path.join(DENEME_DIR, "devir.json")), deneme=True)
    return {"ok": True}


@route("POST", "/api/deneme/kapat")
def api_deneme_kapat(ctx, con):
    if not DENEME:
        raise ApiHata("Deneme ortamında değilsiniz.")
    if not EXE_YOLU:
        raise ApiHata("Program yeniden başlatılamıyor.")
    with open(DENEME_SIL_ISARETI, "w", encoding="utf-8") as f:
        f.write(simdi())
    _programi_yeniden_ac(_oturum_devri_hazirla(ctx["token"], os.path.join(ANA_VERI_DIR, "devir.json")), deneme=False)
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
    denetime_yaz(con, ctx["personel"]["id"], "SURUM_GERI_ALINDI", None, {"surum": SURUM})
    con.commit()
    eski_surume_don("Yönetici önceki sürüme döndü.")
    return {"ok": True}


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
        subprocess.Popen([edge, f"--app={adres}", "--window-size=1280,880",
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
            print("Program zaten açık görünüyor (ya da port başka bir programda). Pencereyi açıyorum:", adres)
            pencere_ac(adres)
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
