# Eczane Veresiye Onay Programı · Kullanım

## Kurulum (bir kez)
1. Bu klasörü bilgisayarınızda kalıcı bir yere çıkarın, örneğin `C:\Users\Asus\veresiye`.
2. **`exe_yap.bat`** dosyasına çift tıklayın. Siyah bir pencere açılır, internetten gerekli parçaları indirir ve
   `VeresiyeOnay.exe` dosyasını hazırlar (2-5 dakika). Bittiğinde masaüstünüze **"Veresiye Onay"** simgesi konur.
3. Artık her gün sadece masaüstündeki **Veresiye Onay** simgesine çift tıklayın. Program kendi penceresinde açılır,
   tarayıcı açmanız gerekmez. Pencereyi kapatınca program da kapanır.
4. İlk açılışta kendi adınızla ve 4-8 haneli bir şifreyle **yönetici** hesabını oluşturun.
5. **Yönetim** sekmesinden çalışanlarınızı ekleyin. Her çalışan kendi adı ve şifresiyle girer.

Dikkat:
- Kayıtlar (`veresiye.db`) ve ayarlar (`ayarlar.ini`) artık programın klasöründe değil, sabit bir yerde durur:
  **`C:\Users\<kullanıcı adınız>\VeresiyeOnay`**. Programın yeni sürümünü hangi klasöre açarsanız açın aynı kayıtlar kullanılır.
  SMS ayarlarını da bu klasördeki `ayarlar.ini` dosyasında yaparsınız.
- Daha önce başka bir klasörden kullandığınız kayıtlar görünmüyorsa: **Yönetim > Eski kayıtları bul > Bilgisayarda ara**.
  Bulunan kayıtlarda "Bu kayıtları kullan" deyin. Eski dosya silinmez, kopyalanır. Sonra o kayıtlardaki eski şifrenizle girersiniz.
- Windows ilk açılışta "Windows bilgisayarınızı korudu" diyebilir. Bu, imzasız yeni programlarda olur: "Ek bilgi > Yine de çalıştır" deyin.
  Virüs programı exe'yi engellerse, bu klasörü virüs programının istisna listesine ekleyin.
- `exe_yap.bat` çalışmazsa programı eskisi gibi `baslat.bat` ile de açabilirsiniz.
- Programın yeni sürümü gelince yeni dosyaları aynı klasöre kopyalayıp `exe_yap.bat`'ı tekrar çalıştırmanız yeterli; kayıtlarınız korunur.

## Günlük kullanım
1. **Hasta:** Adı veya telefonuyla arayın. İlk kez geliyorsa "+ Yeni hasta" ile adını ve cep telefonunu kaydedin.
2. **İlaçlar:** Barkodları okutun. Bir barkod ilk kez okutulduğunda program ilaç adını sorar; bir kez yazarsınız, sonra hep tanır.
   Aynı ilacı iki kez okutursanız adet 2 olur.
3. **SMS kodu:** "Hastaya SMS kodu gönder" düğmesine basın. Hastanın telefonuna aldığı ilaçların adları ve 6 haneli kod gider.
   Hasta kodu söyler, siz yazıp "Onayla" dersiniz. İşlem artık **onaylanmış** olur ve değiştirilemez.
   - Kod 5 dakika geçerlidir, 3 yanlış denemeden sonra iptal olur. "Kodu tekrar gönder" ile yenisi gönderilir.
4. **Borçtan düşme:** Hasta ödeyince **Kayıtlar** sekmesinde ilgili satırda "Borçtan düş" deyin. Tarih ve sizin adınız kaydedilir.
5. **Belge:** Her işlemin "Detay > Belge / yazdır" sayfası, ispat için yazdırılabilir bir özettir (ilaçlar, SMS'in gittiği telefon ve saat, onay saati, işlemi yapan personel, denetim kayıtları).

## Test modu ve Netgsm ile gerçek SMS
Program ilk başta **test modunda** çalışır: SMS gönderilmez, kod ekranda ve `sms_kayit.txt` dosyasında görünür.
Bu modda yapılan işlemlerin belgesinde kırmızı "TEST MODU, ispat değeri yoktur" yazar. Gerçek kullanıma geçmeden önce:

1. Netgsm panelinde onaylı bir **SMS başlığınız** (gönderici adı, ör. AKARSUECZ) olsun.
2. Netgsm panelinde API kullanımı için bir **alt kullanıcı** açın ve ona API yetkisi verin. IP kısıtı açıksa eczanenin internet IP'sini ekleyin.
3. `C:\Users\<kullanıcı adınız>\VeresiyeOnay\ayarlar.ini` dosyasını Not Defteri ile açın ve şunları yazın:
   - `[genel]` altında `eczane_adi = ...` (SMS'te ve belgede görünür)
   - `[sms]` altında `saglayici = netgsm`
   - `[netgsm]` altında `kullanici_kodu`, `sifre` ve `baslik`
4. Programı kapatıp açın. **Yönetim > SMS deneme** ile kendi telefonunuza deneme mesajı gönderin.
   Hata çıkarsa ekrandaki Türkçe açıklama neyin eksik olduğunu söyler (ör. "başlık tanımlı değil", "API izni yok").

`ayarlar.ini` dosyasında şifreniz durduğu için bu dosyayı kimseyle paylaşmayın.

## İspatı güçlendiren alışkanlıklar
- Hastayı ilk kez kaydederken kimliğine bakın ve "Kimliğine baktım" kutusunu işaretleyin. T.C. kimlik no isteğe bağlıdır ama
  alacağı icra yoluyla takip etmeniz gerekirse işinize yarar.
- Onaydan sonra işlemin **Detay** penceresinde "SMS firmasından teslim durumunu sorgula" düğmesine basın.
  Netgsm'den "Telefona iletildi" bilgisi ve saati kayda geçer. Bu, eczanenin değil bağımsız bir firmanın kaydıdır.
- Hasta numarasını değiştirirse "Telefonu değiştir" ile yeni numaraya kod gönderip onaylatın. Eski ve yeni numara kayda geçer.
- Her çalışan sadece kendi şifresiyle girsin. Program 15 dakika işlem yapılmazsa oturumu kendiliğinden kapatır.
- Haftada bir **Yönetim > Yedeği indir** ile yedeği USB belleğe ya da e-postanıza kopyalayın.
- Bilgisayarın saatiyle oynamayın. Saat geriye alınırsa program bunu kayda "uyarı" olarak yazar ve belgede görünür.

## Kayıtlar nerede, nasıl korunuyor?
- Tüm kayıtlar `veresiye.db` dosyasındadır. Program her açılışta bunun bir kopyasını `yedekler` klasörüne alır (son 60 kopya).
  Bu klasörü ara ara bir USB belleğe veya buluta da kopyalayın; bilgisayar bozulursa kayıtlar yalnızca orada kalır.
- Onaylanmış bir işlemin ilaçları, hastası ve onay bilgisi program içinden değiştirilemez ve silinemez.
- Her olay (kayıt açma, SMS gönderme, onay, borçtan düşme, hatalı kod…) zincirleme bir denetim kaydına yazılır.
  Her kayıt bir öncekinin özetini içerdiği için arada bir değişiklik yapılırsa **Yönetim > Kayıt bütünlüğü** kontrolünde görünür.
- En güçlü bağımsız kanıt, SMS firmasının kendi kayıtlarıdır (hangi numaraya hangi metin hangi saatte gitti). Belgedeki
  "Sağlayıcı mesaj no" bu kayda karşılık gelir.

## Hukuki not (avukat görüşü değildir)
- Bu yöntem, hastanın ilacı aldığına dair güçlü bir **delil** üretmeye yöneliktir; mahkemede nasıl değerlendirileceği
  somut olaya bağlıdır. Önemli tutarlar veya kurumsal kullanım için bir avukata danışmanızı öneririm.
- Hasta adı ve telefonu kişisel veridir, alınan ilaçlar ise **sağlık verisi** sayılabilir (KVKK'da özel nitelikli veri).
  Hastaya veriyi neden tuttuğunuzu anlatan bir **aydınlatma metni** vermeniz gerekir; yeni hasta kaydında bunun için bir onay kutusu var.
  Örnek taslak: `aydinlatma_metni_taslak.txt`.
- Bilgisayara şifre koyun, kayıtları sadece gerekli personel görsün, borcu kapanan hastaların verilerini gereğinden uzun tutmayın.

## Otomatik güncelleme
Program açılışta ve 10 dakikada bir yeni sürüm olup olmadığına bakar (`ayarlar.ini` içinde `kontrol_araligi_dakika`). Yeni sürüm varsa:
1. Arka planda indirilir ve **SHA-256 doğrulamasından** geçmeyen dosya kullanılmaz.
2. Üstte yeşil bir şerit çıkar: "Şimdi yeniden başlat" diyebilir ya da bir sonraki açılışı bekleyebilirsiniz.
3. Kayıtlarınıza (`VeresiyeOnay` klasörü) dokunulmaz; her açılışta zaten yedek alınır.
4. Yeni sürüm açılamazsa program kendiliğinden önceki sürüme döner ve o sürümü bir daha denemez.
   **Yönetim > Program sürümü** bölümünden elle de önceki sürüme dönebilirsiniz.

Otomatik güncellemeyi kapatmak için `ayarlar.ini` içinde `[guncelleme]` altındaki `otomatik = hayir` yapın.
